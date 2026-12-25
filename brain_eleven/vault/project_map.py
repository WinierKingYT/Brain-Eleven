"""Generated per-project Obsidian map note (Projeler/<project>/Harita.md)."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
from typing import Any

from .index import _connect, _norm_rel_fold, _safe_meta, index_db_path, row_is_untrusted, sync_vault
from .paths import is_safe_vault_file, validate_vault_root
from .search_text import normalize_turkish
from .writer import NoteNotFoundError, note_create, note_edit, note_read

MAP_START = "<!-- b11-map:start -->"
MAP_END = "<!-- b11-map:end -->"
MAP_MAX_PER_SECTION = 30
MAP_TOP_LINKED = 10
MAP_RECENT_RECEIPTS = 5

_SECTION_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Kararlar", ("decision",)),
    ("Öğrenimler", ("learning",)),
    ("Standartlar", ("standard", "standard_log")),
    ("Model Karneleri", ("model_card",)),
    ("Görevler", ("task",)),
)


def _validate_project_name(project: str) -> str:
    clean = (project or "").strip()
    if (
        not clean
        or "/" in clean
        or "\\" in clean
        or ".." in clean
        or ":" in clean
        or any(ord(c) < 32 for c in clean)
    ):
        raise ValueError(f"Invalid project name: {project}")
    return clean


def _format_note_item(row: Any) -> str:
    rel_path = row["rel_path"]
    target = rel_path.removesuffix(".md")
    title = _safe_meta(row["title"]) or Path(target).name
    date_part = str(row["updated_at"] or "")[:10] or "-"
    return f"- [[{target}|{title}]] *(güncelleme: {date_part})*"


def _render_map_block(
    notes_rows: list[Any],
    top_linked: list[tuple[str, str, int]],
) -> str:
    buckets: dict[str, list[Any]] = {name: [] for name, _ in _SECTION_GROUPS}
    buckets["Diğer Notlar"] = []

    type_to_section: dict[str, str] = {}
    for sec_name, types in _SECTION_GROUPS:
        for t in types:
            type_to_section[t] = sec_name

    receipts: list[Any] = []
    for row in notes_rows:
        nt = str(row["note_type"] or "").strip().lower()
        if nt == "receipt":
            receipts.append(row)
            continue
        sec = type_to_section.get(nt, "Diğer Notlar")
        buckets[sec].append(row)

    lines: list[str] = [MAP_START]
    has_content = False

    def _emit_section(sec_name: str) -> None:
        nonlocal has_content
        items = buckets[sec_name]
        if not items:
            return
        has_content = True
        items_sorted = sorted(items, key=lambda r: r["rel_path"])
        items_sorted.sort(key=lambda r: str(r["updated_at"] or ""), reverse=True)
        lines.extend([f"## {sec_name}", ""])
        for row in items_sorted[:MAP_MAX_PER_SECTION]:
            lines.append(_format_note_item(row))
        if len(items_sorted) > MAP_MAX_PER_SECTION:
            lines.append(f"- *(+{len(items_sorted) - MAP_MAX_PER_SECTION} not daha)*")
        lines.append("")

    for sec_name in ("Kararlar", "Öğrenimler"):
        _emit_section(sec_name)

    if top_linked:
        has_content = True
        lines.extend(["## En Çok Bağlananlar", ""])
        for target_rel, title, cnt in top_linked[:MAP_TOP_LINKED]:
            target = target_rel.removesuffix(".md")
            safe_title = _safe_meta(title) or Path(target).name
            lines.append(f"- [[{target}|{safe_title}]] — {cnt} bağlantı")
        lines.append("")

    for sec_name in [s for s, _ in _SECTION_GROUPS if s not in ("Kararlar", "Öğrenimler")]:
        _emit_section(sec_name)
    _emit_section("Diğer Notlar")

    if receipts:
        has_content = True
        recent = sorted(receipts, key=lambda r: r["rel_path"])
        recent.sort(key=lambda r: str(r["updated_at"] or ""), reverse=True)
        lines.extend(["## Son İş Kayıtları", ""])
        for row in recent[:MAP_RECENT_RECEIPTS]:
            lines.append(_format_note_item(row))
        if len(recent) > MAP_RECENT_RECEIPTS:
            lines.append(f"- *(+{len(recent) - MAP_RECENT_RECEIPTS} kayıt daha)*")
        lines.append("")

    if not has_content:
        lines.extend(["*(Henüz bu proje için indekslenmiş not yok.)*", ""])

    lines.append(MAP_END)
    return "\n".join(lines)


def generate_project_map(vault: str | Path, project: str) -> dict[str, Any]:
    """Generate or safely update ``Projeler/<project>/Harita.md`` inside b11-map markers."""
    clean_proj = _validate_project_name(project)
    vault_root = validate_vault_root(vault)
    sync_vault(vault_root)

    proj_norm = normalize_turkish(clean_proj)
    proj_prefix = _norm_rel_fold(f"Projeler/{clean_proj}/")
    map_rel = f"Projeler/{clean_proj}/Harita.md"
    map_fold = _norm_rel_fold(map_rel)

    db_path = index_db_path(vault_root)
    proj_rows: list[Any] = []
    top_linked: list[tuple[str, str, int]] = []
    with closing(_connect(db_path)) as conn:
        all_rows = conn.execute(
            """
            SELECT rel_path, title, note_type, project, validity, visibility, frontmatter_json, updated_at
            FROM notes
            WHERE COALESCE(LOWER(visibility), 'public') != 'private'
              AND COALESCE(LOWER(validity), 'valid') != 'rejected'
            """
        ).fetchall()

        title_by_rel: dict[str, str] = {}
        proj_paths: set[str] = set()
        receipt_paths: set[str] = set()
        for row in all_rows:
            rel = row["rel_path"]
            rel_fold = _norm_rel_fold(rel)
            if rel_fold == map_fold or rel_fold.startswith(("arşiv/", "günlük/")):
                continue
            if row_is_untrusted(row):  # hooks give the map, so it may not carry an outside title
                continue
            note_proj = (row["project"] or "").strip()
            in_proj = (note_proj and normalize_turkish(note_proj) == proj_norm) or rel_fold.startswith(proj_prefix)
            if in_proj:
                proj_rows.append(row)
                proj_paths.add(rel)
                if str(row["note_type"] or "").strip().lower() == "receipt":
                    receipt_paths.add(rel)
                title_by_rel[rel] = row["title"]

        if proj_paths:
            counts: dict[str, int] = {}
            raw_pairs = conn.execute(
                """
                SELECT l.src_rel, l.target_rel
                FROM links l
                JOIN notes n ON n.rel_path = l.src_rel
                WHERE l.status = 'resolved'
                  AND l.target_rel IS NOT NULL
                  AND COALESCE(LOWER(n.visibility), 'public') != 'private'
                  AND COALESCE(LOWER(n.validity), 'valid') != 'rejected'
                """
            ).fetchall()
            for pr in raw_pairs:
                t_rel = pr["target_rel"]
                if t_rel not in proj_paths or t_rel in receipt_paths:
                    continue
                src_fold = _norm_rel_fold(pr["src_rel"])
                if src_fold.startswith(("günlük/", "arşiv/")) or src_fold == map_fold:
                    continue
                counts[t_rel] = counts.get(t_rel, 0) + 1
            for t_rel, cnt in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:MAP_TOP_LINKED]:
                top_linked.append((t_rel, title_by_rel.get(t_rel, ""), cnt))

    generated_block = _render_map_block(proj_rows, top_linked)
    desired_fm = {
        "title": f"Harita: {clean_proj}",
        "type": "project_map",
        "project": clean_proj,
        "generated": True,
        "visibility": "public",
        "validity": "valid",
    }

    try:
        cur = note_read(vault_root, map_rel)
    except NoteNotFoundError:
        body = f"# {clean_proj} — Proje Haritası\n\n{generated_block}\n"
        created = note_create(
            vault_root,
            map_rel,
            body,
            frontmatter=desired_fm,
            allow_similar=True,
            log_daily=False,
        )
        return {
            "status": "CREATED",
            "project": clean_proj,
            "path": created["path"],
            "sha256": created["sha256"],
            "notes_count": len(proj_rows),
        }

    cur_body = (cur["body"] or "").replace("\r\n", "\n").replace("\r", "\n")
    start_idx = cur_body.find(MAP_START)
    end_idx = cur_body.find(MAP_END)
    if start_idx == -1 or end_idx == -1 or end_idx < start_idx:
        raise ValueError(
            f"Missing {MAP_START} / {MAP_END} markers in {map_rel}; refusing to overwrite existing note"
        )

    new_body = cur_body[:start_idx] + generated_block + cur_body[end_idx + len(MAP_END) :]
    cur_fm = cur["frontmatter"]
    fm_matches = (
        cur_fm.get("type") == "project_map"
        and cur_fm.get("generated") is True
        and normalize_turkish(str(cur_fm.get("project") or "")) == proj_norm
        and cur_fm.get("visibility") == "public"
        and cur_fm.get("validity") == "valid"
    )
    if new_body.strip("\n") == cur_body.strip("\n") and fm_matches:
        return {
            "status": "UNCHANGED",
            "project": clean_proj,
            "path": map_rel,
            "sha256": cur["sha256"],
            "notes_count": len(proj_rows),
        }

    updated = note_edit(
        vault_root,
        map_rel,
        expected_hash=cur["sha256"],
        body=new_body,
        frontmatter_updates={
            "type": "project_map",
            "project": clean_proj,
            "generated": True,
            "visibility": "public",
            "validity": "valid",
        },
    )
    return {
        "status": "UPDATED",
        "project": clean_proj,
        "path": updated["path"],
        "sha256": updated["sha256"],
        "notes_count": len(proj_rows),
    }


def _discover_projects(vault_root: Path) -> list[str]:
    by_fold: dict[str, str] = {}
    proj_dir = vault_root / "Projeler"
    if proj_dir.is_dir() and is_safe_vault_file(vault_root, proj_dir):
        for sub in sorted(proj_dir.iterdir(), key=lambda p: p.name.casefold()):
            if sub.name.startswith(".") or not sub.is_dir() or not is_safe_vault_file(vault_root, sub):
                continue
            by_fold.setdefault(normalize_turkish(sub.name), sub.name)

    db_path = index_db_path(vault_root)
    if db_path.is_file():
        with closing(_connect(db_path)) as conn:
            for row in conn.execute(
                "SELECT rel_path, project, frontmatter_json FROM notes WHERE project != ''"
                " AND COALESCE(LOWER(visibility), 'public') != 'private'"
                " AND COALESCE(LOWER(validity), 'valid') != 'rejected'"
            ):
                pname = str(row["project"] or "").strip()
                if pname and not row_is_untrusted(row):
                    by_fold.setdefault(normalize_turkish(pname), pname)

    return [by_fold[k] for k in sorted(by_fold)]


def generate_all_project_maps(vault: str | Path) -> dict[str, Any]:
    """Generate or update ``Harita.md`` for every active project in *vault*."""
    vault_root = validate_vault_root(vault)
    sync_vault(vault_root)
    projects = _discover_projects(vault_root)
    results: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for proj in projects:
        try:
            results.append(generate_project_map(vault_root, proj))
        except ValueError as exc:
            skipped.append({"project": proj, "reason": str(exc)})
    return {"status": "OK", "count": len(results), "projects": results, "skipped": skipped}
