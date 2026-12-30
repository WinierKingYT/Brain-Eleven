"""SQLite keyword index, incremental vault sync, and query context builder."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timezone
from difflib import SequenceMatcher
import functools
import hashlib
import json
import math
import os
from pathlib import Path
import posixpath
import re
import sqlite3
import stat
import time
from typing import Any, Collection, NamedTuple
import unicodedata

from brain_eleven.infrastructure.locking import file_lock
from brain_eleven.runtime.capture_safety import has_secret, scrub_lines
from brain_eleven.runtime.path_safety import replace_with_retry

from .frontmatter import (
    SOZ_DECISION,
    UNTRUSTED_LABEL,
    decode_note_bytes,
    escape_headings,
    extract_links,
    extract_title,
    first_meaningful_sentence,
    is_private,
    is_untrusted,
    public_sql,
    note_description,
    note_soz,
    parse_note,
    soz_suffix,
    validate_trace_id,
)
from .paths import is_safe_vault_file, resolve_vault_note, state_dir_for_vault, validate_vault_root
from .search_text import meaningful_tokens, normalize_turkish, token_matches, tokenize

SCHEMA_VERSION = "6"
HOOK_SYNC_INTERVAL_S = 60.0
LAST_FULL_SYNC_FILENAME = "last_full_sync.json"
SIMILAR_BODY_SAMPLE_CHARS = 500
SIMILAR_TITLE_RATIO_THRESHOLD = 0.85
SIMILAR_COMBINED_THRESHOLD = 0.60
SIMILAR_MIN_SHARED_TOKENS = 2
_SKIP_DIR_PREFIX = "."
_SQL_CHUNK = 500


def index_db_path(vault: str | Path) -> Path:
    """Return the SQLite index path outside the vault."""
    return state_dir_for_vault(vault) / "index.sqlite"


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(os.fspath(db_path), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA synchronous=NORMAL")
    except BaseException:
        conn.close()  # a broken index: an open handle would keep Windows from deleting the file
        raise
    return conn


def _is_corrupt_error(exc: BaseException) -> bool:
    """SQLite says the file itself is damaged; "locked", permission and disk errors are not that."""
    code = getattr(exc, "sqlite_errorcode", None) or 0
    return isinstance(exc, sqlite3.DatabaseError) and code & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def drop_corrupt_index(db_path: Path) -> bool:
    """Remove the index file if it is really damaged; the next sync rebuilds it from the notes.

    Stored vectors go with it: they are made again in the background or by ``embed sync``. The check runs again
    under a lock, so of two processes that hit the damage the second one keeps the file the first one rebuilt.
    """
    if not db_path.is_file():
        return False
    with file_lock(db_path):
        try:
            with closing(_connect(db_path)) as conn:
                if conn.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok":
                    return False
        except sqlite3.DatabaseError as exc:
            if not _is_corrupt_error(exc):
                raise
        # Side files first: SQLite ignores a leftover WAL beside a new, empty database.
        for suffix in ("-wal", "-shm"):
            try:
                Path(f"{db_path}{suffix}").unlink(missing_ok=True)
            except PermissionError:
                pass
        from .embeddings import BG_SYNC_STATE_FILENAME

        # The vectors go too: without this the background run would wait hours, thinking nothing changed.
        db_path.with_name(BG_SYNC_STATE_FILENAME).unlink(missing_ok=True)
        damaged = db_path.with_name(f"{db_path.name}.bozuk")
        replace_with_retry(db_path, damaged)
        try:
            damaged.unlink(missing_ok=True)
        except OSError:
            pass  # held open for a moment (antivirus); the next repair overwrites it
    return True


def _ensure_schema(conn: sqlite3.Connection, vault_root: Path) -> bool:
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    rebuilt = False
    if "notes" in tables:
        ver_row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone() if "meta" in tables else None
        stored_ver = str(ver_row[0]) if ver_row else ""
        cols = {col["name"] for col in conn.execute("PRAGMA table_info(notes)").fetchall()}
        if stored_ver != SCHEMA_VERSION or "trace_id" not in cols or "links" not in tables:
            # B9: links gained `relation`; drop it too so the new primary key is created.
            conn.executescript(
                """
                DROP TABLE IF EXISTS links;
                DROP TABLE IF EXISTS note_terms;
                DROP TABLE IF EXISTS notes;
                """
            )
            rebuilt = True

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS notes (
            rel_path TEXT PRIMARY KEY,
            mtime_ns INTEGER NOT NULL,
            size INTEGER NOT NULL,
            sha256 TEXT NOT NULL,
            title TEXT NOT NULL,
            note_type TEXT NOT NULL,
            project TEXT NOT NULL,
            status TEXT NOT NULL,
            validity TEXT NOT NULL,
            visibility TEXT NOT NULL,
            topic TEXT NOT NULL,
            tags_json TEXT NOT NULL,
            links_json TEXT NOT NULL,
            frontmatter_json TEXT NOT NULL,
            body TEXT NOT NULL,
            norm_title TEXT NOT NULL,
            norm_body TEXT NOT NULL,
            norm_tokens_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            trace_id TEXT NOT NULL DEFAULT '' COLLATE NOCASE
        );
        CREATE INDEX IF NOT EXISTS idx_notes_trace_id ON notes(trace_id);
        CREATE TABLE IF NOT EXISTS links (
            src_rel TEXT NOT NULL,
            target_raw TEXT NOT NULL,
            target_rel TEXT,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            relation TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (src_rel, target_raw, kind, relation)
        );
        CREATE TABLE IF NOT EXISTS last_seen (
            fold TEXT PRIMARY KEY,
            rel_path TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            seen_ns INTEGER NOT NULL,
            data BLOB NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_links_src ON links(src_rel);
        CREATE INDEX IF NOT EXISTS idx_links_target ON links(target_rel);
        CREATE TABLE IF NOT EXISTS note_terms (
            term TEXT NOT NULL,
            rel_path TEXT NOT NULL,
            field TEXT NOT NULL,
            freq INTEGER NOT NULL,
            PRIMARY KEY (term, rel_path, field)
        );
        CREATE INDEX IF NOT EXISTS idx_note_terms_term ON note_terms(term);
        CREATE INDEX IF NOT EXISTS idx_note_terms_path ON note_terms(rel_path);
        CREATE TABLE IF NOT EXISTS vectors (
            rel_path TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            chunk INTEGER NOT NULL,
            model TEXT NOT NULL,
            dims INTEGER NOT NULL,
            norm REAL NOT NULL,
            vec BLOB NOT NULL,
            PRIMARY KEY (rel_path, chunk)
        );
        CREATE INDEX IF NOT EXISTS idx_vectors_sha ON vectors(sha256);
        CREATE INDEX IF NOT EXISTS idx_vectors_model ON vectors(model, dims);
        CREATE TABLE IF NOT EXISTS vector_pending (
            rel_path TEXT PRIMARY KEY,
            sha256 TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('vault_path', ?)", (str(vault_root),))
    return rebuilt


def _norm_rel_fold(rel_path: str) -> str:
    return unicodedata.normalize("NFC", rel_path).casefold()


def _infer_project(rel_path: str, frontmatter: dict[str, Any]) -> str:
    proj = frontmatter.get("project")
    if isinstance(proj, str) and proj.strip():
        return proj.strip()
    parts = unicodedata.normalize("NFC", rel_path).split("/")
    if len(parts) >= 3 and parts[0].casefold() == "projeler":
        return parts[1]
    return ""


def _scrub_secret_lines(text: str, *, mark_gaps: bool = False) -> list[str]:
    """Return safe non-empty lines, stripping private-key blocks and secret lines. *mark_gaps* leaves ``""`` for an empty or dropped line."""
    lines = [(line or "").strip() for line in scrub_lines(text)]
    return lines if mark_gaps else [line for line in lines if line]


def _safe_meta(value: str) -> str:
    if not value:
        return ""
    return "[redacted]" if has_secret(value) else value


def _build_note_record(rel_path: str, mtime_ns: int, size: int, raw_bytes: bytes) -> tuple[tuple[Any, ...], list[tuple[str, str, str, int]]]:
    sha = hashlib.sha256(raw_bytes).hexdigest()
    text = decode_note_bytes(raw_bytes)
    fm, body = parse_note(text)
    title = extract_title(rel_path, fm, body)
    plain_fm = {k: v for k, v in fm.items() if k not in RELATION_FIELDS}
    links: list[list[str]] = [[target, kind] for target, kind in extract_links(plain_fm, body)]
    for field, relation in RELATION_FIELDS.items():
        for target, kind in extract_links({field: fm.get(field)}, ""):
            links.append([target, kind, relation])
    tags_raw = fm.get("tags")
    if isinstance(tags_raw, list):
        tags = [str(item).strip() for item in tags_raw if str(item).strip()]
    elif isinstance(tags_raw, str) and tags_raw.strip():
        tags = [tags_raw.strip()]
    else:
        tags = []

    note_type = str(fm.get("type") or "").strip().lower()
    project = _infer_project(rel_path, fm)
    status = str(fm.get("status") or "").strip().lower()
    validity = str(fm.get("validity") or "valid").strip().lower()
    visibility = str(fm.get("visibility") or "public").strip().lower()
    topic = str(fm.get("topic") or "").strip()
    updated_at = str(fm.get("updated_at") or "").strip()
    if not updated_at:
        updated_at = datetime.fromtimestamp(mtime_ns / 1_000_000_000, tz=timezone.utc).isoformat()
    trace_id = str(fm.get("trace_id") or "").strip()
    description = note_description(fm)

    title_meta_text = " ".join([title, topic, project, " ".join(tags), rel_path.rsplit(".", 1)[0].replace("/", " ")])
    title_tokens = tokenize(title_meta_text)
    body_tokens = tokenize(body)
    norm_title = normalize_turkish(title_meta_text)
    norm_body = normalize_turkish(body)

    title_counts = Counter(title_tokens)
    body_counts = Counter(body_tokens)
    desc_counts = Counter(tokenize(description)) if description else Counter()
    all_tokens = {"title": dict(title_counts), "body": dict(body_counts)}

    row = (
        rel_path,
        mtime_ns,
        size,
        sha,
        title,
        note_type,
        project,
        status,
        validity,
        visibility,
        topic,
        json.dumps(tags, ensure_ascii=False),
        json.dumps(links, ensure_ascii=False),
        json.dumps(fm, ensure_ascii=False),
        body,
        norm_title,
        norm_body,
        json.dumps(all_tokens, ensure_ascii=False),
        updated_at,
        trace_id,
    )
    term_rows: list[tuple[str, str, str, int]] = []
    for term, freq in title_counts.items():
        term_rows.append((term, rel_path, "title", freq))
    for term, freq in body_counts.items():
        term_rows.append((term, rel_path, "body", freq))
    for term, freq in desc_counts.items():
        term_rows.append((term, rel_path, "desc", freq))
    return row, term_rows


def _upsert_note_tx(conn: sqlite3.Connection, row: tuple[Any, ...], term_rows: list[tuple[str, str, str, int]]) -> None:
    rel_path = row[0]
    conn.execute(
        """
        INSERT OR REPLACE INTO notes(
            rel_path, mtime_ns, size, sha256, title, note_type, project, status,
            validity, visibility, topic, tags_json, links_json, frontmatter_json,
            body, norm_title, norm_body, norm_tokens_json, updated_at, trace_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        row,
    )
    conn.execute("DELETE FROM note_terms WHERE rel_path = ?", (rel_path,))
    conn.execute("DELETE FROM meta WHERE key = ?", (_IMPLICIT_CACHE_KEY,))
    if term_rows:
        conn.executemany(
            "INSERT INTO note_terms(term, rel_path, field, freq) VALUES (?, ?, ?, ?)",
            term_rows,
        )


# B9: two typed relations, written as frontmatter wikilinks. `yerine` = this note replaces that one
# (the old note leaves search but stays on disk), `dayanir` = this note is based on that one.
RELATION_FIELDS: dict[str, str] = {"yerine": "replaces", "dayanir": "based_on"}
RELATIONS: tuple[str, ...] = tuple(RELATION_FIELDS.values())


def _decode_links_field(links_json: str) -> list[tuple[str, str, str]]:
    try:
        parsed = json.loads(links_json or "[]")
    except json.JSONDecodeError:
        return []
    out: list[tuple[str, str, str]] = []
    if not isinstance(parsed, list):
        return out
    for entry in parsed:
        if isinstance(entry, (list, tuple)) and len(entry) >= 2:
            raw, kind = str(entry[0]).strip(), str(entry[1]).strip() or "wikilink"
            relation = str(entry[2]).strip() if len(entry) >= 3 else ""
            if relation not in RELATIONS:
                relation = ""
            if raw:
                out.append((raw, kind, relation))
        elif isinstance(entry, str) and entry.strip():
            out.append((entry.strip(), "wikilink", ""))
    return out


class _TargetLookup(NamedTuple):
    by_rel_fold: dict[str, str]
    by_stem_fold: dict[str, list[str]]
    att_by_rel_fold: dict[str, str]
    att_by_name_fold: dict[str, list[str]]
    projects: dict[str, str]
    private: set[str]
    shared: set[str]


def _build_target_lookup(
    note_paths: list[str], vault_root: Path, *, projects: dict[str, str] | None = None,
    private: set[str] | None = None, shared: set[str] | None = None,
) -> _TargetLookup:
    by_rel_fold: dict[str, str] = {}
    by_stem_fold: dict[str, list[str]] = {}
    for rel in sorted(note_paths):
        norm_rel = _norm_rel_fold(rel)
        by_rel_fold.setdefault(norm_rel, rel)
        no_ext = norm_rel[:-3] if norm_rel.endswith(".md") else norm_rel
        by_rel_fold.setdefault(no_ext, rel)
        stem = posixpath.basename(no_ext)
        by_stem_fold.setdefault(stem, []).append(rel)

    att_by_rel_fold: dict[str, str] = {}
    att_by_name_fold: dict[str, list[str]] = {}
    att_dir = vault_root / "Gelen" / "Ekler"
    if att_dir.is_dir() and is_safe_vault_file(vault_root, att_dir):
        for att in sorted(att_dir.iterdir(), key=lambda p: p.name.casefold()):
            if att.is_file() and is_safe_vault_file(vault_root, att):
                att_rel = f"Gelen/Ekler/{att.name}"
                att_by_rel_fold.setdefault(_norm_rel_fold(att_rel), att_rel)
                att_by_name_fold.setdefault(_norm_rel_fold(att.name), []).append(att_rel)
    return _TargetLookup(
        by_rel_fold, by_stem_fold, att_by_rel_fold, att_by_name_fold, projects or {}, private or set(), shared or set()
    )


def _index_target_lookup(rows: Collection[sqlite3.Row], vault_root: Path) -> _TargetLookup:
    projects = {r["rel_path"]: r["project"] for r in rows}
    private = {r["rel_path"] for r in rows if is_private(r["visibility"])}
    shared = {r["rel_path"] for r in rows if _note_scope(r["frontmatter_json"]) == "shared"}
    return _build_target_lookup(list(projects), vault_root, projects=projects, private=private, shared=shared)


