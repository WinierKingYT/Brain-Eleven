"""One line per hook run, so a weekly report can show how often hooks speak and what they cost.

Rows go to ``state_dir_for_vault(vault)/hook_events.jsonl`` (outside the vault). A row holds only counts:
event, client, status, latency, injected characters / estimated tokens, how many notes and whether a standard
essence was in the output. No prompt text, no note paths. Writing is fail-open and past
``_ROTATE_CHECK_BYTES`` the file keeps only its newest ``_ROTATE_KEEP_BYTES`` (whole lines).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain_eleven.runtime.path_safety import replace_with_retry

from .paths import state_dir_for_vault

EVENTS_FILE_NAME = "hook_events.jsonl"
_ROTATE_CHECK_BYTES = 750_000
_ROTATE_KEEP_BYTES = 450_000
CONTEXT_EVENTS = ("SessionStart", "SubagentStart", "UserPromptSubmit")
_NOTE_HEADER_RE = re.compile(r"^###\s+\[\[", re.MULTILINE)


def events_path(vault: str | Path) -> Path:
    return state_dir_for_vault(vault) / EVENTS_FILE_NAME


def _context_text(result: dict[str, Any]) -> str:
    spec = result.get("hookSpecificOutput") if isinstance(result, dict) else None
    if isinstance(spec, dict):
        return str(spec.get("additionalContext") or "")
    return ""


def rotate_jsonl_tail(path: Path, *, check_bytes: int, keep_bytes: int) -> bool:
    """Past ``check_bytes``, keep only the newest ``keep_bytes`` of a JSONL log (whole lines). True if rotated.

    B30: decided on size alone. The old check counted lines, so it read the whole file on every append while the
    file sat between its byte threshold and its line limit; now only the rotation itself reads it.
    """
    try:
        if path.stat().st_size < check_bytes:
            return False
    except OSError:
        return False
    from brain_eleven.infrastructure.locking import file_lock

    with file_lock(path.with_name(path.name + ".rotate"), timeout=0.5):
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            if size < check_bytes:
                return False
            fh.seek(max(0, size - keep_bytes))
            tail = fh.read()
        if size > keep_bytes:
            cut = tail.find(b"\n")
            tail = tail[cut + 1 :] if cut >= 0 else b""
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(tail)
        replace_with_retry(tmp, path, timeout=0.5)
        return True


def _rotate_if_needed(path: Path) -> None:
    rotate_jsonl_tail(path, check_bytes=_ROTATE_CHECK_BYTES, keep_bytes=_ROTATE_KEEP_BYTES)


def record_hook_event(
    vault: str | Path,
    *,
    client: str,
    event: str,
    status: str,
    latency_ms: float,
    result: dict[str, Any] | None,
    now: datetime | None = None,
) -> bool:
    """Append one row; never raises. Returns True when the line was written."""
    try:
        text = _context_text(result or {})
        row: dict[str, Any] = {
            "ts": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
            "client": str(client or "claude")[:20],
            "event": str(event)[:40],
            "status": str(status)[:20],
            "latency_ms": round(float(latency_ms), 2),
        }
        if event in CONTEXT_EVENTS:
            row["chars"] = len(text)
            row["tokens"] = (len(text) + 2) // 3 if text else 0  # conservative ~3 chars per token
            row["notes"] = len(_NOTE_HEADER_RE.findall(text))
            row["standard"] = "## Standart Özü" in text
        path = events_path(vault)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        try:
            _rotate_if_needed(path)
        except Exception:
            pass
        return True
    except Exception:
        return False


def record_note_usage(
    vault: str | Path, *, client: str, given: int, read: int, cited: int, now: datetime | None = None
) -> bool:
    """B33: one ``NoteUsage`` row of counts (no paths); never raises."""
    try:
        row = {
            "ts": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
            "client": str(client or "claude")[:20],
            "event": "NoteUsage",
            "given": int(given),
            "read": int(read),
            "cited": int(cited),
        }
        path = events_path(vault)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        try:
            _rotate_if_needed(path)
        except Exception:
            pass
        return True
    except Exception:
        return False


def read_hook_events(vault: str | Path) -> list[dict[str, Any]]:
    path = events_path(vault)
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                rows.append(obj)
    except OSError:
        return []
    return rows
