"""Markdown receipts, daily logs, draft learnings, recap, and v2 yakala inbox.

Adapted from avenoxai/avenoxbeyin (MIT License, Copyright (c) 2026 Avenox):
idempotent work-outcome receipts and Gelen/ inbox capture workflow.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any
import unicodedata

from brain_eleven.projects.registry import ProjectRegistry
from brain_eleven.runtime.capture_safety import contains_any_secret, scrub_text
from brain_eleven.runtime.secret_check import contains_secret

from .frontmatter import SOZ_DECISION, SOZ_LABELS, UNTRUSTED_LABEL, is_private, is_untrusted, label_untrusted, note_readings, note_soz, parse_note, read_note_text, relation_links, resolve_trace_id, soz_section_line, validate_description, validate_soz
from .paths import get_default_vault, is_safe_vault_file, state_dir_for_vault, validate_vault_root
from .receipt_hint import PLACEHOLDER, build_hint, looks_lasting
from .search_text import normalize_turkish
from .writer import (
    NoteConflictError,
    NoteExistsError,
    _decision_warning,
    _lock_by_digest,
    _lock_digest,
    note_create,
    note_edit,
    note_read,
    validate_note_content_safe,
)

_SOURCE_RE = re.compile(
    r"(?:https?://(?![/\\]|[A-Za-z]:)[^\s]{1,300}|[0-9a-f]{7,40}|#\d{1,7}|(?![A-Za-z]:)(?![/\\~$.%])[^\s:*?\"<>|]{1,200})"
)
_URL_RE = re.compile(r"^https?://\S+$")
_TEXT_LIMIT = 100_000
_FILE_LIMIT = 50 * 1024 * 1024
_SCAN_BYTES_LIMIT = 1_048_576
_DAILY_LINE_MAX_CHARS = 160


def _local_now() -> datetime:
    return datetime.now().astimezone()


def _slug(text: str, limit: int = 40) -> str:
    folded = normalize_turkish(re.sub(r"https?://(?:www\.)?", "", text or ""))
    cleaned = re.sub(r"[^a-z0-9]+", "-", folded).strip("-")
    return cleaned[:limit].strip("-") or "not"


def _clean_sources(sources: list[str] | None) -> list[str]:
    cleaned: list[str] = []
    for raw in sources or []:
        item = (raw or "").strip()
        if not item:
            continue
        validate_note_content_safe(item)
        if not _URL_RE.match(item):
            item = item.replace("\\", "/")
            parts = [p for p in item.split("/") if p]
            if any(p == ".." for p in parts) or item.startswith(("./", "~", "$", "%")):
                raise ValueError(f"Invalid relative receipt source: {raw}")
        if not _SOURCE_RE.fullmatch(item):
            raise ValueError(
                f"Invalid receipt source (must be relative path, URL, commit hash, or #PR; no absolute paths): {raw}"
            )
        if item not in cleaned:
            cleaned.append(item)
    return cleaned[:12]


def _append_daily_line(vault_root: Path, day_str: str, line: str) -> None:
    rel_daily = f"Günlük/{day_str}.md"
    with _lock_by_digest(vault_root, _lock_digest(f"__daily__/{rel_daily}"), label=f"daily:{rel_daily}", timeout=30.0):
        for _ in range(10):
            try:
                current = note_read(vault_root, rel_daily)
                if line in current["content"]:
                    return
                note_edit(vault_root, rel_daily, expected_hash=current["sha256"], append=line)
                return
            except FileNotFoundError:
                try:
                    fm = {"title": f"Günlük {day_str}", "type": "daily", "date": day_str}
                    note_create(
                        vault_root,
                        rel_daily,
                        f"# Günlük — {day_str}\n\n{line}\n",
                        frontmatter=fm,
                        allow_similar=True,
                        log_daily=False,
                    )
                    return
                except NoteExistsError:
                    continue
            except NoteConflictError:
                continue
    raise RuntimeError(f"Could not append daily line to {rel_daily} due to concurrent edits")


def format_daily_line(
    time_str: str,
    project: str,
    action: str,
    summary: str,
    rel_path: str,
    trace_id: str | None = None,
) -> str:
    """Format a <=160-char daily log entry preserving link and optional trace suffix."""
    proj_label = (project or "").strip() or "Genel"
    link_target = rel_path.replace("\\", "/").removesuffix(".md")
    clean_sum = " ".join((summary or "").split()).strip()
    if contains_secret(clean_sum) or contains_any_secret(clean_sum):
        clean_sum = "[gizli]"
    prefix = f"{action.strip()}: " if (action or "").strip() else ""
    head = f"- {time_str} [{proj_label}] {prefix}"
    trace_part = f" · trace {trace_id}" if (trace_id or "").strip() else ""
    tail = f" ([[{link_target}]]){trace_part}"
    avail = _DAILY_LINE_MAX_CHARS - len(head) - len(tail)
    if len(clean_sum) > avail:
        if avail >= 4:
            clean_sum = clean_sum[: avail - 1].rstrip() + "…"
        elif avail >= 1:
            clean_sum = clean_sum[:avail].rstrip()
        else:
            clean_sum = ""
    return f"{head}{clean_sum}{tail}"


def log_daily_activity(
    vault: str | Path,
    *,
    rel_path: str,
    summary: str,
    project: str = "",
    action: str = "",
    trace_id: str | None = None,
    now: datetime | None = None,
) -> str:
    """Append a fail-open daily line to ``Günlük/YYYY-MM-DD.md``; return 'ok' or 'skipped'."""
    folded = unicodedata.normalize("NFC", rel_path.replace("\\", "/").strip()).casefold()
    if folded.startswith(("günlük/", "arşiv/")):
        return "ok"
    if folded.startswith("sonuçlar/") and (action or "").strip() != "":
        return "ok"
    vault_root = validate_vault_root(vault)
    cur = now if now is not None else _local_now()
    day_str = cur.strftime("%Y-%m-%d")
    time_str = cur.strftime("%H:%M")
    line = format_daily_line(time_str, project, action, summary, rel_path, trace_id=trace_id)
    try:
        # The daily note is open to every agent: a private note's title or path does not go there.
        source = vault_root / rel_path
        if source.is_file() and is_private(parse_note(read_note_text(source))[0].get("visibility")):
            return "ok"
        _append_daily_line(vault_root, day_str, line)
        return "ok"
    except Exception:
        return "skipped"


def write_receipt(
    vault: str | Path,
    summary: str,
    *,
    project: str = "",
    next_step: str | None = None,
    sources: list[str] | None = None,
    client: str = "claude",
    event_id: str | None = None,
    trace_id: str | None = None,
    description: str = "",
) -> dict[str, Any]:
    """Create an idempotent Markdown receipt in ``Sonuçlar/`` and append to ``Günlük/``."""
    vault_root = validate_vault_root(vault)
    clean_summary = " ".join((summary or "").split()).strip()
    if not clean_summary:
        raise ValueError("Receipt summary cannot be empty")
    validate_note_content_safe(clean_summary)

    clean_next = " ".join((next_step or "").split()).strip()
    if clean_next:
        validate_note_content_safe(clean_next)
    clean_event_id = " ".join((event_id or "").split()).strip()
    if clean_event_id:
        validate_note_content_safe(clean_event_id)
    clean_trace_id = resolve_trace_id(trace_id)
    clean_desc = validate_description(description)
    if clean_desc:
        validate_note_content_safe(clean_desc)
    clean_sources = _clean_sources(sources)
    clean_project = (project or "").strip()

    key_blob = (
        json.dumps(["event", clean_event_id], ensure_ascii=False)
        if clean_event_id
        else json.dumps([clean_project, clean_summary, sorted(clean_sources)], ensure_ascii=False, sort_keys=True)
    )
    short_id = hashlib.sha256(key_blob.encode("utf-8")).hexdigest()[:10]

    now_local = _local_now()
    day_str = now_local.strftime("%Y-%m-%d")

    results_dir = vault_root / "Sonuçlar"
    if results_dir.is_dir() and is_safe_vault_file(vault_root, results_dir):
        if clean_event_id:
            for existing in results_dir.glob("[!.]*.md"):  # not a write that was cut off (.b11tmp-*)
                if not is_safe_vault_file(vault_root, existing):
                    continue
                try:
                    ex_fm, _ = parse_note(existing.read_text(encoding="utf-8-sig", errors="replace"))
                except OSError:
                    continue
                if str(ex_fm.get("event_id") or "").strip() == clean_event_id:
                    return {
                        "status": "DUPLICATE",
                        "id": str(ex_fm.get("id") or short_id),
                        "created": False,
                        "path": f"Sonuçlar/{existing.name}",
                        "event_id": clean_event_id,
                    }
        for existing in results_dir.glob(f"*-{short_id}.md"):
            if is_safe_vault_file(vault_root, existing):
                existing_rel = f"Sonuçlar/{existing.name}"
                daily_status = log_daily_activity(
                    vault_root,
                    rel_path=existing_rel,
                    summary=clean_summary,
                    project=clean_project,
                    action="",
                    trace_id=clean_trace_id or None,
                    now=now_local,
                )
                dup_res: dict[str, Any] = {
                    "status": "DUPLICATE",
                    "id": short_id,
                    "created": False,
                    "path": existing_rel,
                }
                if daily_status == "skipped":
                    dup_res["daily_note"] = "skipped"
                return dup_res

    proj_slug = _slug(clean_project or "genel", limit=24)
    rel_path = f"Sonuçlar/{day_str}-{proj_slug}-{short_id}.md"

    fm: dict[str, Any] = {
        "id": short_id,
        "type": "receipt",
        "project": clean_project,
        "client": client,
        "created_at": now_local.isoformat(timespec="seconds"),
        "sources": clean_sources,
    }
    if clean_event_id:
        fm["event_id"] = clean_event_id
    if clean_trace_id:
        fm["trace_id"] = clean_trace_id
    if clean_next:
        fm["next"] = clean_next
    if clean_desc:
        fm["description"] = clean_desc

    body_lines = [f"# İş Sonucu ({clean_project or 'Genel'})", "", clean_summary]
    if clean_next:
        body_lines.extend(["", f"**Sıradaki adım:** {clean_next}"])
    if clean_sources:
        body_lines.extend(["", "**Kaynaklar:** " + ", ".join(clean_sources)])

    try:
        res = note_create(
            vault_root,
            rel_path,
            "\n".join(body_lines) + "\n",
            frontmatter=fm,
            allow_similar=True,
            log_daily=False,
        )
    except NoteExistsError:
        dup: dict[str, Any] = {
            "status": "DUPLICATE",
            "id": short_id,
            "created": False,
            "path": rel_path,
        }
        if clean_event_id:
            dup["event_id"] = clean_event_id
        return dup

    daily_status = log_daily_activity(
        vault_root,
        rel_path=res["path"],
        summary=clean_summary,
        project=clean_project,
        action="",
        trace_id=clean_trace_id or None,
        now=now_local,
    )

    out: dict[str, Any] = {
        "status": "CREATED",
        "id": short_id,
        "created": True,
        "path": res["path"],
        "sha256": res["sha256"],
    }
    if clean_event_id:
        out["event_id"] = clean_event_id
    if clean_trace_id:
        out["trace_id"] = clean_trace_id
    if daily_status == "skipped":
        out["daily_note"] = "skipped"
    # The receipt is already written: a hint must never turn it into a failure, nor touch the default vault's path for nothing.
    if looks_lasting(clean_summary):
        try:
            default = get_default_vault()
            other_vault = not default or Path(default).expanduser().resolve() != vault_root.resolve()
            hint = build_hint(
                clean_summary,
                project=clean_project,
                receipt_path=res["path"],
                vault=vault_root.resolve().as_posix() if other_vault else "",
            )
        except (OSError, ValueError, RuntimeError):
            hint = None
        if hint:
            out["learn_hint"] = hint
    return out


_DOMAIN_FORBIDDEN = frozenset('/\\:*?"<>|')


def _clean_domain(domain: str, vault_root: Path | None = None) -> str:
    """Validate ``domain`` as one safe folder name (Turkish letters allowed)."""
    name = unicodedata.normalize("NFC", (domain or "").strip())
    if not name:
        return ""
    if len(name) > 64:
        raise ValueError(f"Domain folder name too long ({len(name)} > 64 chars)")
    if name.startswith(".") or any(c in _DOMAIN_FORBIDDEN or ord(c) < 32 for c in name):
        raise ValueError(f"Invalid domain folder name: {name!r}")
    bilgi = vault_root / "Bilgi" if vault_root else None
    if bilgi and bilgi.is_dir():
        for entry in bilgi.iterdir():
            # reuse on-disk spelling so the index path matches the disk
            if entry.is_dir() and unicodedata.normalize("NFC", entry.name).casefold() == name.casefold():
                return entry.name
    return name


def _has_learning(current: dict[str, Any], source: str, payload: str, soz: str, project: str) -> bool:
    """Only the first entry has structured provenance. Appended Markdown may quote a whole entry."""
    fm = current["frontmatter"]
    expected = f"# {fm.get('title')}\n\n{payload}".replace("\r\n", "\n").replace("\r", "\n")
    return (
        bool(source.strip())
        and "\n" not in source and "\r" not in source
        and fm.get("type") == "learning"
        and fm.get("source") == source
        and fm.get("project", "") == project
        and fm.get("soz", "") == soz
        and current["body"] == expected
    )


def write_learning(
    vault: str | Path,
    title: str,
    content: str,
    *,
    project: str = "",
    tags: list[str] | None = None,
    source: str = "",
    trace_id: str | None = None,
    allow_similar: bool = False,
    client: str = "",
    author: str = "",
    mined_from: str = "",
    scope: str | None = None,
    log_daily: bool = True,
    domain: str = "",
    review_at: str = "",
    description: str = "",
    yerine: list[str] | str | None = None,
    dayanir: list[str] | str | None = None,
    soz: str = "",
) -> dict[str, Any]:
    """Record an immature learning note under ``Bilgi/Kavramlar/`` (or ``Bilgi/<domain>/``).

    With ``domain`` the note keeps ``type: learning`` (the folder does not decide the index type),
    gets ``date`` / ``review_at`` frontmatter, and ``source`` is required.
    """
    vault_root = validate_vault_root(vault)
    clean_desc = validate_description(description)
    if clean_desc:
        validate_note_content_safe(clean_desc)
    clean_domain = _clean_domain(domain, vault_root)
    clean_soz = validate_soz(soz)
    clean_review = (review_at or "").strip()
    if clean_domain and not (source or "").strip():
        raise ValueError("--source is required when --domain is given")
    if clean_review and not clean_domain:
        raise ValueError("--review-at requires --domain")
    if clean_review:
        try:
            date.fromisoformat(clean_review)
        except ValueError:
            raise ValueError(f"Invalid review_at date (YYYY-MM-DD): {clean_review!r}") from None
    base_dir = f"Bilgi/{clean_domain}" if clean_domain else "Bilgi/Kavramlar"
    clean_title = (title or "").strip()
    clean_content = (content or "").strip()
    if not clean_title or not clean_content or clean_content == PLACEHOLDER:
        raise ValueError("Learning title and content are required")
    validate_note_content_safe(clean_title)
    validate_note_content_safe(clean_content)
    if source:
        validate_note_content_safe(source)
    clean_client = " ".join((client or "").split()).strip()
    if clean_client:
        validate_note_content_safe(clean_client)
    clean_author = " ".join((author or "").split()).strip()
    if clean_author:
        validate_note_content_safe(clean_author)
    clean_mined = " ".join((mined_from or "").split()).strip()
    if clean_mined:
        validate_note_content_safe(clean_mined)
    target_scope = (scope or "shared").strip() or "shared"
    if project and ProjectRegistry(state_dir_for_vault(vault_root) / "project-registry.json").is_client_project(project):
        target_scope = "project"  # a client project's lesson never leaves it
    clean_trace_id = resolve_trace_id(trace_id)

    slug = _slug(clean_title, limit=48)
    title_hash = hashlib.sha256(normalize_turkish(clean_title).encode("utf-8")).hexdigest()[:6]
    rel_path = f"{base_dir}/{slug}.md"
    now_local = _local_now()
    now_iso = now_local.isoformat(timespec="seconds")
    clean_tags = [t.strip() for t in (tags or []) if t and t.strip()]

    decision_suffix = f" ({SOZ_LABELS[SOZ_DECISION]})"
    base_link = ""
    copies = 0

    def next_path() -> str:
        nonlocal copies
        copies += 1
        return f"{base_dir}/{slug}-{title_hash}{f'-{copies}' if copies > 1 else ''}.md"

    for _ in range(8):
        try:
            current = note_read(vault_root, rel_path)
            existing_title = str(current["frontmatter"].get("title") or "")
            if existing_title and normalize_turkish(existing_title) != normalize_turkish(clean_title):
                rel_path = next_path()
                continue
            cur_scope = str(current["frontmatter"].get("scope") or "").strip()
            cur_project = normalize_turkish(str(current["frontmatter"].get("project") or "").strip())
            foreign = cur_project and cur_scope.lower() != "shared" and cur_project != normalize_turkish((project or "").strip())
            # A lesson kept to one project may not be added to a note every project reads.
            widens = bool(project) and target_scope == "project" and (cur_scope.lower() == "shared" or not cur_project)
            # A shared lesson would stay hidden in a kept note, or open that note's older text to every project.
            hides = scope == "shared" == target_scope and bool(cur_project) and cur_scope.lower() != "shared"
            if foreign or widens or hides or str(current["frontmatter"].get("validity") or "").strip().lower() == "rejected":
                rel_path = next_path()  # nobody would find the lesson there, or it would open another project's note
                continue
            if clean_soz == SOZ_DECISION != note_soz(current["frontmatter"]) and not clean_title.endswith(decision_suffix):
                # Inside someone else's note the decision would lose its label and its protection: give it its own.
                base_link = f"[[{rel_path.removesuffix('.md')}]]"
                clean_title += decision_suffix
                slug = _slug(clean_title, limit=48)
                title_hash = hashlib.sha256(normalize_turkish(clean_title).encode("utf-8")).hexdigest()[:6]
                rel_path = f"{base_dir}/{slug}.md"
                copies = 0
                allow_similar = True
                continue
            payload = f"{clean_content}\n"
            if source:
                payload += f"\n- Kaynak: {source}\n"
            soz_line = soz_section_line(note_soz(current["frontmatter"]), clean_soz)
            if soz_line:
                payload += f"\n{soz_line}\n"
            section = f"## Öğrenim ({now_iso[:10]})\n\n{payload}"
            updates: dict[str, Any] = {"updated_at": now_iso}
            if not cur_scope:
                updates["scope"] = target_scope
            if clean_desc:
                updates["description"] = clean_desc
            own_link = f"[[{rel_path.removesuffix('.md')}]]"
            for field, links in (("yerine", relation_links(yerine)), ("dayanir", [*relation_links(dayanir), *relation_links(base_link)])):
                added = [link for link in links if link != own_link]
                if added:
                    updates[field] = list(dict.fromkeys([*relation_links(current["frontmatter"].get(field)), *added]))
            if clean_review:
                updates["review_at"] = clean_review
            if clean_client:
                updates["client"] = clean_client
            if clean_author:
                updates["author"] = clean_author
            if clean_mined:
                updates["mined_from"] = clean_mined
            if clean_trace_id:
                updates["trace_id"] = clean_trace_id
            if clean_tags:
                existing_raw = current["frontmatter"].get("tags")
                if isinstance(existing_raw, list):
                    existing_list = [str(x).strip() for x in existing_raw if str(x).strip()]
                elif isinstance(existing_raw, str) and existing_raw.strip():
                    existing_list = [existing_raw.strip()]
                else:
                    existing_list = []
                updates["tags"] = list(dict.fromkeys([*existing_list, *clean_tags]))
            repeat = _has_learning(current, source, payload, clean_soz, (project or "").strip())
            if repeat:
                section = None
            if repeat and all(current["frontmatter"].get(key) == value for key, value in updates.items() if key != "updated_at"):
                res = {**current, **_decision_warning(vault_root, rel_path, current["frontmatter"])}
            else:
                res = note_edit(
                    vault_root,
                    rel_path,
                    expected_hash=current["sha256"],
                    append=section,
                    frontmatter_updates=updates,
                )
            daily_status = (
                log_daily_activity(
                    vault_root,
                    rel_path=res["path"],
                    summary=clean_title,
                    project=(project or "").strip(),
                    action="ders",
                    trace_id=clean_trace_id,
                    now=now_local,
                )
                if log_daily and not repeat
                else "ok"
            )
            out_upd: dict[str, Any] = {"status": "UPDATED", "path": res["path"], "sha256": res["sha256"]}
            for key in ("soz_warning", "kept_decisions"):
                if res.get(key):
                    out_upd[key] = res[key]
            if clean_trace_id:
                out_upd["trace_id"] = clean_trace_id
            if daily_status == "skipped":
                out_upd["daily_note"] = "skipped"
            return out_upd
        except FileNotFoundError:
            fm: dict[str, Any] = {
                "title": clean_title,
                "type": "learning",
                "status": "draft",
                "maturity": "learning",
                "scope": target_scope,
                "project": (project or "").strip(),
                "tags": clean_tags,
                "updated_at": now_iso,
            }
            if source:
                fm["source"] = source
            if clean_domain:
                fm["date"] = now_iso[:10]
            if clean_review:
                fm["review_at"] = clean_review
            if clean_client:
                fm["client"] = clean_client
            if clean_author:
                fm["author"] = clean_author
            if clean_mined:
                fm["mined_from"] = clean_mined
            if clean_trace_id:
                fm["trace_id"] = clean_trace_id
            if clean_desc:
                fm["description"] = clean_desc
            if clean_soz:
                fm["soz"] = clean_soz
            if relation_links(yerine):
                fm["yerine"] = relation_links(yerine)
            based_on = [*relation_links(dayanir), *relation_links(base_link)]
            if based_on:
                fm["dayanir"] = list(dict.fromkeys(based_on))
            body = f"# {clean_title}\n\n{clean_content}\n"
            if source:
                body += f"\n- Kaynak: {source}\n"
            try:
                res = note_create(
                    vault_root,
                    rel_path,
                    body,
                    frontmatter=fm,
                    allow_similar=allow_similar,
                    log_daily=False,
                )
                if res.get("status") == "SIMILAR_EXISTS":
                    return res
                daily_status = (
                    log_daily_activity(
                        vault_root,
                        rel_path=res["path"],
                        summary=clean_title,
                        project=(project or "").strip(),
                        action="ders",
                        trace_id=clean_trace_id,
                        now=now_local,
                    )
                    if log_daily
                    else "ok"
                )
                out_new: dict[str, Any] = {"status": "CREATED", "path": res["path"], "sha256": res["sha256"]}
                for key in ("similar_to", "soz_warning", "kept_decisions"):
                    if res.get(key):
                        out_new[key] = res[key]
                if clean_trace_id:
                    out_new["trace_id"] = clean_trace_id
                if daily_status == "skipped":
                    out_new["daily_note"] = "skipped"
                return out_new
            except NoteExistsError:
                continue
        except NoteConflictError:
            continue
    raise RuntimeError(f"Could not write learning note {rel_path} due to concurrent edits")


def _parse_iso(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _recap_window(*, days: int | None, since: str | None, until: str | None) -> tuple[datetime | None, datetime]:
    local_tz = _local_now().tzinfo
    today = _local_now().date()
    if since or until:
        if days is not None:
            raise ValueError("--days cannot be combined with --since/--until")
        start: datetime | None = None
        end = datetime.combine(today + timedelta(days=1), time(), local_tz)
        if since:
            parsed = date.fromisoformat(since) if len(since) == 10 else _parse_iso(since)
            if parsed is None:
                raise ValueError("Invalid --since date/timestamp")
            start = datetime.combine(parsed, time(), local_tz) if isinstance(parsed, date) and not isinstance(parsed, datetime) else parsed
        if until:
            parsed = date.fromisoformat(until) if len(until) == 10 else _parse_iso(until)
            if parsed is None:
                raise ValueError("Invalid --until date/timestamp")
            end = datetime.combine(parsed + timedelta(days=1), time(), local_tz) if isinstance(parsed, date) and not isinstance(parsed, datetime) else parsed
        if start is not None and start >= end:
            raise ValueError("The start of the range must be before its end")
        return start, end
    eff_days = 7 if days is None else days
    if eff_days < 1 or eff_days > 366:
        raise ValueError("days must be between 1 and 366")
    end = datetime.combine(today + timedelta(days=1), time(), local_tz)
    return end - timedelta(days=eff_days), end


def vault_recap(
    vault: str | Path,
    *,
    days: int | None = None,
    since: str | None = None,
    until: str | None = None,
    project: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Summarize recent Markdown receipts from ``Sonuçlar/`` without model calls."""
    if limit <= 0:
        return {"status": "OK", "days": days or 7, "count": 0, "receipts": [], "text": "# Son İşler\n\nKayıtlı iş sonucu bulunamadı.\n"}
    vault_root = validate_vault_root(vault)
    start, end = _recap_window(days=days, since=since, until=until)
    proj_fold = normalize_turkish(project) if project else ""

    receipts_dir = vault_root / "Sonuçlar"
    collected: list[tuple[datetime, dict[str, Any]]] = []
    if receipts_dir.is_dir() and is_safe_vault_file(vault_root, receipts_dir):
        for path in receipts_dir.glob("[!.]*.md"):
            if not is_safe_vault_file(vault_root, path):
                continue
            try:
                fm, body = parse_note(read_note_text(path))
            except OSError:
                continue
            created = _parse_iso(str(fm.get("created_at") or ""))
            if created is None or (start is not None and created < start) or created >= end:
                continue
            item_proj = str(fm.get("project") or "")
            if proj_fold and normalize_turkish(item_proj) != proj_fold:
                continue
            summary_lines = [
                ln.strip()
                for ln in scrub_text(body).splitlines()
                if ln.strip() and not ln.startswith("#") and not ln.startswith("**Sıradaki") and not ln.startswith("**Kaynak")
            ]
            collected.append(
                (
                    created,
                    {
                        "path": f"Sonuçlar/{path.name}",
                        "project": item_proj or "Genel",
                        "created_at": str(fm.get("created_at") or ""),
                        "summary": label_untrusted(
                            summary_lines[0] if summary_lines else path.stem, f"Sonuçlar/{path.name}", fm
                        ),
                        "next": scrub_text(str(fm.get("next") or "")),
                    },
                )
            )

    collected.sort(key=lambda pair: (pair[0], pair[1]["path"]), reverse=True)
    items = [entry for _, entry in collected[:limit]]

    start_label = start.astimezone().strftime("%Y-%m-%d") if start is not None else "…"
    end_label = (end - timedelta(seconds=1)).astimezone().strftime("%Y-%m-%d")
    lines = [f"# Son İşler ({start_label} – {end_label})"]
    if not items:
        lines.append("\nKayıtlı iş sonucu bulunamadı.")
    else:
        for item in items:
            nxt = f" → Sıradaki: {item['next']}" if item["next"] else ""
            lines.append(f"- [{item['project']}] {item['summary']}{nxt} (`{item['path']}`)")
    return {"status": "OK", "days": days or 7, "count": len(items), "receipts": items, "text": "\n".join(lines) + "\n"}


