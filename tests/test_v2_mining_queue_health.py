"""B29: a deleted transcript must not block the mining queue; finished jobs don't pile up."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import shutil

import pytest

from brain_eleven.runtime.weekly_report import _upkeep_section
from brain_eleven.vault import enqueue_mining_job, init_vault, mine_prepare, mine_report
from brain_eleven.vault.mining import (
    FINISHED_JOB_KEEP_DAYS,
    _queue_path,
    _read_queue_unlocked,
    _write_queue_unlocked,
    session_start_mining_reminder,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "mining" / "claude_session.jsonl"


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("BRAIN_ELEVEN_MODE", raising=False)
    vault = tmp_path / "vault"
    init_vault(vault)
    return vault


def _queue_two(vault: Path, tmp_path: Path) -> tuple[Path, Path]:
    first = tmp_path / "first.jsonl"
    second = tmp_path / "second.jsonl"
    shutil.copy(FIXTURE, first)
    shutil.copy(FIXTURE, second)
    assert enqueue_mining_job(vault, {"session_id": "s1", "transcript_path": str(first)})["status"] == "QUEUED"
    assert enqueue_mining_job(vault, {"session_id": "s2", "transcript_path": str(second)})["status"] == "QUEUED"
    return first, second


def test_next_skips_job_whose_transcript_was_deleted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _setup(tmp_path, monkeypatch)
    first, second = _queue_two(vault, tmp_path)
    first.unlink()

    res = mine_prepare(vault, client="claude", pick_next=True)

    assert res["status"] == "OK"
    assert res["job"]["transcript_path"] == str(second)
    assert res["expired_count"] == 1
    jobs = {j["transcript_path"]: j for j in _read_queue_unlocked(_queue_path(vault))}
    assert jobs[str(first)]["status"] == "expired"
    assert jobs[str(second)]["status"] == "pending"


def test_explicit_job_with_deleted_transcript_gives_clear_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _setup(tmp_path, monkeypatch)
    first, _ = _queue_two(vault, tmp_path)
    dead_id = next(j["job_id"] for j in _read_queue_unlocked(_queue_path(vault)) if j["transcript_path"] == str(first))
    first.unlink()

    with pytest.raises(FileNotFoundError, match="silinmiş"):
        mine_prepare(vault, client="claude", job_id=dead_id)


def test_reminder_and_report_count_only_live_jobs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _setup(tmp_path, monkeypatch)
    first, second = _queue_two(vault, tmp_path)
    first.unlink()

    msg = session_start_mining_reminder(vault, now=datetime(2026, 12, 15, 9, 0))
    assert msg is not None and msg.startswith("1 oturum")
    assert mine_report(vault)["pending_jobs_count"] == 1
    assert _upkeep_section(vault)["mining_pending"] == 1

    second.unlink()
    assert session_start_mining_reminder(vault, now=datetime(2026, 12, 16, 9, 0)) is None


def test_old_finished_jobs_are_pruned_pending_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _setup(tmp_path, monkeypatch)
    q_path = _queue_path(vault)
    q_path.parent.mkdir(parents=True, exist_ok=True)
    old = (datetime.now() - timedelta(days=FINISHED_JOB_KEEP_DAYS + 5)).isoformat(timespec="seconds")
    recent = (datetime.now() - timedelta(days=2)).isoformat(timespec="seconds")
    alive = tmp_path / "alive.jsonl"
    shutil.copy(FIXTURE, alive)
    _write_queue_unlocked(
        q_path,
        [
            {"job_id": "mine-old-done", "status": "done", "ended_at": old, "applied_at": old, "transcript_path": "x"},
            {"job_id": "mine-new-done", "status": "done", "ended_at": recent, "applied_at": recent, "transcript_path": "x"},
            {"job_id": "mine-old-pending", "status": "pending", "ended_at": old, "transcript_path": str(alive)},
        ],
    )

    enqueue_mining_job(vault, {"session_id": "s-new", "transcript_path": str(alive)})

    ids = [j["job_id"] for j in _read_queue_unlocked(q_path)]
    assert "mine-old-done" not in ids
    assert "mine-new-done" in ids
    assert "mine-old-pending" in ids
    assert len(ids) == 3
