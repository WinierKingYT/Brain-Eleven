"""v2 vault & installation health diagnostics (doctor).

Replaces v1.5 approval-queue/service diagnostics with note-level quality
checks (broken wikilinks, stale drafts, conflicting active notes, oversized
Companion files) plus out-of-vault SQLite index and Claude hook/skill health.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from typing import Any
import unicodedata

from brain_eleven import __version__
from brain_eleven.projects.registry import ProjectRegistry

from .embeddings import AUTO_PROBE_FILENAME, EMBED_CONFIG_FILENAME
from .frontmatter import SOZ_LABELS, note_soz, parse_note, read_note_text
from .index import LAST_FULL_SYNC_FILENAME, _replaced_paths, drop_corrupt_index, index_db_path, sync_vault
from .paths import VAULT_DIRS, is_v2_vault, state_dir_for_vault, validate_vault_root
from .search_text import normalize_turkish
from .writer import recover_intents

_STALE_DRAFT_DAYS = 30
_COMPANION_MAX_CHARS = 3000


def _read_json_safe(path: Path, default: Any = None) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return default


def _parse_iso(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _scan_note_quality(vault_root: Path, db_path: Path) -> dict[str, Any]:
    """Scan indexed notes for unresolved/ambiguous links, stale drafts, and topic conflicts."""
    unresolved_links: list[dict[str, str]] = []
    ambiguous_links: list[dict[str, str]] = []
    stale_drafts: list[str] = []
    conflicts: list[dict[str, Any]] = []

    if not db_path.is_file():
        return {
            "broken_links": unresolved_links,
            "unresolved_links": unresolved_links,
            "ambiguous_links": ambiguous_links,
            "stale_drafts": stale_drafts,
            "conflicts": conflicts,
        }

    with closing(sqlite3.connect(os.fspath(db_path), timeout=5.0)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT rel_path, title, note_type, project, status, validity, visibility, topic, updated_at FROM notes"
        ).fetchall()
        link_rows = conn.execute(
            """
            SELECT l.src_rel, l.target_raw, l.kind, l.status
            FROM links l
            JOIN notes n ON n.rel_path = l.src_rel
            WHERE l.status IN ('unresolved', 'ambiguous')
              AND COALESCE(LOWER(n.validity), 'valid') != 'rejected'
            ORDER BY l.src_rel, l.target_raw, l.kind
            """
        ).fetchall()
        replaced = _replaced_paths(conn)  # search already hides these, so they are not a second active note

    for lrow in link_rows:
        src_rel = lrow["src_rel"]
        if unicodedata.normalize("NFC", src_rel).casefold().startswith(("arşiv/", "günlük/")):
            continue  # archives and the daily log may name notes that are gone
        item = {"source": src_rel, "target": lrow["target_raw"], "kind": lrow["kind"]}
        if lrow["status"] == "ambiguous":
            ambiguous_links.append(item)
        else:
            unresolved_links.append(item)

    cutoff = datetime.now(timezone.utc) - timedelta(days=_STALE_DRAFT_DAYS)
    topic_groups: dict[tuple[str, str], list[str]] = {}

    for row in rows:
        rel = row["rel_path"]
        rel_fold = unicodedata.normalize("NFC", rel).casefold()
        if rel_fold.startswith("arşiv/"):
            continue
        validity = str(row["validity"] or "valid").lower()
        if validity == "rejected":
            continue

        if str(row["note_type"] or "") == "learning" and str(row["status"] or "") == "draft":
            dt = _parse_iso(str(row["updated_at"] or ""))
            if dt is not None and dt < cutoff:
                stale_drafts.append(rel)

        topic = str(row["topic"] or "").strip()
        if topic and rel not in replaced and not normalize_turkish(topic).startswith(("model karnesi", "skill - ")):
            key = (normalize_turkish(str(row["project"] or "")), normalize_turkish(topic))
            topic_groups.setdefault(key, []).append(rel)

    for (proj_key, topic_key), paths in topic_groups.items():
        if len(paths) > 1:
            conflicts.append({"project": proj_key or "global", "topic": topic_key, "notes": sorted(paths)})

    return {
        "broken_links": unresolved_links,
        "unresolved_links": unresolved_links,
        "ambiguous_links": ambiguous_links,
        "stale_drafts": stale_drafts,
        "conflicts": conflicts,
    }


def _codex_health(
    vault_root: Path, state_dir: Path, manifest: dict[str, Any], home: str | Path | None
) -> dict[str, Any] | None:
    """B12: Codex hook state. Codex keeps hook trust itself (not readable here), so the signal for a
    granted `/hooks` trust is a recorded Codex hook run."""
    from brain_eleven.runtime.install import client_file_state, client_paths, hook_can_run

    entry = (manifest.get("clients") or {}).get("codex")
    if not isinstance(entry, dict) or not isinstance(entry.get("entries"), dict) or not entry["entries"]:
        return None
    path = Path(entry["path"]) if isinstance(entry.get("path"), str) and entry["path"] else client_paths(home)["codex"]
    file_state = client_file_state(path)
    configured = False
    if file_state == "OK":
        doc = _read_json_safe(path, {})
        hooks_map = doc.get("hooks") if isinstance(doc, dict) and isinstance(doc.get("hooks"), dict) else {}
        configured = all(hook_can_run(hooks_map.get(ev), vault_root, "codex") for ev in entry["entries"])
    by_client = _read_json_safe(state_dir / "last-hook-by-client.json", {})
    last = by_client.get("codex") if isinstance(by_client, dict) else None
    return {
        "configured": configured,
        "file": file_state,
        "path": str(path),
        "installed_at": entry.get("installed_at"),
        "last_seen": last.get("at") if isinstance(last, dict) else None,
        "last_event": last.get("event") if isinstance(last, dict) else None,
        "trust": "REVIEW_IN_CODEX_HOOKS",
    }


def _antigravity_health(vault_root: Path, home: str | Path | None) -> dict[str, Any]:
    """Read-only state of our own entry in Antigravity's hooks.json (``entry_state``). Never raises, never writes."""
    path_text = ""
    try:
        from brain_eleven.runtime import antigravity_hook as ag

        path_text = str(ag.hooks_path(home))
        return {"state": ag.entry_state(vault_root, home=home), "path": path_text, "in_use": ag.in_use(home)}
    except Exception:
        return {"state": "bozuk", "path": path_text}


