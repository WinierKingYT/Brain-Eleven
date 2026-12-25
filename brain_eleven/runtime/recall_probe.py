"""Automated recall probe for Brain-Eleven v2 vaults (SessionStart and UserPromptSubmit)."""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any
import unicodedata
import uuid

from brain_eleven.runtime.token_estimate import ConservativeTokenEstimator
from brain_eleven.vault.frontmatter import is_private
from brain_eleven.vault.hooks import _session_state_path, handle_session_start, handle_user_prompt, resolve_project_label
from brain_eleven.vault.index import index_db_path, sync_vault
from brain_eleven.vault.search_text import normalize_turkish

_QUESTIONS = Path(__file__).resolve().parents[2] / "evals" / "recall_probe" / "questions.json"


def _fold(text: str) -> str:
    return normalize_turkish(text or "")


def covers(text: str, groups: list[list[str]]) -> bool:
    """Return True when every term group has at least one term matching *text*."""
    folded = _fold(text)
    plain = (text or "").lower()
    return all(any(_fold(term) in folded or term.lower() in plain for term in group) for group in groups)


def in_context(context: str, groups: list[list[str]]) -> str | None:
    """Return 'WHOLE' when one section/block holds every group, 'SPLIT' when only their union does."""
    blocks = [b for b in re.split(r"\n\s*\n", context or "") if b.strip()]
    if any(covers(block, groups) for block in blocks):
        return "WHOLE"
    if covers(context, groups):
        return "SPLIT"
    return None


def load_questions(path: str | Path | None = None) -> list[dict[str, Any]]:
    return json.loads(Path(path or _QUESTIONS).read_text(encoding="utf-8-sig"))["questions"]


def probe(
    vault: str | Path,
    project_root: str | Path | None = None,
    *,
    questions_path: str | Path | None = None,
    mode: str = "bootstrap",
) -> dict[str, Any]:
    """Evaluate how well v2 SessionStart or UserPromptSubmit recalls *questions_path*."""
    if mode not in {"bootstrap", "prompt"}:
        raise ValueError("Recall probe mode must be 'bootstrap' or 'prompt'")

    sync_vault(vault)
    cwd = str(project_root or "")
    project = resolve_project_label(vault, cwd) if cwd else None

    boot_session = _session_state_path(vault, "claude", "recall-probe-boot")
    try:
        ss_out = handle_session_start(vault, {"session_id": "recall-probe-boot", "cwd": cwd}, track_corrections=False)
    finally:
        boot_session.unlink(missing_ok=True)
    bootstrap_text = (ss_out.get("hookSpecificOutput") or {}).get("additionalContext", "") or ""
    est = ConservativeTokenEstimator().estimate(bootstrap_text)

    db_path = index_db_path(vault)
    notes_rows: list[sqlite3.Row] = []
    if db_path.is_file():
        with closing(sqlite3.connect(os.fspath(db_path), timeout=5.0)) as conn:
            conn.row_factory = sqlite3.Row
            notes_rows = conn.execute(
                "SELECT rel_path, title, body, visibility, validity FROM notes"
            ).fetchall()

    public_notes = [
        r
        for r in notes_rows
        if not is_private(r["visibility"])
        and r["validity"] != "rejected"
        and not unicodedata.normalize("NFC", str(r["rel_path"])).casefold().startswith("arşiv/")
    ]

    probe_nonce = uuid.uuid4().hex[:8]
    created_sessions: list[Path] = []
    results: list[dict[str, Any]] = []
    try:
        for q in load_questions(questions_path):
            groups = q["groups"]
            combined = bootstrap_text
            prompt_chars = 0
            if mode == "prompt":
                probe_sid = f"recall-probe-{probe_nonce}-{q['id']}"
                # B31: the old name (sha of the id alone) never matched the real file, so probes leaked one per question.
                created_sessions.append(_session_state_path(vault, "claude", probe_sid))
                up_out = handle_user_prompt(
                    vault,
                    {"session_id": probe_sid, "cwd": cwd, "prompt": q["question"]},
                    track_corrections=False,
                )
                addition = (up_out.get("hookSpecificOutput") or {}).get("additionalContext", "") or ""
                prompt_chars = len(addition)
                combined = "\n\n".join(part for part in (bootstrap_text, addition) if part)

            placement = in_context(combined, groups)
            holders: list[str] = []
            if placement == "WHOLE":
                status = "IN_CONTEXT"
            elif placement == "SPLIT":
                status = "IN_CONTEXT_SPLIT"
            else:
                holders = [r["rel_path"] for r in public_notes if covers(f"{r['title']}\n{r['body']}", groups)]
                status = "IN_VAULT_NOT_DELIVERED" if holders else "NOT_IN_VAULT"

            entry: dict[str, Any] = {
                "id": q["id"],
                "question": q["question"],
                "status": status,
                "note_paths": holders,
            }
            if mode == "prompt":
                entry["prompt_addition_chars"] = prompt_chars
            results.append(entry)
    finally:
        for sess_file in created_sessions:
            sess_file.unlink(missing_ok=True)

    return {
        "mode": mode,
        "project": project,
        "bootstrap_chars": len(bootstrap_text),
        "bootstrap_tokens_estimate": est.count,
        "score": sum(r["status"] == "IN_CONTEXT" for r in results),
        "of": len(results),
        "in_context_split": sum(r["status"] == "IN_CONTEXT_SPLIT" for r in results),
        "in_vault_not_delivered": sum(r["status"] == "IN_VAULT_NOT_DELIVERED" for r in results),
        "not_in_vault": sum(r["status"] == "NOT_IN_VAULT" for r in results),
        "results": results,
    }
