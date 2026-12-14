"""B2 standard usage counter: out-of-vault JSONL of standard card injections, reads and trials.

Events are appended to ``state_dir_for_vault(vault)/standard_usage.jsonl``. Writing is fail-open:
any error is swallowed so hooks and CLI commands never break because of the counter.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from typing import Any
import unicodedata

from brain_eleven.runtime.capture_safety import contains_any_secret
from brain_eleven.runtime.secret_check import contains_secret
from brain_eleven.runtime.path_safety import replace_with_retry

from .paths import state_dir_for_vault

USAGE_FILE_NAME = "standard_usage.jsonl"
USAGE_EVENTS = ("injected", "read", "rule_loaded", "recorded")
USAGE_SOURCES = ("hook", "cli", "mcp", "orchestra")
MAX_USAGE_LINES = 5000
_ROTATE_CHECK_BYTES = 256 * 1024
_FIELD_MAX = 160
_CARD_RE = re.compile(r"^bilgi/standartlar/([^/]+)/kart\.md$")
_RULE_FILE_RE = re.compile(r"^brain-(.+)\.md$", re.IGNORECASE)

_EVENT_LABELS = {
    "injected": "enjeksiyon",
    "read": "okuma",
    "rule_loaded": "kural yüklemesi",
    "recorded": "deneme",
}


def usage_path(vault: str | Path) -> Path:
    return state_dir_for_vault(vault) / USAGE_FILE_NAME


def usage_source(default: str) -> str:
    """Return ``orchestra`` when running under 11 Orchestration, else *default*."""
    if os.environ.get("BRAIN_ELEVEN_MODE", "").strip().lower() == "orchestra":
        return "orchestra"
    return default


def standard_slug_from_rel(rel_path: str | None) -> str | None:
    """Return the standard slug when *rel_path* is ``Bilgi/Standartlar/<slug>/Kart.md``."""
    if not rel_path:
        return None
    norm = unicodedata.normalize("NFC", str(rel_path).replace("\\", "/")).strip().lstrip("./")
    m = _CARD_RE.match(norm.casefold())
    if not m:
        return None
    # Keep the slug's original casing from the path.
    return norm.split("/")[2]


def rule_file_slug(file_path: str | None) -> str | None:
    """Return the slug of a ``brain-<slug>.md`` rule file produced by ``standard-rules``."""
    if not file_path:
        return None
    m = _RULE_FILE_RE.match(Path(str(file_path).replace("\\", "/")).name)
    return m.group(1) if m else None


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())[:_FIELD_MAX]
    if not text or contains_secret(text) or contains_any_secret(text):
        return None
    return text


def _rotate_if_needed(path: Path) -> None:
    try:
        if path.stat().st_size < _ROTATE_CHECK_BYTES:
            return
    except OSError:
        return
    from brain_eleven.infrastructure.locking import file_lock

    with file_lock(path.with_name(path.name + ".rotate"), timeout=0.5):
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        if len(lines) <= MAX_USAGE_LINES:
            return
        keep = lines[len(lines) // 2 :]
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text("\n".join(keep) + "\n", encoding="utf-8")
        replace_with_retry(tmp, path, timeout=0.5)


def record_usage(
    vault: str | Path,
    event: str,
    slug: str | None,
    *,
    source: str,
    project: str | None = None,
    session_id: str | None = None,
    client: str | None = None,
    **extra: Any,
) -> bool:
    """Append one usage event; never raises. Returns True when the line was written."""
    try:
        if event not in USAGE_EVENTS or source not in USAGE_SOURCES:
            return False
        clean_slug = _clean(slug)
        if not clean_slug:
            return False
        row: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "event": event,
            "slug": clean_slug,
            "project": _clean(project),
            "session_id": _clean(session_id),
            "client": _clean(client),
            "source": source,
        }
        for key, val in extra.items():
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                row[key] = val
            else:
                cleaned = _clean(val)
                if cleaned is not None:
                    row[key] = cleaned
        path = usage_path(vault)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, ensure_ascii=False) + "\n"
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
        try:
            _rotate_if_needed(path)
        except Exception:
            pass
        return True
    except Exception:
        return False


def read_usage(vault: str | Path) -> list[dict[str, Any]]:
    path = usage_path(vault)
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


def usage_summary(vault: str | Path, *, days: int = 7, now: datetime | None = None) -> dict[str, Any]:
    """Summarize the last *days* of usage per slug; ``orchestra`` events are counted separately."""
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    per_slug: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            **{e: 0 for e in USAGE_EVENTS},
            "orchestra": {e: 0 for e in USAGE_EVENTS},
            "clients": {},
            "client_events": {},
        }
    )
    total = 0
    for row in read_usage(vault):
        try:
            ts = datetime.fromisoformat(str(row.get("ts")))
        except ValueError:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if ts < cutoff:
            continue
        event = row.get("event")
        slug = row.get("slug")
        if event not in USAGE_EVENTS or not slug:
            continue
        total += 1
        entry = per_slug[str(slug)]
        if row.get("source") == "orchestra":
            entry["orchestra"][event] += 1
        else:
            entry[event] += 1
            client = row.get("client")
            if client:
                entry["clients"][client] = entry["clients"].get(client, 0) + 1
                # B12: per-client event split so e.g. `client: codex` injections are visible on their own.
                per_client = entry["client_events"].setdefault(str(client), {e: 0 for e in USAGE_EVENTS})
                per_client[event] += 1
    standards = {slug: per_slug[slug] for slug in sorted(per_slug)}
    lines = [format_usage_line(slug, data) for slug, data in standards.items()]
    return {"days": days, "events_total": total, "standards": standards, "lines": lines}


def format_usage_line(slug: str, data: dict[str, Any]) -> str:
    parts = [f"{data.get(e, 0)} {_EVENT_LABELS[e]}" for e in USAGE_EVENTS]
    line = f"{slug}: " + ", ".join(parts)
    orch = data.get("orchestra") or {}
    orch_parts = [f"{orch[e]} {_EVENT_LABELS[e]}" for e in USAGE_EVENTS if orch.get(e)]
    if orch_parts:
        line += f" (orchestra: {', '.join(orch_parts)})"
    codex = (data.get("client_events") or {}).get("codex") or {}
    codex_parts = [f"{codex[e]} {_EVENT_LABELS[e]}" for e in USAGE_EVENTS if codex.get(e)]
    if codex_parts:
        line += f" (codex: {', '.join(codex_parts)})"
    return line
