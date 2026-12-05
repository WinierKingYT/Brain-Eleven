"""T24: domain learning notes (Bilgi/<alan>/) with review_at, and stale listing."""

from __future__ import annotations

import json

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import init_vault, note_read, search_notes, sync_vault


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)
    v = tmp_path / "kasa"
    init_vault(v)
    return v


def _run(vault, capsys, *args):
    rc = main(["--vault", str(vault), *args])
    return rc, capsys.readouterr().out


def test_domain_write_path_frontmatter_and_search(vault, capsys):
    rc, out = _run(vault, capsys, "learn", "Ağaç budama", "Kış sonunda budanır zeytinmetin.",
                   "--domain", "Bahçe", "--source", "kitap", "--review-at", "2026-01-10")
    assert rc == 0
    res = json.loads(out)
    assert res["path"].startswith("Bilgi/Bahçe/")
    fm = note_read(vault, res["path"])["frontmatter"]
    assert fm["type"] == "learning" and fm["source"] == "kitap"
    assert str(fm["review_at"]) == "2026-01-10" and str(fm["date"])
    sync_vault(vault)
    assert any(h["rel_path"] == res["path"] for h in search_notes(vault, "zeytinmetin"))


def test_domain_requires_source_and_valid_names(vault, capsys):
    base = ["learn", "T", "içerik"]
    assert _run(vault, capsys, *base, "--domain", "Bahçe")[0] == 2
    for bad in ("../x", "a/b", ".gizli", ".."):
        assert _run(vault, capsys, *base, "--domain", bad, "--source", "s")[0] == 2
    assert _run(vault, capsys, *base, "--domain", "Bahçe", "--source", "s", "--review-at", "2026-13-40")[0] == 2
    assert _run(vault, capsys, *base, "--review-at", "2026-01-01")[0] == 2
    assert not (vault / "Bilgi" / "Bahçe").exists()


def test_stale_listing(vault, capsys):
    for title, dom, at in (("Eski", "A", "2026-01-01"), ("Yeni", "A", "2027-01-01"), ("Başka", "B", "2026-02-01")):
        assert _run(vault, capsys, "learn", title, "içerik " + title, "--domain", dom, "--source", "s", "--review-at", at)[0] == 0
    _, out = _run(vault, capsys, "stale", "--today", "2026-06-01", "--json")
    res = json.loads(out)
    assert [i["title"] for i in res["items"]] == ["Eski", "Başka"]
    assert set(res["items"][0]) >= {"rel_path", "title", "review_at", "source", "date"}
    _, out = _run(vault, capsys, "stale", "--domain", "B", "--today", "2026-06-01", "--json")
    assert [i["title"] for i in json.loads(out)["items"]] == ["Başka"]


def test_contract_lists_new_flags(capsys):
    assert main(["contract", "--json"]) == 0
    c = json.loads(capsys.readouterr().out)
    by = {x["name"]: x for x in c["commands"]}
    assert c["contract"] == 1
    assert {"--domain", "--review-at"} <= set(by["learn"]["flags"])
    assert "stale" in by


def test_domain_nfc_case_length_and_skipped(vault, capsys):
    import unicodedata

    nfd = unicodedata.normalize("NFD", "Bahçe")
    assert _run(vault, capsys, "learn", "Bir", "içerik bir", "--domain", "Bahçe", "--source", "s")[0] == 0
    assert _run(vault, capsys, "learn", "Iki", "içerik iki", "--domain", nfd, "--source", "s")[0] == 0
    assert _run(vault, capsys, "learn", "Uc", "içerik uc", "--domain", "bahçe", "--source", "s")[0] == 0
    dirs = [p.name for p in (vault / "Bilgi").iterdir() if p.name.casefold().startswith("bah")]
    assert dirs == ["Bahçe"]
    assert len(list((vault / "Bilgi" / "Bahçe").glob("*.md"))) == 3
    assert _run(vault, capsys, "learn", "X", "içerik", "--domain", "a" * 250, "--source", "s")[0] == 2
    bad = vault / "Bilgi" / "Bahçe" / "bozuk.md"
    bad.write_text("---\ntitle: Bozuk\nreview_at: yarin\n---\n\ngovde\n", encoding="utf-8")
    _, out = _run(vault, capsys, "stale", "--today", "2026-06-01", "--json")
    sk = json.loads(out)["skipped"]
    assert sk[0]["rel_path"] == "Bilgi/Bahçe/bozuk.md" and sk[0]["reason"]