def _long_standard_essences(vault_root: Path) -> list[dict[str, Any]]:
    """B3: standard cards whose essence exceeds the hook budget (fail-open)."""
    try:
        from .standards import DEFAULT_ESSENCE_CHARS, essence_from_body, standard_list
        from .frontmatter import parse_note

        out: list[dict[str, Any]] = []
        for item in standard_list(vault_root).get("standards") or []:
            card_rel = str(item.get("card_path") or "")
            card = vault_root / card_rel
            if not card_rel or not card.is_file():
                continue
            _, body = parse_note(card.read_text(encoding="utf-8-sig", errors="replace"))
            slug = card_rel.split("/")[2]
            chars = len(essence_from_body(body, slug, max_chars=10**9))
            if chars > DEFAULT_ESSENCE_CHARS:
                out.append({"card_path": card_rel, "chars": chars, "limit": DEFAULT_ESSENCE_CHARS})
        return out
    except Exception:
        return []


def _standard_usage_safe(vault_root: Path) -> dict[str, Any]:
    """B2: last 7 days of standard usage (fail-open)."""
    try:
        from .standard_usage import usage_summary

        return usage_summary(vault_root, days=7)
    except Exception:
        return {"days": 7, "events_total": 0, "standards": {}, "lines": []}


_SOZ_TYPES = ("decision", "learning")


def _count_soz(db_path: Path) -> dict[str, Any]:
    """2.9.0: whose word the live decision/learning notes are, and notes whose ``soz`` is not a known value."""
    counts = {**dict.fromkeys(SOZ_LABELS, 0), "belirtilmedi": 0}
    invalid: list[str] = []
    try:
        with closing(sqlite3.connect(str(db_path))) as conn:
            for rel, note_type, validity, fm_json in conn.execute(
                "SELECT rel_path, note_type, validity, frontmatter_json FROM notes ORDER BY rel_path"
            ):
                if str(validity or "").lower() == "rejected":
                    continue
                fm = json.loads(fm_json or "{}")
                soz = note_soz(fm)
                if fm.get("soz") and not soz:
                    invalid.append(rel)
                if note_type in _SOZ_TYPES:
                    counts[soz or "belirtilmedi"] += 1
    except (sqlite3.Error, ValueError, AttributeError):
        return {"counts": {}, "invalid": []}
    return {"counts": counts, "invalid": invalid}


def _count_without_description(db_path: Path) -> int:
    """B7: notes with no frontmatter ``description`` (counted only; doctor suggests nothing)."""
    import sqlite3
    from contextlib import closing

    from .frontmatter import note_description

    try:
        with closing(sqlite3.connect(str(db_path))) as conn:
            count = 0
            for (fm_json,) in conn.execute("SELECT frontmatter_json FROM notes"):
                try:
                    fm = json.loads(fm_json or "{}")
                except ValueError:
                    fm = {}
                if not note_description(fm if isinstance(fm, dict) else {}):
                    count += 1
            return count
    except Exception:
        return 0


def _untrusted_outside_inbox(db_path: Path) -> list[str]:
    """Notes in Bilgi/ or Projeler/ that hooks skip because they carry `trust: untrusted`."""
    import sqlite3
    from contextlib import closing

    from .index import row_is_untrusted

    try:
        with closing(sqlite3.connect(str(db_path))) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT rel_path, frontmatter_json FROM notes ORDER BY rel_path")
            return [r["rel_path"] for r in rows if r["rel_path"].startswith(("Bilgi/", "Projeler/")) and row_is_untrusted(r)]
    except sqlite3.Error:
        return []


def _data_sufficiency_safe(vault_root: Path, index_ok: bool) -> dict[str, Any]:
    """B35: real-data gate for re-measuring search; informational, never changes READY."""
    if not index_ok:
        return {}
    try:
        from brain_eleven.runtime.data_gate import data_sufficiency

        return data_sufficiency(vault_root, synced=True)
    except Exception:
        return {}