def _decode_for_secret_scan(raw_bytes: bytes) -> str:
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in raw_bytes[:512]:
        return raw_bytes.decode("utf-16", errors="ignore")
    return "\n".join(note_readings(raw_bytes))


def _windows_clipboard() -> str:
    import ctypes
    from ctypes import wintypes

    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    if not user32.OpenClipboard(None):
        raise OSError("Clipboard is busy")
    try:
        handle = user32.GetClipboardData(13)  # CF_UNICODETEXT
        if not handle:
            return ""
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            raise OSError("GlobalLock failed")
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def read_clipboard() -> str:
    if os.name == "nt":
        return _windows_clipboard()
    for command in (["pbpaste"], ["wl-paste", "--no-newline"], ["xclip", "-selection", "clipboard", "-o"]):
        if shutil.which(command[0]):
            return subprocess.run(command, capture_output=True, text=True, timeout=5, check=False).stdout
    raise OSError("No clipboard tool found")


def _shortcut_script(vault: Path, python: Path | None = None, root: Path | None = None) -> str:
    py = Path(python or sys.executable)
    if py.name.lower() == "python.exe" and py.with_name("pythonw.exe").is_file():
        py = py.with_name("pythonw.exe")
    work_root = Path(root or Path(__file__).resolve().parents[2])

    def quote(value: Any) -> str:
        return "'" + str(value).replace("'", "''") + "'"

    arguments = f'-m brain_eleven --vault "{vault.resolve()}" yakala pano'
    return "\n".join(
        [
            "$shell = New-Object -ComObject WScript.Shell",
            "$path = Join-Path ([Environment]::GetFolderPath('Programs')) 'Beyne at.lnk'",
            "$link = $shell.CreateShortcut($path)",
            f"$link.TargetPath = {quote(py)}",
            f"$link.Arguments = {quote(arguments)}",
            f"$link.WorkingDirectory = {quote(work_root)}",
            "$link.Hotkey = 'CTRL+ALT+B'",
            "$link.Description = 'Panodaki bağlantıyı ya da metni Brain-Eleven gelen kutusuna at'",
            "$link.Save()",
            "Write-Output $path",
        ]
    )


