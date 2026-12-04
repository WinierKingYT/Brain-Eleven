"""Stage 8 vault foundation: reusable quality standards under Bilgi/Standartlar/."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re
from typing import Any

from .frontmatter import parse_note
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
) -> dict[str, Any]:
    """Create a standard folder (`Kart.md`, `Denemeler.md`, `Araçlar/`) under Bilgi/Standartlar/."""
    clean_name = _require_str(name, "name")
    if not clean_name:
        raise ValueError("Standard name cannot be empty")
    clean_domain = _require_str(domain, "domain")
    clean_ref = _require_str(reference, "reference")
    clean_summary = _require_str(summary, "summary")
    clean_project = _require_str(project, "project")
    clean_tags = [_single_line(_require_str(t, "tag")) for t in (tags or []) if isinstance(t, str) and t.strip()]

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
