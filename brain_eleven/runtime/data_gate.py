"""B35: is there enough real data to re-measure search settings on the owner's own notes?

Read-only. Shown as one line in ``rapor`` and as a key in ``doctor``.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from brain_eleven.vault.index import _connect, index_db_path, sync_vault
from brain_eleven.vault.init_vault import STARTER_NOTES
from brain_eleven.vault.paths import validate_vault_root

REAL_NOTE_MIN = 50  # (tahmin) fewer real notes than this makes search weights untestable
_GENERATED_PROJECT_FILES = {"Last-Session.md", "Threads.md", "Harita.md"}
_USE_EVENTS = {"SessionStart", "UserPromptSubmit"}


def _is_real_note(rel_path: str) -> bool:
    # Daily logs are written by Brain itself and archived notes are out of search.
    if rel_path in STARTER_NOTES or rel_path.startswith(("Companion/", "Günlük/", "Arşiv/")):
        return False
    parts = rel_path.split("/")
    return not (len(parts) == 3 and parts[0] == "Projeler" and parts[2] in _GENERATED_PROJECT_FILES)


def _real_note_count(vault_root: Path) -> int:
    db_path = index_db_path(vault_root)
    if not db_path.is_file():
        return 0
    with closing(_connect(db_path)) as conn:
        return sum(1 for row in conn.execute("SELECT rel_path FROM notes") if _is_real_note(str(row["rel_path"])))


def _usage_days(vault_root: Path) -> int:
    from brain_eleven.vault.hook_events import read_hook_events

    days: set[str] = set()
    for row in read_hook_events(vault_root):
        if row.get("event") not in _USE_EVENTS:
            continue
        try:
            ts = datetime.fromisoformat(str(row.get("ts") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        days.add(ts.date().isoformat())
    return len(days)


def data_sufficiency(vault: str | Path, *, synced: bool = False) -> dict[str, Any]:
    """Real note count, real question count and days of use, against the measurement thresholds."""
    from brain_eleven.runtime.exam_build import MIN_READY_CASES, build_vault_exam

    vault_root = validate_vault_root(vault)
    if not synced:
        try:
            sync_vault(vault_root)
        except Exception:
            pass
    notes = _real_note_count(vault_root)
    try:
        questions = int(build_vault_exam(vault_root, write=False)["active_cases"])
    except Exception:
        questions = 0
    days = _usage_days(vault_root)
    missing = []
    if notes < REAL_NOTE_MIN:
        missing.append("not")
    if questions < MIN_READY_CASES:
        missing.append("soru")
    return {
        "real_notes": notes,
        "real_notes_min": REAL_NOTE_MIN,
        "real_questions": questions,
        "real_questions_min": MIN_READY_CASES,
        "usage_days": days,
        "ready": not missing,
        "missing": missing,
        "line": format_data_sufficiency_line(notes, questions, days, missing),
    }


def format_data_sufficiency_line(notes: int, questions: int, days: int, missing: list[str]) -> str:
    from brain_eleven.runtime.exam_build import MIN_READY_CASES

    head = f"Gerçek not {notes}/{REAL_NOTE_MIN}, gerçek soru {questions}/{MIN_READY_CASES}, kullanım günü {days}"
    if not missing:
        return head + " → yeterli: arama ayarları gerçek notlarla yeniden ölçülebilir."
    return head + f" → henüz yetersiz (eksik: {', '.join(missing)})."
