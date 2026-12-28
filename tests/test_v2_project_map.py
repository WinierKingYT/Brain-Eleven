"""Tests for G17: project Harita.md generation, markers, idempotency, triggers, and scope."""

from __future__ import annotations

import json
import os
import time

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault.hooks import handle_session_start
from brain_eleven.vault import (
    companion_compact,
    doctor,
    generate_project_map,
    init_vault,
    note_create,
    note_edit,
    note_read,
    standard_init,
    task_create,
    write_learning,
)
from brain_eleven.vault.project_map import MAP_END, MAP_START, generate_all_project_maps


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)


def test_session_start_recent_decisions_without_map(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state#test"))
    vault = tmp_path / "kasa"
    init_vault(vault)
    project_dir = vault / "Projeler" / "Alpha"
    project_dir.mkdir()
    for i in range(8):
        args = ["learn", f"Karar {i}", f"Tercih-{i} kullan.", "--project", "Alpha", "--soz", "eleven-karar", "--new"]
        assert main(["--vault", str(vault), *args]) == 0

    for name, metadata in [
        ("Gizli", {"visibility": "private"}),
        ("Yabancı", {"project": "Beta", "scope": "shared"}),
        ("Reddedildi", {"validity": "rejected"}),
        ("Güvensiz", {"trust": "untrusted"}),
        ("Fikir", {"type": "learning", "soz": "eleven-fikir"}),
    ]:
        fm = {"type": "decision", "project": "Alpha", **metadata}
        note_create(vault, f"Bilgi/{name}.md", f"# {name}\n\n{name} içerik", frontmatter=fm)

    def start():
        result = handle_session_start(vault, {"cwd": str(tmp_path / "Alpha"), "session_id": "s"})
        return result.get("hookSpecificOutput", {}).get("additionalContext", "")

    context = start()
    assert not (project_dir / "Harita.md").exists()
    assert sum(f"Tercih-{i}" in context for i in range(8)) == 8
    assert context.index("Tercih-7") < context.index("Tercih-0")
    assert "içerik" not in context
    note_create(vault, "Projeler/Alpha/README.md", "# Alpha\n\nKapsam korunur.")
    assert "Kapsam korunur." in start()
    generate_project_map(vault, "Alpha")
    assert "Tercih-" not in start()


@pytest.mark.parametrize("filename", ["Alpha.md", "Eski.md"])
def test_session_start_skips_replaced_and_foreign_project_notes(tmp_path, filename):
    vault = tmp_path / "kasa"
    init_vault(vault)
    old = f"Projeler/Alpha/{filename}"
    note_create(vault, old, "# Karar\n\nEski tercih", frontmatter={"type": "decision", "soz": "eleven-karar"})
    for project in ("Beta", "Alphâ"):
        note_create(vault, f"Projeler/Alpha/{project}.md", f"# {project}\n\nYabancı tercih", frontmatter={"project": project})
    args = ["learn", "Karar", "Yeni tercih", "--new", "--project", "Alpha", "--soz", "eleven-karar", "--yerine", old]
    assert main(["--vault", str(vault), *args]) == 0
    result = handle_session_start(vault, {"cwd": str(tmp_path / "Alpha"), "session_id": "s"})
    context = result["hookSpecificOutput"]["additionalContext"]
    assert "Yeni tercih" in context
    assert "Eski tercih" not in context
    assert "Yabancı tercih" not in context


def test_g17_sections_caps_backlinks_markers_idempotency_and_scope(tmp_path, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)

    # Create notes across types for Alpha + one note for Beta (must stay isolated)
    note_create(
        vault,
        "Projeler/Alpha/KararAna.md",
        "# Ana Karar\n\nMerkezi mimari.",
        frontmatter={"title": "Ana Karar", "type": "decision", "project": "Alpha", "updated_at": "2026-12-04T10:00:00"},
    )
    note_create(
        vault,
        "Projeler/Alpha/KararEk.md",
        "# Ek Karar\n\n[[KararAna]] referansı ile bağlı.",
        frontmatter={"title": "Ek Karar", "type": "decision", "project": "Alpha", "updated_at": "2026-12-03T10:00:00"},
        allow_similar=True,
    )
    note_create(
        vault,
        "Projeler/Alpha/KararReferans.md",
        "# Referans\n\nYine [[KararAna]] bağlantısı.",
        frontmatter={"title": "Referans", "type": "decision", "project": "Alpha", "updated_at": "2026-12-02T10:00:00"},
    )
    write_learning(vault, "Alpha Ders", "Proje içi ders.", project="Alpha")
    standard_init(vault, "Alpha Stili", domain="ui", project="Alpha")
    note_create(
        vault,
        "Projeler/Alpha/ModelKarne.md",
        "# Model Karnesi: Sonnet\n\nNotlar.",
        frontmatter={"title": "Model Karnesi: Sonnet", "type": "model_card", "project": "Alpha"},
    )
    task_create(vault, "Alpha Görevi", project="Alpha")

    # Over 30 other notes to verify cap at 30 + "(+N not daha)"
    for idx in range(34):
        (vault / "Projeler" / "Alpha").mkdir(parents=True, exist_ok=True)
        (vault / "Projeler" / "Alpha" / f"extra-{idx:02d}.md").write_text(
            f"---\ntitle: Extra Not {idx:02d}\nproject: Alpha\nupdated_at: 2026-12-01T00:{idx:02d}:00\n---\n\n# Extra {idx:02d}\n",
            encoding="utf-8",
        )

    # Unshared Beta note must never appear in Alpha Harita.md
    note_create(
        vault,
        "Projeler/Beta/GizliBeta.md",
        "# Beta Notu\n\nSadece Beta projesine ait.",
        frontmatter={"title": "Beta Notu", "type": "decision", "project": "Beta"},
    )

    capsys.readouterr()
    assert main(["--vault", str(vault), "map", "Alpha"]) == 0
    m1 = json.loads(capsys.readouterr().out)
    assert m1["status"] == "CREATED"
    assert m1["path"] == "Projeler/Alpha/Harita.md"

    harita = note_read(vault, "Projeler/Alpha/Harita.md")
    body = harita["body"]
    assert MAP_START in body and MAP_END in body
    assert harita["frontmatter"]["type"] == "project_map"
    assert harita["frontmatter"]["generated"] is True
    assert "## En Çok Bağlananlar" in body
    assert "[[Projeler/Alpha/KararAna|Ana Karar]] — 2 bağlantı" in body
    assert "## Kararlar" in body
    assert "## Öğrenimler" in body
    assert "## Standartlar" in body
    assert "## Model Karneleri" in body
    assert "## Görevler" in body
    assert "## Diğer Notlar" in body
    assert "*(+4 not daha)*" in body
    assert "GizliBeta" not in body
    # Newest decision (KararAna, 2026-12-04) appears before older KararReferans (2026-12-02)
    assert body.index("KararAna") < body.index("KararReferans")

    # Owner text outside markers is preserved verbatim
    custom_body = (
        "# Alpha — Sahip Başlığı\n\n"
        "Sahibin el ile yazdığı üst not.\n\n"
        + body[body.index(MAP_START) : body.index(MAP_END) + len(MAP_END)]
        + "\n\nSahibin alt notu burada kalmalı.\n"
    )
    note_edit(vault, "Projeler/Alpha/Harita.md", expected_hash=harita["sha256"], body=custom_body)

    note_create(
        vault,
        "Projeler/Alpha/KararYeni.md",
        "# Yeni Karar\n\nGüncelleme tetikleyen not.",
        frontmatter={"title": "Yeni Karar", "type": "decision", "project": "Alpha", "updated_at": "2026-12-04T12:00:00"},
    )
    m2 = generate_project_map(vault, "Alpha")
    assert m2["status"] == "UPDATED"
    after_owner = note_read(vault, "Projeler/Alpha/Harita.md")
    assert "Sahibin el ile yazdığı üst not." in after_owner["content"]
    assert "Sahibin alt notu burada kalmalı." in after_owner["content"]
    assert "KararYeni" in after_owner["content"]

    # Rerun with no changes -> UNCHANGED and byte-identical without touching mtime
    harita_file = vault / "Projeler" / "Alpha" / "Harita.md"
    before_bytes = harita_file.read_bytes()
    before_mtime = os.lstat(harita_file).st_mtime_ns
    time.sleep(0.02)
    m3 = generate_project_map(vault, "Alpha")
    assert m3["status"] == "UNCHANGED"
    assert harita_file.read_bytes() == before_bytes
    assert os.lstat(harita_file).st_mtime_ns == before_mtime

    # Missing markers -> refused (CLI exit 2) and file untouched
    cur_h = note_read(vault, "Projeler/Alpha/Harita.md")
    note_edit(vault, "Projeler/Alpha/Harita.md", expected_hash=cur_h["sha256"], body="# Tamamen Elle\n\nİşaret yok.\n")
    capsys.readouterr()
    assert main(["--vault", str(vault), "map", "Alpha"]) == 2
    err_out = json.loads(capsys.readouterr().out)
    assert err_out["status"] == "FAILED"
    assert "İşaret yok." in note_read(vault, "Projeler/Alpha/Harita.md")["body"]


def test_g17_compact_doctor_fix_context_and_contract(tmp_path, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)

    note_create(
        vault,
        "Projeler/Gamma/Mimari.md",
        "# Gamma Mimari\n\nTemel karar.",
        frontmatter={"title": "Gamma Mimari", "type": "decision", "project": "Gamma"},
    )
    big = "# Gamma — Son Oturumlar\n\n" + "\n\n".join(
        f"## 2026-12-0{idx} · Gamma\n\n" + ("detay " * 50) for idx in range(1, 7)
    )
    note_create(vault, "Projeler/Gamma/Last-Session.md", big)

    # companion_compact regenerates Harita.md automatically
    comp = companion_compact(vault, project="Gamma", max_chars=800, keep_sections=2)
    assert comp["status"] == "COMPACTED"
    assert (vault / "Projeler" / "Gamma" / "Harita.md").is_file()

    # Delete Harita.md and confirm doctor(fix=True) regenerates via map --all flow
    (vault / "Projeler" / "Gamma" / "Harita.md").unlink()
    doc = doctor(vault, home=tmp_path / "fake_home", fix=True)
    assert "maps_regenerated" in doc
    assert (vault / "Projeler" / "Gamma" / "Harita.md").is_file()

    # context --project Gamma with empty or generic query includes Harita.md as first hit
    capsys.readouterr()
    assert main(["--vault", str(vault), "context", "", "--project", "Gamma"]) == 0
    ctx_empty = json.loads(capsys.readouterr().out)
    assert ctx_empty["hits"][0]["rel_path"] == "Projeler/Gamma/Harita.md"

    assert main(["--vault", str(vault), "context", "bu fonksiyonu göster lütfen", "--project", "Gamma"]) == 0
    ctx_generic = json.loads(capsys.readouterr().out)
    assert ctx_generic["hits"][0]["rel_path"] == "Projeler/Gamma/Harita.md"

    # contract --json lists map and doctor --fix
    assert main(["contract", "--json"]) == 0
    contract = json.loads(capsys.readouterr().out)
    by_name = {c["name"]: c for c in contract["commands"]}
    assert by_name["map"]["flags"] == ["--all"]
    assert "--fix" in by_name["doctor"]["flags"]


def test_receipts_section_and_decision_learning_first(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    note_create(
        vault,
        "Projeler/Alpha/KararX.md",
        "# Karar X\n\nMimari karar.",
        frontmatter={"title": "Karar X", "type": "decision", "project": "Alpha", "updated_at": "2026-12-10T10:00:00"},
    )
    write_learning(vault, "Alpha Ders", "Proje içi ders.", project="Alpha")
    for i in range(1, 8):
        note_create(
            vault,
            f"Sonuçlar/kayit-{i}.md",
            f"# Kayıt {i}\n\nİş yapıldı {i}.",
            frontmatter={
                "title": f"Kayıt {i}",
                "type": "receipt",
                "project": "Alpha",
                "updated_at": f"2026-12-0{i}T10:00:00",
            },
            allow_similar=True,
        )
    note_create(
        vault,
        "Projeler/Alpha/Baglayan.md",
        "# Bağlayan\n\n[[KararX]] ve [[Sonuçlar/kayit-7]] ile bağlı.",
        frontmatter={"title": "Bağlayan", "type": "note", "project": "Alpha", "updated_at": "2026-12-11T10:00:00"},
        allow_similar=True,
    )

    first = generate_project_map(vault, "Alpha")
    body = note_read(vault, first["path"])["body"]

    linked_at = body.index("## En Çok Bağlananlar")
    receipts_at = body.index("## Son İş Kayıtları")
    assert body.index("## Kararlar") < linked_at
    assert body.index("## Öğrenimler") < linked_at
    assert linked_at < receipts_at
    receipts = body[receipts_at:]
    for i in range(3, 8):
        assert f"Kayıt {i}" in receipts
    assert "Kayıt 1" not in body and "Kayıt 2" not in body
    assert "*(+2 kayıt daha)*" in body
    assert "Kayıt" not in body[:receipts_at]
    assert "Karar X" in body[linked_at:receipts_at]

    assert generate_project_map(vault, "Alpha")["status"] == "UNCHANGED"


def test_a_project_named_only_in_a_private_note_gets_no_map(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    for project, fm in (("Gizli Şirket", {"visibility": "private"}), ("Gizli Liste", {"visibility": ["private"]}), ("Bitti", {"validity": "rejected"}), ("Açık", {})):
        note_create(
            vault, f"Bilgi/Kavramlar/{project}.md", f"# {project}\n\nnot\n",
            frontmatter={"type": "learning", "project": project, **fm}, allow_similar=True, log_daily=False,
        )
    made = {p["project"] for p in generate_all_project_maps(vault)["projects"]}
    assert "Açık" in made and not made & {"Gizli Şirket", "Gizli Liste", "Bitti"}
    assert not (vault / "Projeler" / "Gizli Şirket").exists()
