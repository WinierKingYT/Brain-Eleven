"""Stage 8 vault foundation: reusable quality standards under Bilgi/Standartlar/."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime
import functools
import hashlib
from pathlib import Path
import re
import sqlite3
from typing import Any

from brain_eleven.runtime.capture_safety import scrub_text

from .frontmatter import UNTRUSTED_LABEL, is_private, is_untrusted, label_untrusted, note_description, parse_note, validate_description, validate_soz
from .index import _SQL_CHUNK, _connect, _row_in_scope, index_db_path, row_is_untrusted, sync_vault
from .paths import is_safe_vault_file, validate_vault_root
from .search_text import normalize_turkish
from .writer import (
    NoteConflictError,
    note_create,
    note_edit,
    note_lock,
    note_read,
    validate_note_content_safe,
)

_MODES = frozenset({"with_card", "without_card"})


def _slug(text: str, limit: int = 50) -> str:
    folded = normalize_turkish(text or "")
    cleaned = re.sub(r"[^a-z0-9]+", "-", folded).strip("-")
    slug = cleaned[:limit].strip("-")
    if not slug:
        raise ValueError("Standard name must contain alphanumeric characters")
    return slug


def _local_now() -> datetime:
    return datetime.now().astimezone()


def _validate_nonneg_int(value: int | None, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def _require_str(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    return value.strip()


def _single_line(text: str) -> str:
    return " ".join((text or "").split())


def standard_init(
    vault: str | Path,
    name: str,
    *,
    domain: str = "",
    reference: str = "",
    summary: str = "",
    project: str = "",
    tags: list[str] | None = None,
    paths: list[str] | None = None,
    description: str = "",
) -> dict[str, Any]:
    """Create a standard folder (`Kart.md`, `Denemeler.md`, `Araçlar/`) under Bilgi/Standartlar/.

    *paths* (B5): optional glob patterns (e.g. ``**/*.blend``) for ``standard-rules`` path-scoped rule files.
    """
    clean_name = _require_str(name, "name")
    if not clean_name:
        raise ValueError("Standard name cannot be empty")
    clean_domain = _require_str(domain, "domain")
    clean_ref = _require_str(reference, "reference")
    clean_summary = _require_str(summary, "summary")
    clean_project = _require_str(project, "project")
    clean_tags = [_single_line(_require_str(t, "tag")) for t in (tags or []) if isinstance(t, str) and t.strip()]
    clean_desc = validate_description(description)
    if clean_desc:
        validate_note_content_safe(clean_desc)
    clean_paths = [validate_rule_path_pattern(p) for p in (paths or []) if isinstance(p, str) and p.strip()]

    for piece in (clean_name, clean_domain, clean_ref, clean_summary, clean_project, *clean_tags):
        if piece:
            validate_note_content_safe(piece)

    vault_root = validate_vault_root(vault)
    slug = _slug(clean_name)

    card_rel = f"Bilgi/Standartlar/{slug}/Kart.md"
    trials_rel = f"Bilgi/Standartlar/{slug}/Denemeler.md"
    tools_rel = f"Bilgi/Standartlar/{slug}/Araçlar"
    tools_dir = vault_root / tools_rel

    if tools_dir.exists() or tools_dir.is_symlink():
        if not tools_dir.is_dir() or not is_safe_vault_file(vault_root, tools_dir):
            raise ValueError(f"Unsafe or non-directory Araçlar path: {tools_rel}")
    tools_dir.mkdir(parents=True, exist_ok=True)
    if not is_safe_vault_file(vault_root, tools_dir):
        raise ValueError(f"Unsafe Araçlar directory inside vault: {tools_rel}")

    ref_lines = [clean_ref or "- (Referans dosya veya kaynak bağlantısı ekleyin.)"]
    if clean_summary:
        ref_lines.append("")
        ref_lines.append(clean_summary)

    card_body = (
        f"# Standart: {clean_name}\n\n"
        "## Referans\n\n"
        + "\n".join(ref_lines)
        + "\n\n## Teknikler\n\n"
        "- (Örnekten ölçülen, yeni tasarımda da geçerli ilişki: oran, sayı, sıra. Örneğin kendi içeriği değil.)\n"
        "- (İlk cümle kuralı ve sayıyı taşır; ajana yalnız o gider. Neden: gerekçe. Ne zaman uygulanmaz: istisna.)\n\n"
        "## Kaçınılacaklar\n\n"
        "- (Kaçınılacak hata ve anti-pattern'ler.)\n\n"
        "## Kontrol Listesi\n\n"
        "- [ ] Çıktı standart kartı ölçütlerini karşılıyor.\n\n"
        "## Doğrulama\n\n"
        "- (İşin bittiğini ne gösterir: render al, referansla yan yana bak, kontrol listesini işaretle ya da çalıştırılacak araç/test.)\n\n"
        "## Örnekler\n\n"
        "- (2-3 farklı referans: dosya yolu — bundan alınacak teknik, tek satır.)\n\n"
        "## Araçlar\n\n"
        "- (Proje reposundaki araç: `tools/ornek.py` — tek satır açıklama. Araç kodu kasaya kopyalanmaz.)\n"
    )
    card_fm: dict[str, Any] = {
        "title": f"Standart: {clean_name}",
        "type": "standard",
        "standard": slug,
        "visibility": "public",
        "validity": "valid",
    }
    if clean_domain:
        card_fm["domain"] = clean_domain
    if clean_ref:
        card_fm["reference"] = clean_ref
    if clean_project:
        card_fm["project"] = clean_project
    if clean_tags:
        card_fm["tags"] = clean_tags
    if clean_paths:
        card_fm["paths"] = clean_paths
    if clean_desc:
        card_fm["description"] = clean_desc

    trials_body = f"# Denemeler: {clean_name}\n\n"
    trials_fm: dict[str, Any] = {
        "title": f"Denemeler: {clean_name}",
        "type": "standard_log",
        "standard": slug,
        "visibility": "public",
        "validity": "valid",
    }

    card_res = note_create(vault_root, card_rel, card_body, frontmatter=card_fm, allow_similar=True, log_daily=False)
    try:
        trials_res = note_create(
            vault_root, trials_rel, trials_body, frontmatter=trials_fm, allow_similar=True, log_daily=False
        )
    except Exception:
        (vault_root / card_rel).unlink(missing_ok=True)
        try:
            sync_vault(vault_root)
        except Exception:
            pass
        raise

    from .records import log_daily_activity

    daily_status = log_daily_activity(
        vault_root,
        rel_path=card_rel,
        summary=clean_name,
        project=clean_project,
        action="standart",
    )
    out: dict[str, Any] = {
        "status": "CREATED",
        "slug": slug,
        "card_path": card_res["path"],
        "trials_path": trials_res["path"],
        "tools_dir": tools_rel,
    }
    if daily_status == "skipped":
        out["daily_note"] = "skipped"
    return out


_TRIAL_HEADING_RE = re.compile(r"^## \d{4}-\d{2}-\d{2}")
_TOOL_LINE_RE = re.compile(r"^[-*]\s+`?([^`\s][^`]*?)`?\s+(?:—|–|-{1,2}|:)\s+(.+)$")


def _first_line_description(path: Path) -> str:
    """One-line description of a tool file: its first comment/docstring line."""
    try:
        with path.open("r", encoding="utf-8-sig", errors="replace") as fh:
            for _ in range(5):
                raw = fh.readline()
                if not raw:
                    break
                line = raw.strip()
                if not line or line.startswith("#!"):
                    continue
                line = line.lstrip("#/;-*\"' ").rstrip("\"' ").strip()
                if line:
                    return _single_line(line)[:160]
    except OSError:
        return ""
    return ""


def _card_tools(vault_root: Path, entry: Path, card_file: Path) -> list[dict[str, str]]:
    """B10: tools a card points to. Card lines ``- `path` — açıklama`` (code stays in the project repo)
    plus any file kept in the standard's ``Araçlar/`` folder (name + first-line description)."""
    tools: list[dict[str, str]] = []
    try:
        _, body = parse_note(card_file.read_text(encoding="utf-8-sig", errors="replace"))
    except OSError:
        body = ""
    for item in _section_items(_split_card_sections(body).get(normalize_turkish("Araçlar"), [])):
        first = item.splitlines()[0].strip()
        m = _TOOL_LINE_RE.match(first)
        if m and ("/" in m.group(1) or "." in m.group(1)):
            tools.append({"path": m.group(1).strip(), "description": _single_line(m.group(2))[:160], "source": "card"})
    tools_dir = entry / "Araçlar"
    if tools_dir.is_dir() and is_safe_vault_file(vault_root, tools_dir):
        for item in sorted(tools_dir.iterdir(), key=lambda p: p.name.casefold()):
            if item.name.startswith(".") or not item.is_file() or not is_safe_vault_file(vault_root, item):
                continue
            tools.append(
                {
                    "path": f"Bilgi/Standartlar/{entry.name}/Araçlar/{item.name}",
                    "description": _first_line_description(item),
                    "source": "vault",
                }
            )
    return tools


def standard_list(vault: str | Path) -> dict[str, Any]:
    """List standards under Bilgi/Standartlar/ safely with metadata and trial counts."""
    vault_root = validate_vault_root(vault)
    base = vault_root / "Bilgi" / "Standartlar"
    standards: list[dict[str, Any]] = []
    if not base.is_dir() or not is_safe_vault_file(vault_root, base):
        return {"status": "OK", "count": 0, "standards": []}

    for entry in sorted(base.iterdir(), key=lambda p: p.name.casefold()):
        if entry.name.startswith(".") or not entry.is_dir() or not is_safe_vault_file(vault_root, entry):
            continue
        card_file = entry / "Kart.md"
        if not card_file.is_file() or not is_safe_vault_file(vault_root, card_file):
            continue
        try:
            fm, _ = parse_note(card_file.read_text(encoding="utf-8-sig", errors="replace"))
        except OSError:
            continue

        trials_file = entry / "Denemeler.md"
        trial_count = 0
        if trials_file.is_file() and is_safe_vault_file(vault_root, trials_file):
            try:
                _, log_body = parse_note(trials_file.read_text(encoding="utf-8-sig", errors="replace"))
                trial_count = sum(1 for ln in log_body.splitlines() if _TRIAL_HEADING_RE.match(ln))
            except OSError:
                trial_count = 0

        tools_dir = entry / "Araçlar"
        tools_count = 0
        if tools_dir.is_dir() and is_safe_vault_file(vault_root, tools_dir):
            tools_count = sum(
                1
                for item in tools_dir.iterdir()
                if not item.name.startswith(".") and item.is_file() and is_safe_vault_file(vault_root, item)
            )

        raw_tags = fm.get("tags")
        if isinstance(raw_tags, list):
            tag_list = [str(t).strip() for t in raw_tags if str(t).strip()]
        elif isinstance(raw_tags, str) and raw_tags.strip():
            tag_list = [raw_tags.strip()]
        else:
            tag_list = []
        path_list = _rule_paths_from_fm(fm.get("paths"))
        card_rel = f"Bilgi/Standartlar/{entry.name}/Kart.md"

        standards.append(
            {
                "slug": str(fm.get("standard") or entry.name),
                "title": label_untrusted(str(fm.get("title") or entry.name), card_rel, fm),
                "domain": str(fm.get("domain") or ""),
                "project": str(fm.get("project") or ""),
                "tags": tag_list,
                "reference": str(fm.get("reference") or ""),
                "validity": str(fm.get("validity") or "valid"),
                "card_path": card_rel,
                "trials_path": f"Bilgi/Standartlar/{entry.name}/Denemeler.md",
                "trials_count": trial_count,
                "tools_count": tools_count,
                "paths": path_list,
                "description": note_description(fm),
                "tools": _card_tools(vault_root, entry, card_file),
                **({"trust": UNTRUSTED_LABEL} if is_untrusted(card_rel, fm) else {}),
            }
        )

    return {"status": "OK", "count": len(standards), "standards": standards}


LEARNED_SECTION = "Öğrenilen Farklar"
RETIRED_SECTION = "Eskiyen Farklar"
CANDIDATE_SECTION = "Aday Farklar"
TASTE_SECTION = "Eleven'ın Beğenisi"
VERDICTS = {"begendi": "beğendi", "begenmedi": "beğenmedi"}


def _section_bounds(lines: list[str], heading: str) -> tuple[int, int] | None:
    """(heading index, end index) of a ``## heading`` section; end is the next ``#``/``##`` heading."""
    want = normalize_turkish(heading)
    start = None
    for i, line in enumerate(lines):
        m = re.match(r"^(#{1,2})\s+(.*?)\s*$", line)
        if not m:
            continue
        if start is not None:
            return start, i
        if len(m.group(1)) == 2 and normalize_turkish(m.group(2)) == want:
            start = i
    return (start, len(lines)) if start is not None else None


def _section_lines(body: str, heading: str) -> list[str]:
    lines = (body or "").splitlines()
    bounds = _section_bounds(lines, heading)
    return lines[slice(*bounds)] if bounds else []


def insert_section_lines(body: str, heading: str, new_lines: list[str]) -> str:
    """Add lines at the end of a ``## heading`` section (created at the end of the note when missing)."""
    lines = (body or "").rstrip("\n").split("\n") if (body or "").strip() else []
    bounds = _section_bounds(lines, heading)
    if bounds is None:
        if lines:
            lines.append("")
        lines.extend([f"## {heading}", "", *new_lines])
        return "\n".join(lines) + "\n"
    start, end = bounds
    last = end
    while last > start + 1 and not lines[last - 1].strip():
        last -= 1
    insert_at = last
    block = list(new_lines)
    if insert_at == start + 1:
        block = ["", *block]
    if end < len(lines) and insert_at == end:
        block.append("")
    lines[insert_at:insert_at] = block
    return "\n".join(lines) + "\n"


def remove_section_item(body: str, heading: str, number: int) -> tuple[str, str]:
    """Remove item *number* (1-based, placeholders not counted) from a section; return (body, item)."""
    lines = (body or "").split("\n")
    bounds = _section_bounds(lines, heading)
    if bounds is None:
        raise ValueError(f"Kartta '## {heading}' bölümü yok")
    start, end = bounds
    groups: list[tuple[int, int]] = []
    i = start + 1
    while i < end:
        line = lines[i]
        if _ITEM_START_RE.match(line):
            j = i + 1
            while j < end and lines[j].strip() and (lines[j].startswith((" ", "\t"))):
                j += 1
            text = "\n".join(lines[i:j])
            if not _PLACEHOLDER_RE.match(text):
                groups.append((i, j))
            i = j
        else:
            i += 1
    if number < 1 or number > len(groups):
        raise ValueError(f"'{heading}' bölümünde {number}. madde yok (madde sayısı {len(groups)})")
    a, b = groups[number - 1]
    item = "\n".join(lines[a:b])
    del lines[a:b]
    return "\n".join(lines), item


def _remove_item_text(body: str, heading: str, item: str) -> str:
    """Remove the item that reads exactly *item*; its number may have changed. Unchanged when it is gone."""
    number = 1
    while True:
        try:
            rest, found = remove_section_item(body, heading, number)
        except ValueError:
            return body
        if found == item:
            return rest
        number += 1


def _lesson_id(item: str) -> str:
    """The stable id a lesson line starts with (``- date · source · [aas-<10 hex> v<n>] ...``), or ""."""
    m = _LESSON_ID_RE.match(_LEARNED_PREFIX_RE.sub(r"\1", item))
    return m.group(1) if m else ""


def _withdrawn_ids(body: str) -> set[str]:
    return {m.group(1) for ln in body.splitlines() if (m := _WITHDRAWN_RE.match(_LEARNED_PREFIX_RE.sub(r"\1", ln)))}


def active_standard_body(body: str, trials: str, *, log: bool = False) -> str:
    """Project a card or its log for active use. Keep the original text for history and retries."""
    withdrawn = _withdrawn_ids(trials)
    lines = body.splitlines(keepends=True)
    retired = _section_bounds(lines, RETIRED_SECTION) if log else None
    old = set()
    for line in _section_lines(trials, RETIRED_SECTION):
        if line.startswith("- ") and " · yerine: " in line:
            old.add("- " + line.split(" · ", 1)[1].split(" · yerine: ", 1)[0])
    inactive = withdrawn | {lesson for line in old if (lesson := _lesson_id(line))}
    if log:
        old.update(
            f"- **Öğrenilen Fark:** {line.split(' · ', 2)[2]}"
            for line in tuple(old) if line.count(" · ") >= 2
        )
    if log and retired:
        del lines[slice(*retired)]
    if log and (candidates := _section_bounds(lines, CANDIDATE_SECTION)):
        del lines[slice(*candidates)]
    visible = []
    skip = False
    for line in lines:
        if line.strip() and not line.startswith((" ", "\t")):
            item = line.rstrip()
            lesson = _lesson_id(item)
            skip = item in old or lesson in inactive or bool(
                _WITHDRAWN_RE.match(_LEARNED_PREFIX_RE.sub(r"\1", item))
            )
            if lesson and not log and not skip:
                skip = "Kalite: kanıtlanmadı" in item or not _aas_proof_ok(item)
        if not skip:
            visible.append(line)
    return "".join(visible)


def _has_difference(lines: list[str], diff: str) -> bool:
    return any(ln.split(" · ", 2)[2:] == [diff] for ln in lines)


def _is_aas(source: str, text: str) -> bool:
    """AI Asset Studio material, known only by its own marks: a lesson id or the source name."""
    name = re.sub(r"[^a-z0-9]+", "-", normalize_turkish(source)).strip("-")
    return bool(_AAS_ID_RE.search(text)) or f"{name}-".startswith("ai-asset-studio-")


def _aas_proof_ok(line: str) -> bool:
    """Every field is there and filled, and the quality was judged on another asset family than the lesson's own."""
    fields: dict[str, str] = {}
    _, found, rest = line.partition(_AAS_FIELDS[0])
    for name, following in zip(_AAS_FIELDS, (*_AAS_FIELDS[1:], "")):
        if not found:
            return False
        fields[name], found, rest = rest.partition(following) if following else (rest, "", "")
    fields[_AAS_FIELDS[0]] = re.split(r" (?:Hata|Başarı):", fields[_AAS_FIELDS[0]], maxsplit=1)[0]
    if not all(re.search(r"\w", value) for value in fields.values()) or not re.search(r"sha256 [0-9a-f]{12}\b", fields[" Kanıt:"]):
        return False
    quality = fields[" Kalite:"].strip()
    _, independent, judged = quality.removesuffix(").").rpartition("(bağımsız,")
    if not independent or not quality.endswith(").") or not re.search(r"\w", judged):
        return False
    depth = 0
    for ch in judged:  # the family ends at its own ")": text after it must not make the same family look different
        depth += (ch == "(") - (ch == ")")
        if depth < 0:
            return False
    own, judged = (normalize_turkish(v).strip(" .") for v in (fields[" Aile:"], judged))
    return depth == 0 and own != judged


def _check_aas_candidate(item: str, ref: int | str) -> None:
    """An AI Asset Studio lesson reaches the card only by id and with the proof its line has to carry."""
    parts = item.split(" · ", 2)
    if not _is_aas(parts[1] if len(parts) == 3 else "", item):
        return
    if isinstance(ref, int) or not _lesson_id(item):
        raise ValueError("AI Asset Studio dersi numarayla karta alınmaz; kimliğini ve --expected-hash ver")
    line = " ".join(item.split())
    if "Kalite: kanıtlanmadı" in line:
        raise ValueError("Bu dersin kalitesi kanıtlanmamış (teknik pilot kalite kanıtı değildir); aday olarak kalır")
    if not _aas_proof_ok(line):
        raise ValueError(
            "AI Asset Studio dersinde geçerli değil, Geçerli, Aile, başka ailede bağımsız Kalite ve Kanıt alanları olmalı; aday olarak kalır"
        )


def _one_at_a_time(func):
    """One change at a time per standard: a withdrawal cannot slip in between a promotion's check and its write."""

    @functools.wraps(func)
    def run(vault, slug, *args, **kwargs):
        with note_lock(validate_vault_root(vault), f"Bilgi/Standartlar/{_slug(_require_str(slug, 'slug'))}"):
            return func(vault, slug, *args, **kwargs)

    return run


def _check_item_ref(ref: int | str, expected_hash: str, field: str) -> int | str:
    """An item number (the old way) or a bare lesson id; an id always needs the hash of the line that was read."""
    if isinstance(ref, str):
        clean = ref.strip().removeprefix("[").removesuffix("]")
        if not _LESSON_ID_RE.match(f"[{clean}]"):
            raise ValueError(f"{field} must be an item number >= 1 or a lesson id like 'aas-0123456789 v1'")
        if not expected_hash:
            raise ValueError(f"{field} with a lesson id needs --expected-hash (SHA-256 of the line you read)")
        return clean
    if isinstance(ref, bool) or not isinstance(ref, int) or ref < 1:
        raise ValueError(f"{field} must be an item number >= 1")
    return ref


def _find_item(body: str, heading: str, ref: int | str, expected_hash: str) -> str:
    """The item *ref* names; refused when it no longer reads as the caller saw it."""
    if isinstance(ref, int):
        _, item = remove_section_item(body, heading, ref)
    else:
        found: list[str] = []
        while True:
            try:
                found.append(remove_section_item(body, heading, len(found) + 1)[1])
            except ValueError:
                break
        found = [i for i in found if _lesson_id(i) == ref]
        if len(found) != 1:
            raise ValueError(f"'{heading}' bölümünde [{ref}] kimlikli madde {'birden çok' if found else 'yok'}")
        item = found[0]
    if expected_hash and hashlib.sha256(item.encode("utf-8")).hexdigest() != expected_hash.strip().lower():
        raise ValueError(f"'{heading}' bölümündeki madde okunduğundan beri değişmiş; yeniden oku, özetini yeniden hesapla")
    return item


def _edit_trials_section(vault_root: Path, trials_rel: str, heading: str, new_lines: list[str]) -> None:
    for attempt in range(5):
        cur = note_read(vault_root, trials_rel)
        try:
            note_edit(
                vault_root,
                trials_rel,
                expected_hash=cur["sha256"],
                body=insert_section_lines(cur["body"], heading, new_lines),
            )
            return
        except NoteConflictError:
            if attempt == 4:
                raise


@_one_at_a_time
def standard_add_candidate(vault: str | Path, slug: str, text: str, *, source: str = "maden") -> dict[str, Any]:
    """B10: write a candidate difference to Denemeler.md "## Aday Farklar" (never to the card)."""
    clean = _single_line(_require_str(text, "text"))
    if not clean:
        raise ValueError("candidate text cannot be empty")
    clean_source = _single_line(_require_str(source, "source")).replace("·", "-") or "maden"
    validate_note_content_safe(clean)
    vault_root = validate_vault_root(vault)
    std_slug = _slug(_require_str(slug, "slug"))
    trials_rel = f"Bilgi/Standartlar/{std_slug}/Denemeler.md"
    note_read(vault_root, _card_rel(std_slug))  # the standard must exist
    stamp = _local_now().strftime("%Y-%m-%d")
    _edit_trials_section(vault_root, trials_rel, CANDIDATE_SECTION, [f"- {stamp} · {clean_source} · {clean}"])
    return {"status": "CANDIDATE_ADDED", "slug": std_slug, "trials_path": trials_rel}


@_one_at_a_time
def standard_promote(vault: str | Path, slug: str, ref: int | str, *, expected_hash: str = "") -> dict[str, Any]:
    """B10: move candidate *ref* from Denemeler.md "Aday Farklar" to the card's "Öğrenilen Farklar".

    *ref* is an item number or a lesson id (``aas-<10 hex> v<n>``). *expected_hash* is the SHA-256 of the whole item
    as the caller read it (UTF-8, from its "- ", no line end); an id needs it. A withdrawn or retired lesson is refused,
    and so is an AI Asset Studio lesson without its proof (:func:`_check_aas_candidate`).
    """
    ref = _check_item_ref(ref, expected_hash, "promote")
    vault_root = validate_vault_root(vault)
    std_slug = _slug(_require_str(slug, "slug"))
    card_rel = _card_rel(std_slug)
    trials_rel = f"Bilgi/Standartlar/{std_slug}/Denemeler.md"
    note_read(vault_root, card_rel)
    trials_body = note_read(vault_root, trials_rel)["body"]
    item = _find_item(trials_body, CANDIDATE_SECTION, ref, expected_hash)
    withdrawn = _withdrawn_ids(trials_body)
    if _WITHDRAWN_RE.match(_LEARNED_PREFIX_RE.sub(r"\1", item)) or _lesson_id(item) in withdrawn:
        raise ValueError("Bu aday geri çekilmiş; karta alınamaz")
    lesson = _lesson_id(item)
    if lesson and any(f" · [{lesson}] " in ln for ln in _section_lines(trials_body, RETIRED_SECTION)):
        raise ValueError(f"[{lesson}] karttan emekli edilmiş; yeniden almak için sürümü artır")
    _check_aas_candidate(item, ref)
    # The card first: when that write fails the candidate is still in Denemeler.md.
    for attempt in range(5):
        card_cur = note_read(vault_root, card_rel)
        if _remove_item_text(card_cur["body"], LEARNED_SECTION, item) != card_cur["body"]:
            break  # already there: an earlier run stopped before the candidate was removed
        if lesson and any(_lesson_id(ln) == lesson for ln in _section_lines(card_cur["body"], LEARNED_SECTION)):
            raise ValueError(f"[{lesson}] kartta başka metinle var; önce --supersedes ile emekli et ya da sürümü artır")
        try:
            note_edit(
                vault_root,
                card_rel,
                expected_hash=card_cur["sha256"],
                body=insert_section_lines(card_cur["body"], LEARNED_SECTION, item.splitlines()),
            )
            break
        except NoteConflictError:
            if attempt == 4:
                raise
    for attempt in range(5):
        cur = note_read(vault_root, trials_rel)
        try:
            body = _remove_item_text(cur["body"], CANDIDATE_SECTION, item)
            note_edit(vault_root, trials_rel, expected_hash=cur["sha256"], body=body)
            break
        except NoteConflictError:
            if attempt == 4:
                raise
    return {"status": "PROMOTED", "slug": std_slug, "card_path": card_rel, "item": item}


def _write_taste(vault_root: Path, card_rel: str, work: str, line: str) -> None:
    """One line per work: a new verdict replaces the older one (Denemeler.md keeps every verdict).

    The same verdict without Eleven's reason keeps the reason he gave before: a guess never replaces his word.
    """
    for attempt in range(5):
        cur = note_read(vault_root, card_rel)
        body = cur["body"]
        new, given = line, line.split(" · ", 3)
        for old in _section_lines(body, TASTE_SECTION):
            parts = old.split(" · ", 3)
            if len(parts) >= 4 and normalize_turkish(parts[2]) == normalize_turkish(work):
                body = _remove_item_text(body, TASTE_SECTION, old)
                if parts[1] == given[1] and parts[3].startswith("Eleven: ") and not given[3].startswith("Eleven: "):
                    new = " · ".join([*given[:3], parts[3]])
        try:
            note_edit(
                vault_root, card_rel, expected_hash=cur["sha256"], body=insert_section_lines(body, TASTE_SECTION, [new])
            )
            return
        except NoteConflictError:
            if attempt == 4:
                raise


@_one_at_a_time
def standard_record(
    vault: str | Path,
    slug: str,
    *,
    outcome: str,
    feedback: str = "",
    mode: str = "with_card",
    tokens: int | None = None,
    turns: int | None = None,
    diff_note: str = "",
    source: str = "",
    supersedes: int | str | None = None,
    expected_hash: str = "",
    verdict: str = "",
    reason: str = "",
    soz: str = "",
) -> dict[str, Any]:
    """Append a trial evaluation to Denemeler.md and optionally fold diff_note into Kart.md.

    *verdict* (2.15.0): Eleven liked or disliked the work named by *source*; one line per work goes to the card's
    "Eleven'ın Beğenisi". *soz* says whose word *reason* is; without it the reason is written as the agent's guess.

    B10: the card line is ``- YYYY-MM-DD · <kaynak> · <fark>`` added at the end of "Öğrenilen Farklar"
    (existing items stay as they are). ``supersedes=N`` moves item N of that section out of the card into
    Denemeler.md "## Eskiyen Farklar" with a ``yerine: <yeni fark>`` note; nothing is struck through.
    A lesson id works in place of N and needs *expected_hash*, as in :func:`standard_promote`.
    """
    if mode not in _MODES:
        raise ValueError(f"mode must be one of {sorted(_MODES)}")
    clean_outcome = _single_line(_require_str(outcome, "outcome"))
    if not clean_outcome:
        raise ValueError("outcome cannot be empty")
    tokens = _validate_nonneg_int(tokens, "tokens")
    turns = _validate_nonneg_int(turns, "turns")

    clean_feedback = _single_line(_require_str(feedback, "feedback"))
    clean_diff = _single_line(_require_str(diff_note, "diff_note"))
    clean_source = _single_line(_require_str(source, "source")).replace("·", "-") or mode
    if supersedes is not None:
        if not clean_diff:
            raise ValueError("--supersedes needs --diff-note (the item that replaces it)")
        supersedes = _check_item_ref(supersedes, expected_hash, "supersedes")
    elif expected_hash:
        raise ValueError("--expected-hash needs --supersedes or --promote")
    clean_reason = _single_line(_require_str(reason, "reason"))
    clean_soz = validate_soz(soz)
    taste_line = ""
    if verdict:
        if verdict not in VERDICTS:
            raise ValueError(f"verdict must be one of {', '.join(VERDICTS)}")
        if not _require_str(source, "source").strip():
            raise ValueError("--verdict needs --source (the name of the work Eleven judged)")
        if len(clean_reason) > 300:
            raise ValueError("--reason is too long (max 300 characters)")
        if clean_soz and not clean_reason:
            raise ValueError("--soz needs --reason")
        if clean_reason and clean_soz.startswith("eleven-"):
            why = f"Eleven: {clean_reason}"
        else:
            why = "nedenini söylemedi" + (f" (ajanın tahmini: {clean_reason})" if clean_reason else "")
        taste_line = f"{VERDICTS[verdict]} · {clean_source} · {why}"
    elif clean_reason or clean_soz:
        raise ValueError("--reason and --soz need --verdict")
    for piece in (clean_outcome, clean_feedback, clean_diff, clean_source, taste_line):
        if piece:
            validate_note_content_safe(piece)

    vault_root = validate_vault_root(vault)
    std_slug = _slug(_require_str(slug, "slug"))
    card_rel = f"Bilgi/Standartlar/{std_slug}/Kart.md"
    trials_rel = f"Bilgi/Standartlar/{std_slug}/Denemeler.md"

    # Verify Kart.md exists before recording against Denemeler.md.
    card_info = note_read(vault_root, card_rel)
    card_project = str(card_info["frontmatter"].get("project") or "")

    # An earlier run that died after the card was written: the number now points to another item.
    by_id = isinstance(supersedes, str)
    learned = _section_lines(card_info["body"], LEARNED_SECTION)
    replaced = supersedes is not None and (
        _has_difference(learned, clean_diff)
        and any(
            ln.endswith(f" · yerine: {clean_diff}") and (not by_id or f" · [{supersedes}] " in ln)
            for ln in _section_lines(note_read(vault_root, trials_rel)["body"], RETIRED_SECTION)
        )
        and not (by_id and any(_lesson_id(ln) == supersedes for ln in learned))
    )
    # A lesson that is already on the card may replace an older one; any other goes through the candidates.
    if clean_diff and _is_aas(_single_line(source), clean_diff) and not (by_id and _has_difference(learned, clean_diff)):
        raise ValueError("AI Asset Studio dersi --diff-note ile karta yazılmaz; aday olarak ekle (tools.aday), sonra --promote <kimlik> --expected-hash ile al")
    if _AAS_ID_RE.search(taste_line):
        raise ValueError("AI Asset Studio dersi beğeni olarak yazılmaz; aday olarak ekle (tools.aday)")
    superseded = ""
    if supersedes is not None and not replaced:
        superseded = _find_item(card_info["body"], LEARNED_SECTION, supersedes, expected_hash)  # a wrong item stops here, before anything is written
        if by_id and superseded.split(" · ", 2)[2:] == [clean_diff]:
            raise ValueError("Yerine geçen fark emekli edilen dersle aynı")

    now = _local_now()
    entry_lines = [f"## {now.strftime('%Y-%m-%d %H:%M')} · {mode}", "", f"- **Sonuç:** {clean_outcome}"]
    if clean_feedback:
        entry_lines.append(f"- **Yorum:** {clean_feedback}")
    if tokens is not None:
        entry_lines.append(f"- **Token:** {tokens}")
    if turns is not None:
        entry_lines.append(f"- **Tur:** {turns}")
    if clean_diff:
        entry_lines.append(f"- **Öğrenilen Fark:** {clean_diff}")
    if taste_line:
        entry_lines.append(f"- **Beğeni:** {taste_line}")
    entry_block = "\n".join(entry_lines) + "\n"

    for attempt in range(5):
        current = note_read(vault_root, trials_rel)
        try:
            note_edit(vault_root, trials_rel, expected_hash=current["sha256"], append=entry_block)
            break
        except NoteConflictError:
            if attempt == 4:
                raise

    card_updated = False
    if clean_diff and not replaced:
        stamp = now.strftime("%Y-%m-%d")
        if superseded:
            # Denemeler.md first: when the card's write fails the old item is still there.
            first, *details = superseded.splitlines()
            old_text = re.sub(r"^\s*[-*]\s+", "", first).strip()
            tail = f"{old_text} · yerine: {clean_diff}"
            trials = _section_lines(note_read(vault_root, trials_rel)["body"], RETIRED_SECTION)
            if not any(ln.endswith(f" · {tail}") for ln in trials):
                _edit_trials_section(vault_root, trials_rel, RETIRED_SECTION, [f"- {stamp} · {tail}", *details])
        diff_line = f"- {stamp} · {clean_source} · {clean_diff}"
        for attempt in range(5):
            card_cur = note_read(vault_root, card_rel)
            body = card_cur["body"]
            if superseded:
                body = _remove_item_text(body, LEARNED_SECTION, superseded)
                if by_id and body == card_cur["body"]:
                    raise ValueError(f"[{supersedes}] bu sırada değişti; kart aynı kaldı, yeniden oku")
            if not (by_id and _has_difference(_section_lines(body, LEARNED_SECTION), clean_diff)):  # one difference may replace several lessons
                body = insert_section_lines(body, LEARNED_SECTION, [diff_line])
            try:
                note_edit(vault_root, card_rel, expected_hash=card_cur["sha256"], body=body)
                card_updated = True
                break
            except NoteConflictError:
                if attempt == 4:
                    raise

    if taste_line:
        _write_taste(vault_root, card_rel, clean_source, f"- {now.strftime('%Y-%m-%d')} · {taste_line}")
        card_updated = True

    from .records import log_daily_activity

    daily_status = "ok"
    if not is_private(card_info["frontmatter"].get("visibility")):  # the daily note is public
        daily_status = log_daily_activity(
            vault_root,
            rel_path=trials_rel,
            summary=f"{std_slug}: {clean_outcome}",
            project=card_project,
            action="standart denemesi",
        )
    out: dict[str, Any] = {
        "status": "RECORDED",
        "slug": std_slug,
        "trials_path": trials_rel,
        "card_path": card_rel,
        "card_updated": card_updated,
        "mode": mode,
    }
    if superseded:
        out["superseded"] = superseded
    if replaced:
        out["warning"] = f"Bu fark kartta zaten var ve bir maddenin yerine geçmiş; {supersedes if by_id else f'{supersedes}.'} maddeye dokunulmadı."
    if daily_status == "skipped":
        out["daily_note"] = "skipped"
    return out


# ---------------------------------------------------------------------------
# B3: card essence and project matching
# ---------------------------------------------------------------------------

# Kaçınılacaklar comes last, so it is the first to be clipped. Learned differences and techniques are in the
# essence because the next job gets only the essence: a lesson that stays in the card changes nothing.
ESSENCE_SECTIONS: tuple[str, ...] = (
    "Kontrol Listesi", TASTE_SECTION, LEARNED_SECTION, "Doğrulama", "Teknikler", "Kaçınılacaklar",
)
ESSENCE_LEARNED_MAX = 5
ESSENCE_TASTE_MAX = 3
ESSENCE_TASTE_CHARS = 160
_DATE_PREFIX_RE = re.compile(r"^([-*]\s+)\d{4}-\d{2}-\d{2} · ")
_UNSAID_REASON_RE = re.compile(r" · nedenini söylemedi( \(ajanın tahmini: .*)?$")  # a guess stays in the card
_LEARNED_PREFIX_RE = re.compile(r"^([-*]\s+)\d{4}-\d{2}-\d{2} · [^·]* · ")
ESSENCE_LEARNED_CHARS = 240  # one long difference must not take the room of the others
_LESSON_ID_RE = re.compile(r"(?:[-*]\s+)?\[(aas-[0-9a-f]{10} v[1-9][0-9]*)\]")
_AAS_ID_RE = re.compile(r"\baas-[0-9a-f]{10}\b")
# The fields AI Asset Studio's tools/aday.py writes, in its order.
_AAS_FIELDS = ("; geçerli değil:", " Geçerli:", " Aile:", " Teknik:", " Beğeni:", " Kalite:", " Kaynak:", " Kanıt:")
_WITHDRAWN_RE = re.compile(r"(?:[-*]\s+)?GERİ ÇEKİLDİ \[([^\]]+)\]")
_EXCLUSION_RE = re.compile(r"geçerli değil:", re.IGNORECASE)
_ITEM_START_RE = re.compile(r"^(?:[-*]|\d+[.)])\s+")
_SENTENCE_END_RE = re.compile(r"[.!?]\s+(?=(?:\*\*)?[A-ZÇĞİÖŞÜ])")
_NOT_SENTENCE_END_RE = re.compile(r"^(?:[-*]\s+(?:\[[ xX]\]\s*)?)?\d+$|(?:^|[\s(])(?:örn|vb|vd|vs|bkz|yak|yakl|min|maks|max|no)$", re.IGNORECASE)
DEFAULT_ESSENCE_CHARS = 2000
_PLACEHOLDER_RE = re.compile(r"^\s*(?:[-*]\s*(?:\[[ xX]\]\s*)?)?\([^()]*\)\s*$")


def _card_rel(slug: str) -> str:
    return f"Bilgi/Standartlar/{slug}/Kart.md"


def _split_card_sections(body: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    name: str | None = None
    for line in (body or "").splitlines():
        m = re.match(r"^(#{2,3})\s+(.*?)\s*$", line)
        if m:
            name = normalize_turkish(m.group(2))
            sections.setdefault(name, [])
            continue
        if name is not None:
            sections[name].append(line)
    return sections


def _section_items(lines: list[str]) -> list[str]:
    """Group a section's lines into items (a bullet plus its indented continuation lines)."""
    from brain_eleven.runtime.capture_safety import contains_any_secret
    from brain_eleven.runtime.secret_check import contains_secret

    items: list[list[str]] = []
    for raw in lines:
        line = raw.rstrip()
        if not line.strip():
            continue
        if contains_secret(line) or contains_any_secret(line):
            continue
        if _ITEM_START_RE.match(line):
            items.append([line])
        elif items:
            items[-1].append(line)
        else:
            items.append([line])
    out: list[str] = []
    for item in items:
        text = "\n".join(item)
        if _PLACEHOLDER_RE.match(text):
            continue  # untouched template placeholder such as "- (Kaçınılacak hata ...)"
        out.append(text)
    return out


def _first_sentence(text: str) -> str:
    for m in _SENTENCE_END_RE.finditer(text):
        if text[m.start()] != "." or not _NOT_SENTENCE_END_RE.search(text[: m.start()]):
            return text[: m.start() + 1]
    return text


def _clip_item(text: str, room: int) -> str:
    """Clip to *room*, but never inside or before a "geçerli değil:" sentence: a rule without its limit misleads."""
    if len(text) <= room:
        return text
    m = _EXCLUSION_RE.search(text)
    end = m.start() + len(_first_sentence(text[m.start() :])) if m else 0
    if end == len(text):
        return text
    return text[: max(end, room - 1)].rstrip() + "…"


def _essence_items(name: str, lines: list[str]) -> list[str]:
    """Items as the essence shows them: newest learned differences first, only the first sentence of a technique."""
    items = _section_items(lines)
    if name not in (LEARNED_SECTION, TASTE_SECTION, "Teknikler"):
        return items
    from brain_eleven.runtime.capture_safety import contains_any_secret
    from brain_eleven.runtime.secret_check import contains_secret

    # Joined first, then checked again: a secret split over two lines is only visible in one line.
    joined = [" ".join(item.split()) for item in items]
    joined = [t for t in joined if not (contains_secret(t) or contains_any_secret(t))]
    if name == TASTE_SECTION:
        joined = [_UNSAID_REASON_RE.sub("", t) for t in joined]
    if name == "Teknikler":
        return [_first_sentence(t) for t in joined]
    prefix, most, room = (
        (_DATE_PREFIX_RE, ESSENCE_TASTE_MAX, ESSENCE_TASTE_CHARS)
        if name == TASTE_SECTION
        else (_LEARNED_PREFIX_RE, ESSENCE_LEARNED_MAX, ESSENCE_LEARNED_CHARS)
    )
    recent = [prefix.sub(r"\1", t) for t in reversed(joined)][:most]
    return [_clip_item(t, room) for t in recent]


def essence_from_body(body: str, slug: str, *, max_chars: int = DEFAULT_ESSENCE_CHARS, header: str | None = None) -> str:
    """Return the card essence text: ``ESSENCE_SECTIONS`` in order, clipped at item boundaries.

    The last line is always ``Tam kart: Bilgi/Standartlar/<slug>/Kart.md``. Returns "" when all sections are empty.
    """
    sections = _split_card_sections(scrub_text(body))
    footer = f"Tam kart: {_card_rel(slug)}"
    parts: list[tuple[str, list[str]]] = []
    for name in ESSENCE_SECTIONS:
        items = _essence_items(name, sections.get(normalize_turkish(name), []))
        if items:
            parts.append((name, items))
    if not parts:
        return ""
    lines: list[str] = [header] if header else []
    used = sum(len(x) + 1 for x in lines) + len(footer)
    for name, items in parts:
        title = f"### {name}" + (" (örnek, kural değil)" if name == TASTE_SECTION else "")
        if used + len(title) + 1 > max_chars:
            continue
        kept: list[str] = []
        cost = len(title) + 1
        for item in items:
            if used + cost + len(item) + 1 > max_chars:
                continue  # a shorter item or section after it may still fit
            kept.append(item)
            cost += len(item) + 1
        if not kept:
            continue
        lines.append(title)
        lines.extend(kept)
        used += cost
    if len(lines) <= (1 if header else 0):
        return ""
    lines.append(footer)
    return "\n".join(lines)


def active_logs(conn: sqlite3.Connection, cards: list[str], project_norm: str, all_projects: bool) -> dict[str, str]:
    """Fetch only the companion logs of the selected cards, in batches."""
    logs = {}
    for start in range(0, len(cards), _SQL_CHUNK):
        batch = [card.removesuffix("Kart.md") + "Denemeler.md" for card in cards[start : start + _SQL_CHUNK]]
        placeholders = ",".join("?" for _ in batch)
        for log in conn.execute(
            "SELECT rel_path, body, visibility, validity, project, frontmatter_json FROM notes "
            f"WHERE note_type = 'standard_log' AND rel_path IN ({placeholders})", batch
        ):
            if _row_in_scope(log, project_norm=project_norm, all_projects=all_projects) and not row_is_untrusted(log):
                logs[log["rel_path"].removesuffix("Denemeler.md") + "Kart.md"] = log["body"]
    return logs


def active_card_body(vault_root: Path, slug: str, body: str, project: str = "") -> str:
    """Use the indexed companion log without opening private or unrelated files."""
    db = index_db_path(vault_root)
    if not db.is_file():
        sync_vault(vault_root)
    with closing(_connect(db)) as conn:
        logs = active_logs(conn, [_card_rel(slug)], normalize_turkish(project.strip()), False)
    return active_standard_body(body, logs.get(_card_rel(slug), ""))


def standard_essence(
    vault: str | Path,
    slug: str,
    *,
    max_chars: int = DEFAULT_ESSENCE_CHARS,
    header: str | None = None,
) -> dict[str, Any]:
    """Read ``Bilgi/Standartlar/<slug>/Kart.md`` and return its essence (see :func:`essence_from_body`)."""
    vault_root = validate_vault_root(vault)
    std_slug = _slug(_require_str(slug, "slug"))
    card_rel = _card_rel(std_slug)
    note = note_read(vault_root, card_rel)
    fm = note.get("frontmatter") or {}
    body = active_card_body(vault_root, std_slug, note["body"], str(fm.get("project") or ""))
    full = essence_from_body(body, std_slug, max_chars=10**9, header=header)
    text = essence_from_body(body, std_slug, max_chars=max_chars, header=header)
    if text and is_untrusted(card_rel, fm):
        full, text = f"{UNTRUSTED_LABEL}\n{full}", f"{UNTRUSTED_LABEL}\n{text}"
    return {
        "status": "OK" if text else "EMPTY",
        "slug": std_slug,
        "title": label_untrusted(str(fm.get("title") or std_slug), card_rel, fm),
        "card_path": card_rel,
        "sha256": note.get("sha256"),
        "chars": len(text),
        "full_chars": len(full),
        "truncated": text != full,
        "text": text,
    }


def _fold_set(values: Any) -> set[str]:
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple, set)):
        return set()
    return {normalize_turkish(str(v)) for v in values if str(v).strip()}


def matching_standards(
    vault: str | Path,
    project: str | None,
    *,
    project_tags: Any = None,
    tags: Any = None,
    items: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Active standards matching *project* (by name) or its tags / extra *tags* (by standard tags or domain).

    Each returned item gets a ``match_score``: 2 for a project-name match plus 1 per overlapping tag.
    Sorted best first; ties keep ``standard_list`` order.
    """
    if not project and not tags:
        return []
    if items is None:
        try:
            items = standard_list(vault).get("standards") or []
        except Exception:
            return []
    proj_fold = normalize_turkish(project) if project else ""
    want_tags = _fold_set(project_tags) | _fold_set(tags)
    if proj_fold:
        want_tags.add(proj_fold)
    out: list[dict[str, Any]] = []
    for item in items:
        if str(item.get("validity") or "valid").lower() == "rejected" or item.get("trust"):
            continue
        std_proj = normalize_turkish(str(item.get("project") or ""))
        std_tokens = _fold_set(item.get("tags") or [])
        if str(item.get("domain") or "").strip():
            std_tokens.add(normalize_turkish(str(item["domain"])))
        score = 0
        if proj_fold and std_proj and std_proj == proj_fold:
            score += 2
        score += len(want_tags & std_tokens)
        if score > 0:
            out.append({**item, "match_score": score})
    out.sort(key=lambda m: -m["match_score"])
    return out


def is_ambiguous_match(matched: list[dict[str, Any]]) -> bool:
    """True when two or more standards share the top match score."""
    return len(matched) >= 2 and matched[0]["match_score"] == matched[1]["match_score"]


def standard_load(
    vault: str | Path,
    slug: str | None = None,
    *,
    project: str | None = None,
    tags: Any = None,
    max_chars: int = DEFAULT_ESSENCE_CHARS,
    limit: int = 2,
) -> dict[str, Any]:
    """Essence of one standard (*slug*) or of up to *limit* standards matching *project* / *tags*."""
    if max_chars < 200:
        raise ValueError("max_chars must be at least 200")
    if slug:
        res = standard_essence(vault, slug, max_chars=max_chars)
        return {"status": res["status"], "count": 1 if res["text"] else 0, "standards": [res], "text": res["text"]}
    if not project and not tags:
        raise ValueError("standard-load needs a slug or --project / --tag")
    matched = matching_standards(vault, project, tags=tags)[: max(1, limit)]
    loaded: list[dict[str, Any]] = []
    for item in matched:
        slug_i = str(item.get("card_path") or "").split("/")[2] if item.get("card_path") else str(item["slug"])
        try:
            res = standard_essence(vault, slug_i, max_chars=max_chars, header=f"## {item.get('title') or slug_i}")
        except Exception:
            continue
        res["match_score"] = item["match_score"]
        loaded.append(res)
    text = "\n\n".join(r["text"] for r in loaded if r["text"])
    return {"status": "OK" if text else "EMPTY", "count": sum(1 for r in loaded if r["text"]), "standards": loaded, "text": text}


# --- B5: path-scoped Claude Code rule files and the AGENTS.md fallback block --------------------------

RULES_START = "<!-- b11-rules:start -->"
RULES_END = "<!-- b11-rules:end -->"
AGENTS_START = "<!-- b11-agents:start -->"
AGENTS_END = "<!-- b11-agents:end -->"
RULES_EXCLUDE_LINE = ".claude/rules/brain-*.md"
AGENTS_MAX_LINES = 15
RULE_ESSENCE_CHARS = DEFAULT_ESSENCE_CHARS
_RULE_PATTERN_RE = re.compile(r"^[A-Za-z0-9_\-./*?\[\]{},!@ +]+$")


def validate_rule_path_pattern(pattern: str) -> str:
    """A relative glob for a rule's ``paths:`` list (no newline, quote, absolute path or ``..``)."""
    value = _require_str(pattern, "paths").strip()
    if not value or len(value) > 200 or not _RULE_PATTERN_RE.match(value):
        raise ValueError(f"Invalid rule path pattern: {pattern!r}")
    if value.startswith("/") or re.match(r"^[A-Za-z]:", value) or ".." in value.split("/"):
        raise ValueError(f"Rule path pattern must be relative to the project: {pattern!r}")
    return value


def _rule_paths_from_fm(raw: Any) -> list[str]:
    values = raw if isinstance(raw, list) else ([raw] if isinstance(raw, str) else [])
    out: list[str] = []
    for value in values:
        try:
            clean = validate_rule_path_pattern(str(value))
        except ValueError:
            continue
        if clean not in out:
            out.append(clean)
    return out


def rule_file_name(slug: str) -> str:
    return f"brain-{slug}.md"


def _render_rule_file(paths: list[str], essence: str, existing: str | None) -> str:
    """Brain owns the frontmatter (``paths:``) and the marked block; owner text outside the markers stays."""
    fm = "---\npaths:\n" + "".join(f'  - "{p}"\n' for p in paths) + "---\n"
    block = f"{RULES_START}\n{essence.rstrip()}\n{RULES_END}"
    if existing is None:
        return f"{fm}{block}\n"
    body = existing
    if body.startswith("---"):
        end = body.find("\n---", 3)
        if end != -1:
            nl = body.find("\n", end + 4)
            body = body[nl + 1 :] if nl != -1 else ""
    start_i = body.find(RULES_START)
    end_i = body.find(RULES_END, start_i + len(RULES_START)) if start_i != -1 else -1
    if start_i != -1 and end_i != -1:
        body = body[:start_i] + block + body[end_i + len(RULES_END) :]
    else:
        body = block + "\n" + (("\n" + body.lstrip("\n")) if body.strip() else "")
    if not body.endswith("\n"):
        body += "\n"
    return fm + body


def _project_dir_checked(vault_root: Path, project_dir: str | Path) -> Path:
    root = Path(project_dir).expanduser()
    if not root.is_dir():
        raise ValueError(f"Project directory not found: {project_dir}")
    root = root.resolve()
    if root == vault_root or vault_root in root.parents or root in vault_root.parents:
        raise ValueError("Project directory must be outside the vault (and not contain it)")
    return root


def _inside(root: Path, target: Path) -> bool:
    try:
        target.resolve().relative_to(root)
        return True
    except (OSError, ValueError):
        return False


def _git_exclude_path(project_root: Path) -> Path | None:
    git_dir = project_root / ".git"
    if git_dir.is_dir() and not git_dir.is_symlink():
        return git_dir / "info" / "exclude"
    return None


def _ensure_git_exclude(project_root: Path, *, write: bool) -> str:
    """Status of the ``.claude/rules/brain-*.md`` line in ``.git/info/exclude`` (never touches .gitignore)."""
    path = _git_exclude_path(project_root)
    if path is None:
        return "no_git_dir"
    try:
        current = path.read_text(encoding="utf-8") if path.is_file() else ""
    except (OSError, UnicodeDecodeError):
        return "unreadable"
    if any(line.strip() == RULES_EXCLUDE_LINE for line in current.splitlines()):
        return "present"
    if not write:
        return "missing"
    if not _inside(project_root, path.parent if path.parent.exists() else project_root / ".git"):
        return "unsafe"
    path.parent.mkdir(parents=True, exist_ok=True)
    sep = "" if (not current or current.endswith("\n")) else "\n"
    path.write_text(current + sep + RULES_EXCLUDE_LINE + "\n", encoding="utf-8")
    return "added"


def _project_standards(vault_root: Path, project: str | None, project_tags: Any = None) -> list[dict[str, Any]]:
    return matching_standards(vault_root, project, project_tags=project_tags)


def agents_block(vault: str | Path, project: str, *, project_tags: Any = None) -> str:
    """At most ``AGENTS_MAX_LINES`` lines for a project's AGENTS.md (Codex fallback when hooks are off).

    Lists each matching standard's Kontrol Listesi, its full-card path and the ``brain_standard_load`` tool.
    Printed only; never written to a file.
    """
    vault_root = validate_vault_root(vault)
    matched = _project_standards(vault_root, project, project_tags)
    if not matched:
        return ""
    lines = [AGENTS_START, f"## Brain standartları ({project})"]
    tail = [
        "Tam kart için MCP `brain_standard_load` (slug ya da proje) veya `note-read <kart yolu>`.",
        AGENTS_END,
    ]
    budget = AGENTS_MAX_LINES - len(lines) - len(tail)
    for item in matched:
        slug = _slug(str(item.get("slug") or ""))
        if not slug or budget < 2:
            break
        try:
            note = note_read(vault_root, _card_rel(slug))
        except Exception:
            continue
        sections = _split_card_sections(str(note.get("body") or ""))
        checks = _section_items(sections.get(normalize_turkish("Kontrol Listesi"), []))
        title = str(item.get("title") or slug).replace("Standart: ", "", 1)
        lines.append(f"### {_single_line(title)} — {_card_rel(slug)}")
        budget -= 1
        for check in checks:
            if budget <= (1 if item is not matched[-1] else 0):
                break
            first = _single_line(check.splitlines()[0])[:160]
            lines.append(first if first.startswith("-") else f"- {first}")
            budget -= 1
    return "\n".join(lines + tail)


def standard_rules(
    vault: str | Path,
    project_dir: str | Path,
    *,
    project: str | None = None,
    dry_run: bool = False,
    exclude: bool = False,
) -> dict[str, Any]:
    """Write ``<project_dir>/.claude/rules/brain-<slug>.md`` for each matching standard that has ``paths``.

    Writes only when called explicitly (never from hooks or install). Unchanged files are left untouched.
    """
    from .hooks import resolve_project_label

    vault_root = validate_vault_root(vault)
    root = _project_dir_checked(vault_root, project_dir)
    proj = (project or "").strip() or resolve_project_label(vault_root, str(root))
    if not proj:
        raise ValueError("Project not resolved; pass --project or enroll the project directory")
    rules_dir = root / ".claude" / "rules"
    for part in (root / ".claude", rules_dir):
        if part.is_symlink() or (part.exists() and not part.is_dir()):
            raise ValueError(f"Unsafe rules directory: {part}")

    files: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for item in _project_standards(vault_root, proj):
        slug = _slug(str(item.get("slug") or ""))
        paths = list(item.get("paths") or [])
        if not paths:
            skipped.append({"slug": slug, "reason": "no_paths"})
            continue
        ess = standard_essence(vault_root, slug, max_chars=RULE_ESSENCE_CHARS)
        if ess.get("status") != "OK" or not ess.get("text"):
            skipped.append({"slug": slug, "reason": "empty_essence"})
            continue
        target = rules_dir / rule_file_name(slug)
        if target.is_symlink() or (target.exists() and not target.is_file()):
            skipped.append({"slug": slug, "reason": "unsafe_target"})
            continue
        existing = None
        if target.is_file():
            try:
                existing = target.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                skipped.append({"slug": slug, "reason": "unreadable_target"})
                continue
        text = _render_rule_file(paths, ess["text"], existing)
        if existing == text:
            status = "unchanged"
        else:
            status = ("would_create" if existing is None else "would_update") if dry_run else (
                "created" if existing is None else "updated"
            )
            if not dry_run:
                rules_dir.mkdir(parents=True, exist_ok=True)
                if not _inside(root, rules_dir):
                    raise ValueError("Rules directory escapes the project directory")
                tmp = target.with_name(target.name + ".tmp")
                tmp.write_text(text, encoding="utf-8")
                tmp.replace(target)
        files.append({"slug": slug, "path": str(target), "paths": paths, "status": status, "chars": len(text)})

    exclude_status = _ensure_git_exclude(root, write=exclude and not dry_run and bool(files))
    out: dict[str, Any] = {
        "status": "OK",
        "project": proj,
        "project_dir": str(root),
        "dry_run": dry_run,
        "files": files,
        "skipped": skipped,
        "git_exclude": exclude_status,
    }
    if exclude_status == "missing":
        out["advice"] = f"Kural dosyaları commit'lenmesin: `--exclude` ile .git/info/exclude'a `{RULES_EXCLUDE_LINE}` ekle."
    return out
