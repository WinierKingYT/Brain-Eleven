"""Fit SessionStart sections into a budget without cutting a rule in the middle or dropping text silently.

A fitter is ``fit(limit, measure, brief=False)``: the whole section when it fits, else a shorter one that ends with
a count and the note's path. ``brief`` asks for the shortest form that still names everything (rules without reasons,
topics on one line, only the newest handoff card).
"""

from __future__ import annotations

import re
from typing import Callable, Iterable, NamedTuple

from .compact import _fence_flags, _line_key, _scan_threads, _split_sections

Measure = Callable[[str], int]
Fitter = Callable[..., str]
Item = tuple[str, tuple[tuple[int, int, str], ...]]  # text, headings above it as (level, line number, text)

GENERAL_RULES, PROJECT_RULES, HANDOFF, PROJECT_TOPICS, TOPICS, CORE = range(1, 7)  # spare room goes in this order
_RULES_FLOOR = 300  # (tahmin) kept free for each rules section: the count line and about one rule
_TOPIC_PART_CHARS = 160

_BULLET = r"(?:[-*+]|\d+[.)])[ \t]+"
_BULLET_RE = re.compile(rf"([ \t]*){_BULLET}")
_HEAD_RE = re.compile(r"(#{1,6})[ \t]+\S")
_RULER_RE = re.compile(r"[ \t]*([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_BLOCK_COMMENT_RE = re.compile(r"^[ \t]*<!--[\s\S]*?-->", re.MULTILINE)  # one inside a sentence stays
_REASON = r"\*\*\s*neden\s*(?::\s*\*\*|\*\*\s*:)"
_REASON_LINE_RE = re.compile(rf"[ \t]*(?:{_BULLET})?{_REASON}", re.IGNORECASE)
# A reason ends at the next bold label, list item or paragraph: those belong to the rule.
_REASON_RE = re.compile(
    rf"(?:\n[ \t]*(?:{_BULLET})?|(?<![ \t])[ \t]*){_REASON}[\s\S]*?"
    rf"(?=\*\*[^*\n]{{1,40}}(?::\s*\*\*|\*\*\s*:)|\n[ \t]*{_BULLET}|\n[ \t]*\n|\Z)",
    re.IGNORECASE,
)
_NEXT_STEP_RE = re.compile(
    r"(?:^[ \t>]*(?:[-*+][ \t]+)?|\*\*)(?:sonraki|sıradaki)(?:[ \t]+ad[ıi]m\w*)?[ \t]*\**[ \t]*:[ \t]*\**"
    r"[ \t]*(?:\n[ \t]*[-*+][ \t]+)?(\S.*)",
    re.IGNORECASE | re.MULTILINE,
)
_OPEN_BOX_RE = re.compile(rf"^[ \t>]*{_BULLET}\[ \][ \t]+(.+)", re.MULTILINE)


def _fit_text(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit <= 2:
        return text[:limit]
    marker = "\n…"
    cut = text.rfind("\n", 0, max(0, limit - len(marker)))
    if cut <= 0 or cut < limit // 4:
        return text[: max(0, limit - 1)].rstrip() + "…"
    return text[:cut].rstrip() + marker


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def _fit_measured(text: str, limit: int, measure: Measure) -> str:
    """Like ``_fit_text`` but for any length measure (chars or UTF-8 bytes)."""
    if limit <= 0:
        return ""
    if measure(text) <= limit:
        return text
    n = min(len(text), limit)
    fitted = _fit_text(text, n)
    while n > 0 and measure(fitted) > limit:
        n = max(0, min(n - 1, int(n * limit / max(1, measure(fitted))) - 1))
        fitted = _fit_text(text, n)
    return fitted


def with_suffix(n: int) -> str:
    """The number with its Turkish suffix: 24'ü, 9'u, 30'u."""
    if n % 10:
        end = ("i", "si", "ü", "ü", "i", "sı", "si", "i", "u")[n % 10 - 1]
    elif n % 100:
        end = ("u", "si", "u", "ı", "si", "ı", "i", "i", "ı")[n % 100 // 10 - 1]
    else:
        end = "ı" if n == 0 else "ü" if n % 1000 else "i"
    return f"{n}'{end}"


def _rules(text: str) -> list[Item]:
    """Every rule of a free-text note with its headings; a heading (or "Şunları yapma:" line) with nothing under it is a rule."""
    lines = _BLOCK_COMMENT_RE.sub("", text).splitlines()
    out: list[tuple[list[str], tuple[tuple[int, int, str], ...]]] = []
    heads: list[tuple[int, int, str]] = []
    unused: tuple[int, int, str] | None = None  # the last heading, while nothing is under it
    indent = -1  # of the open rule's bullet; -1 = none open, 1000 = a paragraph
    gap = False
    for no, (line, fenced) in enumerate(zip(lines, _fence_flags(lines)[0])):
        if not fenced and (not line.strip() or _RULER_RE.match(line)):
            gap = True
            continue
        bullet = None if fenced else _BULLET_RE.match(line)
        width = len(line) - len(line.lstrip())
        head = None if fenced else _HEAD_RE.match(line)
        starts = head or indent < 0 or (width <= indent and (bullet or gap))
        if not starts or (indent >= 0 and _REASON_LINE_RE.match(line)):
            out[-1][0].extend([""] * gap + [line.rstrip()])
        elif head or (not bullet and line.rstrip(" *").endswith(":")):
            level = len(head.group(1)) if head else 7
            if unused and unused[0] >= level:
                out.append(([unused[2]], tuple(heads[:-1])))
            heads = [h for h in heads if h[0] < level]
            unused, indent = None, -1
            if level > 1:
                unused = (level, no, line.rstrip())
                heads.append(unused)
        else:
            out.append(([line.rstrip()], tuple(heads)))
            unused, indent = None, len(bullet.group(1)) if bullet else 1000
        gap = False
    if unused:
        out.append(([unused[2]], tuple(heads[:-1])))
    return [("\n".join(rule), above) for rule, above in out]


def _without_reason(rule: str) -> str:
    short = "\n".join(ln.rstrip() for ln in _REASON_RE.sub(" ", rule).splitlines()).strip("\n")
    return short if short.strip() else rule


def _with_heads(items: Iterable[Item]) -> list[str]:
    lines: list[str] = []
    drawn: set[tuple[int, int, str]] = set()
    for text, above in items:
        lines.extend(h[2] for h in above if h not in drawn)
        drawn.update(above)
        lines.append(text)
    return lines


def _pick(
    title: str, items: list[Item], order: Iterable[int], limit: int, measure: Measure, what: str, rel: str, *, whole: bool = False
) -> str:
    """As many items as fit, tried in *order* and drawn in list order, then the count line.

    ``whole`` never cuts an item and goes on after one that does not fit; otherwise the first item may be cut.
    """
    def note(shown: int, how: str = "") -> str:
        return f"({len(items)} {what} {with_suffix(shown)} {how}gösterildi, tamamı: {rel})"

    order = list(order)
    room = limit - measure(f"## {title}\n{note(len(items))}") - 4  # another count can have a longer suffix
    picked: list[int] = []
    drawn: set[tuple[int, int, str]] = set()
    for i in order:
        text, above = items[i]
        cost = measure(text) + 1 + sum(measure(h[2]) + 1 for h in set(above) - drawn)
        if cost <= room:
            room -= cost
            picked.append(i)
            drawn.update(above)
        elif not whole:
            break
    lines = [*_with_heads(items[i] for i in sorted(picked)), note(len(picked))]
    if not picked and not whole and room > 40:
        lines = [_fit_measured(items[order[0]][0], room - 11, measure), note(1, "kesilerek ")]
    text = "\n".join([f"## {title}", *lines])
    return text if measure(text) <= limit else ""


def _block(title: str, cleaned: str) -> str:
    return cleaned if cleaned.startswith("## ") else f"## {title}\n{cleaned}"


def rules_fitter(title: str, rel: str, cleaned: str) -> Fitter:
    """Whole; else without reasons; else the newest rules and a few of the oldest, the middle left out."""
    full = _block(title, cleaned)
    items: list[Item] = []

    def fit(limit: int, measure: Measure, brief: bool = False) -> str:
        if not brief and measure(full) <= limit:
            return full
        if not items:
            items.extend(_rules(cleaned))
        if not items:
            return _fit_measured(full, limit, measure)
        short = [(_without_reason(text), above) for text, above in items]
        every = "\n".join([f"## {title}", *_with_heads(short)])
        if short != items:
            every += f"\n({len(items)} kuralın hepsi gösterildi, gerekçeler: {rel})"
        if measure(every) <= limit:
            return min(full, every, key=measure)
        last = len(items) - 1
        order = sorted(range(len(items)), key=lambda i: min((last - i) * 1.5, i * 3 + 2))
        return _pick(title, short, order, limit, measure, "kuraldan", rel, whole=True)

    return fit


def _newest_first(title: str, rel: str, cleaned: str) -> tuple[str, list[Item], Fitter]:
    """Whole text (newest section on top), its sections, and a fitter that keeps the newest sections or last lines."""
    sections = [(sec, ()) for sec in reversed(_split_sections(cleaned)[1])]
    full = f"## {title}\n" + ("\n\n".join(sec for sec, _ in sections) if sections else cleaned)
    lines: list[Item] = [(ln.rstrip(), ()) for ln in cleaned.splitlines() if ln.strip()]

    def fit(limit: int, measure: Measure, brief: bool = False) -> str:
        if not brief and measure(full) <= limit:
            return full
        if not sections:
            return _pick(title, lines, range(len(lines) - 1, -1, -1), limit, measure, "satırdan", rel)
        spaced: list[Item] = [(sec + "\n", ()) for sec, _ in sections]
        order = range(1 if brief else len(spaced))
        return _pick(title, spaced, order, limit, measure, "bölümden", rel)

    return full, sections, fit


def handoff_fitter(title: str, rel: str, cleaned: str) -> Fitter:
    return _newest_first(title, rel, cleaned)[2]


def _topic_line(topic: str) -> str:
    """One line for an open topic: its name and next step (without a next step, its first open checkbox)."""
    first, _, rest = topic.partition("\n")
    step = _NEXT_STEP_RE.search(topic)
    if step and step.start() < len(first):
        first = first[: step.start()]
    step = step or _OPEN_BOX_RE.search(rest)
    line = "- " + _fit_text(_line_key(first), _TOPIC_PART_CHARS)
    return line + (f" → {_fit_text(step.group(1).strip(), _TOPIC_PART_CHARS)}" if step else "")


def topics_fitter(title: str, rel: str, cleaned: str) -> Fitter:
    """Whole; else one line per open topic, newest first; a note without topics keeps its last lines."""
    full, _, tail = _newest_first(title, rel, cleaned)
    items: list[Item] = []

    def fit(limit: int, measure: Measure, brief: bool = False) -> str:
        if not brief and measure(full) <= limit:
            return full
        if not items:
            items.extend((_topic_line(topic), ()) for topic in reversed(_scan_threads(cleaned)[1]))
        if not items:
            return tail(limit, measure, brief)
        every = "\n".join([f"## {title}", *_with_heads(items), f"({len(items)} konunun hepsi tek satırla gösterildi, tamamı: {rel})"])
        if measure(every) <= limit:
            return min(full, every, key=measure)
        return _pick(title, items, range(len(items)), limit, measure, "konudan", rel)

    return fit


def text_fitter(title: str, rel: str, cleaned: str) -> Fitter:
    """Whole; else the first lines."""
    full = _block(title, cleaned)
    own_title = full != cleaned
    total = sum(1 for ln in cleaned.splitlines() if ln.strip())

    def fit(limit: int, measure: Measure, brief: bool = False) -> str:
        if brief:
            return ""  # no shorter form: waits until the others have theirs
        if measure(full) <= limit:
            return full
        note = f"\n({total} satırdan {{}} gösterildi, tamamı: {rel})"
        text = _fit_measured(full, limit - measure(note) - 8, measure)
        kept = text.removesuffix("…").rstrip()
        half = bool(full[len(kept) :].split("\n", 1)[0].strip())  # the last line shown is cut
        shown = sum(1 for ln in kept.splitlines() if ln.strip()) - own_title - half
        return kept + ("" if text.endswith("\n…") else "…") + note.format(with_suffix(max(shown, 0))) if kept else ""

    return fit


class Section(NamedTuple):
    text: str
    refs: dict[str, str]
    fit: Fitter | None = None
    rank: int = 0  # order in which spare room is given out; 0 = never grows


def allocate(sections: list[Section], budget: int, measure: Measure) -> list[str]:
    """Text of each section (some empty): first every section at its own cap, then spare room by ``rank``.

    When the caps alone overflow, the section at the edge is shortened and later ones are left out, except the rules.
    """
    texts = [""] * len(sections)
    used = 0
    overflow = False
    for i, sec in enumerate(sections):
        is_rules = sec.rank in (GENERAL_RULES, PROJECT_RULES)
        if overflow and not is_rules:
            continue
        held = sum(min(measure(s.text), _RULES_FLOOR) + 2 for s in sections[i + 1 :] if s.rank in (GENERAL_RULES, PROJECT_RULES))
        room = budget - used - (2 if used else 0) - held
        texts[i] = sec.text
        if measure(sec.text) > room:
            overflow = True
            texts[i] = "" if room < 80 else sec.fit(room, measure) if sec.fit else _fit_measured(sec.text, room, measure)
        if texts[i]:
            used += (2 if used else 0) + measure(texts[i])
    if overflow:
        return texts
    # Every rule, topic and the newest card come before the reasons and details of any one section.
    cut = [(s.rank, i, s.fit) for i, s in enumerate(sections) if s.rank and s.fit and s.fit(10**9, len) != s.text]
    for brief in (True, False):
        for _, i, fit in sorted(cut, key=lambda c: c[:2]):
            now = measure(texts[i])
            grown = fit(now + budget - used, measure, brief)
            if measure(grown) > now:
                used += measure(grown) - now
                texts[i] = grown
    return texts