def _resolve_link(
    src_rel: str,
    target_raw: str,
    kind: str,
    lookup: _TargetLookup,
) -> tuple[str | None, str]:
    by_rel_fold, by_stem_fold, att_by_rel_fold, att_by_name_fold, projects, private, shared = lookup
    clean = unicodedata.normalize("NFC", (target_raw or "").replace("\\", "/").strip())
    if not clean:
        return None, "unresolved"

    # Relative markdown or dot-prefixed path resolved from the source note directory first
    if kind == "markdown" or clean.startswith(("./", "../")):
        src_dir = posixpath.dirname(src_rel)
        joined = posixpath.join(src_dir, clean) if src_dir else clean
        rel_cand = posixpath.normpath(joined)
        if not rel_cand.startswith("..") and rel_cand != ".":
            cand_fold = rel_cand.casefold()
            if cand_fold in by_rel_fold:
                return by_rel_fold[cand_fold], "resolved"

    stripped = clean.lstrip("/")
    raw_fold = stripped.casefold()
    raw_no_ext = raw_fold[:-3] if raw_fold.endswith(".md") else raw_fold

    if "/" in stripped and not stripped.startswith("./"):
        if raw_fold in by_rel_fold:
            return by_rel_fold[raw_fold], "resolved"
        if raw_no_ext in by_rel_fold:
            return by_rel_fold[raw_no_ext], "resolved"
        if raw_fold in att_by_rel_fold:
            return att_by_rel_fold[raw_fold], "resolved"
        return None, "unresolved"

    stem = posixpath.basename(raw_no_ext)
    candidates = by_stem_fold.get(stem, [])
    matches = [m for m in candidates if m not in private]
    src_project = normalize_turkish(projects.get(src_rel) or _infer_project(src_rel, {}))
    if len(matches) == 1 and src_project:
        target = matches[0]
        target_project = normalize_turkish(projects.get(target) or _infer_project(target, {}))
        if target_project and target_project != src_project and target not in shared:
            return None, "unresolved"
    if candidates and not matches:
        return (candidates[0], "resolved") if len(candidates) == 1 else (None, "private")
    if len(matches) == 1:
        return matches[0], "resolved"
    if len(matches) > 1:
        src_dir_fold = _norm_rel_fold(posixpath.dirname(src_rel))
        same_dir = [m for m in matches if _norm_rel_fold(posixpath.dirname(m)) == src_dir_fold]
        if len(same_dir) == 1:
            return same_dir[0], "resolved"
        if len(same_dir) > 1:
            return None, "ambiguous"
        by_project = {m: normalize_turkish(projects.get(m) or _infer_project(m, {})) for m in matches}
        local = [m for m, project in by_project.items() if src_project and project == src_project]
        if local:
            return (local[0], "resolved") if len(local) == 1 else (None, "ambiguous")
        if any(by_project.values()):
            return None, "ambiguous"
        min_len = min(len(m) for m in matches)
        shortest = [m for m in matches if len(m) == min_len]
        if len(shortest) == 1:
            return shortest[0], "resolved"
        return None, "ambiguous"

    att_matches = att_by_name_fold.get(posixpath.basename(raw_fold), [])
    if len(att_matches) == 1:
        return att_matches[0], "resolved"
    if len(att_matches) > 1:
        return None, "ambiguous"
    return None, "unresolved"


_LINK_RESOLUTION_VERSION = "3"


def _links_current(conn: sqlite3.Connection) -> bool:
    version = conn.execute("SELECT value FROM meta WHERE key = 'link_resolution_version'").fetchone()
    return version is not None and version[0] == _LINK_RESOLUTION_VERSION


def _rebuild_links_table(conn: sqlite3.Connection, vault_root: Path) -> None:
    rows = conn.execute("SELECT rel_path, links_json, project, visibility, frontmatter_json FROM notes").fetchall()
    lookup = _index_target_lookup(rows, vault_root)
    link_rows: list[tuple[str, str, str | None, str, str, str]] = []
    for row in rows:
        src_rel = row["rel_path"]
        for target_raw, kind, relation in _decode_links_field(row["links_json"]):
            target_rel, status = _resolve_link(src_rel, target_raw, kind, lookup)
            link_rows.append((src_rel, target_raw, target_rel, kind, status, relation))
    conn.execute("DELETE FROM links")
    conn.execute("INSERT OR REPLACE INTO meta VALUES ('link_resolution_version', ?)", (_LINK_RESOLUTION_VERSION,))
    if link_rows:
        conn.executemany(
            "INSERT OR IGNORE INTO links(src_rel, target_raw, target_rel, kind, status, relation) VALUES (?, ?, ?, ?, ?, ?)",
            link_rows,
        )


# A big vault gets its first copies over several syncs, so one hook stays short.
_LAST_SEEN_BATCH = 500


def _keep_last_seen(conn: sqlite3.Connection, vault_root: Path, only: tuple[str, bytes] | None = None) -> None:
    """Hold each note's exact bytes; when a file changed or vanished, its previous text goes to the note history.

    Runs inside the caller's transaction, after ``notes`` is up to date; *only* is the one note just written.
    Note locks are not taken here: a writer holds its lock while it waits for this transaction. When the copy
    fails, the row stays for the next sync. Keyed without letter case, like the history folders.
    """
    from .history import keep_outside_change, newest_version_ns

    if only is not None:
        fold = _norm_rel_fold(only[0])
        now = {fold: (only[0], hashlib.sha256(only[1]).hexdigest())}
        rows = conn.execute("SELECT fold, rel_path, sha256 FROM last_seen WHERE fold = ?", (fold,)).fetchall()
    else:
        now = {_norm_rel_fold(r["rel_path"]): (r["rel_path"], r["sha256"]) for r in conn.execute("SELECT rel_path, sha256 FROM notes")}
        if not now:
            return  # the whole vault is out of reach, not deleted
        rows = conn.execute("SELECT fold, rel_path, sha256 FROM last_seen").fetchall()
    known = {r["fold"] for r in rows}
    appeared = {sha for fold, (_rel, sha) in now.items() if fold not in known}

    def _read(rel: str, sha: str) -> bytes | None:
        if only is not None:
            return only[1]
        try:
            data = (vault_root / rel).read_bytes()
        except OSError:
            return None
        return data if hashlib.sha256(data).hexdigest() == sha else None  # it changed just now; the next sync sees it

    def _put(fold: str, rel: str, sha: str, data: bytes) -> None:
        # Never before the versions saved so far, even when the clock was set back.
        seen_ns = max(time.time_ns(), newest_version_ns(vault_root, rel) + 1)
        conn.execute("INSERT OR REPLACE INTO last_seen VALUES (?, ?, ?, ?, ?)", (fold, rel, sha, seen_ns, data))

    for row in rows:
        fold = row["fold"]
        rel, sha = now.get(fold, (None, None))
        if sha == row["sha256"]:
            continue
        data = _read(rel, sha) if rel is not None else None
        if rel is not None and data is None:
            continue
        if rel is not None or row["sha256"] not in appeared:  # else it was moved or renamed
            old = conn.execute("SELECT data, seen_ns FROM last_seen WHERE fold = ?", (fold,)).fetchone()
            try:
                keep_outside_change(vault_root, row["rel_path"], bytes(old["data"]), int(old["seen_ns"]), deleted=rel is None)
            except OSError:
                continue
        if data is not None:
            _put(fold, rel, sha, data)
        else:
            conn.execute("DELETE FROM last_seen WHERE fold = ?", (fold,))
    for fold in [f for f in now if f not in known][:_LAST_SEEN_BATCH]:
        rel, sha = now[fold]
        data = _read(rel, sha)
        if data is not None:
            _put(fold, rel, sha, data)


def last_seen(vault_root: Path, clean_rel: str) -> tuple[bytes, int] | None:
    """The note's text at the last sync or write and when that was, or None."""
    db_path = index_db_path(vault_root)
    if not db_path.is_file():
        return None
    try:
        with closing(_connect(db_path)) as conn:
            row = conn.execute("SELECT data, seen_ns FROM last_seen WHERE fold = ?", (_norm_rel_fold(clean_rel),)).fetchone()
        return (bytes(row["data"]), int(row["seen_ns"])) if row else None
    except sqlite3.Error:
        return None


def update_note_in_index(vault: str | Path, abs_path: Path, rel_path: str, raw_bytes: bytes | None = None) -> None:
    """Update a single validated note inside the SQLite index immediately after a write."""
    vault_root = validate_vault_root(vault)
    expected_abs, clean_rel = resolve_vault_note(vault_root, rel_path)
    candidate = Path(abs_path)
    if candidate.resolve(strict=False) != expected_abs.resolve(strict=False) or not is_safe_vault_file(vault_root, candidate):
        raise ValueError(f"Index update path mismatch or unsafe link: {rel_path}")
    db_path = index_db_path(vault_root)
    stat = os.lstat(expected_abs)
    data = raw_bytes if raw_bytes is not None else expected_abs.read_bytes()
    row, term_rows = _build_note_record(clean_rel, stat.st_mtime_ns, stat.st_size, data)
    with closing(_connect(db_path)) as conn:
        rebuilt = _ensure_schema(conn, vault_root)
        conn.execute("BEGIN IMMEDIATE")
        try:
            _upsert_note_tx(conn, row, term_rows)
            rows = conn.execute("SELECT rel_path, project, visibility, frontmatter_json FROM notes").fetchall()
            lookup = _index_target_lookup(rows, vault_root)
            conn.execute("DELETE FROM links WHERE src_rel = ?", (clean_rel,))
            outgoing = []
            for target_raw, kind, relation in _decode_links_field(row[12]):
                target_rel, status = _resolve_link(clean_rel, target_raw, kind, lookup)
                outgoing.append((clean_rel, target_raw, target_rel, kind, status, relation))
            if outgoing:
                conn.executemany(
                    "INSERT OR IGNORE INTO links(src_rel, target_raw, target_rel, kind, status, relation) VALUES (?, ?, ?, ?, ?, ?)",
                    outgoing,
                )
            clean_stem = posixpath.basename(_norm_rel_fold(clean_rel).removesuffix(".md"))
            existing_links = conn.execute(
                "SELECT src_rel, target_raw, target_rel, kind, status FROM links WHERE src_rel != ?",
                (clean_rel,),
            ).fetchall()
            refreshed: list[tuple[str | None, str, str, str, str]] = []
            for lrow in existing_links:
                raw_no_ext = _norm_rel_fold(lrow["target_raw"]).removesuffix(".md")
                if posixpath.basename(raw_no_ext) == clean_stem or lrow["target_rel"] == clean_rel:
                    new_target, new_status = _resolve_link(lrow["src_rel"], lrow["target_raw"], lrow["kind"], lookup)
                    if new_target != lrow["target_rel"] or new_status != lrow["status"]:
                        refreshed.append((new_target, new_status, lrow["src_rel"], lrow["target_raw"], lrow["kind"]))
            if refreshed:
                conn.executemany(
                    "UPDATE links SET target_rel = ?, status = ? WHERE src_rel = ? AND target_raw = ? AND kind = ?",
                    refreshed,
                )
            _keep_last_seen(conn, vault_root, (clean_rel, data))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    if rebuilt:
        try:
            marker = state_dir_for_vault(vault_root) / "index-stale.marker"
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("schema_upgrade", encoding="utf-8")
        except OSError:
            pass


def _is_link_stat(st: os.stat_result) -> bool:
    # Symlink, or a Windows reparse point (junction) that Path.is_symlink() misses.
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def _iter_vault_markdown(vault_root: Path) -> list[tuple[str, Path, os.stat_result]]:
    """List vault Markdown files with no link or reparse point on the way.

    B18: the root chain is checked once (``validate_vault_root`` + the root itself) and every entry
    is checked as it is met, so a kept directory's ancestors never need re-checking. Same result and
    order as the earlier ``os.walk`` + per-path ``is_safe_vault_file`` scan, without its per-file
    ancestor walk and ``resolve`` (most of a full sync's time on Windows).
    """
    found: list[tuple[str, Path, os.stat_result]] = []
    if not vault_root.is_dir():
        return found
    try:
        if _is_link_stat(os.lstat(vault_root)):
            return found
    except OSError:
        return found

    def _walk(dir_path: Path, rel_prefix: str) -> None:
        try:
            with os.scandir(dir_path) as it:
                entries = list(it)
        except OSError:
            return
        dirs: list[tuple[str, Path]] = []
        files: list[tuple[str, Path]] = []
        for entry in entries:
            name = entry.name
            if name.startswith(_SKIP_DIR_PREFIX):
                continue
            try:
                is_dir = entry.is_dir()  # follows links, like os.walk; links are dropped below
            except OSError:
                is_dir = False
            if is_dir:
                dirs.append((name, dir_path / name))
            elif name.lower().endswith(".md"):
                files.append((name, dir_path / name))
        for name, path in sorted(files):
            try:
                st = os.lstat(path)
            except OSError:
                continue
            if _is_link_stat(st):
                continue
            found.append((f"{rel_prefix}{name}", path, st))
        for name, path in sorted(dirs):
            try:
                if _is_link_stat(os.lstat(path)):
                    continue
            except OSError:
                continue
            _walk(path, f"{rel_prefix}{name}/")

    _walk(vault_root, "")
    return found


_SYNC_TRIES = 5
_REPAIR_WAIT_S = 3.0
_REPAIR_CODES = (sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_BUSY)
# A hook has 3 s, so a big rebuild is committed in parts and the next hook goes on from there.
_SYNC_BATCH = 100


def sync_vault(vault: str | Path, *, force: bool = False) -> dict[str, Any]:
    """Incrementally synchronize all Markdown notes in *vault* into index.sqlite; a damaged index is rebuilt once."""
    started = time.monotonic()
    dropped = False
    for left in range(_SYNC_TRIES - 1, -1, -1):
        try:
            return _sync_vault(vault, force=force)
        except sqlite3.DatabaseError as exc:
            damaged = _is_corrupt_error(exc) and not dropped
            # A process that is replacing a damaged file makes the others fail at once. An ordinary lock has
            # already waited out busy_timeout by now and is raised as before.
            passing = (getattr(exc, "sqlite_errorcode", None) or 0) & 0xFF in _REPAIR_CODES
            if not left or not (damaged or (passing and time.monotonic() - started < _REPAIR_WAIT_S)):
                raise
        if damaged:
            try:
                drop_corrupt_index(index_db_path(vault))
                dropped = True
                continue
            except sqlite3.OperationalError:
                pass  # another process is at it; look again
        time.sleep(0.1)
    raise AssertionError("unreachable")


