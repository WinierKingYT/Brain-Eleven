"""Tests for G14: Obsidian link extraction, SQLite links table, CLI links, --with-links, and doctor."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import (
    build_query_context,
    doctor,
    get_note_links,
    init_vault,
    note_create,
    note_edit,
    note_read,
    sync_vault,
)
from brain_eleven.vault.index import index_db_path
from brain_eleven.vault.project_map import generate_project_map



@pytest.mark.parametrize(
    ("source", "link", "paths", "expected"),
    [
        ("P/Alt/Not", "Kural", "K U", "U"),
        ("P/Alt/Not", "kural.md", "K U", "U"),
        ("P/Alt/Not", "Kural|K", "K U", "U"),
        ("P/Alt/Not", "Kural#Başlık", "K U", "U"),
        ("P/Alt/Not", "Kural", "K U G", "U"),
        ("P/Alt/Not", "Kural", "K A", "A"),
        ("P/Alt/Not", "Kural", "K A U", "A"),
        ("P/Not", "Kural", "K U", "U"),
        ("Bilgi/Not", "Projeler/Kisa/Kural", "K U", "K"),
        ("P/Alt/Not", "../Kural.md", "K U", "U"),
        ("Bilgi/Not", "Kural", "G B", "G"),
        ("Bilgi/Not", "Kural", "K", "K"),
        ("Bilgi/Not", "Kural", "K U", None),
        ("Bilgi/Not", "kural.md", "K U", None),
        ("Bilgi/Not", "Kural|K", "K U", None),
        ("Bilgi/Not", "Kural#Başlık", "K U", None),
        ("Bilgi/Derin/Not", "Kural", "K U G", None),
        ("Bilgi/Not", "Kural", "K A", None),
        ("Projeler/Diger/Not", "Kural", "K U", None),
        ("Projeler/Diger/Not", "Kural", "K U G", None),
        ("P/Derin/Not", "Kural", "K A U", None),
        ("P/Derin/Not", "Kural", "A U", None),
        ("P/Alt/Not", "Kural", "K G", None),
        ("Bilgi/Derin/Not", "Kural", "K G", None),
    ],
)
def test_project_link_resolution(tmp_path, source, link, paths, expected):
    vault = tmp_path / "k"
    init_vault(vault)
    targets = {
        "K": "Projeler/Kisa/Kural.md",
        "U": "Projeler/UzunProje/Kural.md",
        "A": "Projeler/UzunProje/Alt/Kural.md",
        "G": "Bilgi/Kural.md",
        "B": "Bilgi/Alt/Kural.md",
    }
    for key in paths.split():
        note_create(vault, targets[key], f"# Hedef {key}", allow_similar=True)
    src = source.replace("P/", "Projeler/UzunProje/") + ".md"
    body = f"[Hedef]({link})" if link.startswith("../") else f"[[{link}]]"
    note_create(vault, src, f"# Kaynak\n\n{body}")
    row, = get_note_links(vault, src)["outgoing"]
    assert (row["status"], row["target_rel"]) == (
        ("resolved", targets[expected]) if expected else ("ambiguous", None)
    )


def test_links_only_upgrade_move_and_rebuild(tmp_path):
    vault = tmp_path / "k"
    init_vault(vault)
    src = "Projeler/UzunProje/Alt/Not.md"
    local = "Projeler/UzunProje/Kural.md"
    foreign = "Projeler/Kisa/Kural.md"
    for path in (local, foreign):
        note_create(vault, path, "# Kural", allow_similar=True)
    note_create(vault, src, "# Kaynak\n\n[[Kural]] [[Not]] [[Yok]]",
                frontmatter={"dayanir": ["[[Kural]]"], "yerine": ["[[Kural]]"]})
    with closing(sqlite3.connect(index_db_path(vault))) as db, db:
        db.execute("DELETE FROM meta WHERE key = 'link_resolution_version'")
        db.execute("UPDATE links SET target_rel = ? WHERE target_raw = 'Kural'", (foreign,))
        db.execute(
            "INSERT INTO vectors SELECT rel_path, sha256, 0, 'test', 1, 1, X'0000803F' FROM notes WHERE rel_path = ?",
            (src,),
        )
        before = db.execute("SELECT * FROM last_seen").fetchall()
    rows = get_note_links(vault, src)["outgoing"]
    assert {r["relation"] for r in rows if r["target_rel"] == local} == {"", "based_on", "replaces"}
    result = sync_vault(vault)
    assert result["added"] == result["updated"] == result["removed"] == 0
    assert any(r["target_rel"] == src for r in rows)
    assert any(r["target_raw"] == "Yok" and r["status"] == "unresolved" for r in rows)
    with closing(sqlite3.connect(index_db_path(vault))) as db:
        assert db.execute("SELECT * FROM last_seen").fetchall() == before
        assert db.execute("SELECT vec FROM vectors WHERE rel_path = ?", (src,)).fetchone() == (b"\x00\x00\x80?",)
        db.execute("CREATE TRIGGER avoid_link_rebuild BEFORE DELETE ON links BEGIN SELECT RAISE(ABORT, 'rebuild'); END")
        sync_vault(vault)
        db.execute("DROP TRIGGER avoid_link_rebuild")
    (vault / local).rename(vault / "Projeler/UzunProje/Yeni.md")
    sync_vault(vault)
    moved = get_note_links(vault, src)["outgoing"]
    assert all(
        (r["target_rel"], r["status"]) == (None, "unresolved") for r in moved if r["target_raw"] == "Kural"
    )
    sync_vault(vault, force=True)
    assert get_note_links(vault, src)["outgoing"] == moved


def test_single_foreign_project_requires_explicit_path_or_shared_scope(tmp_path):
    vault = tmp_path / "k"
    init_vault(vault)
    src = "Projeler/Atlas/Not.md"
    target = "Projeler/Bora/Kural.md"
    note_create(vault, target, "# Hedef", frontmatter={"scope": "project"})
    note_create(vault, src, "# Kaynak\n\n[[Kural]] [[Projeler/Bora/Kural]]")
    bare, explicit = get_note_links(vault, src)["outgoing"]
    assert (bare["target_rel"], bare["status"]) == (None, "unresolved")
    assert explicit["target_rel"] == target
    note_edit(vault, target, expected_hash=note_read(vault, target)["sha256"], frontmatter_updates={"scope": "shared"})
    assert all(r["target_rel"] == target for r in get_note_links(vault, src)["outgoing"])
    sync_vault(vault, force=True)
    assert all(r["target_rel"] == target for r in get_note_links(vault, src)["outgoing"])


def test_project_map_counts_one_source_for_multiple_relations(tmp_path):
    vault = tmp_path / "k"
    init_vault(vault)
    note_create(vault, "Projeler/Alpha/Hedef.md", "# Hedef")
    note_create(vault, "Projeler/Alpha/Kaynak.md", "# Kaynak\n\n[[Hedef]] [[Projeler/Alpha/Hedef]]",
                frontmatter={"dayanir": ["[[Hedef]]"], "yerine": ["[[Hedef]]"]})
    generate_project_map(vault, "Alpha")
    body = note_read(vault, "Projeler/Alpha/Harita.md")["body"]
    assert "[[Projeler/Alpha/Hedef|Hedef]] — 1 bağlantı" in body


def test_private_target_does_not_shadow_public_or_disclose_path(tmp_path):
    vault = tmp_path / "k"
    init_vault(vault)
    src = "Projeler/Alpha/Alt/Not.md"
    note_create(vault, "Projeler/Alpha/Kural.md", "# Gizli", frontmatter={"visibility": "private"})
    note_create(vault, "Bilgi/Kural.md", "# Açık")
    note_create(vault, src, "# Kaynak\n\n[[Kural]] [[Projeler/Alpha/Gizli]] [[Gizli]]")
    note_create(vault, "Projeler/Alpha/Gizli.md", "# Gizli", frontmatter={"visibility": "private"})
    info = get_note_links(vault, src)
    assert "Projeler/Alpha/Gizli" not in json.dumps(info)
    assert [r["target_rel"] for r in info["outgoing"]] == ["Bilgi/Kural.md"]
    sync_vault(vault, force=True)
    assert get_note_links(vault, src) == info


def test_private_link_source_and_sole_target(tmp_path):
    vault = tmp_path / "k"
    init_vault(vault)
    private = "Bilgi/Gizli.md"
    public = "Bilgi/Kaynak.md"
    note_create(vault, private, "# Saklı başlık\n\n[[Kaynak]]", frontmatter={"visibility": "private"})
    note_create(vault, public, "# Açık\n\n[[Gizli]]")
    with pytest.raises(FileNotFoundError) as error:
        get_note_links(vault, private)
    assert "Gizli" not in str(error.value) and "Saklı" not in str(error.value)
    links = get_note_links(vault, public)
    assert "Gizli" not in json.dumps(links)
    with closing(sqlite3.connect(index_db_path(vault))) as db:
        assert db.execute("SELECT target_rel, status FROM links WHERE src_rel = ?", (public,)).fetchone() == (
            private, "resolved"
        )


def test_explicit_project_metadata_and_scoped_context(tmp_path):
    vault = tmp_path / "k"
    init_vault(vault)
    src = "Bilgi/Alt/Not.md"
    local = "Bilgi/Uzak/Kural.md"
    foreign = "Projeler/Kisa/Kural.md"
    note_create(vault, local, "# Yerel", frontmatter={"project": "UzunProje"})
    note_create(vault, foreign, "# SaklıAd")
    note_create(vault, src, "# Kaynak\n\nzirvebaglanti [[Kural]] [[Projeler/Kisa/Kural]]",
                frontmatter={"project": "UzunProje", "dayanir": ["[[Kural]]"]})
    ctx = build_query_context(vault, "zirvebaglanti", project="UzunProje", with_links=True)
    assert [r["rel_path"] for r in ctx["hits"]] == [src, local]
    assert "SaklıAd" not in ctx["text"]
    assert foreign not in json.dumps(ctx)


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)


def _dump_links_table(vault) -> list[tuple]:
    db_file = index_db_path(vault)
    conn = sqlite3.connect(db_file)
    try:
        return conn.execute(
            "SELECT src_rel, target_raw, target_rel, kind, status FROM links ORDER BY src_rel, target_raw, kind"
        ).fetchall()
    finally:
        conn.close()


def test_g14_link_forms_resolution_ambiguity_rebuild_and_edits(tmp_path, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)

    # Targets
    note_create(vault, "Bilgi/Kavramlar/StandartKart.md", "# Standart Kart\n\nKart icerigi.")
    note_create(vault, "Bilgi/Kavramlar/BlokHedef.md", "# Blok Hedef\n\nDetay.")
    note_create(vault, "Bilgi/Kavramlar/GomuluNot.md", "# Gomulu Not\n\nGomulu icerik.")
    note_create(vault, "Projeler/Alpha/YerelMd.md", "# Yerel Md\n\nMarkdown link hedefi.")

    # Shortest path resolution: A/Shared.md vs A/Sub/Shared.md (prefer shortest outside same dir)
    note_create(vault, "Bilgi/Kavramlar/Kisa.md", "# Kisa (kök)\n")
    note_create(vault, "Bilgi/Kavramlar/Alt/Kisa.md", "# Kisa (alt)\n")

    # Same-folder preference: Projeler/Alpha/Ortak.md vs Projeler/Beta/Ortak.md (same length!)
    note_create(vault, "Projeler/Alpha/Ortak.md", "# Alpha Ortak\n")
    note_create(vault, "Projeler/Beta/Ortak.md", "# Beta Ortak\n")

    # Truly ambiguous (same length outside caller's folder): Projeler/P1/Belirsiz.md vs Projeler/P2/Belirsiz.md
    note_create(vault, "Projeler/P1/Belirsiz.md", "# Belirsiz 1\n")
    note_create(vault, "Projeler/P2/Belirsiz.md", "# Belirsiz 2\n")

    src_body = (
        "# Kaynak Not\n\n"
        "- Sade: [[StandartKart]]\n"
        "- Alias: [[StandartKart|Görünen Ad]]\n"
        "- Baslik: [[BlokHedef#Alt Baslik]]\n"
        "- Blok: [[BlokHedef#^blk123]]\n"
        "- Gomme: ![[GomuluNot]]\n"
        "- Yerel md: [Yerel](YerelMd.md#sec)\n"
        "- Harici: [Web](https://example.com/a.md) ve [Resim](img.png)\n"
        "- Aynı klasor tercih: [[Ortak]]\n"
        "- En kisa yol tercih: [[Kisa]]\n"
        "- Belirsiz: [[Belirsiz]]\n"
        "- Kayip: [[OlmayanHedef]]\n\n"
        "Inline kod ici `[[KodIcinde]]` yok sayilmali.\n\n"
        "```markdown\n"
        "[[KodBlokHedef]]\n"
        "![[KodBlokGomme]]\n"
        "[md](KodBlok.md)\n"
        "```\n"
    )
    src_created = note_create(
        vault,
        "Projeler/Alpha/Kaynak.md",
        src_body,
        frontmatter={
            "title": "Kaynak Not",
            "project": "Alpha",
            "related": ["[[Bilgi/Kavramlar/StandartKart.md]]"],
        },
    )

    info = get_note_links(vault, "Projeler/Alpha/Kaynak.md")
    by_raw = {(item["target_raw"], item["kind"]): item for item in info["outgoing"]}

    assert by_raw[("StandartKart", "wikilink")]["target_rel"] == "Bilgi/Kavramlar/StandartKart.md"
    assert by_raw[("StandartKart", "wikilink")]["status"] == "resolved"
    assert by_raw[("BlokHedef", "wikilink")]["target_rel"] == "Bilgi/Kavramlar/BlokHedef.md"
    assert by_raw[("GomuluNot", "embed")]["target_rel"] == "Bilgi/Kavramlar/GomuluNot.md"
    assert by_raw[("YerelMd.md", "markdown")]["target_rel"] == "Projeler/Alpha/YerelMd.md"
    assert by_raw[("Bilgi/Kavramlar/StandartKart.md", "wikilink")]["target_rel"] == "Bilgi/Kavramlar/StandartKart.md"
    assert by_raw[("Ortak", "wikilink")]["target_rel"] == "Projeler/Alpha/Ortak.md"
    assert by_raw[("Kisa", "wikilink")]["target_rel"] == "Bilgi/Kavramlar/Kisa.md"
    assert by_raw[("Belirsiz", "wikilink")]["status"] == "ambiguous"
    assert by_raw[("Belirsiz", "wikilink")]["target_rel"] is None
    assert by_raw[("OlmayanHedef", "wikilink")]["status"] == "unresolved"
    assert by_raw[("OlmayanHedef", "wikilink")]["target_rel"] is None

    # Code-block, inline-code, external URL, and non-.md links ignored
    raw_names = {item["target_raw"] for item in info["outgoing"]}
    assert "KodIcinde" not in raw_names
    assert "KodBlokHedef" not in raw_names
    assert "KodBlokGomme" not in raw_names
    assert "KodBlok.md" not in raw_names
    assert "https://example.com/a.md" not in raw_names
    assert "img.png" not in raw_names

    # Backlink lookup + CLI links --json
    back_info = get_note_links(vault, "Bilgi/Kavramlar/BlokHedef.md")
    non_daily_backs = [b for b in back_info["backlinks"] if not b["src_rel"].startswith("Günlük/")]
    assert len(non_daily_backs) == 1
    assert non_daily_backs[0]["src_rel"] == "Projeler/Alpha/Kaynak.md"

    capsys.readouterr()
    assert main(["--vault", str(vault), "links", "Projeler/Alpha/Kaynak.md", "--json"]) == 0
    cli_links = json.loads(capsys.readouterr().out)
    assert cli_links["outgoing_count"] == info["outgoing_count"]

    # Full rebuild reproduces exact same links table
    before_rebuild = _dump_links_table(vault)
    index_db_path(vault).unlink()
    sync_vault(vault)
    assert _dump_links_table(vault) == before_rebuild

    # Edit removing [[OlmayanHedef]] and adding [[Bilgi/Kavramlar/Alt/Kisa.md]] updates links table immediately
    cur = note_read(vault, "Projeler/Alpha/Kaynak.md")
    note_edit(
        vault,
        "Projeler/Alpha/Kaynak.md",
        expected_hash=cur["sha256"],
        replace_old="- Kayip: [[OlmayanHedef]]",
        replace_new="- Yeni: [[Bilgi/Kavramlar/Alt/Kisa.md]]",
    )
    updated_info = get_note_links(vault, "Projeler/Alpha/Kaynak.md")
    updated_raws = {i["target_raw"]: i for i in updated_info["outgoing"]}
    assert "OlmayanHedef" not in updated_raws
    assert updated_raws["Bilgi/Kavramlar/Alt/Kisa.md"]["status"] == "resolved"
    assert updated_raws["Bilgi/Kavramlar/Alt/Kisa.md"]["target_rel"] == "Bilgi/Kavramlar/Alt/Kisa.md"

    # Deleting a linked target updates backlink status to unresolved on next sync
    (vault / "Bilgi" / "Kavramlar" / "GomuluNot.md").unlink()
    sync_vault(vault)
    after_del = get_note_links(vault, "Projeler/Alpha/Kaynak.md")
    by_raw_del = {(i["target_raw"], i["kind"]): i for i in after_del["outgoing"]}
    assert by_raw_del[("GomuluNot", "embed")]["status"] == "unresolved"
    assert by_raw_del[("GomuluNot", "embed")]["target_rel"] is None

    # Unused lint check
    assert src_created["status"] == "CREATED"


def test_g14_context_with_links_caps_scope_doctor_and_contract(tmp_path, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)

    # Create 5 targets linked from Hub1 and Hub2 inside Alpha, plus 1 target in Beta (must be excluded by G2 scope)
    for idx in range(1, 6):
        note_create(
            vault,
            f"Bilgi/Kavramlar/Kart{idx}.md",
            f"# Kart {idx}\n\nBagli standart kart {idx}.",
            frontmatter={"title": f"Kart {idx}", "type": "standard"},
            allow_similar=True,
        )
    note_create(
        vault,
        "Bilgi/Kavramlar/OrtakEk1.md",
        "# Ortak Ek 1\n\nIkincil hedef 1.",
        allow_similar=True,
    )
    note_create(
        vault,
        "Bilgi/Kavramlar/OrtakEk2.md",
        "# Ortak Ek 2\n\nIkincil hedef 2.",
        allow_similar=True,
    )
    note_create(
        vault,
        "Bilgi/Kavramlar/OrtakEk3.md",
        "# Ortak Ek 3\n\nIkincil hedef 3.",
        allow_similar=True,
    )
    note_create(
        vault,
        "Bilgi/Kavramlar/OrtakEk4.md",
        "# Ortak Ek 4\n\nIkincil hedef 4.",
        allow_similar=True,
    )
    note_create(
        vault,
        "Projeler/Beta/GizliHedef.md",
        "# Beta Gizli\n\nBaska proje notu asla sizmamali.",
        frontmatter={"project": "Beta"},
    )

    note_create(
        vault,
        "Projeler/Alpha/Ana1.md",
        "# Alpha Ana 1\n\nzirve_baglanti_sorgu ilk kaynak\n\n[[GizliHedef]] [[Kart1]] [[Kart2]] [[Kart3]] [[Kart4]]",
        frontmatter={"title": "Alpha Ana 1", "project": "Alpha"},
    )
    note_create(
        vault,
        "Projeler/Alpha/Ana2.md",
        "# Alpha Ana 2\n\nzirve_baglanti_sorgu ikinci kaynak\n\n[[Kart5]] [[OrtakEk1]] [[OrtakEk2]] [[OrtakEk3]] [[OrtakEk4]]",
        frontmatter={"title": "Alpha Ana 2", "project": "Alpha"},
        allow_similar=True,
    )
    note_create(
        vault,
        "Projeler/Alpha/Ana3.md",
        "# Alpha Ana 3\n\nzirve_baglanti_sorgu ucuncu kaynak\n\n[[OrtakEk3]] [[OrtakEk4]]",
        frontmatter={"title": "Alpha Ana 3", "project": "Alpha"},
        allow_similar=True,
    )

    # Default off: no via_link notes added
    ctx_off = build_query_context(vault, "zirve_baglanti_sorgu", project="Alpha")
    assert all("via_link" not in h for h in ctx_off["hits"])

    # --with-links on CLI: max 3 per hit, max 6 total, Beta excluded by G2 scope
    capsys.readouterr()
    assert (
        main(
            [
                "--vault",
                str(vault),
                "context",
                "zirve_baglanti_sorgu",
                "--project",
                "Alpha",
                "--max-chars",
                "8000",
                "--with-links",
            ]
        )
        == 0
    )
    ctx_on = json.loads(capsys.readouterr().out)
    linked = [h for h in ctx_on["hits"] if "via_link" in h]
    assert len(linked) == 6
    assert all(h["rel_path"] != "Projeler/Beta/GizliHedef.md" for h in linked)
    per_src: dict[str, int] = {}
    for item in linked:
        per_src[item["via_link"]] = per_src.get(item["via_link"], 0) + 1
    assert all(cnt <= 3 for cnt in per_src.values())

    # Doctor lists unresolved and ambiguous links
    note_create(vault, "Projeler/P1/Cakis.md", "# Cakis 1")
    note_create(vault, "Projeler/P2/Cakis.md", "# Cakis 2")
    note_create(vault, "Bilgi/Kavramlar/DoktorTest.md", "# Doktor Test\n\n[[KirikHedef]] [[Cakis]]")

    doc_res = doctor(vault, home=tmp_path / "fake_home")
    assert doc_res["quality"]["unresolved_links_count"] >= 1
    assert doc_res["quality"]["broken_links_count"] == doc_res["quality"]["unresolved_links_count"]
    assert any(item["target"] == "KirikHedef" for item in doc_res["quality"]["unresolved_links"])
    assert doc_res["quality"]["ambiguous_links_count"] >= 1
    assert any(item["target"] == "Cakis" for item in doc_res["quality"]["ambiguous_links"])

    # contract --json includes links and --with-links
    assert main(["contract", "--json"]) == 0
    contract = json.loads(capsys.readouterr().out)
    by_name = {c["name"]: c for c in contract["commands"]}
    assert "--with-links" in by_name["context"]["flags"]
    assert by_name["links"]["flags"] == ["--json"]


def test_g14_2000_note_sync_stays_fast_with_link_map(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)

    base = vault / "Bilgi" / "Kavramlar"
    for i in range(2000):
        nxt = f"[[note-{(i + 1) % 2000:04d}]]"
        (base / f"note-{i:04d}.md").write_text(
            f"---\ntitle: Not {i:04d}\ntype: learning\n---\n\n# Not {i:04d}\n\nBaglanti {nxt}\n",
            encoding="utf-8",
        )

    t0 = time.perf_counter()
    res = sync_vault(vault)
    elapsed = time.perf_counter() - t0
    assert res["total"] >= 2005
    assert elapsed < 10.0, f"2000-note sync with links took {elapsed:.2f}s"
