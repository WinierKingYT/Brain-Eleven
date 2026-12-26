"""Every agent change to a note can be undone: saved versions, reversible delete, restore."""

from __future__ import annotations

import json
import os
import shutil
import time

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.install import install
from brain_eleven.runtime.mcp_server import BrainMcpServer
from brain_eleven.vault import (
    NoteConflictError,
    NoteNotFoundError,
    VaultSafetyError,
    deleted_notes,
    init_vault,
    note_create,
    note_delete,
    note_edit,
    note_history,
    note_read,
    note_restore,
    note_version_read,
    search_notes,
)
from brain_eleven.vault import history as history_mod
from brain_eleven.vault.doctor import doctor
from brain_eleven.vault.paths import state_dir_for_vault

REL = "Bilgi/Kavramlar/Kamera.md"


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "Kasa"
    init_vault(root)
    note_create(root, REL, "# Kamera\n\nizometrik sabit açı\n", frontmatter={"title": "Kamera", "type": "decision"})
    return root


def _sha(vault, rel=REL):
    return note_read(vault, rel)["sha256"]


def _set(vault, text, rel=REL):
    return note_edit(vault, rel, expected_hash=_sha(vault, rel), body=text)


def test_edit_keeps_the_old_text_and_restore_undoes_itself(vault):
    path = vault / REL
    first = path.read_bytes()
    _set(vault, "# Kamera\n\nserbest kamera\n")
    second = path.read_bytes()
    assert [v["before"] for v in note_history(vault, REL)["versions"]] == ["edit"]
    assert note_version_read(vault, REL)["content"].encode("utf-8") == first

    assert note_restore(vault, REL)["status"] == "RESTORED"
    assert path.read_bytes() == first
    assert note_restore(vault, REL)["status"] == "RESTORED"  # the newest version is now the text before the restore
    assert path.read_bytes() == second


def test_text_written_by_hand_is_saved_before_an_agent_changes_it(vault):
    path = vault / REL
    raw = "# Kamera\r\n\r\nelle yazıldı\r\n".encode("utf-16")
    path.write_bytes(raw)
    note_edit(vault, REL, expected_hash=_sha(vault), append="ek satır")
    note_restore(vault, REL)
    assert path.read_bytes() == raw


def test_delete_is_reversible_and_visible(vault):
    note_create(vault, "Bilgi/Kavramlar/Oyun.md", "# Oyun\n\nbkz [[Kamera]]\n", frontmatter={"title": "Oyun", "type": "note"})
    before = (vault / REL).read_bytes()
    res = note_delete(vault, REL, expected_hash=_sha(vault), reason="yanlış karar")
    assert res["status"] == "DELETED" and res["backlinks"] == ["Bilgi/Kavramlar/Oyun.md"]
    assert not (vault / REL).exists()
    assert not [h for h in search_notes(vault, "izometrik sabit kamera") if h["rel_path"] == REL]
    gone = deleted_notes(vault)["deleted"]
    assert [(d["path"], d["reason"]) for d in gone] == [(REL, "yanlış karar")]
    daily = "".join(p.read_text(encoding="utf-8") for p in (vault / "Günlük").glob("*.md"))
    assert "silindi: Kamera: yanlış karar" in daily

    note_restore(vault, REL)
    assert (vault / REL).read_bytes() == before
    assert deleted_notes(vault)["deleted"] == []
    assert [h for h in search_notes(vault, "izometrik sabit kamera") if h["rel_path"] == REL]


def test_daily_log_mentions_of_a_deleted_note_are_not_broken_links(vault, tmp_path):
    note_delete(vault, REL, expected_hash=_sha(vault), reason="gereksiz")
    report = doctor(vault, home=tmp_path)
    assert "Günlük/" not in json.dumps(report, ensure_ascii=False).replace("\\\\", "/")


def test_delete_refuses_stale_hash_missing_reason_and_layout_notes(vault):
    with pytest.raises(NoteConflictError):
        note_delete(vault, REL, expected_hash="0" * 64, reason="x")
    with pytest.raises(ValueError):
        note_delete(vault, REL, expected_hash=_sha(vault), reason="  ")
    for rel in ("Companion/Core.md", "Bilgi/index.md", "Bilgi/Etiketler.md"):
        with pytest.raises(ValueError, match="layout"):
            note_delete(vault, rel, expected_hash=_sha(vault, rel), reason="x")
    with pytest.raises(NoteNotFoundError):
        note_restore(vault, "Bilgi/Kavramlar/Yok.md")
    with pytest.raises(ValueError, match="Unknown version"):
        _set(vault, "yeni\n")
        note_restore(vault, REL, "../../x")
    assert (vault / REL).is_file()


