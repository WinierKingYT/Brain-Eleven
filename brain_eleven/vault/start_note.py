"""Start note of a new project: earlier rules, decisions, liked work and lessons that fit its topic."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import re
import sqlite3
from typing import Any

from ..projects.registry import ProjectRegistry
from .compilations import _parse_fm
from .frontmatter import first_meaningful_sentence, note_description, soz_suffix
from .index import (
    _connect,
    _norm_rel_fold,
    _replaced_paths,
    _row_in_scope,
    _row_soz,
    _scrub_secret_lines,
    index_db_path,
    row_is_untrusted,
    search_notes,
    sync_vault,
)
from .paths import state_dir_for_vault, validate_vault_root
from .search_text import normalize_turkish, tokenize
from .standards import TASTE_SECTION, _section_lines, _UNSAID_REASON_RE

_TYPES = {"rules": "decision", "decision": "decision", "standard": "standard", "learning": "learning"}
_SECTIONS = (("decision", "Eski kararlar ve kurallar"), ("standard", "Stil ve örnek kartlar"), ("learning", "Dersler ve hatalar"))
_PER_SECTION = 6
_RULE_LINES = 5
_LINE_CHARS = 260


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _LINE_CHARS else text[: _LINE_CHARS - 1].rstrip() + "…"


def _named_in(topic: str, project: str) -> bool:
    """A project whose name starts with a word of the topic (roblox: robloxdisign)."""
    name = normalize_turkish(project)
    return any(len(tok) >= 5 and any(part.startswith(tok) for part in [name, *tokenize(name)]) for tok in tokenize(topic))


def write_start_note(vault: str | Path, project: str, topic: str, *, similar: list[str] | None = None) -> dict[str, Any]:
    """Write ``Projeler/<project>/Başlangıç.md`` once, from notes of other projects and shared notes.

    Notes come from a search for *topic* and from the rules, decisions and lessons of *similar* projects (named by the
    caller, or whose name is in the topic). Client projects are never a source. Nothing found: no note is written.
    """
    from .writer import NoteExistsError, note_create, note_edit, note_read

    topic = " ".join((topic or "").split())
    if not topic:
        raise ValueError("--konu cannot be empty")
    root = validate_vault_root(vault)
    sync_vault(root)
    own = normalize_turkish(project)
    registry = ProjectRegistry(state_dir_for_vault(root) / "project-registry.json")

    with closing(_connect(index_db_path(root))) as conn:
        conn.row_factory = sqlite3.Row
        hidden = _replaced_paths(conn)
        rows = {
            r["rel_path"]: r
            for r in conn.execute("SELECT * FROM notes ORDER BY updated_at DESC, rel_path")
            if (r["note_type"] or "") in _TYPES
            and r["rel_path"] not in hidden
            and _row_in_scope(r, project_norm="", all_projects=True)
            and not row_is_untrusted(r)
            and normalize_turkish(r["project"] or "") != own
            and not registry.is_client_project(r["project"] or "")
        }
        names = {str(r[0]).strip() for r in conn.execute("SELECT DISTINCT project FROM notes") if (r[0] or "").strip()}
    known = {normalize_turkish(n): n for n in names if normalize_turkish(n) != own}
    related: dict[str, str] = {}
    for name in similar or []:
        key = normalize_turkish(name.strip())
        if key not in known:
            raise ValueError(f"--benzer: no notes of a project named {name!r}; known: {', '.join(sorted(known.values()))}")
        if registry.is_client_project(known[key]):
            raise ValueError(f"--benzer: {known[key]!r} is a client project, its notes stay there")
        related[key] = known[key]
    related.update({k: n for k, n in known.items() if _named_in(topic, n) and not registry.is_client_project(n)})

    picked: dict[str, list[sqlite3.Row]] = {kind: [] for kind, _ in _SECTIONS}
    hits = search_notes(
        root, topic, all_projects=True, limit=40, filter_stop_words=True, min_score=1.2, require_strong_match=True,
        note_types=list(_TYPES), trusted_only=True, auto_sync=False,
    )
    ordered = [r for r in rows.values() if normalize_turkish(r["project"] or "") in related]
    ordered += [rows[h["rel_path"]] for h in hits if h["rel_path"] in rows]
    for row in ordered:
        bucket = picked[_TYPES[row["note_type"]]]
        # Companion rules reach every session already.
        if row not in bucket and len(bucket) < _PER_SECTION and not _norm_rel_fold(row["rel_path"]).startswith("companion/"):
            bucket.append(row)

    lines: list[str] = []
    for kind, heading in _SECTIONS:
        if picked[kind]:
            lines += ["", f"## {heading}", ""]
        for row in picked[kind]:
            body = "\n".join(_scrub_secret_lines(row["body"] or ""))
            rules = [f"  {_clip(ln.strip())}" for ln in body.splitlines() if ln.startswith("- ")][:_RULE_LINES]
            rules = rules if row["note_type"] == "rules" else []
            text = "" if rules else note_description(_parse_fm(row)) or first_meaningful_sentence(body)
            origin = f" · {row['project']}" if row["project"] else ""
            link = re.sub(r"\.md$", "", row["rel_path"], flags=re.IGNORECASE)
            lines.append(_clip(f"- [[{link}]]{origin}{soz_suffix(_row_soz(row['frontmatter_json']))}: {text}"))
            lines += rules
            if kind == "standard":
                taste = [_UNSAID_REASON_RE.sub("", ln) for ln in _section_lines(body, TASTE_SECTION) if ln.startswith("- ")]
                lines += [f"  {_clip(ln)}" for ln in taste[-3:]]
    if not lines:
        return {"status": "NOTHING_FOUND", "path": None}

    rel = f"Projeler/{project}/Başlangıç.md"
    body = (
        f"# {project} — Başlangıç\n\n**Konu:** {topic}\n\n"
        "Eski işlerden seçildi. Örnektir, bu projenin kararı değildir: işe yarayanın notunu aç, burada geçerliyse uygula; ilgisiz satırı sil. "
        "Eleven'ın bu projedeki sözü üstündür.\n" + "\n".join(lines) + "\n"
    )
    try:
        note_create(
            root, rel, body, allow_similar=True, log_daily=False,
            frontmatter={"title": f"{project} — Başlangıç", "type": "reference", "project": project, "scope": "project", "soz": "ajan"},
        )
    except NoteExistsError:
        return {"status": "EXISTS", "path": rel}
    threads = note_read(root, f"Projeler/{project}/Threads.md")
    note_edit(
        root, threads["path"], expected_hash=threads["sha256"],
        append=f"- [ ] İşe başlamadan [[Projeler/{project}/Başlangıç]] notunu oku: eski karar, stil ve hatalar. Okuyunca bu satırı kapat.\n",
    )
    return {"status": "CREATED", "path": rel, "similar_projects": sorted(related.values()), "notes": sum(map(len, picked.values()))}
