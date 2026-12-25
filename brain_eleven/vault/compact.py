"""Verbatim monthly archival for Companion/Last-Session.md and Companion/Threads.md.

Adapted from avenoxai/avenoxbeyin (MIT License, Copyright (c) 2026 Avenox):
when companion handoff files grow beyond the character budget, oldest sections
move verbatim into monthly Arşiv/ files without summarization. Threads.md is not
a handoff file: only closed topics leave it, however large it is.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
import re
from typing import Any, Callable

from .frontmatter import SOZ_LABELS, is_untrusted, note_soz, soz_section_line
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
_FENCE_OPEN_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")  # indented too: a fence inside a list item

STALE_TOPIC_DAYS = 14
_DAY = r"20\d{2}-\d{2}-\d{2}"
_DAY_RE = re.compile(rf"\b{_DAY}\b")
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*))?$")
_LIST = r"(?:[-*+]|\d+[.)])\s+"
_LIST_RE = re.compile(rf"^\s*{_LIST}")
_TICKED_RE = re.compile(rf"^\s*{_LIST}\[[xX]\](?:\s|$)")
_OPEN_BOX_RE = re.compile(rf"\[\s*\]|^[\s>]*{_LIST}\[[^xX]\]")
_LABEL_RE = re.compile(rf"^(\s*)({_LIST}(?:\[.\]\s+)?)?\*\*([^*:]+?)\s*(?::\s*\*\*|\*\*\s*:)\s*(.*)$")
# These three read text folded by normalize_turkish.
_CLOSED_HEADING_RE = re.compile(r" {0,3}##\s+kapananlar[\s:#]*")
_STATUS_RE = re.compile(r"\bdurumu?\s*\**\s*:")
_CLOSED_RE = re.compile(rf"^\s*(?:- )?\*\*durum(?::\*\*|\*\*:)\s*(?:kapandi|bitti|iptal)\.?(?:\s*\(?{_DAY}\)?)?\.?\s*$")
_SOZ_LINE_RE = re.compile(r"^(\s*)(?:[-*+]\s+)?(?:\*\*)?s[oö]z(?:\*\*)?\s*:\s*(?:\*\*)?\s*(.+?)\s*$", re.IGNORECASE)
_CARRIED_SUFFIX_RE = re.compile(rf" \((?:{_DAY}, )?\[\[Arşiv/[^\]]*\|arşiv\]\]\)$")
_THREADS_ARCHIVE_RE = re.compile(r"^(?:(.+)-)?Threads-20\d{2}-\d{2}(?:-gizli)?$")
_OPEN_HEADING = "## Açık kalanlar"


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


def _hidden(lines: list[str]) -> tuple[list[bool], str]:
    """Like ``_fence_flags``, with HTML comments hidden as well."""
    flags, closer = _fence_flags(lines)
    in_comment = False
    for k, line in enumerate(lines):
        if flags[k]:
            continue
        flags[k] = in_comment or line.lstrip().startswith("<!--")
        if in_comment or "<!--" in line:
            in_comment = "-->" not in line.rpartition("<!--")[2]
    return flags, closer or ("-->" if in_comment else "")


def _line_key(line: str) -> str:
    """What a heading or list line says, without its marker, checkbox and our own archive link."""
    text = re.sub(rf"^\s*(?:#+(?:\s+|$)|{_LIST}(?:\[.\]\s+)?)?", "", line)
    return " ".join(_CARRIED_SUFFIX_RE.sub("", text.rstrip()).split())


def _line_keys(text: str) -> list[str]:
    return [key for key in map(_line_key, text.splitlines()) if key]


@dataclass
class _Unit:
    """One topic of a Threads.md: a section, or a top-level list item where there is no section."""

    start: int
    end: int
    text: str
    is_section: bool
    closed: bool


def _is_closed(lines: list[str], hidden: list[bool], is_section: bool) -> bool:
    """Only an explicit, unambiguous mark closes a topic: keeping a closed one is free, losing an open one is not."""
    folded = [normalize_turkish(ln) for ln in lines]
    statuses = [k for k, ln in enumerate(folded) if _STATUS_RE.search(ln)]
    if (
        any(_OPEN_BOX_RE.search(ln) for ln in lines)
        or any(not _CLOSED_RE.match(folded[k]) for k in statuses)
        # A heading swallowed by a fence or comment may be another topic after a forgotten end mark.
        or any(hid and re.match(r"\s*##", ln) for ln, hid in zip(lines, hidden))
        or any(not hid and ln.count("`") % 2 for ln, hid in zip(lines, hidden))
        or _hidden(lines)[1]
    ):
        return False
    if not is_section:
        return bool(_TICKED_RE.match(lines[0]))
    if _CLOSED_HEADING_RE.fullmatch(folded[0]):
        return any(ln.strip() for ln in lines[1:])
    # Topics below it (an archive puts them under each other) say "kapandı" for themselves; checked above.
    below = next((k for k, ln in enumerate(lines[1:], 1) if not hidden[k] and re.match(r" {0,3}###\s", ln)), len(lines))
    own = [k for k in statuses if k < below]
    if len(own) != 1:
        return False
    at = own[0]
    nested = any(_HEADING_RE.match(ln) or (ln[:1].isspace() and _LIST_RE.match(ln)) for ln in lines[1:at])
    return not (hidden[at] or lines[at][:1].isspace() or nested or lines[at - 1].lstrip().startswith(">"))


def _subtopics(lines: list[str], hidden: list[bool], a: int, b: int, is_section: bool) -> list[tuple[int, int, bool]]:
    """An umbrella ``## `` section without a status of its own is split into its ``### `` topics."""
    level = _HEADING_RE.match(lines[a])
    kids = [k for k in range(a + 1, b) if not hidden[k] and (m := _HEADING_RE.match(lines[k])) and len(m.group(1)) == 3]
    folded = [normalize_turkish(ln) for ln in lines[a : kids[0]]] if is_section and level and len(level.group(1)) == 2 and kids else []
    if not folded or _CLOSED_HEADING_RE.fullmatch(folded[0]) or any(map(_STATUS_RE.search, folded)):
        return [(a, b, is_section)]
    own = [(a, kids[0], True)] if any(ln.strip() for ln in folded[1:]) else []
    return own + [(k, end, True) for k, end in zip(kids, [*kids[1:], b])]


