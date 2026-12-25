"""Verbatim monthly archival for Companion/Last-Session.md and Companion/Threads.md.

Adapted from avenoxai/avenoxbeyin (MIT License, Copyright (c) 2026 Avenox):
when companion handoff files grow beyond the character budget, oldest sections
move verbatim into monthly Arşiv/ files without summarization. Threads.md is not
a handoff file: only closed topics leave it, however large it is.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
import re
from typing import Any, Callable

from .frontmatter import SOZ_LABELS, note_soz, soz_section_line
from .paths import is_safe_vault_file, validate_vault_root
from .search_text import normalize_turkish
from .writer import (
    NoteConflictError,
    NoteExistsError,
    NoteNotFoundError,
    VaultSafetyError,
    note_create,
    note_edit,
    note_read,
    validate_note_content_safe,
)

COMPACT_TARGETS: tuple[tuple[str, str], ...] = (
    ("Companion/Last-Session.md", "Last-Session"),
    ("Companion/Threads.md", "Threads"),
)
_YM_RE = re.compile(r"\b(20\d{2}-\d{2})\b")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")

STALE_TOPIC_DAYS = 14
_DAY_RE = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")
_HEADING_RE = re.compile(r"^(#{1,3})[ \t]+(.*)$")
_LIST_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_BOX_RE = re.compile(r"^[\s>]*(?:[-*+]|\d+[.)])\s+\[(.)\](?:\s|$)")
_LABEL_RE = re.compile(r"^\s*(?:(?:[-*+]|\d+[.)])\s+(?:\[.\]\s+)?)?\*\*([^*:]+?)\s*(?::\s*\*\*|\*\*\s*:)\s*(.*)$")
_STATUS_RE = re.compile(r"\*\*\s*Durum\s*(?::\s*\*\*|\*\*\s*:)\s*(.*)$", re.IGNORECASE)
# The word must stand alone: "iptal edilmedi" or "kapandı mı" does not close a topic.
_CLOSED_VALUE_RE = re.compile(r"(?:kapandi|bitti|iptal)\s*(?:$|[.(:;\u00b7\u2014\u2013-]|,?\s*\d)")
_SOZ_LINE_RE = re.compile(r"^(\s*)(?:[-*+]\s+)?(?:\*\*)?s[oö]z(?:\*\*)?\s*:\s*(?:\*\*)?\s*(.+?)\s*$", re.IGNORECASE)
# Not part of a list item although it follows one without a blank line.
_ITEM_END_RE = re.compile(r"^(?:#|\*\*|<!--|---)")
_CARRIED_SUFFIX_RE = re.compile(r" \((?:20\d{2}-\d{2}-\d{2}, )?\[\[Arşiv/[^\]]*\|arşiv\]\]\)$")
_THREADS_ARCHIVE_RE = re.compile(r"^(?:(.+)-)?Threads-20\d{2}-\d{2}(?:-gizli)?$")
_CLOSED_HEADING = "## Kapananlar"


def _fence_flags(lines: list[str]) -> tuple[list[bool], str]:
    """``(line is in a code fence, marker of a fence left open at the end or "")`` per CommonMark."""
    flags: list[bool] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    for line in lines:
        flags.append(in_fence)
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
                flags[-1] = True
    return flags, fence_char * fence_len if in_fence else ""


def _split_sections(body: str | None) -> tuple[str, list[str]]:
    """Split Markdown *body* into ``(preamble, sections)`` ignoring CommonMark code fences."""
    clean = (body or "").replace("\r\n", "\n")
    if not clean:
        return "", []
    lines = clean.splitlines()
    flags, _ = _fence_flags(lines)
    h2_indices: list[int] = []
    h3_indices: list[int] = []

    for idx, line in enumerate(lines):
        if flags[idx]:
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


def _unfenced(text: str) -> list[str]:
    lines = text.splitlines()
    return [ln for ln, fenced in zip(lines, _fence_flags(lines)[0]) if not fenced]


def _line_key(line: str) -> str:
    """What a heading or list line says, without its marker, checkbox and our own archive link."""
    text = re.sub(r"^\s*(?:#{1,6}\s+|(?:[-*+]|\d+[.)])\s+(?:\[.\]\s+)?)?", "", line)
    return " ".join(_CARRIED_SUFFIX_RE.sub("", text.rstrip()).split())


def _keys(text: str) -> set[str]:
    return {_line_key(ln) for ln in _unfenced(text)} - {""}


def _is_closed_heading(text: str) -> bool:
    return " ".join(re.findall(r"[a-z]+", normalize_turkish(text))) == "kapananlar"


def _last_status(lines: list[str]) -> bool | None:
    """True when the last ``**Durum:**`` says closed, False when it says anything else, None without one."""
    status = None
    for line in lines:
        match = _STATUS_RE.search(line)
        if match:
            status = bool(_CLOSED_VALUE_RE.match(normalize_turkish(match.group(1)).strip(" *_`")))
    return status


def _has_open_box(lines: list[str]) -> bool:
    return any(m.group(1) not in "xX" for m in map(_BOX_RE.match, lines) if m)


def _item_state(text: str) -> bool | None:
    """List item: False = open (an unticked box anywhere in it), True = closed, None = it does not say."""
    lines = _unfenced(text)
    if _has_open_box(lines):
        return False
    status = _last_status(lines)
    return status if status is not None else (True if _BOX_RE.match(lines[0]) else None)


def _list_items(lines: list[str], flags: list[bool], start: int, end: int) -> list[tuple[int, int]]:
    """Top-level list items with their continuation lines, as line ranges."""
    items: list[tuple[int, int]] = []
    indent = -1  # of the item being read; -1 = none
    for k in range(start, end):
        line = lines[k]
        if not flags[k] and not line.strip():
            continue
        width = len(line) - len(line.lstrip())
        if not flags[k] and _LIST_RE.match(line) and (indent < 0 or width <= indent):
            status_line = _STATUS_RE.match(_LIST_RE.sub("", line))  # "- **Durum:** ..." speaks for the section
            indent = -1 if status_line else width
            if not status_line:
                items.append((k, k + 1))
        elif indent >= 0:
            if flags[k]:
                inside = width > indent or flags[k - 1]
            else:
                inside = width > indent or bool(lines[k - 1].strip() and not _ITEM_END_RE.match(line))
            if inside:
                items[-1] = (items[-1][0], k + 1)
            else:
                indent = -1
    return items


def _scan_threads(body: str) -> tuple[list[tuple[int, int, str]], list[str], list[str]]:
    """Read a Threads.md body: ``(closed, open topics, open blocks)``.

    *closed* holds ``(first line, end line, heading to archive it under)``. *open topics* has one text per open
    topic (its heading line first, so its date is found). *open blocks* are the same topics as whole texts to put back.
    """
    lines = body.splitlines()
    flags, _ = _fence_flags(lines)
    segs: list[dict[str, Any]] = [{"level": 0, "start": 0, "head": ""}]
    for k, line in enumerate(lines):
        match = None if flags[k] else _HEADING_RE.match(line)
        if match:
            segs.append({"level": len(match.group(1)), "start": k, "head": match.group(2)})
    parent: dict[str, Any] | None = None
    for pos, seg in enumerate(segs):
        start, end = seg["start"], segs[pos + 1]["start"] if pos + 1 < len(segs) else len(lines)
        seg["end"], seg["children"], seg["parent"] = end, [], None
        seg["content"] = start + (1 if seg["level"] else 0)
        if seg["level"] == 3 and parent is not None:
            seg["parent"] = parent
            parent["children"].append(seg)
        elif seg["level"] < 3:
            parent = seg if seg["level"] == 2 else None
        seg["items"] = [
            (a, b, _item_state("\n".join(lines[a:b]))) for a, b in _list_items(lines, flags, seg["content"], end)
        ]
        seg["blocked"] = any(state is False for _, _, state in seg["items"]) or _has_open_box(
            [ln for ln, fenced in zip(lines[start:end], flags[start:end]) if not fenced]
        )
        in_items = {k for a, b, _ in seg["items"] for k in range(a, b)}
        own = [lines[k] for k in range(seg["content"], end) if not flags[k] and k not in in_items]
        seg["own"] = _last_status(own) if seg["level"] >= 2 else None
        seg["kap"] = seg["level"] >= 2 and _is_closed_heading(seg["head"])

    closed: list[tuple[int, int, str]] = []
    topics: list[str] = []
    blocks: list[str] = []

    def text(a: int, b: int) -> str:
        return "\n".join(lines[a:b]).strip("\n")

    def close(a: int, b: int, heading: str) -> None:
        while a < b and not lines[a].strip():
            a += 1
        while b > a and not lines[b - 1].strip():
            b -= 1
        if a < b:
            closed.append((a, b, heading))

    done: set[int] = set()
    for seg in segs:
        if seg["start"] in done and seg["level"]:
            continue
        head = lines[seg["start"]] if seg["level"] else ""
        up = seg["parent"]
        kids = seg["children"]
        if seg["kap"] or seg["level"] < 2:
            # A container: every item is its own topic.
            at = seg["content"]
            for a, b, state in seg["items"]:
                if seg["kap"] and not seg["blocked"]:
                    close(at, a, head)
                at = b
                if state or (state is None and seg["kap"]):
                    close(a, b, head or _CLOSED_HEADING)
                else:
                    topics.append(f"{head}\n{text(a, b)}" if seg["kap"] else text(a, b))
                    blocks.append(text(a, b))
            if seg["kap"] and not seg["blocked"]:
                close(at, seg["end"], head)
            continue
        is_closed = seg["own"] is True and not seg["blocked"]
        if is_closed and all(kid["own"] is not False and not kid["blocked"] for kid in kids):
            close(seg["start"], kids[-1]["end"] if kids else seg["end"], "")
            done.update(kid["start"] for kid in kids)
            continue
        if up is not None and up["kap"] and seg["own"] is None and not seg["blocked"]:
            close(seg["start"], seg["end"], lines[up["start"]])
            continue
        if seg["own"] is None:
            for a, b, state in seg["items"]:
                if state:
                    close(a, b, head)
        if seg["blocked"]:
            topics.extend([f"{head}\n{text(a, b)}" for a, b, state in seg["items"] if state is False] or [head])
        elif not kids:
            topics.append(text(seg["start"], seg["end"]))
        has_text = any(ln.strip() for ln in lines[seg["content"] : seg["end"]])
        if up is None or not up.get("whole"):
            if has_text or not kids:
                seg["whole"] = True  # its subsections come back with it
                blocks.append(text(seg["start"], kids[-1]["end"] if kids else seg["end"]))
    return closed, topics, blocks


def closed_topic_count(body: str) -> int:
    return len(_scan_threads(body)[0])


def open_topic_counts(body: str, file_day: date) -> tuple[int, int]:
    """``(open topics, those not updated for STALE_TOPIC_DAYS)``; a topic without a date counts from *file_day*."""
    today = date.today()
    topics = _scan_threads(body)[1]
    stale = 0
    for topic in topics:
        days = []
        for raw in _DAY_RE.findall(topic):
            try:
                day = date.fromisoformat(raw)
            except ValueError:
                continue
            if day <= today:
                days.append(day)
        stale += (today - max(days, default=file_day)).days >= STALE_TOPIC_DAYS
    return len(topics), stale


def _labelled(card: str, label: str) -> list[str]:
    """Texts of the card's ``**<label>:**`` lines; a bare label takes the list under it."""
    out: list[str] = []
    mode = ""  # "bare": label without text yet, "text": after its text, "list": in the list under a bare label
    lines = card.splitlines()
    flags, _ = _fence_flags(lines)
    for line, fenced in zip(lines, flags):
        match = None if fenced else _LABEL_RE.match(line)
        if match:
            mode = ""
            if normalize_turkish(match.group(1)).strip() == label:
                mode = "text" if match.group(2).strip() else "bare"
                if mode == "text":
                    out.append(match.group(2).strip())
        elif fenced or line.startswith("#") or _SOZ_LINE_RE.match(line):
            mode = ""
        elif not line.strip():
            mode = mode if mode == "bare" else ""
        elif _LIST_RE.match(line):
            mode = "list" if mode in ("bare", "list") else ""
            if mode:
                out.append(re.sub(r"^\[.\]\s+", "", _LIST_RE.sub("", line)).strip())
        elif mode == "bare":
            out.append(line.strip())
            mode = "text"
        elif mode:
            out[-1] += " " + line.strip()
    return [t for t in out if normalize_turkish(t).strip(" .-\u2014\u2013") not in ("", "yok")]


