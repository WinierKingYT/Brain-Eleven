"""G23 Knowledge compilations: detect mature lesson clusters, prepare bounded prompts, apply & link."""

from __future__ import annotations

from collections import deque
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any

from brain_eleven.runtime.capture_safety import has_secret, scrub_text
from brain_eleven.runtime.token_estimate import ConservativeTokenEstimator

from .frontmatter import FrontmatterEditError, extract_links, extract_title, parse_note
from .index import (
    _build_target_lookup,
    _connect,
    _ensure_schema,
    _norm_rel_fold,
    _resolve_link,
    _row_in_scope,
    _safe_meta,
    index_db_path,
    row_is_untrusted,
    sync_vault,
)
from .paths import validate_vault_root
from .records import _slug, log_daily_activity
from .search_text import normalize_turkish
from .tags import canonicalize_tags, load_tag_dictionary
from .writer import NoteConflictError, note_create, note_edit, note_read

COMPILATIONS_DIR = "Bilgi/Derlemeler"
DEFAULT_MIN_LESSONS = 8
DEFAULT_PREPARE_TOKEN_CAP = 6000


def _clean_line(text: str) -> str:
    return " ".join((text or "").replace("\r", " ").replace("\n", " ").split()).strip()


def _parse_fm(row: Any) -> dict[str, Any]:
    try:
        data = json.loads(row["frontmatter_json"] or "{}")
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, KeyError, TypeError):
        return {}


def _parse_str_list(raw_json: Any) -> list[str]:
    if isinstance(raw_json, list):
        return [str(x).strip() for x in raw_json if str(x).strip()]
    if isinstance(raw_json, str):
        try:
            parsed = json.loads(raw_json or "[]")
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except json.JSONDecodeError:
            pass
    return []


def _clean_tags(vault_root: Path, raw: list[str], tag_dict: Any) -> list[str]:
    """Canonical tags to print, checked before and after: lowering hides a key, the dictionary could bring one."""
    tags = canonicalize_tags(vault_root, [t for t in raw if not has_secret(t)], dict_data=tag_dict)
    return [t for t in tags if not has_secret(t)]


def _is_uncompiled_lesson(row: Any) -> bool:
    fm = _parse_fm(row)
    nt = str(row["note_type"] or "").strip().lower()
    maturity = str(fm.get("maturity") or "").strip().lower()
    if (nt != "learning" and maturity != "learning") or row_is_untrusted(row):
        return False
    compiled_into = fm.get("compiled_into")
    if isinstance(compiled_into, list):
        return not any(str(x).strip() for x in compiled_into)
    if compiled_into is not None and str(compiled_into).strip():
        return False
    return True


def _row_project(row: Any) -> str:
    proj = str(row["project"] or "").strip()
    if proj:
        return proj
    rel = str(row["rel_path"] or "")
    parts = rel.split("/")
    if len(parts) >= 3 and parts[0].casefold() == "projeler":
        return parts[1].strip()
    return ""


def _target_compilation_rel(tag: str, project: str = "") -> str:
    seed = f"{project}-{tag}" if project else tag
    return f"{COMPILATIONS_DIR}/{_slug(seed, limit=60)}.md"


def _find_existing_compilation_map(
    rows: list[Any],
    *,
    vault_root: Path,
    tag_dict: dict[str, Any],
) -> dict[tuple[str, str], str]:
    """Map ``(canon_tag, project_norm) -> compilation rel_path`` for existing compilations."""
    mapping: dict[tuple[str, str], str] = {}
    for row in rows:
        if str(row["note_type"] or "").strip().lower() != "compilation":
            continue
        fm = _parse_fm(row)
        raw_tag = fm.get("tag")
        tags_raw = _parse_str_list(row["tags_json"])
        cand_tags = canonicalize_tags(
            vault_root,
            ([raw_tag] if raw_tag else []) + tags_raw,
            dict_data=tag_dict,
        )
        pnorm = normalize_turkish(_row_project(row))
        for ct in cand_tags:
            mapping.setdefault((ct, pnorm), row["rel_path"])
            mapping.setdefault((ct, ""), row["rel_path"])
    return mapping


