from datetime import datetime, timedelta, timezone

from brain_eleven.runtime.weekly_report import format_weekly_report, weekly_report
from brain_eleven.vault import correction_log, dispatch_hook, init_vault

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
    assert "kuralla eşleşen düzeltme 1" in line[0]
    assert "uyulmadı" not in line[0]
    # --days değişse de sayım 7 gün kalır
    assert weekly_report(vault, days=30, now=NOW)["corrections"]["yeni"] == 2


def test_rule_matches_across_sessions_in_one_project(tmp_path, monkeypatch):
    vault = _vault(tmp_path, monkeypatch)
    (vault / "Companion/Kurallar.md").write_text("# Kurallar\n\n- Raporları Türkçe yaz\n", encoding="utf-8")

    def prompt(project, session):
        cwd = vault / "Projeler" / project
        cwd.mkdir(parents=True, exist_ok=True)
        dispatch_hook(vault, "claude", "UserPromptSubmit", {
            "cwd": str(cwd), "session_id": session, "prompt": "bundan sonra raporları Türkçe yaz",
        })

    prompt("A", "s1")
    prompt("A", "s1")
    prompt("B", "s2")
    entries = correction_log.read_entries(vault)
    assert [e["project"] for e in entries] == ["A", "A", "B"]
    assert all(e["kind"] == "kural_vardi" and e["rule"] == entries[0]["rule"] for e in entries)
    assert "cok_oturumlu_kural" not in weekly_report(vault)["corrections"]

    prompt("A", "s2")
    prompt("A", "s3")
    data = weekly_report(vault, days=1)
    corr = data["corrections"]
    assert corr["cok_oturumlu_kural"] == 1
    assert corr["kural_vardi"] == 5
    assert entries[0]["rule"] not in str(corr)
    assert "birden fazla oturumda eşleşen kural 1" in format_weekly_report(data)


def test_missing_project_or_session_cannot_establish_repetition(tmp_path, monkeypatch):
    vault = _vault(tmp_path, monkeypatch)
    (vault / "Companion/Kurallar.md").write_text("# Kurallar\n\n- Raporları Türkçe yaz\n", encoding="utf-8")
    cwd = vault / "Projeler/A"
    cwd.mkdir(parents=True, exist_ok=True)
    payload = {"cwd": str(cwd), "prompt": "bundan sonra raporları Türkçe yaz"}
    dispatch_hook(vault, "claude", "UserPromptSubmit", payload)
    dispatch_hook(vault, "claude", "UserPromptSubmit", {**payload, "session_id": "s1"})
    entries = correction_log.read_entries(vault)
    assert entries[0]["session"] == correction_log._session_hash("default")
    assert "cok_oturumlu_kural" not in weekly_report(vault)["corrections"]

    for project, session in (("A", ""), ("A", " \t\n\u2003"), ("", "s1"), ("", "s2"), ("  ", "s1"), ("  ", "s2")):
        assert correction_log.record(
            vault, session_id=session, project=project, kind="kural_vardi", rule_hash=entries[0]["rule"]
        )
    corr = weekly_report(vault)["corrections"]
    assert corr["kural_vardi"] == 8
    assert "cok_oturumlu_kural" not in corr


def test_session_hash_normalizes_only_blank_ids():
    assert correction_log._session_hash(" \t\n\u2003") == correction_log._session_hash("")
    assert correction_log._session_hash(" s1 ") != correction_log._session_hash("s1")


def test_only_known_rule_matches_within_seven_days_count(tmp_path, monkeypatch):
    vault = _vault(tmp_path, monkeypatch)
    rule = "abcdef012345"
    for sid, kind, digest, stamp in (
        ("s1", "kural_vardi", rule, NOW - timedelta(days=7)),
        ("s2", "kural_vardi", rule, NOW - timedelta(days=8)),
        ("s3", "kural_vardi", rule, NOW + timedelta(seconds=1)),
        ("s4", "yeni", rule, NOW),
        ("s5", "kural_vardi", None, NOW),
        ("s6", "kural_vardi", None, NOW),
    ):
        assert correction_log.record(vault, session_id=sid, project="p", kind=kind, rule_hash=digest, now=stamp)
    assert "cok_oturumlu_kural" not in weekly_report(vault, days=30, now=NOW)["corrections"]
    assert correction_log.record(vault, session_id="s7", project="p", kind="kural_vardi", rule_hash=rule, now=NOW)
    assert weekly_report(vault, days=1, now=NOW)["corrections"]["cok_oturumlu_kural"] == 1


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