def _install_shortcut(vault_root: Path) -> dict[str, Any]:
    command = f'{sys.executable} -m brain_eleven --vault "{vault_root}" yakala pano'
    if os.name != "nt":
        return {
            "status": "MANUAL",
            "command": command,
            "note": "Bu komutu masaüstünün kısayol ayarında Ctrl+Alt+B tuşuna bağla.",
        }
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", _shortcut_script(vault_root)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0:
        raise OSError("Shortcut could not be created: " + completed.stderr.strip()[:200])
    return {"status": "INSTALLED", "hotkey": "Ctrl+Alt+B", "shortcut": completed.stdout.strip()}


def vault_yakala(
    vault: str | Path,
    action: str,
    value: str | None = None,
    *,
    note: str | None = None,
    include_all: bool = False,
) -> dict[str, Any]:
    """Inbox workflow adapted to v2 ``Gelen/`` and ``Bilgi/`` folders (no emojis)."""
    vault_root = validate_vault_root(vault)
    if action == "ekle":
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Nothing to capture")
        raw = value.strip()
        try:
            candidate = Path(raw).expanduser()
        except RuntimeError:  # text such as "~200 TL": no such user
            candidate = Path(raw)
        now_local = _local_now()
        copied_target: Path | None = None
        if "\n" not in raw and len(raw) < 1000 and candidate.is_file():
            file_size = candidate.stat().st_size
            if file_size > _FILE_LIMIT:
                raise ValueError("File is larger than 50 MB")
            safe_stem = _slug(candidate.stem, limit=80)
            safe_suffix = re.sub(r"[^a-zA-Z0-9._-]", "", candidate.suffix)[:16]
            if safe_suffix.lower() == ".md" and file_size > _SCAN_BYTES_LIMIT:
                raise ValueError("Markdown attachment exceeds secret-scan limit")
            with candidate.open("rb") as fh:
                raw_bytes = fh.read(_SCAN_BYTES_LIMIT)
            validate_note_content_safe(_decode_for_secret_scan(raw_bytes))
            validate_note_content_safe(candidate.name)

            att_dir = vault_root / "Gelen" / "Ekler"
            att_dir.mkdir(parents=True, exist_ok=True)
            if not is_safe_vault_file(vault_root, att_dir):
                raise ValueError("Unsafe attachment directory inside vault")
            counter = 1
            while True:
                name_suffix = "" if counter == 1 else f"-{counter}"
                target = att_dir / f"{safe_stem}{name_suffix}{safe_suffix}"
                try:
                    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                except FileExistsError:
                    counter += 1
                    continue
                try:
                    with os.fdopen(fd, "wb") as dst, candidate.open("rb") as src:
                        shutil.copyfileobj(src, dst)
                except Exception:
                    target.unlink(missing_ok=True)
                    raise
                break
            copied_target = target
            kind = "dosya"
            source_label = target.name
            body = f"![[{target.name}]]\n"
        else:
            if len(raw) > _TEXT_LIMIT:
                raise ValueError("Text is longer than 100,000 characters")
            validate_note_content_safe(raw)
            kind = "baglanti" if _URL_RE.match(raw) else "metin"
            source_label = raw if kind == "baglanti" else raw.splitlines()[0]
            body = raw + "\n"

        stem = f"{now_local.strftime('%Y-%m-%d-%H%M%S')}-{_slug(source_label)}"
        fm = {
            "type": "inbox",
            "kind": kind,
            "source": source_label.replace("\n", " ")[:300],
            "captured_at": now_local.isoformat(timespec="seconds"),
            "status": "bekliyor",
            "trust": "untrusted",
        }
        try:
            for counter in range(1, 50):
                suffix = "" if counter == 1 else f"-{counter}"
                rel_path = f"Gelen/{stem}{suffix}.md"
                try:
                    res = note_create(vault_root, rel_path, body, frontmatter=fm, allow_similar=True, log_daily=False)
                    return {"status": "CAPTURED", "item": Path(res["path"]).name, "path": res["path"]}
                except NoteExistsError:
                    continue
            raise RuntimeError("Could not allocate unique inbox filename")
        except Exception:
            if copied_target is not None:
                copied_target.unlink(missing_ok=True)
            raise

    if action == "liste":
        inbox_dir = vault_root / "Gelen"
        items: list[dict[str, Any]] = []
        if inbox_dir.is_dir() and is_safe_vault_file(vault_root, inbox_dir):
            for path in sorted(inbox_dir.glob("[!.]*.md")):
                if not is_safe_vault_file(vault_root, path):
                    continue
                try:
                    fm, _ = parse_note(read_note_text(path))
                except OSError:
                    continue
                status = str(fm.get("status") or "bekliyor")
                if not include_all and status != "bekliyor":
                    continue
                items.append(
                    {
                        "item": path.name,
                        "kind": fm.get("kind"),
                        "source": fm.get("source"),
                        "captured_at": fm.get("captured_at"),
                        "status": status,
                        **({"trust": UNTRUSTED_LABEL} if is_untrusted(f"Gelen/{path.name}", fm) else {}),
                    }
                )
        return {"status": "OK", "items": items, "count": len(items)}

    if action == "bitti":
        item_name = (value or "").strip()
        if not item_name or "/" in item_name or "\\" in item_name:
            raise ValueError("Provide the inbox item filename in Gelen/")
        rel_path = f"Gelen/{item_name}"
        current = note_read(vault_root, rel_path)
        updates: dict[str, Any] = {
            "status": "işlendi",
            "processed_at": _local_now().isoformat(timespec="seconds"),
        }
        if note:
            validate_note_content_safe(note)
            clean_target = re.sub(r"\.md$", "", note.strip(), flags=re.IGNORECASE)
            updates["note"] = f"[[{clean_target}]]"
        note_edit(vault_root, rel_path, expected_hash=current["sha256"], frontmatter_updates=updates)
        return {"status": "DONE", "item": item_name, "path": rel_path}

    if action == "pano":
        try:
            res = vault_yakala(vault_root, "ekle", read_clipboard())
        except Exception as exc:
            log_path = state_dir_for_vault(vault_root) / "last-yakala.json"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(json.dumps({"status": "FAILED", "error": type(exc).__name__}), encoding="utf-8")
            raise
        log_path = state_dir_for_vault(vault_root) / "last-yakala.json"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(json.dumps({"status": "CAPTURED", "item": res["item"]}), encoding="utf-8")
        return res

    if action == "kur":
        return _install_shortcut(vault_root)

    raise ValueError(f"Unsupported yakala action: {action}")