def _backup_lines_safe(vault_root: Any) -> list[str]:
    try:
        from brain_eleven.runtime.backup import ozet_satirlari

        return list(ozet_satirlari(vault_root))
    except Exception:
        return []


def doctor(
    vault: str | Path,
    *,
    home: str | Path | None = None,
    fix: bool = False,
    fix_tags: bool = False,
) -> dict[str, Any]:
    """Run full v2 health check over vault layout, SQLite index, quality, and Claude hooks/skills."""
    from brain_eleven.runtime.install import SHORT_COMMANDS, SKILLS, client_file_state, client_paths, hook_can_run

    vault_root = validate_vault_root(vault)
    state_dir = state_dir_for_vault(vault_root)
    advice: list[str] = []

    vault_exists = vault_root.is_dir() and is_v2_vault(vault_root)
    missing_dirs = [d for d in VAULT_DIRS if not (vault_root / d).is_dir()] if vault_root.is_dir() else list(VAULT_DIRS)
    vault_ok = vault_exists and not missing_dirs
    folder_found = vault_root.is_dir()
    if not folder_found:
        # B51: the whole folder is gone; a fresh init-vault there would hide a moved vault behind an empty one.
        advice.append(
            f'Vault folder not found: {vault_root}. If you moved it, run `python -m brain_eleven --vault "<new folder>" install`; '
            f'for a new empty vault run `python -m brain_eleven init-vault "{vault_root}"`.'
        )
    elif not vault_ok:
        advice.append(f'Run `python -m brain_eleven init-vault "{vault_root}"` to create missing v2 vault folders.')

    # Intent recovery + SQLite index check
    recovered = {"recovered": 0, "cleaned": 0}
    index_ok = False
    index_total = 0
    maps_regenerated: dict[str, Any] | None = None
    tags_fixed: dict[str, Any] | None = None
    db_path = index_db_path(vault_root)
    if vault_exists:
        try:
            recovered = recover_intents(vault_root)
            drop_corrupt_index(db_path)  # also finds damage in pages an incremental sync does not read
            sync_res = sync_vault(vault_root)
            index_ok = True
            index_total = int(sync_res["total"])
        except Exception as exc:
            advice.append(f"SQLite index sync failed ({type(exc).__name__}); try deleting {db_path} and running `sync`.")
        if fix_tags and index_ok:
            from .tags import fix_vault_tags

            tags_fixed = fix_vault_tags(vault_root)
            index_total = int(sync_vault(vault_root)["total"])
        if fix and index_ok:
            from .project_map import generate_all_project_maps

            maps_regenerated = generate_all_project_maps(vault_root)
            index_total = int(sync_vault(vault_root)["total"])

    quality = (
        _scan_note_quality(vault_root, db_path)
        if index_ok
        else {"broken_links": [], "unresolved_links": [], "ambiguous_links": [], "stale_drafts": [], "conflicts": []}
    )
    unknown_tags: list[dict[str, Any]] = []
    compilation_candidates: list[dict[str, Any]] = []
    stale_mined_notes: list[dict[str, Any]] = []
    if index_ok:
        from .compilations import compile_candidates
        from .mining import find_stale_mined_notes
        from .tags import list_tags

        tag_info = list_tags(vault_root)
        unknown_tags = tag_info["unknown"]
        if unknown_tags and tag_info["dictionary_exists"] and tag_info["canonical"]:
            advice.append(
                f"{len(unknown_tags)} unknown/non-canonical tag(s) detected; review `tags` or run `doctor --fix-tags`."
            )
        comp_info = compile_candidates(vault_root, all_projects=True)
        compilation_candidates = comp_info["candidates"]
        if compilation_candidates:
            advice.append(
                f"{len(compilation_candidates)} lesson cluster(s) ready to compile; run `compile-candidates`."
            )
        stale_mined_notes = find_stale_mined_notes(vault_root, days=60)
        if stale_mined_notes:
            advice.append(
                f"{len(stale_mined_notes)} mined note(s) older than 60 days have 0 backlinks and are uncompiled; review with `mine report`."
            )
    if quality["unresolved_links"]:
        advice.append(
            f"{len(quality['unresolved_links'])} unresolved [[wikilink]](s) detected; update or repair target notes."
        )
    if quality["ambiguous_links"]:
        advice.append(
            f"{len(quality['ambiguous_links'])} ambiguous link(s) detected; disambiguate with folder path."
        )
    if quality["stale_drafts"]:
        advice.append(f"{len(quality['stale_drafts'])} draft learning(s) older than {_STALE_DRAFT_DAYS} days.")
    if quality["conflicts"]:
        advice.append(f"{len(quality['conflicts'])} topic(s) have multiple active notes; merge or mark obsolete ones validity: rejected.")

    oversized_targets: list[Path] = [
        vault_root / "Companion" / "Last-Session.md",
        vault_root / "Companion" / "Threads.md",
    ]
    proj_root = vault_root / "Projeler"
    if proj_root.is_dir():
        for sub in sorted(proj_root.iterdir(), key=lambda p: p.name.casefold()):
            if sub.name.startswith(".") or not sub.is_dir():
                continue
            oversized_targets.append(sub / "Last-Session.md")
            oversized_targets.append(sub / "Threads.md")

    oversized_companion: list[str] = []
    for p in oversized_targets:
        rel = p.relative_to(vault_root).as_posix()
        if p.is_file():
            try:
                raw_text = read_note_text(p)
                _, body_text = parse_note(raw_text)
                if len(body_text) > _COMPANION_MAX_CHARS:
                    oversized_companion.append(rel)
            except OSError:
                pass
    if oversized_companion:
        advice.append(
            f"Oversized companion file(s) ({', '.join(oversized_companion)}); run `python -m brain_eleven --vault \"{vault_root}\" companion-compact`. Open topics stay in Threads.md; mark finished ones `**Durum:** kapandı` first."
        )

    root_cards: list[dict[str, str]] = []
    if vault_root.is_dir():
        from .writer import root_card_name

        for child in sorted(vault_root.iterdir(), key=lambda p: p.name.casefold()):
            if child.is_file() and root_card_name(child.name):
                root_cards.append(
                    {"path": child.name, "should_be": f"Projeler/<proje>/{child.name} ya da Companion/{child.name}"}
                )
    for item in root_cards:
        advice.append(
            f"Kasa kökünde devir kartı var: {item['path']}. Yeri {item['should_be']}; "
            "kök kart yeni oturumlarda okunmaz. İçeriği doğru yere kendin taşı (otomatik taşınmaz, silinmez)."
        )

    # Claude hooks & skills check
    manifest = _read_json_safe(state_dir / "installation.json", {"clients": {}})
    if not isinstance(manifest, dict):
        manifest = {"clients": {}}
    clients_health: dict[str, Any] = {}
    claude_path = client_paths(home)["claude"]
    file_state = client_file_state(claude_path)
    doc = _read_json_safe(claude_path, {})
    if not isinstance(doc, dict):
        doc = {}
    entry = (manifest.get("clients") or {}).get("claude")
    configured = False
    if isinstance(entry, dict) and isinstance(entry.get("entries"), dict) and entry["entries"] and file_state == "OK":
        hooks_map = doc.get("hooks") if isinstance(doc.get("hooks"), dict) else {}
        configured = all(hook_can_run(hooks_map.get(ev), vault_root, "claude") for ev in entry["entries"])
    clients_health["claude"] = {"configured": configured, "file": file_state, "path": str(claude_path)}
    if not configured:
        advice.append(f'Claude hooks are not configured; run `python -m brain_eleven --vault "{vault_root}" install`.')

    codex_health = _codex_health(vault_root, state_dir, manifest, home)
    if codex_health is not None:
        clients_health["codex"] = codex_health
        if not codex_health["configured"]:
            advice.append(
                f'Codex hooks are recorded but missing or unable to run in {codex_health["path"]}; run `python -m brain_eleven --vault "{vault_root}" install --client codex`.'
            )
        elif not codex_health["last_seen"]:
            advice.append(
                "Codex hook'ları kurulu ama hiç çalışmadı: Codex'te `/hooks` ekranında Brain hook'larını güvenilir işaretle."
            )

    ag_health = _antigravity_health(vault_root, home)
    clients_health["antigravity"] = ag_health
    if ag_health["state"] == "dosya_bozuk":
        advice.append(f'Antigravity hooks.json okunamıyor, elle düzeltilmeli: {ag_health["path"]}')
    elif ag_health["state"] == "bozuk":
        advice.append(
            f'Antigravity hook girdisi bozuk; run `python -m brain_eleven --vault "{vault_root}" install --client antigravity`.'
        )

    home_root = Path(home) if home else Path.home()
    skills_dir = home_root / ".claude" / "skills"
    installed_skills = [name for name in SKILLS if (skills_dir / name / "SKILL.md").is_file()]
    missing_skills = [name for name in SKILLS if name not in installed_skills]
    skills_ok = len(missing_skills) == 0
    if not skills_ok:
        advice.append(f"Missing skill(s): {', '.join(missing_skills)}; run `install`.")
    if codex_health is not None:
        codex_dir = home_root / ".agents" / "skills"
        codex_health["skills_missing"] = [
            name
            for name in SKILLS
            if not (codex_dir / name / "SKILL.md").is_file()
            or (name in SHORT_COMMANDS and not (codex_dir / name / "agents" / "openai.yaml").is_file())
        ]
        if codex_health["skills_missing"]:
            advice.append("Codex'te kısa komutlar ve beceriler eksik; run `install --client claude --client codex`.")

    reg_path = state_dir / "project-registry.json"
    projects_count = 0
    project_labels: list[str] = []
    roots_missing: list[dict[str, str]] = []
    if reg_path.is_file():
        try:
            active = [p for p in ProjectRegistry(reg_path).list_projects() if p.get("status") == "active"]
            projects_count = len(active)
            project_labels = sorted((str(p.get("project_label") or "") for p in active), key=str.lower)
            # B49: an enrolled folder that is gone (moved, renamed or deleted) no longer maps its sessions.
            roots_missing = sorted(
                (
                    {"project_label": str(p.get("project_label") or ""), "root": str(p.get("root") or "")}
                    for p in active
                    if p.get("root") and not Path(str(p["root"])).is_dir()
                ),
                key=lambda item: item["project_label"].lower(),
            )
        except Exception:
            projects_count = 0
            project_labels = []
            roots_missing = []
    for item in roots_missing:
        advice.append(
            f"Proje klasörü bulunamadı: {item['project_label']} ({item['root']}). Taşıdıysan "
            f"`project tasi \"{item['root']}\" <yeni-klasör>`, bittiyse `project arsivle \"{item['root']}\"`."
        )

    last_hook = _read_json_safe(state_dir / "last-hook.json", {})
    if not isinstance(last_hook, dict):
        last_hook = {}
    hook_ok = last_hook.get("status") != "ERROR"
    if not hook_ok:
        advice.append(f"Last hook recorded error ({last_hook.get('error')}); check hook payload and vault permissions.")

    from .embeddings import get_embed_stats
    from .index import read_last_full_sync

    last_full_sync = read_last_full_sync(vault_root) if index_ok else None
    embed_stats = get_embed_stats(vault_root, db_path=db_path)
    if embed_stats.get("config_error"):
        advice.append(f"Embedding config warning ({embed_stats['config_error']}); inspect `embed status`.")
    elif embed_stats["enabled"] and embed_stats["pending_count"] > 0:
        advice.append(
            f"{embed_stats['pending_count']} note(s) pending embedding; run `python -m brain_eleven --vault \"{vault_root}\" embed sync`."
        )
    if embed_stats.get("mode") == "auto":
        # B16: auto vectors wait only for the model; say the one command that turns them on.
        from .embeddings import auto_vector_state

        auto_state = auto_vector_state(vault_root, refresh=True)
        embed_stats["auto"] = {"active": auto_state["active"], "reason": auto_state["reason"]}
        if auto_state["reason"] == "model_missing":
            advice.append(
                f"Ollama is running but `{embed_stats.get('model')}` is not installed; run `ollama pull {embed_stats.get('model')}` to turn vector search on."
            )

    long_essences = _long_standard_essences(vault_root)
    for item in long_essences:
        advice.append(
            f"Kart özü uzun, kısalt: {item['card_path']} ({item['chars']} karakter, "
            f"sınır {item['limit']})."
        )

    without_description = _count_without_description(db_path) if index_ok else 0

    soz_counts = _count_soz(db_path) if index_ok else {"counts": {}, "invalid": []}

    from .index import replace_relation_problems

    try:
        replace_problems = replace_relation_problems(vault_root) if index_ok else {"self": [], "cycles": [], "decisions": []}
    except Exception:
        replace_problems = {"self": [], "cycles": [], "decisions": []}
    for rel in replace_problems["self"]:
        advice.append(f"Not kendi yerine geçiyor (`yerine` kendini gösteriyor): {rel}. Alanı düzelt.")
    for item in replace_problems["decisions"]:
        advice.append(
            f"{item['new']}, Eleven'ın kararı olan {item['decision']} notunun yerine geçemez; ikisi de aramada. "
            "Yeni kararı Eleven verdiyse yeni nota `soz: eleven-karar` yaz, vermediyse `yerine` alanını sil."
        )
    hidden = _untrusted_outside_inbox(db_path) if index_ok else []
    if hidden:
        advice.append(
            f"{len(hidden)} not `trust: untrusted` taşıdığı için hook'larda verilmiyor: {', '.join(hidden[:3])}. "
            "İşlenmiş notsa `trust` alanını sil."
        )
    if soz_counts["invalid"]:
        advice.append(
            f"`soz` alanı tanınmayan not: {', '.join(soz_counts['invalid'][:5])}. "
            f"Geçerli değerler: {', '.join(SOZ_LABELS)}."
        )
    for cycle in replace_problems["cycles"]:
        advice.append("`yerine` döngüsü: " + " → ".join(cycle + cycle[:1]) + ". Hangisinin güncel olduğunu seç.")

    ready = vault_ok and index_ok and configured and skills_ok and hook_ok
    result: dict[str, Any] = {
        "status": "READY" if ready else "ATTENTION",
        "version": __version__,
        "stdlib_only": True,
        "python": {"version": sys.version.split()[0], "executable": sys.executable},
        "vault": {"path": str(vault_root), "valid": vault_ok, "exists": folder_found, "missing_dirs": missing_dirs},
        "state_dir": str(state_dir),
        "root_cards": root_cards,
        "index": {
            "ok": index_ok,
            "notes_total": index_total,
            "without_description": without_description,
            "soz": soz_counts["counts"],
            "db_path": str(db_path),
            "last_full_sync": last_full_sync.get("synced_at") if last_full_sync else None,
            "last_full_sync_result": last_full_sync.get("result") if last_full_sync else None,
        },
        "embeddings": embed_stats,
        "recovered_intents": recovered,
        "clients": clients_health,
        "skills": {"installed": installed_skills, "missing": missing_skills},
        "projects_enrolled": projects_count,
        "project_labels": project_labels,
        "project_roots_missing": roots_missing,
        "last_hook": last_hook,
        "quality": {
            "broken_links": quality["broken_links"][:20],
            "broken_links_count": len(quality["broken_links"]),
            "unresolved_links": quality["unresolved_links"][:20],
            "unresolved_links_count": len(quality["unresolved_links"]),
            "ambiguous_links": quality["ambiguous_links"][:20],
            "ambiguous_links_count": len(quality["ambiguous_links"]),
            "stale_drafts": quality["stale_drafts"],
            "conflicts": quality["conflicts"],
            "oversized_companion": oversized_companion,
            "unknown_tags": unknown_tags[:20],
            "unknown_tags_count": len(unknown_tags),
            "compilation_candidates": compilation_candidates[:5],
            "compilation_candidates_count": len(compilation_candidates),
            "stale_mined_notes": stale_mined_notes[:20],
            "stale_mined_notes_count": len(stale_mined_notes),
            "long_standard_essences": long_essences,
            "replace_self": replace_problems["self"],
            "replace_cycles": replace_problems["cycles"],
        },
        "advice": advice,
        "standard_usage": _standard_usage_safe(vault_root),
        "data_sufficiency": _data_sufficiency_safe(vault_root, index_ok),
        "backup": _backup_lines_safe(vault_root),
        "hidden_rules": _read_json_safe(state_dir / "hidden-rules.json", {}),
    }
    if maps_regenerated is not None:
        result["maps_regenerated"] = maps_regenerated
    if tags_fixed is not None:
        result["tags_fixed"] = tags_fixed
    return result