def _sync_vault(vault: str | Path, *, force: bool = False) -> dict[str, Any]:
    vault_root = validate_vault_root(vault)
    intents_dir = state_dir_for_vault(vault_root) / "intents"
    if intents_dir.is_dir() and any(intents_dir.glob("*.json")):
        from .writer import recover_intents

        recover_intents(vault_root)
    db_path = index_db_path(vault_root)
    disk_files = _iter_vault_markdown(vault_root)

    stale_marker = state_dir_for_vault(vault_root) / "index-stale.marker"
    unfinished = stale_marker.is_file()  # an earlier run stopped before it built the links
    added = updated = removed = unchanged = 0
    with closing(_connect(db_path)) as conn:
        _ensure_schema(conn, vault_root)
        conn.execute("BEGIN IMMEDIATE")
        try:
            existing: dict[str, tuple[int, int, str]] = {}
            for row in conn.execute("SELECT rel_path, mtime_ns, size, sha256 FROM notes"):
                existing[row["rel_path"]] = (int(row["mtime_ns"]), int(row["size"]), str(row["sha256"]))

            seen_paths: set[str] = set()
            for rel_path, abs_path, st in disk_files:
                seen_paths.add(rel_path)
                prev = existing.get(rel_path)
                if not force and prev is not None and prev[0] == st.st_mtime_ns and prev[1] == st.st_size:
                    unchanged += 1
                    continue
                try:
                    raw_bytes = abs_path.read_bytes()
                except OSError:
                    continue
                row_data, term_rows = _build_note_record(rel_path, st.st_mtime_ns, st.st_size, raw_bytes)
                _upsert_note_tx(conn, row_data, term_rows)
                if prev is None:
                    added += 1
                else:
                    updated += 1
                if (added + updated) % _SYNC_BATCH == 0:
                    stale_marker.write_text("unfinished", encoding="utf-8")
                    conn.execute("COMMIT")
                    conn.execute("BEGIN IMMEDIATE")

            stale = [path for path in existing if path not in seen_paths]
            if stale:
                conn.executemany("DELETE FROM links WHERE src_rel = ?", [(p,) for p in stale])
                conn.executemany("DELETE FROM note_terms WHERE rel_path = ?", [(p,) for p in stale])
                conn.executemany("DELETE FROM vectors WHERE rel_path = ?", [(p,) for p in stale])
                conn.executemany("DELETE FROM vector_pending WHERE rel_path = ?", [(p,) for p in stale])
                conn.executemany("DELETE FROM notes WHERE rel_path = ?", [(p,) for p in stale])
                removed = len(stale)

            changed = added or updated or removed or force or unfinished
            if changed or not _links_current(conn):
                _rebuild_links_table(conn, vault_root)
            cache_missing = (
                conn.execute("SELECT 1 FROM meta WHERE key = ?", (_IMPLICIT_CACHE_KEY,)).fetchone() is None
            )
            if changed or cache_missing:
                _store_implicit_replace_edges(conn)
            _keep_last_seen(conn, vault_root)

            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        total = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]

    stale_marker.unlink(missing_ok=True)

    summary = {
        "status": "SYNCED",
        "added": added,
        "updated": updated,
        "removed": removed,
        "unchanged": unchanged,
        "total": int(total),
        "db_path": str(db_path),
    }
    try:
        _write_last_full_sync(vault_root, summary)
    except OSError:
        pass
    return summary


def last_full_sync_path(vault: str | Path) -> Path:
    """Return path to out-of-vault ``last_full_sync.json`` tracking last full scan."""
    return state_dir_for_vault(vault) / LAST_FULL_SYNC_FILENAME


def _snapshot_dir_mtimes(vault_root: Path) -> dict[str, int]:
    """Capture mtime_ns of vault root, top-level folders, and nested Bilgi/Projeler subdirs."""
    mtimes: dict[str, int] = {}
    if not vault_root.is_dir():
        return mtimes
    try:
        mtimes["."] = os.lstat(vault_root).st_mtime_ns
    except OSError:
        return mtimes

    def _scan_children(parent: Path, prefix: str, recurse_names: set[str] | None = None) -> None:
        try:
            with os.scandir(parent) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            if entry.name.startswith(_SKIP_DIR_PREFIX):
                continue
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                sub_path = Path(entry.path)
                if not is_safe_vault_file(vault_root, sub_path):
                    continue
                rel = f"{prefix}/{entry.name}" if prefix else entry.name
                mtimes[rel] = entry.stat(follow_symlinks=False).st_mtime_ns
                if recurse_names and entry.name.casefold() in recurse_names:
                    _scan_children(sub_path, rel, None)
            except OSError:
                continue

    _scan_children(vault_root, "", {"bilgi", "projeler"})
    return mtimes


def _write_last_full_sync(vault_root: Path, result: dict[str, Any]) -> None:
    target = last_full_sync_path(vault_root)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "synced_at": datetime.now(timezone.utc).isoformat(),
        "wall_epoch": time.time(),
        "mono_ns": time.monotonic_ns(),
        "pid": os.getpid(),
        "dir_mtimes": _snapshot_dir_mtimes(vault_root),
        "result": {
            "status": result.get("status"),
            "added": int(result.get("added", 0)),
            "updated": int(result.get("updated", 0)),
            "removed": int(result.get("removed", 0)),
            "unchanged": int(result.get("unchanged", 0)),
            "total": int(result.get("total", 0)),
        },
    }
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(target)


def read_last_full_sync(vault: str | Path) -> dict[str, Any] | None:
    """Read ``last_full_sync.json`` safely; return ``None`` if absent or invalid."""
    path = last_full_sync_path(vault)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def should_run_hook_sync(
    vault: str | Path,
    *,
    interval_s: float = HOOK_SYNC_INTERVAL_S,
) -> tuple[bool, str]:
    """Return ``(True, reason)`` when a hook must run full ``sync_vault``, else ``(False, 'fresh')``."""
    vault_root = validate_vault_root(vault)
    state_dir = state_dir_for_vault(vault_root)
    if not index_db_path(vault_root).is_file():
        return True, "missing_db"
    if (state_dir / "index-stale.marker").is_file():
        return True, "stale_marker"
    intents_dir = state_dir / "intents"
    if intents_dir.is_dir() and any(intents_dir.glob("*.json")):
        return True, "pending_intents"

    rec = read_last_full_sync(vault_root)
    if rec is None:
        return True, "no_record"
    wall_epoch = rec.get("wall_epoch")
    dir_mtimes = rec.get("dir_mtimes")
    if not isinstance(wall_epoch, (int, float)) or isinstance(wall_epoch, bool) or not isinstance(dir_mtimes, dict):
        return True, "invalid_record"

    wall_elapsed = time.time() - float(wall_epoch)
    if wall_elapsed < 0:
        return True, "clock_skew"
    if rec.get("pid") == os.getpid() and isinstance(rec.get("mono_ns"), int):
        mono_elapsed = (time.monotonic_ns() - int(rec["mono_ns"])) / 1_000_000_000.0
        if mono_elapsed < 0 or max(wall_elapsed, mono_elapsed) >= interval_s:
            return True, "interval_expired"
    elif wall_elapsed >= interval_s:
        return True, "interval_expired"

    if _snapshot_dir_mtimes(vault_root) != dir_mtimes:
        return True, "dir_mtime_changed"
    return False, "fresh"


def sync_vault_if_needed(
    vault: str | Path,
    *,
    interval_s: float = HOOK_SYNC_INTERVAL_S,
) -> dict[str, Any]:
    """Run ``sync_vault`` only if stale marker, dir mtime change, or interval expiry requires it."""
    needed, reason = should_run_hook_sync(vault, interval_s=interval_s)
    if not needed:
        return {"status": "SKIPPED", "skipped": True, "reason": reason}
    res = sync_vault(vault)
    res["sync_reason"] = reason
    return res


# B6: term weighting. "plain" = title x3 + body x1 (pre-B6); "idf" multiplies each query term by
# idf(df) / idf(1) (rare terms keep full weight, common ones shrink); "bm25" also saturates term frequency
# and normalizes by note length. Chosen on the hard set's dev split only (Kural 6).
TERM_SCORING = "idf"
BM25_K1 = 1.2
BM25_B = 0.75
# B7: optional one-line `description` frontmatter is its own scored field (title 3, description, body 1).
DESC_WEIGHT = 2.0


def _idf(n_docs: int, df: int) -> float:
    return math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))


def _score_candidates_from_terms(
    conn: sqlite3.Connection,
    q_terms: list[tuple[str, float, bool]] | list[str],
    *,
    scoring: str | None = None,
) -> dict[str, tuple[float, int, bool, bool]]:
    """Compute weighted term score, original-match count, strong-match flag, and original-matched flag."""
    mode = scoring or TERM_SCORING
    norm_terms: list[tuple[str, float, bool]] = [
        (item if isinstance(item, tuple) else (str(item), 1.0, True))
        for item in q_terms
    ]
    n_t = len(norm_terms)
    best_title: dict[str, list[float]] = {}
    best_body: dict[str, list[float]] = {}
    best_desc: dict[str, list[float]] = {}
    body_freq: dict[str, list[int]] = {}
    want_freq = mode == "bm25"

    for idx, (q_tok, _, _) in enumerate(norm_terms):
        term_rows: list[tuple[str, str, str, int]] = []
        if len(q_tok) >= 3:
            if len(q_tok) >= 6:
                stem = q_tok[:5]
            elif len(q_tok) == 3:
                stem = q_tok[:3]
            else:
                stem = q_tok[:4]
            term_rows.extend(
                conn.execute(
                    "SELECT rel_path, field, term, freq FROM note_terms WHERE term >= ? AND term < ?",
                    (stem, stem + "\uffff"),
                ).fetchall()
            )
            max_prefix = min(len(q_tok) - 1, 64)
            prefixes = [q_tok[:k] for k in range(3, max_prefix + 1)]
            for start in range(0, len(prefixes), _SQL_CHUNK):
                batch = prefixes[start : start + _SQL_CHUNK]
                placeholders = ",".join("?" for _ in batch)
                term_rows.extend(
                    conn.execute(
                        f"SELECT rel_path, field, term, freq FROM note_terms WHERE term IN ({placeholders})",
                        batch,
                    ).fetchall()
                )
        else:
            term_rows.extend(
                conn.execute(
                    "SELECT rel_path, field, term, freq FROM note_terms WHERE term = ?",
                    (q_tok,),
                ).fetchall()
            )

        weight_cache: dict[str, float] = {}
        for rel_path, field, doc_term, freq in term_rows:
            w = weight_cache.get(doc_term)
            if w is None:
                w = token_matches(q_tok, doc_term)
                weight_cache[doc_term] = w
            if w <= 0.0:
                continue
            target_map = best_title if field == "title" else (best_desc if field == "desc" else best_body)
            arr = target_map.get(rel_path)
            if arr is None:
                arr = [0.0] * n_t
                target_map[rel_path] = arr
            if w > arr[idx]:
                arr[idx] = w
            if want_freq and field == "body":
                farr = body_freq.get(rel_path)
                if farr is None:
                    farr = [0] * n_t
                    body_freq[rel_path] = farr
                farr[idx] += int(freq or 0)

    candidates = set(best_title) | set(best_body) | set(best_desc)
    term_idf = [1.0] * n_t
    len_norm: dict[str, float] = {}
    if mode in ("idf", "bm25") and candidates:
        n_docs = int(conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0] or 0)
        if n_docs > 0:
            idf_max = _idf(n_docs, 1)
            dfs = [0] * n_t
            for rp in candidates:
                t_arr = best_title.get(rp)
                b_arr = best_body.get(rp)
                d_arr = best_desc.get(rp)
                for idx in range(n_t):
                    if (
                        (t_arr is not None and t_arr[idx] > 0.0)
                        or (b_arr is not None and b_arr[idx] > 0.0)
                        or (d_arr is not None and d_arr[idx] > 0.0)
                    ):
                        dfs[idx] += 1
            for idx, df in enumerate(dfs):
                if df > 0 and idf_max > 0:
                    term_idf[idx] = max(0.0, _idf(n_docs, df)) / idf_max
        if mode == "bm25" and body_freq:
            lengths = _body_lengths(conn, list(body_freq))
            avg = _avg_body_length(conn)
            for rp, dl in lengths.items():
                len_norm[rp] = 1.0 - BM25_B + BM25_B * (dl / avg if avg > 0 else 1.0)

    summary: dict[str, tuple[float, int, bool, bool]] = {}
    for rel_path in candidates:
        t_arr = best_title.get(rel_path)
        b_arr = best_body.get(rel_path)
        d_arr = best_desc.get(rel_path)
        f_arr = body_freq.get(rel_path)
        norm = len_norm.get(rel_path, 1.0)
        score = 0.0
        matched_orig = 0
        strong = False
        for idx, (_, weight, is_orig) in enumerate(norm_terms):
            tv = t_arr[idx] if t_arr is not None else 0.0
            bv = b_arr[idx] if b_arr is not None else 0.0
            dv = d_arr[idx] if d_arr is not None else 0.0
            if tv > 0.0 or bv > 0.0 or dv > 0.0:
                if tv >= 0.75 or bv >= 0.75 or dv >= 0.75:
                    strong = True
                if is_orig:
                    matched_orig += 1
                if mode == "bm25" and bv > 0.0 and f_arr is not None and f_arr[idx] > 0:
                    tf = f_arr[idx]
                    # Saturated tf, scaled so tf=1 in an average-length note keeps weight 1.0.
                    sat = tf * (BM25_K1 + 1.0) / (tf + BM25_K1 * norm)
                    bv = bv * sat
                score += (tv * 3.0 + dv * DESC_WEIGHT + bv * 1.0) * weight * term_idf[idx]
        if score > 0.0:
            summary[rel_path] = (score, matched_orig, strong, matched_orig > 0)
    return summary


def _repairs_index(func):
    """Sync does not read every page; when a query meets the damaged one, rebuild the index and ask once more."""

    @functools.wraps(func)
    def run(vault, *args, **kwargs):
        try:
            return func(vault, *args, **kwargs)
        except sqlite3.DatabaseError as exc:
            if not _is_corrupt_error(exc):
                raise
        drop_corrupt_index(index_db_path(vault))
        sync_vault(vault)
        return func(vault, *args, **kwargs)

    return run


@_repairs_index
def term_spread(vault: str | Path, terms: list[str]) -> dict[str, tuple[int, float]]:
    """For each term: how many notes outside the inbox hold a word the search would match, and which share of them that is."""
    db_path = index_db_path(validate_vault_root(vault))
    if not terms or not db_path.is_file():
        return {}
    with closing(_connect(db_path)) as conn:
        # Captured text is never given by the hook, so many captures on a subject may not make its words look common.
        # The folder decides, not `trust`: this is only a frequency estimate and runs on every message.
        total = int(conn.execute("SELECT COUNT(*) FROM notes WHERE rel_path NOT LIKE 'gelen/%'").fetchone()[0] or 0)
        out: dict[str, tuple[int, float]] = {}
        for term in dict.fromkeys(terms) if total else ():
            stem = term[:3]
            near = conn.execute("SELECT DISTINCT term FROM note_terms WHERE term >= ? AND term < ?", (stem, stem + "\uffff"))
            same = json.dumps([word for (word,) in near if token_matches(term, word)])
            count = conn.execute(
                "SELECT COUNT(DISTINCT rel_path) FROM note_terms WHERE term IN (SELECT value FROM json_each(?))"
                " AND rel_path NOT LIKE 'gelen/%'",
                (same,),
            ).fetchone()[0]
            out[term] = (int(count), count / total)
    return out