def _build_uncompiled_clusters(
    uncompiled_rows: list[Any],
    links_rows: list[Any],
) -> list[dict[str, Any]]:
    by_rel = {r["rel_path"]: r for r in uncompiled_rows}
    adj: dict[str, set[str]] = {rel: set() for rel in by_rel}
    for lrow in links_rows:
        src = lrow["src_rel"]
        dst = lrow["target_rel"]
        if src in adj and dst in adj and src != dst:
            adj[src].add(dst)
            adj[dst].add(src)

    visited: set[str] = set()
    clusters: list[dict[str, Any]] = []
    for start in sorted(adj):
        if start in visited:
            continue
        comp: list[str] = []
        queue: deque[str] = deque([start])
        visited.add(start)
        while queue:
            cur = queue.popleft()
            comp.append(cur)
            for nb in sorted(adj[cur]):
                if nb not in visited:
                    visited.add(nb)
                    queue.append(nb)
        if len(comp) < 2:
            continue
        # Hub = highest degree in component, tie-broken lexicographically
        hub = sorted(comp, key=lambda r: (-len(adj[r]), r))[0]
        clusters.append(
            {
                "key": _slug(Path(hub).stem, limit=48),
                "hub": hub,
                "rows": [by_rel[r] for r in comp],
            }
        )
    return clusters


def compile_candidates(
    vault: str | Path,
    *,
    project: str = "",
    min_lessons: int = DEFAULT_MIN_LESSONS,
    all_projects: bool = False,
) -> dict[str, Any]:
    """Detect canonical tag or wikilink clusters with >= ``min_lessons`` uncompiled lessons."""
    if min_lessons < 1:
        raise ValueError("min_lessons >= 1 olmalıdır")

    vault_root = validate_vault_root(vault)
    sync_vault(vault_root)
    proj_clean = _clean_line(project)
    project_norm = normalize_turkish(proj_clean)
    tag_dict = load_tag_dictionary(vault_root)

    db_path = index_db_path(vault_root)
    with closing(_connect(db_path)) as conn:
        _ensure_schema(conn, vault_root)
        all_rows = conn.execute(
            """
            SELECT rel_path, sha256, title, note_type, project, validity, visibility,
                   tags_json, links_json, frontmatter_json, updated_at, body
            FROM notes
            ORDER BY rel_path ASC
            """
        ).fetchall()
        links_rows = conn.execute(
            "SELECT src_rel, target_rel FROM links WHERE status = 'resolved' AND target_rel IS NOT NULL"
        ).fetchall()

    scoped_rows = [
        r for r in all_rows if _row_in_scope(r, project_norm=project_norm, all_projects=all_projects)
    ]
    uncompiled = [r for r in scoped_rows if _is_uncompiled_lesson(r) and not has_secret(r["rel_path"])]
    comp_map = _find_existing_compilation_map(scoped_rows, vault_root=vault_root, tag_dict=tag_dict)

    by_tag: dict[str, list[Any]] = {}
    for row in uncompiled:
        raw_tags = _parse_str_list(row["tags_json"])
        for ctag in _clean_tags(vault_root, raw_tags, tag_dict):
            by_tag.setdefault(ctag, []).append(row)

    candidates: list[dict[str, Any]] = []
    tag_sets: set[frozenset[str]] = set()
    for ctag, rows in sorted(by_tag.items()):
        if len(rows) < min_lessons:
            continue
        sorted_rows = sorted(rows, key=lambda r: r["rel_path"])
        sorted_rows.sort(key=lambda r: str(r["updated_at"] or ""), reverse=True)
        lesson_paths = [r["rel_path"] for r in sorted_rows]
        tag_sets.add(frozenset(lesson_paths))
        existing_comp = comp_map.get((ctag, project_norm)) or comp_map.get((ctag, "")) or ""
        candidates.append(
            {
                "kind": "tag",
                "key": ctag,
                "count": len(lesson_paths),
                "lesson_paths": lesson_paths,
                "newest_at": str(sorted_rows[0]["updated_at"] or ""),
                "existing_compilation": existing_comp or None,
            }
        )

    for cl in _build_uncompiled_clusters(uncompiled, links_rows):
        rows = cl["rows"]
        if len(rows) < min_lessons:
            continue
        path_set = frozenset(r["rel_path"] for r in rows)
        if path_set in tag_sets:
            continue
        sorted_rows = sorted(rows, key=lambda r: r["rel_path"])
        sorted_rows.sort(key=lambda r: str(r["updated_at"] or ""), reverse=True)
        candidates.append(
            {
                "kind": "cluster",
                "key": cl["key"],
                "count": len(sorted_rows),
                "lesson_paths": [r["rel_path"] for r in sorted_rows],
                "newest_at": str(sorted_rows[0]["updated_at"] or ""),
                "existing_compilation": None,
            }
        )

    candidates.sort(key=lambda c: (-int(c["count"]), c["kind"], c["key"]))
    return {
        "status": "OK",
        "min_lessons": min_lessons,
        "project": proj_clean,
        "count": len(candidates),
        "candidates": candidates,
    }


