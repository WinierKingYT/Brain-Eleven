"""Pure-stdlib YAML/JSON frontmatter parser, renderer, and wikilink extractor."""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import unquote

_FENCED_CODE = re.compile(r"(```|~~~)[\s\S]*?\1", re.MULTILINE)
_INLINE_CODE = re.compile(r"(`+)[^\n]*?\1")
_WIKILINK = re.compile(r"\[\[([^\]\n]+)\]\]")
_EMBED_WIKILINK = re.compile(r"!\[\[([^\]\n]+)\]\]")
_PLAIN_WIKILINK = re.compile(r"(?<!!)\[\[([^\]\n]+)\]\]")
_MD_LINK = re.compile(r"(?<!!)\[[^\]\n]*\]\(([^)\n]+)\)")
_URI_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_H1 = re.compile(r"^\s*#\s+(.+?)\s*$", re.MULTILINE)
_YAML_KEY = re.compile(r"^([^\s:#][^:\n]*?)\s*:\s*(.*)$")
_OPEN_FENCE = re.compile(r"^---(json)?[ \t]*\n")
_CLOSE_FENCE = re.compile(r"\n---[ \t]*(?:\n|$)")
_TRACE_ID_RE = re.compile(r"tr-(\d{8})-[0-9a-fA-F]{8}")


_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")


def decode_note_bytes(raw: bytes) -> str:
    """Decode a vault note without raising: UTF-16 when it starts with a UTF-16 BOM, else UTF-8 (BOM optional).

    Bytes that are not valid in that encoding become U+FFFD, so one note saved by another editor
    (Windows Notepad "Unicode", Turkish ANSI cp1254) cannot stop a listing, the index or a hook.
    """
    if raw[:2] in _UTF16_BOMS:
        return raw.decode("utf-16", errors="replace")
    return raw.decode("utf-8-sig", errors="replace")


def read_note_text(path: str | Path) -> str:
    """Read a vault note as text with :func:`decode_note_bytes`; only ``OSError`` can escape."""
    return decode_note_bytes(Path(path).read_bytes())