def test_a_secret_typed_by_hand_is_not_kept(vault):
    secret = "parola: CokGizli123!"
    (vault / REL).write_text(f"# Kamera\n\n{secret}\n", encoding="utf-8")
    with pytest.raises(VaultSafetyError):
        note_delete(vault, REL, expected_hash=_sha(vault), reason="x")
    assert (vault / REL).is_file()
    # The edit keeps the rest of the old text; the paragraph with the secret is left out.
    (vault / REL).write_text(f"# Kamera\n\nuzun el notu\n\n{secret}\nDEVAMCokGizli123\n", encoding="utf-8")
    assert _set(vault, "# Kamera\n\ntemiz\n")["history"] == "redacted_secret"
    old = note_version_read(vault, REL)["content"]
    assert "uzun el notu" in old and history_mod.REDACTED_LINE in old
    key = "-----BEGIN PRIVATE KEY-----\nCokGizli123AAAA\n-----END PRIVATE KEY-----"
    (vault / REL).write_text(f"# Kamera\n\n{key}\nson\n", encoding="utf-8")
    assert _set(vault, "# Kamera\n\nyine temiz\n")["history"] == "redacted_secret"
    kept = [p.read_text(encoding="utf-8") for p in (state_dir_for_vault(vault) / "history").rglob("*") if p.is_file()]
    assert not [t for t in kept if "CokGizli123" in t]


