"""A note changed or deleted by hand in Obsidian can be brought back like an agent's change."""

import pytest

from brain_eleven.vault import (
    deleted_notes, init_vault, note_create, note_delete, note_edit, note_history, note_read, note_restore, sync_vault,
)
from brain_eleven.vault.paths import state_dir_for_vault

REL = "Bilgi/Kavramlar/Not.md"


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    root = tmp_path / "Kasa"
    init_vault(root)
    note_create(root, REL, "# Not\n\nilk hâl\n")
    return root


def _hand(vault, text):
    (vault / REL).write_bytes(text.encode("utf-8"))


def _edit(vault, body):
    note_edit(vault, REL, expected_hash=note_read(vault, REL)["sha256"], body=body)


@pytest.mark.parametrize("synced", [True, False])
def test_a_hand_change_is_undone_byte_for_byte(vault, synced):
    _hand(vault, "---\nsoz:   ajan\n---\r\n# Not\r\n\r\nelle yazılan\r\n")
    sync_vault(vault)
    before = (vault / REL).read_bytes()
    _hand(vault, "# Not\n\nyanlışlıkla bozuldu\n")
    if synced:
        sync_vault(vault)
    assert note_restore(vault, REL)["status"] == "RESTORED"
    assert (vault / REL).read_bytes() == before
    note_restore(vault, REL)  # and the undo can be undone
    assert "bozuldu" in (vault / REL).read_text(encoding="utf-8")


def test_a_hand_deleted_note_is_listed_and_comes_back(vault):
    before = (vault / REL).read_bytes()
    (vault / REL).unlink()
    entry = next(e for e in deleted_notes(vault)["deleted"] if e["path"] == REL)
    assert entry["before"] == "delete" and "dışında silindi" in entry["reason"]
    note_restore(vault, REL)
    assert (vault / REL).read_bytes() == before


def test_our_own_edit_and_delete_are_saved_once(vault):
    _edit(vault, "# Not\n\nikinci hâl\n")
    sync_vault(vault)
    assert [v["before"] for v in note_history(vault, REL)["versions"]] == ["edit"]
    note_delete(vault, REL, expected_hash=note_read(vault, REL)["sha256"], reason="gereksiz")
    versions = note_history(vault, REL)["versions"]
    assert [v["before"] for v in versions] == ["delete", "edit"] and versions[0]["reason"] == "gereksiz"


def test_agent_edit_right_after_a_hand_change_keeps_both_texts_in_order(vault):
    _hand(vault, "# Not\n\nelle\n")
    _edit(vault, "# Not\n\najan\n")
    assert len(note_history(vault, REL)["versions"]) == 2
    note_restore(vault, REL)
    assert "elle" in (vault / REL).read_text(encoding="utf-8")  # undoing the agent gives the hand-written text
    oldest = note_history(vault, REL)["versions"][-1]["version"]
    note_restore(vault, REL, oldest)
    assert "ilk hâl" in (vault / REL).read_text(encoding="utf-8")


def test_a_moved_note_is_not_reported_as_deleted(vault):
    (vault / REL).rename(vault / "Bilgi" / "Kavramlar" / "Yeni ad.md")
    assert REL not in [e["path"] for e in deleted_notes(vault)["deleted"]]


def test_a_secret_removed_by_hand_is_not_kept(vault):
    key = "ghp_" + "a1B2c3D4" * 5
    _hand(vault, f"# Not\n\nkalan metin\n\nanahtar {key}\n")
    sync_vault(vault)
    _hand(vault, "# Not\n\nkalan metin\n")
    sync_vault(vault)
    folder = state_dir_for_vault(vault) / "history"
    texts = [p.read_text(encoding="utf-8") for p in folder.rglob("*.md")]
    assert any("kalan metin" in t for t in texts) and not any(key in t for t in texts)


def test_a_failed_copy_is_tried_again_and_does_not_break_the_sync(vault, monkeypatch):
    import brain_eleven.vault.history as history

    _hand(vault, "# Not\n\nelle\n")
    real = history.save_version
    monkeypatch.setattr(history, "save_version", lambda *a, **k: (_ for _ in ()).throw(OSError("disk dolu")))
    assert sync_vault(vault)["status"] == "SYNCED"
    monkeypatch.setattr(history, "save_version", real)
    note_restore(vault, REL)
    assert "ilk hâl" in (vault / REL).read_text(encoding="utf-8")
