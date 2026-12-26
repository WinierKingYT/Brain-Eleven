"""A note changed or deleted by hand in Obsidian can be brought back like an agent's change."""

import pytest

from brain_eleven.vault import (
    deleted_notes, init_vault, note_create, note_delete, note_edit, note_history, note_read, note_restore, note_version_read,
    sync_vault,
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


def _texts(vault):
    """Last word of each saved version, newest first."""
    versions = note_history(vault, REL, sync=False)["versions"]
    return [note_version_read(vault, REL, v["version"])["content"].split()[-1] for v in versions]


def test_edits_by_an_older_process_do_not_move_the_undo_back(vault, monkeypatch):
    import brain_eleven.vault.index as index

    with monkeypatch.context() as old:  # 2.23 knows neither the table nor the check
        old.setattr(index, "_keep_last_seen", lambda *a, **k: None)
        _edit(vault, "# Not\n\nB\n")
        _edit(vault, "# Not\n\nC\n")
    sync_vault(vault)
    assert _texts(vault) == ["B", "hâl"]
    note_restore(vault, REL)
    assert (vault / REL).read_text(encoding="utf-8").split()[-1] == "B"


def test_a_late_copy_goes_before_the_versions_saved_since(vault, monkeypatch):
    import brain_eleven.vault.history as history
    import brain_eleven.vault.index as index

    _hand(vault, "# Not\n\nelle\n")
    with monkeypatch.context() as old:
        old.setattr(index, "_keep_last_seen", lambda *a, **k: None)
        old.setattr(history, "keep_unsynced_change", lambda *a, **k: None)
        _edit(vault, "# Not\n\najan\n")
    sync_vault(vault)
    assert _texts(vault) == ["elle", "hâl"]


def test_a_path_in_other_letter_case_is_the_same_note(vault):
    if not (vault / REL.lower()).exists():
        pytest.skip("case-sensitive disk")
    for body in ("B", "C"):
        note_edit(vault, REL.lower(), expected_hash=note_read(vault, REL)["sha256"], body=f"# Not\n\n{body}\n")
    sync_vault(vault)
    assert _texts(vault) == ["B", "hâl"]


@pytest.mark.parametrize("moved", ["Bilgi/Kavramlar", "."])
def test_undo_works_after_the_folder_was_away(vault, tmp_path, moved):
    _edit(vault, "# Not\n\nB\n")
    away = tmp_path / "uzakta"
    if moved == ".":
        away.mkdir()
        for item in list(vault.iterdir()):
            item.rename(away / item.name)
    else:
        (vault / moved).rename(away)
    sync_vault(vault)
    if moved == ".":
        assert _texts(vault) == ["hâl"]  # an empty vault is out of reach, not deleted
        for item in list(away.iterdir()):
            item.rename(vault / item.name)
    else:
        away.rename(vault / moved)
    assert note_restore(vault, REL)["status"] == "RESTORED"
    assert "ilk hâl" in (vault / REL).read_text(encoding="utf-8")


def test_a_failed_copy_before_our_edit_loses_nothing(vault, monkeypatch):
    import brain_eleven.vault.history as history

    _hand(vault, "# Not\n\nelle\n")
    with monkeypatch.context() as broken:
        broken.setattr(history, "save_version", lambda *a, **k: (_ for _ in ()).throw(OSError("disk dolu")))
        with pytest.raises(OSError):
            _edit(vault, "# Not\n\najan\n")
    sync_vault(vault)
    assert _texts(vault) == ["hâl"]


def test_deleting_right_after_a_hand_change_keeps_both_texts(vault):
    _hand(vault, "# Not\n\nelle\n")
    note_delete(vault, REL, expected_hash=note_read(vault, REL)["sha256"], reason="gereksiz")
    assert _texts(vault) == ["elle", "hâl"]


def test_mcp_undo_sees_hand_changes_and_a_folder_that_was_away(vault, tmp_path):
    from brain_eleven.runtime.mcp_server import BrainMcpServer

    server = BrainMcpServer(vault, project="Alpha")
    _hand(vault, "# Not\n\nelle\n")  # no sync has seen it
    assert server._call_tool("brain_note_restore", {"path": REL})["status"] == "RESTORED"
    assert "ilk hâl" in (vault / REL).read_text(encoding="utf-8")
    _edit(vault, "# Not\n\nB\n")
    (vault / "Bilgi/Kavramlar").rename(tmp_path / "uzakta")
    sync_vault(vault)
    (tmp_path / "uzakta").rename(vault / "Bilgi/Kavramlar")
    assert server._call_tool("brain_note_restore", {"path": REL})["status"] == "RESTORED"
    assert "ilk hâl" in (vault / REL).read_text(encoding="utf-8")


def test_a_clock_set_back_keeps_the_order(vault, monkeypatch):
    import time
    from types import SimpleNamespace

    import brain_eleven.vault.index as index

    _edit(vault, "# Not\n\nB\n")
    _edit(vault, "# Not\n\nC\n")
    back = SimpleNamespace(**{**vars(time), "time_ns": lambda: time.time_ns() - 3600 * 10**9})
    monkeypatch.setattr(index, "time", back)
    for text in ("elle1", "elle2"):
        _hand(vault, f"# Not\n\n{text}\n")
        sync_vault(vault)
    assert _texts(vault) == ["elle1", "C", "B", "hâl"]
