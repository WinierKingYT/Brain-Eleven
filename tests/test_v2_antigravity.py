"""Antigravity hook adapter tests."""

from __future__ import annotations

import io
import json
import subprocess
import sys

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime import antigravity_hook, launcher
from brain_eleven.vault import init_vault, note_create, note_edit, note_read, write_receipt


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_MODE", raising=False)


def _project(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    proj = tmp_path / "ProjeAG"
    proj.mkdir()
    subprocess.run(["git", "-C", str(proj), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(proj), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(proj), "config", "user.name", "T"], check=True)
    (proj / "a.py").write_text("x=1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(proj), "add", "a.py"], check=True)
    subprocess.run(["git", "-C", str(proj), "commit", "-q", "-m", "i"], check=True)
    assert main(["--vault", str(vault), "project", "add", str(proj), "--label", "ProjeAG"]) == 0
    ls = note_read(vault, "Projeler/ProjeAG/Last-Session.md")
    note_edit(vault, "Projeler/ProjeAG/Last-Session.md", expected_hash=ls["sha256"], append="## 2026-12-02\nAG devir karti metni.")
    write_receipt(vault, "AG isi bitti.", project="ProjeAG")
    return vault, proj


def _run_cli(monkeypatch, capsys, vault, event, payload, client="antigravity", raw=None):
    data = raw if raw is not None else json.dumps(payload).encode()
    monkeypatch.setattr(sys, "stdin", type("S", (), {"buffer": io.BytesIO(data)})())
    capsys.readouterr()
    code = launcher.main(["--vault", str(vault), "--client", client, "--event", event])
    return code, capsys.readouterr().out


def test_session_start_uses_workspace_path_and_receipt_line(tmp_path, monkeypatch, capsys):
    vault, proj = _project(tmp_path)
    stdin = {
        "conversationId": "c1",
        "workspacePaths": [str(proj)],
        "transcriptPath": "x.jsonl",
        "lastUserInput": "",
        "hookEventName": "SessionStart",
        "cwd": "",
        "rootConversationId": "c1",
    }
    code, out = _run_cli(monkeypatch, capsys, vault, "SessionStart", stdin)
    assert code == 0 and out.count("\n") == 1
    msg = json.loads(out)["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "AG devir karti metni." in msg
    assert msg.rstrip().endswith("`receipt ... --client antigravity`") or "--client antigravity" in msg.splitlines()[-1]


def test_pre_invocation_only_first_invocation(tmp_path, monkeypatch, capsys):
    vault, proj = _project(tmp_path)
    note_create(vault, "Projeler/ProjeAG/Kurallar.md", "# Kurallar\n\n- **kural:** AGKURAL her zaman test yaz.")
    base = {"conversationId": "c2", "workspacePaths": [str(proj)], "cwd": str(proj), "lastUserInput": "AGKURAL test yaz", "hookEventName": "PreInvocation"}
    calls = []
    from brain_eleven.vault import hooks

    real = hooks.handle_user_prompt
    monkeypatch.setattr(hooks, "handle_user_prompt", lambda *a, **k: (calls.append(1), real(*a, **k))[1])

    code, out = _run_cli(monkeypatch, capsys, vault, "PreInvocation", {**base, "invocationNum": 1})
    assert code == 0 and json.loads(out) == {} and calls == []
    code, out = _run_cli(monkeypatch, capsys, vault, "PreInvocation", base)
    assert code == 0 and json.loads(out) == {} and calls == []
    code, out = _run_cli(monkeypatch, capsys, vault, "PreInvocation", {**base, "invocationNum": True})
    assert json.loads(out) == {} and calls == []

    code, out = _run_cli(monkeypatch, capsys, vault, "PreInvocation", {**base, "invocationNum": 0})
    assert code == 0 and len(calls) == 1
    parsed = json.loads(out)
    assert parsed == {} or "injectSteps" in parsed
    assert "continue" not in out


def test_stop_always_stops(tmp_path, monkeypatch, capsys):
    vault, proj = _project(tmp_path)
    for extra in ({}, {"terminationReason": "x", "fullyIdle": False}):
        code, out = _run_cli(monkeypatch, capsys, vault, "Stop", {"conversationId": "c3", "cwd": str(proj), **extra})
        assert code == 0 and json.loads(out) == {"decision": "stop"}


def test_bad_input_gives_empty_json(tmp_path, monkeypatch, capsys):
    vault, proj = _project(tmp_path)
    for raw in (b"{not json", b"[1,2]", b"", b'"s"'):
        code, out = _run_cli(monkeypatch, capsys, vault, "SessionStart", None, raw=raw)
        assert code == 0 and out.strip() == "{}"
    code, out = _run_cli(monkeypatch, capsys, vault, "SessionEnd", {"conversationId": "c", "cwd": str(proj)})
    assert code == 0 and out.strip() == "{}"
    assert antigravity_hook.run(tmp_path / "yok", "SessionStart", {"conversationId": "c"}) == {}
    assert antigravity_hook.run(vault, "Bilinmeyen", {}) == {}
    assert antigravity_hook.run(vault, "SessionStart", [1]) == {}


def test_orchestra_mode_writes_empty(tmp_path, monkeypatch, capsys):
    vault, proj = _project(tmp_path)
    monkeypatch.setenv("BRAIN_ELEVEN_MODE", "orchestra")
    code, out = _run_cli(monkeypatch, capsys, vault, "Stop", {"conversationId": "c"})
    assert code == 0 and out.strip() == "{}"


def test_claude_codex_output_unchanged(tmp_path, monkeypatch, capsys):
    vault, proj = _project(tmp_path)
    payload = {"session_id": "s", "cwd": str(proj)}
    code, out = _run_cli(monkeypatch, capsys, vault, "SessionStart", payload, client="claude")
    assert code == 0 and "additionalContext" in json.loads(out)["hookSpecificOutput"]
    code, out = _run_cli(monkeypatch, capsys, vault, "Stop", payload, client="codex")
    assert code == 0
    assert "decision" not in out
    code, out = _run_cli(monkeypatch, capsys, vault, "Stop", payload, client="claude")
    assert "decision" not in out


def _user_file(home):
    path = home / ".gemini" / "config" / "hooks.json"
    path.parent.mkdir(parents=True)
    doc = {
        "strict-engineering": {"SessionStart": [{"type": "command", "command": "echo hi", "timeout": 5}], "extra": {"k": [1, 2]}},
        "unknownTop": 42,
    }
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path, doc


def test_install_uninstall_keeps_strict_engineering_and_unknown_fields(tmp_path, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)
    home = tmp_path / "home"
    path, original = _user_file(home)

    assert main(["--vault", str(vault), "install", "--home", str(home), "--no-default", "--client", "antigravity"]) == 0
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["strict-engineering"] == original["strict-engineering"]
    assert doc["unknownTop"] == 42
    own = doc["brain-eleven"]
    assert set(own) == {"SessionStart", "PreInvocation", "Stop"}
    for event, items in own.items():
        assert len(items) == 1 and items[0]["type"] == "command" and isinstance(items[0]["timeout"], int)
        assert "matcher" not in items[0] and "--client antigravity" in items[0]["command"] and event in items[0]["command"]
    backups = list(path.parent.glob("hooks.json.*.bak"))
    assert len(backups) == 1 and json.loads(backups[0].read_text(encoding="utf-8")) == original

    # repeat install: unchanged file, no new backup
    assert main(["--vault", str(vault), "install", "--home", str(home), "--no-default", "--client", "antigravity"]) == 0
    assert len(list(path.parent.glob("hooks.json.*.bak"))) == 1
    assert json.loads(path.read_text(encoding="utf-8")) == doc

    assert main(["--vault", str(vault), "uninstall", "--home", str(home)]) == 0
    assert json.loads(path.read_text(encoding="utf-8")) == original


def test_uninstall_without_antigravity_file_and_bad_file(tmp_path, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)
    home = tmp_path / "home"
    assert main(["--vault", str(vault), "uninstall", "--home", str(home)]) == 0
    assert not (home / ".gemini").exists()
    bad = home / ".gemini" / "config" / "hooks.json"
    bad.parent.mkdir(parents=True)
    bad.write_text("[1]", encoding="utf-8")
    assert main(["--vault", str(vault), "uninstall", "--home", str(home)]) == 0
    assert bad.read_text(encoding="utf-8") == "[1]"
    with pytest.raises(ValueError):
        antigravity_hook.install_hooks(vault, home=home)
    assert bad.read_text(encoding="utf-8") == "[1]"


def test_session_start_without_context_still_gives_receipt_line(tmp_path, monkeypatch, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)
    monkeypatch.setattr(antigravity_hook._hooks, "dispatch_hook", lambda *a: {})
    code, out = _run_cli(monkeypatch, capsys, vault, "SessionStart", {"conversationId": "c", "cwd": str(tmp_path)})
    assert code == 0
    assert json.loads(out)["injectSteps"][0]["systemMessage"]["systemMessage"] == antigravity_hook.RECEIPT_LINE
