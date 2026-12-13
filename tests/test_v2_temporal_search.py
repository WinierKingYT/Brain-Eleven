"""Search with time phrases: "dün", "geçen hafta", "son oturum" pick dated result notes."""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

import pytest

from brain_eleven.vault.index import search_notes
from brain_eleven.vault.temporal import fixed_today, note_date, parse_temporal, strip_temporal_tokens

FIXTURE = Path(__file__).resolve().parents[1] / "evals" / "retrieval" / "fixture_vault"


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


def test_parse_temporal_phrases_and_no_false_matches():
    d = date(2026, 12, 12)  # Saturday
    assert parse_temporal("dün ai-tv'de ne yaptık", d).start == date(2026, 12, 11)
    assert parse_temporal("dünkü iş", d).end == date(2026, 12, 11)
    assert parse_temporal("bugün", d).start == d
    assert parse_temporal("önceki gün", d).start == date(2026, 12, 10)
    assert parse_temporal("3 gün önce", d).start == date(2026, 12, 9)
    week = parse_temporal("bu hafta render", d)
    assert (week.start, week.end) == (date(2026, 12, 7), d)
    last_week = parse_temporal("geçen hafta arayüzde", d)
    assert last_week.start == date(2026, 11, 30) and last_week.end == date(2026, 12, 11)
    month = parse_temporal("geçen ayki fatura", d)
    assert (month.start, month.end) == (date(2026, 11, 1), date(2026, 11, 30))
    assert parse_temporal("en son oturumda ne bitti", d).kind == "last_session"
    iso = parse_temporal("2026-12-05 tarihli not", d)
    assert iso.start == iso.end == date(2026, 12, 5)
    for q in ("dünya haritası", "bu aydınlatma", "sonuç dosyası", "hafta sonu planı", "kontrast oranı", ""):
        assert parse_temporal(q, d) is None, q
    assert strip_temporal_tokens(["dun", "render", "yaptik"], parse_temporal("dün render", d)) == ["render", "yaptik"]
    assert strip_temporal_tokens(["x"], None) == ["x"]


def test_note_date_uses_frontmatter_then_file_name_never_mtime():
    assert note_date("Sonuçlar/x.md", {"created_at": "2026-12-10T18:00:00+03:00"}) == date(2026, 12, 10)
    assert note_date("Sonuçlar/2026-12-08-ai-tv-a.md", {}) == date(2026, 12, 8)
    assert note_date("Projeler/a/Not.md", {}) is None
    assert note_date("Sonuçlar/x.md", {"created_at": "bozuk"}) is None


def test_search_with_time_phrase_puts_dated_result_first(tmp_path):
    vault = tmp_path / "kasa"
    shutil.copytree(FIXTURE, vault)
    with fixed_today("2026-12-09"):
        hits = search_notes(vault, "dün hangi bölümü yeniden render ettik", project="ai-tv", filter_stop_words=True)
    assert hits[0]["rel_path"] == "Sonuçlar/2026-12-08-ai-tv-a1b2c302.md"
    with fixed_today("2026-12-04"):
        hits = search_notes(vault, "son oturumda envanter tarafında ne yapıldı", project="roblox-ui", filter_stop_words=True)
    assert hits[0]["rel_path"] == "Projeler/roblox-ui/Last-Session.md"
    # only the time words: still finds that day's result
    with fixed_today("2026-12-11"):
        hits = search_notes(vault, "dün ne yaptık", project="ai-tv", filter_stop_words=True)
    assert hits and hits[0]["rel_path"] == "Sonuçlar/2026-12-10-ai-tv-a1b2c303.md"
    # other projects' results never come in through the date
    assert all("roblox-ui" not in h["rel_path"] for h in hits)
