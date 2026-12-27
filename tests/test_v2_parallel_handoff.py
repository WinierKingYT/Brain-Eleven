"""B37: a parallel session writing the handoff must not make this session skip its own fallback card."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from brain_eleven.vault import dispatch_hook, init_vault, note_create, note_edit, note_read

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git yok")


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "ev"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "ev"))


def _git(*args: str) -> None:
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], check=True, capture_output=True)


def _repo(base: Path, name: str) -> Path:
    repo = base / "kod" / name
    repo.mkdir(parents=True)
    _git("-C", str(repo), "init", "-q")
    return repo


def _transcript(path: Path, requests: list[str], files: list[str]) -> Path:
    rows = [{"type": "user", "message": {"role": "user", "content": req}} for req in requests]
    for fp in files:
        rows.append({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "name": "Edit", "input": {"file_path": f"/kasa/{fp}", "old_string": "a", "new_string": "b"}},
        ]}})
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


def _start(vault: Path, cwd: Path, sid: str) -> str:
    out = dispatch_hook(vault, "claude", "SessionStart", {"session_id": sid, "cwd": str(cwd)})
    return out.get("hookSpecificOutput", {}).get("additionalContext", "")


def _stop(vault: Path, cwd: Path, sid: str | None, t: Path) -> None:
    payload = {"cwd": str(cwd), "hook_event_name": "Stop", "stop_hook_active": False, "transcript_path": str(t)}
    if sid:
        payload["session_id"] = sid
    dispatch_hook(vault, "claude", "Stop", payload)


def _write_handoff(vault: Path, project: str, text: str) -> None:
    rel = f"Projeler/{project}/Last-Session.md"
    if (vault / rel).is_file():
        cur = note_read(vault, rel)
        note_edit(vault, rel, expected_hash=cur["sha256"], append=f"## 2026-12-15\n\n{text}")
    else:
        note_create(vault, rel, f"# Son Oturum\n\n## 2026-12-15\n\n{text}", allow_similar=True)


def test_b37_parallel_session_handoff_does_not_hide_this_sessions_card(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    repo = _repo(tmp_path, "oyun")
    _start(vault, repo, "a")
    _start(vault, repo, "b")
    _write_handoff(vault, "oyun", "Envanter bitti, sırada kaydetme.")
    _stop(vault, repo, "b", _transcript(tmp_path / "b.jsonl", ["Envanter ekranını bitir"], ["Projeler/oyun/Last-Session.md"]))
    _stop(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Savaş sistemini yeniden yaz"], ["savas.py"]))
    ctx = _start(vault, repo, "c")
    assert "Envanter bitti, sırada kaydetme." in ctx
    assert "güncel olmayabilir:** Savaş sistemini yeniden yaz" in ctx


def test_b37_own_handoff_without_parallel_session_still_suppresses_the_card(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    repo = _repo(tmp_path, "oyun")
    other = _repo(tmp_path, "baska")
    _start(vault, repo, "a")
    _start(vault, other, "z")  # active, but another project
    _write_handoff(vault, "oyun", "Savaş bitti.")  # e.g. through Brain's MCP tool: no file edit in the transcript
    _stop(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Savaş sistemini yeniden yaz"], ["savas.py"]))
    ctx = _start(vault, repo, "c")
    assert "Savaş bitti." in ctx
    assert "Otomatik Yedek Kart" not in ctx


def test_b37_own_handoff_edit_in_transcript_suppresses_the_card_even_with_a_parallel_session(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    repo = _repo(tmp_path, "oyun")
    _start(vault, repo, "a")
    _start(vault, repo, "b")
    _write_handoff(vault, "oyun", "Savaş bitti.")
    _stop(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Savaş sistemini yeniden yaz"], ["Projeler/oyun/Last-Session.md"]))
    ctx = _start(vault, repo, "c")
    assert "Savaş bitti." in ctx
    assert "Otomatik Yedek Kart" not in ctx


def test_b37_precompact_summary_kept_when_the_client_sends_no_session_id(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    repo = _repo(tmp_path, "oyun")
    dispatch_hook(vault, "claude", "SessionStart", {"cwd": str(repo)})
    dispatch_hook(vault, "claude", "PreCompact", {"cwd": str(repo), "compact_summary": "Hasar formülü konuşuldu"})
    _stop(vault, repo, None, _transcript(tmp_path / "a.jsonl", ["Savaş sistemini yeniden yaz"], []))
    ctx = _start(vault, repo, "yeni")
    assert "Hasar formülü konuşuldu" in ctx
    assert "güncel olmayabilir:** Savaş sistemini yeniden yaz" in ctx
