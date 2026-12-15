"""B50-B53: a mistyped or moved vault is reported, not hidden; reinstalling on a moved vault takes the old install over."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.install import install, uninstall
from brain_eleven.vault import init_vault
from brain_eleven.vault.doctor import doctor, format_doctor_summary
from brain_eleven.vault.hooks import dispatch_hook
from brain_eleven.vault.paths import state_dir_for_vault


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)


def _run(capsys, *args):
    code = main(list(args))
    return code, capsys.readouterr().out


def test_b50_commands_refuse_a_path_that_is_not_a_vault(tmp_path, capsys):
    plain = tmp_path / "duz-klasor"
    plain.mkdir()
    for folder, words in ((tmp_path / "yok", "not found"), (plain, "Not a Brain-Eleven vault")):
        for args in (("search", "x"), ("yakala", "ekle", "merhaba"), ("sync",), ("recap",)):
            code, out = _run(capsys, "--vault", str(folder), *args)
            assert code == 2, args
            assert words in json.loads(out)["error"]
    # Nothing was written into the plain folder, and the missing one was not created.
    assert list(plain.iterdir()) == []
    assert not (tmp_path / "yok").exists()

    # A real vault still works, and the setup and report commands still run on any path.
    vault = tmp_path / "Kasa"
    init_vault(vault)
    assert _run(capsys, "--vault", str(vault), "search", "x")[0] == 0
    assert _run(capsys, "--vault", str(tmp_path / "yok"), "doctor")[0] in (0, 1)


def test_b52_hook_records_a_missing_vault_and_stays_fail_open(tmp_path):
    gone = tmp_path / "tasindi"
    payload = {"hook_event_name": "SessionStart", "session_id": "s", "cwd": str(tmp_path), "source": "startup"}
    assert dispatch_hook(gone, "claude", "SessionStart", payload) == {}
    last = json.loads((state_dir_for_vault(gone) / "last-hook.json").read_text(encoding="utf-8"))
    assert last["status"] == "ERROR" and last["error"] == "VaultMissing"
    assert not gone.exists()

    vault = tmp_path / "Kasa"
    init_vault(vault)
    dispatch_hook(vault, "claude", "SessionStart", payload)
    last = json.loads((state_dir_for_vault(vault) / "last-hook.json").read_text(encoding="utf-8"))
    assert last["status"] == "OK"


def test_b51_doctor_on_a_gone_vault_points_to_moving_not_to_a_new_empty_vault(tmp_path):
    gone = tmp_path / "tasindi"
    dispatch_hook(gone, "claude", "SessionStart", {"session_id": "s", "cwd": str(tmp_path)})
    result = doctor(gone, home=tmp_path / "home")
    assert result["vault"]["exists"] is False
    text = format_doctor_summary(result)
    assert "(klasör bulunamadı)" in text
    assert "Kasa klasörü bulunamadı. Taşıdıysan" in text and "install" in text
    assert "Son hook: kasayı bulamadı" in text
    assert not gone.exists()

    # An existing folder that only lacks vault folders keeps the old init-vault step.
    empty = tmp_path / "bos"
    empty.mkdir()
    text = format_doctor_summary(doctor(empty, home=tmp_path / "home"))
    assert "Kasa klasörlerini oluştur" in text and "Taşıdıysan" not in text


def _hook_vaults(settings: Path) -> dict[str, list[str]]:
    doc = json.loads(settings.read_text(encoding="utf-8"))
    out: dict[str, list[str]] = {}
    for event, groups in doc.get("hooks", {}).items():
        for group in groups:
            for handler in group["hooks"]:
                out.setdefault(event, []).append(json.dumps(handler))
    return out


def test_b53_install_on_a_moved_vault_takes_the_old_install_over(tmp_path, capsys):
    home = tmp_path / "home"
    settings = home / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    user_hook = {"hooks": [{"type": "command", "command": "echo benim"}]}
    settings.write_text(json.dumps({"hooks": {"SessionStart": [user_hook]}}), encoding="utf-8")
    old, new = tmp_path / "Eski", tmp_path / "Yeni"
    install(old, home=home, clients=("claude", "codex"))
    code_dir = tmp_path / "kod"
    code_dir.mkdir()
    assert main(["--vault", str(old), "project", "add", str(code_dir), "--label", "Oyun"]) == 0
    capsys.readouterr()

    old.rename(new)
    res = install(new, home=home, clients=("claude", "codex"))
    assert res["previous_vault"] == {"path": str(old), "projects_carried": True}
    assert res["skills_skipped_modified"] == []

    hooks = _hook_vaults(settings)
    assert hooks["SessionStart"][0] == json.dumps(user_hook["hooks"][0])
    for event, handlers in hooks.items():
        brain = [h for h in handlers if "launcher.py" in h]
        assert len(brain) == 1, event
        handler = json.loads(brain[0])
        words = [str(handler.get("command", ""))] + [str(x) for x in handler.get("args", [])]
        assert any(str(new) in w for w in words), event
        assert not any(str(old) == w or f"{old} " in w for w in words), event
    codex = json.loads((home / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    for event, groups in codex["hooks"].items():
        assert len([h for g in groups for h in g["hooks"]]) == 1, event
    skill = (home / ".claude" / "skills" / "beyin-doktor" / "SKILL.md").read_text(encoding="utf-8")
    assert str(new.resolve()) in skill and str(old.resolve()) not in skill

    code, out = _run(capsys, "--vault", str(new), "project", "liste")
    assert [p["project_label"] for p in json.loads(out)["projects"]] == ["Oyun"]

    uninstall(new, home=home)
    assert _hook_vaults(settings) == {"SessionStart": [json.dumps(user_hook["hooks"][0])]}


def test_b53_a_second_vault_that_still_exists_does_not_inherit_projects(tmp_path, capsys):
    home = tmp_path / "home"
    first, second = tmp_path / "Bir", tmp_path / "Iki"
    install(first, home=home)
    code_dir = tmp_path / "kod"
    code_dir.mkdir()
    assert main(["--vault", str(first), "project", "add", str(code_dir)]) == 0
    capsys.readouterr()
    res = install(second, home=home)
    assert res["previous_vault"]["projects_carried"] is False
    code, out = _run(capsys, "--vault", str(second), "project", "liste")
    assert json.loads(out)["count"] == 0
    # The same vault again is not a takeover.
    assert "previous_vault" not in install(second, home=home)
    # --no-default installs leave the default install alone.
    third = tmp_path / "Uc"
    assert "previous_vault" not in install(third, home=home, set_default=False)
