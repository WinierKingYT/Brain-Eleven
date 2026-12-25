"""Fit SessionStart sections into a budget without cutting a rule in the middle or dropping text silently.

A fitter is ``fit(limit, measure, brief=False)``: the whole section when it fits, else a shorter one that ends with
a count and the note's path. ``brief`` asks for the shortest form that still names everything (rules without reasons,
topics on one line, only the newest handoff card).
"""

from __future__ import annotations

import re
from typing import Callable, Iterable, NamedTuple

from .compact import _fence_flags, _line_key, _split_sections, _units

Measure = Callable[[str], int]
Fitter = Callable[..., str]
Head = tuple[int, int, str]  # level (_INTRO for the line leading one list or table), line number, text
Item = tuple[str, tuple[Head, ...]]  # text, headings above it

GENERAL_RULES, PROJECT_RULES, HANDOFF, PROJECT_TOPICS, TOPICS, CORE = range(1, 7)  # spare room goes in this order
_INTRO = 9
_RULES_FLOOR = 300  # (tahmin) kept free for each rules section: the count line and about one rule
_TOPIC_PART_CHARS = 160

_BULLET = r"(?:[-*+•]|\d+[.)])[ \t]+"
_BULLET_RE = re.compile(rf"([ \t]*){_BULLET}")
_HEAD_RE = re.compile(r"(#{1,6})[ \t]+\S")
_RULER_RE = re.compile(r"[ \t]*([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_TABLE_RULE_RE = re.compile(r"[ \t]*\|?[ \t]*:?-+[-:| \t]*$")
_BLOCK_COMMENT_RE = re.compile(r"^[ \t]*<!--(?:(?!<!--)[\s\S])*?-->", re.MULTILINE)  # one inside a sentence stays
# Only after a sentence end or on its own line; anywhere else "**neden:**" may be what the rule talks about.
_REASON_RE = re.compile(
    rf"(^[ \t]*(?:{_BULLET})?|[.!?;][\"'”’)*_`]*[ \t]+)\*\*neden(?::\*\*|\*\*:)[ \t]*(\S.*?)"
    r"(?=\*\*[^*]{1,40}(?::\*\*|\*\*:)|$)",
    re.IGNORECASE,
)
_SETEXT_RE = re.compile(r"(?:=+|-{2,})$")
_ENDED_RE = re.compile(r"[.!?…][\"'”’)*_`]*[ \t]*$")
_NEXT_STEP_RE = re.compile(
    r"(?:^[ \t>]*(?:[-*+][ \t]+)?|\*\*)(?:sonraki|sıradaki)(?:[ \t]+ad[ıi]m\w*)?[ \t]*\**[ \t]*:[ \t]*\**"
    r"[ \t]*(?:\n[ \t]*[-*+][ \t]+)?(\S.*)",
    re.IGNORECASE | re.MULTILINE,
)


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
    ones, tens = " i si ü ü i sı si i u".split(" "), " u si u ı si ı i i ı".split(" ")
    return f"{n}'{ones[n % 10] or tens[n % 100 // 10] or ('ı' if n == 0 else 'ü' if n % 1000 else 'i')}"


class Fitted(str):
    """A shortened section; ``hidden`` = rules left out of it."""

    hidden = 0


def _is_label(line: str) -> bool:
    return line.rstrip(" *").endswith(":") or bool(re.fullmatch(r"\*\*[^*]+\*\*", line.strip()))


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _leads(item: str) -> bool:
    """Whether a list item ends in a line about the items after it: "- Asla:" or "Bunları yapma" right under an item."""
    before, _, last = item.rpartition("\n")
    if not before or _indent(last):
        return last.rstrip(" *").endswith(":")
    return _is_label(last) or bool(_ENDED_RE.search(before)) and not _ENDED_RE.search(last)


def _sentences(para: list[str], whole: bool) -> list[str]:
    """Rules of a paragraph: its sentences by line; its lines when none ends like a sentence; all of it when in doubt."""
    if whole or any(ln.lstrip()[0] == ">" or _is_label(ln) for ln in para):  # ">": a callout box, title and all
        return ["\n".join(para)]
    ended = any(map(_ENDED_RE.search, para))
    out: list[str] = []
    for line in para:
        if ended:
            starts = bool(out and _ENDED_RE.search(out[-1])) and not _REASON_RE.match(line)
        else:
            starts = bool(out) and out[-1][-1] != "," and not line.lstrip()[0].islower()
        if starts or not out:
            out.append(line)
        else:
            out[-1] += "\n" + line
    return out


def _rules(text: str) -> list[Item]:
    """Every rule of a free-text note with what gives it its meaning: its headings and the line leading its list or table.

    A rule is a list item with what is under it, a table row, or a sentence of a paragraph. In doubt lines are joined.
    A heading with nothing under it is a rule too.
    """
    lines = [ln.rstrip() for ln in _BLOCK_COMMENT_RE.sub("", text).splitlines()]
    out: list[Item] = []
    heads: list[Head] = []
    intro: tuple[Head, ...] = ()  # leads only the open list or table
    para: list[str] = []
    indent = -1  # of the open list item; -1 = none
    table = 0  # 1 = its header is read, 2 = its rows
    whole = gap = unused = False  # whole: the paragraph cannot be split; unused: nothing is under the last heading

    def add(rule: str) -> None:
        nonlocal unused
        out.append((rule, (*heads, *intro)))
        unused = False

    def end_paragraph() -> None:
        nonlocal intro, whole
        intro = ()
        for rule in _sentences(para, whole) if para else []:
            add(rule)
        para.clear()
        whole = False

    def add_head(level: int, no: int, head: str) -> None:
        nonlocal intro, unused
        if unused and heads[-1][0] >= level:
            out.append((heads[-1][2], tuple(heads[:-1])))
        heads[:] = [h for h in heads if h[0] < level] + [(level, no, head)]
        intro, unused = (), True

    def lead(no: int, *more: str) -> None:
        nonlocal intro
        intro = ((_INTRO, no, "\n".join([*(h[2] for h in intro), *more])),)

    for k, (line, fenced) in enumerate(zip(lines, _fence_flags(lines)[0])):
        if not line and not fenced:
            gap = True
            continue
        below = lines[k + 1] if k + 1 < len(lines) else ""
        bullet = None if fenced else _BULLET_RE.match(line)
        head = None if fenced else _HEAD_RE.match(line)
        ruler = not fenced and _RULER_RE.match(line)
        if table and (gap or bullet or fenced):
            table, intro = 0, ()
        header = not fenced and not table and "|" in line and "|" in below and _TABLE_RULE_RE.match(below)
        if indent >= 0 and (fenced or _indent(line) > indent or not (gap or bullet or head or ruler or header)):
            out[-1] = (out[-1][0] + ("\n\n" if gap else "\n") + line, out[-1][1])
        elif fenced:
            para.append(line)
            whole = True
        elif para and not gap and _SETEXT_RE.match(line):
            add_head(1 if line[0] == "=" else 2, k, "\n".join([*para, line]))
            para.clear()
        elif head or ruler:
            end_paragraph()
            if head:
                add_head(len(head.group(1)), k, line)
            else:
                lead(k, line)  # keeps the list below apart from the one above
            indent, table = -1, 0
        elif table:
            if not _TABLE_RULE_RE.match(line):
                if table == 1:
                    lead(k, out.pop()[0])
                table = 2
                add(line)
        elif bullet or header:
            if para:
                intro = ()
                lead(k, *para)
                para.clear()
                whole = False
            elif indent >= 0 and header:
                intro = ()
            elif indent >= 0 and _leads(out[-1][0]):
                lead(k, out.pop()[0])
            indent, table = (_indent(line), 0) if bullet else (-1, 1)
            add(line if bullet else f"{line}\n{below}")
        else:
            if para and gap and _is_label(para[-1]):
                para.append("")
                whole = True
            elif gap:
                end_paragraph()
            para.append(line)
            indent = -1
        gap = False
    end_paragraph()
    if unused:
        out.append((heads[-1][2], tuple(heads[:-1])))
    return out


def _without_reason(rule: str) -> str:
    """The rule without its ``**neden:**`` part, or unchanged where it is not clear that the reason ends there."""
    lines = rule.split("\n")
    kept: list[str] = []
    for line, below, fenced in zip(lines, [*lines[1:], ""], _fence_flags(lines)[0]):
        found = None if fenced else _REASON_RE.search(line)
        if found and line[: found.end(1)].count("`") % 2 == 0:
            own_line = found.start() == 0
            ends = _ENDED_RE.search(found.group(2)) and not (own_line and _indent(below) > _indent(line))
            if (kept or not own_line) and (ends or not below or found.end() < len(line)):
                before = "" if own_line else line[: found.end(1)].rstrip()
                line = f"{before} {line[found.end() :]}".rstrip()
                if not line:
                    continue
        kept.append(line)
    return "\n".join(kept)


def _with_heads(items: Iterable[Item]) -> list[str]:
    lines: list[str] = []
    drawn: set[Head] = set()
    intro: list[Head] = []
    for text, above in items:
        now = [h for h in above if h[0] == _INTRO]
        if lines and now != intro:
            lines.append("")  # the line that led the list above does not lead what follows
        intro = now
        lines.extend(h[2] for h in above if h not in drawn)
        drawn.update(above)
        lines.append(text)
    return lines


def _cut_at_sentence(text: str, limit: int, measure: Measure) -> str:
    cut = _fit_measured(text, limit, measure).removesuffix("…")
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", cut)]
    return cut[: ends[-1]] if ends else cut[:-1] + "…"


def _pick(title: str, items: list[Item], order: Iterable[int], limit: int, measure: Measure, what: str, rel: str) -> str:
    """As many items as fit, tried in *order* and drawn in list order, then the count line.

    A rule that does not fit is passed over, and cut only when it is the whole note. Other items stop at the first that
    does not fit, and show its start while there is room.
    """
    def note(shown: int, how: str = "") -> str:
        return f"({len(items)} {what} {with_suffix(shown)} {how}gösterildi, tamamı: {rel})"

    rules = what == "kuraldan"
    room = limit - measure(f"## {title}\n{note(len(items))}") - 4  # another count can have a longer suffix
    picked: dict[int, Item] = {}
    drawn: set[Head] = set()
    missed: list[int] = []
    for i in order:
        text, above = items[i]
        cost = measure(text) + 1 + sum(measure(h[2]) + (3 if h[0] == _INTRO else 1) for h in set(above) - drawn)
        if cost <= room:
            room -= cost
            picked[i] = items[i]
            drawn.update(above)
        else:
            missed.append(i)
            if not rules:
                break
    shown = len(picked)
    count = note(shown)
    if missed and room > 40 and (len(items) == 1 if rules else not picked or room > limit // 4):
        text = "\n".join(_with_heads([items[missed[0]]]))
        picked[missed[0]] = ((_cut_at_sentence if rules else _fit_measured)(text, room - 11, measure), ())
        if not shown:
            shown, count = 1, note(1, "kesilerek ")
    fitted = Fitted("\n".join([f"## {title}", *_with_heads(picked[i] for i in sorted(picked)), count]))
    fitted.hidden = len(items) - shown if rules else 0
    return fitted if measure(fitted) <= limit else ""


def _fitter(
    title: str, rel: str, full: str, what: str, items: Callable[[], list[Item]],
    order: Callable[[int], Iterable[int]] = range, *, every: Callable[[int], list[str]] | None = None, brief_items: int | None = None,
) -> Fitter:
    """Whole; else all *items* followed by ``every(count)`` (None = no such form); else those that fit."""
    ready: list[Item] = []

    def fit(limit: int, measure: Measure, brief: bool = False) -> str:
        if not brief and measure(full) <= limit:
            return full
        if not ready:
            ready.extend(items())
        if every is not None:
            all_items = "\n".join([f"## {title}", *_with_heads(ready), *every(len(ready))])
            if measure(all_items) <= limit:
                return min(full, all_items, key=measure)
        chosen = list(order(len(ready)))
        return _pick(title, ready, chosen[:brief_items] if brief else chosen, limit, measure, what, rel)

    return fit


def _block(title: str, cleaned: str) -> str:
    return cleaned if cleaned.startswith("## ") else f"## {title}\n{cleaned}"


def _lines(cleaned: str) -> list[Item]:
    return [(ln.rstrip(), ()) for ln in cleaned.splitlines() if ln.strip()]


def text_fitter(title: str, rel: str, cleaned: str) -> Fitter:
    """Whole; else the first lines. It has no brief form: it waits until the others have theirs."""
    return _fitter(title, rel, _block(title, cleaned), "satırdan", lambda: _lines(cleaned), brief_items=0)


def rules_fitter(title: str, rel: str, cleaned: str) -> Fitter:
    """Whole; else without reasons; else the newest rules and a few of the oldest, the middle left out."""
    whole: list[Item] = []
    short: list[Item] = []

    def items() -> list[Item]:
        whole.extend(_rules(cleaned))
        short.extend((_without_reason(text), above) for text, above in whole)
        return short

    def every(count: int) -> list[str]:
        return [f"({count} kuralın hepsi gösterildi, gerekçeler: {rel})"] if short != whole else []

    def order(count: int) -> list[int]:
        return sorted(range(count), key=lambda i: min((count - 1 - i) * 1.5, i * 3 + 2))

    return _fitter(title, rel, _block(title, cleaned), "kuraldan", items, order, every=every)


def _newest_first(title: str, rel: str, cleaned: str) -> tuple[str, Fitter]:
    """The whole text with the newest section on top, and a fitter that keeps the newest sections or last lines."""
    sections = _split_sections(cleaned)[1][::-1]
    full = f"## {title}\n" + ("\n\n".join(sections) or cleaned)
    if sections:
        return full, _fitter(title, rel, full, "bölümden", lambda: [(sec + "\n", ()) for sec in sections], brief_items=1)
    return full, _fitter(title, rel, full, "satırdan", lambda: _lines(cleaned), lambda n: range(n - 1, -1, -1))


def handoff_fitter(title: str, rel: str, cleaned: str) -> Fitter:
    return _newest_first(title, rel, cleaned)[1]


def _topic_lines(cleaned: str) -> list[Item]:
    """One line per open topic, newest first: its name and next step. Subsections are topics of their own."""
    out: list[Item] = []
    for unit in _units(cleaned):
        parts = [part for part in re.split(r"(?m)^(?=###\s)", unit.text) if part.strip()]
        for part in [] if unit.closed else parts[1:] or parts:
            first = part.split("\n", 1)[0]
            step = _NEXT_STEP_RE.search(part)
            if step and step.start() < len(first):
                first = first[: step.start()]
            line = "- " + _fit_text(_line_key(first), _TOPIC_PART_CHARS)
            out.append((line + (f" → {_fit_text(step.group(1).strip(), _TOPIC_PART_CHARS)}" if step else ""), ()))
    return out[::-1]


def topics_fitter(title: str, rel: str, cleaned: str) -> Fitter:
    """Whole; else one line per open topic; a note without topics keeps its newest sections or last lines."""
    full, newest = _newest_first(title, rel, cleaned)
    topics = _topic_lines(cleaned)
    if not topics:
        return newest
    return _fitter(
        title, rel, full, "konudan", lambda: topics,
        every=lambda count: [f"({count} konunun hepsi tek satırla gösterildi, tamamı: {rel})"],
    )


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
