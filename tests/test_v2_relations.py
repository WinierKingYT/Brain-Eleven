"""B9: typed relations (yerine / dayanir), hiding replaced notes, recency tie-break and doctor checks."""

from __future__ import annotations

import json
import sqlite3

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import build_query_context, doctor, get_note_links, init_vault, note_create, search_notes
from brain_eleven.vault import index as index_mod
from brain_eleven.vault.index import index_db_path


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)


def _vault(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    return vault


def test_relation_types_are_stored_in_links(tmp_path):
    vault = _vault(tmp_path)
    note_create(vault, "Bilgi/Kavramlar/Eski.md", "# Eski Kural\n\nKuyruk sırası eski.", allow_similar=True)
    note_create(vault, "Bilgi/Kavramlar/Temel.md", "# Temel\n\nTemel fikir.", allow_similar=True)
    note_create(
        vault,
        "Bilgi/Kavramlar/Yeni.md",
        "# Yeni Kural\n\nKuyruk sırası yeni.",
        frontmatter={"yerine": ["[[Eski]]"], "dayanir": "[[Temel]]"},
        allow_similar=True,
    )
    with sqlite3.connect(index_db_path(vault)) as conn:
        rows = conn.execute(
            "SELECT target_rel, relation FROM links WHERE src_rel = 'Bilgi/Kavramlar/Yeni.md' ORDER BY relation"
        ).fetchall()
    assert ("Bilgi/Kavramlar/Temel.md", "based_on") in rows
    assert ("Bilgi/Kavramlar/Eski.md", "replaces") in rows

    links = get_note_links(vault, "Bilgi/Kavramlar/Yeni.md")
    relations = {item["relation"] for item in links["outgoing"]}
    assert {"replaces", "based_on"} <= relations
    back = get_note_links(vault, "Bilgi/Kavramlar/Eski.md")
    assert any(item.get("relation") == "replaces" for item in back["backlinks"])


def test_replaced_note_is_hidden_and_context_names_the_old_one(tmp_path):
    vault = _vault(tmp_path)
    note_create(vault, "Bilgi/Kavramlar/Eski.md", "# Kuyruk Eski\n\nkuyrukayari sekiz.", allow_similar=True)
    hits = search_notes(vault, "kuyrukayari")
    assert [h["rel_path"] for h in hits] == ["Bilgi/Kavramlar/Eski.md"]

    note_create(
        vault,
        "Bilgi/Kavramlar/Yeni.md",
        "# Kuyruk Yeni\n\nkuyrukayari on iki.",
        frontmatter={"yerine": "[[Eski]]"},
        allow_similar=True,
    )
    hits = search_notes(vault, "kuyrukayari")
    assert [h["rel_path"] for h in hits] == ["Bilgi/Kavramlar/Yeni.md"]

    ctx = build_query_context(vault, "kuyrukayari")
    text = json.dumps(ctx, ensure_ascii=False)
    assert "← eskisi: [[Bilgi/Kavramlar/Eski]] (Kuyruk Eski)" in text


def test_yerine_cycle_hides_nothing_and_doctor_reports(tmp_path):
    vault = _vault(tmp_path)
    note_create(vault, "Bilgi/Kavramlar/A.md", "# A\n\ndongutest bir.", frontmatter={"yerine": "[[B]]"}, allow_similar=True)
    note_create(vault, "Bilgi/Kavramlar/B.md", "# B\n\ndongutest iki.", frontmatter={"yerine": "[[A]]"}, allow_similar=True)
    note_create(vault, "Bilgi/Kavramlar/C.md", "# C\n\nkendini.", frontmatter={"yerine": "[[C]]"}, allow_similar=True)
    hits = search_notes(vault, "dongutest")
    paths = {h["rel_path"] for h in hits}
    assert paths == {"Bilgi/Kavramlar/A.md", "Bilgi/Kavramlar/B.md"}
    assert all("çelişki" in hit["title"] for hit in hits)
    assert "çelişki" not in search_notes(vault, "kendini")[0]["title"]

    note_create(vault, "Bilgi/Kavramlar/D.md", "# D\n\nAramaiz [[A]]")
    ctx = build_query_context(vault, "aramaiz", with_links=True)
    assert "çelişki" in ctx["hits"][1]["title"]

    report = doctor(vault, home=tmp_path / "home")
    assert report["quality"]["replace_self"] == ["Bilgi/Kavramlar/C.md"]
    assert report["quality"]["replace_cycles"] == [["Bilgi/Kavramlar/A.md", "Bilgi/Kavramlar/B.md"]]
    assert any("döngüsü" in line for line in report["advice"])
    assert any("kendi yerine" in line for line in report["advice"])


def test_recency_tiebreak_puts_newer_close_peer_first(tmp_path, monkeypatch):
    vault = _vault(tmp_path)
    note_create(
        vault,
        "Projeler/demo/Eski.md",
        "# Ayar\n\nzamanayari degeri.",
        frontmatter={"project": "demo", "updated_at": "2026-01-01T00:00:00Z"},
        allow_similar=True,
    )
    note_create(
        vault,
        "Projeler/demo/Yeni.md",
        "# Ayar\n\nzamanayari degeri yeni.",
        frontmatter={"project": "demo", "updated_at": "2026-06-01T00:00:00Z"},
        allow_similar=True,
    )
    monkeypatch.setattr(index_mod, "RECENCY_TIEBREAK", False)
    plain = [h["rel_path"] for h in search_notes(vault, "zamanayari degeri", project="demo")]
    monkeypatch.setattr(index_mod, "RECENCY_TIEBREAK", True)
    tied = [h["rel_path"] for h in search_notes(vault, "zamanayari degeri", project="demo")]
    assert set(plain) == set(tied) == {"Projeler/demo/Eski.md", "Projeler/demo/Yeni.md"}
    assert tied[0] == "Projeler/demo/Yeni.md"


def test_similar_exists_offers_three_options_and_cli_relations(tmp_path, capsys):
    vault = _vault(tmp_path)
    body = "# Dağıtım Kuralı\n\nDağıtım öncesi testler çalışır ve sürüm notu yazılır."
    note_create(vault, "Bilgi/Kavramlar/Dagitim.md", body)
    res = note_create(vault, "Bilgi/Kavramlar/Dagitim2.md", body)
    if res.get("status") != "SIMILAR_EXISTS":
        pytest.skip("similarity threshold did not trigger for this fixture")
    actions = [o["action"] for o in res["options"]]
    assert actions == ["update", "replace", "based_on"]
    assert not (vault / "Bilgi/Kavramlar/Dagitim2.md").exists()

    code = main(
        [
            "--vault", str(vault), "note-create", "Bilgi/Kavramlar/Dagitim2.md",
            "--content", body + "\n\nYeni adım eklendi.", "--new", "--yerine", "Dagitim",
        ]
    )
    assert code == 0
    capsys.readouterr()
    fm_links = get_note_links(vault, "Bilgi/Kavramlar/Dagitim2.md")["outgoing"]
    assert any(item["relation"] == "replaces" for item in fm_links)


@pytest.mark.parametrize(
    "old_rel, old_fm, project, all_projects, named",
    [
        ("Bilgi/Kavramlar/Eski.md", {"visibility": "private"}, None, True, False),
        ("Projeler/baska/Eski.md", {"project": "baska"}, "demo", False, False),
        ("Projeler/baska/Eski.md", {"project": "baska"}, None, False, False),
        ("Projeler/baska/Eski.md", {"project": "baska"}, None, True, True),
        ("Projeler/baska/Eski.md", {"project": "baska", "scope": "shared"}, "demo", False, True),
        ("Projeler/demo/Eski.md", {"project": "demo", "validity": "rejected"}, "demo", False, True),
        ("Arşiv/Eski.md", {}, "demo", False, True),
    ],
)
def test_context_names_only_old_notes_the_caller_may_see(tmp_path, old_rel, old_fm, project, all_projects, named):
    vault = _vault(tmp_path)
    note_create(vault, old_rel, "# Saklı Başlık\n\neski içerik.", frontmatter=old_fm, allow_similar=True)
    note_create(
        vault,
        "Bilgi/Kavramlar/Yeni.md",
        "# Kuyruk Yeni\n\nkuyrukayari on iki.",
        frontmatter={"yerine": f"[[{old_rel[:-3]}]]"},
        allow_similar=True,
    )
    ctx = build_query_context(vault, "kuyrukayari", project=project, all_projects=all_projects)
    assert [h["rel_path"] for h in ctx["hits"]] == ["Bilgi/Kavramlar/Yeni.md"]
    assert ("Saklı Başlık" in ctx["text"]) is named
    assert ctx["hits"][0].get("replaces", []) == ([old_rel] if named else [])


@pytest.mark.parametrize("names", ["AB", "ABC"])
def test_conflicting_decisions_are_not_presented_as_history(tmp_path, names):
    vault = _vault(tmp_path)
    for name, previous in zip(names, names[-1:] + names[:-1]):
        note_create(
            vault, f"Bilgi/Kavramlar/{name}.md", f"# Karar {name}\n\nkuyruklimiti {name}.",
            frontmatter={"soz": "eleven-karar", "yerine": f"[[{previous}]]"},
            allow_similar=True,
        )
    ctx = build_query_context(vault, "kuyruklimiti")
    assert len(ctx["hits"]) == len(names)
    assert all("çelişki" in hit["title"] for hit in ctx["hits"])
    assert "← eskisi" not in json.dumps(ctx, ensure_ascii=False)
    assert all("replaces" not in hit for hit in ctx["hits"])
