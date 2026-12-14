"""B19: implicit old-version edges are cached in the index and never go stale."""

from __future__ import annotations

from contextlib import closing
import json
import sqlite3

import pytest

from brain_eleven.vault import init_vault, search_notes
from brain_eleven.vault import index as index_mod
from brain_eleven.vault.index import index_db_path, sync_vault, update_note_in_index

OLD = "Projeler/demo/Kararlar/Kapak-Eski.md"
NEW = "Projeler/demo/Kararlar/Kapak-Yeni.md"
KEY = index_mod._IMPLICIT_CACHE_KEY


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)


def _write(vault, rel, body, date):
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\ntitle: Kapak Görseli Boyutu\ntype: decision\nproject: demo\n"
        f"updated_at: {date}\n---\n# Kapak Görseli Boyutu\n\n{body}\n",
        encoding="utf-8",
    )
    return path


def _cached(vault):
    with closing(sqlite3.connect(index_db_path(vault))) as conn, conn:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (KEY,)).fetchone()
    return None if row is None else json.loads(row[0])


def _paths(vault):
    return [h["rel_path"] for h in search_notes(vault, "kapak gorseli boyutu piksel", project="demo", limit=8)]


def _setup(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    _write(vault, OLD, "Kapak görseli 1280x720 piksel.", "2026-10-06")
    _write(vault, NEW, "Kapak görseli artık 1920x1080 piksel.", "2026-12-05")
    sync_vault(vault)
    return vault


def test_sync_stores_edges_and_search_reads_them(tmp_path, monkeypatch):
    vault = _setup(tmp_path)
    assert _cached(vault) == [[NEW, OLD]]

    def _boom(conn):
        raise AssertionError("search recomputed the edges although the cache was fresh")

    monkeypatch.setattr(index_mod, "_compute_implicit_replace_edges", _boom)
    paths = _paths(vault)
    assert NEW in paths and OLD not in paths


def test_note_write_drops_cache_and_reader_stays_correct(tmp_path):
    vault = _setup(tmp_path)
    # The old note becomes the newest: without a fresh sync the reader must not use the old edge.
    path = _write(vault, OLD, "Kapak görseli yine 1280x720 piksel.", "2026-12-10")
    update_note_in_index(vault, path, OLD)
    assert _cached(vault) is None
    paths = _paths(vault)
    assert OLD in paths and NEW not in paths

    sync_vault(vault)
    assert _cached(vault) == [[OLD, NEW]]


def test_missing_or_broken_cache_is_rebuilt_on_next_sync(tmp_path):
    vault = _setup(tmp_path)
    with closing(sqlite3.connect(index_db_path(vault))) as conn, conn:
        conn.execute("UPDATE meta SET value = 'bozuk' WHERE key = ?", (KEY,))
    paths = _paths(vault)
    assert NEW in paths and OLD not in paths
    with closing(sqlite3.connect(index_db_path(vault))) as conn, conn:
        conn.execute("DELETE FROM meta WHERE key = ?", (KEY,))
    sync_vault(vault)
    assert _cached(vault) == [[NEW, OLD]]


def test_flag_off_ignores_cache(tmp_path, monkeypatch):
    vault = _setup(tmp_path)
    monkeypatch.setattr(index_mod, "IMPLICIT_REPLACE", False)
    assert OLD in _paths(vault)