_SUMMARY_MAX_STEPS = 5

_MESSAGE_CANDIDATES = 8
# What the message selection reads from the state folder.
_SELECTION_STATE_FILES = (
    "index.sqlite", "index.sqlite-wal", "index-stale.marker", LAST_FULL_SYNC_FILENAME, EMBED_CONFIG_FILENAME, AUTO_PROBE_FILENAME,
)
_OUTCOME_TR = {
    "repeat": "bu oturumda zaten verilmişti",
    "full": "yer doldu, eşiğe bakılmadı (bir mesajda en çok 3 not, 3500 karakter)",
    "room": "eşiği geçti ama kalan yere sığmadı",
    "empty": "verilecek metni yok",
    "secret": "adı şifreye benziyor, verilmedi",
    "rejected": "geçersiz sayılmış (validity: rejected)",
    "untrusted": "dış kaynak, doğrulanmadı (untrusted)",
    "replaced": "yerine yenisi yazılmış",
    "folder": "Arşiv, Günlük ve eşanlamlı notları mesajda aranmaz",
    "project": "başka proje",
}


def _candidate_line(cand: dict[str, Any]) -> str:
    from .hooks import _is_secret_line

    outcome = cand["outcome"]
    if outcome == "private":
        return "gizli not"
    score, limit = cand.get("gate") or (None, None)
    if outcome == "given":
        text = "verildi" + (" (standart kartı)" if "standard" in cand else "")
        if score is not None:
            text += f" (eşik puanı {score:.3f}, gereken {limit:.2f})"
    elif outcome != "gate":
        text = _OUTCOME_TR[outcome]
    elif score is None:
        text = "eşikte elendi: mesajda eşiğin sayacağı kelime yok"
    elif score >= limit:
        text = f"eşikte elendi: puan {score:.3f}, gereken {limit:.2f}, ama yalnız bir kelime eşleşti (en az 2 gerekir)"
    else:
        text = f"eşikte elendi: puan {score:.3f}, gereken {limit:.2f}"
    name = "[redacted]" if _is_secret_line(cand["rel_path"]) else cand["rel_path"]
    found = f" [arama puanı {cand['score']:.2f}]" if "score" in cand else ""
    return f"{name}: {text}{found}"