def _card_soz(card: str, frontmatter: dict[str, Any]) -> str:
    """The card's own ``soz`` line, else the note's. Several lines or an indented one name no single owner: empty."""
    found = [m for m in map(_SOZ_LINE_RE.match, _unfenced(card)) if m]
    if not found:
        return note_soz(frontmatter)
    value = found[0].group(2).strip(" *_`.").lower()
    if len(found) > 1 or found[0].group(1):
        return ""
    return next((key for key, name in SOZ_LABELS.items() if value in (key, name.lower())), "")


def _is_private(frontmatter: dict[str, Any]) -> bool:
    return str(frontmatter.get("visibility") or "").strip().lower() == "private"


def _append_note(
    vault_root: Path,
    rel: str,
    frontmatter: dict[str, Any],
    build: Callable[[str, dict[str, Any]], str],
    *,
    private: bool = False,
) -> tuple[str, bool]:
    """Append what *build(body, frontmatter)* returns to *rel*, creating the note if needed; ``(path, wrote)``.

    Text from a private note never goes into a public one: it gets a private ``-gizli`` note beside it.
    """
    for _ in range(5):
        try:
            current = note_read(vault_root, rel)
        except NoteNotFoundError:
            current = None
        if private and not rel.endswith("-gizli.md") and (current is None or not _is_private(current["frontmatter"])):
            rel = rel.removesuffix(".md") + "-gizli.md"
            continue
        try:
            if current is None:
                fm = {**frontmatter, "visibility": "private"} if private else frontmatter
                body = f"# {fm['title'] if fm['type'] != 'archive' else Path(rel).stem}\n"
                added = build(body, fm)
                if added:
                    note_create(vault_root, rel, f"{body}\n{added}\n", frontmatter=fm, allow_similar=True, log_daily=False)
                return rel, bool(added)
            body = current["body"].replace("\r\n", "\n").rstrip()
            added = build(body, current["frontmatter"])
            if not added:
                return rel, False
            lines = body.splitlines()
            marker = _fence_flags(lines)[1]
            if marker:
                body += "\n" + marker  # an unclosed code block would swallow the new lines
            tight = lines and not marker and _LIST_RE.match(lines[-1]) and _LIST_RE.match(added)
            note_edit(
                vault_root,
                rel,
                expected_hash=current["sha256"],
                body=body + ("\n" if tight else "\n\n") + added + "\n",
                frontmatter_updates={"visibility": "private"} if private else None,
            )
            return rel, True
        except (NoteExistsError, NoteConflictError):
            continue
    raise RuntimeError(f"Could not write {rel} due to concurrent edits")