def _units(body: str) -> list[_Unit]:
    """Split a Threads.md body into topics; text that is neither in a section nor in a list is left out."""
    lines = body.splitlines()
    hidden, _ = _hidden(lines)
    found: list[tuple[int, int, bool]] = []
    level = 0  # of the section being read; 0 = in none
    in_item = False
    for k, line in enumerate(lines):
        heading = None if hidden[k] else _HEADING_RE.match(line)
        depth = len(heading.group(1)) if heading else 0
        if depth == 1:
            level, in_item = 0, False
        elif depth and (not level or depth <= level):
            level = depth
            found.append((k, k + 1, True))
        elif level or (in_item and line.strip() and line[0].isspace()):
            found[-1] = (found[-1][0], k + 1, found[-1][2])
        elif line.strip() and not line[0].isspace():
            in_item = not hidden[k] and bool(_LIST_RE.match(line))
            if in_item:
                found.append((k, k + 1, False))
    units = []
    for a, b, is_section in [part for unit in found for part in _subtopics(lines, hidden, *unit)]:
        # An unindented line right under a list item may still belong to it.
        glued = not is_section and b < len(lines) and lines[b].strip() and not re.match(rf" {{0,3}}#|{_LIST}", lines[b])
        closed = not glued and _is_closed(lines[a:b], hidden[a:b], is_section)
        units.append(_Unit(a, b, "\n".join(lines[a:b]).strip("\n"), is_section, closed))
    return units


def has_closed_topic(body: str) -> bool:
    return any(unit.closed for unit in _units(body))


def open_topic_counts(body: str, file_day: date) -> tuple[int, int]:
    """``(open topics, those not updated for STALE_TOPIC_DAYS)``; a topic without a date counts from *file_day*.

    An open section counts once, or once per unticked box in it.
    """
    today = date.today().isoformat()
    limit = (date.today() - timedelta(days=STALE_TOPIC_DAYS)).isoformat()

    def last_day(text: str) -> str:
        return max((day for day in _DAY_RE.findall(text) if day <= today), default="")

    count = stale = 0
    for unit in _units(body):
        if unit.closed:
            continue
        points = [ln for ln in unit.text.splitlines() if _OPEN_BOX_RE.search(ln)]
        for point in (points if unit.is_section and points else [unit.text]):
            count += 1
            stale += (last_day(point) or last_day(unit.text) or file_day.isoformat()) <= limit
    return count, stale