def _strip_bom_and_crlf(text: str) -> str:
    if text.startswith("\ufeff"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _strip_inline_comment(raw: str) -> str:
    quote: str | None = None
    escaped = False
    for idx, ch in enumerate(raw):
        if escaped:
            escaped = False
            continue
        if quote == '"' and ch == "\\":
            escaped = True
            continue
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
        elif ch == "#" and (idx == 0 or raw[idx - 1].isspace()):
            return raw[:idx].rstrip()
    return raw.strip()


def _unquote(raw: str) -> str:
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        inner = raw[1:-1]
        if raw[0] == '"':
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
        else:
            inner = inner.replace("''", "'")
        return inner
    return raw


def _parse_scalar(raw: str) -> Any:
    text = _strip_inline_comment(raw)
    if text == "" or text in ("null", "Null", "NULL", "~"):
        return None
    if text in ("true", "True", "TRUE"):
        return True
    if text in ("false", "False", "FALSE"):
        return False
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        items: list[Any] = []
        current: list[str] = []
        quote: str | None = None
        escaped = False
        for ch in inner:
            if escaped:
                current.append(ch)
                escaped = False
            elif quote == '"' and ch == "\\":
                current.append(ch)
                escaped = True
            elif quote:
                current.append(ch)
                if ch == quote:
                    quote = None
            elif ch in ("'", '"'):
                quote = ch
                current.append(ch)
            elif ch == ",":
                item_str = "".join(current).strip()
                if item_str:
                    items.append(_parse_scalar(item_str))
                current = []
            else:
                current.append(ch)
        tail = "".join(current).strip()
        if tail:
            items.append(_parse_scalar(tail))
        return items
    if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
        return _unquote(text)
    if re.fullmatch(r"-?(?:0|[1-9]\d*)", text):
        try:
            return int(text)
        except ValueError:
            return text
    if re.fullmatch(r"-?(?:0|[1-9]\d*)\.\d+", text):
        try:
            return float(text)
        except ValueError:
            return text
    return text


def _parse_yaml_block(block: str) -> dict[str, Any]:
    data: dict[str, Any] = {}
    lines = block.split("\n")
    idx = 0
    while idx < len(lines):
        raw_line = lines[idx]
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue
        match = _YAML_KEY.match(raw_line)
        if not match or raw_line[0].isspace():
            idx += 1
            continue
        key, val_raw = match.group(1).strip(), match.group(2).strip()
        if val_raw in ("|", "|-", ">", ">-"):
            block_lines: list[str] = []
            idx += 1
            while idx < len(lines) and (lines[idx].startswith((" ", "\t")) or lines[idx].strip() == ""):
                block_lines.append(lines[idx].lstrip())
                idx += 1
            joiner = "\n" if val_raw.startswith("|") else " "
            data[key] = joiner.join(block_lines).strip()
            continue
        if val_raw == "":
            idx += 1
            list_items: list[Any] = []
            nested: dict[str, Any] = {}
            while idx < len(lines):
                nxt = lines[idx]
                if not nxt.strip() or nxt.strip().startswith("#"):
                    idx += 1
                    continue
                if re.match(r"^\s*-\s+", nxt):
                    item_raw = re.sub(r"^\s*-\s+", "", nxt, count=1)
                    list_items.append(_parse_scalar(item_raw))
                    idx += 1
                    continue
                if nxt[0].isspace():
                    sub_match = _YAML_KEY.match(nxt.lstrip())
                    if sub_match:
                        nested[sub_match.group(1).strip()] = _parse_scalar(sub_match.group(2))
                    idx += 1
                    continue
                break
            if list_items:
                data[key] = list_items
            elif nested:
                data[key] = nested
            else:
                data[key] = None
            continue
        data[key] = _parse_scalar(val_raw)
        idx += 1
    return data


def parse_note(text: str) -> tuple[dict[str, Any], str]:
    """Parse YAML or JSON frontmatter and return ``(frontmatter, body)``."""
    clean = _strip_bom_and_crlf(text)
    open_match = _OPEN_FENCE.match(clean)
    if not open_match:
        return {}, clean

    is_json_fence = bool(open_match.group(1))
    start_idx = open_match.end()
    search_pos = start_idx - 1
    end_match = None
    while True:
        candidate = _CLOSE_FENCE.search(clean, search_pos)
        if not candidate:
            break
        block_preview = clean[start_idx : candidate.start()].strip()
        if is_json_fence or block_preview.startswith("{"):
            try:
                parsed_try = json.loads(block_preview)
                if isinstance(parsed_try, dict):
                    end_match = candidate
                    break
            except json.JSONDecodeError:
                search_pos = candidate.start() + 1
                continue
        end_match = candidate
        break

    if not end_match:
        return {}, clean

    block = clean[start_idx : end_match.start()]
    body = clean[end_match.end() :]
    if body.startswith("\n"):
        body = body[1:]

    stripped_block = block.strip()
    if is_json_fence or stripped_block.startswith("{"):
        try:
            parsed = json.loads(stripped_block)
            if isinstance(parsed, dict):
                return parsed, body
        except json.JSONDecodeError:
            if is_json_fence:
                return {}, clean
    return _parse_yaml_block(block), body


def _format_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value).replace("\r\n", "\n").replace("\r", " ")
    needs_quote = (
        text == ""
        or any(ch in text for ch in (":", "#", "[", "]", "{", "}", "\n", '"'))
        or text.strip() != text
        or text.startswith(("'", "|", ">", "&", "*", "!", "%", "@"))
        or text.lower() in ("true", "false", "null", "~")
        or bool(re.fullmatch(r"-?\d+(?:\.\d+)?", text))
    )
    if needs_quote:
        escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
        return f'"{escaped}"'
    return text


def render_note(frontmatter: dict[str, Any] | None, body: str) -> str:
    """Render frontmatter + Markdown body with clean YAML properties."""
    clean_body = _strip_bom_and_crlf(body).lstrip("\n")
    if not frontmatter:
        return clean_body.rstrip("\n") + "\n" if clean_body else ""
    lines = ["---"]
    for key, value in frontmatter.items():
        if isinstance(value, list):
            if not value:
                lines.append(f"{key}: []")
            else:
                lines.append(f"{key}:")
                for item in value:
                    lines.append(f"  - {_format_scalar(item)}")
        elif isinstance(value, dict):
            lines.append(f"{key}:")
            for sub_k, sub_v in value.items():
                lines.append(f"  {sub_k}: {_format_scalar(sub_v)}")
        else:
            lines.append(f"{key}: {_format_scalar(value)}")
    lines.append("---")
    if clean_body:
        return "\n".join(lines) + "\n\n" + clean_body.rstrip("\n") + "\n"
    return "\n".join(lines) + "\n"


def extract_wikilinks(text: str) -> list[str]:
    """Extract Obsidian ``[[wikilink]]`` targets outside code blocks."""
    cleaned = _FENCED_CODE.sub("", _strip_bom_and_crlf(text))
    cleaned = _INLINE_CODE.sub("", cleaned)
    seen: set[str] = set()
    links: list[str] = []
    for match in _WIKILINK.finditer(cleaned):
        raw = match.group(1).split("|", 1)[0].split("#", 1)[0].strip()
        if raw and raw not in seen:
            seen.add(raw)
            links.append(raw)
    return links