def _in_archive(body: str, text: str, heading: str) -> bool:
    """Whether *body* already holds exactly *text* as a whole section, or as an item under *heading*."""
    lines = [ln.rstrip() for ln in body.splitlines()]
    flags, _ = _fence_flags(lines)
    block = [ln.rstrip() for ln in text.splitlines()]
    above = ""
    for k, line in enumerate(lines):
        if flags[k]:
            continue
        if lines[k : k + len(block)] == block and heading.rstrip() in ("", above):
            rest = next((ln for ln in lines[k + len(block) :] if ln), "#")
            if rest.startswith("#") or (heading and _LIST_RE.match(rest) and rest[0] not in " \t"):
                return True
        if _HEADING_RE.match(line):
            above = line
    return False


def _archive(
    vault_root: Path, archive_rel: str, source_rel: str, ym: str, chunks: list[tuple[str, str]], *, private: bool
) -> str:
    """Append verbatim ``(heading, text)`` chunks that *archive_rel* does not hold yet; the path written."""

    def build(body: str, _fm: dict[str, Any]) -> str:
        added = ""
        last = ""
        for heading, text in chunks:
            if _in_archive(f"{body}\n\n{added}", text, heading):
                continue
            if heading and heading != last:
                added += f"{heading}\n\n"
            last = heading
            added += f"{text}\n\n"
        return added.rstrip()

    fm = {"title": f"Arşiv {Path(archive_rel).stem}", "type": "archive", "source": source_rel, "month": ym}
    return _append_note(vault_root, archive_rel, fm, build, private=private)[0]


