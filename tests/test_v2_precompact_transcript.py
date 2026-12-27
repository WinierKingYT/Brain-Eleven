"""B17: the PreCompact fallback card is filled from the transcript tail (real clients send no summary)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import time

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import dispatch_hook, init_vault
from brain_eleven.vault.mining import recent_requests_from_transcript


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


def _project(tmp_path: Path, vault: Path) -> Path:
    proj = tmp_path / "ProjeDelta"
    proj.mkdir()
    subprocess.run(["git", "-C", str(proj), "init", "-q"], check=True)
    main(["--vault", str(vault), "project", "add", str(proj), "--label", "ProjeDelta"])
    return proj


def _claude_transcript(path: Path, *, filler_lines: int = 0) -> Path:
    """Shape of a Claude Code session JSONL: user text, tool_use, tool_result-as-user, meta, command echo."""
    rows = [
        {"type": "user", "message": {"role": "user", "content": "Kuyruk modülünü yeniden yaz"}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "Başlıyorum."},
            {"type": "tool_use", "name": "Edit", "input": {"file_path": "/repo/src/kuyruk.py", "old_string": "a", "new_string": "b"}},
        ]}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok dosya icerigi"}]}},
        {"type": "user", "isMeta": True, "message": {"role": "user", "content": "<local-command-caveat>Caveat: ...</local-command-caveat>"}},
        {"type": "user", "message": {"role": "user", "content": "<command-name>/clear</command-name>"}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "Testlere zaman aşımı ekle"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "name": "Write", "input": {"file_path": "/repo/tests/test_kuyruk.py", "content": "x"}},
        ]}},
        {"type": "user", "message": {"role": "user", "content": "token: sk_live_1234567890abcdef1234 bunu kaydet"}},
        {"type": "user", "message": {"role": "user", "content": "Windows'ta da koştur ve sonucu yaz"}},
    ]
    with path.open("w", encoding="utf-8") as fh:
        for i in range(filler_lines):
            fh.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": "x" * 200 + str(i)}}) + "\n")
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return path


def test_b17_recent_requests_skip_tool_results_meta_commands_and_secrets(tmp_path):
    t = _claude_transcript(tmp_path / "t.jsonl")
    out = recent_requests_from_transcript(t)
    assert out["requests"] == ["Kuyruk modülünü yeniden yaz", "Testlere zaman aşımı ekle", "Windows'ta da koştur ve sonucu yaz"]
    assert out["changed_files"] == ["kuyruk.py", "test_kuyruk.py"]
    assert recent_requests_from_transcript(tmp_path / "missing.jsonl") == {"requests": [], "changed_files": []}


def test_b17_real_precompact_payload_fills_the_card(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    proj = _project(tmp_path, vault)
    t = _claude_transcript(tmp_path / "t.jsonl")
    # Exactly the fields Claude Code sends to PreCompact.
    payload = {
        "session_id": "s1",
        "transcript_path": str(t),
        "cwd": str(proj),
        "hook_event_name": "PreCompact",
        "trigger": "auto",
        "custom_instructions": "",
    }
    dispatch_hook(vault, "claude", "PreCompact", payload)
    ctx = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s2", "cwd": str(proj)})["hookSpecificOutput"][
        "additionalContext"
    ]
    assert "Otomatik Yedek Kart" in ctx
    assert "güncel olmayabilir:** Windows'ta da koştur ve sonucu yaz" in ctx
    assert "**Önceki istekler:** Kuyruk modülünü yeniden yaz · Testlere zaman aşımı ekle" in ctx
    assert "**Değişen dosyalar:** kuyruk.py, test_kuyruk.py" in ctx
    assert "sk_live_" not in ctx and "/repo/" not in ctx


def test_b17_explicit_prompt_wins_and_bad_transcript_is_ignored(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    proj = _project(tmp_path, vault)
    t = _claude_transcript(tmp_path / "t.jsonl")
    dispatch_hook(vault, "claude", "PreCompact", {"session_id": "s1", "cwd": str(proj), "transcript_path": str(t), "last_prompt": "Elle verilen istek"})
    ctx = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s2", "cwd": str(proj)})["hookSpecificOutput"]["additionalContext"]
    assert "güncel olmayabilir:** Elle verilen istek" in ctx

    (tmp_path / "bad.jsonl").write_bytes(b"\xff\xfe not json\n{\"type\": 1}\n")
    out = dispatch_hook(vault, "claude", "PreCompact", {"session_id": "s3", "cwd": str(proj), "transcript_path": str(tmp_path / "bad.jsonl")})
    assert "PreCompact" in out["stdout"]


def test_b17_long_transcript_reads_only_the_tail(tmp_path):
    t = _claude_transcript(tmp_path / "big.jsonl", filler_lines=90_000)  # ~20 MB
    assert t.stat().st_size > 15_000_000
    t0 = time.perf_counter()
    out = recent_requests_from_transcript(t)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert out["requests"][-1] == "Windows'ta da koştur ve sonucu yaz"
    assert elapsed_ms < 200
