"""G21 Canonical tag dictionary (Bilgi/Etiketler.md), normalization, and doctor fix."""

from __future__ import annotations

from contextlib import closing
from difflib import get_close_matches
import json
from pathlib import Path
import re
from typing import Any
import unicodedata

from .frontmatter import FrontmatterEditError, is_private
from .index import _connect, _ensure_schema, _norm_rel_fold, index_db_path, sync_vault
from .paths import validate_vault_root
from .search_text import normalize_turkish
from .writer import NoteConflictError, note_edit, note_read

TAG_DICT_REL_PATH = "Bilgi/Etiketler.md"
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_ARROW_LINE_RE = re.compile(r"^\s*[-*]\s*(.+?)\s*(?:←|<-)\s*(.*?)\s*$")
_PLAIN_TAG_LINE_RE = re.compile(r"^\s*[-*]\s*(#[A-Za-zÇçĞğİıÖöŞşÜü0-9_\-]+|[A-Za-zÇçĞğİıÖöŞşÜü0-9_\-]+)\s*$")


def _tr_lower(raw: str) -> str:
    cleaned = unicodedata.normalize("NFC", str(raw or "")).strip().lstrip("#").strip()
    return cleaned.replace("İ", "i").replace("I", "ı").lower()


def load_tag_dictionary(vault: str | Path) -> dict[str, Any]:
    """Parse ``Bilgi/Etiketler.md`` into canonical tags and alias lookup map."""
    vault_root = validate_vault_root(vault)
    dict_file = vault_root / TAG_DICT_REL_PATH
    if not dict_file.is_file():
        return {
            "exists": False,
            "path": TAG_DICT_REL_PATH,
            "canonical_aliases": {},
            "alias_to_canonical": {},
        }

    raw_text = dict_file.read_text(encoding="utf-8-sig", errors="replace")
    cleaned = _HTML_COMMENT_RE.sub("", raw_text)

    canonical_aliases: dict[str, list[str]] = {}
    alias_to_canonical: dict[str, str] = {}
    for line in cleaned.splitlines():
        arrow_m = _ARROW_LINE_RE.match(line)
        if arrow_m:
            canon = _tr_lower(arrow_m.group(1))
            if not canon:
                continue
            aliases = [_tr_lower(part) for part in arrow_m.group(2).split(",") if _tr_lower(part)]
            aliases = [a for a in dict.fromkeys(aliases) if a != canon]
            canonical_aliases.setdefault(canon, [])
            for a in aliases:
                if a not in canonical_aliases[canon]:
                    canonical_aliases[canon].append(a)
            alias_to_canonical[canon] = canon
            alias_to_canonical.setdefault(normalize_turkish(canon), canon)
            for a in aliases:
                alias_to_canonical[a] = canon
                alias_to_canonical.setdefault(normalize_turkish(a), canon)
            continue

        plain_m = _PLAIN_TAG_LINE_RE.match(line)
        if plain_m:
            canon = _tr_lower(plain_m.group(1))
            if canon:
                canonical_aliases.setdefault(canon, [])
                alias_to_canonical[canon] = canon
                alias_to_canonical.setdefault(normalize_turkish(canon), canon)

    return {
        "exists": True,
        "path": TAG_DICT_REL_PATH,
        "canonical_aliases": canonical_aliases,
        "alias_to_canonical": alias_to_canonical,
    }


def _raw_tag_list(raw_tags: Any) -> list[str]:
    if isinstance(raw_tags, list):
        return [str(x).strip() for x in raw_tags if str(x).strip()]
    if isinstance(raw_tags, str) and raw_tags.strip():
        return [raw_tags.strip()]
    return []


def canonicalize_tags(
    vault: str | Path,
    raw_tags: Any,
    *,
    dict_data: dict[str, Any] | None = None,
) -> list[str]:
    """Normalize tags (Turkish lowercase, strip ``#``) and map known aliases to canonical tags."""
    items = _raw_tag_list(raw_tags)
    if not items:
        return []
    dd = dict_data if dict_data is not None else load_tag_dictionary(vault)
    a2c: dict[str, str] = dd.get("alias_to_canonical") or {}
    mapped: list[str] = []
    seen: set[str] = set()
    for raw in items:
        low = _tr_lower(raw)
        if not low:
            continue
        canon = a2c.get(low) or a2c.get(normalize_turkish(low)) or low
        if canon not in seen:
            seen.add(canon)
            mapped.append(canon)
    return mapped


