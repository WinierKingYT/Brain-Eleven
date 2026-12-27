"""Which parts of a note a session was already handed, so a later message can bring the parts it was not.

Kept in the session state as ``{note path: {"sha", "pieces", "cuts", "essence"}}``: numbers of whole pieces (sentences,
list items, table rows) of the note's secret-free text at that SHA, and digests of excerpts that could only show a cut
piece. No note text is stored. It says what the hook printed, not that the host passed it on or the model read it.
"""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
import hashlib
import re
from typing import Any

from .index import _excerpt_pieces, _scrub_secret_lines

MAX_PIECES = 3000  # (tahmin) over all notes of one session; the longest unused notes are forgotten first
MAX_NOTES = 100
MAX_CUTS = 8


def _flat(text: str) -> str:
    return " ".join(text.split())


@lru_cache(maxsize=8)
def _pieces(body: str) -> tuple[str, ...]:
    found = _excerpt_pieces(_scrub_secret_lines(body, mark_gaps=True), 700)
    return tuple(_flat(text) for _, text in found if not re.match(r"#{1,6}\s", text))


def _digest(text: str) -> str:
    return hashlib.sha256(_flat(text).encode("utf-8", "replace")).hexdigest()[:16]


def given_record(given: dict[str, Any], rel_path: str, sha: str) -> dict[str, Any]:
    """The note's record, or an empty one when the note changed (or an older version wrote the state)."""
    rec = given.get(rel_path)
    return rec if isinstance(rec, dict) and rec.get("sha") == sha else {}


def given_pieces(given: dict[str, Any], rel_path: str, sha: str, body: str) -> set[str]:
    """Texts of the note's pieces already given at this SHA."""
    numbers = given_record(given, rel_path, sha).get("pieces")
    if not numbers:
        return set()
    pieces = _pieces(body)
    return {pieces[n] for n in numbers if n < len(pieces)}


def was_cut_excerpt(given: dict[str, Any], rel_path: str, sha: str, excerpt: str) -> bool:
    return _digest(excerpt) in given_record(given, rel_path, sha).get("cuts", [])


def record_given(given: dict[str, Any], rel_path: str, sha: str, body: str, text: str, *, whole: bool = False, essence: bool = False) -> None:
    """Note what *text*, as finally printed, holds of the note. *whole*: the excerpt was not shortened after it was made."""
    old = given_record(given, rel_path, sha)
    pieces = _pieces(body)
    seen = set(old.get("pieces", []))
    before = len(seen)
    flat = _flat(text)
    # Longest first, each taken out when found: "- Süre 5" is no part of a printed "- Süre 5.5 saniye".
    for piece, count in sorted(Counter(pieces).items(), key=lambda item: -len(item[0])):
        if piece not in flat:
            continue
        flat, found = re.subn(rf"(?<!\w){re.escape(piece)}(?!\w)", "\0", flat)
        if found >= count:  # a text the note holds twice counts only when both were printed
            seen.update(n for n, other in enumerate(pieces) if other == piece)
    cuts = list(old.get("cuts", []))
    if whole and len(seen) == before:
        cuts = [*cuts, _digest(text)][-MAX_CUTS:]
    given.pop(rel_path, None)
    given[rel_path] = {"sha": sha, "pieces": sorted(seen), "cuts": cuts, "essence": essence or bool(old.get("essence"))}
    while len(given) > 1 and (
        len(given) > MAX_NOTES or sum(len(rec["pieces"]) for rec in given.values() if isinstance(rec, dict)) > MAX_PIECES
    ):
        del given[next(iter(given))]
