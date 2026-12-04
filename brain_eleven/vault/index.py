"""SQLite keyword index, incremental vault sync, and query context builder."""

from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any
import unicodedata

from brain_eleven.runtime.capture_safety import contains_any_secret
from brain_eleven.runtime.secret_check import contains_secret

from .frontmatter import extract_title, extract_wikilinks, parse_note, validate_trace_id
from .paths import is_safe_vault_file, resolve_vault_note, state_dir_for_vault, validate_vault_root
from .search_text import meaningful_tokens, normalize_turkish, token_matches, tokenize

SCHEMA_VERSION = "2"
_SKIP_DIR_PREFIX = "."
_SQL_CHUNK = 500
_PEM_BEGIN = re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")
_PEM_END = re.compile(r"-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")


def index_db_path(vault: str | Path) -> Path:
    """Return the SQLite index path outside the vault."""
    return state_dir_for_vault(vault) / "index.sqlite"


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(os.fspath(db_path), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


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
        if stored_ver != SCHEMA_VERSION or "trace_id" not in cols:
            conn.executescript(
                """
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
        CREATE TABLE IF NOT EXISTS note_terms (
            term TEXT NOT NULL,
            rel_path TEXT NOT NULL,
            field TEXT NOT NULL,
            freq INTEGER NOT NULL,
            PRIMARY KEY (term, rel_path, field)
        );
        CREATE INDEX IF NOT EXISTS idx_note_terms_term ON note_terms(term);
        CREATE INDEX IF NOT EXISTS idx_note_terms_path ON note_terms(rel_path);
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


def _scrub_secret_lines(text: str) -> list[str]:
    """Return safe non-empty lines, stripping PEM private-key blocks and secret lines."""
    safe_lines: list[str] = []
    in_pem = False
    for raw in (text or "").splitlines():
        if _PEM_BEGIN.search(raw):
            in_pem = True
            continue
        if in_pem:
            if _PEM_END.search(raw):
                in_pem = False
            continue
        stripped = raw.strip()
        if not stripped or contains_secret(stripped):
            continue
        safe_lines.append(stripped)
    return safe_lines


def _safe_meta(value: str) -> str:
    if not value:
        return ""
    return "[redacted]" if (contains_secret(value) or contains_any_secret(value)) else value


def _build_note_record(rel_path: str, mtime_ns: int, size: int, raw_bytes: bytes) -> tuple[tuple[Any, ...], list[tuple[str, str, str, int]]]:
    sha = hashlib.sha256(raw_bytes).hexdigest()
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    fm, body = parse_note(text)
    title = extract_title(rel_path, fm, body)
    links = extract_wikilinks(body)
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

    title_meta_text = " ".join([title, topic, project, " ".join(tags), rel_path.rsplit(".", 1)[0].replace("/", " ")])
    title_tokens = tokenize(title_meta_text)
    body_tokens = tokenize(body)
    norm_title = normalize_turkish(title_meta_text)
    norm_body = normalize_turkish(body)

    title_counts = Counter(title_tokens)
    body_counts = Counter(body_tokens)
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
    if term_rows:
        conn.executemany(
            "INSERT INTO note_terms(term, rel_path, field, freq) VALUES (?, ?, ?, ?)",
            term_rows,
        )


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


def _iter_vault_markdown(vault_root: Path) -> list[tuple[str, Path, os.stat_result]]:
    found: list[tuple[str, Path, os.stat_result]] = []
    if not vault_root.is_dir():
        return found
    for dirpath, dirnames, filenames in os.walk(vault_root, followlinks=False):
        current_dir = Path(dirpath)
        kept_dirs = []
        for dname in dirnames:
            if dname.startswith(_SKIP_DIR_PREFIX):
                continue
            sub = current_dir / dname
            if is_safe_vault_file(vault_root, sub):
                kept_dirs.append(dname)
        dirnames[:] = sorted(kept_dirs)
        for fname in sorted(filenames):
            if not fname.lower().endswith(".md") or fname.startswith(_SKIP_DIR_PREFIX):
                continue
            candidate = current_dir / fname
            if not is_safe_vault_file(vault_root, candidate):
                continue
            try:
                st = os.lstat(candidate)
            except OSError:
                continue
            rel = candidate.relative_to(vault_root).as_posix()
            found.append((rel, candidate, st))
    return found


def sync_vault(vault: str | Path, *, force: bool = False) -> dict[str, Any]:
    """Incrementally synchronize all Markdown notes in *vault* into index.sqlite."""
    vault_root = validate_vault_root(vault)
    intents_dir = state_dir_for_vault(vault_root) / "intents"
    if intents_dir.is_dir() and any(intents_dir.glob("*.json")):
        from .writer import recover_intents

        recover_intents(vault_root)
    db_path = index_db_path(vault_root)
    disk_files = _iter_vault_markdown(vault_root)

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

            stale = [path for path in existing if path not in seen_paths]
            if stale:
                conn.executemany("DELETE FROM note_terms WHERE rel_path = ?", [(p,) for p in stale])
                conn.executemany("DELETE FROM notes WHERE rel_path = ?", [(p,) for p in stale])
                removed = len(stale)

            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        total = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]

    (state_dir_for_vault(vault_root) / "index-stale.marker").unlink(missing_ok=True)

    return {
        "status": "SYNCED",
        "added": added,
        "updated": updated,
        "removed": removed,
        "unchanged": unchanged,
        "total": int(total),
        "db_path": str(db_path),
    }


def _score_candidates_from_terms(
    conn: sqlite3.Connection,
    q_tokens: list[str],
) -> dict[str, tuple[float, int, bool]]:
    """Compute base term score, matched token count, and strong-match flag using ``note_terms`` only."""
    n_q = len(q_tokens)
    best_title: dict[str, list[float]] = {}
    best_body: dict[str, list[float]] = {}

    for idx, q_tok in enumerate(q_tokens):
        term_rows: list[tuple[str, str, str]] = []
        if len(q_tok) >= 3:
            if len(q_tok) >= 6:
                stem = q_tok[:5]
            elif len(q_tok) == 3:
                stem = q_tok[:3]
            else:
                stem = q_tok[:4]
            term_rows.extend(
                conn.execute(
                    "SELECT rel_path, field, term FROM note_terms WHERE term >= ? AND term < ?",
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
                        f"SELECT rel_path, field, term FROM note_terms WHERE term IN ({placeholders})",
                        batch,
                    ).fetchall()
                )
        else:
            term_rows.extend(
                conn.execute(
                    "SELECT rel_path, field, term FROM note_terms WHERE term = ?",
                    (q_tok,),
                ).fetchall()
            )

        weight_cache: dict[str, float] = {}
        for rel_path, field, doc_term in term_rows:
            w = weight_cache.get(doc_term)
            if w is None:
                w = token_matches(q_tok, doc_term)
                weight_cache[doc_term] = w
            if w <= 0.0:
                continue
            target_map = best_title if field == "title" else best_body
            arr = target_map.get(rel_path)
            if arr is None:
                arr = [0.0] * n_q
                target_map[rel_path] = arr
            if w > arr[idx]:
                arr[idx] = w

    summary: dict[str, tuple[float, int, bool]] = {}
    for rel_path in set(best_title) | set(best_body):
        t_arr = best_title.get(rel_path)
        b_arr = best_body.get(rel_path)
        score = 0.0
        matched_q = 0
        strong = False
        for idx in range(n_q):
            tv = t_arr[idx] if t_arr is not None else 0.0
            bv = b_arr[idx] if b_arr is not None else 0.0
            if tv > 0.0 or bv > 0.0:
                matched_q += 1
                if tv >= 0.75 or bv >= 0.75:
                    strong = True
                score += tv * 3.0 + bv * 1.0
        if score > 0.0:
            summary[rel_path] = (score, matched_q, strong)
    return summary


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
        return best_line[: max_chars - 1].rstrip() + "…"
    return best_line


def search_notes(
    vault: str | Path,
    query: str,
    *,
    project: str | None = None,
    limit: int = 8,
    include_archive: bool = False,
    all_projects: bool = False,
    filter_stop_words: bool = False,
    min_score: float = 0.0,
    require_strong_match: bool = False,
    note_types: list[str] | None = None,
    tags: list[str] | None = None,
    trace_id: str | None = None,
    auto_sync: bool = True,
) -> list[dict[str, Any]]:
    """Search indexed vault notes with Turkish-aware prefix matching and project scoping."""
    clean_trace_id = validate_trace_id(trace_id) if trace_id is not None else None
    if limit <= 0:
        return []
    vault_root = validate_vault_root(vault)
    db_path = index_db_path(vault_root)
    stale_marker = state_dir_for_vault(vault_root) / "index-stale.marker"
    if auto_sync or not db_path.is_file() or stale_marker.is_file():
        sync_vault(vault_root)

    raw_tokens = meaningful_tokens(query) if filter_stop_words else tokenize(query)
    q_tokens = list(dict.fromkeys(raw_tokens))
    if not q_tokens and clean_trace_id is None:
        return []
    norm_query = normalize_turkish(query).strip()

    meta_rows: list[sqlite3.Row] = []
    term_summary: dict[str, tuple[float, int, bool]] = {}
    conn = _connect(db_path)
    try:
        if _ensure_schema(conn, vault_root):
            conn.close()
            sync_vault(vault_root, force=True)
            conn = _connect(db_path)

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
            if not meta_rows:
                return []
            for row in meta_rows:
                term_summary[row["rel_path"]] = (1.0, 0, True)
        else:
            term_summary = _score_candidates_from_terms(conn, q_tokens)
            if not term_summary:
                return []

            eligible_paths = [
                path
                for path, (raw_score, _, strong) in sorted(term_summary.items())
                if raw_score > 0.0 and (not require_strong_match or strong)
            ]
            if not eligible_paths:
                return []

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

        project_norm = normalize_turkish(project) if project else ""
        wanted_types = {str(t).strip().lower() for t in (note_types or []) if str(t).strip()}
        wanted_tags = {normalize_turkish(str(t)) for t in (tags or []) if str(t).strip()}

        pre_scored: list[tuple[float, sqlite3.Row, str]] = []
        for row in meta_rows:
            if row["visibility"] == "private" or row["validity"] == "rejected":
                continue
            rel_path = row["rel_path"]
            rel_folded = _norm_rel_fold(rel_path)
            if not include_archive and rel_folded.startswith("arşiv/"):
                continue
            if wanted_types and str(row["note_type"] or "").strip().lower() not in wanted_types:
                continue
            if wanted_tags:
                try:
                    raw_tags = json.loads(row["tags_json"] or "[]")
                    note_tags = {normalize_turkish(str(t)) for t in raw_tags if str(t).strip()}
                except json.JSONDecodeError:
                    note_tags = set()
                if not wanted_tags.issubset(note_tags):
                    continue

            note_project = (row["project"] or "").strip()
            try:
                fm = json.loads(row["frontmatter_json"] or "{}")
                note_scope = str(fm.get("scope") or "").strip().lower() if isinstance(fm, dict) else ""
            except json.JSONDecodeError:
                note_scope = ""

            if not all_projects:
                is_shared = note_scope == "shared"
                is_global = not note_project and not rel_folded.startswith("projeler/")
                if project_norm:
                    if normalize_turkish(note_project) != project_norm and not is_global and not is_shared:
                        continue
                elif not is_global and not is_shared:
                    continue

            score, matched_q, _ = term_summary[rel_path]
            if len(q_tokens) > 1 and matched_q == len(q_tokens):
                score *= 1.35

            if project_norm and normalize_turkish(note_project) == project_norm:
                score *= 1.5
            elif rel_folded.startswith("bilgi/"):
                score *= 1.15

            pre_scored.append((score, row, note_project))

        if not pre_scored:
            return []

        pre_scored.sort(key=lambda item: (-item[0], item[1]["rel_path"]))
        top_k = max(limit * 4, 32)
        shortlisted = pre_scored[:top_k]
        short_paths = [item[1]["rel_path"] for item in shortlisted]

        body_map: dict[str, tuple[str, str, str]] = {}
        for start in range(0, len(short_paths), _SQL_CHUNK):
            batch = short_paths[start : start + _SQL_CHUNK]
            placeholders = ",".join("?" for _ in batch)
            for b_row in conn.execute(
                f"SELECT rel_path, body, norm_title, norm_body FROM notes WHERE rel_path IN ({placeholders})",
                batch,
            ):
                body_map[b_row["rel_path"]] = (b_row["body"], b_row["norm_title"], b_row["norm_body"])
    finally:
        conn.close()

    scored_with_phrase: list[tuple[float, sqlite3.Row, str, str]] = []
    for base_score, row, note_project in shortlisted:
        rel_path = row["rel_path"]
        body_text, norm_title, norm_body = body_map.get(rel_path, ("", "", ""))
        score = base_score
        if norm_query and (norm_query in norm_title or norm_query in norm_body):
            score += 2.0
        if score < min_score:
            continue
        scored_with_phrase.append((score, row, note_project, body_text))

    scored_with_phrase.sort(key=lambda item: (-item[0], item[1]["rel_path"]))
    results: list[dict[str, Any]] = []
    for score, row, note_project, body_text in scored_with_phrase[:limit]:
        results.append(
            {
                "rel_path": row["rel_path"],
                "title": _safe_meta(row["title"]),
                "score": round(score, 3),
                "snippet": _make_snippet(body_text, q_tokens),
                "project": _safe_meta(note_project),
                "note_type": row["note_type"],
                "topic": _safe_meta(row["topic"]),
                "trace_id": _safe_meta(row["trace_id"]),
                "sha256": row["sha256"],
                "updated_at": row["updated_at"],
                "body": body_text,
            }
        )
    return results


def build_match_excerpt(
    body: str,
    query_tokens: list[str],
    *,
    max_chars: int = 700,
    window: int = 3,
    max_windows: int = 2,
) -> str:
    """Return secret-scrubbed excerpt centered around the best query-matching lines."""
    lines = _scrub_secret_lines(body)
    if not lines or max_chars <= 0:
        return ""
    full = "\n".join(lines)
    if len(full) <= max_chars:
        return full

    has_heading = lines[0].startswith("# ")
    start_idx = 1 if has_heading else 0
    scored: list[tuple[float, int]] = []
    if query_tokens:
        for idx in range(start_idx, len(lines)):
            ln_tokens = tokenize(lines[idx])
            if not ln_tokens:
                continue
            line_score = sum(max((token_matches(qt, dt) for dt in ln_tokens), default=0.0) for qt in query_tokens)
            if line_score > 0:
                scored.append((line_score, idx))

    if not scored:
        excerpt = "\n".join(lines[:8])
        if len(excerpt) <= max_chars:
            return excerpt
        cut = excerpt[: max_chars - 2].rsplit("\n", 1)[0].rstrip()
        return (cut + "\n…") if len(cut) >= 80 else (excerpt[: max_chars - 1].rstrip() + "…")

    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    chosen_anchors: list[int] = []
    for _, idx in scored:
        if any(abs(idx - anchor) <= window * 2 for anchor in chosen_anchors):
            continue
        chosen_anchors.append(idx)
        if len(chosen_anchors) >= max_windows:
            break

    def _render_ranges(sel_ranges: list[tuple[int, int]]) -> str:
        out: list[str] = [lines[0]] if has_heading else []
        cursor = start_idx
        for r_start, r_end in sel_ranges:
            if r_start > cursor:
                out.append("…")
            out.extend(lines[r_start:r_end])
            cursor = r_end
        if cursor < len(lines):
            out.append("…")
        return "\n".join(out)

    best_anchor = chosen_anchors[0]
    ranges: list[tuple[int, int]] = []
    for anchor in sorted(chosen_anchors):
        r_start = max(start_idx, anchor - window)
        r_end = min(len(lines), anchor + window + 1)
        if ranges and r_start <= ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], max(ranges[-1][1], r_end))
        else:
            ranges.append((r_start, r_end))

    excerpt = _render_ranges(ranges)
    if len(excerpt) <= max_chars:
        return excerpt

    # Keep highest-scoring anchor first by shrinking down to single best window if needed.
    for w in range(window, -1, -1):
        single = _render_ranges([(max(start_idx, best_anchor - w), min(len(lines), best_anchor + w + 1))])
        if len(single) <= max_chars:
            return single
    single = _render_ranges([(best_anchor, best_anchor + 1)])
    if len(single) <= max_chars:
        return single
    return lines[best_anchor][: max(0, max_chars - 1)].rstrip() + "…"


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
) -> dict[str, Any]:
    """Compile bounded, secret-filtered Markdown excerpts for *query*."""
    clean_trace_id = validate_trace_id(trace_id) if trace_id is not None else None
    hits = search_notes(
        vault,
        query,
        project=project,
        limit=limit,
        all_projects=all_projects,
        note_types=note_types,
        tags=tags,
        trace_id=clean_trace_id,
    )
    q_tokens = list(dict.fromkeys(tokenize(query)))
    lines: list[str] = []
    used_chars = 0
    selected: list[dict[str, Any]] = []

    for hit in hits:
        excerpt = build_match_excerpt(hit["body"], q_tokens, max_chars=700)

        link_target = re.sub(r"\.md$", "", hit["rel_path"], flags=re.IGNORECASE)
        header = f"### [[{link_target}]] ({hit['title']})"
        if contains_secret(header):
            continue
        block = f"{header}\n{excerpt}" if excerpt else header
        separator = 2 if lines else 0
        if used_chars + separator + len(block) > max_chars:
            remaining = max_chars - used_chars - separator
            if remaining < len(header) + 20:
                break
            prefix_cut = block[: remaining - 2].rsplit("\n", 1)[0].rstrip()
            if len(prefix_cut) <= len(header):
                block = block[: remaining - 1].rstrip() + "…"
            else:
                block = prefix_cut + "\n…"
            if lines:
                lines.append("")
            lines.append(block)
            selected.append({k: v for k, v in hit.items() if k != "body"})
            break

        if lines:
            lines.append("")
        lines.append(block)
        used_chars += separator + len(block)
        selected.append({k: v for k, v in hit.items() if k != "body"})

    text = "\n".join(lines)
    return {
        "status": "OK",
        "query": query,
        "project": project,
        "trace_id": clean_trace_id,
        "count": len(selected),
        "chars": len(text),
        "hits": selected,
        "text": text,
    }