def _labelled(card: str, label: str) -> list[list[str]]:
    """The card's ``**<label>:**`` fields, each as its text line and the list lines under it.

    A field runs to the next field, heading or plain paragraph. A bare label gives one entry per list item.
    """
    lines = [ln.expandtabs(4) for ln in card.splitlines()]
    hidden, _ = _hidden(lines)
    out: list[list[str]] = []
    for k, line in enumerate(lines):
        field = None if hidden[k] else _LABEL_RE.match(line)
        if not field or normalize_turkish(field.group(3)) != label:
            continue
        own, bullet = len(field.group(1)), field.group(2)
        block = [field.group(4).strip()]
        gap = False
        for n in range(k + 1, len(lines)):
            text = lines[n]
            if hidden[n] or not text.strip():
                gap = True
                continue
            if _SOZ_LINE_RE.match(text):
                continue
            width = len(text) - len(text.lstrip())
            other = _LABEL_RE.match(text)
            is_item = bool(_LIST_RE.match(text))
            if _HEADING_RE.match(text) or (is_item and bullet and width <= own):
                break
            if other and width <= own and (not is_item or normalize_turkish(other.group(3)) in ("karar", "acik")):
                break
            if is_item:
                block.append(text.rstrip())
            elif gap and width <= own and any(block):
                break
            else:
                block[-1] = f"{block[-1]} {text.strip()}".rstrip() if block[-1] else text.strip()
            gap = False
        items = block[1:]
        still_open = any(map(_OPEN_BOX_RE.search, items))
        if label == "acik" and not still_open and (_TICKED_RE.match(line) or (block[0] and items and all(map(_TICKED_RE.match, items)))):
            continue
        base = min((len(ln) - len(ln.lstrip()) for ln in items), default=0)
        if block[0]:
            out.append([block[0], *("  " + ln[base:] for ln in items)])
            continue
        entries: list[list[str]] = []
        for ln in items:
            if entries and ln[base].isspace():
                entries[-1].append(ln[base:])
            else:
                entries.append([ln[base:]])
        out.extend(
            [_line_key(entry[0]), *entry[1:]]
            for entry in entries
            if label != "acik" or not _TICKED_RE.match(entry[0]) or any(map(_OPEN_BOX_RE.search, entry))
        )
    return [e for e in out if len(e) > 1 or normalize_turkish(e[0]).strip(" .-\u2014\u2013") not in ("", "yok")]


def _card_soz(card: str, frontmatter: dict[str, Any]) -> str:
    """The card's own ``soz`` line, else the note's. Several lines or an indented one name no single owner: empty."""
    lines = card.splitlines()
    found = [m for ln, hid in zip(lines, _hidden(lines)[0]) if not hid and (m := _SOZ_LINE_RE.match(ln))]
    if not found:
        return note_soz(frontmatter)
    value = found[0].group(2).strip(" *_`.").lower()
    if len(found) > 1 or found[0].group(1):
        return ""
    return next((key for key, name in SOZ_LABELS.items() if value in (key, name.lower())), "")


def _norm_section(chunk: str) -> str:
    return "\n".join(ln.rstrip() for ln in chunk.replace("\r\n", "\n").strip().splitlines())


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
            marker = _hidden(lines)[1]
            if marker:
                body += "\n" + marker  # an unclosed code block or comment would swallow the new lines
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


def _in_archive(body: str, chunk: str) -> bool:
    """Whether *body* already holds exactly *chunk* as a whole section."""
    rests = f"\n{_norm_section(body)}\n".split(f"\n{_norm_section(chunk)}\n")[1:]
    return any(not rest.strip() or re.match(r"\n* {0,3}#", rest) for rest in rests)


def _archive(vault_root: Path, archive_rel: str, source_rel: str, ym: str, chunks: list[str], *, private: bool) -> str:
    """Append verbatim sections that *archive_rel* does not hold yet; the path written."""

    def build(body: str, _fm: dict[str, Any]) -> str:
        return "\n\n".join(dict.fromkeys(c.strip() for c in chunks if not _in_archive(body, c)))

    fm = {"title": f"Arşiv {Path(archive_rel).stem}", "type": "archive", "source": source_rel, "month": ym}
    return _append_note(vault_root, archive_rel, fm, build, private=private)[0]