def list_tags(vault: str | Path) -> dict[str, Any]:
    """Return canonical tags with counts and unknown tags with difflib suggestions."""
    vault_root = validate_vault_root(vault)
    sync_vault(vault_root)
    dd = load_tag_dictionary(vault_root)
    canonical_aliases: dict[str, list[str]] = dd["canonical_aliases"]
    alias_to_canonical: dict[str, str] = dd["alias_to_canonical"]
    canonical_names = sorted(canonical_aliases.keys())

    canon_counts: dict[str, int] = {k: 0 for k in canonical_names}
    unknown_counts: dict[str, int] = {}

    db_path = index_db_path(vault_root)
    with closing(_connect(db_path)) as conn:
        _ensure_schema(conn, vault_root)
        rows = conn.execute(
            "SELECT rel_path, tags_json, validity, visibility FROM notes"
        ).fetchall()

    dict_fold = _norm_rel_fold(TAG_DICT_REL_PATH)
    for row in rows:
        rel_fold = _norm_rel_fold(row["rel_path"])
        if rel_fold == dict_fold or rel_fold.startswith("arşiv/"):
            continue
        if is_private(row["visibility"]) or row["validity"] == "rejected":
            continue
        try:
            raw_list = json.loads(row["tags_json"] or "[]")
        except json.JSONDecodeError:
            raw_list = []
        note_seen: set[str] = set()
        for raw in _raw_tag_list(raw_list):
            low = _tr_lower(raw)
            if not low or low in note_seen:
                continue
            note_seen.add(low)
            if low in canonical_aliases:
                canon_counts[low] = canon_counts.get(low, 0) + 1
            else:
                unknown_counts[low] = unknown_counts.get(low, 0) + 1

    canonical_out = [
        {"tag": cname, "aliases": canonical_aliases[cname], "count": canon_counts.get(cname, 0)}
        for cname in canonical_names
    ]

    unknown_out: list[dict[str, Any]] = []
    for u_tag, cnt in sorted(unknown_counts.items(), key=lambda kv: (-kv[1], kv[0])):
        suggestion = alias_to_canonical.get(u_tag) or alias_to_canonical.get(normalize_turkish(u_tag))
        if not suggestion and canonical_names:
            matches = get_close_matches(u_tag, canonical_names, n=1, cutoff=0.6)
            if matches:
                suggestion = matches[0]
            else:
                norm_map = {normalize_turkish(c): c for c in canonical_names}
                norm_matches = get_close_matches(normalize_turkish(u_tag), list(norm_map.keys()), n=1, cutoff=0.6)
                if norm_matches:
                    suggestion = norm_map[norm_matches[0]]
        unknown_out.append({"tag": u_tag, "count": cnt, "suggestion": suggestion})

    return {
        "status": "OK",
        "dictionary_path": TAG_DICT_REL_PATH,
        "dictionary_exists": dd["exists"],
        "canonical": canonical_out,
        "unknown": unknown_out,
    }


def fix_vault_tags(vault: str | Path) -> dict[str, Any]:
    """Rewrite vault note tags to canonical forms via locked hash-checked ``note_edit``."""
    vault_root = validate_vault_root(vault)
    sync_vault(vault_root)
    dd = load_tag_dictionary(vault_root)
    db_path = index_db_path(vault_root)
    with closing(_connect(db_path)) as conn:
        _ensure_schema(conn, vault_root)
        paths = [
            row["rel_path"]
            for row in conn.execute("SELECT rel_path FROM notes ORDER BY rel_path ASC").fetchall()
        ]

    dict_fold = _norm_rel_fold(TAG_DICT_REL_PATH)
    updated: list[dict[str, Any]] = []
    conflicts: list[str] = []
    unchanged = 0

    for rel in paths:
        rel_fold = _norm_rel_fold(rel)
        if rel_fold == dict_fold or rel_fold.startswith("arşiv/"):
            continue
        cur = note_read(vault_root, rel)
        raw_tags = cur["frontmatter"].get("tags")
        orig_list = _raw_tag_list(raw_tags)
        if not orig_list:
            unchanged += 1
            continue
        canon_list = canonicalize_tags(vault_root, orig_list, dict_data=dd)
        if canon_list == orig_list:
            unchanged += 1
            continue
        try:
            res = note_edit(
                vault_root,
                rel,
                expected_hash=cur["sha256"],
                frontmatter_updates={"tags": canon_list},
            )
            updated.append({"path": res["path"], "from": orig_list, "to": canon_list})
        except (NoteConflictError, FrontmatterEditError):
            conflicts.append(rel)

    return {
        "status": "OK",
        "updated": updated,
        "conflicts": conflicts,
        "unchanged_count": unchanged,
    }
