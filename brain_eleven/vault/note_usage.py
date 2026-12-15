"""B33: did the agent use the notes the prompt hook gave it?

UserPromptSubmit gives up to three note excerpts.  Those notes are remembered in the session state
(``hits``: rel path -> title).  On every Stop/SessionEnd only the transcript bytes written since the
previous check are scanned, and a given note counts as

* ``read``  when a later tool call names its path (Read/cat/note-read/MCP ``brain_note_read``), or
* ``cited`` when a later assistant message carries its ``[[link]]``, file name or title.

Each check appends one ``NoteUsage`` row of counts to ``hook_events.jsonl`` (no prompt text, no
paths), and ``rapor`` turns the rows into "given / read / cited".  It is a lower bound: an agent
can act on an excerpt without reading or naming the note.  Everything here is fail-open.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
import unicodedata

from .search_text import normalize_turkish

USAGE_EVENT = "NoteUsage"
MAX_SCAN_BYTES = 2_000_000  # newer bytes than this since the last check: only the newest are scanned
MAX_TRACKED_HITS = 200
MIN_TITLE_CHARS = 8  # (tahmin) shorter titles match too much ordinary text


def remember_prompt_hits(sess: dict[str, Any], hits: list[tuple[str, str]], transcript_path: Any = None) -> None:
    """Record notes the prompt hook just gave (``(rel_path, title)``), oldest first, capped.

    The transcript's current end is kept as the scan start: nothing written before the note was given can
    be a use of it, and the first Stop then reads only the new turn instead of the whole session.
    """
    if isinstance(transcript_path, str) and transcript_path.strip() and sess.get("usage_file") != transcript_path:
        try:
            sess["usage_offset"] = Path(transcript_path).expanduser().stat().st_size
            sess["usage_file"] = str(Path(transcript_path).expanduser())
        except OSError:
            pass
    tracked = sess.get("hits") if isinstance(sess.get("hits"), dict) else {}
    for rel, title in hits:
        if rel not in tracked:
            tracked[rel] = title
    if len(tracked) > MAX_TRACKED_HITS:
        drop = len(tracked) - MAX_TRACKED_HITS
        for rel in list(tracked)[:drop]:
            tracked.pop(rel, None)
        sess["hits_reported"] = max(0, int(sess.get("hits_reported") or 0) - drop)
    sess["hits"] = tracked


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text.replace("\\", "/")).casefold()


def _read_new_bytes(path: Path, offset: int) -> tuple[str, int]:
    """Text appended since *offset* (whole lines only) and the offset to resume from next time."""
    size = path.stat().st_size
    if offset < 0 or offset > size:
        offset = 0  # rewritten or replaced
    if size == offset:
        return "", offset
    with path.open("rb") as fh:
        start = max(offset, size - MAX_SCAN_BYTES)
        fh.seek(start)
        raw = fh.read(size - start)
    if start > offset:
        cut = raw.find(b"\n")
        raw = raw[cut + 1 :] if cut >= 0 else b""
    last_nl = raw.rfind(b"\n")
    if last_nl < 0:
        return "", start if start > offset else offset
    consumed = raw[: last_nl + 1]
    return consumed.decode("utf-8", errors="replace"), size - (len(raw) - (last_nl + 1))


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _assistant_parts(raw_text: str) -> tuple[list[str], list[str]]:
    """``(tool_inputs, assistant_texts)`` from Claude Code or Codex transcript lines."""
    tool_inputs: list[str] = []
    texts: list[str] = []
    for line in raw_text.splitlines():
        line = line.strip()
        if not line or ('"assistant"' not in line and '"function_call"' not in line and '"custom_tool_call"' not in line):
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        payload = entry.get("payload")
        if entry.get("type") == "response_item" and isinstance(payload, dict):  # Codex rollout
            ptype = payload.get("type")
            if ptype in ("function_call", "custom_tool_call"):
                tool_inputs.extend(_strings(payload.get("arguments") if ptype == "function_call" else payload.get("input")))
            elif ptype == "message" and payload.get("role") == "assistant":
                for blk in payload.get("content") or []:
                    if isinstance(blk, dict) and blk.get("type") == "output_text":
                        texts.append(str(blk.get("text") or ""))
            continue
        if entry.get("type") != "assistant":
            continue
        msg = entry.get("message") if isinstance(entry.get("message"), dict) else {}
        content = msg.get("content")
        if isinstance(content, str):
            texts.append(content)
            continue
        for blk in content or []:
            if not isinstance(blk, dict):
                continue
            if blk.get("type") == "text":
                texts.append(str(blk.get("text") or ""))
            elif blk.get("type") == "tool_use":
                tool_inputs.extend(_strings(blk.get("input")))
    return tool_inputs, texts


def _match_usage(rel: str, title: str, tool_blob: str, text_blob: str, text_norm: str) -> str | None:
    rel_fold = _fold(rel)
    stem_path = rel_fold[:-3] if rel_fold.endswith(".md") else rel_fold
    stem = stem_path.rsplit("/", 1)[-1]
    if stem_path and stem_path in tool_blob:
        return "read"
    if len(stem) >= MIN_TITLE_CHARS and stem in tool_blob:
        return "read"
    if f"[[{stem_path}" in text_blob or rel_fold in text_blob:
        return "cited"
    if len(stem) >= MIN_TITLE_CHARS and (f"[[{stem}" in text_blob or f"{stem}.md" in text_blob):
        return "cited"
    title_norm = normalize_turkish(title or "")
    if len(title_norm) >= MIN_TITLE_CHARS and title_norm in text_norm:
        return "cited"
    return None


def track_note_usage(sess: dict[str, Any], transcript_path: Any) -> dict[str, int] | None:
    """Update *sess* from new transcript lines. Returns counts to log, or ``None`` when nothing changed."""
    hits = sess.get("hits") if isinstance(sess.get("hits"), dict) else {}
    if not hits:
        return None
    used = sess.get("hits_used") if isinstance(sess.get("hits_used"), dict) else {}
    reported = int(sess.get("hits_reported") or 0)
    given_new = max(0, len(hits) - reported)
    pending = {rel: title for rel, title in hits.items() if rel not in used}

    read_new = cited_new = 0
    if pending and isinstance(transcript_path, str) and transcript_path.strip():
        t_path = Path(transcript_path).expanduser()
        if t_path.is_file():
            if sess.get("usage_file") != str(t_path):
                sess["usage_file"] = str(t_path)
                sess["usage_offset"] = 0
            new_text, new_offset = _read_new_bytes(t_path, int(sess.get("usage_offset") or 0))
            sess["usage_offset"] = new_offset
            if new_text:
                tool_inputs, texts = _assistant_parts(new_text)
                tool_blob = _fold("\n".join(tool_inputs))
                text_blob = _fold("\n".join(texts))
                text_norm = normalize_turkish("\n".join(texts)) if texts else ""
                for rel, title in pending.items():
                    kind = _match_usage(rel, title, tool_blob, text_blob, text_norm)
                    if kind:
                        used[rel] = kind
                        if kind == "read":
                            read_new += 1
                        else:
                            cited_new += 1
    sess["hits_used"] = used
    sess["hits_reported"] = len(hits)
    if not (given_new or read_new or cited_new):
        return None
    return {"given": given_new, "read": read_new, "cited": cited_new}


def usage_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    given = sum(int(r.get("given") or 0) for r in rows)
    read = sum(int(r.get("read") or 0) for r in rows)
    cited = sum(int(r.get("cited") or 0) for r in rows)
    return {
        "given": given,
        "read": read,
        "cited": cited,
        "used_rate": round((read + cited) / given, 4) if given else 0.0,
    }
