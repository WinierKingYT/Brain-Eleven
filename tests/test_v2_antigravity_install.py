"""install()/uninstall() own the Antigravity hooks.json entry; nothing else in the file changes."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime import antigravity_hook
from brain_eleven.runtime import install as install_module
from brain_eleven.runtime.install import install, uninstall
from brain_eleven.vault.init_vault import init_vault

EVENTS = ("SessionStart", "PreInvocation", "Stop")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    vault = tmp_path / "vault"
    home = tmp_path / "home"
    home.mkdir()
    init_vault(vault)
    return vault, home


def _hooks(home):
    return home / ".gemini" / "config" / "hooks.json"


def _seed(home, doc="default"):
    path = _hooks(home)
    path.parent.mkdir(parents=True)
    if doc == "default":
        doc = {
            "strict-engineering": {"PreInvocation": [{"type": "command", "command": "echo strict", "timeout": 5}]},
            "unknown_top": {"x": 1},
        }
    text = json.dumps(doc, indent=2)
    path.write_text(text, encoding="utf-8")
    return text


def _backups(home):
    return sorted(_hooks(home).parent.glob("hooks.json.brain-eleven-*.bak"))


def _claude_text(home):
    return (home / ".claude" / "settings.json").read_text(encoding="utf-8")


def test_install_keeps_other_entries_and_backs_up(env):
    vault, home = env
    original = _seed(home)
    result = install(vault, home=home, clients=("antigravity",))
    assert result["antigravity"]["status"] == "INSTALLED"
    assert "antigravity" in result["clients"]
    doc = json.loads(_hooks(home).read_text(encoding="utf-8"))
    assert doc["strict-engineering"] == json.loads(original)["strict-engineering"]
    assert doc["unknown_top"] == {"x": 1}
    entry = doc["brain-eleven"]
    assert set(entry) == set(EVENTS)
    for event in EVENTS:
        hook = entry[event][0]
        assert hook["type"] == "command" and "matcher" not in hook
        assert "--client antigravity" in hook["command"]
    backups = _backups(home)
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == original


def test_repeat_install_is_noop(env):
    vault, home = env
    _seed(home)
    install(vault, home=home, clients=("antigravity",))
    text = _hooks(home).read_text(encoding="utf-8")
    again = install(vault, home=home, clients=("antigravity",))
    assert again["antigravity"]["status"] == "UNCHANGED"
    assert _hooks(home).read_text(encoding="utf-8") == text
    assert len(_backups(home)) == 1


def test_uninstall_removes_only_own_entry(env):
    vault, home = env
    original = _seed(home)
    install(vault, home=home, clients=("antigravity",))
    result = uninstall(vault, home=home)
    assert result["antigravity"]["status"] == "REMOVED"
    assert json.loads(_hooks(home).read_text(encoding="utf-8")) == json.loads(original)


def test_uninstall_without_entry_adds_nothing(env):
    vault, home = env
    _seed(home)
    install(vault, home=home)
    assert "antigravity" not in uninstall(vault, home=home)


def test_bad_file_untouched_and_claude_uninstall_finishes(env):
    vault, home = env
    install(vault, home=home)
    assert "launcher.py" in _claude_text(home)
    bad = _seed(home, doc=[1])
    result = uninstall(vault, home=home)
    assert result["antigravity"]["status"] == "ERROR"
    assert _hooks(home).read_text(encoding="utf-8") == bad
    assert _backups(home) == []
    assert "launcher.py" not in _claude_text(home)


def test_bad_file_install_raises_and_is_untouched(env):
    vault, home = env
    bad = _seed(home, doc=[1])
    with pytest.raises(ValueError):
        install(vault, home=home, clients=("antigravity",))
    assert _hooks(home).read_text(encoding="utf-8") == bad
    assert _backups(home) == []


def test_default_install_only_claude(env):
    vault, home = env
    result = install(vault, home=home)
    assert "antigravity" not in result and result["clients"] == ["claude"]
    assert not (home / ".gemini").exists()
    assert "launcher.py" in _claude_text(home)


def test_cli_default_install_only_claude(env, capsys):
    vault, home = env
    main(["--vault", str(vault), "install", "--home", str(home)])
    assert not (home / ".gemini").exists()
    assert "launcher.py" in _claude_text(home)


def test_claude_and_antigravity_together(env):
    vault, home = env
    result = install(vault, home=home, clients=("claude", "antigravity"))
    assert result["clients"] == ["claude", "antigravity"]
    assert "launcher.py" in _claude_text(home)
    assert "brain-eleven" in json.loads(_hooks(home).read_text(encoding="utf-8"))


@pytest.mark.parametrize("text", ["", "{bozuk", "[]"])
def test_bad_file_stops_before_anything_is_installed(tmp_path, monkeypatch, text):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    vault, home = tmp_path / "vault", tmp_path / "home"
    _hooks(home).parent.mkdir(parents=True)
    _hooks(home).write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        install(vault, home=home, clients=("claude", "antigravity"))
    assert _hooks(home).read_text(encoding="utf-8") == text
    assert not (home / ".claude").exists() and not (tmp_path / "state").exists() and not vault.exists()


def test_reinstall_keeps_user_fields_in_own_entry(env):
    vault, home = env
    install(vault, home=home, clients=("antigravity",))
    doc = json.loads(_hooks(home).read_text(encoding="utf-8"))
    own = doc["brain-eleven"]
    own["enabled"] = False
    own["Stop"][0]["note"] = "x"
    own["Stop"][0]["command"] = own["Stop"][0]["command"].replace("launcher.py", "eski/launcher.py")
    own["Stop"].append({"type": "command", "command": "echo benim"})
    own["Baska"] = [{"type": "command", "command": "echo y"}]
    _hooks(home).write_text(json.dumps(doc), encoding="utf-8")
    install(vault, home=home, clients=("antigravity",))
    after = json.loads(_hooks(home).read_text(encoding="utf-8"))["brain-eleven"]
    assert after["enabled"] is False and after["Baska"] == own["Baska"]
    assert after["Stop"][0]["note"] == "x" and "eski" not in after["Stop"][0]["command"]
    assert after["Stop"][1:] == [{"type": "command", "command": "echo benim"}]


def test_uninstall_leaves_entry_of_another_vault(env, tmp_path):
    vault, home = env
    other = tmp_path / "R&D kasa"
    init_vault(other)
    install(vault, home=home)
    install(other, home=home, clients=("antigravity",), set_default=False)
    before = _hooks(home).read_text(encoding="utf-8")
    assert uninstall(vault, home=home)["antigravity"]["status"] == "OTHER_VAULT"
    assert _hooks(home).read_text(encoding="utf-8") == before
    assert uninstall(other, home=home)["antigravity"]["status"] == "REMOVED"
    assert "brain-eleven" not in json.loads(_hooks(home).read_text(encoding="utf-8"))


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe quoting")
@pytest.mark.parametrize("python_dir", ["duz", "Py thon", "Py&thon (x86)"])
@pytest.mark.parametrize("vault_name", ["duz", "Kasa Şığ & 100%", "R&D"])
def test_command_runs_through_cmd_exe(tmp_path, monkeypatch, python_dir, vault_name):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    vault = tmp_path / "kasalar" / vault_name
    init_vault(vault)
    venv = tmp_path / python_dir
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    python = venv / "Scripts" / "pythonw.exe"
    monkeypatch.setattr(install_module, "hook_python", lambda: str(python if python.is_file() else python.with_name("python.exe")))
    command = antigravity_hook._command(vault, "SessionStart")
    payload = json.dumps({"conversationId": "c", "cwd": str(tmp_path)}).encode()
    # As a host starts it: through cmd /c, through cmd /d /s /c "...", and directly.
    for line in (f"cmd.exe /c {command}", f'cmd.exe /d /s /c "{command}"', command):
        run = subprocess.run(line, input=payload, capture_output=True, cwd=tmp_path, timeout=60)
        assert run.returncode == 0, run.stderr
        assert "--client antigravity" in json.loads(run.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
