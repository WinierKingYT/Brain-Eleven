"""B38: a note saved by another editor (UTF-16, Turkish ANSI cp1254) no longer stops listings, hooks or doctor."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain_eleven.vault import dispatch_hook, doctor, init_vault, note_create, note_edit, note_read
from brain_eleven.vault.frontmatter import decode_note_bytes, parse_note
from brain_eleven.vault.index import search_notes
from brain_eleven.vault.paths import state_dir_for_vault
from brain_eleven.vault.tasks import list_tasks


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    init_vault(vault)
    return vault


_NOTE = "---\ntitle: Kırpık Balina Kuralı\ntype: decision\nproject: roblox-ui\n---\n\n# Kırpık Balina Kuralı\n\nkirpikbalina menzili çift kontrol edilir.\n"


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le-bom", "utf-16-be-bom", "utf-8-sig", "cp1254"])
def test_decode_never_raises_and_reads_utf16(encoding):
    if encoding == "utf-16-le-bom":
        raw = b"\xff\xfe" + _NOTE.encode("utf-16-le")
    elif encoding == "utf-16-be-bom":
        raw = b"\xfe\xff" + _NOTE.encode("utf-16-be")
    else:
        raw = _NOTE.encode(encoding)
    fm, body = parse_note(decode_note_bytes(raw))
    assert fm.get("project") == "roblox-ui"
    if encoding != "cp1254":
        assert fm.get("title") == "Kırpık Balina Kuralı"
        assert "kirpikbalina" in body


def test_utf16_note_is_found_by_search(tmp_path):
    vault = _vault(tmp_path)
    (vault / "Projeler" / "roblox-ui").mkdir(parents=True, exist_ok=True)
    (vault / "Projeler" / "roblox-ui" / "Balina.md").write_bytes(_NOTE.encode("utf-16"))
    hits = search_notes(vault, "kirpikbalina", project="roblox-ui")
    assert [h["rel_path"] for h in hits][:1] == ["Projeler/roblox-ui/Balina.md"]
    assert hits[0]["title"] == "Kırpık Balina Kuralı"


def test_cp1254_receipt_does_not_empty_session_start(tmp_path):
    vault = _vault(tmp_path)
    note_create(vault, "Projeler/roblox-ui/roblox-ui.md", "# roblox-ui\n\nProje notu.", frontmatter={"title": "roblox-ui", "type": "project", "project": "roblox-ui"})
    receipt = (
        "---\nid: a1b2c3d4\ntype: receipt\nproject: roblox-ui\ncreated_at: 2026-12-14T10:00:00+03:00\n---\n"
        "# İş Sonucu\n\nZıpkın menzili düzeltildi; çalışan şey: ağ gecikmesi.\n"
    )
    (vault / "Sonuçlar").mkdir(exist_ok=True)
    (vault / "Sonuçlar" / "2026-12-14-roblox-ui-a1b2c3d4.md").write_bytes(receipt.encode("cp1254"))
    dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s1", "cwd": str(vault / "Projeler" / "roblox-ui"), "source": "startup"})
    last = json.loads((state_dir_for_vault(vault) / "last-hook.json").read_text(encoding="utf-8"))
    assert last["status"] == "OK", last


def test_cp1254_task_and_companion_do_not_break_list_or_doctor(tmp_path):
    vault = _vault(tmp_path)
    (vault / "Görevler").mkdir(exist_ok=True)
    task = "---\ntitle: Gölge düzelt\ntype: task\nstatus: açık\nproject: roblox-ui\n---\n\n# Gölge düzelt\n"
    (vault / "Görevler" / "Golge.md").write_bytes(task.encode("cp1254"))
    tasks = list_tasks(vault, active_only=False)
    assert any(t.get("path", t.get("rel_path", "")).endswith("Golge.md") for t in tasks), tasks
    companion = vault / "Companion" / "Last-Session.md"
    companion.write_bytes("# Son oturum\n\nçalışılan iş: gölge\n".encode("cp1254"))
    result = doctor(vault)
    assert result.get("status") in ("READY", "ATTENTION"), result.get("status")


def test_edit_of_an_ansi_note_keeps_turkish_letters(tmp_path):
    vault = _vault(tmp_path)
    path = vault / "Bilgi" / "Ansi.md"
    path.write_bytes("# Gölge işi\n\nİğne, şeker\n".encode("cp1254"))
    note_edit(vault, "Bilgi/Ansi.md", expected_hash=note_read(vault, "Bilgi/Ansi.md")["sha256"], append="ğüşıöç")
    assert path.read_text(encoding="utf-8") == "# Gölge işi\n\nİğne, şeker\nğüşıöç\n"


def test_damaged_utf8_is_not_read_as_ansi():
    assert decode_note_bytes("şöyle böyle ığdır".encode() + b"\xfe") == "şöyle böyle ığdır\ufffd"


def test_real_replacement_characters_are_kept(tmp_path):
    vault = _vault(tmp_path)
    path = vault / "Bilgi" / "Bozuk.md"
    path.write_text("# Kay\ufffdp harf\n\n\ufffd\ufffd\n", encoding="utf-8")
    note_edit(vault, "Bilgi/Bozuk.md", expected_hash=note_read(vault, "Bilgi/Bozuk.md")["sha256"], append="ek")
    assert path.read_text(encoding="utf-8") == "# Kay\ufffdp harf\n\n\ufffd\ufffd\nek\n"


def test_secret_in_a_file_that_mixes_utf8_and_ansi_is_found(tmp_path):
    from brain_eleven.runtime import backup
    from brain_eleven.vault.records import vault_yakala

    ansi = "ğüşıöç İĞÜŞ\n".encode("cp1254") * 5
    secret = "şifre: " + "kedi" + "4829xyz\n"
    vault = _vault(tmp_path)
    for data in (ansi + secret.encode(), ("ğüşıöç\n" * 5).encode() + secret.encode("cp1254")):
        assert backup._has_secret(data, {"n.txt"})
        (tmp_path / "ek.txt").write_bytes(data)
        with pytest.raises(ValueError):
            vault_yakala(vault, "ekle", str(tmp_path / "ek.txt"))
    assert not backup._has_secret(ansi + "ğüş düz satır\n".encode(), {"n.txt"})


@pytest.mark.parametrize("label", ["şifre", "Şifre", "ŞİFRE", "şifremiz", "| şifre |", "parolası", "parolanız"])
@pytest.mark.parametrize("ansi_first", [True, False])
def test_a_mixed_note_cannot_hide_a_password_by_an_edit(tmp_path, label, ansi_first):
    from brain_eleven.runtime import backup

    vault = _vault(tmp_path)
    path = vault / "Bilgi" / "Karisik.md"
    secret = f"{label}{'' if '|' in label else ':'} " + "kedi" + "4829xyz\n"
    many = "ğüşıöç düz satır\n" * 6
    data = many.encode("cp1254") + secret.encode() if ansi_first else many.encode() + secret.encode("cp1254")
    path.write_bytes(data)
    assert backup._has_secret(data, {"n.md"})
    with pytest.raises(ValueError):
        note_edit(vault, "Bilgi/Karisik.md", expected_hash=note_read(vault, "Bilgi/Karisik.md")["sha256"], append="ek")
    assert path.read_bytes() == data
