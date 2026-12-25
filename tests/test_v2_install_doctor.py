"""Tests for v2 install/uninstall, doctor quality checks, recall-probe, measure, locking, and CLI."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path

import pytest

from brain_eleven.__main__ import main
from brain_eleven.infrastructure.locking import file_lock
from brain_eleven.runtime.install import SKILLS, install, uninstall
from brain_eleven.runtime.launcher import main as launcher_main
from brain_eleven.runtime.measure import measure
from brain_eleven.runtime.recall_probe import probe
from brain_eleven.runtime.token_estimate import ConservativeTokenEstimator
from brain_eleven.vault.doctor import doctor
from brain_eleven.vault.init_vault import init_vault
from brain_eleven.vault.paths import state_dir_for_vault
from brain_eleven.vault.records import vault_recap
from brain_eleven.vault.writer import note_create


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    state_root = tmp_path / "state_root"
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(state_root))
    vault = tmp_path / "vault"
    home = tmp_path / "home"
    home.mkdir()
    init_vault(vault)
    return vault, home, state_root


def test_install_preserves_existing_hooks_and_uninstall_keeps_vault_notes(isolated_env):
    vault, home, _ = isolated_env
    settings = home / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    user_hook = {"hooks": [{"type": "command", "command": "echo user-custom"}]}
    settings.write_text(
        json.dumps({"theme": "dark", "hooks": {"SessionStart": [user_hook]}}),
        encoding="utf-8",
    )

    note_create(vault, "Bilgi/Kararlar/kalici.md", content="Bu not silinmemeli.")
    res = install(vault, home=home, set_default=False)
    assert res["status"] == "INSTALLED"
    assert res["skills"] == sorted(SKILLS)

    loaded = json.loads(settings.read_text(encoding="utf-8"))
    assert loaded["theme"] == "dark"
    assert user_hook in loaded["hooks"]["SessionStart"]
    assert len(loaded["hooks"]["SessionStart"]) == 2
    assert not (vault / ".claude").exists()

    un = uninstall(vault, home=home)
    assert un == {"status": "UNINSTALLED", "vault_notes": "PRESERVED"}
    restored = json.loads(settings.read_text(encoding="utf-8"))
    assert restored["hooks"]["SessionStart"] == [user_hook]
    assert (vault / "Bilgi/Kararlar/kalici.md").is_file()


def test_doctor_ready_and_attention_states(isolated_env):
    vault, home, _ = isolated_env
    assert doctor(vault, home=home)["status"] == "ATTENTION"  # hooks/skills not installed yet

    install(vault, home=home, set_default=False)
    healthy = doctor(vault, home=home)
    assert healthy["status"] == "READY"
    assert healthy["stdlib_only"] is True
    assert healthy["advice"] == []

    # Remove a required skill -> ATTENTION
    (home / ".claude" / "skills" / "beyin" / "SKILL.md").unlink()
    missing_skill = doctor(vault, home=home)
    assert missing_skill["status"] == "ATTENTION"
    assert missing_skill["skills"]["missing"] == ["beyin"]


def test_doctor_quality_checks_broken_links_stale_drafts_conflicts_and_oversized_companion(isolated_env):
    vault, home, _ = isolated_env
    install(vault, home=home, set_default=False)

    old_ts = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
    note_create(
        vault,
        "Bilgi/Kavramlar/eski-taslak.md",
        content="Bak [[olmayan-hedef]] notuna.",
        frontmatter={"type": "learning", "status": "draft", "updated_at": old_ts},
    )
    note_create(
        vault,
        "Bilgi/Kararlar/konu-1.md",
        content="İlk karar.",
        frontmatter={"type": "decision", "project": "Demo", "topic": "Veritabanı Seçimi"},
    )
    note_create(
        vault,
        "Bilgi/Kararlar/konu-2.md",
        content="İkinci çelişen karar.",
        frontmatter={"type": "decision", "project": "Demo", "topic": "veritabani secimi"},
    )
    (vault / "Companion" / "Last-Session.md").write_text("x" * 3500, encoding="utf-8")

    res = doctor(vault, home=home)
    quality = res["quality"]
    assert quality["broken_links_count"] >= 1
    assert any(item["target"] == "olmayan-hedef" for item in quality["broken_links"])
    assert "Bilgi/Kavramlar/eski-taslak.md" in quality["stale_drafts"]
    assert len(quality["conflicts"]) == 1
    assert sorted(quality["conflicts"][0]["notes"]) == [
        "Bilgi/Kararlar/konu-1.md",
        "Bilgi/Kararlar/konu-2.md",
    ]
    assert "Companion/Last-Session.md" in quality["oversized_companion"]


def test_doctor_missing_vault_dirs_reports_attention(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    empty_vault = tmp_path / "empty_vault"
    empty_vault.mkdir()
    res = doctor(empty_vault, home=tmp_path / "home")
    assert res["status"] == "ATTENTION"
    assert res["vault"]["valid"] is False
    assert res["vault"]["missing_dirs"]


def test_recall_probe_bootstrap_and_prompt_modes(isolated_env):
    vault, _, tmp = isolated_env
    project_dir = tmp.parent / "demo_repo"
    project_dir.mkdir()
    note_create(
        vault,
        "Bilgi/Kararlar/sqlite-mimari.md",
        content="Önbellek yerine out-of-vault SQLite FTS5 indeksi kullanılır.",
        frontmatter={"type": "decision", "title": "SQLite FTS5 Kararı"},
    )
    questions_file = tmp.parent / "questions.json"
    questions_file.write_text(
        json.dumps(
            {
                "questions": [
                    {"id": "q1", "question": "SQLite FTS5 indeksi nerede tutuluyor?", "groups": [["sqlite", "fts5"]]},
                    {"id": "q2", "question": "Hiç yazılmamış konu", "groups": [["kuantum", "roket"]]},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    boot = probe(vault, project_dir, questions_path=questions_file, mode="bootstrap")
    assert boot["mode"] == "bootstrap" and boot["of"] == 2
    assert any(r["status"] == "NOT_IN_VAULT" for r in boot["results"])

    prompt_res = probe(vault, project_dir, questions_path=questions_file, mode="prompt")
    assert prompt_res["mode"] == "prompt"
    q1 = next(r for r in prompt_res["results"] if r["id"] == "q1")
    assert q1["status"] == "IN_CONTEXT"
    assert q1["prompt_addition_chars"] > 0


def test_measure_saves_snapshot_outside_vault(isolated_env):
    vault, home, _ = isolated_env
    install(vault, home=home, set_default=False)
    snap = measure(vault, home=home, save=True)
    saved = Path(snap["saved_to"])
    assert saved.is_file()
    assert state_dir_for_vault(vault) in saved.parents
    assert vault not in saved.parents
    assert snap["doctor_status"] == "READY"
    assert snap["notes"]["total"] >= 4


def test_token_estimator_and_file_lock(tmp_path):
    est = ConservativeTokenEstimator().estimate("Merhaba Dünya! Bugün test yazıyoruz.")
    assert est.count > 0
    assert est.mode == "CONSERVATIVE_ESTIMATE"

    target = tmp_path / "shared.json"
    with file_lock(target):
        assert (tmp_path / "shared.json.lock").is_file()
        target.write_text("ok", encoding="utf-8")
    assert target.read_text(encoding="utf-8") == "ok"


def test_cli_install_doctor_measure_recall_probe_uninstall(isolated_env, capsys):
    vault, home, _ = isolated_env
    assert main(["--vault", str(vault), "install", "--home", str(home), "--no-default"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "INSTALLED"

    assert main(["--vault", str(vault), "doctor", "--home", str(home)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "READY"

    assert main(["--vault", str(vault), "measure", "--home", str(home), "--no-save"]) == 0
    assert json.loads(capsys.readouterr().out)["doctor_status"] == "READY"

    assert main(["--vault", str(vault), "recall-probe", "--mode", "prompt"]) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "prompt"

    assert main(["--vault", str(vault), "uninstall", "--home", str(home)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "UNINSTALLED"
    assert main(["--vault", str(vault), "doctor", "--home", str(home)]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "ATTENTION"


def test_recall_probe_prompt_mode_is_repeatable(isolated_env):
    vault, _, tmp = isolated_env
    project_dir = tmp.parent / "demo_repo_repeat"
    project_dir.mkdir()
    note_create(
        vault,
        "Bilgi/Kararlar/tekrar.md",
        content="Tekrarlanabilir arama sınaması için karar notu.",
        frontmatter={"type": "decision", "title": "Tekrarlanabilir Arama"},
    )
    qfile = tmp.parent / "questions_repeat.json"
    qfile.write_text(
        json.dumps({"questions": [{"id": "r1", "question": "Tekrarlanabilir arama", "groups": [["tekrarlanabilir"]]}]}),
        encoding="utf-8",
    )
    first = probe(vault, project_dir, questions_path=qfile, mode="prompt")
    second = probe(vault, project_dir, questions_path=qfile, mode="prompt")
    assert first["score"] == 1 and second["score"] == 1


def test_recap_until_without_since_succeeds(isolated_env):
    vault, _, _ = isolated_env
    res = vault_recap(vault, until="2026-12-02")
    assert res["status"] == "OK"
    assert "2026-12-02" in res["text"]


def test_doctor_malformed_hooks_and_companion_frontmatter_body_alignment(isolated_env):
    vault, home, _ = isolated_env
    install(vault, home=home, set_default=False)

    # 80+ chars frontmatter + 2950 chars body -> body <= 3000 so neither doctor nor compact flags it
    note_create(
        vault,
        "Companion/CustomCheck.md",
        content="ok",
    )
    (vault / "Companion" / "Last-Session.md").write_text(
        "---\ntitle: Son Oturumlar\ntype: session_card\nvisibility: public\nextra: "
        + ("a" * 80)
        + "\n---\n\n"
        + ("b" * 2950),
        encoding="utf-8",
    )
    settings = home / ".claude" / "settings.json"
    settings.write_text(json.dumps({"hooks": {"SessionStart": "broken"}}), encoding="utf-8")

    res = doctor(vault, home=home)
    assert res["status"] == "ATTENTION"
    assert res["clients"]["claude"]["configured"] is False
    assert "Companion/Last-Session.md" not in res["quality"]["oversized_companion"]


def test_launcher_fail_open_on_invalid_vault_and_stdin(monkeypatch, capsys):
    import io

    monkeypatch.setattr("sys.stdin", type("FakeStdin", (), {"buffer": io.BytesIO(b"not-json")})())
    assert launcher_main(["--vault", "", "--event", "SessionStart"]) == 0
    assert json.loads(capsys.readouterr().out) == {}


def test_install_migrates_unmodified_v15_hooks_skills_and_commands_while_preserving_user_edits(isolated_env):
    import hashlib

    vault, home, tmp = isolated_env
    settings = home / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    codex_hooks = home / ".codex" / "hooks.json"
    codex_hooks.parent.mkdir(parents=True, exist_ok=True)
    commands_dir = home / ".claude" / "commands"
    commands_dir.mkdir(parents=True, exist_ok=True)
    skills_dir = home / ".claude" / "skills"

    def _sha(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    v15_ss = {"hooks": [{"type": "command", "command": "pythonw", "args": ["--vault", "old", "--event", "SessionStart"], "timeout": 3}]}
    v15_codex = {"hooks": [{"command": "pythonw old --client codex --event SessionStart", "timeout": 3}]}
    user_hook = {"hooks": [{"type": "command", "command": "echo orchestrate", "timeout": 10}]}
    settings.write_text(json.dumps({"hooks": {"SessionStart": [user_hook, v15_ss]}}), encoding="utf-8")
    codex_hooks.write_text(json.dumps({"hooks": {"SessionStart": [v15_codex]}}), encoding="utf-8")

    skill_manifest: dict[str, dict[str, str]] = {}
    for name in SKILLS:
        old_text = f"# Legacy v1.5 {name}"
        skill_path = skills_dir / name / "SKILL.md"
        skill_path.parent.mkdir(parents=True, exist_ok=True)
        if name == "beyin-doktor":
            skill_path.write_text("kullanıcı özelleştirdi", encoding="utf-8")
        else:
            skill_path.write_text(old_text, encoding="utf-8")
        skill_manifest[name] = {"path": str(skill_path), "sha256": _sha(old_text)}

    rem_text = "legacy remember command"
    rem_path = commands_dir / "remember.md"
    rem_path.write_text(rem_text, encoding="utf-8")
    study_orig = "legacy study command"
    study_path = commands_dir / "study.md"
    study_path.write_text("kullanıcı study düzenledi", encoding="utf-8")

    legacy_manifest = tmp.parent / "legacy_install.json"
    legacy_manifest.write_text(
        json.dumps(
            {
                "clients": {
                    "claude": {"entries": {"SessionStart": v15_ss}},
                    "codex": {"path": str(codex_hooks), "entries": {"SessionStart": v15_codex}},
                },
                "skills": skill_manifest,
                "commands": {
                    "remember": {"path": str(rem_path), "sha256": _sha(rem_text)},
                    "study": {"path": str(study_path), "sha256": _sha(study_orig)},
                },
            }
        ),
        encoding="utf-8",
    )

    res = install(vault, home=home, set_default=False, legacy_manifest=legacy_manifest)
    assert sorted(res["skills"]) == sorted(s for s in SKILLS if s != "beyin-doktor")
    assert res["skills_skipped_modified"] == ["beyin-doktor"]
    assert res["legacy_v15_commands_removed"] == ["remember"]

    assert (skills_dir / "beyin" / "SKILL.md").read_text(encoding="utf-8") != "# Legacy v1.5 beyin"
    assert (skills_dir / "beyin-doktor" / "SKILL.md").read_text(encoding="utf-8") == "kullanıcı özelleştirdi"
    assert not rem_path.exists()
    assert study_path.read_text(encoding="utf-8") == "kullanıcı study düzenledi"

    updated_settings = json.loads(settings.read_text(encoding="utf-8"))
    ss_list = updated_settings["hooks"]["SessionStart"]
    assert user_hook in ss_list
    assert v15_ss not in ss_list
    assert len(ss_list) == 2

    updated_codex = json.loads(codex_hooks.read_text(encoding="utf-8"))
    assert updated_codex["hooks"] == {}




def test_b2_install_adds_async_instructions_loaded_and_doctor_shows_usage(isolated_env):
    from brain_eleven.runtime.measure import measure
    from brain_eleven.vault.standard_usage import record_usage

    vault, home, _ = isolated_env
    install(vault, home=home, set_default=False)
    loaded = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    entry = loaded["hooks"]["InstructionsLoaded"][0]["hooks"][0]
    assert entry["async"] is True
    assert "InstructionsLoaded" in entry["args"]
    assert "async" not in loaded["hooks"]["SessionStart"][0]["hooks"][0]

    record_usage(vault, "injected", "roblox-sahne", source="hook", client="claude")
    record_usage(vault, "read", "roblox-sahne", source="orchestra")
    report = doctor(vault, home=home)
    assert report["status"] == "READY"
    assert report["standard_usage"]["lines"] == [
        "roblox-sahne: 1 enjeksiyon, 0 okuma, 0 kural yüklemesi, 0 deneme (orchestra: 1 okuma)"
    ]
    snap = measure(vault, home=home, save=False)
    assert snap["standard_usage"]["events_total"] == 2


def test_b12_install_codex_hooks_idempotent_uninstall_and_doctor(isolated_env, capsys):
    from brain_eleven.runtime.install import CODEX_EVENTS
    from brain_eleven.vault.hooks import dispatch_hook

    vault, home, _ = isolated_env
    codex_hooks = home / ".codex" / "hooks.json"
    codex_hooks.parent.mkdir(parents=True)
    user_hook = {"hooks": [{"type": "command", "command": "echo user-codex"}]}
    codex_hooks.write_text(json.dumps({"description": "mine", "hooks": {"Stop": [user_hook]}}), encoding="utf-8")

    assert main(["--vault", str(vault), "install", "--home", str(home), "--no-default", "--client", "codex"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["clients"] == ["codex"] and "/hooks" in res["codex_trust"]
    assert not (home / ".claude" / "settings.json").exists()  # only Codex was asked for

    doc = json.loads(codex_hooks.read_text(encoding="utf-8"))
    assert doc["description"] == "mine"
    assert set(doc["hooks"]) == set(CODEX_EVENTS)
    assert user_hook in doc["hooks"]["Stop"] and len(doc["hooks"]["Stop"]) == 2
    for event in CODEX_EVENTS:
        handler = [g for g in doc["hooks"][event] if g != user_hook][0]["hooks"][0]
        assert handler["type"] == "command" and "args" not in handler
        assert "--client codex" in handler["command"] and f"--event {event}" in handler["command"]
        assert handler["timeout"] <= 3
    assert "PostToolUse" not in doc["hooks"] and "InstructionsLoaded" not in doc["hooks"]

    # A second install leaves the file untouched.
    before = codex_hooks.read_bytes()
    mtime = codex_hooks.stat().st_mtime_ns
    install(vault, home=home, clients=("codex",), set_default=False)
    assert codex_hooks.read_bytes() == before and codex_hooks.stat().st_mtime_ns == mtime

    # Doctor: installed but never ran -> ask for /hooks trust; after a Codex run it shows last_seen.
    install(vault, home=home, set_default=False)  # Claude too, so doctor can be READY
    rep = doctor(vault, home=home)
    assert rep["clients"]["codex"]["configured"] is True and rep["clients"]["codex"]["last_seen"] is None
    assert any("/hooks" in a for a in rep["advice"])
    dispatch_hook(vault, "codex", "SessionStart", {"session_id": "s", "cwd": str(home)})
    rep = doctor(vault, home=home)
    assert rep["clients"]["codex"]["last_seen"] and not any("/hooks" in a for a in rep["advice"])
    assert rep["status"] == "READY"

    uninstall(vault, home=home)
    restored = json.loads(codex_hooks.read_text(encoding="utf-8"))
    assert restored == {"description": "mine", "hooks": {"Stop": [user_hook]}}


def _ag_summary(vault, home):
    from brain_eleven.vault.doctor import format_doctor_summary

    return format_doctor_summary(doctor(vault, home=home))


def test_doctor_antigravity_missing_file_changes_nothing_and_no_suggestion_without_gemini(isolated_env):
    vault, home, _ = isolated_env
    install(vault, home=home, set_default=False)
    result = doctor(vault, home=home)
    assert result["clients"]["antigravity"]["state"] == "eksik"
    assert result["status"] == "READY"
    assert result["advice"] == []
    summary = _ag_summary(vault, home)
    assert "Antigravity" not in summary
    assert not (home / ".gemini").exists()


def test_doctor_antigravity_gemini_cli_alone_is_not_antigravity(isolated_env):
    vault, home, _ = isolated_env
    install(vault, home=home, set_default=False)
    (home / ".gemini" / "config").mkdir(parents=True)
    assert "install --client antigravity" not in _ag_summary(vault, home)


def test_doctor_antigravity_missing_entry_with_antigravity_in_use_suggests_install(isolated_env):
    vault, home, _ = isolated_env
    install(vault, home=home, set_default=False)
    (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
    result = doctor(vault, home=home)
    assert result["clients"]["antigravity"]["state"] == "eksik"
    assert result["advice"] == []
    summary = _ag_summary(vault, home)
    assert "Antigravity hook'ları: eksik" in summary
    assert "install --client antigravity" in summary


def test_doctor_antigravity_installed_state(isolated_env):
    vault, home, _ = isolated_env
    install(vault, home=home, clients=("claude", "antigravity"))
    result = doctor(vault, home=home)
    assert result["clients"]["antigravity"]["state"] == "kurulu"
    assert result["advice"] == []
    summary = _ag_summary(vault, home)
    assert "Antigravity hook'ları: kurulu" in summary
    assert "install --client antigravity" not in summary


def test_doctor_antigravity_broken_json_and_modified_entry_are_bozuk_and_untouched(isolated_env):
    from brain_eleven.runtime import antigravity_hook as ag

    vault, home, _ = isolated_env
    install(vault, home=home, clients=("claude", "antigravity"))
    path = ag.hooks_path(home)

    path.write_text("{ not json", encoding="utf-8")
    before = path.read_bytes()
    result = doctor(vault, home=home)
    assert result["clients"]["antigravity"]["state"] == "dosya_bozuk"
    assert any(str(path) in a for a in result["advice"])
    summary = _ag_summary(vault, home)
    assert "Antigravity hook'ları: hooks.json okunamıyor" in summary and str(path) in summary
    # install refuses such a file, so it must not be the advice
    assert "install --client antigravity" not in summary + " ".join(result["advice"])
    assert path.read_bytes() == before

    path.write_text("[1, 2]", encoding="utf-8")
    before = path.read_bytes()
    assert doctor(vault, home=home)["clients"]["antigravity"]["state"] == "dosya_bozuk"
    assert path.read_bytes() == before

    doc = {"strict-engineering": {"x": 1}, ag.ENTRY_NAME: {"SessionStart": []}}
    path.write_text(json.dumps(doc), encoding="utf-8")
    before = path.read_bytes()
    assert doctor(vault, home=home)["clients"]["antigravity"]["state"] == "bozuk"
    assert path.read_bytes() == before


def test_doctor_antigravity_user_fields_disabled_and_other_vault_are_not_bozuk(isolated_env, tmp_path):
    from brain_eleven.runtime import antigravity_hook as ag

    vault, home, _ = isolated_env
    install(vault, home=home, clients=("claude", "antigravity"))
    path = ag.hooks_path(home)
    original = path.read_text(encoding="utf-8")

    def state_after(change):
        doc = json.loads(original)
        change(doc[ag.ENTRY_NAME])
        path.write_text(json.dumps(doc), encoding="utf-8")
        result = doctor(vault, home=home)
        summary = _ag_summary(vault, home)
        asks = "install --client antigravity" in summary or any("Antigravity" in a for a in result["advice"])
        return result["clients"]["antigravity"]["state"], summary, asks

    def user_fields(entry):
        entry["note"] = "x"
        entry["Stop"][0]["timeout"] = 30
        entry["Stop"].append({"type": "command", "command": "echo benim"})

    state, _, asks = state_after(user_fields)
    assert (state, asks) == ("kurulu", False)
    state, summary, asks = state_after(lambda e: e.update(enabled=False))
    assert (state, asks) == ("kapali", False) and "Antigravity hook'ları: kurulu, sen kapatmışsın" in summary
    state, _, asks = state_after(lambda e: e["Stop"][0].update(command=e["Stop"][0]["command"].replace("launcher.py", "eski/launcher.py")))
    assert (state, asks) == ("bozuk", True)
    state, _, asks = state_after(lambda e: e.pop("PreInvocation"))
    assert (state, asks) == ("bozuk", True)

    other = tmp_path / "kasa2"
    init_vault(other)
    install(other, home=home, clients=("antigravity",), set_default=False)
    assert doctor(vault, home=home)["clients"]["antigravity"]["state"] == "baska_kasa"
    summary = _ag_summary(vault, home)
    assert "Antigravity hook'ları: başka bir kasaya bağlı" in summary and "install --client antigravity" not in summary


def test_doctor_antigravity_state_does_not_depend_on_the_running_python(isolated_env, tmp_path, monkeypatch):
    from brain_eleven.runtime import antigravity_hook as ag
    from brain_eleven.runtime import install as install_module

    vault, home, _ = isolated_env
    python = tmp_path / "Py thon" / "python.exe"
    python.parent.mkdir()
    python.write_text("")
    with monkeypatch.context() as patch:
        patch.setattr(install_module, "hook_python", lambda: str(python))
        ag.install_hooks(vault, home=home)
    assert ag.entry_state(vault, home=home) == "kurulu"
    python.unlink()  # that Python was removed: the hook cannot run any more
    assert ag.entry_state(vault, home=home) == "bozuk"


def test_install_says_the_entry_stays_disabled(isolated_env):
    from brain_eleven.runtime import antigravity_hook as ag

    vault, home, _ = isolated_env
    assert "uyari" not in ag.install_hooks(vault, home=home)
    path = ag.hooks_path(home)
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc[ag.ENTRY_NAME]["enabled"] = False
    path.write_text(json.dumps(doc), encoding="utf-8")
    for _ in range(2):
        assert "enabled" in install(vault, home=home, clients=("antigravity",), set_default=False)["antigravity"]["uyari"]


def test_cli_uninstall_with_broken_antigravity_file_still_removes_claude_and_codex(isolated_env, capsys):
    from brain_eleven.runtime import antigravity_hook as ag

    vault, home, _ = isolated_env
    install(vault, home=home, clients=("claude", "codex", "antigravity"), set_default=False)
    path = ag.hooks_path(home)
    for broken in ("", "{bozuk"):
        path.write_text(broken, encoding="utf-8")
        assert main(["--vault", str(vault), "uninstall", "--home", str(home)]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["status"] == "UNINSTALLED" and out["antigravity"]["status"] == "ERROR"
        assert path.read_text(encoding="utf-8") == broken
    for client_file in (home / ".claude" / "settings.json", home / ".codex" / "hooks.json"):
        assert "launcher.py" not in client_file.read_text(encoding="utf-8")


def test_cli_install_with_broken_antigravity_file_installs_nothing(isolated_env, capsys):
    from brain_eleven.runtime import antigravity_hook as ag

    vault, home, _ = isolated_env
    path = ag.hooks_path(home)
    path.parent.mkdir(parents=True)
    path.write_text("", encoding="utf-8")
    assert main(["--vault", str(vault), "install", "--home", str(home), "--client", "claude", "--client", "antigravity"]) == 2
    assert path.read_text(encoding="utf-8") == "" and not (home / ".claude").exists()


def test_cli_install_antigravity_keeps_foreign_entry_and_uninstall_removes_only_own(isolated_env, capsys):
    from brain_eleven.runtime import antigravity_hook as ag

    vault, home, _ = isolated_env
    v, h = str(vault), str(home)
    path = ag.hooks_path(home)
    path.parent.mkdir(parents=True)
    foreign = {"x": 1, "SessionStart": []}
    path.write_text(json.dumps({"strict-engineering": foreign}), encoding="utf-8")
    assert main(["--vault", v, "install", "--home", h, "--client", "claude", "--client", "antigravity"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["clients"] == ["claude", "antigravity"]
    assert "antigravity" in out
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert ag.ENTRY_NAME in doc
    assert doc["strict-engineering"] == foreign
    claude = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert claude["hooks"]

    assert main(["--vault", v, "uninstall", "--home", h]) == 0
    capsys.readouterr()
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert ag.ENTRY_NAME not in doc
    assert doc["strict-engineering"] == foreign


def test_cli_install_without_client_does_not_create_antigravity_hooks(isolated_env, capsys):
    from brain_eleven.runtime import antigravity_hook as ag

    vault, home, _ = isolated_env
    assert main(["--vault", str(vault), "install", "--home", str(home)]) == 0
    capsys.readouterr()
    assert not ag.hooks_path(home).exists()


def test_cli_install_antigravity_then_doctor_reports_kurulu(isolated_env, capsys):
    vault, home, _ = isolated_env
    assert main(["--vault", str(vault), "install", "--home", str(home), "--client", "antigravity"]) == 0
    capsys.readouterr()
    assert doctor(vault, home=home)["clients"]["antigravity"]["state"] == "kurulu"


def _edit(path, change):
    doc = json.loads(path.read_text(encoding="utf-8"))
    change(doc)
    path.write_text(json.dumps(doc), encoding="utf-8")


def _set_timeouts(doc):
    for groups in doc["hooks"].values():
        for group in groups:
            for handler in group["hooks"]:
                handler["timeout"] = 10


def _brain_count(path):
    doc = json.loads(path.read_text(encoding="utf-8"))
    return {
        event: sum("launcher.py" in json.dumps(h) for g in groups for h in g["hooks"])
        for event, groups in doc.get("hooks", {}).items()
    }


@pytest.mark.parametrize("gone", ["python", "launcher"])
def test_doctor_sees_a_hook_whose_python_or_launcher_is_gone(isolated_env, tmp_path, monkeypatch, gone):
    from brain_eleven.runtime import install as mod

    vault, home, _ = isolated_env
    clients = ("claude", "codex")
    with monkeypatch.context() as patch:
        if gone == "python":
            patch.setattr(mod, "hook_python", lambda: str(tmp_path / "Eski Python" / "python.exe"))
        else:
            patch.setattr(mod, "__file__", str(tmp_path / "eski depo" / "brain_eleven" / "runtime" / "install.py"))
        install(vault, home=home, clients=clients, set_default=False)
    rep = doctor(vault, home=home)
    assert rep["status"] == "ATTENTION"
    assert not rep["clients"]["claude"]["configured"] and not rep["clients"]["codex"]["configured"]
    install(vault, home=home, clients=clients, set_default=False)
    rep = doctor(vault, home=home)
    assert rep["clients"]["claude"]["configured"] and rep["clients"]["codex"]["configured"]


def test_a_hand_changed_own_hook_is_neither_doubled_nor_left_behind(isolated_env, tmp_path):
    vault, home, _ = isolated_env
    other = tmp_path / "vault2"  # its path starts like this vault's path
    init_vault(other)
    clients = ("claude", "codex")
    files = [home / ".claude" / "settings.json", home / ".codex" / "hooks.json"]
    install(other, home=home, clients=clients, set_default=False)
    foreign = {"type": "command", "command": "node C:/arac/launcher.py --vault x"}
    for path in files:
        _edit(path, lambda doc: doc["hooks"]["Stop"].insert(0, {"hooks": [foreign]}))
    before = [json.loads(p.read_text(encoding="utf-8")) for p in files]

    install(vault, home=home, clients=clients, set_default=False)
    shared = {"type": "command", "command": "echo ortak"}
    for path in files:
        _edit(path, _set_timeouts)
        _edit(path, lambda doc: doc["hooks"]["Stop"][-1]["hooks"].append(shared))  # another tool in our group
    assert doctor(vault, home=home)["clients"]["claude"]["configured"]  # a longer timeout is not a broken hook

    install(vault, home=home, clients=clients, set_default=False)
    for path in files:
        assert _brain_count(path)["SessionStart"] == 2  # one for each vault

    for path in files:
        _edit(path, _set_timeouts)
    uninstall(vault, home=home)
    for path, old in zip(files, before):
        _set_timeouts(old)
        left = json.loads(path.read_text(encoding="utf-8"))
        assert left["hooks"]["Stop"].pop() == {"hooks": [{**shared, "timeout": 10}]}
        assert left == old


@pytest.mark.parametrize("shape", ["'{py}' '{launcher}' '--vault' '{vault}' '--client' 'codex' '--event' 'Stop'",
                                   'python "{launcher}" --vault "{vault}" --client codex --event Stop'])
def test_hook_commands_of_older_versions_are_replaced(isolated_env, tmp_path, shape):
    vault, home, _ = isolated_env
    other = tmp_path / "baska kasa"
    hooks_file = home / ".codex" / "hooks.json"
    hooks_file.parent.mkdir(parents=True)

    def old(folder):
        text = shape.format(py="C:/Eski Python/pythonw.exe", launcher="C:/eski depo/brain_eleven/runtime/launcher.py", vault=folder)
        return {"hooks": [{"type": "command", "command": ("& " if os.name == "nt" and text[0] == "'" else "") + text}]}

    hooks_file.write_text(json.dumps({"hooks": {"Stop": [old(vault), old(other)]}}), encoding="utf-8")
    install(vault, home=home, clients=("codex",), set_default=False)
    assert _brain_count(hooks_file)["Stop"] == 2  # the other vault's old hook and our new one
    uninstall(vault, home=home)
    assert json.loads(hooks_file.read_text(encoding="utf-8"))["hooks"]["Stop"] == [old(other)]


def test_install_removes_a_bom_so_doctor_is_satisfied(isolated_env):
    vault, home, _ = isolated_env
    install(vault, home=home, set_default=False)
    settings = home / ".claude" / "settings.json"
    settings.write_bytes(b"\xef\xbb\xbf" + settings.read_bytes())
    assert not doctor(vault, home=home)["clients"]["claude"]["configured"]
    install(vault, home=home, set_default=False)
    assert doctor(vault, home=home)["clients"]["claude"]["configured"]


@pytest.mark.parametrize("damaged", ['{"clients": {"claude"', "[]", '{"clients": null}'])
def test_a_damaged_manifest_stops_neither_install_nor_uninstall(isolated_env, damaged):
    vault, home, _ = isolated_env
    settings, codex = home / ".claude" / "settings.json", home / ".codex" / "hooks.json"
    settings.parent.mkdir(parents=True)
    codex.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"theme": "dark", "hooks": {"Stop": [{"hooks": [{"command": "echo benim"}]}]}}), encoding="utf-8")
    codex.write_text('{"hooks":  {"Stop": []}}', encoding="utf-8")
    codex_bytes = codex.read_bytes()
    before = json.loads(settings.read_text(encoding="utf-8"))
    manifest = state_dir_for_vault(vault) / "installation.json"

    install(vault, home=home, set_default=False)
    _edit(settings, _set_timeouts)
    manifest.write_text(damaged, encoding="utf-8")
    install(vault, home=home, set_default=False)
    assert set(_brain_count(settings).values()) == {1}
    assert doctor(vault, home=home)["clients"]["claude"]["configured"]

    if damaged.endswith("null}"):
        return  # readable JSON without records: nothing is known to be installed
    manifest.write_text(damaged, encoding="utf-8")
    uninstall(vault, home=home)
    _set_timeouts(before)
    assert json.loads(settings.read_text(encoding="utf-8")) == before
    assert codex.read_bytes() == codex_bytes  # nothing of ours in it: not even reformatted
    assert not any((home / ".claude" / "skills" / name).exists() for name in SKILLS)


def test_a_replaced_note_is_not_a_topic_conflict(isolated_env):
    vault, home, _ = isolated_env
    for name, extra in (("eski", {}), ("yeni", {"yerine": ["[[Bilgi/Kavramlar/eski]]"]})):
        note_create(
            vault, f"Bilgi/Kavramlar/{name}.md", f"# Bilet {name}\n\n{name} fiyat\n",
            frontmatter={"type": "decision", "topic": "bilet", **extra}, allow_similar=True,
        )
    assert doctor(vault, home=home)["quality"]["conflicts"] == []
