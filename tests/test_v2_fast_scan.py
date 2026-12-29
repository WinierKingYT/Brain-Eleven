"""B18: the vault scan keeps the old result and order, and still drops every link."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from brain_eleven.vault import index as ix
from brain_eleven.vault.paths import is_safe_vault_file

FIXTURE = Path(__file__).resolve().parents[1] / "evals" / "retrieval" / "fixture_vault"


def test_uninspectable_note_is_not_treated_as_missing(tmp_path, monkeypatch):
    note = tmp_path / "note.md"
    note.write_text("x", encoding="utf-8")
    assert is_safe_vault_file(tmp_path, tmp_path / "new.md")
    original = os.lstat

    def deny_note(path, *args, **kwargs):
        if Path(path) == note:
            raise PermissionError
        return original(path, *args, **kwargs)

    # Windows can report False from lexists for an inaccessible path.
    monkeypatch.setattr(os.path, "lexists", lambda path: False)
    monkeypatch.setattr(os, "lstat", deny_note)
    assert not is_safe_vault_file(tmp_path, note)


def _old_scan(vault_root: Path) -> list[tuple[str, int, int]]:
    """The pre-B18 scan (os.walk + is_safe_vault_file per path), kept as the reference."""
    found = []
    for dirpath, dirnames, filenames in os.walk(vault_root, followlinks=False):
        current_dir = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and is_safe_vault_file(vault_root, current_dir / d))
        for fname in sorted(filenames):
            if not fname.lower().endswith(".md") or fname.startswith("."):
                continue
            candidate = current_dir / fname
            if not is_safe_vault_file(vault_root, candidate):
                continue
            st = os.lstat(candidate)
            found.append((candidate.relative_to(vault_root).as_posix(), st.st_mtime_ns, st.st_size))
    return found


def _new_scan(vault_root: Path) -> list[tuple[str, int, int]]:
    return [(rel, st.st_mtime_ns, st.st_size) for rel, _p, st in ix._iter_vault_markdown(vault_root)]


def test_b18_same_files_and_order_on_fixture_vault():
    old = _old_scan(FIXTURE)
    assert len(old) > 100
    assert _new_scan(FIXTURE) == old


def test_b18_links_hidden_files_and_other_types_are_skipped(tmp_path):
    root = tmp_path / "Kasa"
    (root / "Bilgi" / "Alt" / "Derin").mkdir(parents=True)
    (root / ".obsidian").mkdir()
    (root / ".obsidian" / "gizli.md").write_text("x", encoding="utf-8")
    (root / "Bilgi" / "b.md").write_text("b", encoding="utf-8")
    (root / "Bilgi" / "A.MD").write_text("a", encoding="utf-8")
    (root / "Bilgi" / "resim.png").write_bytes(b"x")
    (root / "Bilgi" / ".gizli.md").write_text("x", encoding="utf-8")
    (root / "Bilgi" / "Alt" / "Derin" / "d.md").write_text("d", encoding="utf-8")
    (root / "kok.md").write_text("k", encoding="utf-8")
    outside = tmp_path / "Disari"
    outside.mkdir()
    (outside / "sizinti.md").write_text("s", encoding="utf-8")
    links = 0
    for link, target, is_dir in (
        (root / "Bilgi" / "BagliKlasor", outside, True),
        (root / "Bilgi" / "bagli.md", outside / "sizinti.md", False),
        (root / "Bilgi" / "kirik.md", tmp_path / "yok.md", False),
    ):
        try:
            os.symlink(target, link, target_is_directory=is_dir)
            links += 1
        except (OSError, NotImplementedError):
            pass
    new = _new_scan(root)
    assert new == _old_scan(root)
    rels = [r for r, _m, _s in new]
    assert rels == ["kok.md", "Bilgi/A.MD", "Bilgi/b.md", "Bilgi/Alt/Derin/d.md"]
    assert not any("sizinti" in r or "bagli" in r or "kirik" in r for r in rels)
    if links == 0:
        pytest.skip("symlinks not permitted here; order and filters still checked")


def test_b18_linked_vault_root_yields_nothing(tmp_path):
    real = tmp_path / "Gercek"
    real.mkdir()
    (real / "a.md").write_text("a", encoding="utf-8")
    link = tmp_path / "Bag"
    try:
        os.symlink(real, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted here")
    assert ix._iter_vault_markdown(link) == []