def test_no_change_without_a_saved_copy(vault, monkeypatch):
    before = (vault / REL).read_bytes()
    sha = _sha(vault)

    def full(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(history_mod, "_write_file", full)
    with pytest.raises(OSError):
        note_edit(vault, REL, expected_hash=sha, append="x")
    with pytest.raises(OSError):
        note_delete(vault, REL, expected_hash=sha, reason="x")
    assert (vault / REL).read_bytes() == before


def test_old_versions_thin_out_but_deletes_stay(vault, monkeypatch):
    now = time.time_ns()
    day = 86_400 * 1_000_000_000
    clock = [now - 400 * day]
    monkeypatch.setattr(history_mod.time, "time_ns", lambda: clock[0])
    save = lambda text, action="edit": history_mod.save_version(vault, REL, text.encode(), action)  # noqa: E731
    dropped = save("çok eski")
    kept_delete = save("silinen", "delete")
    clock[0] = now - 10 * day
    days = [save(f"gün {i}") for i in range(3)]
    clock[0] = now
    recent = [save(f"yeni {i}") for i in range(history_mod.KEEP_RECENT)]
    ids = {v["version"] for v in note_history(vault, REL)["versions"]}
    assert ids == {kept_delete, days[0], *recent}
    assert dropped not in ids


def test_mcp_keeps_scope_and_privacy(vault):
    beta = "Projeler/Beta/Not.md"
    note_create(vault, beta, "# B\n\nbeta metni\n", frontmatter={"title": "B", "project": "Beta", "type": "note"})
    note_delete(vault, beta, expected_hash=_sha(vault, beta), reason="beta sebebi")
    hidden = "Bilgi/Kavramlar/Ozel.md"
    note_create(vault, hidden, "# Ö\n\nözel metin\n", frontmatter={"title": "Ö", "type": "note"})
    note_edit(vault, hidden, expected_hash=_sha(vault, hidden), frontmatter_updates={"visibility": "private"})
    note_edit(vault, hidden, expected_hash=_sha(vault, hidden), append="devam")
    server = BrainMcpServer(vault, project="Alpha")
    assert server._call_tool("brain_note_history", {})["deleted"] == []
    for name, args in (
        ("brain_note_restore", {"path": beta}),
        ("brain_note_history", {"path": beta}),
        ("brain_note_history", {"path": hidden}),
        ("brain_note_restore", {"path": hidden}),
        ("brain_note_delete", {"path": hidden, "expected_sha256": _sha(vault, hidden), "reason": "x"}),
    ):
        with pytest.raises(PermissionError):
            server._call_tool(name, args)
    assert not (vault / beta).exists()

    server._call_tool("brain_note_delete", {"path": REL, "expected_sha256": _sha(vault), "reason": "gereksiz"})
    assert [d["path"] for d in server._call_tool("brain_note_history", {})["deleted"]] == [REL]
    assert server._call_tool("brain_note_restore", {"path": REL})["status"] == "RESTORED"
    with pytest.raises(PermissionError):
        BrainMcpServer(vault, project="Alpha", read_only=True)._call_tool("brain_note_restore", {"path": REL})


def test_cli_round_trip(vault, capsys):
    def run(*args):
        code = main(["--vault", str(vault), *args])
        return code, json.loads(capsys.readouterr().out)

    code, res = run("note-delete", REL, "--expected-hash", _sha(vault), "--reason", "deneme")
    assert code == 0 and res["status"] == "DELETED"
    assert run("note-history")[1]["deleted"][0]["path"] == REL
    version = run("note-history", REL)[1]["versions"][0]["version"]
    assert "izometrik" in run("note-history", REL, "--show", version)[1]["content"]
    assert run("note-restore", REL, "--version", version)[1]["status"] == "RESTORED"


def test_moved_vault_keeps_its_history(tmp_path, vault):
    home = tmp_path / "home"
    home.mkdir()
    install(vault, home=home)
    _set(vault, "# Kamera\n\nserbest\n")
    moved = tmp_path / "Yeni" / "Kasa"
    moved.parent.mkdir()
    shutil.move(os.fspath(vault), os.fspath(moved))
    assert install(moved, home=home)["previous_vault"]["history_carried"] is True
    note_restore(moved, REL)
    assert "izometrik" in (moved / REL).read_text(encoding="utf-8")


def test_mcp_does_not_name_hidden_neighbours(vault):
    for rel, fm in (
        ("Bilgi/Kavramlar/GizliMaas.md", {"visibility": "private"}),
        ("Projeler/Beta/BetaSir.md", {"project": "Beta"}),
        ("Bilgi/Kavramlar/Acik.md", {}),
    ):
        note_create(vault, rel, f"# {rel}\n\nbkz [[Kamera]]\n", frontmatter={"title": rel, "type": "note", **fm})
    server = BrainMcpServer(vault, project="Alpha")
    links = server._call_tool("brain_links", {"note": REL})
    named = [b["src_rel"] for b in links["backlinks"] if not b["src_rel"].startswith("Günlük/")]
    assert named == ["Bilgi/Kavramlar/Acik.md"] and links["backlinks_count"] == len(links["backlinks"])
    res = server._call_tool("brain_note_delete", {"path": REL, "expected_sha256": _sha(vault), "reason": "x"})
    assert res["backlinks"] == ["Bilgi/Kavramlar/Acik.md"]


def test_mcp_hides_versions_from_before_a_note_was_closed(vault):
    rel = "Bilgi/Kavramlar/Gunluk.md"
    note_create(vault, rel, "# G\n\nherkese açık\n", frontmatter={"title": "G", "type": "note"})
    note_edit(vault, rel, expected_hash=_sha(vault, rel), append="ek")
    open_id = note_history(vault, rel)["versions"][0]["version"]
    note_edit(vault, rel, expected_hash=_sha(vault, rel), frontmatter_updates={"visibility": "private"})
    note_delete(vault, rel, expected_hash=_sha(vault, rel), reason="OZEL-NEDEN")
    server = BrainMcpServer(vault, project="Alpha")
    for name in ("brain_note_history", "brain_note_restore"):
        with pytest.raises(PermissionError):
            server._call_tool(name, {"path": rel, "version": open_id})
    # A new public note at the same path shows only its own versions.
    note_create(vault, rel, "# G\n\nyeni açık not\n", frontmatter={"title": "G", "type": "note"})
    note_edit(vault, rel, expected_hash=_sha(vault, rel), append="ek")
    listing = server._call_tool("brain_note_history", {"path": rel})
    assert len(listing["versions"]) == 1 and "OZEL-NEDEN" not in json.dumps(listing, ensure_ascii=False)


def test_interrupted_history_move_finishes_on_the_next_install(tmp_path, vault, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    install(vault, home=home)
    for i in range(3):
        _set(vault, f"# Kamera\n\nsürüm {i}\n")
    note_delete(vault, REL, expected_hash=_sha(vault), reason="eski neden")
    moved = tmp_path / "Yeni" / "Kasa"
    moved.parent.mkdir()
    shutil.move(os.fspath(vault), os.fspath(moved))
    real, calls = history_mod._write_file, []

    def flaky(path, data):
        calls.append(path)
        if len(calls) == 2:
            raise OSError("interrupted")
        real(path, data)

    monkeypatch.setattr(history_mod, "_write_file", flaky)
    with pytest.raises(OSError):
        install(moved, home=home)
    monkeypatch.setattr(history_mod, "_write_file", real)
    install(moved, home=home)
    assert len(note_history(moved, REL)["versions"]) == 4
    assert deleted_notes(moved)["deleted"][0]["reason"] == "eski neden"


def test_damaged_copy_is_refused_and_failed_delete_leaves_nothing(vault, monkeypatch):
    def locked(_path, _before):
        raise PermissionError("in use")

    monkeypatch.setattr(history_mod, "_unlink_with_retry", locked)
    with pytest.raises(PermissionError):
        note_delete(vault, REL, expected_hash=_sha(vault), reason="x")
    assert note_history(vault, REL)["versions"] == []

    _set(vault, "# Kamera\n\nyeni\n")
    copy = next((state_dir_for_vault(vault) / "history").rglob(note_history(vault, REL)["versions"][0]["version"] + ".md"))
    copy.write_bytes(copy.read_bytes()[:12])
    with pytest.raises(ValueError, match="damaged"):
        note_restore(vault, REL)
    assert "yeni" in (vault / REL).read_text(encoding="utf-8")


def test_no_copy_when_the_secret_sits_in_the_frontmatter(vault):
    (vault / REL).write_text("---\ntitle: Kamera\nvisibility: private\nnot: 'parola: CokGizli123!'\n---\n\nözel\n", encoding="utf-8")
    assert _set_public(vault)["history"] == "skipped_secret"
    kept = [note_version_read(vault, REL, v["version"])["content"] for v in note_history(vault, REL)["versions"]]
    assert len(kept) == 1 and "izometrik" in kept[0] and "CokGizli123" not in kept[0]  # only the text from before the hand change


def _set_public(vault):
    return note_edit(vault, REL, expected_hash=_sha(vault), content="---\ntitle: Kamera\n---\n\naçık\n")


def test_note_removed_by_another_program_during_delete_keeps_its_copy(vault, monkeypatch):
    def already_gone(path, _before):
        path.unlink()
        raise FileNotFoundError(path)

    monkeypatch.setattr(history_mod, "_unlink_with_retry", already_gone)
    assert note_delete(vault, REL, expected_hash=_sha(vault), reason="x")["status"] == "DELETED"
    note_restore(vault, REL)
    assert "izometrik" in (vault / REL).read_text(encoding="utf-8")


def test_mcp_survives_a_damaged_copy_and_a_neighbour_removed_by_hand(vault):
    hidden = "Bilgi/Kavramlar/GizliMaas.md"
    note_create(vault, hidden, "# M\n\nbkz [[Kamera]]\n", frontmatter={"title": "M", "type": "note", "visibility": "private"})
    for i in range(3):
        _set(vault, f"# Kamera\n\nsürüm {i}\n")
    oldest = note_history(vault, REL)["versions"][-1]["version"]
    next((state_dir_for_vault(vault) / "history").rglob(f"{oldest}.md")).write_bytes(b"x")
    server = BrainMcpServer(vault, project="Alpha")
    assert len(server._call_tool("brain_note_history", {"path": REL})["versions"]) == 2
    (vault / hidden).unlink()
    assert hidden not in json.dumps(server._call_tool("brain_links", {"note": REL}), ensure_ascii=False)


def test_note_gone_when_delete_looks_again_counts_as_deleted(vault, monkeypatch):
    real = history_mod._unlink_with_retry
    sha = _sha(vault)

    def vanish_first(path, before):
        path.unlink()
        real(path, before)

    monkeypatch.setattr(history_mod, "_unlink_with_retry", vanish_first)
    assert note_delete(vault, REL, expected_hash=sha, reason="x")["status"] == "DELETED"
    assert ["-delete-" in v["version"] for v in note_history(vault, REL)["versions"]] == [True]
    note_restore(vault, REL)
    assert "izometrik" in (vault / REL).read_text(encoding="utf-8")


def test_note_changed_during_delete_stays_and_leaves_no_copy(vault, monkeypatch):
    real = history_mod._unlink_with_retry
    sha = _sha(vault)

    def change_first(path, before):
        path.write_text("başka programın metni", encoding="utf-8")
        real(path, before)

    monkeypatch.setattr(history_mod, "_unlink_with_retry", change_first)
    with pytest.raises(ValueError):
        note_delete(vault, REL, expected_hash=sha, reason="x")
    assert (vault / REL).read_text(encoding="utf-8") == "başka programın metni"
    versions = note_history(vault, REL)["versions"]
    assert [v["before"] for v in versions] == ["edit"]  # nothing was deleted; the text the other program replaced is kept


def test_interrupted_edit_of_a_note_removed_since_keeps_its_new_text(vault):
    from brain_eleven.vault import writer

    target, new = vault / REL, "# Kamera\n\nyarım kalan yeni metin\n".encode()
    temp = writer._write_temp_for_target(target, new)
    writer._write_intent(vault, REL, target, temp, _sha(vault), writer.sha256_bytes(new))
    target.unlink()
    writer.recover_intents(vault)
    assert not target.exists() and not temp.exists()
    note_restore(vault, REL)
    assert target.read_bytes() == new