def _body_lengths(conn: sqlite3.Connection, rel_paths: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for start in range(0, len(rel_paths), _SQL_CHUNK):
        batch = rel_paths[start : start + _SQL_CHUNK]
        placeholders = ",".join("?" for _ in batch)
        for rp, total in conn.execute(
            f"SELECT rel_path, SUM(freq) FROM note_terms WHERE field = 'body' AND rel_path IN ({placeholders}) GROUP BY rel_path",
            batch,
        ):
            out[rp] = int(total or 0)
    return out


def _avg_body_length(conn: sqlite3.Connection) -> float:
    row = conn.execute(
        "SELECT CAST(SUM(freq) AS REAL) / MAX(1, COUNT(DISTINCT rel_path)) FROM note_terms WHERE field = 'body'"
    ).fetchone()
    return float(row[0] or 0.0)


def _make_snippet(body: str, q_tokens: list[str], max_chars: int = 240) -> str:
    lines = _scrub_secret_lines(body)
    if not lines:
        return ""
    best_line = lines[0]
    best_hits = -1
    for ln in lines:
        ln_tokens = tokenize(ln)
        hits = sum(1 for qt in q_tokens if any(token_matches(qt, dt) > 0 for dt in ln_tokens))
        if hits > best_hits:
            best_hits = hits
            best_line = ln
    if len(best_line) > max_chars:
        from .standards import _EXCLUSION_RE, _clip_item

        if _EXCLUSION_RE.search(best_line):
            clipped = _clip_item(best_line, max_chars)
            return clipped if len(clipped) <= max_chars else ""
        return best_line[: max_chars - 1].rstrip() + "…"
    return best_line


# B9: when two notes score within RECENCY_TIE_RATIO of each other, are in the same project and share a tag
# (or both have none), the one with the newer `updated_at` goes first. It only reorders; scores and the
# threshold are untouched. Rule fixed before measuring (Kural 10).
RECENCY_TIEBREAK = True
RECENCY_TIE_RATIO = 0.10


# B14: a note with the same title, type and project in the same folder as a strictly newer note is an
# older version even without `yerine` (written by hand, or `--new` without `--yerine`). It is hidden like a
# replaced note, and context points to it. Only fact notes (decision/learning) whose frontmatter carries a
# date count, so a file's mtime never decides. Rule fixed before measuring (Kural 10).
IMPLICIT_REPLACE = True
_IMPLICIT_REPLACE_TYPES = ("decision", "learning")


def row_is_untrusted(row: Any) -> bool:
    """:func:`is_untrusted` for an index row holding ``rel_path`` and ``frontmatter_json``."""
    raw = row["frontmatter_json"] or ""
    fm = None
    if '"trust"' in raw:  # as in _note_scope: most notes need no parsing
        try:
            fm = json.loads(raw)
        except json.JSONDecodeError:
            pass
    return is_untrusted(row["rel_path"], fm)


def _shown_title(row: Any) -> str:
    """The title for agent output, labelled when the note is outside text."""
    title = _safe_meta(row["title"])
    return f"{' '.join(title.split())} {UNTRUSTED_LABEL}" if row_is_untrusted(row) else title


def _row_soz(frontmatter_json: Any) -> str:
    try:
        return note_soz(json.loads(frontmatter_json or "{}"))
    except (json.JSONDecodeError, TypeError):
        return ""


def _soz_map(conn: sqlite3.Connection, rel_paths: list[str]) -> dict[str, str]:
    """``{rel_path: soz}`` for the notes that state whose word they are."""
    wanted = list(dict.fromkeys(rel_paths))
    out: dict[str, str] = {}
    for start in range(0, len(wanted), _SQL_CHUNK):
        batch = wanted[start : start + _SQL_CHUNK]
        placeholders = ",".join("?" for _ in batch)
        for row in conn.execute(f"SELECT rel_path, frontmatter_json FROM notes WHERE rel_path IN ({placeholders})", batch):
            soz = _row_soz(row["frontmatter_json"])
            if soz:
                out[row["rel_path"]] = soz
    return out


def _split_decision_edges(
    conn: sqlite3.Connection, edges: list[tuple[str, str]]
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """2.9.0: ``(kept, blocked)`` replace edges. Only another decision of the owner's may hide the owner's decision."""
    soz = _soz_map(conn, [p for edge in edges for p in edge]) if edges else {}
    kept: list[tuple[str, str]] = []
    blocked: list[tuple[str, str]] = []
    for src, dst in edges:
        bad = src != dst and soz.get(dst) == SOZ_DECISION and soz.get(src) != SOZ_DECISION
        (blocked if bad else kept).append((src, dst))
    return kept, blocked


def protected_decisions(vault: str | Path, rel_path: str) -> list[str]:
    """The owner's decisions that *rel_path* names in `yerine` but may not replace (it is not one itself)."""
    db_path = index_db_path(validate_vault_root(vault))
    if not db_path.is_file():
        return []
    with closing(_connect(db_path)) as conn:
        edges = [e for e in _replaces_edges(conn, live_only=False) if e[0] == rel_path]
        return sorted(dst for _, dst in _split_decision_edges(conn, edges)[1])


def _fm_date(frontmatter_json: Any) -> str:
    try:
        fm = json.loads(frontmatter_json or "{}")
    except (json.JSONDecodeError, TypeError):
        return ""
    if not isinstance(fm, dict):
        return ""
    for key in ("updated_at", "created_at", "date"):
        val = str(fm.get(key) or "").strip()
        if val:
            return val
    return ""


# B19: the implicit edges are computed when the index changes and kept in `meta`, so a search reads one row
# instead of loading and normalizing every decision/learning note. Any note write drops the row; a reader
# that finds no row computes the edges itself, so a missed refresh only costs time, never correctness.
_IMPLICIT_CACHE_KEY = "implicit_replace_edges_v3"


def _implicit_replace_edges(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """B14: ``(newer_rel, older_rel)`` pairs among live same-title notes; empty when the flag is off."""
    if not IMPLICIT_REPLACE:
        return []
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (_IMPLICIT_CACHE_KEY,)).fetchone()
    except sqlite3.Error:
        row = None
    if row is not None:
        try:
            cached = json.loads(row[0])
        except (json.JSONDecodeError, TypeError):
            cached = None
        if isinstance(cached, list) and all(isinstance(e, list) and len(e) == 2 for e in cached):
            return [(str(a), str(b)) for a, b in cached]
    return _compute_implicit_replace_edges(conn) or []


def _store_implicit_replace_edges(conn: sqlite3.Connection) -> None:
    """Refresh the cached implicit edges inside the caller's write transaction."""
    edges = _compute_implicit_replace_edges(conn)
    if edges is None:
        conn.execute("DELETE FROM meta WHERE key = ?", (_IMPLICIT_CACHE_KEY,))
        return
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
        (_IMPLICIT_CACHE_KEY, json.dumps([list(e) for e in edges], ensure_ascii=False)),
    )


def _compute_implicit_replace_edges(conn: sqlite3.Connection) -> list[tuple[str, str]] | None:
    """The B14 rule itself, independent of the flag; ``None`` when the index can't be read."""
    placeholders = ",".join("?" for _ in _IMPLICIT_REPLACE_TYPES)
    live = (
        "COALESCE(LOWER(validity), 'valid') != 'rejected' AND " + public_sql()
    )
    try:
        rows = conn.execute(
            f"""
            SELECT rel_path, title, note_type, COALESCE(project, '') AS project, frontmatter_json
            FROM notes WHERE note_type IN ({placeholders}) AND {live}
            """,
            _IMPLICIT_REPLACE_TYPES,
        ).fetchall()
    except sqlite3.Error:
        return None
    groups: dict[tuple[str, str, str, str], list[tuple[str, str]]] = {}
    decisions = {str(r["rel_path"]) for r in rows if _row_soz(r["frontmatter_json"]) == SOZ_DECISION}
    for row in rows:
        if row_is_untrusted(row):
            continue
        title_key = " ".join(normalize_turkish(str(row["title"] or "")).split())
        if not title_key:
            continue
        stamp = _fm_date(row["frontmatter_json"])
        if not stamp:
            continue
        folder = posixpath.dirname(str(row["rel_path"]))
        key = (folder, title_key, str(row["note_type"]), str(row["project"]))
        groups.setdefault(key, []).append((stamp, str(row["rel_path"])))
    edges: list[tuple[str, str]] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda m: (m[0], m[1]))
        # The owner's decisions are versions of each other only; a newer agent note neither hides nor revives one.
        decided = [m for m in members if m[1] in decisions]
        if len(decided) > 1 and decided[-1][0] != decided[-2][0]:
            edges.extend((decided[-1][1], rel) for _, rel in decided[:-1])
        newest_stamp, newest_rel = members[-1]
        if members[-2][0] == newest_stamp:
            continue  # two notes share the newest date: no version order, hide nothing
        edges.extend((newest_rel, rel) for _, rel in members[:-1] if rel not in decisions)
    return edges


def replaced_notes_of(
    vault: str | Path, rel_paths: list[str], *, project: str | None = None, all_projects: bool = False
) -> dict[str, list[dict[str, str]]]:
    """B9: ``{new_rel: [{"rel_path", "title"}]}`` for the notes each given note replaces (`yerine`).

    Private notes and notes outside the caller's scope are not named; rejected and archived ones are history.
    """
    wanted = [p for p in dict.fromkeys(rel_paths) if p]
    out: dict[str, list[dict[str, str]]] = {}
    if not wanted:
        return out
    vault_root = validate_vault_root(vault)
    db_path = index_db_path(vault_root)
    if not db_path.is_file():
        return out
    project_norm = normalize_turkish(project) if project else ""

    def _nameable(row: sqlite3.Row | None) -> bool:
        return row is not None and _row_in_scope(
            row,
            project_norm=project_norm,
            all_projects=all_projects,
            include_archive=True,
            include_daily=True,
            include_rejected=True,
        )

    with closing(_connect(db_path)) as conn:
        found: list[sqlite3.Row] = []
        for start in range(0, len(wanted), _SQL_CHUNK):
            batch = wanted[start : start + _SQL_CHUNK]
            placeholders = ",".join("?" for _ in batch)
            for row in conn.execute(
                f"""
                SELECT l.src_rel, l.target_rel, n.rel_path, n.title, n.project, n.visibility, n.validity,
                       n.frontmatter_json
                FROM links l JOIN notes n ON n.rel_path = l.target_rel
                WHERE l.relation = 'replaces' AND l.src_rel IN ({placeholders}) AND l.target_rel != l.src_rel
                ORDER BY l.src_rel, l.target_rel
                """,
                batch,
            ):
                found.append(row)
        blocked = set(_split_decision_edges(conn, [(r["src_rel"], r["target_rel"]) for r in found])[1])
        for row in found:
            if (row["src_rel"], row["target_rel"]) not in blocked and _nameable(row):
                out.setdefault(row["src_rel"], []).append({"rel_path": row["target_rel"], "title": _shown_title(row)})
        wanted_set = set(wanted)
        implicit = [(src, dst) for src, dst in _implicit_replace_edges(conn) if src in wanted_set]
        for src, dst in sorted(implicit):
            if any(o["rel_path"] == dst for o in out.get(src, [])):
                continue
            t_row = conn.execute(
                "SELECT rel_path, title, project, visibility, validity, frontmatter_json FROM notes WHERE rel_path = ?",
                (dst,),
            ).fetchone()
            if _nameable(t_row):
                out.setdefault(src, []).append({"rel_path": dst, "title": _shown_title(t_row)})
    return out


def _replaces_edges(conn: sqlite3.Connection, *, live_only: bool) -> list[tuple[str, str]]:
    live = (
        f"""
              AND COALESCE(LOWER(n.validity), 'valid') != 'rejected'
              AND {public_sql('n.')}
        """
        if live_only
        else ""
    )
    try:
        rows = conn.execute(
            "SELECT DISTINCT l.src_rel, l.target_rel, n.rel_path, n.frontmatter_json FROM links l JOIN notes n ON n.rel_path = l.src_rel "
            "WHERE l.relation = 'replaces' AND l.target_rel IS NOT NULL" + live
        ).fetchall()
    except sqlite3.Error:
        return []
    # An outside text may not hide a note of the vault.
    return [(r[0], r[1]) for r in rows if not (live_only and row_is_untrusted(r))]


def _replace_cycles(edges: list[tuple[str, str]]) -> list[list[str]]:
    """Cycles (length >= 2) in the `yerine` graph, each listed once from its smallest path."""
    graph: dict[str, list[str]] = {}
    for src, dst in edges:
        if src != dst:
            graph.setdefault(src, []).append(dst)
    cycles: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    for start in sorted(graph):
        stack: list[tuple[str, list[str]]] = [(start, [start])]
        while stack:
            node, path = stack.pop()
            for nxt in graph.get(node, []):
                if nxt == start and len(path) >= 2:
                    key = tuple(sorted(path))
                    if key not in seen and min(path) == start:
                        seen.add(key)
                        cycles.append(list(path))
                elif nxt not in path and nxt > start and len(path) < 20:
                    stack.append((nxt, path + [nxt]))
    return cycles


def _replaced_paths(conn: sqlite3.Connection, *, cycles: list[list[str]] | None = None) -> set[str]:
    """Notes that a live (not rejected/private) note names in its `yerine` field.

    Self-replacement and notes inside a `yerine` cycle are never hidden, so a wrong
    relation can't make every version disappear; doctor reports both.
    """
    edges, _ = _split_decision_edges(conn, _replaces_edges(conn, live_only=True))
    active_cycles = _replace_cycles(edges)
    if cycles is not None:
        cycles.extend(active_cycles)
    in_cycle = {node for cycle in active_cycles for node in cycle}
    hidden = {dst for src, dst in edges if src != dst and dst not in in_cycle}
    # B14: an explicit `yerine` link always wins; the implicit rule never hides a note another note replaces
    # explicitly in the other direction.
    explicit_src = {src for src, _ in edges}
    hidden.update(dst for src, dst in _implicit_replace_edges(conn) if src not in hidden and dst not in explicit_src)
    return hidden


def _cycle_title(row: sqlite3.Row, conflicts: set[str]) -> str:
    title = _shown_title(row)
    return f"{title} [çelişki]" if row["rel_path"] in conflicts else title


def _visible_cycles(cycles: list[list[str]], visible: set[str]) -> set[str]:
    return {path for cycle in cycles if visible.issuperset(cycle) for path in cycle}


def _cycle_conflicts(
    conn: sqlite3.Connection,
    cycles: list[list[str]],
    eligible: Callable[[sqlite3.Row], bool],
    *,
    hits: set[str] | None = None,
    trace_id: str | None = None,
) -> set[str]:
    """Check all peers, including those outside the result limit, without reading their bodies."""
    peers = sorted({path for cycle in cycles if hits is None or hits.intersection(cycle) for path in cycle})
    visible = set()
    for start in range(0, len(peers), _SQL_CHUNK):
        batch = peers[start : start + _SQL_CHUNK]
        placeholders = ",".join("?" for _ in batch)
        for peer in conn.execute(
            "SELECT rel_path, title, note_type, project, validity, visibility, tags_json, frontmatter_json, trace_id "
            f"FROM notes WHERE rel_path IN ({placeholders})", batch
        ):
            if trace_id is not None and peer["trace_id"] != trace_id:
                continue
            if eligible(peer) and not row_is_untrusted(peer) and not has_secret(peer["title"]):
                visible.add(peer["rel_path"])
    return _visible_cycles(cycles, visible)


def replace_relation_problems(vault: str | Path) -> dict[str, list[Any]]:
    """B9 doctor check: notes that replace themselves, `yerine` cycles, and links that may not hide a decision."""
    vault_root = validate_vault_root(vault)
    db_path = index_db_path(vault_root)
    if not db_path.is_file():
        return {"self": [], "cycles": [], "decisions": []}
    with closing(_connect(db_path)) as conn:
        edges = _replaces_edges(conn, live_only=False)
        blocked = _split_decision_edges(conn, _replaces_edges(conn, live_only=True))[1]
    return {
        "decisions": [{"new": src, "decision": dst} for src, dst in sorted(blocked)],
        "self": sorted({src for src, dst in edges if src == dst}),
        "cycles": _replace_cycles(edges),
    }