def stale_notes(
    vault: str | Path,
    *,
    domain: str = "",
    today: str = "",
    project: str = "",
) -> dict[str, Any]:
    """Read-only: list notes under Bilgi/ (or Bilgi/<domain>/) whose ``review_at`` is before today."""
    vault_root = validate_vault_root(vault)
    clean_domain = _clean_domain(domain, vault_root)
    try:
        today_d = date.fromisoformat(today.strip()) if (today or "").strip() else _local_now().date()
    except ValueError:
        raise ValueError(f"Invalid today date (YYYY-MM-DD): {today!r}") from None
    base = vault_root / "Bilgi" / clean_domain if clean_domain else vault_root / "Bilgi"
    items: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    if base.is_dir() and is_safe_vault_file(vault_root, base):
        for f in sorted(base.rglob("[!.]*.md")):
            if not f.is_file() or not is_safe_vault_file(vault_root, f):
                continue
            try:
                fm, _ = parse_note(f.read_text(encoding="utf-8-sig", errors="replace"))
            except OSError:
                continue
            raw = fm.get("review_at")
            if not raw:
                continue
            try:
                due = date.fromisoformat(str(raw).strip()[:10])
            except ValueError:
                skipped.append({"rel_path": f.relative_to(vault_root).as_posix(), "reason": f"invalid review_at: {raw!r}"})
                continue
            if due >= today_d:
                continue
            if project and str(fm.get("project") or "").strip() != project.strip():
                continue
            items.append(
                {
                    "rel_path": f.relative_to(vault_root).as_posix(),
                    "title": str(fm.get("title") or f.stem),
                    "review_at": due.isoformat(),
                    "source": str(fm.get("source") or ""),
                    "date": str(fm.get("date") or ""),
                }
            )
    items.sort(key=lambda i: (i["review_at"], i["rel_path"]))
    return {"status": "OK", "today": today_d.isoformat(), "count": len(items), "items": items, "skipped": skipped}