def explain_message(vault: str | Path, message: str, *, project: str | None = None) -> str:
    """Turkish lines saying which notes the message hook gives for *message*, and why not the others.

    Runs the hook's own selection on a temporary copy of the state folder, so an index refresh stays in the copy.
    """
    from .hooks import (
        _load_session_state, is_harness_report, prompt_candidates, prompt_search, resolve_project_label, searchable_prompt,
    )

    if os.environ.get("BRAIN_ELEVEN_MODE", "").strip().lower() == "orchestra":
        return "Hook bu ortamda hiç not vermez: BRAIN_ELEVEN_MODE=orchestra."
    if is_harness_report(message):
        return "Hook bu mesaja not vermez: otomatik bildirim, elle yazılmamış."
    vault_root = validate_vault_root(vault)
    prompt, words = searchable_prompt(message)
    if len(words) < 2:
        return "Not aranmadı: mesajda en az iki anlamlı kelime olmalı."
    project = project or resolve_project_label(vault_root, os.getcwd())
    session_id = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    injected = dict(_load_session_state(vault_root, "claude", session_id, project)[1]["injected"]) if session_id else {}
    state = state_dir_for_vault(vault_root)
    previous = os.environ.get("BRAIN_ELEVEN_STATE_DIR")
    with tempfile.TemporaryDirectory(prefix="brain-eleven-") as tmp:
        os.environ["BRAIN_ELEVEN_STATE_DIR"] = tmp
        try:
            copy = state_dir_for_vault(vault_root)
            copy.mkdir(parents=True)
            for name in _SELECTION_STATE_FILES:
                if (state / name).is_file():
                    shutil.copy2(state / name, copy)
            # Unfinished writes stay out: recovering them would change the vault.
            if any((state / "intents").glob("*.json")):
                (copy / "index-stale.marker").touch()
            rows = list(prompt_candidates(vault_root, prompt, words, project, injected))
            dropped = prompt_search(vault_root, prompt, project, only_dropped=True)
        except sqlite3.DatabaseError as exc:
            raise ValueError(f"Dizin okunamadı ({exc}). Hook da bu durumda not veremez.") from exc
        finally:
            if previous is None:
                del os.environ["BRAIN_ELEVEN_STATE_DIR"]
            else:
                os.environ["BRAIN_ELEVEN_STATE_DIR"] = previous
    rows += [{"rel_path": hit["rel_path"], "score": hit["score"], "outcome": hit["dropped"]} for hit in dropped]
    # Given notes first, so the cut to eight never hides one.
    rows.sort(key=lambda c: (c["outcome"] != "given", -c.get("score", 0.0) if c["outcome"] != "given" else 0.0))
    lines = [
        f"Proje: {project or 'yok'}. Oturum: "
        + ("bu oturum." if session_id else "bilinmiyor, daha önce verilen notlar hesaba katılmadı.")
    ]
    lines += [f"{n}. {_candidate_line(cand)}" for n, cand in enumerate(rows[:_MESSAGE_CANDIDATES], 1)]
    if not rows:
        lines.append("Aday yok: arama bu kelimelerle not bulamadı.")
    return "\n".join(lines)


