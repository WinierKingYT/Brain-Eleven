"""Markdown task notes under Görevler/ with frontmatter status & revision tracking.

Adapted from avenoxai/avenoxbeyin (MIT License, Copyright (c) 2026 Avenox):
tasks live directly as Markdown notes with monotonic revision checks on update.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any
import unicodedata
import uuid

from .frontmatter import is_untrusted, parse_note, read_note_text
from .paths import is_safe_vault_file, resolve_vault_note, validate_vault_root
from .search_text import normalize_turkish
from .writer import NoteConflictError, note_create, note_edit, note_read, validate_note_content_safe

VALID_STATUSES = ("open", "in_progress", "blocked", "done", "cancelled")
VALID_PRIORITIES = ("low", "normal", "high")
ACTIVE_STATUSES = {"open", "in_progress", "blocked"}


class TaskRevisionConflictError(ValueError):
    """Raised when task_update uses a stale revision number."""

    def __init__(self, expected_revision: int, actual_revision: int, task_id: str):
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision
        self.task_id = task_id
        super().__init__(
            f"Task revision conflict on {task_id}: expected {expected_revision}, got {actual_revision}"
        )


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _slug(text: str, limit: int = 44) -> str:
    folded = normalize_turkish(text)
    cleaned = re.sub(r"[^a-z0-9]+", "-", folded).strip("-")
    return cleaned[:limit].strip("-") or "gorev"


def task_create(
    vault: str | Path,
    title: str,
    *,
    project: str = "",
    priority: str = "normal",
    status: str = "open",
    body: str = "",
) -> dict[str, Any]:
    """Create a new Markdown task note under ``Görevler/`` at revision 1."""
    clean_title = (title or "").strip()
    if not clean_title:
        raise ValueError("Task title cannot be empty")
    if status not in VALID_STATUSES:
        raise ValueError(f"Invalid task status: {status}")
    if priority not in VALID_PRIORITIES:
        raise ValueError(f"Invalid task priority: {priority}")
    validate_note_content_safe(clean_title)
    validate_note_content_safe(body or "")

    now = _utc_now()
    short_hex = uuid.uuid4().hex[:6]
    task_id = f"TSK-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{short_hex}"
    rel_path = f"Görevler/{task_id}-{_slug(clean_title)}.md"
    fm = {
        "id": task_id,
        "title": clean_title,
        "type": "task",
        "status": status,
        "revision": 1,
        "project": (project or "").strip(),
        "priority": priority,
        "created_at": now,
        "updated_at": now,
    }
    md_body = f"# {clean_title}\n\n{body.strip()}\n" if (body or "").strip() else f"# {clean_title}\n"
    res = note_create(vault, rel_path, md_body, frontmatter=fm, allow_similar=True, log_daily=False)
    from .records import log_daily_activity

    daily_status = log_daily_activity(
        vault,
        rel_path=res["path"],
        summary=clean_title,
        project=(project or "").strip(),
        action="görev",
    )
    out: dict[str, Any] = {
        "status": "CREATED",
        "id": task_id,
        "revision": 1,
        "task_status": status,
        "path": res["path"],
        "sha256": res["sha256"],
    }
    if daily_status == "skipped":
        out["daily_note"] = "skipped"
    return out


def _resolve_task_rel_path(vault: str | Path, task_ref: str) -> str:
    root = validate_vault_root(vault)
    ref = (task_ref or "").strip()
    if not ref:
        raise ValueError("task_ref cannot be empty")
    norm_ref = unicodedata.normalize("NFC", ref.replace("\\", "/"))
    if norm_ref.lower().endswith(".md") or "/" in norm_ref:
        if norm_ref.casefold().startswith("görevler/"):
            candidate = "Görevler/" + norm_ref.split("/", 1)[1]
        else:
            candidate = f"Görevler/{norm_ref}"
        abs_path, clean_rel = resolve_vault_note(root, candidate)
        if not abs_path.is_file() or not clean_rel.lower().endswith(".md"):
            raise FileNotFoundError(f"Task note not found: {clean_rel}")
        return clean_rel

    tasks_dir = root / "Görevler"
    if tasks_dir.is_dir() and is_safe_vault_file(root, tasks_dir):
        for path in sorted(tasks_dir.glob("*.md")):
            if not is_safe_vault_file(root, path):
                continue
            try:
                fm, _ = parse_note(read_note_text(path))
            except OSError:
                continue
            if str(fm.get("type") or "").lower() != "task":
                continue
            if str(fm.get("id") or "") == ref or path.stem == ref:
                return f"Görevler/{path.name}"
    raise FileNotFoundError(f"Task not found: {task_ref}")


def task_update(
    vault: str | Path,
    task_ref: str,
    *,
    expected_revision: int,
    status: str | None = None,
    priority: str | None = None,
    title: str | None = None,
    body: str | None = None,
    append: str | None = None,
) -> dict[str, Any]:
    """Update a task note under optimistic revision + hash control."""
    if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 1:
        raise ValueError("expected_revision must be a positive integer")
    if status is not None and status not in VALID_STATUSES:
        raise ValueError(f"Invalid task status: {status}")
    if priority is not None and priority not in VALID_PRIORITIES:
        raise ValueError(f"Invalid task priority: {priority}")
    if body is not None and append is not None:
        raise ValueError("Specify either body or append, not both")
    if status is None and priority is None and title is None and body is None and append is None:
        raise ValueError("Nothing to update on task")

    rel_path = _resolve_task_rel_path(vault, task_ref)
    current = note_read(vault, rel_path)
    fm = dict(current["frontmatter"])
    task_id = str(fm.get("id") or Path(rel_path).stem)
    actual_rev = fm.get("revision")
    if isinstance(actual_rev, bool) or not isinstance(actual_rev, int):
        actual_rev = 0
    if actual_rev != expected_revision:
        raise TaskRevisionConflictError(expected_revision, actual_rev, task_id)

    updates: dict[str, Any] = {
        "revision": expected_revision + 1,
        "updated_at": _utc_now(),
    }
    if status is not None:
        updates["status"] = status
    if priority is not None:
        updates["priority"] = priority
    if title is not None:
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("Task title cannot be empty")
        updates["title"] = clean_title

    new_body: str | None = None
    if body is not None:
        new_body = body
    elif append is not None:
        sep = "\n\n" if current["body"].strip() else ""
        new_body = current["body"].rstrip() + sep + append.strip() + "\n"

    try:
        edit_res = note_edit(
            vault,
            rel_path,
            expected_hash=current["sha256"],
            body=new_body,
            frontmatter_updates=updates,
        )
    except NoteConflictError as exc:
        latest = note_read(vault, rel_path)
        latest_rev = latest["frontmatter"].get("revision")
        valid_rev = latest_rev if isinstance(latest_rev, int) and not isinstance(latest_rev, bool) else -1
        raise TaskRevisionConflictError(expected_revision, valid_rev, task_id) from exc

    new_task_status = str(updates.get("status", fm.get("status", "open")))
    new_task_title = str(updates.get("title", fm.get("title", task_id)))
    from .records import log_daily_activity

    daily_status = log_daily_activity(
        vault,
        rel_path=edit_res["path"],
        summary=new_task_title,
        project=str(fm.get("project") or ""),
        action=f"görev ({new_task_status})",
    )
    out: dict[str, Any] = {
        "status": "UPDATED",
        "id": task_id,
        "revision": expected_revision + 1,
        "task_status": new_task_status,
        "path": edit_res["path"],
        "sha256": edit_res["sha256"],
    }
    if daily_status == "skipped":
        out["daily_note"] = "skipped"
    return out


def list_tasks(
    vault: str | Path,
    *,
    project: str | None = None,
    active_only: bool = True,
) -> list[dict[str, Any]]:
    """List task notes from ``Görevler/``."""
    root = validate_vault_root(vault)
    tasks_dir = root / "Görevler"
    if not tasks_dir.is_dir() or not is_safe_vault_file(root, tasks_dir):
        return []
    proj_fold = normalize_turkish(project) if project else ""
    items: list[dict[str, Any]] = []
    for path in sorted(tasks_dir.glob("*.md")):
        if not is_safe_vault_file(root, path):
            continue
        try:
            fm, _ = parse_note(read_note_text(path))
        except OSError:
            continue
        if str(fm.get("type") or "").lower() != "task":
            continue
        if str(fm.get("visibility") or "public").strip().lower() == "private":
            continue
        if str(fm.get("validity") or "valid").strip().lower() == "rejected" or is_untrusted(f"Görevler/{path.name}", fm):
            continue
        status = str(fm.get("status") or "open").lower()
        if active_only and status not in ACTIVE_STATUSES:
            continue
        task_proj = str(fm.get("project") or "")
        if proj_fold and normalize_turkish(task_proj) != proj_fold:
            continue
        items.append(
            {
                "id": str(fm.get("id") or path.stem),
                "title": str(fm.get("title") or path.stem),
                "status": status,
                "revision": fm.get("revision", 1),
                "project": task_proj,
                "priority": str(fm.get("priority") or "normal"),
                "path": f"Görevler/{path.name}",
                "updated_at": str(fm.get("updated_at") or ""),
            }
        )
    return items
