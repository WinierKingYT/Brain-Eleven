"""Verbatim monthly archival for Companion/Last-Session.md and Companion/Threads.md.

Adapted from avenoxai/avenoxbeyin (MIT License, Copyright (c) 2026 Avenox):
when companion handoff/thread files grow beyond the character budget, oldest
sections move verbatim into monthly Arşiv/ files without summarization.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
from typing import Any

from .paths import is_safe_vault_file, validate_vault_root
from .writer import NoteConflictError, NoteExistsError, NoteNotFoundError, note_create, note_edit, note_read

COMPACT_TARGETS: tuple[tuple[str, str], ...] = (
    ("Companion/Last-Session.md", "Last-Session"),
    ("Companion/Threads.md", "Threads"),
)
_YM_RE = re.compile(r"\b(20\d{2}-\d{2})\b")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def _split_sections(body: str | None) -> tuple[str, list[str]]:
    """Split Markdown *body* into ``(preamble, sections)`` ignoring CommonMark code fences."""
    clean = (body or "").replace("\r\n", "\n")
    if not clean:
        return "", []
    lines = clean.splitlines()
    in_fence = False
    fence_char = ""
    fence_len = 0
    h2_indices: list[int] = []
    h3_indices: list[int] = []

    for idx, line in enumerate(lines):
        if in_fence:
            stripped = line.strip()
            if (
                len(stripped) >= fence_len
                and set(stripped) == {fence_char}
                and (len(line) - len(line.lstrip(" "))) <= 3
            ):
                in_fence = False
            continue
        fence_match = _FENCE_OPEN_RE.match(line)
        if fence_match:
            marker, info = fence_match.group(1), fence_match.group(2)
            # CommonMark: backtick info strings cannot contain backticks (so ```inline``` stays inline).
            if not (marker[0] == "`" and "`" in info):
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
                continue
        if line.startswith("## "):
            h2_indices.append(idx)
        elif line.startswith("### "):
            h3_indices.append(idx)

    if len(h2_indices) >= 2:
        split_indices = h2_indices
    elif len(h3_indices) >= 2:
        split_indices = h3_indices
    else:
        split_indices = h2_indices or h3_indices
    if not split_indices:
        return clean, []

    preamble = "\n".join(lines[: split_indices[0]]).rstrip()
    sections: list[str] = []
    for pos, start in enumerate(split_indices):
        end = split_indices[pos + 1] if pos + 1 < len(split_indices) else len(lines)
        chunk = "\n".join(lines[start:end]).strip()
        if chunk:
            sections.append(chunk)
    return preamble, sections


def _join_body(preamble: str, sections: list[str]) -> str:
    parts = [p for p in (preamble.strip(), "\n\n".join(sections).strip()) if p]
    return "\n\n".join(parts) + "\n" if parts else ""


def _section_month(section: str, fallback_ym: str) -> str:
    first_line = section.splitlines()[0] if section else ""
    match = _YM_RE.search(first_line)
    return match.group(1) if match else fallback_ym


def _norm_section(chunk: str) -> str:
    return "\n".join(ln.rstrip() for ln in chunk.replace("\r\n", "\n").strip().splitlines())


def _append_archive_verbatim(
    vault_root: Path,
    archive_rel: str,
    source_rel: str,
    ym: str,
    chunks: list[str],
) -> None:
    """Create or append verbatim sections to *archive_rel* with exact section-level dedup."""
    unique_chunks: list[str] = []
    seen_norms: set[str] = set()
    for chunk in chunks:
        norm = _norm_section(chunk)
        if norm not in seen_norms:
            seen_norms.add(norm)
            unique_chunks.append(chunk.strip())

    for _ in range(5):
        try:
            current = note_read(vault_root, archive_rel)
            arch_preamble, arch_sections = _split_sections(current["body"])
            existing_norms = {_norm_section(sec) for sec in arch_sections}
            missing = [c for c in unique_chunks if _norm_section(c) not in existing_norms]
            if not missing:
                return
            new_body = _join_body(arch_preamble, [*arch_sections, *missing])
            note_edit(
                vault_root,
                archive_rel,
                expected_hash=current["sha256"],
                body=new_body,
            )
            return
        except NoteNotFoundError:
            fm = {
                "title": f"Arşiv {Path(archive_rel).stem}",
                "type": "archive",
                "source": source_rel,
                "month": ym,
            }
            header = f"# {Path(archive_rel).stem}\n\n" + "\n\n".join(unique_chunks) + "\n"
            try:
                note_create(vault_root, archive_rel, header, frontmatter=fm, allow_similar=True, log_daily=False)
                return
            except NoteExistsError:
                continue
        except NoteConflictError:
            continue
    raise RuntimeError(f"Could not write archive note {archive_rel} due to concurrent edits")


def discover_compact_targets(vault_root: Path, project: str | None = None) -> list[tuple[str, str]]:
    """Return ``(rel_path, archive_stem)`` targets for global and/or per-project companion files."""
    if project:
        clean = project.strip()
        return [
            (f"Projeler/{clean}/Last-Session.md", f"{clean}-Last-Session"),
            (f"Projeler/{clean}/Threads.md", f"{clean}-Threads"),
        ]

    targets: list[tuple[str, str]] = list(COMPACT_TARGETS)
    proj_root = vault_root / "Projeler"
    if proj_root.is_dir() and is_safe_vault_file(vault_root, proj_root):
        for sub in sorted(proj_root.iterdir(), key=lambda p: p.name.casefold()):
            if sub.name.startswith(".") or not sub.is_dir() or not is_safe_vault_file(vault_root, sub):
                continue
            for fname, suffix in (("Last-Session.md", "Last-Session"), ("Threads.md", "Threads")):
                cand = sub / fname
                if cand.is_file() and is_safe_vault_file(vault_root, cand):
                    targets.append((f"Projeler/{sub.name}/{fname}", f"{sub.name}-{suffix}"))
    return targets


def companion_compact(
    vault: str | Path,
    *,
    max_chars: int = 3000,
    keep_sections: int = 2,
    targets: list[tuple[str, str]] | None = None,
    project: str | None = None,
) -> dict[str, Any]:
    """Move oldest sections verbatim from oversized Companion or project card notes into ``Arşiv/``."""
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 200:
        raise ValueError("max_chars must be an integer >= 200")
    if isinstance(keep_sections, bool) or not isinstance(keep_sections, int) or keep_sections < 1:
        raise ValueError("keep_sections must be an integer >= 1")

    vault_root = validate_vault_root(vault)
    fallback_ym = datetime.now().astimezone().strftime("%Y-%m")
    archived_files: list[str] = []
    details: list[dict[str, Any]] = []
    total_moved = 0
    total_freed = 0

    active_targets = targets if targets is not None else discover_compact_targets(vault_root, project=project)
    for rel_path, archive_stem in active_targets:
        completed = False
        for _ in range(4):
            try:
                current = note_read(vault_root, rel_path)
            except NoteNotFoundError:
                completed = True
                break

            body = current["body"]
            if len(body) <= max_chars:
                completed = True
                break

            preamble, sections = _split_sections(body)
            if len(sections) <= keep_sections:
                completed = True
                break

            remaining = list(sections)
            moved: list[str] = []
            while len(remaining) > keep_sections and len(_join_body(preamble, remaining)) > max_chars:
                moved.append(remaining.pop(0))

            if not moved:
                completed = True
                break

            # Archive FIRST so a crash before source pruning never loses data.
            by_month: dict[str, list[str]] = {}
            for chunk in moved:
                ym = _section_month(chunk, fallback_ym)
                by_month.setdefault(ym, []).append(chunk)

            created_archives: list[str] = []
            for ym, chunks in by_month.items():
                arch_rel = f"Arşiv/{archive_stem}-{ym}.md"
                _append_archive_verbatim(vault_root, arch_rel, rel_path, ym, chunks)
                created_archives.append(arch_rel)

            new_body = _join_body(preamble, remaining)
            try:
                note_edit(vault_root, rel_path, expected_hash=current["sha256"], body=new_body)
            except NoteConflictError:
                continue

            for arch_rel in created_archives:
                if arch_rel not in archived_files:
                    archived_files.append(arch_rel)
            freed = max(0, len(body) - len(new_body))
            total_moved += len(moved)
            total_freed += freed
            details.append(
                {
                    "source": rel_path,
                    "moved_sections": len(moved),
                    "kept_sections": len(remaining),
                    "bytes_freed": freed,
                    "archives": created_archives,
                }
            )
            completed = True
            break

        if not completed:
            raise RuntimeError(f"Could not compact {rel_path} due to concurrent edits")

    maps_summary: dict[str, Any] | None = None
    try:
        from .project_map import generate_all_project_maps, generate_project_map

        if project:
            if (vault_root / "Projeler" / project.strip()).is_dir():
                maps_summary = generate_project_map(vault_root, project.strip())
        else:
            maps_summary = generate_all_project_maps(vault_root)
    except Exception:
        maps_summary = None

    out: dict[str, Any] = {
        "status": "COMPACTED" if total_moved else "UNCHANGED",
        "moved_sections": total_moved,
        "bytes_freed": total_freed,
        "archived_files": archived_files,
        "details": details,
    }
    if maps_summary is not None:
        out["maps"] = maps_summary
    return out
