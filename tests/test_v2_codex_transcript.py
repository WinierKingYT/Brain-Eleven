"""B26: Codex rollout transcripts feed the fallback card and mining like Claude transcripts do."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import dispatch_hook, init_vault
from brain_eleven.vault.mining import parse_transcript_jsonl, recent_requests_from_transcript


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


def _line(kind: str, payload: dict) -> dict:
    return {"timestamp": "2026-12-14T09:00:00.000Z", "type": kind, "payload": payload}


def _user_item(text: str) -> dict:
    return _line("response_item", {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]})


def _codex_rollout(path: Path, *, with_events: bool = True) -> Path:
    patch = "*** Begin Patch\n*** Update File: src/kuyruk.py\n@@\n-a\n+b\n*** Add File: tests/test_kuyruk.py\n+x\n*** End Patch"
    rows = [
        _line("session_meta", {"id": "abc", "cwd": "/repo", "instructions": "# Development Guidelines"}),
        _user_item("<environment_context>\n  <cwd>/repo</cwd>\n</environment_context>"),
        _user_item("# AGENTS.md instructions for /repo\n\nkurallar"),
        _line("turn_context", {"cwd": "/repo", "model": "gpt"}),
    ]
    for req in ["Kuyruk modülünü yeniden yaz", "Testlere zaman aşımı ekle"]:
        rows.append(_user_item(req))
        if with_events:
            rows.append(_line("event_msg", {"type": "user_message", "message": req, "images": []}))
        rows.append(_line("response_item", {"type": "reasoning", "summary": []}))
    rows += [
        _line("response_item", {"type": "function_call", "name": "shell_command",
                                "arguments": json.dumps({"command": "ls", "workdir": "/repo"}), "call_id": "c1"}),
        _line("response_item", {"type": "function_call_output", "call_id": "c1", "output": "dosya listesi gizli"}),
        _line("response_item", {"type": "custom_tool_call", "name": "apply_patch", "input": patch, "call_id": "c2"}),
        _line("response_item", {"type": "function_call", "name": "apply_patch",
                                "arguments": json.dumps({"input": "*** Begin Patch\n*** Update File: /repo/README.md\n*** End Patch"}),
                                "call_id": "c3"}),
        _line("response_item", {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Bitti, testler geçti."}]}),
    ]
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


def test_b26_codex_requests_and_patch_files(tmp_path):
    out = recent_requests_from_transcript(_codex_rollout(tmp_path / "r.jsonl"))
    assert out["requests"] == ["Kuyruk modülünü yeniden yaz", "Testlere zaman aşımı ekle"]
    assert out["changed_files"] == ["kuyruk.py", "test_kuyruk.py", "README.md"]


def test_b26_codex_without_user_events_falls_back_to_messages(tmp_path):
    out = recent_requests_from_transcript(_codex_rollout(tmp_path / "r.jsonl", with_events=False))
    assert out["requests"] == ["Kuyruk modülünü yeniden yaz", "Testlere zaman aşımı ekle"]


def test_b26_codex_stop_fills_the_fallback_card(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    proj = tmp_path / "ProjeCodex"
    proj.mkdir()
    subprocess.run(["git", "-C", str(proj), "init", "-q"], check=True)
    main(["--vault", str(vault), "project", "add", str(proj), "--label", "ProjeCodex"])
    dispatch_hook(vault, "codex", "SessionStart", {"session_id": "abc", "cwd": str(proj)})
    t = _codex_rollout(tmp_path / "r.jsonl")
    dispatch_hook(vault, "codex", "Stop", {"session_id": "abc", "cwd": str(proj), "transcript_path": str(t), "stop_hook_active": False})
    out = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "c2", "cwd": str(proj)})
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "güncel olmayabilir:** Testlere zaman aşımı ekle" in ctx
    assert "**Değişen dosyalar:** kuyruk.py, test_kuyruk.py, README.md" in ctx
    assert "environment_context" not in ctx


def test_b26_codex_mining_extract_has_turns_and_files(tmp_path):
    out = parse_transcript_jsonl(_codex_rollout(tmp_path / "r.jsonl"))
    text = json.dumps(out, ensure_ascii=False)
    assert "Kuyruk modülünü yeniden yaz" in text and "Testlere zaman aşımı ekle" in text
    assert "Bitti, testler geçti." in text
    assert "kuyruk.py" in text and "README.md" in text
    assert "environment_context" not in text and "AGENTS.md" not in text and "dosya listesi gizli" not in text