def _scan_links_in_text(text: str, *, allow_fences: bool, out: list[tuple[str, str]], seen: set[tuple[str, str]]) -> None:
    cleaned = _strip_bom_and_crlf(text or "")
    if allow_fences:
        cleaned = _FENCED_CODE.sub("", cleaned)
        cleaned = _INLINE_CODE.sub("", cleaned)
    for regex, kind in ((_EMBED_WIKILINK, "embed"), (_PLAIN_WIKILINK, "wikilink")):
        for match in regex.finditer(cleaned):
            raw = match.group(1).split("|", 1)[0].split("#", 1)[0].replace("\\", "/").strip()
            if raw and (raw, kind) not in seen:
                seen.add((raw, kind))
                out.append((raw, kind))
    for match in _MD_LINK.finditer(cleaned):
        dest = match.group(1).strip()
        if dest.startswith("<") and dest.endswith(">"):
            dest = dest[1:-1].strip()
        dest = dest.split("#", 1)[0].split("?", 1)[0].strip()
        if not dest or _URI_SCHEME_RE.match(dest):
            continue
        dest = unquote(dest).replace("\\", "/").strip()
        if not dest.lower().endswith(".md"):
            continue
        if (dest, "markdown") not in seen:
            seen.add((dest, "markdown"))
            out.append((dest, "markdown"))


def _iter_fm_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        items: list[str] = []
        for elem in value:
            items.extend(_iter_fm_strings(elem))
        return items
    if isinstance(value, dict):
        items = []
        for sub in value.values():
            items.extend(_iter_fm_strings(sub))
        return items
    return []


def extract_links(frontmatter: dict[str, Any] | None, body: str) -> list[tuple[str, str]]:
    """Extract wikilinks, embeds, and local ``.md`` Markdown links from frontmatter + body."""
    seen: set[tuple[str, str]] = set()
    out: list[tuple[str, str]] = []
    if frontmatter:
        for text in _iter_fm_strings(frontmatter):
            _scan_links_in_text(text, allow_fences=False, out=out, seen=seen)
    _scan_links_in_text(body or "", allow_fences=True, out=out, seen=seen)
    return out


def extract_title(rel_path: str, frontmatter: dict[str, Any], body: str) -> str:
    """Determine note title from frontmatter, first H1 heading, or filename."""
    fm_title = frontmatter.get("title")
    if isinstance(fm_title, str) and fm_title.strip():
        return fm_title.strip()
    cleaned_body = _FENCED_CODE.sub("", _strip_bom_and_crlf(body or ""))
    h1 = _H1.search(cleaned_body)
    if h1:
        return h1.group(1).strip()
    return Path(rel_path).stem


def relation_links(values: Any) -> list[str]:
    """B9: normalize `yerine` / `dayanir` targets (``Not``, ``[[Not]]`` or a list) to ``["[[Not]]", ...]``."""
    items = values if isinstance(values, list) else [values]
    out: list[str] = []
    for item in items:
        if not isinstance(item, str):
            continue
        clean = item.strip()
        if clean.startswith("[[") and clean.endswith("]]"):
            clean = clean[2:-2].strip()
        clean = clean.removesuffix(".md").strip()
        if not clean or "\n" in clean or "[" in clean or "]" in clean:
            continue
        link = f"[[{clean}]]"
        if link not in out:
            out.append(link)
    return out


# 2.9.0: whose word a note is (frontmatter ``soz``). No field means nobody said; nothing is guessed.
SOZ_LABELS: dict[str, str] = {
    "eleven-karar": "Eleven'ın kararı",
    "eleven-fikir": "Eleven'ın fikri",
    "ajan": "ajanın çıkarımı",
}
SOZ_DECISION = "eleven-karar"


def validate_soz(value: Any) -> str:
    """Return a clean ``soz`` value; empty means not stated, anything unknown is refused."""
    if value is None:
        return ""
    clean = value.strip().lower() if isinstance(value, str) else None
    if clean == "":
        return ""
    if clean not in SOZ_LABELS:
        raise ValueError(f"soz must be one of {', '.join(SOZ_LABELS)}; got {value!r}")
    return clean


def note_soz(frontmatter: Any) -> str:
    """The note's ``soz``, or ``""`` when missing or not a known value (hand-edited notes never raise)."""
    try:
        return validate_soz(frontmatter.get("soz")) if isinstance(frontmatter, dict) else ""
    except ValueError:
        return ""


def soz_suffix(soz: str) -> str:
    """Text added after a note's heading in agent context; empty when nobody said whose word it is."""
    return f" · {SOZ_LABELS[soz]}" if soz in SOZ_LABELS else ""