def _sibling_frontmatter(rel: str, title: str, note_type: str) -> dict[str, Any]:
    parts = rel.split("/")
    project = parts[1] if parts[0] == "Projeler" and len(parts) == 3 else ""
    fm = {"title": f"{project} — {title}" if project else title, "type": note_type, "visibility": "public"}
    return {**fm, "project": project} if project else fm


def _append_to_threads(vault_root: Path, rel: str, build: Callable[[set[str], dict[str, Any]], str], *, private: bool) -> bool:
    """Append open topics, never under a closed heading, where they would count as closed again."""

    def guarded(body: str, fm: dict[str, Any]) -> str:
        added = build(_keys(body), fm)
        if added and not added.startswith("#"):
            lines = body.splitlines()
            heads = [ln for ln in _unfenced(body) if _HEADING_RE.match(ln)]
            ends_closed = any(
                b >= len(lines) and (_HEADING_RE.match(lines[a]) or (heading in heads and _is_closed_heading(heading)))
                for a, b, heading in _scan_threads(body)[0]
            )
            if ends_closed or _is_closed_heading("".join(heads[-1:])):
                added = f"## Açık kalanlar\n\n{added}"
        return added

    fm = _sibling_frontmatter(rel, "Açık Konular", "threads")
    return _append_note(vault_root, rel, fm, guarded, private=private)[1]


