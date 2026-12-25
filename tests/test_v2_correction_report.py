from datetime import datetime, timedelta, timezone

from brain_eleven.runtime.weekly_report import format_weekly_report, weekly_report
from brain_eleven.vault import correction_log, init_vault

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
OLD_KEYS = ("days", "hooks", "note_usage", "standards", "notes", "upkeep", "data_sufficiency")


def _vault(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    vault = tmp_path / "vault"
    init_vault(vault)
    return vault


def test_counts_last_7_days_only(tmp_path, monkeypatch):
    vault = _vault(tmp_path, monkeypatch)
    rec = correction_log.record
    rec(vault, session_id="s1", project="p", kind="kural_vardi", rule_hash="abcdef012345", now=NOW - timedelta(days=1))
    rec(vault, session_id="s2", project="p", kind="yeni", rule_hash=None, now=NOW - timedelta(days=2))
    rec(vault, session_id="s3", project="p", kind="yeni", rule_hash=None, now=NOW - timedelta(days=3))
    rec(vault, session_id="s4", project="p", kind="yeni", rule_hash=None, now=NOW - timedelta(days=8))
    data = weekly_report(vault, now=NOW)
    assert data["corrections"] == {"days": 7, "kural_vardi": 1, "yeni": 2, "oturum": 3, "kurala_donusen": 0, "estimate": True}
    for key in OLD_KEYS:
        assert key in data
    line = [x for x in format_weekly_report(data).splitlines() if "tahmin" in x]
    assert len(line) == 1 and "1" in line[0] and "2" in line[0]
    # --days değişse de sayım 7 gün kalır
    assert weekly_report(vault, days=30, now=NOW)["corrections"]["yeni"] == 2


def test_old_data_without_corrections_has_no_line(tmp_path, monkeypatch):
    vault = _vault(tmp_path, monkeypatch)
    data = weekly_report(vault, now=NOW)
    data.pop("corrections")
    assert "tahmin" not in format_weekly_report(data)


def test_corrupt_log_does_not_break_report(tmp_path, monkeypatch):
    vault = _vault(tmp_path, monkeypatch)
    path = correction_log._path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"{bozuk\n\x00\xff not json")
    data = weekly_report(vault, now=NOW)
    assert data["corrections"] == {"days": 7, "kural_vardi": 0, "yeni": 0, "oturum": 0, "kurala_donusen": 0, "estimate": True}
    assert "tahmin" in format_weekly_report(data)
