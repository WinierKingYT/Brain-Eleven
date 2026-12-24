from datetime import datetime, timedelta, timezone

import pytest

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
