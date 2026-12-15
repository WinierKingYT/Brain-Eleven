"""B32: build a retrieval exam from the owner's real vault.

``exam build`` gathers real questions whose expected note is known and freezes them, split into
``dev`` and ``holdout``, in the out-of-vault state directory.  ``eval-retrieval --set vault`` then
uses that frozen exam, so before/after measurements on the real vault run on the same questions.

Sources (in priority order; the same normalized question is kept once, first source wins):

* ``owner``: ``Bilgi/Sınav/Hafıza-Sınavı.md`` lines (``- [proje] soru → [[not]]`` / ``(sessiz)``)
* ``answered``: answered ``Açık-Sorular.md`` items whose answer links an existing note

The vault itself is never written.  The split is a hash of the normalized question, so it does
not change when the exam is rebuilt or when new questions arrive.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from brain_eleven.vault.frontmatter import extract_links
from brain_eleven.vault.index import _build_target_lookup, _connect, _resolve_link, index_db_path, sync_vault
from brain_eleven.vault.paths import state_dir_for_vault, validate_vault_root
from brain_eleven.vault.questions import parse_questions_markdown
from brain_eleven.vault.search_text import normalize_turkish

EXAM_VERSION = 1
HOLDOUT_PERCENT = 30  # (tahmin) share of questions kept out of tuning
MIN_READY_CASES = 20  # (tahmin) fewer active questions than this is too few to tune weights on


def built_exam_path(vault: str | Path) -> Path:
    return state_dir_for_vault(vault) / "exam" / "vault-exam.json"


def _question_key(question: str) -> str:
    return " ".join(normalize_turkish(question).split())


def split_for_question(question: str) -> str:
    digest = hashlib.sha1(_question_key(question).encode("utf-8")).hexdigest()
    return "holdout" if int(digest[:8], 16) % 100 < HOLDOUT_PERCENT else "dev"


def _answered_question_cases(vault_root: Path, lookup: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    skipped = {"no_link": 0, "unresolved_link": 0}
    out: list[dict[str, Any]] = []
    with closing(_connect(index_db_path(vault_root))) as conn:
        rows = conn.execute(
            "SELECT rel_path, project, body FROM notes WHERE lower(note_type) = 'open_questions' ORDER BY rel_path"
        ).fetchall()
    for row in rows:
        rel_path = row["rel_path"]
        proj = str(row["project"] or "").strip()
        if not proj and rel_path.startswith("Projeler/") and len(rel_path.split("/")) >= 3:
            proj = rel_path.split("/")[1]
        for item in parse_questions_markdown(row["body"] or ""):
            if item.get("status") != "answered" or not str(item.get("question") or "").strip():
                continue
            links = extract_links(None, str(item.get("answer") or ""))
            if not links:
                skipped["no_link"] += 1
                continue
            targets: list[str] = []
            for target_raw, kind in links:
                target_rel, status = _resolve_link(rel_path, target_raw, kind, lookup)
                if status == "resolved" and target_rel and target_rel.lower().endswith(".md") and target_rel not in targets:
                    targets.append(target_rel)
            if not targets:
                skipped["unresolved_link"] += 1
                continue
            out.append(
                {
                    "source": "answered",
                    "origin": f"{rel_path}:{item.get('line_index')}",
                    "project": proj or None,
                    "question": str(item["question"]).strip(),
                    "silent": False,
                    "expected": targets,
                    "forbidden_projects": [],
                }
            )
    return out, skipped


def build_vault_exam(vault: str | Path, *, now: datetime | None = None, write: bool = True) -> dict[str, Any]:
    """Collect real exam questions, split them, and freeze them outside the vault."""
    from brain_eleven.runtime.retrieval_eval import parse_owner_exam_note

    vault_root = validate_vault_root(vault)
    sync_vault(vault_root)
    owner = parse_owner_exam_note(vault_root)
    with closing(_connect(index_db_path(vault_root))) as conn:
        note_paths = [row["rel_path"] for row in conn.execute("SELECT rel_path FROM notes").fetchall()]
    lookup = _build_target_lookup(note_paths, vault_root)
    answered, skipped = _answered_question_cases(vault_root, lookup)

    candidates: list[dict[str, Any]] = []
    for case in owner["cases"]:
        candidates.append({**case, "source": "owner", "origin": f"{owner['path']}:{case.get('line')}"})
    candidates.extend(answered)

    seen: set[str] = set()
    cases: list[dict[str, Any]] = []
    duplicates = 0
    for cand in candidates:
        key = _question_key(cand["question"])
        if not key or key in seen:
            duplicates += 1
            continue
        seen.add(key)
        case = {
            "id": f"{cand['source']}-{hashlib.sha1(key.encode('utf-8')).hexdigest()[:10]}",
            "source": cand["source"],
            "origin": cand["origin"],
            "project": cand.get("project"),
            "question": cand["question"],
            "silent": bool(cand.get("silent")),
            "expected": list(cand.get("expected") or []),
            "forbidden_projects": list(cand.get("forbidden_projects") or []),
            "split": split_for_question(cand["question"]),
        }
        cases.append(case)

    active = [c for c in cases if not c["silent"]]
    by_source: dict[str, int] = {}
    for c in cases:
        by_source[c["source"]] = by_source.get(c["source"], 0) + 1
    summary = {
        "cases_total": len(cases),
        "active_cases": len(active),
        "silent_cases": len(cases) - len(active),
        "by_source": by_source,
        "by_split": {
            sp: sum(1 for c in active if c["split"] == sp) for sp in ("dev", "holdout")
        },
        "skipped": {
            "owner_stale": len(owner["stale_cases"]),
            "answered_no_link": skipped["no_link"],
            "answered_unresolved_link": skipped["unresolved_link"],
            "duplicate_question": duplicates,
        },
        "ready": len(active) >= MIN_READY_CASES,
        "min_ready_cases": MIN_READY_CASES,
    }
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
    payload = {"version": EXAM_VERSION, "built_at": stamp, "summary": summary, "cases": cases}

    path = built_exam_path(vault_root)
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    return {"status": "OK", "path": str(path), "written": write, "built_at": stamp, **summary}


def load_built_exam(vault: str | Path) -> dict[str, Any] | None:
    """Return the frozen exam, or ``None`` when none was built (or it is unreadable)."""
    path = built_exam_path(vault)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        return None
    return data


def split_live_and_stale(vault_root: Path, cases: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Drop frozen cases whose expected note no longer exists; report them as stale."""
    live: list[dict[str, Any]] = []
    stale: list[dict[str, Any]] = []
    for case in cases:
        missing = [rel for rel in case.get("expected") or [] if not (vault_root / rel).is_file()]
        if missing:
            stale.append(
                {
                    "id": case.get("id"),
                    "question": case.get("question"),
                    "reason": "expected note missing: " + ", ".join(missing),
                }
            )
        else:
            live.append(case)
    return live, stale


def format_exam_build_text(result: dict[str, Any]) -> str:
    sk = result.get("skipped") or {}
    sp = result.get("by_split") or {}
    src = result.get("by_source") or {}
    lines = [
        f"Sınav kuruldu: {result.get('active_cases')} soru (+{result.get('silent_cases')} sessiz) "
        f"→ dev {sp.get('dev', 0)}, holdout {sp.get('holdout', 0)}",
        f"  kaynak: sahibin notu {src.get('owner', 0)}, cevaplanmış soru {src.get('answered', 0)}",
        f"  atlanan: bayat {sk.get('owner_stale', 0)}, cevapta bağlantı yok {sk.get('answered_no_link', 0)}, "
        f"çözülmeyen bağlantı {sk.get('answered_unresolved_link', 0)}, tekrar {sk.get('duplicate_question', 0)}",
        (
            "  yeterli: evet (eval-retrieval --set vault bu sınavı kullanır)"
            if result.get("ready")
            else f"  yeterli: hayır (en az {result.get('min_ready_cases')} soru gerekli; ayar ölçümü için erken)"
        ),
        f"  dosya: {result.get('path')}",
    ]
    return "\n".join(lines)
