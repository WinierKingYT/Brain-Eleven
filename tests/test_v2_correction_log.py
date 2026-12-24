import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from brain_eleven.infrastructure.locking import file_lock
from brain_eleven.vault import correction_log as cl
from brain_eleven.vault.paths import state_dir_for_vault

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
H = "abcdef012345"


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    v = tmp_path / "vault"
    (v / "Companion").mkdir(parents=True)
    return v


def rec(v, sid="oturum-1", project="p", kind="yeni", rule=None, now=NOW):
    return cl.record(v, session_id=sid, project=project, kind=kind, rule_hash=rule, now=now)


def test_record_and_no_raw_text(vault):
    sid = "RAW-SESSION-ID-xyz"
    assert rec(vault, sid=sid, rule=H, kind="kural_vardi")
    entries = cl.read_entries(vault)
    assert len(entries) == 1
    assert set(entries[0]) == {"ts", "session", "project", "kind", "rule", "shown"}
    assert not list(vault.rglob("corrections*"))
    state = state_dir_for_vault(vault)
    assert (state / "corrections.jsonl").exists()
    files = [f for f in state.rglob("*") if f.is_file()]
    assert files
    for f in files:
        data = f.read_bytes().decode("utf-8", "replace")
        assert sid not in data
        for w in "öyle değil bundan sonra demiştim".split():
            assert w not in data


def test_invalid_input(vault):
    assert not rec(vault, kind="x")
    assert not rec(vault, rule="XYZ")
    assert not rec(vault, rule="abc")
    assert cl.read_entries(vault) == []


def test_prune_count_and_age(vault):
    for i in range(210):
        assert rec(vault, sid=f"s{i}", now=NOW - timedelta(minutes=210 - i))
    assert len(cl.read_entries(vault)) == 200
    assert rec(vault, sid="old", now=NOW - timedelta(days=31))
    entries = cl.read_entries(vault)
    assert len(entries) == 200
    assert all(e["session"] != cl._session_hash("old") for e in entries)


def test_old_entry_goes_with_the_next_record(vault):
    assert rec(vault, sid="old", now=NOW - timedelta(days=31))
    assert rec(vault, sid="new")
    assert [e["session"] for e in cl.read_entries(vault)] == [cl._session_hash("new")]


def test_age_prune_removes_old(vault):
    assert rec(vault, sid="a", now=NOW - timedelta(days=29))
    assert rec(vault, sid="b", now=NOW + timedelta(days=2))
    assert len(cl.read_entries(vault)) == 1


def test_garbage_file(vault):
    p = state_dir_for_vault(vault)
    p.mkdir(parents=True, exist_ok=True)
    (p / "corrections.jsonl").write_bytes(
        b'{"ts": "bad"\n\xff\xfe\x00junk\n[1,2]\n{"ts":1}\n{"ts":"2026-12-24T00:00:00+00:00","session":5}\n'
    )
    assert cl.read_entries(vault) == []
    assert cl.pending_reminder(vault, project="p", session_id="x") is None
    assert cl.count_last_7_days(vault, NOW) == {"kural_vardi": 0, "yeni": 0}
    assert not cl.mark_shown(vault, "zz")
    assert rec(vault)
    assert len(cl.read_entries(vault)) == 1


def test_pending_and_mark_shown(vault):
    rec(vault, sid="a", project="p", kind="kural_vardi", rule=H)
    assert cl.pending_reminder(vault, project="p", session_id="a") is None
    assert cl.pending_reminder(vault, project="q", session_id="b") is None
    r = cl.pending_reminder(vault, project="p", session_id="b")
    assert r["kind"] == "kural_vardi" and r["rule"] == H and r["id"] and r["ts"]
    assert cl.mark_shown(vault, r["id"])
    assert cl.pending_reminder(vault, project="p", session_id="b") is None
    assert not cl.mark_shown(vault, r["id"])


def test_count_7_days(vault):
    rec(vault, sid="a", kind="yeni", now=NOW - timedelta(days=1))
    rec(vault, sid="b", kind="kural_vardi", rule=H, now=NOW - timedelta(days=2))
    rec(vault, sid="c", kind="yeni", now=NOW - timedelta(days=8))
    assert cl.count_last_7_days(vault, NOW) == {"kural_vardi": 1, "yeni": 1}


def test_missing_file(vault):
    assert cl.read_entries(vault) == []
    assert not cl.mark_shown(vault, "x")


