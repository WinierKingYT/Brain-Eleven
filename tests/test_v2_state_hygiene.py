"""B31: runtime state doesn't pile up: mining extracts and old session state files."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import time

import pytest

from brain_eleven.vault import enqueue_mining_job, init_vault, mine_apply, mine_prepare, state_dir_for_vault
from brain_eleven.vault.hooks import prune_stale_session_states
from brain_eleven.vault.mining import _extract_cache_path

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "mining" / "claude_session.jsonl"


@pytest.fixture()
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("BRAIN_ELEVEN_MODE", raising=False)
    root = tmp_path / "vault"
    init_vault(root)
    return root


def test_mining_extract_removed_after_apply(vault: Path, tmp_path: Path) -> None:
    t = tmp_path / "t.jsonl"
    shutil.copy(FIXTURE, t)
    job = enqueue_mining_job(vault, {"session_id": "hyg", "transcript_path": str(t)})["job"]
    mine_prepare(vault, client="claude", job_id=job["job_id"])
    cache = _extract_cache_path(vault, job["job_id"])
    assert cache.is_file()
    out = tmp_path / "items.json"
    out.write_text("[]", encoding="utf-8")
    mine_apply(vault, job_id=job["job_id"], file_path=out, client="claude")
    assert not cache.exists()


def test_mining_extract_removed_when_transcript_gone(vault: Path, tmp_path: Path) -> None:
    t = tmp_path / "t.jsonl"
    shutil.copy(FIXTURE, t)
    job = enqueue_mining_job(vault, {"session_id": "gone", "transcript_path": str(t)})["job"]
    mine_prepare(vault, client="claude", job_id=job["job_id"])
    cache = _extract_cache_path(vault, job["job_id"])
    assert cache.is_file()
    t.unlink()
    mine_prepare(vault, client="claude", pick_next=True)
    assert not cache.exists()


def test_old_session_state_files_pruned_once_a_day(vault: Path) -> None:
    d = state_dir_for_vault(vault) / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    now = time.time()
    old, fresh = d / "old.json", d / "fresh.json"
    old.write_text("{}", encoding="utf-8")
    fresh.write_text("{}", encoding="utf-8")
    os.utime(old, (now - 31 * 86400, now - 31 * 86400))
    os.utime(fresh, (now - 2 * 86400, now - 2 * 86400))

    assert prune_stale_session_states(vault, now=now) == 1
    assert not old.exists() and fresh.exists()

    stale_again = d / "later.json"
    stale_again.write_text("{}", encoding="utf-8")
    os.utime(stale_again, (now - 40 * 86400, now - 40 * 86400))
    assert prune_stale_session_states(vault, now=now + 3600) == 0  # same day: no second pass
    assert stale_again.exists()
    assert prune_stale_session_states(vault, now=now + 86400 + 1) == 1
    assert not stale_again.exists()
