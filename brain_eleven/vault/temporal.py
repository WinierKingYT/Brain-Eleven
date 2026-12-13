"""Relative date expressions in a search query ("dün", "geçen hafta", "son oturum" ...).

``parse_temporal(query, today)`` returns the date range a Turkish time phrase points to, plus the folded words
that made it, so search can drop them from the term query and favour dated notes (``Sonuçlar/``) inside the
range. Returns ``None`` when the query has no time phrase; search then behaves exactly as before.

``today`` defaults to ``date.today()``; evals pin it per case with ``fixed_today``.
"""

from __future__ import annotations

import contextlib
import contextvars
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Iterator

from .search_text import normalize_turkish

_TODAY: contextvars.ContextVar[date | None] = contextvars.ContextVar("brain_eleven_today", default=None)


def current_today() -> date:
    pinned = _TODAY.get()
    return pinned if pinned is not None else date.today()


@contextlib.contextmanager
def fixed_today(value: date | str | None) -> Iterator[None]:
    """Pin "today" for temporal parsing (evals/tests). ``None`` leaves the real date."""
    if value is None or value == "":
        yield
        return
    day = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
    token = _TODAY.set(day)
    try:
        yield
    finally:
        _TODAY.reset(token)


@dataclass(frozen=True)
class TemporalSpan:
    start: date
    end: date
    kind: str  # "range" or "last_session"
    words: frozenset[str] = field(default_factory=frozenset)

    def contains(self, day: date | None) -> bool:
        return day is not None and self.start <= day <= self.end


# folded (normalize_turkish) phrases; longer phrases first so "en son oturum" wins over "son"
_LAST_SESSION_RE = re.compile(r"\b(?:en\s+)?son\s+(?:oturum\w*|seans\w*|calisma\w*)")
_DAY_WORDS: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"\b(?:evvelsi|onceki)\s+gun\w*"), 2),
    (re.compile(r"\bdun(?:ku|kun|den|e)?\b"), 1),
    (re.compile(r"\bbugun(?:ku|kun|den|e)?\b"), 0),
)
_N_DAYS_AGO_RE = re.compile(r"\b(\d{1,2})\s+gun\s+once\w*")
_WEEK_RE = re.compile(r"\b(bu|gecen|gectigimiz)\s+hafta\w*")
_MONTH_RE = re.compile(r"\b(bu|gecen|gectigimiz)\s+ay(?:ki|in|da|a)?\b")
_ISO_RE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")


def _words(match_text: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w+", match_text))


def parse_temporal(query: str, today: date | None = None) -> TemporalSpan | None:
    """Return the date range named by the first time phrase in *query*, or ``None``."""
    if not query or not query.strip():
        return None
    day0 = today or current_today()
    text = normalize_turkish(query)

    m = _LAST_SESSION_RE.search(text)
    if m:
        return TemporalSpan(day0 - timedelta(days=30), day0, "last_session", _words(m.group(0)))
    m = _ISO_RE.search(text)
    if m:
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            d = None
        if d is not None:
            return TemporalSpan(d, d, "range", _words(m.group(0)))
    m = _N_DAYS_AGO_RE.search(text)
    if m:
        d = day0 - timedelta(days=int(m.group(1)))
        return TemporalSpan(d, d, "range", _words(m.group(0)))
    for rx, back in _DAY_WORDS:
        m = rx.search(text)
        if m:
            d = day0 - timedelta(days=back)
            return TemporalSpan(d, d, "range", _words(m.group(0)))
    m = _WEEK_RE.search(text)
    if m:
        monday = day0 - timedelta(days=day0.weekday())
        if m.group(1) == "bu":
            return TemporalSpan(monday, day0, "range", _words(m.group(0)))
        # "geçen hafta" is used loosely: previous calendar week or the last seven days, whichever starts earlier
        start = min(monday - timedelta(days=7), day0 - timedelta(days=7))
        return TemporalSpan(start, day0 - timedelta(days=1), "range", _words(m.group(0)))
    m = _MONTH_RE.search(text)
    if m:
        first = day0.replace(day=1)
        if m.group(1) == "bu":
            return TemporalSpan(first, day0, "range", _words(m.group(0)))
        prev_last = first - timedelta(days=1)
        return TemporalSpan(prev_last.replace(day=1), prev_last, "range", _words(m.group(0)))
    return None


_FILE_DATE_RE = re.compile(r"(?:^|/)(20\d{2}-\d{2}-\d{2})")


def note_date(rel_path: str, frontmatter: dict[str, Any] | None) -> date | None:
    """A note's own date: ``created_at``/``date`` frontmatter, else a ``YYYY-MM-DD`` file-name prefix.

    File modification time is never used: copies and checkouts change it.
    """
    fm = frontmatter or {}
    for key in ("created_at", "date"):
        raw = fm.get(key)
        if raw:
            if isinstance(raw, datetime):
                return raw.date()
            if isinstance(raw, date):
                return raw
            try:
                return date.fromisoformat(str(raw).strip()[:10])
            except ValueError:
                pass
    m = _FILE_DATE_RE.search(rel_path.replace("\\", "/"))
    if m:
        try:
            return date.fromisoformat(m.group(1))
        except ValueError:
            return None
    return None


def strip_temporal_tokens(tokens: list[str], span: TemporalSpan | None) -> list[str]:
    """Drop the query tokens that only carry the time phrase."""
    if span is None:
        return tokens
    return [t for t in tokens if normalize_turkish(t) not in span.words]