def test_future_entry_neither_prunes_nor_counts(vault):
    real = datetime.now(timezone.utc)
    assert rec(vault, sid="ileri", now=real + timedelta(days=400))
    assert cl.count_last_7_days(vault, real) == {"kural_vardi": 0, "yeni": 0}
    assert cl.pending_reminder(vault, project="p", session_id="b") is None
    for i in range(3):
        assert rec(vault, sid=f"s{i}", now=real)
    assert len(cl.read_entries(vault)) == 3
    assert cl.count_last_7_days(vault, real) == {"kural_vardi": 0, "yeni": 3}


def test_mark_shown_closes_whole_project_only(vault):
    for i in range(3):
        rec(vault, sid=f"s{i}", now=NOW - timedelta(minutes=i))
    rec(vault, sid="x", project="q")
    assert cl.mark_shown(vault, cl.pending_reminder(vault, project="p", session_id="b")["id"])
    assert cl.pending_reminder(vault, project="p", session_id="c") is None
    assert cl.pending_reminder(vault, project="q", session_id="c") is not None


def test_record_gives_up_fast_when_locked(vault):
    path = cl._path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path):
        start = time.monotonic()
        assert not rec(vault)
        assert time.monotonic() - start < 0.5


@pytest.mark.skipif(os.name != "nt", reason="byte locks on an empty file fail this way only on Windows")
def test_waiter_on_empty_lock_file_waits(tmp_path):
    """The loss with 12 threads: the lock file was still empty while another thread held the lock."""
    import msvcrt

    target = tmp_path / "x"
    with open(tmp_path / "x.lock", "w+b") as holder:
        msvcrt.locking(holder.fileno(), msvcrt.LK_NBLCK, 1)

        def release():
            holder.seek(0)
            msvcrt.locking(holder.fileno(), msvcrt.LK_UNLCK, 1)

        timer = threading.Timer(0.1, release)
        timer.start()
        with file_lock(target, timeout=5):
            pass
        timer.join()


def test_threads_lose_nothing(vault, monkeypatch):
    monkeypatch.setattr(cl, "_RECORD_LOCK_TIMEOUT", 20.0, raising=False)  # leave only losses that are not a timeout
    done = []
    threads = [threading.Thread(target=lambda i=i: done.append(rec(vault, sid=f"s{i}"))) for i in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert done == [True] * 12 and len(cl.read_entries(vault)) == 12


def test_unreadable_log_is_not_overwritten(vault, monkeypatch):
    assert rec(vault, sid="a")
    before = cl._path(vault).read_bytes()
    real = Path.read_bytes

    def busy(self):
        if self.name == cl.LOG_NAME:
            raise PermissionError("busy")
        return real(self)

    with monkeypatch.context() as m:
        m.setattr(Path, "read_bytes", busy)
        assert not rec(vault, sid="b")
    assert cl._path(vault).read_bytes() == before


def test_print_is_content_only_and_has_no_text(vault):
    rules = vault / "Companion" / "Kurallar.md"
    rules.write_text("- Gizemli kural\n", encoding="utf-8")
    assert rec(vault, project="ozelproje")
    os.utime(rules, (NOW.timestamp() + 9999,) * 2)
    assert not cl.rules_changed(vault, "ozelproje")
    rules.write_text("- Gizemsiz kural\n", encoding="utf-8")
    os.utime(rules, (1, 1))
    assert cl.rules_changed(vault, "ozelproje")
    data = (state_dir_for_vault(vault) / cl.PRINT_NAME).read_text("ascii")
    assert re.fullmatch(r'\{"[0-9a-f]{12}": "[0-9a-f]{16}"\}', data)


def test_rule_change_between_corrections_closes_the_older(vault):
    rec(vault, sid="a", now=NOW - timedelta(minutes=5))
    (vault / "Companion" / "Kurallar.md").write_text("- Yeni kural\n", encoding="utf-8")
    rec(vault, sid="b")
    assert [e["shown"] for e in cl.read_entries(vault)] == [True, False]


def test_pending_prefers_the_violated_rule(vault):
    rec(vault, sid="a", kind="kural_vardi", rule=H, now=NOW - timedelta(minutes=5))
    rec(vault, sid="b", kind="yeni")
    assert cl.pending_reminder(vault, project="p", session_id="c")["rule"] == H