def compile_prepare(
    vault: str | Path,
    *,
    tag: str = "",
    cluster: str = "",
    project: str = "",
    token_cap: int = DEFAULT_PREPARE_TOKEN_CAP,
    all_projects: bool = False,
) -> dict[str, Any]:
    """Prepare bounded lesson payloads (~``token_cap`` tokens) for agent compilation."""
    if not _clean_line(tag) and not _clean_line(cluster):
        raise ValueError("Bir tag veya cluster belirtilmelidir")
    if token_cap < 100:
        raise ValueError("token_cap >= 100 olmalıdır")

    vault_root = validate_vault_root(vault)
    sync_vault(vault_root)
    proj_clean = _clean_line(project)
    project_norm = normalize_turkish(proj_clean)
    tag_dict = load_tag_dictionary(vault_root)

    canon_tag = ""
    if _clean_line(tag):
        mapped = canonicalize_tags(vault_root, [tag], dict_data=tag_dict)
        canon_tag = mapped[0] if mapped else _clean_line(tag).lstrip("#").lower()
    cluster_slug = _slug(cluster, limit=48) if _clean_line(cluster) else ""

    db_path = index_db_path(vault_root)
    with closing(_connect(db_path)) as conn:
        _ensure_schema(conn, vault_root)
        all_rows = conn.execute(
            """
            SELECT rel_path, sha256, title, note_type, project, validity, visibility,
                   tags_json, links_json, frontmatter_json, updated_at, body
            FROM notes
            ORDER BY rel_path ASC
            """
        ).fetchall()
        links_rows = conn.execute(
            "SELECT src_rel, target_rel FROM links WHERE status = 'resolved' AND target_rel IS NOT NULL"
        ).fetchall()

    scoped_rows = [
        r for r in all_rows if _row_in_scope(r, project_norm=project_norm, all_projects=all_projects)
    ]
    uncompiled = [r for r in scoped_rows if _is_uncompiled_lesson(r) and not has_secret(r["rel_path"])]
    comp_map = _find_existing_compilation_map(scoped_rows, vault_root=vault_root, tag_dict=tag_dict)

    selected: list[Any] = []
    if canon_tag:
        for row in uncompiled:
            ctags = canonicalize_tags(vault_root, _parse_str_list(row["tags_json"]), dict_data=tag_dict)
            if canon_tag in ctags:
                selected.append(row)
    else:
        for cl in _build_uncompiled_clusters(uncompiled, links_rows):
            if cl["key"] == cluster_slug or any(_slug(Path(r["rel_path"]).stem, limit=48) == cluster_slug for r in cl["rows"]):
                selected = list(cl["rows"])
                break

    # Newest first so oldest lessons are dropped first when exceeding token_cap
    selected.sort(key=lambda r: r["rel_path"])
    selected.sort(key=lambda r: str(r["updated_at"] or ""), reverse=True)

    est = ConservativeTokenEstimator()
    included: list[dict[str, Any]] = []
    omitted: list[dict[str, Any]] = []
    used_tokens = 0
    capped = False

    for row in selected:
        item = {
            "rel_path": row["rel_path"],
            "title": _safe_meta(row["title"]),
            "sha256": row["sha256"],
            "updated_at": str(row["updated_at"] or ""),
            "tags": _clean_tags(vault_root, _parse_str_list(row["tags_json"]), tag_dict),
            "links": [link for link in _parse_str_list(row["links_json"]) if not has_secret(link)],
            "body": scrub_text(row["body"]),
        }
        tok = est.estimate(f"{item['title']}\n{item['rel_path']}\n{item['body']}").count + 16
        if not capped and (used_tokens + tok <= token_cap):
            used_tokens += tok
            included.append(item)
        else:
            capped = True
            omitted.append(
                {
                    "rel_path": row["rel_path"],
                    "title": _safe_meta(row["title"]),
                    "sha256": row["sha256"],
                    "updated_at": str(row["updated_at"] or ""),
                }
            )

    existing_comp = (comp_map.get((canon_tag, project_norm)) or comp_map.get((canon_tag, ""))) if canon_tag else None
    return {
        "status": "OK",
        "tag": canon_tag,
        "cluster": cluster_slug,
        "project": proj_clean,
        "token_cap": token_cap,
        "used_tokens": used_tokens,
        "included": included,
        "omitted": omitted,
        "existing_compilation": existing_comp,
    }


