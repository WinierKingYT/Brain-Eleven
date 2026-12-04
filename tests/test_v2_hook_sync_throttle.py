"""Tests for G31 throttled hook vault sync (<state>/last_full_sync.json, dir mtime check, stale marker)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import time

import pytest

import brain_eleven.vault.index as idx_mod
from brain_eleven.runtime.retrieval_eval import check_retrieval_gate, run_retrieval_eval
from brain_eleven.vault import (
    HOOK_SYNC_INTERVAL_S,
    build_query_context,
    dispatch_hook,
    doctor,
    init_vault,
    last_full_sync_path,
    note_create,
    read_last_full_sync,
    should_run_hook_sync,
    state_dir_for_vault,
)


def _setup_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state_dir = tmp_path / "state"
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(state_dir))
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("USERPROFILE", str(home_dir))
    vault = tmp_path / "Kasa"
    init_vault(vault)
    return vault


def test_hook_sync_throttle_dir_mtime_stale_marker_and_interval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert HOOK_SYNC_INTERVAL_S == 60.0
    vault = _setup_vault(tmp_path, monkeypatch)
    note_create(
        vault,
        "Bilgi/Kavramlar/Throttle-Hedef.md",
        "# Hızlı Kanca Taraması\n\nKanca throttlexy99 önbellek tarama kuralı.\n",
        frontmatter={"title": "Hızlı Kanca Taraması", "type": "learning", "scope": "global"},
        allow_similar=True,
    )

    walk_count = 0
    real_iter = idx_mod._iter_vault_markdown

    def _counting_iter(vault_root: Path):
        nonlocal walk_count
        walk_count += 1
        return real_iter(vault_root)

    monkeypatch.setattr(idx_mod, "_iter_vault_markdown", _counting_iter)

    # 1. SessionStart always scans and records last_full_sync.json
    dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s1", "cwd": str(tmp_path)})
    assert walk_count == 1
    assert last_full_sync_path(vault).is_file()
    rec = read_last_full_sync(vault)
    assert rec is not None and rec["synced_at"] and rec["result"]["status"] == "SYNCED"

    # Another immediate SessionStart still scans unconditionally
    dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s2", "cwd": str(tmp_path)})
    assert walk_count == 2

    # 2. First & second UserPromptSubmit + SubagentStart within interval do NOT walk the vault
    h1 = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s1", "cwd": str(tmp_path), "prompt": "throttlexy99 kuralı nedir"},
    )
    assert "Throttle-Hedef" in (h1.get("hookSpecificOutput") or {}).get("additionalContext", "")
    assert walk_count == 2

    dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s3", "cwd": str(tmp_path), "prompt": "throttlexy99 tarama nasıl çalışır"},
    )
    assert walk_count == 2

    dispatch_hook(vault, "claude", "SubagentStart", {"session_id": "sub1", "cwd": str(tmp_path)})
    assert walk_count == 2

    # 3. CLI / build_query_context keeps auto_sync=True (correctness first)
    ctx = build_query_context(vault, "throttlexy99")
    assert ctx["count"] >= 1
    assert walk_count == 3

    # 4. Creating a new file externally in a top-level folder forces a scan via dir mtime check
    ext_top = vault / "Bilgi" / "Disardan-Eklendi.md"
    # Ensure folder mtime advances cleanly even on coarse timer ticks
    prev_dir_mtime = os.lstat(vault / "Bilgi").st_mtime_ns
    ext_top.write_text("# Dışarıdan Not\n\ndisardanzxy77 bilgisi eklendi.\n", encoding="utf-8")
    os.utime(vault / "Bilgi", ns=(prev_dir_mtime + 2_000_000_000, prev_dir_mtime + 2_000_000_000))

    needed, reason = should_run_hook_sync(vault)
    assert needed is True and reason == "dir_mtime_changed"
    h_ext = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s4", "cwd": str(tmp_path), "prompt": "disardanzxy77 bilgisi nedir"},
    )
    assert walk_count == 4
    assert "Disardan-Eklendi" in (h_ext.get("hookSpecificOutput") or {}).get("additionalContext", "")

    # 5. Stale marker forces a scan
    (state_dir_for_vault(vault) / "index-stale.marker").write_text("manual", encoding="utf-8")
    needed_stale, reason_stale = should_run_hook_sync(vault)
    assert needed_stale is True and reason_stale == "stale_marker"
    dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s5", "cwd": str(tmp_path), "prompt": "throttlexy99 tekrar bak"},
    )
    assert walk_count == 5

    # 6. Interval expiry forces a scan
    sync_file = last_full_sync_path(vault)
    rec_expired = json.loads(sync_file.read_text(encoding="utf-8"))
    rec_expired["wall_epoch"] = time.time() - (HOOK_SYNC_INTERVAL_S + 10.0)
    rec_expired["mono_ns"] = time.monotonic_ns() - int((HOOK_SYNC_INTERVAL_S + 10.0) * 1_000_000_000)
    sync_file.write_text(json.dumps(rec_expired), encoding="utf-8")
    needed_exp, reason_exp = should_run_hook_sync(vault)
    assert needed_exp is True and reason_exp == "interval_expired"
    dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s6", "cwd": str(tmp_path), "prompt": "throttlexy99 süresi doldu"},
    )
    assert walk_count == 6

    # 7. Backward wall clock skew still triggers safe sync
    rec_skew = json.loads(sync_file.read_text(encoding="utf-8"))
    rec_skew["wall_epoch"] = time.time() + 300.0
    sync_file.write_text(json.dumps(rec_skew), encoding="utf-8")
    needed_skew, reason_skew = should_run_hook_sync(vault)
    assert needed_skew is True and reason_skew == "clock_skew"

    # 8. doctor exposes last_full_sync timestamp
    doc = doctor(vault, home=tmp_path / "home")
    assert doc["index"]["last_full_sync"]
    assert doc["index"]["last_full_sync_result"]["status"] == "SYNCED"


def test_g31_normal_retrieval_gate_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "gate_state"))
    report = run_retrieval_eval(case_set="fixture")
    assert check_retrieval_gate(report) == []