def _quote(path: str) -> str:
    return f'"{path}"'


def _hidden_rule_lines(data: Any) -> list[str]:
    """One line per client whose last session start left out rules."""
    from .session_fit import with_suffix

    where = {"claude": "Claude'da", "codex": "Codex'te", "antigravity": "Antigravity'de"}
    lines = []
    for client, last in data.items() if isinstance(data, dict) else ():
        project, n = last if isinstance(last, list) and len(last) == 2 else ("", 0)
        if isinstance(n, int) and n > 0:
            lines.append(f"{where.get(client, client)} kuralların {with_suffix(n)} oturum başında görünmüyor ({project or 'projesiz'})")
    return lines


def format_doctor_summary(result: dict[str, Any]) -> str:
    """B39: a short Turkish reading of a ``doctor`` result for the owner (status, parts, next steps with commands).

    Pure function over the JSON result; the JSON itself is unchanged. Steps the owner must take come first,
    upkeep suggestions are only counted (the full list stays in ``doctor``'s JSON).
    """
    vault = str((result.get("vault") or {}).get("path") or "")
    base = f"python -m brain_eleven --vault {_quote(vault)}"
    ready = result.get("status") == "READY"
    index = result.get("index") or {}
    clients = result.get("clients") or {}
    claude = clients.get("claude") or {}
    codex = clients.get("codex")
    ag = clients.get("antigravity") or {}
    ag_state = str(ag.get("state") or "eksik")
    skills = result.get("skills") or {}
    missing_skills = list(skills.get("missing") or [])
    total_skills = len(skills.get("installed") or []) + len(missing_skills)
    last_hook = result.get("last_hook") or {}
    embed = result.get("embeddings") or {}
    auto = embed.get("auto") or {}
    data = result.get("data_sufficiency") or {}

    lines = [f"Brain-Eleven {result.get('version', '')}: " + ("hazır." if ready else "dikkat gerekiyor.")]
    vault_bit = f"Kasa: {vault}"
    if (result.get("vault") or {}).get("exists") is False:
        vault_bit += " (klasör bulunamadı)"
    elif not (result.get("vault") or {}).get("valid"):
        vault_bit += " (klasörler eksik)"
    elif index.get("ok"):
        vault_bit += f" ({index.get('notes_total', 0)} not)"
    else:
        vault_bit += " (dizin kurulamadı)"
    lines.append(vault_bit)
    soz = index.get("soz") or {}
    if any(soz.values()):
        lines.append(
            f"Kimin sözü (karar ve ders notları): {soz.get('eleven-karar', 0)} Eleven kararı, "
            f"{soz.get('eleven-fikir', 0)} Eleven fikri, {soz.get('ajan', 0)} ajan çıkarımı, "
            f"{soz.get('belirtilmedi', 0)} belirtilmemiş"
        )
    lines.append("Claude hook'ları: " + ("kurulu" if claude.get("configured") else "kurulu değil"))
    if codex is not None:
        if not codex.get("configured"):
            codex_state = "kayıtlı ama dosyada yok ya da çalışamaz"
        elif not codex.get("last_seen"):
            codex_state = "kurulu, hiç çalışmadı"
        else:
            codex_state = "kurulu, çalışıyor"
        lines.append(f"Codex hook'ları: {codex_state}")
        lines.append(f"Codex becerileri: {total_skills - len(codex.get('skills_missing') or [])}/{total_skills}")
    ag_words = {"kapali": "kurulu, sen kapatmışsın", "baska_kasa": "başka bir kasaya bağlı", "dosya_bozuk": "hooks.json okunamıyor"}
    if ag_state != "eksik" or ag.get("in_use"):
        lines.append(f"Antigravity hook'ları: {ag_words.get(ag_state, ag_state)}")
    lines.append(f"Beceriler: {total_skills - len(missing_skills)}/{total_skills}")
    labels = [str(x) for x in result.get("project_labels") or [] if str(x)]
    if labels:
        shown = ", ".join(labels[:5]) + (f" ve {len(labels) - 5} tane daha" if len(labels) > 5 else "")
        lines.append(f"Kayıtlı projeler: {shown}")
    else:
        lines.append("Kayıtlı projeler: yok (klasör adı kasadaki Projeler/<ad> ile eşleşirse yine bulunur)")
    if last_hook.get("status"):
        if last_hook.get("status") == "ERROR" and last_hook.get("error") == "VaultMissing":
            hook_state = "kasayı bulamadı"
        else:
            hook_state = "hata (" + str(last_hook.get("error") or "?") + ")" if last_hook.get("status") == "ERROR" else "sorunsuz"
        lines.append(f"Son hook: {hook_state}")
    else:
        lines.append("Son hook: henüz çalışmadı")
    mode = embed.get("mode")
    if mode == "auto":
        reason = auto.get("reason")
        vec = {"ollama_ready": "açık", "model_missing": "model bekliyor", "ollama_unreachable": "Ollama çalışmıyor (isteğe bağlı)"}.get(str(reason), "otomatik")
    elif embed.get("enabled"):
        vec = "açık"
    else:
        vec = "kapalı"
    lines.append(f"Vektör arama: {vec}")
    if data.get("line"):
        lines.append(f"Ölçüm verisi: {data['line']}")

    lines.extend(_hidden_rule_lines(result.get("hidden_rules")))

    for card in result.get("root_cards") or []:
        lines.append(
            f"Uyarı: kasa kökünde devir kartı var ({card.get('path')}); yeri {card.get('should_be')}. Taşınmadı, silinmedi."
        )

    steps: list[str] = []
    if (result.get("vault") or {}).get("exists") is False:
        steps.append(
            "Kasa klasörü bulunamadı. Taşıdıysan yeni yeri bağla: python -m brain_eleven --vault \"<yeni-klasör>\" install "
            f"(hook'lar, beceriler ve proje kayıtları yeni yere geçer); yeni boş kasa istiyorsan: python -m brain_eleven init-vault {_quote(vault)}"
        )
    elif not (result.get("vault") or {}).get("valid"):
        steps.append(f"Kasa klasörlerini oluştur: python -m brain_eleven init-vault {_quote(vault)}")
    if not claude.get("configured") or missing_skills:
        steps.append(f"Kurulumu çalıştır: {base} install")
    if codex is not None and not codex.get("configured"):
        steps.append(f"Codex kurulumunu yenile: {base} install --client codex")
    elif codex is not None and not codex.get("last_seen"):
        steps.append("Codex'te /hooks ekranında Brain hook'larını güvenilir işaretle.")
    if ag_state == "dosya_bozuk":
        steps.append(f"Antigravity'nin hook dosyası bozuk ya da boş; aç ve düzelt (biz dokunmadık): {ag.get('path')}")
    elif ag_state == "bozuk" or (ag_state == "eksik" and ag.get("in_use")):
        steps.append(f"Antigravity hook'larını kur: {base} install --client antigravity")
    if last_hook.get("status") == "ERROR" and last_hook.get("error") == "VaultMissing":
        if (result.get("vault") or {}).get("valid"):
            steps.append("Son hook kasayı bulamamıştı; kasa şimdi yerinde. Claude Code'u yeniden başlat, sürerse bu özeti ajana göster.")
    elif last_hook.get("status") == "ERROR":
        steps.append("Son hook hata verdi: Claude Code'u yeniden başlat; sürerse bu özeti ajana göster.")
    if not index.get("ok") and (result.get("vault") or {}).get("valid"):
        steps.append(f"Dizini yeniden kur: {base} sync")
    if mode == "auto" and auto.get("reason") == "model_missing":
        steps.append(f"Vektör aramayı aç: ollama pull {embed.get('model') or 'bge-m3'}")
    for item in result.get("project_roots_missing") or []:
        root = str(item.get("root") or "")
        steps.append(
            f"{item.get('project_label') or root} klasörü yerinde yok. Taşıdıysan: {base} project tasi {_quote(root)} <yeni-klasör>; "
            f"bittiyse: {base} project arsivle {_quote(root)}"
        )

    owner_markers = ("install", "init-vault", "/hooks", "Last hook", "ollama pull", "index sync failed", "Proje klasörü bulunamadı", "Kasa kökünde devir kartı")
    upkeep = [a for a in (result.get("advice") or []) if not any(m in a for m in owner_markers)]

    lines.extend(str(x) for x in (result.get("backup") or []))

    if steps:
        lines.append("")
        lines.append("Yapılacaklar:")
        for i, step in enumerate(steps[:_SUMMARY_MAX_STEPS], 1):
            lines.append(f"{i}. {step}")
    if upkeep:
        lines.append("")
        lines.append(f"Bakım önerisi: {len(upkeep)} (acil değil; ajana `beyin-doktor` de ya da tam liste için {base} doctor).")
    if not steps and not upkeep:
        lines.append("")
        lines.append("Yapılacak bir şey yok.")
    return "\n".join(lines)
