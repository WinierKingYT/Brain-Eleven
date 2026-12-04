"""Tests for G15: similar-note check before note creation (--new / allow_similar)."""

from __future__ import annotations

import json
from pathlib import Path
import time

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import (
    get_note_links,
    init_vault,
    note_create,
    note_read,
    sync_vault,
    write_learning,
)


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)


def test_g15_duplicate_refused_different_allowed_scope_isolated_and_new_links(tmp_path, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)

    orig = note_create(
        vault,
        "Projeler/Alpha/ZipkinFizigi.md",
        "# Zıpkın Mekaniği Kararı\n\nSu altı çift halat gerginliği ve menzil kilidi formülü burada tutulur.",
        frontmatter={"title": "Zıpkın Mekaniği Kararı", "project": "Alpha", "type": "decision"},
    )
    assert orig["status"] == "CREATED"

    # 1. Exact normalized title in same project -> SIMILAR_EXISTS, file not created
    dup_exact = note_create(
        vault,
        "Projeler/Alpha/ZipkinKopya.md",
        "# Zıpkın Mekaniği Kararı\n\nFarklı gövde ama aynı başlık.",
        frontmatter={"title": "Zıpkın Mekaniği Kararı", "project": "Alpha"},
    )
    assert dup_exact["status"] == "SIMILAR_EXISTS"
    assert dup_exact["candidates"][0]["rel_path"] == "Projeler/Alpha/ZipkinFizigi.md"
    assert dup_exact["candidates"][0]["sha256"] == orig["sha256"]
    assert not (vault / "Projeler" / "Alpha" / "ZipkinKopya.md").exists()

    # 2. Near-duplicate title/body -> SIMILAR_EXISTS
    dup_near = note_create(
        vault,
        "Projeler/Alpha/ZipkinMekanigiKararlari.md",
        "# Zıpkın Mekaniği Kararları\n\nSu altı halat gerginliği ve menzil kilidi hesabı.",
        frontmatter={"title": "Zıpkın Mekaniği Kararları", "project": "Alpha"},
    )
    assert dup_near["status"] == "SIMILAR_EXISTS"
    assert not (vault / "Projeler" / "Alpha" / "ZipkinMekanigiKararlari.md").exists()

    # 3. Different topic sharing one or two words -> allowed
    diff = note_create(
        vault,
        "Projeler/Alpha/SesTasarimi.md",
        "# Ses Tasarımı Kararı\n\nOrtam yankısı, derinlik filtresi ve baloncuk efektleri.",
        frontmatter={"title": "Ses Tasarımı Kararı", "project": "Alpha"},
    )
    assert diff["status"] == "CREATED"

    # 4. Another project's non-shared note is NOT a candidate (G2 scope isolation)
    beta_diff = note_create(
        vault,
        "Projeler/Beta/ZipkinMekanigiBeta.md",
        "# Zıpkın Mekaniği Kararı\n\nSu altı çift halat gerginliği ve menzil kilidi formülü burada tutulur.",
        frontmatter={"title": "Zıpkın Mekaniği Kararı", "project": "Beta"},
    )
    assert beta_diff["status"] == "CREATED"

    # 5. CLI --new bypasses block and writes similar_to linked by G14
    capsys.readouterr()
    assert (
        main(
            [
                "--vault",
                str(vault),
                "note-create",
                "Projeler/Alpha/ZipkinV2.md",
                "--content",
                "# Zıpkın Mekaniği Kararı\n\nİkinci faz uzantısı.",
                "--frontmatter",
                '{"title": "Zıpkın Mekaniği Kararı", "project": "Alpha"}',
                "--new",
            ]
        )
        == 0
    )
    cli_created = json.loads(capsys.readouterr().out)
    assert cli_created["status"] == "CREATED"
    assert "[[Projeler/Alpha/ZipkinFizigi]]" in cli_created["similar_to"]

    written_fm = note_read(vault, "Projeler/Alpha/ZipkinV2.md")["frontmatter"]
    assert "[[Projeler/Alpha/ZipkinFizigi]]" in written_fm["similar_to"]
    links_res = get_note_links(vault, "Projeler/Alpha/ZipkinV2.md")
    assert any(
        item["target_rel"] == "Projeler/Alpha/ZipkinFizigi.md" and item["status"] == "resolved"
        for item in links_res["outgoing"]
    )

    # 6. write_learning refuses similar note unless --new / allow_similar=True
    note_create(
        vault,
        "Bilgi/Kavramlar/ÖnbellekDeseni.md",
        "# Önbellek Anahtarlama Deseni\n\nSQLite indeks önbelleği sürüm numarasıyla temizlenir.",
        frontmatter={"title": "Önbellek Anahtarlama Deseni", "type": "learning", "scope": "shared"},
    )
    learn_dup = write_learning(
        vault,
        "Önbellek Anahtarlama Deseni Yeni",
        "SQLite indeks önbelleği sürüm numarasıyla otomatik temizlenir.",
    )
    assert learn_dup["status"] == "SIMILAR_EXISTS"
    learn_ok = write_learning(
        vault,
        "Önbellek Anahtarlama Deseni Yeni",
        "SQLite indeks önbelleği sürüm numarasıyla otomatik temizlenir.",
        allow_similar=True,
    )
    assert learn_ok["status"] == "CREATED"
    assert "similar_to" in learn_ok

    # 7. Skill docs updated and contract --json exposes --new
    repo_root = Path(__file__).resolve().parents[1]
    beyin_skill = (repo_root / "templates" / "claude" / "skills" / "beyin" / "SKILL.md").read_text(encoding="utf-8")
    yakala_skill = (repo_root / "templates" / "claude" / "skills" / "beyin-yakala" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "SIMILAR_EXISTS" in beyin_skill and "--new" in beyin_skill
    assert "SIMILAR_EXISTS" in yakala_skill and "--new" in yakala_skill

    assert main(["contract", "--json"]) == 0
    contract = json.loads(capsys.readouterr().out)
    by_name = {c["name"]: c for c in contract["commands"]}
    assert "--new" in by_name["note-create"]["flags"]
    assert "--new" in by_name["learn"]["flags"]


def test_g15_2000_note_similar_check_within_budget(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)

    base = vault / "Bilgi" / "Kavramlar"
    for i in range(2000):
        (base / f"konu-{i:04d}.md").write_text(
            f"---\ntitle: Konu {i:04d} Tasarımı\ntype: learning\n---\n\n# Konu {i:04d}\n\nBenzersiz token tkn_{i:04d}.\n",
            encoding="utf-8",
        )
    sync_vault(vault)

    t0 = time.perf_counter()
    res = note_create(
        vault,
        "Bilgi/Kavramlar/yeni-konu.md",
        "# Konu 0420 Tasarımı\n\nTekrarlanan içerik tkn_0420.",
        frontmatter={"title": "Konu 0420 Tasarımı", "type": "learning"},
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert res["status"] == "SIMILAR_EXISTS"
    assert res["candidates"][0]["rel_path"] == "Bilgi/Kavramlar/konu-0420.md"
    assert elapsed_ms < 300.0, f"Similar check at 2000 notes took {elapsed_ms:.1f} ms"