def _resolve_source_ref(raw_ref: str, lookup: dict[str, list[str]]) -> tuple[str | None, str]:
    raw = str(raw_ref or "").strip()
    if raw.startswith("[[") and raw.endswith("]]"):
        raw = raw[2:-2].strip()
    if "|" in raw:
        raw = raw.split("|", 1)[0].strip()
    if "#" in raw:
        raw = raw.split("#", 1)[0].strip()
    if not raw:
        return None, "unresolved"
    return _resolve_link("", raw, "wikilink", lookup)


def compile_apply(
    vault: str | Path,
    *,
    tag: str,
    file_path: str | Path,
    project: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate an agent-written compilation Markdown note, publish it, and mark sources ``compiled_into``."""
    clean_tag_raw = _clean_line(tag)
    if not clean_tag_raw:
        raise ValueError("Derleme için `--tag` gereklidir")

    vault_root = validate_vault_root(vault)
    tag_dict = load_tag_dictionary(vault_root)
    mapped_tags = canonicalize_tags(vault_root, [clean_tag_raw], dict_data=tag_dict)
    canon_tag = mapped_tags[0] if mapped_tags else clean_tag_raw.lstrip("#").lower()

    candidate_path = Path(file_path).expanduser()
    if not candidate_path.is_absolute() and not candidate_path.is_file():
        candidate_path = vault_root / file_path
    if not candidate_path.is_file():
        raise FileNotFoundError(f"Derleme dosyası bulunamadı: {file_path}")

    raw_text = candidate_path.read_text(encoding="utf-8-sig")
    if has_secret(raw_text):
        raise ValueError("Derleme içeriğinde olası gizli bilgi/anahtar tespit edildi; reddedildi.")

    fm_parsed, body_raw = parse_note(raw_text)
    fm_in = fm_parsed if isinstance(fm_parsed, dict) else {}
    body = str(body_raw or "").strip()
    if not body:
        raise ValueError("Derleme notu gövdesi boş olamaz")

    raw_sources = fm_in.get("sources")
    if isinstance(raw_sources, str) and raw_sources.strip():
        source_entries = [raw_sources.strip()]
    elif isinstance(raw_sources, list):
        source_entries = [str(x).strip() for x in raw_sources if str(x).strip()]
    else:
        source_entries = []
    if not source_entries:
        raise ValueError("Derleme notu frontmatter `sources` listesi en az bir kaynak içermelidir")

    proj_clean = _clean_line(project or str(fm_in.get("project") or ""))
    project_norm = normalize_turkish(proj_clean)

    sync_vault(vault_root)
    db_path = index_db_path(vault_root)
    with closing(_connect(db_path)) as conn:
        _ensure_schema(conn, vault_root)
        all_rows = conn.execute(
            "SELECT rel_path, project, validity, visibility, frontmatter_json FROM notes ORDER BY rel_path ASC"
        ).fetchall()

    scoped_paths = [
        r["rel_path"]
        for r in all_rows
        if _row_in_scope(r, project_norm=project_norm, all_projects=False)
    ]
    scoped_set = set(scoped_paths)
    lookup = _build_target_lookup([r["rel_path"] for r in all_rows], vault_root)

    # Resolve all wikilinks present in the compilation body
    body_resolved_rels: set[str] = set()
    for target_raw, kind in extract_links(None, body):
        t_rel, status = _resolve_link("", target_raw, kind, lookup)
        if status == "resolved" and t_rel:
            body_resolved_rels.add(t_rel)

    resolved_sources: list[str] = []
    seen_sources: set[str] = set()
    for src_entry in source_entries:
        s_rel, status = _resolve_source_ref(src_entry, lookup)
        if status != "resolved" or not s_rel or s_rel not in scoped_set:
            raise ValueError(f"Geçersiz, bulunamayan veya kapsam dışı kaynak not: {src_entry}")
        if s_rel not in body_resolved_rels:
            raise ValueError(f"Derleme gövdesi listedeki kaynağa [[wikilink]] bağlantısı içermiyor: {s_rel}")
        if s_rel not in seen_sources:
            seen_sources.add(s_rel)
            resolved_sources.append(s_rel)

    comp_rel = _target_compilation_rel(canon_tag, proj_clean)
    comp_target = re.sub(r"\.md$", "", comp_rel, flags=re.IGNORECASE)
    title = str(fm_in.get("title") or "").strip() or extract_title("", {}, body) or f"{canon_tag} Derlemesi"

    existing_tags = fm_in.get("tags") if isinstance(fm_in.get("tags"), list) else []
    merged_tags = canonicalize_tags(vault_root, [canon_tag, *existing_tags], dict_data=tag_dict)
    source_wikilinks = [
        "[[" + re.sub(r"\.md$", "", s_rel, flags=re.IGNORECASE) + "]]"  # no backslash in an f-string: Python 3.11
        for s_rel in resolved_sources
    ]

    comp_abs = vault_root / comp_rel
    if comp_abs.is_file():
        existing = note_read(vault_root, comp_rel)
        prev_sources_raw = existing["frontmatter"].get("sources")
        prev_list = [str(x).strip() for x in prev_sources_raw] if isinstance(prev_sources_raw, list) else []
        merged_source_links: list[str] = []
        seen_links: set[str] = set()
        for wl in [*prev_list, *source_wikilinks]:
            norm_wl = _norm_rel_fold(wl)
            if wl and norm_wl not in seen_links:
                seen_links.add(norm_wl)
                merged_source_links.append(wl)
        fm_updates = {
            "title": title,
            "type": "compilation",
            "tag": canon_tag,
            "tags": merged_tags,
            "project": proj_clean,
            "scope": "project" if proj_clean else "global",
            "sources": merged_source_links,
        }
        write_res = note_edit(
            vault_root,
            comp_rel,
            expected_hash=existing["sha256"],
            body=body + "\n",
            frontmatter_updates=fm_updates,
        )
        op_status = "UPDATED"
    else:
        merged_source_links = source_wikilinks
        fm_out = {
            "title": title,
            "type": "compilation",
            "tag": canon_tag,
            "tags": merged_tags,
            "project": proj_clean,
            "scope": "project" if proj_clean else "global",
            "sources": merged_source_links,
        }
        write_res = note_create(
            vault_root,
            comp_rel,
            body + "\n",
            frontmatter=fm_out,
            allow_similar=True,
            log_daily=False,
        )
        op_status = "CREATED"

    updated_sources: list[str] = []
    skipped_conflicts: list[str] = []
    comp_wikilink = f"[[{comp_target}]]"
    for s_rel in resolved_sources:
        cur = note_read(vault_root, s_rel)
        try:
            note_edit(
                vault_root,
                s_rel,
                expected_hash=cur["sha256"],
                frontmatter_updates={"compiled_into": comp_wikilink},
            )
            updated_sources.append(s_rel)
        except (NoteConflictError, FrontmatterEditError):
            skipped_conflicts.append(s_rel)

    try:
        daily_rel = log_daily_activity(
            vault_root,
            rel_path=comp_rel,
            summary=f"derleme ({canon_tag}): {len(resolved_sources)} kaynak",
            project=proj_clean,
            action="derleme",
            now=now,
        )
    except Exception:
        daily_rel = "skipped"

    return {
        "status": op_status,
        "path": comp_rel,
        "sha256": write_res["sha256"],
        "tag": canon_tag,
        "project": proj_clean,
        "sources": merged_source_links,
        "updated_sources": updated_sources,
        "skipped_conflicts": skipped_conflicts,
        "daily_note": daily_rel,
    }