def _sibling_frontmatter(rel: str, title: str, note_type: str) -> dict[str, Any]:
    parts = rel.split("/")
    project = parts[1] if parts[0] == "Projeler" and len(parts) == 3 else ""
    fm = {"title": f"{project} — {title}" if project else title, "type": note_type, "visibility": "public"}
    return {**fm, "project": project} if project else fm


def _append_to_threads(
    vault_root: Path, rel: str, build: Callable[[str, dict[str, Any]], str], *, private: bool
) -> bool:
    """Append open topics; list items never join another topic's section, whose closing would take them along."""

    def guarded(body: str, fm: dict[str, Any]) -> str:
        added = build(body, fm)
        last = _units(body)[-1:]
        if added and not added.startswith("#") and last and last[0].is_section and not last[0].text.startswith(_OPEN_HEADING):
            added = f"{_OPEN_HEADING}\n\n{added}"
        return added

    fm = _sibling_frontmatter(rel, "Açık Konular", "threads")
    return _append_note(vault_root, rel, fm, guarded, private=private)[1]


def _threads_archives(vault_root: Path) -> list[tuple[str, str | None, bool, list[_Unit]]]:
    """``(archive, the live Threads.md it came from or None, private, topics)`` for every Threads archive."""
    out = []
    folder = vault_root / "Arşiv"
    for path in sorted(folder.glob("*Threads*.md")) if folder.is_dir() else []:
        if not is_safe_vault_file(vault_root, path):
            continue
        note = note_read(vault_root, f"Arşiv/{path.name}")
        fm = note["frontmatter"]
        if str(fm.get("validity") or "").strip().lower() == "rejected" or is_untrusted(note["path"], fm):
            continue
        out.append((note["path"], _archive_target(vault_root, path.stem, str(fm.get("source") or "")), _is_private(fm), _units(note["body"])))
    return out