UNTRUSTED_LABEL = "(dış kaynak, doğrulanmadı)"


def is_untrusted(rel_path: str, frontmatter: Any) -> bool:
    """True for captured outside text: `trust: untrusted`, or an inbox note without exactly `trust: trusted`."""
    folded = str(rel_path).replace("\\", "/").casefold()
    if folded.startswith("gelen/ekler/"):  # a copied file: its frontmatter is outside text too
        return True
    trust = frontmatter.get("trust") if isinstance(frontmatter, dict) else None
    if folded.startswith("gelen/"):
        return trust != "trusted"
    return "untrusted" in (str(v).strip().lower() for v in (trust if isinstance(trust, list) else [trust]))


def escape_headings(text: str) -> str:
    """Outside text for agent output: a line starting with ``#`` must not look like the heading of another note."""
    return re.sub(r"^(\s*)#", r"\1\\#", text, flags=re.MULTILINE)


def label_untrusted(text: str, rel_path: str, frontmatter: Any) -> str:
    """*text* (a title or a summary line) with the outside-source label when the note is untrusted."""
    return f"{' '.join(text.split())} {UNTRUSTED_LABEL}" if is_untrusted(rel_path, frontmatter) else text


def soz_section_line(note_value: str, added: str) -> str:
    """List line for text added to a note whose own ``soz`` differs, so the note's label doesn't cover it."""
    if added == note_value:
        return ""
    return f"- Söz: {SOZ_LABELS.get(added, 'belirtilmedi')}"


DESCRIPTION_MAX_CHARS = 160
_HEADING_OR_RULE = re.compile(r"^\s*(#{1,6}\s|[-*_]{3,}\s*$|>|\||<!--)")
_LIST_MARK = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?")


def validate_description(value: Any) -> str:
    """B7: one-line note description, at most ``DESCRIPTION_MAX_CHARS`` characters (empty allowed)."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("description must be a string")
    clean = value.strip()
    if "\n" in clean or "\r" in clean:
        raise ValueError("description must be a single line")
    if len(clean) > DESCRIPTION_MAX_CHARS:
        raise ValueError(f"description is {len(clean)} characters; max {DESCRIPTION_MAX_CHARS}")
    return clean


def note_description(frontmatter: dict[str, Any] | None) -> str:
    """Return the frontmatter ``description`` as one clean line (hand-edited notes are trimmed, never rejected)."""
    raw = (frontmatter or {}).get("description")
    if not isinstance(raw, str):
        return ""
    line = " ".join(raw.split())
    if len(line) > DESCRIPTION_MAX_CHARS:
        line = line[: DESCRIPTION_MAX_CHARS - 1].rstrip() + "…"
    return line


def first_meaningful_sentence(body: str, max_chars: int = DESCRIPTION_MAX_CHARS) -> str:
    """First prose line of *body* (no headings, code, tables, quotes), cut at the first sentence end."""
    cleaned = _FENCED_CODE.sub("", _strip_bom_and_crlf(body or ""))
    for raw in cleaned.split("\n"):
        if not raw.strip() or _HEADING_OR_RULE.match(raw):
            continue
        line = " ".join(_LIST_MARK.sub("", raw).split())
        if len(line) < 3:
            continue
        match = re.search(r"[.!?](\s|$)", line)
        if match:
            line = line[: match.end()].strip()
        if len(line) > max_chars:
            line = line[: max_chars - 1].rstrip() + "…"
        return line
    return ""


def validate_trace_id(value: str) -> str:
    """Validate and normalize a ``tr-<YYYYMMDD>-<8 hex>`` orchestration trace id."""
    if not isinstance(value, str):
        raise ValueError(f"Invalid trace_id {value!r}; expected format tr-<YYYYMMDD>-<8 hex>")
    raw = value.strip()
    match = _TRACE_ID_RE.fullmatch(raw)
    if not match:
        raise ValueError(f"Invalid trace_id {value!r}; expected format tr-<YYYYMMDD>-<8 hex>")
    try:
        datetime.strptime(match.group(1), "%Y%m%d")
    except ValueError as exc:
        raise ValueError(f"Invalid trace_id {value!r}; expected format tr-<YYYYMMDD>-<8 hex>") from exc
    return raw


def resolve_trace_id(trace_id: str | None) -> str | None:
    """Resolve an explicit CLI/API ``trace_id`` or fall back to ``ORCHESTRA_TRACE_ID``."""
    if trace_id is not None:
        return validate_trace_id(trace_id)
    env_val = os.environ.get("ORCHESTRA_TRACE_ID")
    if env_val is None or env_val == "":
        return None
    return validate_trace_id(env_val)
