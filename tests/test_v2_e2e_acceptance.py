"""End-to-end acceptance tests for Brain-Eleven v2 (Stages 7 & 8)."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import tomllib

import pytest

from brain_eleven.__main__ import main
from brain_eleven.projects.registry import ProjectRegistry
from brain_eleven.runtime.install import install
from brain_eleven.vault import (
    MAX_SESSION_START_CHARS,
    VaultSafetyError,
    build_query_context,
    companion_compact,
    dispatch_hook,
    doctor,
    ensure_project_companion_files,
    init_vault,
    note_create,
    note_edit,
    note_read,
    parse_note,
    standard_init,
    standard_list,
    standard_record,
    state_dir_for_vault,
    sync_vault,
    task_create,
    write_learning,
    write_receipt,
)


@pytest.fixture()
def v2_env(tmp_path, monkeypatch):
    state_root = tmp_path / "b11_state"
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(state_root))
    vault = tmp_path / "Brain-Eleven-Kasa"
    home = tmp_path / "home"
    proj_a = tmp_path / "ProjeA"
    proj_b = tmp_path / "ProjeB"
    home.mkdir()
    proj_a.mkdir()
    proj_b.mkdir()

    init_vault(vault)
    install(vault, home=home, set_default=False)

    sd = state_dir_for_vault(vault)
    reg = ProjectRegistry(sd / "project-registry.json")
    reg.register(proj_a, project_label="ProjeA", proactive_capture=True)
    reg.register(proj_b, project_label="ProjeB", proactive_capture=True)
    ensure_project_companion_files(vault, "ProjeA")
    ensure_project_companion_files(vault, "ProjeB")
    return vault, home, proj_a, proj_b, sd


def _vault_hidden_or_runtime_files(vault: Path) -> list[str]:
    bad: list[str] = []
    for p in vault.rglob("*"):
        rel = p.relative_to(vault).as_posix()
        if any(part.startswith(".") for part in p.relative_to(vault).parts):
            bad.append(rel)
        elif p.is_file() and (p.suffix in {".sqlite", ".lock", ".json"}):
            bad.append(rel)
    return bad


def test_acceptance_criteria_two_project_continuity_compact_cross_project_and_zero_bloat(v2_env):
    vault, home, proj_a, proj_b, sd = v2_env

    # 1. Two-project continuity ("nerede kalmıştık, sırada ne var")
    task_create(vault, "API rate limit iyileştirmesi", project="ProjeA", priority="high")
    task_create(vault, "Canvas zoom düzeltmesi", project="ProjeB", priority="high")
    write_receipt(
        vault,
        "ProjeA auth middleware tamamlandı",
        project="ProjeA",
        next_step="Load test çalıştırılacak",
        sources=["src/auth.py"],
        client="claude",
    )
    write_receipt(
        vault,
        "ProjeB sahne yöneticisi eklendi",
        project="ProjeB",
        next_step="FPS profili alınacak",
        sources=["src/scene.py"],
        client="claude",
    )
    ls = note_read(vault, "Projeler/ProjeA/Last-Session.md")
    cards = [
        "## 2026-10-01 · ProjeA\nİlk kart eski.\n" + ("detay " * 300),
        "## 2026-10-15 · ProjeA\nİkinci kart eski.\n" + ("satır " * 550),
        "## 2026-12-02 · ProjeA\nAuth middleware bitti, sırada load test var.",
        "## 2026-12-02 · ProjeA\nLoad test hazırlığı tamamlandı.",
    ]
    note_edit(vault, "Projeler/ProjeA/Last-Session.md", expected_hash=ls["sha256"], append="\n\n".join(cards))

    ls_b = note_read(vault, "Projeler/ProjeB/Last-Session.md")
    note_edit(
        vault,
        "Projeler/ProjeB/Last-Session.md",
        expected_hash=ls_b["sha256"],
        append="## 2026-12-02 · ProjeB\nSahne yöneticisi bitti, sırada FPS profili var.",
    )

    # Private project note must never leak into UserPromptSubmit or cross-project queries
    note_create(
        vault,
        "Projeler/ProjeA/gizli-mimari.md",
        content="ProjeA sadece Postgres shard kullanır.",
        frontmatter={"type": "decision", "project": "ProjeA", "visibility": "private"},
    )

    ss_a = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-a", "cwd": str(proj_a)})
    ss_b = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-b", "cwd": str(proj_b)})
    ctx_a = ss_a["hookSpecificOutput"]["additionalContext"]
    ctx_b = ss_b["hookSpecificOutput"]["additionalContext"]
    assert 0 < len(ctx_a) <= MAX_SESSION_START_CHARS
    assert 0 < len(ctx_b) <= MAX_SESSION_START_CHARS
    assert "API rate limit iyileştirmesi" in ctx_a and "Load test çalıştırılacak" in ctx_a
    assert "Canvas zoom düzeltmesi" in ctx_b and "FPS profili alınacak" in ctx_b
    assert "Auth middleware bitti" not in ctx_b

    # 2. Compact & PreCompact recovery (SessionStart already auto-compacted ProjeA or explicit companion_compact keeps it compacted)
    assert (vault / "Arşiv" / "ProjeA-Last-Session-2026-10.md").is_file()
    comp = companion_compact(vault, max_chars=3000, keep_sections=2)
    assert comp["status"] in {"COMPACTED", "UNCHANGED"}

    pc = dispatch_hook(
        vault,
        "claude",
        "PreCompact",
        {"session_id": "s-a", "cwd": str(proj_a), "summary": "ProjeA testleri %90 bitti"},
    )
    assert "PreCompact" in pc.get("systemMessage", "")
    assert list((sd / "fallback-cards").glob("*.json"))

    ss_after = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-a-2", "cwd": str(proj_a)})
    ctx_after = ss_after["hookSpecificOutput"]["additionalContext"]
    assert "Auth middleware bitti" in ctx_after
    assert len(ctx_after) <= MAX_SESSION_START_CHARS

    # 3. Cross-project general knowledge written in ProjeA is found from ProjeB
    write_learning(
        vault,
        "Windows SQLite Kilit Kapanışı",
        "Python sqlite3 bağlamında with closing(sqlite3.connect(...)) kullanılmazsa WinError 32 oluşabilir.",
        project="ProjeA",
        tags=["windows", "sqlite"],
    )
    up_b = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-b", "cwd": str(proj_b), "prompt": "Windows üzerinde WinError 32 sqlite kilit hatası"},
    )
    up_ctx = up_b["hookSpecificOutput"]["additionalContext"]
    assert "Windows SQLite Kilit Kapanışı" in up_ctx

    # Private note stays excluded even when queried directly from ProjeB
    up_priv = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-b-priv", "cwd": str(proj_b), "prompt": "ProjeA Postgres shard"},
    )
    priv_ctx = (up_priv.get("hookSpecificOutput") or {}).get("additionalContext", "")
    assert "Postgres shard" not in priv_ctx

    # 4. Zero approval queue / hidden files inside vault
    assert _vault_hidden_or_runtime_files(vault) == []

    # 5. Zero third-party dependencies declared in pyproject.toml
    repo_root = Path(__file__).resolve().parents[1]
    proj_toml = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    assert proj_toml["project"]["dependencies"] == []

    # 6. Doctor READY + Obsidian Markdown validity
    doc = doctor(vault, home=home)
    assert doc["status"] == "READY"
    assert doc["stdlib_only"] is True
    assert doc["quality"]["broken_links_count"] == 0
    for md in vault.rglob("*.md"):
        fm, _ = parse_note(md.read_text(encoding="utf-8-sig"))
        assert isinstance(fm, dict)


def test_stage8_standards_vault_foundation_and_cli(v2_env, capsys):
    vault, _, _, _, _ = v2_env

    assert main(
        [
            "--vault",
            str(vault),
            "standard-init",
            "React Kart Bileşeni",
            "--domain",
            "frontend",
            "--reference",
            "docs/ref/card.png",
            "--summary",
            "Temiz 8pt grid ve erişilebilir kontrast",
        ]
    ) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["status"] == "CREATED"
    slug = created["slug"]
    assert slug == "react-kart-bileseni"
    assert (vault / created["card_path"]).is_file()
    assert (vault / created["trials_path"]).is_file()
    assert (vault / created["tools_dir"]).is_dir()

    # Baseline without_card trial
    assert main(
        [
            "--vault",
            str(vault),
            "standard-record",
            slug,
            "--outcome",
            "Boşluk oranları tutarsız",
            "--mode",
            "without_card",
            "--tokens",
            "2100",
            "--turns",
            "4",
        ]
    ) == 0
    rec1 = json.loads(capsys.readouterr().out)
    assert rec1["status"] == "RECORDED" and rec1["card_updated"] is False

    # Card-guided trial with diff_note updates both Denemeler.md and Kart.md
    assert main(
        [
            "--vault",
            str(vault),
            "standard-record",
            slug,
            "--outcome",
            "Tüm ızgara ve kontrast kontrolleri geçti",
            "--feedback",
            "İlk sürümde başarılı",
            "--mode",
            "with_card",
            "--tokens",
            "1150",
            "--turns",
            "2",
            "--diff-note",
            "Başlık hiyerarşisinde min-height sabitlemesi zorunlu tutulmalı",
        ]
    ) == 0
    rec2 = json.loads(capsys.readouterr().out)
    assert rec2["status"] == "RECORDED" and rec2["card_updated"] is True

    card = note_read(vault, created["card_path"])
    assert "## Öğrenilen Farklar" in card["body"]
    assert "min-height sabitlemesi" in card["body"]

    assert main(["--vault", str(vault), "standard-list"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["count"] == 1
    assert listed["standards"][0]["trials_count"] == 2

    # Indexed and discoverable via query context
    sync_vault(vault)
    ctx = build_query_context(vault, "React Kart kontrast min-height")
    assert any(item["rel_path"] == created["card_path"] for item in ctx["hits"])

    # Negative & edge-case checks for standards
    with pytest.raises(VaultSafetyError):
        standard_init(vault, "Gizli", summary="OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwxyz123456")
    with pytest.raises(ValueError):
        standard_init(vault, "!!!")
    with pytest.raises(FileNotFoundError):
        standard_record(vault, "olmayan-standart", outcome="yok")
    with pytest.raises(ValueError):
        standard_record(vault, slug, outcome="bad", mode="invalid_mode")
    with pytest.raises(ValueError):
        standard_record(vault, slug, outcome="bad", tokens=-1)
    assert len(standard_list(vault)["standards"]) == 1


def test_stage7_kur_ps1_and_web_clipper_template():
    repo_root = Path(__file__).resolve().parents[1]
    clipper = json.loads((repo_root / "templates" / "obsidian" / "beyne-at.json").read_text(encoding="utf-8"))
    assert clipper["path"] == "Gelen"
    prop_names = {p["name"] for p in clipper["properties"]}
    assert {"type", "kind", "source", "captured_at", "status"} <= prop_names

    kur = repo_root / "kur.ps1"
    kur_text = kur.read_text(encoding="utf-8")
    assert "$Kasa" in kur_text and "$Guncelle" in kur_text
    assert "requirements.txt" not in kur_text and "request_service" not in kur_text

    ps_exe = shutil.which("pwsh") or shutil.which("powershell")
    if ps_exe is None:
        pytest.skip("PowerShell not installed on this platform")

    kur_escaped = str(kur).replace("'", "''")
    cmd = (
        "$t=$null;$e=$null;"
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{kur_escaped}',[ref]$t,[ref]$e);"
        "if($e.Count -gt 0){$e|ForEach-Object{Write-Error $_};exit 1}"
    )
    proc = subprocess.run([ps_exe, "-NoProfile", "-Command", cmd], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