def _carry_lines(
    vault_root: Path, source_rel: str, frontmatter: dict[str, Any], cards: list[tuple[str, str]], *, private: bool
) -> None:
    """Copy the archived cards' decisions to ``Kararlar.md`` and open points to ``Threads.md`` beside the source."""
    folder = source_rel.rsplit("/", 1)[0]
    found: dict[str, list[tuple[str, str, str]]] = {"karar": [], "acik": []}
    for card, archive_rel in cards:
        day = _DAY_RE.search(card.splitlines()[0])
        where = f" ({day.group(0) + ', ' if day else ''}[[{archive_rel.removesuffix('.md')}|arşiv]])"
        soz = _card_soz(card, frontmatter)
        for label, rows in found.items():
            rows.extend((text, soz, where) for text in _labelled(card, label))

    def render(rows: list[tuple[str, str, str]], mark: str, have: set[str], fm: dict[str, Any]) -> str:
        out = []
        for text, soz, where in rows:
            label = soz_section_line(note_soz(fm), soz).removeprefix("- ")
            line = f"{mark}{text}{' · ' + label if label else ''}"
            if _line_key(line) not in have:
                have.add(_line_key(line))
                out.append(line + where)
        return "\n".join(out)

    if found["karar"]:
        rel = f"{folder}/Kararlar.md"
        fm = _sibling_frontmatter(rel, "Kararlar", "decision")
        _append_note(vault_root, rel, fm, lambda body, cur: render(found["karar"], "- ", _keys(body), cur), private=private)
    if found["acik"]:
        _append_to_threads(
            vault_root, f"{folder}/Threads.md", lambda have, cur: render(found["acik"], "- [ ] ", have, cur), private=private
        )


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
    """Move old cards of oversized Last-Session.md and closed topics of oversized Threads.md verbatim into ``Arşiv/``."""
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 200:
        raise ValueError("max_chars must be an integer >= 200")
    if isinstance(keep_sections, bool) or not isinstance(keep_sections, int) or keep_sections < 1:
        raise ValueError("keep_sections must be an integer >= 1")

    vault_root = validate_vault_root(vault)
    fallback_ym = datetime.now().astimezone().strftime("%Y-%m")
    archived_files: list[str] = []
    details: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    open_topics: list[dict[str, Any]] = []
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

            is_threads = rel_path.rsplit("/", 1)[-1].casefold() == "threads.md"
            private = _is_private(current["frontmatter"])
            moved: list[tuple[str, str]] = []  # (heading to archive it under, text)
            if is_threads:
                lines = body.replace("\r\n", "\n").splitlines()
                closed, topics, _ = _scan_threads("\n".join(lines))
                moved = [(heading, "\n".join(lines[a:b])) for a, b, heading in closed]
                gone = {k for a, b, _ in closed for k in range(a, b)}
                new_body = "\n".join(ln for k, ln in enumerate(lines) if k not in gone) + "\n"
                kept = len(topics)
            else:
                preamble, sections = _split_sections(body)
                remaining = list(sections)
                while len(remaining) > keep_sections and len(_join_body(preamble, remaining)) > max_chars:
                    moved.append(("", remaining.pop(0)))
                new_body = _join_body(preamble, remaining)
                kept = len(remaining)
            if is_threads and len(new_body) > max_chars and kept:
                open_topics.append({"source": rel_path, "open": kept})

            if not moved:
                completed = True
                break

            # Archive first, then decisions and open points, the live file last: a crash in between
            # leaves text in two places, never in none.
            by_month: dict[str, list[tuple[str, str]]] = {}
            for heading, text in moved:
                ym = _section_month(text, _section_month(heading, fallback_ym))
                by_month.setdefault(ym, []).append((heading, text))

            created_archives: list[str] = []
            cards: list[tuple[str, str]] = []
            try:
                # The writer refuses a note holding a secret, so this file cannot be shortened at all;
                # find out before anything is copied and go on with the other files.
                validate_note_content_safe(body)
                for ym, chunks in by_month.items():
                    arch_rel = _archive(
                        vault_root, f"Arşiv/{archive_stem}-{ym}.md", rel_path, ym, chunks, private=private
                    )
                    created_archives.append(arch_rel)
                    cards.extend((text, arch_rel) for _, text in chunks)
                if not is_threads and str(current["frontmatter"].get("validity") or "").strip().lower() != "rejected":
                    _carry_lines(vault_root, rel_path, current["frontmatter"], cards, private=private)
                note_edit(vault_root, rel_path, expected_hash=current["sha256"], body=new_body)
            except VaultSafetyError as exc:
                skipped.append({"source": rel_path, "reason": str(exc)})
                completed = True
                break
            except NoteConflictError:
                if is_threads and open_topics and open_topics[-1]["source"] == rel_path:
                    open_topics.pop()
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
                    "kept_sections": kept,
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
    if open_topics:
        out["open_topics"] = open_topics
    if skipped:
        out["skipped"] = skipped
    if maps_summary is not None:
        out["maps"] = maps_summary
    return out


