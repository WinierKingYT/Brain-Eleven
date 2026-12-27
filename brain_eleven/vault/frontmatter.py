"""Pure-stdlib YAML/JSON frontmatter parser, renderer, and wikilink extractor."""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import unquote

from brain_eleven.runtime.capture_safety import has_secret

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

    Text whose non-ASCII bytes are mostly not UTF-8 is read as Turkish ANSI (cp1254). Other invalid bytes become
    U+FFFD, so one note saved by another editor cannot stop a listing, the index or a hook.
    """
    if raw[:2] in _UTF16_BOMS:
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("utf-8-sig", errors="replace")
    bad = text.count("\ufffd")
    if b"\0" not in raw and 2 * bad > sum(ch > "\x7f" for ch in text):
        try:
            return raw.decode("cp1254")
        except UnicodeDecodeError:
            pass
    return text


def note_readings(raw: bytes) -> list[str]:
    """Every text a secret scan must search: a file that mixes UTF-8 and ANSI lines hides one kind in each reading."""
    texts = [decode_note_bytes(raw)]
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        if raw[:2] not in _UTF16_BOMS:
            texts += [raw.decode("utf-8", errors="replace"), raw.decode("cp1254", errors="replace")]
    return list(dict.fromkeys(texts))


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


def _flow_list(lines: list[str], idx: int, val: str) -> tuple[str, int]:
    """*val* and the next index; a ``[`` list that ends on a later line comes back joined into one line."""
    text = ""
    for end in range(idx, len(lines) if val.startswith("[") else idx):
        part = lines[end] if end > idx else val
        if end > idx and part.strip() and not part[0].isspace() and not part.startswith("]"):
            break
        text = f"{text} {_strip_inline_comment(part)}".strip()
        if text.endswith("]"):
            return text, end + 1
    return val, idx + 1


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
        if _strip_inline_comment(val_raw) == "":
            idx += 1
            list_items: list[Any] = []
            nested: dict[str, Any] = {}
            while idx < len(lines):
                nxt = lines[idx]
                if nxt.strip() in ("", "-") or nxt.strip().startswith("#"):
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
        val_raw, idx = _flow_list(lines, idx, val_raw)
        data[key] = _parse_scalar(val_raw)
    return data


def _find_fences(clean: str) -> tuple[re.Match[str], re.Match[str]] | None:
    """The opening and closing frontmatter fence of LF text, or None."""
    open_match = _OPEN_FENCE.match(clean)
    if not open_match:
        return None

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

    return (open_match, end_match) if end_match else None


def split_note(text: str) -> tuple[str, str]:
    """``(frontmatter block with both fences, rest)`` of LF text, both verbatim; no block gives ``("", text)``."""
    fences = _find_fences(text)
    return (text[: fences[1].end()], text[fences[1].end() :]) if fences else ("", text)


def parse_note(text: str) -> tuple[dict[str, Any], str]:
    """Parse YAML or JSON frontmatter and return ``(frontmatter, body)``."""
    clean = _strip_bom_and_crlf(text)
    fences = _find_fences(clean)
    if not fences:
        return {}, clean
    open_match, end_match = fences
    is_json_fence = bool(open_match.group(1))
    start_idx = open_match.end()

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
        or any(ch in text for ch in (":", "#", "[", "]", "{", "}", "\n", "\t", '"'))
        or text.strip() != text
        or text.startswith(("'", "|", ">", "&", "*", "!", "%", "@", "`", "- ", "? ", ","))
        or text.lower() in ("true", "false", "null", "~", "-", "?")
        or bool(re.fullmatch(r"-?\d+(?:\.\d+)?", text))
    )
    if needs_quote:
        escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
        return f'"{escaped}"'
    return text


def _render_key(key: str, value: Any) -> list[str]:
    if isinstance(value, list):
        return [f"{key}:", *(f"  - {_format_scalar(item)}" for item in value)] if value else [f"{key}: []"]
    if isinstance(value, dict):
        return [f"{key}:", *(f"  {sub_k}: {_format_scalar(sub_v)}" for sub_k, sub_v in value.items())]
    return [f"{key}: {_format_scalar(value)}"]


class FrontmatterEditError(ValueError):
    """Raised when a frontmatter field cannot be changed without touching something else."""

    def __init__(self, key: str, why: str):
        super().__init__(f"Frontmatter field {key!r} was not changed: {why}. Nothing was written; edit that text with replace_old/replace_new.")


_SIMPLE_VALUE = r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|(?![-?]\s|[\[{&*!|>"'%@`#])(?:(?!:\s|\s#).)*[^\s:])"""
_SIMPLE_ITEM = re.compile(rf"(\s*)-(?:\s+{_SIMPLE_VALUE})?\s*")
_SIMPLE_FIELD = re.compile(rf"(\s+)[^\s:#\-\"'\[{{&*!][^:\n]*:\s+{_SIMPLE_VALUE}\s*")
_BLOCK_SCALAR = re.compile(r"[|>][-+0-9]{0,2}")


def _one_line(value: Any) -> Any:
    """*value* as it is written: a line break in a text becomes a space."""
    if isinstance(value, list):
        return [_one_line(item) for item in value]
    if isinstance(value, dict):
        return {key: _one_line(item) for key, item in value.items()}
    return re.sub(r"\r\n|\r|\n", " ", value) if isinstance(value, str) else value


def _same(one: Any, other: Any) -> bool:
    return type(one) is type(other) and one == other


def _key_lines(lines: list[str], key: str) -> tuple[int, int] | None:
    """The line range of top-level *key*: its own line and the indented or list lines under it."""
    found = [
        k for k, ln in enumerate(lines)
        if ln and not ln[0].isspace() and not ln.startswith("- ") and (m := _YAML_KEY.match(ln)) and m.group(1).strip() == key
    ]
    if not found:
        return None
    if len(found) > 1:
        raise FrontmatterEditError(key, "it stands there more than once")
    end = _flow_list(lines, found[0], _YAML_KEY.match(lines[found[0]]).group(2))[1]  # type: ignore[union-attr]
    for k in range(end, len(lines)):
        if lines[k].strip() and (lines[k][0].isspace() or lines[k].startswith("- ") or lines[k] == "-"):
            end = k + 1
        elif lines[k].strip() and not lines[k].startswith("#"):
            break
    return found[0], end


def _replaced_key(old: list[str], key: str, value: Any) -> list[str]:
    """New lines for *key*; an old value holding more than a plain value, list or map is refused."""
    raw = _YAML_KEY.match(old[0]).group(2)  # type: ignore[union-attr]
    val = _strip_inline_comment(raw)
    under = [ln for ln in old[1:] if ln.strip()]
    if val[:1] in ("&", "*", "!", "{"):
        raise FrontmatterEditError(key, "its value uses YAML this tool cannot rewrite")
    flow = _flow_list(old, 0, raw)[1] == len(old) and all(_strip_inline_comment(ln) == ln.strip() for ln in under)
    if under and not flow and not _BLOCK_SCALAR.fullmatch(val):
        shapes = [[m := pattern.fullmatch(ln), m and m.group(1)] for pattern in (_SIMPLE_ITEM, _SIMPLE_FIELD) for ln in under]
        items, fields = shapes[: len(under)], shapes[len(under) :]
        if val or not any(all(m for m, _ in group) and len({indent for _, indent in group}) == 1 for group in (items, fields)):
            raise FrontmatterEditError(key, "its value holds comments or nested parts that would be lost")
    new = _render_key(key, value)
    comment = raw[len(val) :].strip()
    if comment:
        new[0] += f"  {comment}"
    return new


def update_frontmatter(text: str, updates: dict[str, Any]) -> str:
    """Return *text* with only the lines of the changed frontmatter keys replaced; every other character stays.

    A key that already has the given value is left alone, a new key goes to the end of the block. The result is read
    back: when another field would change or the new value does not come back, FrontmatterEditError is raised.
    """
    clean = _strip_bom_and_crlf(text)
    if "\r" in text.replace("\r\n", ""):
        text = clean  # lone CR: lines could not be counted
    old = parse_note(clean)[0]
    changed = {key: _one_line(value) for key, value in updates.items() if key not in old or not _same(old[key], value)}
    if not changed:
        return text
    first = next(iter(changed))
    eol = "\r" if text.partition("\n")[0].endswith("\r") else ""
    fences = _find_fences(clean)
    if fences is None:
        block: list[str] = []
        rest = ["---" + eol, eol, *text.split("\n")]
        head = ["---" + eol]
    else:
        if fences[0].group(1) or clean[fences[0].end() : fences[1].start()].lstrip().startswith("{"):
            raise FrontmatterEditError(first, "the block is JSON")
        lines = text.split("\n")
        close = clean.count("\n", 0, fences[1].start() + 1)
        head, block, rest = lines[:1], lines[1:close], lines[close:]
    for key, value in changed.items():
        plain = [ln.removesuffix("\r") for ln in block]
        span = _key_lines(plain, key)
        a, b = span or (len(block), len(block))
        new = _replaced_key(plain[a:b], key, value) if span else _render_key(key, value)
        block[a:b] = [ln + eol for ln in new]
    result = "\n".join([*head, *block, *rest])
    back = parse_note(result)[0]
    for key, value in {**old, **changed}.items():
        if key not in back or not _same(back[key], value):
            raise FrontmatterEditError(key if key in changed else first, "the result would not read back the same")
    if len(back) != len({**old, **changed}):
        raise FrontmatterEditError(first, "the result would not read back the same")
    return result


def render_note(frontmatter: dict[str, Any] | None, body: str) -> str:
    """Render frontmatter + Markdown body with clean YAML properties."""
    clean_body = _strip_bom_and_crlf(body).lstrip("\n")
    if not frontmatter:
        return clean_body.rstrip("\n") + "\n" if clean_body else ""
    lines = ["---", *(line for key, value in frontmatter.items() for line in _render_key(key, value)), "---"]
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


def is_private(visibility: Any) -> bool:
    """True when a note's ``visibility`` is private: the word, or a list holding it (also as the index stores a list)."""
    if isinstance(visibility, list):
        return any(is_private(item) for item in visibility)
    text = str(visibility or "").strip().lower()
    return text == "private" or (text.startswith("[") and "'private'" in text)


def public_sql(table: str = "") -> str:
    """The same rule as :func:`is_private`, as a condition on the index that keeps the notes that are not private."""
    column = f"COALESCE({table}visibility, 'public')"
    return f"(LOWER({column}) != 'private' AND {column} NOT LIKE '[%''private''%')"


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
    if has_secret(line):  # before the cut: half a key is no longer recognized
        return ""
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