def _tag_set(row: sqlite3.Row) -> frozenset[str]:
    try:
        raw = json.loads(row["tags_json"] or "[]")
    except (json.JSONDecodeError, TypeError):
        return frozenset()
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(normalize_turkish(str(t)) for t in raw if str(t).strip())


def _recency_peers(a: tuple[Any, ...], b: tuple[Any, ...]) -> bool:
    if normalize_turkish(str(a[2] or "")) != normalize_turkish(str(b[2] or "")):
        return False
    # A compilation and its source lessons are different kinds of note: never reorder them.
    if str(a[1]["note_type"] or "") != str(b[1]["note_type"] or ""):
        return False
    ta, tb = _tag_set(a[1]), _tag_set(b[1])
    return bool(ta & tb) if (ta or tb) else True


def _recency_tiebreak(items: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    """Stable adjacent pass: (score, row, project, ...) tuples already sorted by score desc."""
    out = list(items)
    for _ in range(len(out)):
        moved = False
        for i in range(len(out) - 1):
            hi, lo = out[i], out[i + 1]
            if hi[0] <= 0 or lo[0] < hi[0] * (1.0 - RECENCY_TIE_RATIO):
                continue
            # A newer note may not step over the owner's decision unless it is one too.
            if _row_soz(hi[1]["frontmatter_json"]) == SOZ_DECISION != _row_soz(lo[1]["frontmatter_json"]):
                continue
            if str(lo[1]["updated_at"] or "") > str(hi[1]["updated_at"] or "") and _recency_peers(hi, lo):
                out[i], out[i + 1] = lo, hi
                moved = True
        if not moved:
            break
    return out


def _distinct_lessons_first(
    items: list[tuple[float, sqlite3.Row, str, str]],
    terms: dict[str, tuple[float, int, bool, bool]],
    query_size: int,
    limit: int,
) -> list[tuple[float, sqlite3.Row, str, str]]:
    """Keep the best copy first. Only another full match can take a repeated lesson's place."""
    seen = set()
    distinct = []
    copies = []
    for item in items:
        _, row, project, body = item
        if terms[row["rel_path"]][1] != query_size:
            continue
        if row["note_type"] == "learning" and body.strip() and not row_is_untrusted(row):
            fm = row["frontmatter_json"]
            soz = _row_soz(fm)
            if soz != SOZ_DECISION:
                key = (project, row["topic"], _note_scope(fm), soz, " ".join(body.split()))
                if key in seen:
                    copies.append(item)
                    continue
                seen.add(key)
        distinct.append(item)
        if len(distinct) == limit:
            break
    if not copies:
        return items[:limit]
    ranked = iter(distinct + copies)
    return [next(ranked) if terms[item[1]["rel_path"]][1] == query_size else item for item in items[:limit]]


def _filter_row_eligible(
    row: sqlite3.Row,
    *,
    vault_root: Path,
    project_norm: str,
    all_projects: bool,
    include_archive: bool,
    allow_daily: bool,
    allow_synonyms: bool,
    wanted_types: set[str],
    wanted_tags: set[str],
    tag_dict_data: dict[str, Any] | None,
    replaced: frozenset[str] | set[str] = frozenset(),
    trusted_only: bool = False,
) -> tuple[bool, str]:
    if is_private(row["visibility"]) or row["validity"] == "rejected":
        return False, ""
    if trusted_only and row_is_untrusted(row):
        return False, ""
    if row["rel_path"] in replaced:
        return False, ""
    rel_path = row["rel_path"]
    rel_folded = _norm_rel_fold(rel_path)
    if not include_archive and rel_folded.startswith("arşiv/"):
        return False, ""
    if not allow_daily and rel_folded.startswith("günlük/"):
        return False, ""
    note_type_norm = str(row["note_type"] or "").strip().lower()
    if not allow_synonyms and (note_type_norm == "synonyms" or rel_path == "Bilgi/Eşanlamlılar.md"):
        return False, ""
    if wanted_types and note_type_norm not in wanted_types:
        return False, ""
    if wanted_tags:
        try:
            raw_tags = json.loads(row["tags_json"] or "[]")
            assert tag_dict_data is not None
            from .tags import canonicalize_tags

            note_tags = set(canonicalize_tags(vault_root, raw_tags, dict_data=tag_dict_data))
        except json.JSONDecodeError:
            note_tags = set()
        if not wanted_tags.issubset(note_tags):
            return False, ""

    note_project = (row["project"] or "").strip()
    if all_projects:
        return True, note_project
    if not note_project and not rel_folded.startswith("projeler/"):
        return True, note_project  # global note
    if project_norm and _norm_project_name(note_project) == project_norm:
        return True, note_project
    # B20: only a note outside the current project needs its frontmatter for `scope: shared`.
    if _note_scope(row["frontmatter_json"]) == "shared":
        return True, note_project
    return False, note_project


def _drop_reason(row: sqlite3.Row, replaced: set[str]) -> str:
    """Why :func:`_filter_row_eligible` left the note out of a plain prompt search, checked in its order."""
    if is_private(row["visibility"]):
        return "private"
    if row["validity"] == "rejected":
        return "rejected"
    if row_is_untrusted(row):
        return "untrusted"
    if row["rel_path"] in replaced:
        return "replaced"
    if _norm_rel_fold(row["rel_path"]).startswith(("arşiv/", "günlük/")) or str(row["note_type"]).strip().lower() == "synonyms":
        return "folder"
    return "project"


@functools.lru_cache(maxsize=512)
def _norm_project_name(name: str) -> str:
    return normalize_turkish(name)


def _note_scope(frontmatter_json: Any) -> str:
    # The index writes frontmatter with json.dumps, so a note without a `scope` key never holds the
    # quoted key; skip parsing it (most notes outside the project end here).
    if not frontmatter_json or '"scope"' not in frontmatter_json:
        return ""
    try:
        fm = json.loads(frontmatter_json or "{}")
    except (json.JSONDecodeError, TypeError):
        return ""
    return str(fm.get("scope") or "").strip().lower() if isinstance(fm, dict) else ""


# Time phrases ("dün", "geçen hafta", "son oturum"): dated result notes inside the range get a bonus and become
# candidates even without a term match; "son oturum" favours Last-Session and the newest result up to today.
TEMPORAL_SEARCH = True
TEMPORAL_BONUS = 4.0


def _apply_temporal_span(
    conn: sqlite3.Connection,
    term_summary: dict[str, tuple[float, int, bool, bool]],
    span: Any,
    project_norm: str,
    today: Any,
) -> dict[str, tuple[float, int, bool, bool]]:
    from .temporal import note_date

    out = dict(term_summary)

    def _bump(rel_path: str) -> None:
        score, matched_q, _, _ = out.get(rel_path, (0.0, 0, True, True))
        out[rel_path] = (score + TEMPORAL_BONUS, matched_q, True, True)

    dated: list[tuple[Any, str]] = []
    for row in conn.execute(
        "SELECT rel_path, project, note_type, frontmatter_json FROM notes WHERE note_type = 'receipt'"
    ):
        if project_norm and normalize_turkish(row["project"] or "") != project_norm:
            continue
        try:
            fm = json.loads(row["frontmatter_json"] or "{}")
        except (TypeError, ValueError):
            fm = {}
        day = note_date(row["rel_path"], fm if isinstance(fm, dict) else {})
        if day is not None:
            dated.append((day, row["rel_path"]))

    if span.kind == "last_session":
        past = [item for item in dated if item[0] <= today]
        if past:
            newest = max(day for day, _ in past)
            for day, rel_path in past:
                if day == newest:
                    _bump(rel_path)
        if project_norm:
            for row in conn.execute("SELECT rel_path, project FROM notes WHERE note_type = 'session_card'"):
                if normalize_turkish(row["project"] or "") == project_norm:
                    _bump(row["rel_path"])
        return out

    for day, rel_path in dated:
        if span.contains(day):
            _bump(rel_path)
    return out


def _same_note_version(original: sqlite3.Row, current: sqlite3.Row) -> bool:
    # Frontmatter includes shared scope and trust. Check indexed fields independently of the hash.
    return (
        original["sha256"] == current["sha256"]
        and original["visibility"] == current["visibility"]
        and original["project"] == current["project"]
        and original["validity"] == current["validity"]
        and original["frontmatter_json"] == current["frontmatter_json"]
    )


@_repairs_index
def search_notes(
    vault: str | Path,
    query: str,
    *,
    project: str | None = None,
    limit: int = 8,
    include_archive: bool = False,
    include_daily: bool = False,
    all_projects: bool = False,
    filter_stop_words: bool = False,
    min_score: float = 0.0,
    require_strong_match: bool = False,
    note_types: list[str] | None = None,
    tags: list[str] | None = None,
    trace_id: str | None = None,
    auto_sync: bool = True,
    vector_timeout: float | None = None,
    vector_min_sim: float | None = None,
    meta_out: dict[str, Any] | None = None,
    mark_vector_hits: bool = False,
    trusted_only: bool = False,
    only_dropped: bool = False,
    _pack_replaced: set[str] | None = None,
    _replaced_out: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Search indexed vault notes with Turkish-aware prefix matching, project scoping, and optional hybrid vectors.

    *only_dropped* returns the notes the filters leave out, each with a ``dropped`` reason. That includes private
    notes, so it is for diagnosis only. shortcut: word matches only, no vectors; add them if a miss needs it.
    """
    clean_trace_id = validate_trace_id(trace_id) if trace_id is not None else None
    if limit <= 0:
        if meta_out is not None:
            meta_out.update({"vector": "off", "vector_reason": "zero_limit"})
        return []
    vault_root = validate_vault_root(vault)
    db_path = index_db_path(vault_root)
    stale_marker = state_dir_for_vault(vault_root) / "index-stale.marker"
    if auto_sync or not db_path.is_file() or stale_marker.is_file():
        sync_vault(vault_root)
        _pack_replaced = None

    from .embeddings import (
        CONTEXT_VECTOR_MIN_SIM,
        EMBED_CONTEXT_TIMEOUT_S,
        RRF_K,
        RRF_SCALE,
        VECTOR_TOP_K,
        load_embed_config,
        load_model_in_background,
        rrf_fuse,
        verify_active_chunks,
        vector_search_allowed,
    )

    embed_cfg = load_embed_config(vault_root)
    vec_enabled = bool(embed_cfg.get("enabled")) and clean_trace_id is None and bool((query or "").strip()) and not only_dropped
    auto_off_reason = ""
    if vec_enabled and embed_cfg.get("auto"):
        from .embeddings import auto_vector_state

        auto_state = auto_vector_state(vault_root, embed_cfg)
        if not auto_state["active"]:
            vec_enabled = False
            auto_off_reason = f"auto_off:{auto_state['reason']}"

    raw_tokens = meaningful_tokens(query) if filter_stop_words else tokenize(query)
    q_tokens = list(dict.fromkeys(raw_tokens))
    from .temporal import current_today, parse_temporal, strip_temporal_tokens

    span = parse_temporal(query) if TEMPORAL_SEARCH and clean_trace_id is None else None
    if span is not None:
        q_tokens = strip_temporal_tokens(q_tokens, span)
    if not q_tokens and clean_trace_id is None and not vec_enabled and span is None:
        if meta_out is not None:
            meta_out.update(
                {
                    "vector": "off",
                    "vector_reason": embed_cfg.get("config_error") or ("empty_query" if embed_cfg.get("enabled") else "disabled"),
                }
            )
        return []
    norm_query = normalize_turkish(query).strip()
    from .synonyms import expand_query_tokens

    weighted_terms, _ = expand_query_tokens(q_tokens, vault=vault_root) if q_tokens else ([], {})
    snippet_tokens = [tok for tok, _, _ in weighted_terms] if weighted_terms else q_tokens

    project_norm = normalize_turkish(project) if project else ""
    wanted_types = {str(t).strip().lower() for t in (note_types or []) if str(t).strip()}
    wanted_tags: set[str] = set()
    tag_dict_data: dict[str, Any] | None = None
    if tags:
        from .tags import canonicalize_tags, load_tag_dictionary

        tag_dict_data = load_tag_dictionary(vault_root)
        wanted_tags = set(canonicalize_tags(vault_root, tags, dict_data=tag_dict_data))
    allow_daily = include_daily or ("daily" in wanted_types)
    allow_synonyms = "synonyms" in wanted_types

    kw_limit = max(limit, VECTOR_TOP_K) if vec_enabled else limit
    kw_results: list[tuple[float, sqlite3.Row, str, str]] = []
    vec_ranked: list[tuple[str, float]] = []
    vec_only: dict[str, tuple[int, int]] = {}  # notes the words did not find -> their best vector's chunk
    vec_meta: dict[str, Any] = {
        "vector": "off",
        "vector_reason": embed_cfg.get("config_error")
        or auto_off_reason
        or ("trace_id" if clean_trace_id is not None else "disabled"),
    }
    allowed_meta: dict[str, tuple[sqlite3.Row, str]] = {}
    body_map: dict[str, tuple[str, str, str]] = {}
    vector_hits: dict[str, float] = {}
    active_parts: dict[str, str] = {}

    conn = _connect(db_path)
    try:
        if _ensure_schema(conn, vault_root):
            conn.close()
            sync_vault(vault_root, force=True)
            conn = _connect(db_path)
            _pack_replaced = None
        cycles: list[list[str]] = []
        graph_version = conn.execute("PRAGMA data_version").fetchone()[0] if vec_enabled and _pack_replaced is None else None
        replaced = _pack_replaced if _pack_replaced is not None else _replaced_paths(conn, cycles=cycles)

        if not q_tokens and clean_trace_id is not None:
            meta_rows = conn.execute(
                """
                SELECT rel_path, sha256, title, note_type, project, validity,
                       visibility, topic, tags_json, frontmatter_json, updated_at, trace_id
                FROM notes
                WHERE trace_id = ?
                """,
                (clean_trace_id,),
            ).fetchall()
            term_summary: dict[str, tuple[float, int, bool, bool]] = {
                row["rel_path"]: (1.0, 0, True, True) for row in meta_rows
            }
        else:
            meta_rows = []
            term_summary = _score_candidates_from_terms(conn, weighted_terms) if q_tokens else {}
            if span is not None:
                term_summary = _apply_temporal_span(conn, term_summary, span, project_norm, current_today())
            if term_summary:
                eligible_paths = [
                    path
                    for path, (raw_score, _, strong, _) in sorted(term_summary.items())
                    if raw_score > 0.0 and (not require_strong_match or strong)
                ]
                trace_clause = " AND trace_id = ?" if clean_trace_id is not None else ""
                for start in range(0, len(eligible_paths), _SQL_CHUNK):
                    batch = eligible_paths[start : start + _SQL_CHUNK]
                    placeholders = ",".join("?" for _ in batch)
                    params: list[Any] = list(batch)
                    if clean_trace_id is not None:
                        params.append(clean_trace_id)
                    meta_rows.extend(
                        conn.execute(
                            f"""
                            SELECT rel_path, sha256, title, note_type, project, validity,
                                   visibility, topic, tags_json, frontmatter_json, updated_at, trace_id
                            FROM notes
                            WHERE rel_path IN ({placeholders}){trace_clause}
                            """,
                            params,
                        ).fetchall()
                    )

        def filter_row(row: sqlite3.Row) -> tuple[bool, str]:
            return _filter_row_eligible(
                row,
                vault_root=vault_root,
                project_norm=project_norm,
                all_projects=all_projects,
                include_archive=include_archive,
                allow_daily=allow_daily,
                allow_synonyms=allow_synonyms,
                wanted_types=wanted_types,
                wanted_tags=wanted_tags,
                tag_dict_data=tag_dict_data,
                replaced=replaced,
                trusted_only=trusted_only,
            )

        def current_paths(paths: list[str], expected: dict[str, sqlite3.Row], *, bodies: bool) -> set[str]:
            current = set()
            fields = "rel_path, sha256, visibility, project, validity, frontmatter_json"
            if bodies:
                fields += ", body, norm_title, norm_body"
            for start in range(0, len(paths), _SQL_CHUNK):
                batch = paths[start : start + _SQL_CHUNK]
                placeholders = ",".join("?" for _ in batch)
                for b_row in conn.execute(
                    f"SELECT {fields} FROM notes WHERE rel_path IN ({placeholders})",
                    batch,
                ):
                    rp = b_row["rel_path"]
                    if not _same_note_version(expected[rp], b_row):
                        continue
                    current.add(rp)
                    if bodies:
                        body_map[rp] = (b_row["body"], b_row["norm_title"], b_row["norm_body"])
            return current

        pre_scored: list[tuple[float, sqlite3.Row, str]] = []
        for row in meta_rows:
            eligible, note_project = filter_row(row)
            if eligible == only_dropped:
                continue
            if only_dropped:
                note_project = (row["project"] or "").strip()
            rel_path = row["rel_path"]
            rel_folded = _norm_rel_fold(rel_path)
            score, matched_q, _, orig_matched = term_summary[rel_path]
            if require_strong_match and not orig_matched and score < min_score:
                continue
            if len(q_tokens) > 1 and matched_q == len(q_tokens):
                score *= 1.35

            if project_norm and normalize_turkish(note_project) == project_norm:
                score *= 1.5
            elif rel_folded.startswith("bilgi/"):
                score *= 1.15

            pre_scored.append((score, row, note_project))

        if pre_scored:
            pre_scored.sort(key=lambda item: (-item[0], item[1]["rel_path"]))
            top_k = max(kw_limit * 4, 32)
            shortlisted = pre_scored[:top_k]
            short_paths = [item[1]["rel_path"] for item in shortlisted]
            kw_meta = {row["rel_path"]: row for _, row, _ in shortlisted}
            current_paths(short_paths, kw_meta, bodies=True)

            scored_with_phrase: list[tuple[float, sqlite3.Row, str, str]] = []
            for base_score, row, note_project in shortlisted:
                rel_path = row["rel_path"]
                if rel_path not in body_map:
                    continue
                body_text, norm_title, norm_body = body_map[rel_path]
                score = base_score
                if norm_query and (norm_query in norm_title or norm_query in norm_body):
                    score += 2.0
                if str(row["note_type"] or "").strip().lower() == "compilation":
                    score = score * 1.25 + 1.5
                if score < min_score:
                    continue
                scored_with_phrase.append((score, row, note_project, body_text))

            scored_with_phrase.sort(key=lambda item: (-item[0], item[1]["rel_path"]))
            if RECENCY_TIEBREAK:
                scored_with_phrase = _recency_tiebreak(scored_with_phrase)
            if (
                project_norm and not all_projects and not only_dropped and not vec_enabled
                and not clean_trace_id and span is None and not include_archive and not include_daily
                and not wanted_types and not wanted_tags and limit > 1 and len(scored_with_phrase) > limit
            ):
                kw_results = _distinct_lessons_first(scored_with_phrase, term_summary, len(q_tokens), limit)
            else:
                kw_results = scored_with_phrase[:kw_limit]

        if vec_enabled:
            all_meta_rows = conn.execute(
                """
                SELECT rel_path, sha256, title, note_type, project, validity,
                       visibility, topic, tags_json, frontmatter_json, updated_at, trace_id
                FROM notes
                """
            ).fetchall()
            for row in all_meta_rows:
                eligible, note_project = filter_row(row)
                if eligible:
                    allowed_meta[row["rel_path"]] = (row, note_project)

            eff_timeout = vector_timeout if vector_timeout is not None else EMBED_CONTEXT_TIMEOUT_S
            eff_min_sim = vector_min_sim if vector_min_sim is not None else CONTEXT_VECTOR_MIN_SIM
            best_chunks: dict[str, tuple[int, int]] = {}
            expected = {rp: row for rp, (row, _) in allowed_meta.items()}
            deadline = time.monotonic() + eff_timeout
            vec_ranked, vec_meta = vector_search_allowed(
                conn,
                list(allowed_meta.keys()),
                query,
                cfg=embed_cfg,
                timeout=eff_timeout,
                min_sim=eff_min_sim,
                chunks_out=best_chunks,
                expected=expected,
            )
            if vec_meta.get("vector_reason") == "timeout":
                load_model_in_background(vault_root)

            # The model may have been waiting while another connection edited the notes.
            if kw_results:
                kw_meta = {row["rel_path"]: row for _, row, _, _ in kw_results}
                current = current_paths(list(kw_meta), kw_meta, bodies=False)
                kw_results = [item for item in kw_results if item[1]["rel_path"] in current]
            if vec_meta.get("vector") == "on" and vec_ranked:
                kw_paths = [row["rel_path"] for _, row, _, _ in kw_results]
                vec_paths = [rp for rp, _ in vec_ranked]
                vector_hits = dict(vec_ranked)
                fused_raw = rrf_fuse(kw_paths, vec_paths, k=RRF_K, scale=RRF_SCALE)
                fused_paths = [rp for rp, _ in fused_raw[: max(limit * 2, VECTOR_TOP_K)]]
                missing_bodies = [rp for rp in fused_paths if rp not in kw_paths]
                current = current_paths(missing_bodies, expected, bodies=True)

                kw_by_path = {row["rel_path"]: (row, note_project, sc) for sc, row, note_project, _ in kw_results}
                vec_only = {rp: chunk for rp, chunk in best_chunks.items() if rp not in kw_by_path}
                fused_items: list[tuple[float, float, sqlite3.Row, str, str]] = []
                for rp, rrf_score in fused_raw:
                    kw_entry = kw_by_path.get(rp)
                    if kw_entry is not None:
                        row, note_project, kw_sc = kw_entry
                    elif rp in current:
                        row, note_project = allowed_meta[rp]
                        kw_sc = 0.0
                    else:
                        continue
                    if rp not in body_map:
                        continue
                    adj_score = rrf_score * (1.03 if str(row["note_type"] or "").strip().lower() == "compilation" else 1.0)
                    fused_items.append((adj_score, kw_sc, row, note_project, body_map[rp][0]))
                fused_items.sort(key=lambda item: (-item[0], -item[1], item[2]["rel_path"]))
                kw_results = [(sc, row, np_, bd) for sc, _, row, np_, bd in fused_items[:limit]]
        if not only_dropped and wanted_types != {"standard_log"}:
            from .standards import active_logs, active_standard_body

            cards = [row["rel_path"] for _, row, _, _ in kw_results if row["note_type"] == "standard"]
            logs = active_logs(conn, cards, project_norm, all_projects)
            visible = []
            mixed = {}
            lexical = set()
            for score, row, project_name, body in kw_results:
                path = row["rel_path"]
                if row["note_type"] == "standard_log":
                    body = active_standard_body(body, body, log=True)
                elif row["note_type"] == "standard":
                    body = active_standard_body(body, logs.get(path, ""))
                if body != body_map[path][0]:
                    # A retired line can still match the raw index or a cached vector chunk.
                    words = set(tokenize(body + " " + body_map[path][1]))
                    if any(token_matches(q, w) for q in snippet_tokens for w in words):
                        lexical.add(path)
                    similarity = vector_hits.pop(path, None)
                    if path in vec_only:
                        part = chunk_section(row["title"], body_map[path][0], *vec_only.pop(path))
                        active = set(_scrub_secret_lines(body))
                        evidence = [line for line in part.splitlines() if line != "…"]
                        # A mixed chunk cannot prove which line generated its similarity.
                        kept = [line for line in evidence if line in active]
                        if any(not line.startswith("#") for line in kept):
                            if kept == evidence:
                                active_parts[path] = part
                                vector_hits[path] = similarity
                            elif not row_is_untrusted(row):
                                mixed[path] = "\n".join(kept)
                            else:
                                continue
                            visible.append((score, row, project_name, body))
                            continue
                    if snippet_tokens and path not in lexical:
                        continue
                visible.append((score, row, project_name, body))
            if mixed:
                verified = verify_active_chunks(query, mixed, embed_cfg, deadline - time.monotonic(), eff_min_sim)
                current = current_paths([item[1]["rel_path"] for item in visible], expected, bodies=False)
                latest_logs = active_logs(conn, cards, project_norm, all_projects)
                visible = [
                    item for item in visible if item[1]["rel_path"] in current
                    and latest_logs.get(item[1]["rel_path"]) == logs.get(item[1]["rel_path"])
                    and (item[1]["rel_path"] not in mixed or item[1]["rel_path"] in verified or item[1]["rel_path"] in lexical)
                ]
                active_parts.update({path: mixed[path] for path in verified})
                vector_hits.update(verified)
            kw_results = visible
        # A peer outside the hits can change the graph while the model runs. Read the
        # refreshed edges and peer visibility in one snapshot, only after another writer commits.
        if graph_version is not None:
            conn.execute("BEGIN")
            if conn.execute("PRAGMA data_version").fetchone()[0] != graph_version:
                cycles.clear()
                replaced = _replaced_paths(conn, cycles=cycles)
                kw_results = [item for item in kw_results if item[1]["rel_path"] not in replaced]
        # Share the final graph after any model wait with the context renderer.
        if _replaced_out is not None:
            _replaced_out.update(replaced)
        conflicts: set[str] = set()
        if cycles and not only_dropped:
            hits = {row["rel_path"] for _, row, _, _ in kw_results[:limit]}
            conflicts = _cycle_conflicts(conn, cycles, lambda row: filter_row(row)[0], hits=hits, trace_id=clean_trace_id)
    finally:
        conn.close()

    if meta_out is not None:
        meta_out.update(vec_meta)

    results: list[dict[str, Any]] = []
    for score, row, note_project, body_text in kw_results[:limit]:
        untrusted = row_is_untrusted(row)
        soz = "" if untrusted else _row_soz(row["frontmatter_json"])
        part = active_parts.get(row["rel_path"], "")
        if row["rel_path"] in vec_only:
            part = chunk_section(row["title"], body_text, *vec_only[row["rel_path"]])
        results.append(
            {
                "rel_path": row["rel_path"],
                "title": _cycle_title(row, conflicts),
                "score": round(score, 3),
                "snippet": _make_snippet(part or body_text, snippet_tokens),
                "project": _safe_meta(note_project),
                "note_type": row["note_type"],
                "topic": _safe_meta(row["topic"]),
                "trace_id": _safe_meta(row["trace_id"]),
                "sha256": row["sha256"],
                "updated_at": row["updated_at"],
                "body": body_text,
                **({"vector_part": part} if part else {}),
                **({"soz": soz} if soz else {}),
                **({"trust": UNTRUSTED_LABEL} if untrusted else {}),
                **({"dropped": _drop_reason(row, replaced)} if only_dropped else {}),
                **({"vector_hit": True, "vector_sim": vector_hits[row["rel_path"]]} if mark_vector_hits and row["rel_path"] in vector_hits else {}),
            }
        )
    return results


# A space after . ! ? … that starts a new sentence: not after an initial, an ordinal ("3. Kat") or an abbreviation,
# and not before a lower-case word ("vb. süsler").
_SENTENCE_BREAK = re.compile(
    r"""(?:(?<=[.!?…])|(?<=[.!?…]["”'’)*_`]))(?<!\b\w\.)(?<!\b\d\d\.)"""
    r"(?<!\b(?i:vb|vs|vd|dr|dk|no|sn|md|sf|av)\.)(?<!\b(?i:örn|bkz|doç|yrd|etc|mah|cad|apt|gen|alb|ltd|şti)\.)(?<!\b(?i:prof)\.)"
    r"\s+(?![a-zçğıöşü])"
)
_FENCE_OPEN = re.compile(r"(`{3,}|~{3,})[^`]*$")
_WHOLE_LINE = re.compile(r"[#|>]|[-*+]\s|\d+[.)]\s")
_UNFINISHED = re.compile(r"^.{39,}[^.!?…:]$")
_GOES_ON = re.compile(r"(?!\d+[.)]\s)[\w\"“'(]")


def _excerpt_pieces(lines: list[str], max_chars: int) -> list[tuple[int, str]]:
    """Note lines as ``(line number, text)`` sentences; a heading, list item, table row or code block is one piece.

    An empty line is a gap; without one, a long unfinished line goes on in the next (hand-wrapped text).
    """
    pieces: list[tuple[int, str]] = []
    idx = 0
    while idx < len(lines):
        start, line = idx, lines[idx]
        idx += 1
        if fence := _FENCE_OPEN.match(line):
            end = next((n for n in range(idx, len(lines)) if lines[n].startswith(fence[1])), start)
            block = [(n, lines[n]) for n in range(start, end + 1) if lines[n]]
            text = "\n".join(part for _, part in block)
            pieces.extend([(start, text)] if len(text) <= max_chars else block)  # a longer block could only be cut
            idx = end + 1
            continue
        last = line
        while line[:1] not in ("#", "|") and _UNFINISHED.search(last) and idx < len(lines) and _GOES_ON.match(lines[idx]):
            last = lines[idx]
            line += " " + last
            idx += 1
        parts = [line] if _WHOLE_LINE.match(line) else _SENTENCE_BREAK.split(line)
        if idx - start > 1 and max(map(len, parts)) > max_chars:  # a log, not a sentence: one record per line
            pieces.extend((n, lines[n]) for n in range(start, idx))
        elif line:
            pieces.extend((start, part) for part in parts)
    return pieces


def _excerpt_match(query_tok: str, doc_tok: str) -> float:
    """``token_matches``, plus a weak match for the same 5-letter stem (``olcerin`` / ``olcerken``)."""
    return token_matches(query_tok, doc_tok) or (0.4 if len(query_tok) >= 5 and query_tok[:5] == doc_tok[:5] else 0.0)


def chunk_section(title: str, body: str, chunk: int, count: int) -> str:
    """The secret-scrubbed note text behind one stored vector, under its own heading.

    "" when the place is not certain: another number of chunks than *count* vectors, or text found nowhere or twice.
    """
    from .embeddings import chunk_note_for_embedding
    from .standards import _EXCLUSION_RE

    chunks = chunk_note_for_embedding(title, body)
    if len(chunks) != count or not 0 <= chunk < count:
        return ""
    text = chunks[chunk].removeprefix((title or "").strip()) if chunk == 0 else chunks[chunk]
    want = [line.strip() for line in text.split("\n") if line.strip()]
    kept = scrub_lines(body)
    lines = [(line or "").strip() for line in kept]
    filled = [i for i, line in enumerate(lines) if line]

    def _at(pos: int) -> bool:
        """The chunker can cut inside the first and the last line."""
        found = [lines[i] for i in filled[pos : pos + len(want)]]
        if len(want) == 1:
            return want[0] in found[0]
        return found[1:-1] == want[1:-1] and found[0].endswith(want[0]) and found[-1].startswith(want[-1])

    spots = [pos for pos in range(len(filled) - len(want) + 1) if _at(pos)] if want else []
    if len(spots) != 1:
        return ""
    first, last = filled[spots[0]], filled[spots[0] + len(want) - 1]
    if any(_EXCLUSION_RE.search(lines[n]) and lines[n] != cut for n, cut in zip(filled[spots[0]:], want)):
        return ""
    # A removed line stays visible as a gap, so its neighbours do not read as one text.
    part = [
        "…" if line is None else line.strip()
        for n, line in enumerate(kept[first : last + 1], first)
        if line is not None or kept[n - 1] is not None
    ]
    part[0] = want[0] if lines[first].startswith(want[0]) else f"…{want[0]}"
    if len(want) > 1:
        part[-1] = want[-1]
    if last != filled[-1] or not lines[last].endswith(want[-1]):
        part.append("…")
    headings = [(n, line) for n, line in _excerpt_pieces(lines, len(body)) if n < first and re.match(r"#{1,6}\s", line)]
    # A line removed in between may have been a nearer heading.
    if headings and None not in kept[headings[-1][0] : first] and not re.match(r"#{1,6}\s", part[0]):
        part.insert(0, headings[-1][1])
    return "\n".join(part)


def build_match_excerpt(
    body: str, query_tokens: list[str], *, max_chars: int = 700, part: str = "", seen: Collection[str] = ()
) -> str:
    """Return a secret-scrubbed excerpt: sentences with the note's rarest query words, their neighbours and headings.

    *part* is the section a vector found in a note the words did not find; a note too long to give whole is cut to it.
    *seen* pieces were given before: they are left out, and the excerpt is "" when the best piece is one of them.
    """
    from .standards import _EXCLUSION_RE

    marked = _scrub_secret_lines(body, mark_gaps=True)
    # A rule and its exclusion are one unit, even when the query matches only its first words.
    marked = ["" if len(line) > max_chars and _EXCLUSION_RE.search(line) else line for line in marked]
    lines = [line for line in marked if line]
    if not lines or max_chars <= 0:
        return ""
    full = "\n".join(lines)
    if len(full) <= max_chars and not seen:
        return full
    if part and len(full) > max_chars:
        return build_match_excerpt(part, query_tokens, max_chars=max_chars, seen=seen)

    pieces = _excerpt_pieces(marked, max_chars)
    headings: list[int | None] = []
    for idx, (_, text) in enumerate(pieces):
        headings.append(idx if re.match(r"#{1,6}\s", text) else headings[-1] if headings else None)

    words = [set(tokenize(text)) for _, text in pieces]
    scores = [0.0] * len(pieces)
    rarities: dict[str, float] = {}
    for qt in dict.fromkeys(query_tokens):
        found = [max((_excerpt_match(qt, w) for w in ws), default=0.0) for ws in words]
        rarities[qt] = math.log(1 + len(pieces) / (1 + sum(f > 0 for f in found)))
        scores = [score + f * rarities[qt] for score, f in zip(scores, found)]
    # A sentence under a heading that names the subject seldom repeats it.
    scores = [score + (0.5 * scores[h] if h is not None else 0.0) for score, h in zip(scores, headings)]
    ranked = sorted((i for i, score in enumerate(scores) if score > 0 and headings[i] != i), key=lambda i: (-scores[i], i))

    old = {i for i, (_, text) in enumerate(pieces) if headings[i] != i and " ".join(text.split()) in seen} if seen else set()
    if old:
        plain = ranked or [i for i in range(len(pieces)) if headings[i] != i]
        if plain[0] in old:
            return ""
        ranked = [i for i in plain if i not in old]

    if not ranked:
        excerpt = "\n".join(lines[:8])
        if len(excerpt) <= max_chars:
            return excerpt
        cut = excerpt[: max_chars - 2].rsplit("\n", 1)[0].rstrip()
        if _EXCLUSION_RE.search(excerpt):
            return cut + "\n…" if cut else ""
        return (cut + "\n…") if len(cut) >= 80 else (excerpt[: max_chars - 1].rstrip() + "…")

    def _render(chosen: set[int]) -> str:
        out, prev = "", None
        for i in sorted(chosen):
            if prev is not None:
                out += "\n…\n" if i > prev + 1 else " " if pieces[i][0] == pieces[prev][0] else "\n"
            out += pieces[i][1]
            prev = i
        return out if prev == len(pieces) - 1 else out + "\n…"

    top = ranked[0]
    if len(_render({top})) > max_chars:
        if _EXCLUSION_RE.search(pieces[top][1]):
            return pieces[top][1] if len(pieces[top][1]) <= max_chars else ""
        # Too long on its own: cut around its best word.
        text = pieces[top][1]
        at = max(
            re.finditer(r"\S+", text),
            key=lambda m: max((_excerpt_match(qt, w) * r for qt, r in rarities.items() for w in tokenize(m[0])), default=0.0),
        ).start()
        room = max_chars - 2
        start = max(0, min(at - room // 2, len(text) - room))
        return ("…" if start else "") + text[start : start + room].strip() + ("…" if start + room < len(text) else "")

    chosen: set[int] = set()

    def _add(extra: set[int]) -> bool:
        wanted = chosen | extra
        if sum(len(pieces[i][1]) for i in wanted) > max_chars or len(_render(wanted)) > max_chars:
            return False
        chosen.update(extra)
        return True

    for best in ranked:
        if best in chosen:
            continue
        heading = {headings[best]} - {None}
        near = {i for i in (best - 1, best, best + 1) if 0 <= i < len(pieces) and headings[i] == headings[best]} - old
        # Matching neighbours have their own rank. Keep room for stronger matches elsewhere.
        if any(not scores[i] for i in near) and _add(heading | near):
            continue
        _add(heading | {best}) or _add({best})

    # Free room goes to the rest of the best sentence's section, nearest first.
    section = [i for i in range(len(pieces)) if headings[i] == headings[top]]
    for side in (range(top + 1, section[-1] + 1), range(top - 1, section[0] - 1, -1)):
        for i in side:
            if i not in chosen and i not in old and not _add({i}):
                break
    return _render(chosen)


def origin_suffix(note_project: str, project: str | None) -> str:
    """Text added after a note's heading when a shared lesson comes from another project than *project*."""
    if not note_project or not project or normalize_turkish(note_project) == normalize_turkish(project):
        return ""
    return " · başka projeden"  # no name: it may be a client's


def _row_in_scope(
    row: sqlite3.Row,
    *,
    project_norm: str,
    all_projects: bool,
    include_archive: bool = False,
    include_daily: bool = False,
    include_rejected: bool = False,
) -> bool:
    if is_private(row["visibility"]) or (row["validity"] == "rejected" and not include_rejected):
        return False
    rel_folded = _norm_rel_fold(row["rel_path"])
    if not include_archive and rel_folded.startswith("arşiv/"):
        return False
    if not include_daily and rel_folded.startswith("günlük/"):
        return False
    if all_projects:
        return True
    note_project = (row["project"] or "").strip()
    try:
        fm = json.loads(row["frontmatter_json"] or "{}")
        note_scope = str(fm.get("scope") or "").strip().lower() if isinstance(fm, dict) else ""
    except json.JSONDecodeError:
        note_scope = ""
    is_shared = note_scope == "shared"
    is_global = not note_project and not rel_folded.startswith("projeler/")
    if project_norm:
        return normalize_turkish(note_project) == project_norm or is_global or is_shared
    return is_global or is_shared


def get_note_links(vault: str | Path, note_path: str | Path) -> dict[str, Any]:
    """Return indexed outgoing links and incoming backlinks for *note_path*."""
    vault_root = validate_vault_root(vault)
    db_path = index_db_path(vault_root)
    stale_marker = state_dir_for_vault(vault_root) / "index-stale.marker"
    if not db_path.is_file() or stale_marker.is_file():
        sync_vault(vault_root)

    _, clean_rel = resolve_vault_note(vault_root, note_path)
    conn = _connect(db_path)
    try:
        if _ensure_schema(conn, vault_root) or not _links_current(conn):
            conn.close()
            sync_vault(vault_root)
            conn = _connect(db_path)

        note_row = conn.execute(
            "SELECT rel_path, title, project, validity, visibility, frontmatter_json FROM notes WHERE rel_path = ?",
            (clean_rel,),
        ).fetchone()
        if note_row is None:
            sync_vault(vault_root)
            note_row = conn.execute(
                "SELECT rel_path, title, project, validity, visibility, frontmatter_json FROM notes WHERE rel_path = ?",
                (clean_rel,),
            ).fetchone()
        if note_row is None or is_private(note_row["visibility"]):
            raise FileNotFoundError("Note not found in vault index")

        out_rows = conn.execute(
            "SELECT l.target_raw, l.target_rel, l.kind, l.status, l.relation, n.rel_path, n.frontmatter_json FROM links l "
            "LEFT JOIN notes n ON n.rel_path = l.target_rel "
            f"WHERE l.src_rel = ? AND l.status != 'private' AND {public_sql('n.')} "
            "ORDER BY l.target_raw, l.kind, l.relation",
            (clean_rel,),
        ).fetchall()
        back_rows = conn.execute(
            f"""
            SELECT l.src_rel, l.target_raw, l.kind, l.relation, n.rel_path, n.title, n.project, n.frontmatter_json
            FROM links l
            LEFT JOIN notes n ON n.rel_path = l.src_rel
            WHERE l.target_rel = ? AND {public_sql('n.')}
            ORDER BY l.src_rel, l.target_raw, l.relation
            """,
            (clean_rel,),
        ).fetchall()
    finally:
        conn.close()

    outgoing = [
        {
            "target_raw": _safe_meta(r["target_raw"]),
            "target_rel": r["target_rel"],
            "kind": r["kind"],
            "status": r["status"],
            "relation": r["relation"] or "",
            **({"trust": UNTRUSTED_LABEL} if r["rel_path"] and row_is_untrusted(r) else {}),
        }
        for r in out_rows
    ]
    backlinks = [
        {
            "src_rel": r["src_rel"],
            "target_raw": _safe_meta(r["target_raw"]),
            "kind": r["kind"],
            "relation": r["relation"] or "",
            "title": _shown_title(r) if r["rel_path"] else "",
            "project": _safe_meta(r["project"] or ""),
            **({"trust": UNTRUSTED_LABEL} if r["rel_path"] and row_is_untrusted(r) else {}),
        }
        for r in back_rows
    ]
    return {
        "status": "OK",
        "note": clean_rel,
        "title": _shown_title(note_row),
        "outgoing_count": len(outgoing),
        "backlinks_count": len(backlinks),
        "outgoing": outgoing,
        "backlinks": backlinks,
    }


def build_query_context(
    vault: str | Path,
    query: str,
    *,
    project: str | None = None,
    limit: int = 6,
    max_chars: int = 3500,
    all_projects: bool = False,
    note_types: list[str] | None = None,
    tags: list[str] | None = None,
    trace_id: str | None = None,
    with_links: bool = False,
    explain: bool = False,
) -> dict[str, Any]:
    """Compile bounded, secret-filtered Markdown excerpts for *query*."""
    clean_trace_id = validate_trace_id(trace_id) if trace_id is not None else None

    def context_conflicts(conn: sqlite3.Connection, cycles: list[list[str]], replaced: set[str]) -> set[str]:
        if not cycles:
            return set()
        wanted_types = {str(t).strip().lower() for t in (note_types or []) if str(t).strip()}
        wanted_tags = set()
        tag_dict_data = None
        if tags:
            from .tags import canonicalize_tags, load_tag_dictionary

            tag_dict_data = load_tag_dictionary(vault_root)
            wanted_tags = set(canonicalize_tags(vault_root, tags, dict_data=tag_dict_data))

        def eligible(row: sqlite3.Row) -> bool:
            return _filter_row_eligible(
                row, vault_root=vault_root, project_norm=normalize_turkish(project) if project else "",
                all_projects=all_projects, include_archive=False, allow_daily=False, allow_synonyms=False,
                wanted_types=wanted_types, wanted_tags=wanted_tags, tag_dict_data=tag_dict_data, replaced=replaced,
            )[0]

        return _cycle_conflicts(conn, cycles, eligible, trace_id=clean_trace_id)

    vec_meta: dict[str, Any] = {}
    hidden_history: set[str] = set()
    hits = search_notes(
        vault,
        query,
        _replaced_out=hidden_history,
        project=project,
        limit=limit,
        all_projects=all_projects,
        note_types=note_types,
        tags=tags,
        trace_id=clean_trace_id,
        meta_out=vec_meta,
    )
    if (
        project
        and clean_trace_id is None
        and (not query.strip() or not meaningful_tokens(query))
        and (not note_types or "project_map" in {str(t).strip().lower() for t in note_types})
        and not tags
        and limit > 0
    ):
        vault_root = validate_vault_root(vault)
        db_path = index_db_path(vault_root)
        if db_path.is_file():
            map_fold = _norm_rel_fold(f"Projeler/{project.strip()}/Harita.md")
            with closing(_connect(db_path)) as conn:
                for mrow in conn.execute(
                    f"""
                    SELECT rel_path, sha256, title, note_type, project, topic, trace_id, updated_at, frontmatter_json, body
                    FROM notes
                    WHERE note_type = 'project_map'
                      AND {public_sql()}
                      AND COALESCE(LOWER(validity), 'valid') != 'rejected'
                    """
                ).fetchall():
                    if _norm_rel_fold(mrow["rel_path"]) == map_fold:
                        conflicts = set()
                        if '"yerine"' in mrow["frontmatter_json"]:
                            cycles: list[list[str]] = []
                            replaced = _replaced_paths(conn, cycles=cycles)
                            hidden_history = replaced
                            conflicts = context_conflicts(conn, cycles, replaced)
                        map_hit = {
                            "rel_path": mrow["rel_path"],
                            "title": _cycle_title(mrow, conflicts),
                            "score": 10.0,
                            "snippet": _make_snippet(mrow["body"], []),
                            "project": _safe_meta((mrow["project"] or "").strip()),
                            "note_type": mrow["note_type"],
                            "topic": _safe_meta(mrow["topic"]),
                            "trace_id": _safe_meta(mrow["trace_id"]),
                            "sha256": mrow["sha256"],
                            "updated_at": mrow["updated_at"],
                            "body": mrow["body"],
                        }
                        hits = [map_hit, *[h for h in hits if h["rel_path"] != mrow["rel_path"]]][:limit]
                        break
    raw_q_tokens = list(dict.fromkeys(tokenize(query)))
    from .synonyms import expand_query_tokens

    weighted_q, expansions_used = expand_query_tokens(raw_q_tokens, vault=vault) if raw_q_tokens else ([], {})
    q_tokens = [tok for tok, _, _ in weighted_q] if weighted_q else raw_q_tokens
    lines: list[str] = []
    used_chars = 0
    selected: list[dict[str, Any]] = []

    def _append_block(header: str, body_text: str, hit_meta: dict[str, Any], *, max_excerpt: int = 700, part: str = "") -> bool:
        nonlocal used_chars
        if has_secret(header):
            return True
        excerpt = build_match_excerpt(body_text, q_tokens, max_chars=max_excerpt, part=part)
        if hit_meta.get("trust"):
            excerpt = escape_headings(excerpt)
        block = f"{header}\n{excerpt}" if excerpt else header
        separator = 2 if lines else 0
        if used_chars + separator + len(block) > max_chars:
            remaining = max_chars - used_chars - separator
            if remaining < len(header) + 20:
                return False
            prefix_cut = block[: remaining - 2].rsplit("\n", 1)[0].rstrip()
            if len(prefix_cut) <= len(header):
                if hit_meta.get("note_type") in {"standard", "standard_log"}:
                    return False
                block = block[: remaining - 1].rstrip() + "…"
            else:
                block = prefix_cut + "\n…"
            if lines:
                lines.append("")
            lines.append(block)
            used_chars = max_chars
            selected.append(hit_meta)
            return False
        if lines:
            lines.append("")
        lines.append(block)
        used_chars += separator + len(block)
        selected.append(hit_meta)
        return True

    older_by_hit = (
        replaced_notes_of(vault, [h["rel_path"] for h in hits if not h.get("trust")], project=project, all_projects=all_projects)
        if hits
        else {}
    )
    primary_selected: list[dict[str, Any]] = []
    for hit in hits:
        link_target = re.sub(r"\.md$", "", hit["rel_path"], flags=re.IGNORECASE)
        header = f"### [[{link_target}]] ({hit['title']}){soz_suffix(hit.get('soz', ''))}{origin_suffix(hit.get('project', ''), project)}"
        hit_meta = {k: v for k, v in hit.items() if k not in ("body", "vector_part")}
        # A replacement cycle leaves its members visible, so none is an old version.
        older = [o for o in older_by_hit.get(hit["rel_path"], []) if o["rel_path"] in hidden_history]
        if older:
            # B9: the replaced note is hidden from search; point to it so the agent can open the history.
            for o in older:
                old_target = re.sub(r"\.md$", "", o["rel_path"], flags=re.IGNORECASE)
                header += f"\n← eskisi: [[{old_target}]] ({o['title']})"
            hit_meta["replaces"] = [o["rel_path"] for o in older]
        cont = _append_block(header, hit["body"], hit_meta, max_excerpt=700, part=hit.get("vector_part", ""))
        if hit_meta in selected:
            primary_selected.append(hit_meta)
        if not cont:
            break

    if with_links and primary_selected and used_chars < max_chars:
        from .standards import active_logs, active_standard_body

        vault_root = validate_vault_root(vault)
        db_path = index_db_path(vault_root)
        project_norm = normalize_turkish(project) if project else ""
        seen_paths = {h["rel_path"] for h in selected}
        total_linked = 0
        with closing(_connect(db_path)) as conn:
            cycles = []
            replaced = _replaced_paths(conn, cycles=cycles)
            conflicts = context_conflicts(conn, cycles, replaced)
            for src_hit in primary_selected:
                if total_linked >= 6 or used_chars >= max_chars:
                    break
                src_rel = src_hit["rel_path"]
                target_rows = conn.execute(
                    """
                    SELECT DISTINCT l.target_rel, n.rel_path, n.sha256, n.title, n.note_type,
                           n.project, n.validity, n.visibility, n.topic, n.frontmatter_json,
                           n.updated_at, n.trace_id, n.body
                    FROM links l
                    JOIN notes n ON n.rel_path = l.target_rel
                    WHERE l.src_rel = ? AND l.status = 'resolved' AND l.target_rel IS NOT NULL
                    ORDER BY l.target_raw, l.kind
                    """,
                    (src_rel,),
                ).fetchall()
                cards = [row["rel_path"] for row in target_rows if row["note_type"] == "standard"]
                logs = active_logs(conn, cards, project_norm, all_projects)
                per_hit = 0
                for row in target_rows:
                    if per_hit >= 3 or total_linked >= 6 or used_chars >= max_chars:
                        break
                    t_rel = row["rel_path"]
                    if t_rel in seen_paths or t_rel in replaced or not t_rel.lower().endswith(".md"):
                        continue
                    if not _row_in_scope(row, project_norm=project_norm, all_projects=all_projects):
                        continue
                    body = row["body"]
                    if row["note_type"] == "standard_log":
                        body = active_standard_body(body, body, log=True)
                    elif row["note_type"] == "standard":
                        body = active_standard_body(body, logs.get(t_rel, ""))
                    seen_paths.add(t_rel)
                    per_hit += 1
                    total_linked += 1
                    t_target = re.sub(r"\.md$", "", t_rel, flags=re.IGNORECASE)
                    src_target = re.sub(r"\.md$", "", src_rel, flags=re.IGNORECASE)
                    t_title = _cycle_title(row, conflicts)
                    t_soz = "" if row_is_untrusted(row) else _row_soz(row["frontmatter_json"])
                    origin = origin_suffix(row["project"] or "", project)
                    header = f"### [[{t_target}]] ({t_title}) *(via [[{src_target}]])*{soz_suffix(t_soz)}{origin}"
                    hit_meta = {
                        "rel_path": t_rel,
                        "title": t_title,
                        "score": 0.0,
                        "snippet": _make_snippet(body, q_tokens),
                        "project": _safe_meta((row["project"] or "").strip()),
                        "note_type": row["note_type"],
                        "topic": _safe_meta(row["topic"]),
                        "trace_id": _safe_meta(row["trace_id"]),
                        "sha256": row["sha256"],
                        "updated_at": row["updated_at"],
                        "via_link": src_rel,
                        **({"soz": t_soz} if t_soz else {}),
                        **({"trust": UNTRUSTED_LABEL} if row_is_untrusted(row) else {}),
                    }
                    if not _append_block(header, body, hit_meta, max_excerpt=500):
                        break

    text = "\n".join(lines)
    out: dict[str, Any] = {
        "status": "OK",
        "query": query,
        "project": project,
        "trace_id": clean_trace_id,
        "count": len(selected),
        "chars": len(text),
        "hits": selected,
        "text": text,
        "vector": vec_meta.get("vector", "off"),
    }
    if "vector_reason" in vec_meta:
        out["vector_reason"] = vec_meta["vector_reason"]
    if "vector_model" in vec_meta:
        out["vector_model"] = vec_meta["vector_model"]
    if explain:
        out["expansions"] = expansions_used
    return out


def _norm_title_cmp(text: str) -> str:
    return " ".join(re.split(r"[\s_\-]+", normalize_turkish(text or "").strip())).strip()


def _is_similarity_eligible(rel_path: str, note_type: str) -> bool:
    folded = _norm_rel_fold(rel_path)
    if folded.startswith(("arşiv/", "günlük/", "sonuçlar/", "companion/", "görevler/", "gelen/")):
        return False
    if folded.startswith("projeler/") and folded.endswith(("/last-session.md", "/threads.md", "/harita.md")):
        return False
    if (note_type or "").strip().lower() == "standard_log":
        return False
    return True


def find_similar_notes(
    vault: str | Path,
    title: str,
    content: str = "",
    *,
    project: str = "",
    rel_path: str = "",
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Find similar notes inside the same G2 project scope before creating a duplicate."""
    if limit <= 0:
        return []
    vault_root = validate_vault_root(vault)
    db_path = index_db_path(vault_root)
    stale_marker = state_dir_for_vault(vault_root) / "index-stale.marker"
    if not db_path.is_file() or stale_marker.is_file():
        sync_vault(vault_root)

    norm_title = _norm_title_cmp(title)
    sample_body = (content or "")[:SIMILAR_BODY_SAMPLE_CHARS]
    sample_text = f"{title or ''} {sample_body}".strip()
    sample_tokens = list(dict.fromkeys(meaningful_tokens(sample_text)))
    if not norm_title and not sample_tokens:
        return []

    self_fold = _norm_rel_fold(rel_path) if rel_path else ""
    project_norm = normalize_turkish(project) if project else ""

    conn = _connect(db_path)
    try:
        if _ensure_schema(conn, vault_root):
            conn.close()
            sync_vault(vault_root, force=True)
            conn = _connect(db_path)

        # 1. Exact or high-similarity title scan over lightweight metadata rows
        title_cands: dict[str, float] = {}
        if norm_title:
            t_len = len(norm_title)
            for row in conn.execute(
                "SELECT rel_path, title, note_type, project, validity, visibility, frontmatter_json FROM notes"
            ):
                cand_rel = row["rel_path"]
                if self_fold and _norm_rel_fold(cand_rel) == self_fold:
                    continue
                if not _is_similarity_eligible(cand_rel, row["note_type"]):
                    continue
                if not _row_in_scope(row, project_norm=project_norm, all_projects=False) or row_is_untrusted(row):
                    continue
                cand_norm = _norm_title_cmp(row["title"])
                if not cand_norm:
                    continue
                if cand_norm == norm_title:
                    title_cands[cand_rel] = 1.0
                    continue
                c_len = len(cand_norm)
                if min(t_len, c_len) / max(t_len, c_len) >= SIMILAR_TITLE_RATIO_THRESHOLD:
                    ratio = SequenceMatcher(None, norm_title, cand_norm).ratio()
                    if ratio >= SIMILAR_TITLE_RATIO_THRESHOLD:
                        title_cands[cand_rel] = ratio

        # 2. Token overlap shortlist via note_terms index
        token_shortlist: list[str] = []
        if sample_tokens:
            term_summary = _score_candidates_from_terms(conn, sample_tokens)
            if term_summary:
                ranked = sorted(term_summary.items(), key=lambda kv: (-kv[1][0], kv[0]))
                token_shortlist = [p for p, _ in ranked[:60]]

        fetch_paths = list(dict.fromkeys([*title_cands.keys(), *token_shortlist]))
        if not fetch_paths:
            return []

        rows_by_path: list[sqlite3.Row] = []
        for start in range(0, len(fetch_paths), _SQL_CHUNK):
            batch = fetch_paths[start : start + _SQL_CHUNK]
            placeholders = ",".join("?" for _ in batch)
            rows_by_path.extend(
                conn.execute(
                    f"""
                    SELECT rel_path, sha256, title, note_type, project, validity,
                           visibility, frontmatter_json, body
                    FROM notes
                    WHERE rel_path IN ({placeholders})
                    """,
                    batch,
                ).fetchall()
            )
    finally:
        conn.close()

    q_set = set(sample_tokens)
    scored: list[tuple[float, dict[str, Any]]] = []
    for row in rows_by_path:
        cand_rel = row["rel_path"]
        if self_fold and _norm_rel_fold(cand_rel) == self_fold:
            continue
        if not _is_similarity_eligible(cand_rel, row["note_type"]):
            continue
        if not _row_in_scope(row, project_norm=project_norm, all_projects=False) or row_is_untrusted(row):
            continue

        cand_title = _safe_meta(row["title"])
        cand_norm = _norm_title_cmp(cand_title)
        score = title_cands.get(cand_rel, 0.0)
        if score < 1.0 and norm_title and cand_norm:
            title_sim = SequenceMatcher(None, norm_title, cand_norm).ratio()
        else:
            title_sim = score

        if score < SIMILAR_TITLE_RATIO_THRESHOLD and q_set:
            cand_sample = f"{cand_title} {(row['body'] or '')[:SIMILAR_BODY_SAMPLE_CHARS]}"
            cand_set = set(meaningful_tokens(cand_sample))
            shared = len(q_set & cand_set)
            if shared >= SIMILAR_MIN_SHARED_TOKENS and cand_set:
                jaccard = shared / len(q_set | cand_set)
                combined = 0.45 * title_sim + 0.55 * jaccard
                if combined >= SIMILAR_COMBINED_THRESHOLD:
                    score = max(score, combined)

        if score >= SIMILAR_TITLE_RATIO_THRESHOLD or (
            score >= SIMILAR_COMBINED_THRESHOLD and title_cands.get(cand_rel, 0.0) == 0.0
        ):
            scored.append(
                (
                    score,
                    {
                        "rel_path": cand_rel,
                        "title": cand_title,
                        "score": round(score, 3),
                        "sha256": row["sha256"],
                    },
                )
            )
        elif cand_rel in title_cands:
            scored.append(
                (
                    score,
                    {
                        "rel_path": cand_rel,
                        "title": cand_title,
                        "score": round(score, 3),
                        "sha256": row["sha256"],
                    },
                )
            )

    scored.sort(key=lambda item: (-item[0], item[1]["rel_path"]))
    deduped: list[dict[str, Any]] = []
    seen_out: set[str] = set()
    for _, item in scored:
        if item["rel_path"] in seen_out:
            continue
        seen_out.add(item["rel_path"])
        deduped.append(item)
        if len(deduped) >= limit:
            break
    return deduped


def note_summaries(vault: str | Path, rel_paths: list[str]) -> dict[str, dict[str, str]]:
    """B7: ``{rel_path: {"title", "description"}}`` from the index (description falls back to the first sentence)."""
    vault_root = validate_vault_root(vault)
    db_path = index_db_path(vault_root)
    wanted = [p for p in dict.fromkeys(rel_paths) if p]
    out: dict[str, dict[str, str]] = {}
    if not wanted:
        return out
    if not db_path.is_file():
        sync_vault(vault_root)
    with closing(_connect(db_path)) as conn:
        _ensure_schema(conn, vault_root)
        for start in range(0, len(wanted), _SQL_CHUNK):
            batch = wanted[start : start + _SQL_CHUNK]
            placeholders = ",".join("?" for _ in batch)
            for row in conn.execute(
                f"SELECT rel_path, title, frontmatter_json, body FROM notes WHERE rel_path IN ({placeholders})", batch
            ):
                try:
                    fm = json.loads(row["frontmatter_json"] or "{}")
                except json.JSONDecodeError:
                    fm = {}
                desc = note_description(fm if isinstance(fm, dict) else {}) or first_meaningful_sentence(
                    "\n".join(_scrub_secret_lines(row["body"]))
                )
                out[row["rel_path"]] = {"title": _shown_title(row), "description": _safe_meta(desc)}
                if note_soz(fm) and not row_is_untrusted(row):
                    out[row["rel_path"]]["soz"] = note_soz(fm)
    return out


def closest_notes(
    vault: str | Path,
    name: str,
    *,
    project: str | None = None,
    all_projects: bool = False,
    limit: int = 3,
) -> list[dict[str, str]]:
    """B7: in-scope notes whose title or file name is closest to *name* (for "note not found" hints)."""
    vault_root = validate_vault_root(vault)
    db_path = index_db_path(vault_root)
    if not db_path.is_file():
        sync_vault(vault_root)
    stem = posixpath.basename(str(name or "").replace("\\", "/"))
    stem = stem[:-3] if stem.lower().endswith(".md") else stem
    target = _norm_title_cmp(stem.replace("-", " ").replace("_", " "))
    if not target:
        return []
    project_norm = normalize_turkish(project) if project else ""
    scored: list[tuple[float, str, str]] = []
    with closing(_connect(db_path)) as conn:
        _ensure_schema(conn, vault_root)
        for row in conn.execute(
            "SELECT rel_path, title, project, visibility, validity, frontmatter_json FROM notes"
        ):
            if not _row_in_scope(row, project_norm=project_norm, all_projects=all_projects):
                continue
            rel = row["rel_path"]
            file_stem = posixpath.basename(rel)[:-3].replace("-", " ").replace("_", " ")
            best = 0.0
            for cand in (row["title"] or "", file_stem):
                norm = _norm_title_cmp(cand)
                if norm:
                    best = max(best, SequenceMatcher(None, target, norm).ratio())
            if best > 0.0:
                scored.append((best, rel, _shown_title(row)))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [{"rel_path": rel, "title": title} for _, rel, title in scored[: max(0, limit)]]
