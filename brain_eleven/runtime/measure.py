"""One-command v2 vault & hook metrics snapshot (saved outside the vault)."""

from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

from brain_eleven.runtime.token_estimate import ConservativeTokenEstimator
from brain_eleven.vault.frontmatter import read_note_text
from brain_eleven.vault.doctor import doctor as vault_doctor
from brain_eleven.vault.hooks import handle_session_start
from brain_eleven.vault.index import index_db_path, sync_vault
from brain_eleven.vault.paths import state_dir_for_vault, validate_vault_root


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def measure(
    vault: str | Path,
    *,
    home: str | Path | None = None,
    project_root: str | Path | None = None,
    save: bool = True,
) -> dict[str, Any]:
    """Collect read-only size, token, quality, and hook latency metrics for a v2 vault."""
    vault_root = validate_vault_root(vault)
    state_dir = state_dir_for_vault(vault_root)
    sync_vault(vault_root)
    db_path = index_db_path(vault_root)

    by_folder: Counter[str] = Counter()
    by_type: Counter[str] = Counter()
    total_notes = 0
    if db_path.is_file():
        with closing(sqlite3.connect(os.fspath(db_path), timeout=5.0)) as conn:
            conn.row_factory = sqlite3.Row
            for row in conn.execute("SELECT rel_path, note_type FROM notes"):
                total_notes += 1
                folder = str(row["rel_path"]).split("/", 1)[0]
                by_folder[folder] += 1
                by_type[str(row["note_type"] or "untyped")] += 1

    companion_sizes: dict[str, int] = {}
    for rel in ("Companion/Core.md", "Companion/Kurallar.md", "Companion/Last-Session.md", "Companion/Threads.md"):
        p = vault_root / rel
        companion_sizes[rel] = len(read_note_text(p)) if p.is_file() else 0

    ss = handle_session_start(
        vault_root, {"session_id": "measure-snapshot", "cwd": str(project_root or "")}, track_corrections=False
    )
    ss_text = (ss.get("hookSpecificOutput") or {}).get("additionalContext", "") or ""
    ss_est = ConservativeTokenEstimator().estimate(ss_text)

    doc = vault_doctor(vault_root, home=home)
    last_hook = {}
    lh_path = state_dir / "last-hook.json"
    if lh_path.is_file():
        try:
            last_hook = json.loads(lh_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            last_hook = {}

    result: dict[str, Any] = {
        "measured_at": _utc_now(),
        "vault": str(vault_root),
        "doctor_status": doc["status"],
        "notes": {"total": total_notes, "by_folder": dict(by_folder), "by_type": dict(by_type)},
        "index_bytes": db_path.stat().st_size if db_path.is_file() else 0,
        "companion_chars": companion_sizes,
        "session_start": {"chars": len(ss_text), "tokens_estimate": ss_est.count},
        "quality": doc["quality"],
        "last_hook": last_hook,
        "standard_usage": doc.get("standard_usage") or {},
    }

    if save:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_path = state_dir / "measurements" / f"{stamp}.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        result["saved_to"] = str(out_path)

    return result
