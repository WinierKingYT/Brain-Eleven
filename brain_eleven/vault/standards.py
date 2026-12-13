"""Stage 8 vault foundation: reusable quality standards under Bilgi/Standartlar/."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
from typing import Any

from .frontmatter import note_description, parse_note, validate_description
from .index import sync_vault
from .paths import is_safe_vault_file, validate_vault_root
from .search_text import normalize_turkish
from .writer import (
    NoteConflictError,
    note_create,
    note_edit,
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
        "- (İçerikten ayrılmış temel yapı ve stil teknikleri.)\n\n"
        "## Kaçınılacaklar\n\n"
        "- (Kaçınılacak hata ve anti-pattern'ler.)\n\n"
        "## Kontrol Listesi\n\n"
        "- [ ] Çıktı standart kartı ölçütlerini karşılıyor.\n\n"
        "## Araçlar\n\n"
        f"- `{tools_rel}/` altında şablon, parça kütüphanesi veya doğrulama script'i saklanır.\n"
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
                trial_count = sum(1 for ln in log_body.splitlines() if ln.startswith("## "))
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

        standards.append(
            {
                "slug": str(fm.get("standard") or entry.name),
                "title": str(fm.get("title") or entry.name),
                "domain": str(fm.get("domain") or ""),
                "project": str(fm.get("project") or ""),
                "tags": tag_list,
                "reference": str(fm.get("reference") or ""),
                "validity": str(fm.get("validity") or "valid"),
                "card_path": f"Bilgi/Standartlar/{entry.name}/Kart.md",
                "trials_path": f"Bilgi/Standartlar/{entry.name}/Denemeler.md",
                "trials_count": trial_count,
                "tools_count": tools_count,
                "paths": path_list,
                "description": note_description(fm),
            }
        )

    return {"status": "OK", "count": len(standards), "standards": standards}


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
) -> dict[str, Any]:
    """Append a trial evaluation to Denemeler.md and optionally fold diff_note into Kart.md."""
    if mode not in _MODES:
        raise ValueError(f"mode must be one of {sorted(_MODES)}")
    clean_outcome = _single_line(_require_str(outcome, "outcome"))
    if not clean_outcome:
        raise ValueError("outcome cannot be empty")
    tokens = _validate_nonneg_int(tokens, "tokens")
    turns = _validate_nonneg_int(turns, "turns")

    clean_feedback = _single_line(_require_str(feedback, "feedback"))
    clean_diff = _single_line(_require_str(diff_note, "diff_note"))
    for piece in (clean_outcome, clean_feedback, clean_diff):
        if piece:
            validate_note_content_safe(piece)

    vault_root = validate_vault_root(vault)
    std_slug = _slug(_require_str(slug, "slug"))
    card_rel = f"Bilgi/Standartlar/{std_slug}/Kart.md"
    trials_rel = f"Bilgi/Standartlar/{std_slug}/Denemeler.md"

    # Verify Kart.md exists before recording against Denemeler.md.
    card_info = note_read(vault_root, card_rel)
    card_project = str(card_info["frontmatter"].get("project") or "")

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
    if clean_diff:
        stamp = now.strftime("%Y-%m-%d")
        diff_line = f"- ({stamp}) {clean_diff}\n"
        for attempt in range(5):
            card_cur = note_read(vault_root, card_rel)
            addition = diff_line if "## Öğrenilen Farklar" in card_cur["body"] else f"## Öğrenilen Farklar\n\n{diff_line}"
            try:
                note_edit(vault_root, card_rel, expected_hash=card_cur["sha256"], append=addition)
                card_updated = True
                break
            except NoteConflictError:
                if attempt == 4:
                    raise

    from .records import log_daily_activity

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
    if daily_status == "skipped":
        out["daily_note"] = "skipped"
    return out


# ---------------------------------------------------------------------------
# B3: card essence (Kontrol Listesi + Kaçınılacaklar) and project matching
# ---------------------------------------------------------------------------

ESSENCE_SECTIONS: tuple[str, ...] = ("Kontrol Listesi", "Kaçınılacaklar")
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
        if re.match(r"^\s*[-*]\s+", line) and not line.startswith((" ", "\t")):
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


def essence_from_body(body: str, slug: str, *, max_chars: int = DEFAULT_ESSENCE_CHARS, header: str | None = None) -> str:
    """Return the card essence text: Kontrol Listesi then Kaçınılacaklar, clipped at item boundaries.

    The last line is always ``Tam kart: Bilgi/Standartlar/<slug>/Kart.md``. Returns "" when both sections are empty.
    """
    sections = _split_card_sections(body)
    footer = f"Tam kart: {_card_rel(slug)}"
    parts: list[tuple[str, list[str]]] = []
    for name in ESSENCE_SECTIONS:
        items = _section_items(sections.get(normalize_turkish(name), []))
        if items:
            parts.append((name, items))
    if not parts:
        return ""
    lines: list[str] = [header] if header else []
    used = sum(len(x) + 1 for x in lines) + len(footer)
    for name, items in parts:
        title = f"### {name}"
        if used + len(title) + 1 > max_chars:
            break
        kept: list[str] = []
        cost = len(title) + 1
        for item in items:
            if used + cost + len(item) + 1 > max_chars:
                break
            kept.append(item)
            cost += len(item) + 1
        if not kept:
            break
        lines.append(title)
        lines.extend(kept)
        used += cost
    if len(lines) <= (1 if header else 0):
        return ""
    lines.append(footer)
    return "\n".join(lines)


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
    full = essence_from_body(note.get("body") or "", std_slug, max_chars=10**9, header=header)
    text = essence_from_body(note.get("body") or "", std_slug, max_chars=max_chars, header=header)
    return {
        "status": "OK" if text else "EMPTY",
        "slug": std_slug,
        "title": str(fm.get("title") or std_slug),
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
        if str(item.get("validity") or "valid").lower() == "rejected":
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