def _archive_target(vault_root: Path, stem: str, source: str) -> str | None:
    """The live Threads.md an archive came from, or None when it is not a Threads archive or its project is gone."""
    match = _THREADS_ARCHIVE_RE.match(stem)
    if source:
        rel = source if re.fullmatch(r"Companion/Threads\.md|Projeler/[^/\\]+/Threads\.md", source) else None
    else:
        rel = None if match is None else f"Projeler/{match.group(1)}/Threads.md" if match.group(1) else "Companion/Threads.md"
    return rel if rel and (vault_root / rel).parent.is_dir() else None


def recover_threads(vault: str | Path, *, apply: bool = False) -> dict[str, Any]:
    """List open topics that earlier versions archived from Threads.md; with *apply*, append them back."""
    vault_root = validate_vault_root(vault)
    found: dict[tuple[str, bool], list[tuple[str, str]]] = {}
    closed_keys: dict[str, set[str]] = {}
    unplaced: list[str] = []
    archive_dir = vault_root / "Arşiv"
    for path in sorted(archive_dir.glob("*Threads*.md")) if archive_dir.is_dir() else []:
        rel = f"Arşiv/{path.name}"
        if not is_safe_vault_file(vault_root, path):
            continue
        note = note_read(vault_root, rel)
        fm = note["frontmatter"]
        if str(fm.get("validity") or "").strip().lower() == "rejected":
            continue
        body = note["body"].replace("\r\n", "\n")
        closed, _, blocks = _scan_threads(body)
        target = _archive_target(vault_root, path.stem, str(fm.get("source") or ""))
        if target is None:
            if blocks:
                unplaced.append(rel)
            continue
        lines = body.splitlines()
        for a, b, _ in closed:
            closed_keys.setdefault(target, set()).update(_keys("\n".join(lines[a:b])))
        found.setdefault((target, _is_private(fm)), []).extend((block, rel) for block in blocks)

    topics: list[dict[str, Any]] = []
    present: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    restored = 0
    for (target, private), rows in found.items():

        def missing(have: set[str]) -> list[tuple[str, str]]:
            known = have | closed_keys.get(target, set())
            return list({text: (text, rel) for text, rel in rows if _line_key(text.splitlines()[0]) not in known}.values())

        def build(have: set[str], _fm: dict[str, Any]) -> str:
            # "###" becomes "##": under another heading the topic would share that heading's fate.
            return "\n\n".join(re.sub(r"^###(?=\s)", "##", text) for text, _ in sorted(missing(have), key=lambda r: r[0][0] == "#"))

        live = [target, target.removesuffix(".md") + "-gizli.md"] if private else [target]
        have: set[str] = set()
        for rel in live:
            try:
                have |= _keys(note_read(vault_root, rel)["body"])
            except NoteNotFoundError:
                pass
        todo = missing(have)
        for text, rel in rows:
            row = {"title": "(gizli)" if private else _line_key(text.splitlines()[0]), "archive": rel, "target": target}
            (topics if any(text == t for t, _ in todo) else present).append(row)
        if apply and todo:
            try:
                if _append_to_threads(vault_root, target, build, private=private):
                    restored += len(todo)
            except VaultSafetyError as exc:
                skipped.append({"source": target, "reason": str(exc)})
    out: dict[str, Any] = {
        "status": "RECOVERED" if restored else "UNCHANGED" if apply else "LISTED",
        "found": len(topics),
        "restored": restored,
        "topics": topics,
        "already_present": present,
    }
    if unplaced:
        out["unplaced"] = unplaced  # the project folder is gone; nothing is written for these
    if skipped:
        out["skipped"] = skipped
    return out
