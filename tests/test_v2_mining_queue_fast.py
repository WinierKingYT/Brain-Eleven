"""B28: Stop doesn't re-read the transcript once the session is queued; Codex sessions get queued."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain_eleven.vault import init_vault
from brain_eleven.vault import mining
from brain_eleven.vault.mining import enqueue_mining_job


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


def _claude(path: Path, turns: int) -> Path:
    rows = []
    for i in range(turns):
        rows.append({"type": "user", "message": {"role": "user", "content": f"istek {i}"}})
        rows.append({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "tamam"}]}})
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _codex(path: Path, prompts: int) -> Path:
    rows = [{"timestamp": "t", "type": "session_meta", "payload": {"id": "x"}}]
    for i in range(prompts):
        rows.append({"timestamp": "t", "type": "event_msg", "payload": {"type": "user_message", "message": f"istek {i}"}})
        rows.append({"timestamp": "t", "type": "response_item",
                     "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "tamam"}]}})
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def test_b28_queued_session_skips_the_transcript(tmp_path, monkeypatch):
    vault = tmp_path / "kasa"
    init_vault(vault)
    t = _claude(tmp_path / "t.jsonl", 8)
    payload = {"session_id": "s1", "transcript_path": str(t)}
    assert enqueue_mining_job(vault, payload)["status"] == "QUEUED"

    def _boom(*_a, **_k):
        raise AssertionError("transcript read again")

    monkeypatch.setattr(mining, "_quick_count_user_turns", _boom)
    assert enqueue_mining_job(vault, payload)["status"] == "ALREADY_QUEUED"
    # Another session is still counted.
    with pytest.raises(AssertionError):
        enqueue_mining_job(vault, {"session_id": "s2", "transcript_path": str(t)})


def test_b28_codex_rollout_is_counted_and_queued(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    short = enqueue_mining_job(vault, {"session_id": "c0", "transcript_path": str(_codex(tmp_path / "a.jsonl", 3))}, client="codex")
    assert short["status"] == "SKIPPED" and short["turn_count"] == 3
    out = enqueue_mining_job(vault, {"session_id": "c1", "transcript_path": str(_codex(tmp_path / "b.jsonl", 7))}, client="codex")
    assert out["status"] == "QUEUED" and out["job"]["turn_count"] == 7


def test_b28_claude_count_skips_tool_results(tmp_path):
    t = _claude(tmp_path / "t.jsonl", 5)
    with t.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "x"}]}}) + "\n")
        fh.write(json.dumps({"role": "user", "content": "openai tarzı"}) + "\n")
    # 5 prompts + 1 OpenAI-style prompt; the tool_result line was typed by nobody.
    assert mining._quick_count_user_turns(t) == 6