def _carry_lines(
    vault_root: Path, source_rel: str, frontmatter: dict[str, Any], cards: list[tuple[str, str]], *, private: bool
) -> None:
    """Copy the archived cards' decisions to ``Kararlar.md`` and open points to ``Threads.md`` beside the source."""
    folder = source_rel.rsplit("/", 1)[0]
    found: dict[str, list[tuple[list[str], str, str]]] = {"karar": [], "acik": []}
    for card, archive_rel in cards:
        day = _DAY_RE.search(card.splitlines()[0])
        where = f" ({day.group(0) + ', ' if day else ''}[[{archive_rel.removesuffix('.md')}|arşiv]])"
        soz = _card_soz(card, frontmatter)
        for label, rows in found.items():
            rows.extend((entry, soz, where) for entry in _labelled(card, label))

    def render(rows: list[tuple[list[str], str, str]], mark: str, known: str, fm: dict[str, Any], done: str = "") -> str:
        def key(entry: list[str]) -> str:
            return "\n" + "\n".join(_line_keys("\n".join(entry))) + "\n"

        out: list[str] = []
        have = key([known])
        for (text, *under), soz, where in rows:
            label = soz_section_line(note_soz(fm), soz).removeprefix("- ")
            line = f"{text} · {label}" if label else text
            # A decision with another owner is a new line; an open point is the same one whoever said it.
            # Recurring work comes back: a finished line counts only when it was copied from this very card.
            if key([line, *under]) in have or (mark != "- " and key([text, *under]) in have) or any(
                where in ln and _line_key(ln) in (line, text) for ln in done.splitlines()
            ):
                continue
            have += key([line, *under])
            out += [mark + line + where, *under]
        return "\n".join(out)

    if found["karar"]:
        rel = f"{folder}/Kararlar.md"
        fm = _sibling_frontmatter(rel, "Kararlar", "decision")
        _append_note(vault_root, rel, fm, lambda body, cur: render(found["karar"], "- ", body, cur), private=private)
    if found["acik"]:
        rel = f"{folder}/Threads.md"
        closed = "\n".join(u.text for _, target, _, units in _threads_archives(vault_root) if target == rel for u in units if u.closed)

        def build(body: str, cur: dict[str, Any]) -> str:
            still_open = [ln for u in _units(body) if not u.closed for ln in u.text.splitlines() if not _TICKED_RE.match(ln)]
            return render(found["acik"], "- [ ] ", "\n".join(still_open), cur, f"{body}\n{closed}")

        _append_to_threads(vault_root, rel, build, private=private)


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
            # Outside text stays where it is: an archive or Kararlar.md would drop its label.
            if len(body) <= max_chars or is_untrusted(rel_path, current["frontmatter"]):
                completed = True
                break

            is_threads = rel_path.rsplit("/", 1)[-1].casefold() == "threads.md"
            private = _is_private(current["frontmatter"])
            moved: list[str] = []
            if is_threads:
                lines = body.replace("\r\n", "\n").splitlines()
                units = _units("\n".join(lines))
                closed = [u for u in units if u.closed]
                moved = [u.text for u in closed if u.is_section]
                items: dict[str, list[str]] = {}
                for u in closed:
                    if not u.is_section:
                        items.setdefault(_section_month(u.text, fallback_ym), []).append(u.text)
                moved += ["## Kapananlar\n\n" + "\n".join(texts) for texts in items.values()]
                gone = {k for u in closed for k in range(u.start, u.end)}
                new_body = "\n".join(ln for k, ln in enumerate(lines) if k not in gone) + "\n"
                kept = open_topic_counts(new_body, date.today())[0]
            else:
                preamble, sections = _split_sections(body)
                remaining = list(sections)
                while len(remaining) > keep_sections and len(_join_body(preamble, remaining)) > max_chars:
                    moved.append(remaining.pop(0))
                new_body = _join_body(preamble, remaining)
                kept = len(remaining)
            if is_threads and len(new_body) > max_chars and kept:
                open_topics.append({"source": rel_path, "open": kept})

            if not moved:
                completed = True
                break

            # Archive first, then decisions and open points, the live file last: a crash in between
            # leaves text in two places, never in none.
            by_month: dict[str, list[str]] = {}
            for chunk in moved:
                first = chunk.removeprefix("## Kapananlar").lstrip()  # its own date is on the first topic
                by_month.setdefault(_section_month(first, fallback_ym), []).append(chunk)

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
                    cards.extend((chunk, arch_rel) for chunk in chunks)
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
    archives = _threads_archives(vault_root)
    found: dict[tuple[str, bool], list[tuple[str, str]]] = {}
    for rel, target, private, units in archives:
        rows = [(u.text.lstrip(), rel) for u in units if not u.closed and _line_keys(u.text)]
        if target and rows:
            found.setdefault((target, private), []).extend(rows)

    topics: list[dict[str, Any]] = []
    present: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    restored = 0
    for (target, private), rows in found.items():
        closed = [set(_line_keys(u.text)) for _, t, _, units in archives if t == target for u in units if u.closed]

        def missing(body: str) -> dict[str, None]:
            # Present = every line of it stands in one topic, which may have grown or been closed since.
            known = closed + [set(_line_keys(u.text)) for u in _units(body)]
            return dict.fromkeys(text for text, _ in rows if not any(have.issuperset(_line_keys(text)) for have in known))

        def build(body: str, _fm: dict[str, Any]) -> str:
            out = []
            for text in sorted(missing(body), key=lambda t: t.startswith("#")):
                closer = _hidden(text.splitlines())[1]
                # Deeper headings become "##", or the topic would belong to the section above it.
                out.append(re.sub(r"^###+(?=\s|$)", "##", text) + (f"\n{closer}" if closer else ""))
            return "\n\n".join(out)

        body = ""
        for rel in [target, target.removesuffix(".md") + "-gizli.md"][: 2 if private else 1]:
            try:
                body += note_read(vault_root, rel)["body"] + "\n"
            except NoteNotFoundError:
                pass
        todo = missing(body)
        for text, rel in rows:
            row = {"title": "(gizli)" if private else _line_keys(text)[0], "archive": rel, "target": target}
            (topics if text in todo else present).append(row)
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
    unplaced = [rel for rel, target, _, units in archives if target is None and any(not u.closed for u in units)]
    if unplaced:
        out["unplaced"] = unplaced  # the project folder is gone; nothing is written for these
    if skipped:
        out["skipped"] = skipped
    return out
