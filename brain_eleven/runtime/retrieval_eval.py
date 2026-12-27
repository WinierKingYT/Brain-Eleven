"""G18 Retrieval exam runner, owner-note parser, history tracking, and baseline gate."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import statistics
import tempfile
import time
from typing import Any
import uuid

from brain_eleven.runtime.token_estimate import ConservativeTokenEstimator
from brain_eleven.vault.frontmatter import extract_links, parse_note
from brain_eleven.vault.hooks import handle_user_prompt
from brain_eleven.vault.temporal import fixed_today
from brain_eleven.vault.index import (
    _build_target_lookup,
    _connect,
    _norm_rel_fold,
    _resolve_link,
    build_match_excerpt,
    build_query_context,
    index_db_path,
    sync_vault,
)
from brain_eleven.vault.context_pack import build_context_pack
from brain_eleven.vault.paths import state_dir_for_vault, validate_vault_root
from brain_eleven.vault.search_text import meaningful_tokens, normalize_turkish
from brain_eleven.vault.synonyms import expand_query_tokens

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FIXTURE_VAULT = REPO_ROOT / "evals" / "retrieval" / "fixture_vault"
DEFAULT_FIXTURE_CASES = REPO_ROOT / "evals" / "retrieval" / "fixture_cases.json"
DEFAULT_HARD_CASES = REPO_ROOT / "evals" / "retrieval" / "fixture_hard_cases.json"
DEFAULT_NO_ANSWER_CASES = REPO_ROOT / "evals" / "retrieval" / "fixture_no_answer_cases.json"
DEFAULT_LONG_FRAMES = REPO_ROOT / "evals" / "retrieval" / "fixture_long_frames.json"
DEFAULT_UZUN_NOT = REPO_ROOT / "evals" / "retrieval" / "fixture_uzun_not.json"
DEFAULT_BASELINE_PATH = REPO_ROOT / "evals" / "retrieval" / "baseline.json"
OWNER_EXAM_REL_PATH = "Bilgi/Sınav/Hafıza-Sınavı.md"

_CASE_LINE_RE = re.compile(r"^\s*[-*]\s*\[([^\]]*)\]\s*(.+?)\s*(?:→|->)\s*(.+?)\s*$")
_INJECTED_HEADER_RE = re.compile(r"^###\s+\[\[([^\]\n]+)\]\]", re.MULTILINE)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
    return float(ordered[idx])


def _normalize_proj(name: str | None) -> str:
    if not name:
        return ""
    folded = normalize_turkish(name.strip())
    return "" if folded in {"genel", "global"} else folded


def parse_owner_exam_note(
    vault: str | Path,
    rel_path: str = OWNER_EXAM_REL_PATH,
) -> dict[str, Any]:
    """Parse ``Bilgi/Sınav/Hafıza-Sınavı.md`` into active and stale retrieval cases."""
    vault_root = validate_vault_root(vault)
    sync_vault(vault_root)
    exam_file = vault_root / rel_path
    if not exam_file.is_file():
        return {"exists": False, "path": rel_path, "cases": [], "stale_cases": []}

    db_path = index_db_path(vault_root)
    with closing(_connect(db_path)) as conn:
        note_paths = [row["rel_path"] for row in conn.execute("SELECT rel_path FROM notes").fetchall()]
    lookup = _build_target_lookup(note_paths, vault_root)

    raw_text = exam_file.read_text(encoding="utf-8-sig", errors="replace")
    _, body = parse_note(raw_text)

    cases: list[dict[str, Any]] = []
    stale_cases: list[dict[str, Any]] = []
    idx = 0
    for line_no, raw_line in enumerate(body.splitlines(), start=1):
        match = _CASE_LINE_RE.match(raw_line)
        if not match:
            continue
        idx += 1
        raw_proj, raw_question, raw_target = match.group(1).strip(), match.group(2).strip(), match.group(3).strip()
        if not raw_question:
            continue
        proj = None if normalize_turkish(raw_proj) in {"", "genel", "global"} else raw_proj
        if raw_target.casefold() == "(sessiz)":
            cases.append(
                {
                    "id": f"owner-{idx}",
                    "line": line_no,
                    "project": proj,
                    "question": raw_question,
                    "silent": True,
                    "expected": [],
                    "forbidden_projects": [],
                }
            )
            continue

        links = extract_links(None, raw_target)
        if not links:
            stale_cases.append(
                {
                    "id": f"owner-{idx}",
                    "line": line_no,
                    "question": raw_question,
                    "reason": "no expected wikilink target",
                    "raw": raw_target,
                }
            )
            continue

        resolved_targets: list[str] = []
        bad_targets: list[str] = []
        for target_raw, kind in links:
            target_rel, status = _resolve_link(rel_path, target_raw, kind, lookup)
            if status != "resolved" or not target_rel or not target_rel.lower().endswith(".md"):
                bad_targets.append(f"{target_raw} ({status})")
            elif target_rel not in resolved_targets:
                resolved_targets.append(target_rel)

        if bad_targets or not resolved_targets:
            stale_cases.append(
                {
                    "id": f"owner-{idx}",
                    "line": line_no,
                    "question": raw_question,
                    "reason": ", ".join(bad_targets) or "unresolved target",
                    "raw": raw_target,
                }
            )
            continue

        cases.append(
            {
                "id": f"owner-{idx}",
                "line": line_no,
                "project": proj,
                "question": raw_question,
                "silent": False,
                "expected": resolved_targets,
                "forbidden_projects": [],
            }
        )

    return {
        "exists": True,
        "path": rel_path,
        "cases": cases,
        "stale_cases": stale_cases,
    }


def _load_note_scope_map(vault_root: Path) -> dict[str, tuple[str, bool, bool]]:
    """Return ``rel_path -> (project_norm, is_shared, is_project_owned)`` from SQLite index."""
    db_path = index_db_path(vault_root)
    scope_map: dict[str, tuple[str, bool, bool]] = {}
    with closing(_connect(db_path)) as conn:
        for row in conn.execute("SELECT rel_path, project, frontmatter_json FROM notes"):
            rel = row["rel_path"]
            note_proj = (row["project"] or "").strip()
            proj_norm = normalize_turkish(note_proj) if note_proj else ""
            try:
                fm = json.loads(row["frontmatter_json"] or "{}")
                scope_val = str(fm.get("scope") or "").strip().lower() if isinstance(fm, dict) else ""
            except json.JSONDecodeError:
                scope_val = ""
            is_shared = scope_val == "shared"
            is_project_owned = bool(proj_norm) or _norm_rel_fold(rel).startswith("projeler/")
            if not proj_norm and _norm_rel_fold(rel).startswith("projeler/"):
                parts = rel.split("/")
                if len(parts) >= 2:
                    proj_norm = normalize_turkish(parts[1])
            scope_map[rel] = (proj_norm, is_shared, is_project_owned)
    return scope_map


def _is_scope_leak(
    hit_rel: str,
    case_proj_norm: str,
    forbidden_norms: set[str],
    scope_map: dict[str, tuple[str, bool, bool]],
) -> bool:
    info = scope_map.get(hit_rel)
    if info is None:
        return False
    hit_proj_norm, is_shared, is_project_owned = info
    if is_shared:
        return False
    if hit_proj_norm and hit_proj_norm in forbidden_norms:
        return True
    if is_project_owned:
        if not case_proj_norm or hit_proj_norm != case_proj_norm:
            return True
    return False


def _run_door(
    door: str,
    vault_root: Path,
    question: str,
    project: Any,
    run_nonce: str,
    idx: int,
    sessions_dir: Path,
    temp_session_files: list[Path],
) -> tuple[Any, list[str], str]:
    if door == "context":
        res = build_query_context(vault_root, question, project=project, limit=6)
        returned_paths = [h["rel_path"] for h in res["hits"]]
        text_out = str(res.get("text") or "")
    elif door == "hook":
        sid = f"eval-ret-{run_nonce}-{idx}"
        sess_digest = hashlib.sha256(f"claude:{sid}".encode("utf-8")).hexdigest()[:24]
        temp_session_files.append(sessions_dir / f"{sess_digest}.json")
        cwd = str(vault_root / "Projeler" / project) if project else ""
        res = handle_user_prompt(
            vault_root, {"session_id": sid, "cwd": cwd, "prompt": question}, track_corrections=False
        )
        text_out = str((res.get("hookSpecificOutput") or {}).get("additionalContext") or "")
        returned_paths = []
        for m in _INJECTED_HEADER_RE.finditer(text_out):
            raw_target = m.group(1).strip()
            rel_guess = raw_target if raw_target.lower().endswith(".md") else f"{raw_target}.md"
            returned_paths.append(rel_guess)
    elif door == "pack":
        res = build_context_pack(vault_root, question, project=project, budget=2000)
        returned_paths = [
            item["rel_path"]
            for sec in res.get("sections") or []
            for item in sec.get("items") or []
        ]
        text_out = str(res.get("markdown") or "")
    else:
        raise ValueError(f"Unknown eval door: {door}")

    return res, returned_paths, text_out


def _evaluate_door(
    vault_root: Path,
    cases: list[dict[str, Any]],
    *,
    door: str,
    scope_map: dict[str, tuple[str, bool, bool]],
    stale_count: int,
) -> dict[str, Any]:
    estimator = ConservativeTokenEstimator()
    sessions_dir = state_dir_for_vault(vault_root) / "sessions"
    run_nonce = uuid.uuid4().hex[:8]
    temp_session_files: list[Path] = []

    active_queries = 0
    silent_total = 0
    hit1_sum = 0
    hit3_sum = 0
    mrr_sum = 0.0
    pack_recall_sum = 0.0
    silent_clean = 0
    scope_leaks = 0
    tokens_list: list[float] = []
    latencies_ms: list[float] = []
    per_case: list[dict[str, Any]] = []

    try:
        for idx, case in enumerate(cases):
            question = str(case["question"])
            project = case.get("project")
            case_proj_norm = _normalize_proj(project)
            forbidden_norms = {_normalize_proj(p) for p in case.get("forbidden_projects") or [] if _normalize_proj(p)}
            expected = list(case.get("expected") or [])
            expected_fold = {_norm_rel_fold(e) for e in expected}
            is_silent = bool(case.get("silent", False))

            t0 = time.perf_counter()
            with fixed_today(case.get("today")):  # temporal cases pin "today" (dün, geçen hafta ...)
                res, returned_paths, text_out = _run_door(
                    door, vault_root, question, project, run_nonce, idx, sessions_dir, temp_session_files
                )

            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            latencies_ms.append(elapsed_ms)
            toks = int(res["used"]) if door == "pack" else (estimator.estimate(text_out).count if text_out else 0)
            tokens_list.append(float(toks))

            case_leaks = 0
            for rp in returned_paths:
                if _is_scope_leak(rp, case_proj_norm, forbidden_norms, scope_map):
                    case_leaks += 1
            scope_leaks += case_leaks

            if is_silent:
                silent_total += 1
                clean_silent = len(returned_paths) == 0 and not text_out.strip()
                if clean_silent:
                    silent_clean += 1
                per_case.append(
                    {
                        "id": case.get("id", f"case-{idx+1}"),
                        "category": case.get("category"),
                        "split": case.get("split"),
                        "silent": True,
                        "clean_silent": clean_silent,
                        "returned": returned_paths,
                        "scope_leaks": case_leaks,
                        "tokens": toks,
                        "latency_ms": round(elapsed_ms, 2),
                    }
                )
            else:
                active_queries += 1
                ranks = [
                    pos + 1
                    for pos, rp in enumerate(returned_paths)
                    if _norm_rel_fold(rp) in expected_fold
                ]
                best_rank = min(ranks) if ranks else None
                h1 = best_rank == 1
                h3 = best_rank is not None and best_rank <= 3
                rr = (1.0 / best_rank) if best_rank is not None else 0.0
                case_recall = 0.0
                if h1:
                    hit1_sum += 1
                if h3:
                    hit3_sum += 1
                mrr_sum += rr
                all_top3 = False
                if expected_fold:
                    returned_fold = {_norm_rel_fold(rp) for rp in returned_paths}
                    case_recall = sum(1 for e in expected_fold if e in returned_fold) / len(expected_fold)
                    pack_recall_sum += case_recall
                    top3_fold = {_norm_rel_fold(rp) for rp in returned_paths[:3]}
                    all_top3 = all(e in top3_fold for e in expected_fold)
                per_case.append(
                    {
                        "id": case.get("id", f"case-{idx+1}"),
                        "category": case.get("category"),
                        "split": case.get("split"),
                        "silent": False,
                        "expected": expected,
                        "returned": returned_paths[:6],
                        "best_rank": best_rank,
                        "expected_in_output": case_recall,
                        "all_expected_in_top3": all_top3,
                        "scope_leaks": case_leaks,
                        "tokens": toks,
                        "latency_ms": round(elapsed_ms, 2),
                    }
                )
    finally:
        for sf in temp_session_files:
            sf.unlink(missing_ok=True)

    if door == "pack":
        return {
            "door": "pack",
            "cases_total": len(cases),
            "active_query_cases": active_queries,
            "silent_cases": silent_total,
            "stale_cases_count": stale_count,
            "expected_in_output": round(pack_recall_sum / active_queries, 4) if active_queries else 0.0,
            "scope_leaks": scope_leaks,
            "tokens_mean": round(sum(tokens_list) / len(tokens_list), 2) if tokens_list else 0.0,
            "tokens_p95": round(_p95(tokens_list), 2),
            "latency_median_ms": round(statistics.median(latencies_ms), 2) if latencies_ms else 0.0,
            "latency_p95_ms": round(_p95(latencies_ms), 2),
            "cases": per_case,
        }

    out_metrics: dict[str, Any] = {
        "door": door,
        "cases_total": len(cases),
        "active_query_cases": active_queries,
        "silent_cases": silent_total,
        "stale_cases_count": stale_count,
        "hit_at_1": round(hit1_sum / active_queries, 4) if active_queries else 0.0,
        "hit_at_3": round(hit3_sum / active_queries, 4) if active_queries else 0.0,
        "mrr": round(mrr_sum / active_queries, 4) if active_queries else 0.0,
        "expected_in_output": round(pack_recall_sum / active_queries, 4) if active_queries else 0.0,
        "silence_precision": round(silent_clean / silent_total, 4) if silent_total else 1.0,
        "scope_leaks": scope_leaks,
        "tokens_mean": round(sum(tokens_list) / len(tokens_list), 2) if tokens_list else 0.0,
        "tokens_p95": round(_p95(tokens_list), 2),
        "latency_median_ms": round(statistics.median(latencies_ms), 2) if latencies_ms else 0.0,
        "latency_p95_ms": round(_p95(latencies_ms), 2),
    }
    if door == "context":
        out_metrics["silence_note"] = "context is explicit search and is not gated on silence (only hook is)."
    out_metrics["cases"] = per_case
    return out_metrics


def evaluate_vault_cases(
    vault: str | Path,
    cases: list[dict[str, Any]],
    *,
    stale_count: int = 0,
) -> dict[str, Any]:
    """Run ``context``, ``hook``, and ``pack`` retrieval doors on *cases* against *vault*."""
    vault_root = validate_vault_root(vault)
    sync_vault(vault_root)
    scope_map = _load_note_scope_map(vault_root)
    ctx_metrics = _evaluate_door(vault_root, cases, door="context", scope_map=scope_map, stale_count=stale_count)
    hook_metrics = _evaluate_door(vault_root, cases, door="hook", scope_map=scope_map, stale_count=stale_count)
    pack_metrics = _evaluate_door(vault_root, cases, door="pack", scope_map=scope_map, stale_count=stale_count)
    return {
        "vault": str(vault_root),
        "context": ctx_metrics,
        "hook": hook_metrics,
        "pack": pack_metrics,
    }


def _strip_case_details(door_res: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in door_res.items() if k != "cases"}


def _door_subset_metrics(door: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(cases)
    if door == "pack":
        return {
            "cases_total": n,
            "expected_in_output": round(
                sum(float(c.get("expected_in_output") or 0.0) for c in cases) / n,
                4,
            )
            if n
            else 0.0,
            "scope_leaks": sum(int(c.get("scope_leaks", 0)) for c in cases),
        }
    return {
        "cases_total": n,
        "hit_at_1": round(sum(1 for c in cases if c.get("best_rank") == 1) / n, 4) if n else 0.0,
        "hit_at_3": round(
            sum(1 for c in cases if c.get("best_rank") is not None and c["best_rank"] <= 3) / n,
            4,
        )
        if n
        else 0.0,
        "mrr": round(
            sum((1.0 / c["best_rank"]) for c in cases if c.get("best_rank") is not None) / n,
            4,
        )
        if n
        else 0.0,
        "expected_in_output": round(
            sum(float(c.get("expected_in_output") or 0.0) for c in cases) / n,
            4,
        )
        if n
        else 0.0,
        "all_expected_at_3": round(sum(1 for c in cases if c.get("all_expected_in_top3")) / n, 4) if n else 0.0,
        "scope_leaks": sum(int(c.get("scope_leaks", 0)) for c in cases),
    }


def _silent_subset_metrics(cases: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(cases)
    return {
        "silent_cases": n,
        "silence_precision": round(sum(1 for c in cases if c.get("clean_silent")) / n, 4) if n else 1.0,
        "scope_leaks": sum(int(c.get("scope_leaks", 0)) for c in cases),
    }


def _summarize_by_category(eval_res: dict[str, Any], *, split: str | None = None) -> dict[str, Any]:
    """Group active per-case metrics by ``category`` across all evaluated doors."""
    categories = sorted(
        {
            str(c.get("category"))
            for door in ("context", "hook", "pack")
            for c in (eval_res.get(door) or {}).get("cases") or []
            if c.get("category") and (split is None or c.get("split") == split)
        }
    )
    summary: dict[str, Any] = {}
    for cat in categories:
        entry: dict[str, Any] = {}
        total_cat = 0
        for door in ("context", "hook", "pack"):
            cat_cases = [
                c
                for c in (eval_res.get(door) or {}).get("cases") or []
                if c.get("category") == cat
                and not c.get("silent")
                and (split is None or c.get("split") == split)
            ]
            total_cat = max(total_cat, len(cat_cases))
            entry[door] = _door_subset_metrics(door, cat_cases)
            silent_cat = [
                c
                for c in (eval_res.get(door) or {}).get("cases") or []
                if c.get("category") == cat and c.get("silent") and (split is None or c.get("split") == split)
            ]
            if silent_cat and door != "pack":
                entry[door].update(_silent_subset_metrics(silent_cat))
        entry["cases_total"] = total_cat
        summary[cat] = entry
    return summary


def _summarize_by_split(eval_res: dict[str, Any]) -> dict[str, Any]:
    """Group active per-case metrics into ``dev`` and ``holdout`` splits."""
    splits = sorted(
        {
            str(c.get("split"))
            for door in ("context", "hook", "pack")
            for c in (eval_res.get(door) or {}).get("cases") or []
            if c.get("split")
        }
    )
    out: dict[str, Any] = {}
    for sp in splits:
        entry: dict[str, Any] = {}
        total_sp = 0
        for door in ("context", "hook", "pack"):
            sp_cases = [
                c
                for c in (eval_res.get(door) or {}).get("cases") or []
                if c.get("split") == sp and not c.get("silent")
            ]
            total_sp = max(total_sp, len(sp_cases))
            entry[door] = _door_subset_metrics(door, sp_cases)
        entry["cases_total"] = total_sp
        entry["by_category"] = _summarize_by_category(eval_res, split=sp)
        out[sp] = entry
    return out


def _noise_stats(cases: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(cases)
    noisy = sum(1 for c in cases if not c.get("clean_silent"))
    return {"cases_total": n, "noisy": noisy, "noise_rate": round(noisy / n, 4) if n else 0.0}


def evaluate_no_answer_cases(vault: str | Path, cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Noise rate (messages that got a note / all messages) for hook and context on silent cases."""
    vault_root = validate_vault_root(vault)
    sync_vault(vault_root)
    scope_map = _load_note_scope_map(vault_root)
    out: dict[str, Any] = {"vault": str(vault_root)}
    for door in ("hook", "context"):
        res = _evaluate_door(vault_root, cases, door=door, scope_map=scope_map, stale_count=0)
        per_case = res["cases"]
        entry = _noise_stats(per_case)
        entry["by_split"] = {
            sp: _noise_stats([c for c in per_case if c.get("split") == sp])
            for sp in sorted({str(c.get("split")) for c in per_case if c.get("split")})
        }
        entry["by_category"] = {
            cat: _noise_stats([c for c in per_case if c.get("category") == cat])
            for cat in sorted({str(c.get("category")) for c in per_case if c.get("category")})
        }
        out[door] = entry
    return out


def _history_path(state_vault: Path) -> Path:
    return state_dir_for_vault(state_vault) / "evals" / "retrieval-history.jsonl"


def _compute_deltas(cur: dict[str, Any], prev: dict[str, Any]) -> dict[str, Any]:
    deltas: dict[str, Any] = {}
    door_keys = {
        "context": ("hit_at_1", "hit_at_3", "mrr", "expected_in_output", "silence_precision", "scope_leaks", "tokens_mean", "latency_median_ms"),
        "hook": ("hit_at_1", "hit_at_3", "mrr", "expected_in_output", "silence_precision", "scope_leaks", "tokens_mean", "latency_median_ms"),
        "pack": ("expected_in_output", "scope_leaks", "tokens_mean", "latency_median_ms"),
    }
    for door in ("context", "hook", "pack"):
        if door in cur and door in prev:
            d_map: dict[str, float] = {}
            for key in door_keys[door]:
                d_map[key] = round(float(cur[door].get(key, 0.0)) - float(prev[door].get(key, 0.0)), 4)
            deltas[door] = d_map
    return deltas

def evaluate_long_cases(vault: str | Path, *, splits: tuple[str, ...] = ("dev", "holdout")) -> dict[str, Any]:
    """Hook results for the exam questions as they are and wrapped in small talk (B: long messages must not lose their note)."""

    def _load(path: Path, key: str) -> list[dict[str, Any]]:
        return json.loads(path.read_text(encoding="utf-8-sig"))[key]

    vault_root = validate_vault_root(vault)
    sync_vault(vault_root)
    scope_map = _load_note_scope_map(vault_root)
    # The fixture set has no split of its own: even rows count as dev, odd rows as holdout.
    fixture = [dict(c, split=("dev", "holdout")[i % 2]) for i, c in enumerate(_load(DEFAULT_FIXTURE_CASES, "cases"))]
    cases = [*_load(DEFAULT_HARD_CASES, "cases"), *fixture, *_load(DEFAULT_NO_ANSWER_CASES, "cases")]
    frames = _load(DEFAULT_LONG_FRAMES, "frames")
    out: dict[str, Any] = {"vault": str(vault_root), "by_split": {}}
    for split in splits:
        part = [c for c in cases if c.get("split") == split]
        rows: dict[str, Any] = {}
        for frame in [{"id": "short", "head": "", "tail": ""}, *(f for f in frames if f["split"] == split)]:
            wrapped = [dict(c, question=f"{frame['head']} {c['question']} {frame['tail']}".strip()) for c in part]
            res = _evaluate_door(vault_root, wrapped, door="hook", scope_map=scope_map, stale_count=0)
            rows[frame["id"]] = {
                "hit_at_3": res["hit_at_3"],
                "noise_rate": _noise_stats([c for c in res["cases"] if c.get("clean_silent") is not None])["noise_rate"],
            }
        out["by_split"][split] = rows
    return out


def embedding_coverage(notes: list[tuple[str, str]]) -> dict[str, Any]:
    """How much text of these ``(title, body)`` notes no vector holds: a long first paragraph is cut, and so is the end."""
    from brain_eleven.vault.embeddings import _scrub_body_keep_paragraphs, chunk_note_for_embedding

    def _size(text: str) -> int:
        return len("".join(text.split()))

    out = {"notes": len(notes), "first_paragraph_cut": 0, "end_missing": 0, "chars": 0, "chars_missing_first": 0, "chars_missing_end": 0}
    for title, body in notes:
        paras = [p for p in re.split(r"\n\s*\n+", _scrub_body_keep_paragraphs(body)) if p.strip()]
        if paras and paras[0].strip().lstrip("#").strip() == title.strip():
            paras = paras[1:]
        if not paras:
            continue
        chunks = chunk_note_for_embedding(title, body)
        first = _size(paras[0]) - _size(chunks[0].removeprefix(title.strip()))
        end = sum(map(_size, paras[1:])) - sum(map(_size, chunks[1:]))
        out["chars"] += sum(map(_size, paras))
        out["first_paragraph_cut"] += first > 0
        out["end_missing"] += end > 0
        out["chars_missing_first"] += first
        out["chars_missing_end"] += end
    return out


def evaluate_uzun_not_cases(
    vault: str | Path, *, splits: tuple[str, ...] = ("dev", "holdout"), embed_config: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Is the answer sentence of a long note in the hook text, and in that note's own excerpt? Runs on a temp vault copy.

    ``note_given_answer_missing``: the right note came without the answer sentence, so it was cut or another section was
    shown. ``followup``: a second question on a note whose other part was given earlier in the same session.
    *embed_config* (``model``, ``dims``, ``url``) adds vector search, made on the copy.
    """
    data = json.loads(DEFAULT_UZUN_NOT.read_text(encoding="utf-8-sig"))
    bodies = {n["path"]: n["body"] for n in data["notes"]}
    out: dict[str, Any] = {"vault": str(vault), "by_split": {}}
    estimator = ConservativeTokenEstimator()
    with tempfile.TemporaryDirectory(prefix="b11-uzun-not-") as tmp:
        vault_root = Path(tmp) / "kasa"
        shutil.copytree(vault, vault_root)
        try:
            for rel_path, body in bodies.items():
                (vault_root / rel_path).parent.mkdir(parents=True, exist_ok=True)
                (vault_root / rel_path).write_text(body, encoding="utf-8")
            sync_vault(vault_root)
            if embed_config is not None and embed_config.get("enabled", True):
                from brain_eleven.vault.embeddings import enable_embeddings, sync_embeddings
                from brain_eleven.vault.frontmatter import extract_title, parse_note

                enable_embeddings(vault_root, **{k: v for k, v in embed_config.items() if k in ("model", "dims", "url")})
                out["embed"] = {k: v for k, v in sync_embeddings(vault_root).items() if k in ("status", "embedded_notes", "failed_notes")}
                parsed = [(rel_path, *parse_note(text)) for rel_path, text in bodies.items()]
                out["embed"]["coverage"] = embedding_coverage([(extract_title(rel, fm, body), body) for rel, fm, body in parsed])
            for split in splits:
                rows = []
                earlier: dict[str, str] = {}
                followups: list[tuple[bool, bool, int]] = []
                for case in (c for c in data["cases"] if c["split"] == split):
                    question = case["question"]
                    started = time.perf_counter()
                    _, returned, text = _run_door("hook", vault_root, question, None, split, len(rows), vault_root, [])
                    elapsed_ms = (time.perf_counter() - started) * 1000.0
                    if case["target"] in earlier:
                        for asked in (earlier[case["target"]], question):
                            _, later, later_text = _run_door("hook", vault_root, asked, None, f"{split}-devam", len(rows), vault_root, [])
                        followups.append((case["target"] in later, case["answer"] in later_text, estimator.estimate(later_text).count if later_text else 0))
                    earlier.setdefault(case["target"], question)
                    tokens = [t for t, _, _ in expand_query_tokens(list(dict.fromkeys(meaningful_tokens(question))), vault=vault_root)[0]]
                    excerpt = build_match_excerpt(bodies[case["target"]], tokens, max_chars=700)
                    others = sum(path != case["target"] for path in returned)
                    tokens = estimator.estimate(text).count if text else 0
                    rows.append((case["target"] in returned, case["answer"] in text, case["answer"] in excerpt, len(text), others, tokens, elapsed_ms))
                n = len(rows)
                out["by_split"][split] = {
                    "cases_total": n,
                    "note_in_hook": round(sum(r[0] for r in rows) / n, 4),
                    "answer_in_hook": round(sum(r[1] for r in rows) / n, 4),
                    "answer_in_excerpt": round(sum(r[2] for r in rows) / n, 4),
                    "chars_mean": round(sum(r[3] for r in rows) / n, 1),
                    "chars_max": max(r[3] for r in rows),
                    "note_given_answer_missing": round(sum(r[0] and not r[1] for r in rows) / n, 4),
                    "other_notes_mean": round(sum(r[4] for r in rows) / n, 2),
                    "tokens_mean": round(sum(r[5] for r in rows) / n, 1),
                    "latency_median_ms": round(statistics.median(r[6] for r in rows), 1),
                    "followup": {
                        "cases": len(followups),
                        "note_in_hook": sum(f[0] for f in followups),
                        "answer_in_hook": sum(f[1] for f in followups),
                        "tokens_mean": round(sum(f[2] for f in followups) / len(followups), 1) if followups else 0.0,
                    },
                }
        finally:
            shutil.rmtree(state_dir_for_vault(vault_root), ignore_errors=True)
    return out


def check_retrieval_gate(
    eval_result: dict[str, Any],
    baseline_path: Path | None = None,
) -> list[str]:
    """Return list of gate failure reasons against ``evals/retrieval/baseline.json``."""
    b_path = baseline_path or DEFAULT_BASELINE_PATH
    if not b_path.is_file():
        return [f"Missing retrieval baseline file: {b_path}"]
    baseline = json.loads(b_path.read_text(encoding="utf-8-sig"))
    fixture_res = (eval_result.get("sets") or {}).get("fixture")
    if not isinstance(fixture_res, dict):
        return ["Missing fixture results in retrieval eval output"]

    failures: list[str] = []
    for door in ("context", "hook"):
        cur = fixture_res.get(door) or {}
        base = baseline.get(door) or {}
        if int(cur.get("scope_leaks", 0)) > 0:
            failures.append(f"{door}.scope_leaks={cur.get('scope_leaks')} (must be 0)")
        if "hit_at_3" in base:
            if float(cur.get("hit_at_3", 0.0)) < float(base["hit_at_3"]) - 0.02 - 1e-9:
                failures.append(
                    f"{door}.hit_at_3={cur.get('hit_at_3')} fell >0.02 below baseline {base['hit_at_3']}"
                )
        if door == "hook" and "silence_precision" in base:
            if float(cur.get("silence_precision", 0.0)) < float(base["silence_precision"]) - 0.02 - 1e-9:
                failures.append(
                    f"hook.silence_precision={cur.get('silence_precision')} fell >0.02 below baseline {base['silence_precision']}"
                )
    return failures


def run_retrieval_eval(
    vault: str | Path | None = None,
    *,
    case_set: str = "fixture",
    save: bool = False,
    compare: str | None = None,
    fixture_dir: str | Path | None = None,
    cases_path: str | Path | None = None,
    hard_cases_path: str | Path | None = None,
    owner_note_rel: str = OWNER_EXAM_REL_PATH,
    embed_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run G18 retrieval exam on ``fixture``, ``hard``, ``vault``, or ``both`` sets."""
    if case_set not in {"fixture", "hard", "vault", "both", "standard", "no_answer", "long", "uzun_not"}:
        raise ValueError(
            "eval-retrieval --set must be 'fixture', 'hard', 'vault', 'both', 'standard', 'no_answer', 'long', or 'uzun_not'"
        )
    if compare is not None and compare != "last":
        raise ValueError("eval-retrieval --compare currently supports only 'last'")

    sets_out: dict[str, Any] = {}
    state_target: Path | None = None
    f_vault = Path(fixture_dir or DEFAULT_FIXTURE_VAULT)

    if embed_config is not None and case_set in {"fixture", "hard", "both"} and f_vault.is_dir():
        from brain_eleven.vault.embeddings import enable_embeddings, disable_embeddings, sync_embeddings

        if embed_config.get("enabled"):
            en_kwargs = {k: embed_config[k] for k in ("model", "dims", "url") if k in embed_config}
            enable_embeddings(f_vault, **en_kwargs)
            sync_embeddings(f_vault)
        else:
            disable_embeddings(f_vault)

    if case_set in {"fixture", "both"}:
        f_cases_path = Path(cases_path or DEFAULT_FIXTURE_CASES)
        if not f_vault.is_dir() or not f_cases_path.is_file():
            raise FileNotFoundError("Fixture vault or fixture_cases.json not found")
        raw_cases = json.loads(f_cases_path.read_text(encoding="utf-8-sig"))
        f_cases = raw_cases["cases"] if isinstance(raw_cases, dict) else raw_cases
        res_fix = evaluate_vault_cases(f_vault, f_cases, stale_count=0)
        sets_out["fixture"] = {
            "vault": res_fix["vault"],
            "context": _strip_case_details(res_fix["context"]),
            "hook": _strip_case_details(res_fix["hook"]),
            "pack": _strip_case_details(res_fix["pack"]),
        }
        state_target = f_vault

    if case_set in {"hard", "both"}:
        h_cases_path = Path(hard_cases_path or DEFAULT_HARD_CASES)
        if not f_vault.is_dir() or not h_cases_path.is_file():
            raise FileNotFoundError("Fixture vault or fixture_hard_cases.json not found")
        raw_hard = json.loads(h_cases_path.read_text(encoding="utf-8-sig"))
        h_cases = raw_hard["cases"] if isinstance(raw_hard, dict) else raw_hard
        res_hard = evaluate_vault_cases(f_vault, h_cases, stale_count=0)
        sets_out["hard"] = {
            "vault": res_hard["vault"],
            "gated": False,
            "context": _strip_case_details(res_hard["context"]),
            "hook": _strip_case_details(res_hard["hook"]),
            "pack": _strip_case_details(res_hard["pack"]),
            "by_category": _summarize_by_category(res_hard),
            "by_split": _summarize_by_split(res_hard),
        }
        if state_target is None:
            state_target = f_vault

    if case_set == "no_answer":
        na_path = Path(DEFAULT_NO_ANSWER_CASES)
        if not f_vault.is_dir() or not na_path.is_file():
            raise FileNotFoundError("Fixture vault or fixture_no_answer_cases.json not found")
        raw_na = json.loads(na_path.read_text(encoding="utf-8-sig"))
        na_cases = raw_na["cases"] if isinstance(raw_na, dict) else raw_na
        sets_out["no_answer"] = evaluate_no_answer_cases(f_vault, na_cases)
        state_target = f_vault

    if case_set == "long":
        sets_out["long"] = evaluate_long_cases(f_vault)
        state_target = f_vault

    if case_set == "uzun_not":
        sets_out["uzun_not"] = evaluate_uzun_not_cases(f_vault, embed_config=embed_config)
        state_target = f_vault

    if case_set == "standard":
        from brain_eleven.runtime.standard_eval import run_standard_eval

        if not f_vault.is_dir():
            raise FileNotFoundError("Fixture vault not found")
        sets_out["standard"] = {"vault": str(f_vault), **run_standard_eval(fixture_dir=f_vault)}
        state_target = f_vault

    if case_set == "vault" or (case_set == "both" and vault):
        if not vault:
            raise ValueError("--vault is required when --set includes 'vault'")
        v_root = validate_vault_root(vault)
        from brain_eleven.runtime.exam_build import built_exam_path, load_built_exam, split_live_and_stale

        built = load_built_exam(v_root) if owner_note_rel == OWNER_EXAM_REL_PATH else None
        if built is not None:
            # B32: a frozen exam from `exam build` keeps before/after runs on the same questions.
            live_cases, missing = split_live_and_stale(v_root, built["cases"])
            res_vault = evaluate_vault_cases(v_root, live_cases, stale_count=len(missing))
            sets_out["vault"] = {
                "vault": res_vault["vault"],
                "exam_source": "built",
                "exam_file": str(built_exam_path(v_root)),
                "built_at": built.get("built_at"),
                "stale_cases": missing,
                "context": _strip_case_details(res_vault["context"]),
                "hook": _strip_case_details(res_vault["hook"]),
                "pack": _strip_case_details(res_vault["pack"]),
                "by_split": _summarize_by_split(res_vault),
            }
        else:
            parsed = parse_owner_exam_note(v_root, rel_path=owner_note_rel)
            res_vault = evaluate_vault_cases(v_root, parsed["cases"], stale_count=len(parsed["stale_cases"]))
            sets_out["vault"] = {
                "vault": res_vault["vault"],
                "exam_note": parsed["path"],
                "exam_exists": parsed["exists"],
                "stale_cases": parsed["stale_cases"],
                "context": _strip_case_details(res_vault["context"]),
                "hook": _strip_case_details(res_vault["hook"]),
                "pack": _strip_case_details(res_vault["pack"]),
            }
        state_target = v_root

    if vault:
        state_target = validate_vault_root(vault)
    assert state_target is not None
    hist_file = _history_path(state_target)

    prev_entry: dict[str, Any] | None = None
    if hist_file.is_file():
        lines = [ln for ln in hist_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        for raw_ln in reversed(lines):
            try:
                rec = json.loads(raw_ln)
            except json.JSONDecodeError:
                continue
            if rec.get("case_set") == case_set:
                prev_entry = rec
                break

    snapshot = {
        "at": _utc_now(),
        "case_set": case_set,
        "sets": sets_out,
    }
    if save:
        hist_file.parent.mkdir(parents=True, exist_ok=True)
        with open(hist_file, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(snapshot, ensure_ascii=False) + "\n")

    out: dict[str, Any] = {
        "status": "OK",
        "case_set": case_set,
        "sets": sets_out,
        "saved": bool(save),
        "history_path": str(hist_file) if save or hist_file.is_file() else None,
    }

    if compare == "last":
        if prev_entry is None:
            out["comparison"] = {"status": "NO_PREVIOUS_ENTRY"}
        else:
            comp_sets: dict[str, Any] = {}
            for sname, sdata in sets_out.items():
                if sname in (prev_entry.get("sets") or {}):
                    comp_sets[sname] = _compute_deltas(sdata, prev_entry["sets"][sname])
            out["comparison"] = {
                "status": "OK",
                "previous_at": prev_entry.get("at"),
                "deltas": comp_sets,
            }

    return out


def format_retrieval_eval_text(result: dict[str, Any]) -> str:
    """Render concise human-readable summary of ``eval-retrieval`` output."""
    lines = [f"Retrieval Eval ({result.get('case_set')})"]
    for sname, sdata in (result.get("sets") or {}).items():
        if sname == "standard":
            from brain_eleven.runtime.standard_eval import format_standard_eval_text

            lines.extend(format_standard_eval_text(sdata))
            continue
        if sname == "no_answer":
            lines.append(f"\n[no_answer] (not gated) {sdata.get('vault')}")
            for door in ("hook", "context"):
                m = sdata.get(door) or {}
                lines.append(f"  {door:7s}: noise={m.get('noise_rate')} ({m.get('noisy')}/{m.get('cases_total')})")
                for sp, s in (m.get("by_split") or {}).items():
                    lines.append(f"    [{sp}] noise={s.get('noise_rate')} ({s.get('noisy')}/{s.get('cases_total')})")
            continue
        if sname == "long":
            lines.append(f"\n[long] {sdata.get('vault')}")
            for sp, rows in sdata["by_split"].items():
                lines.extend(f"  [{sp}] {fid:5s}: hook hit@3={r['hit_at_3']} noise={r['noise_rate']}" for fid, r in rows.items())
            continue
        if sname == "uzun_not":
            lines.append(f"\n[uzun_not] {sdata.get('vault')}")
            lines.extend(
                f"  [{sp}] answer in hook={r['answer_in_hook']} in excerpt={r['answer_in_excerpt']} "
                f"note={r['note_in_hook']} chars(mean/max)={r['chars_mean']}/{r['chars_max']} "
                f"note without answer={r['note_given_answer_missing']} other notes={r['other_notes_mean']} tokens={r['tokens_mean']} "
                f"ms={r['latency_median_ms']} follow-up answer={r['followup']['answer_in_hook']}/{r['followup']['cases']}"
                for sp, r in sdata["by_split"].items()
            )
            continue
        tag = " (not gated)" if sname == "hard" else ""
        lines.append(f"\n[{sname}]{tag} {sdata.get('vault')}")
        if sname == "vault":
            stale = sdata.get("stale_cases") or []
            if sdata.get("exam_source") == "built":
                lines.append(f"  exam: built {sdata.get('built_at')} (stale={len(stale)}) {sdata.get('exam_file')}")
            else:
                lines.append(f"  exam: {sdata.get('exam_note')} (exists={sdata.get('exam_exists')}, stale={len(stale)})")
        for door in ("context", "hook", "pack"):
            m = sdata.get(door) or {}
            if not m:
                continue
            if door == "pack":
                lines.append(
                    f"  {door:7s}: in_out={m.get('expected_in_output')} leaks={m.get('scope_leaks')} "
                    f"tok(mean/p95)={m.get('tokens_mean')}/{m.get('tokens_p95')} "
                    f"lat(med/p95)={m.get('latency_median_ms')}/{m.get('latency_p95_ms')} ms"
                )
            else:
                lines.append(
                    f"  {door:7s}: hit@1={m.get('hit_at_1')} hit@3={m.get('hit_at_3')} mrr={m.get('mrr')} "
                    f"in_out={m.get('expected_in_output')} silence={m.get('silence_precision')} leaks={m.get('scope_leaks')} "
                    f"tok(mean/p95)={m.get('tokens_mean')}/{m.get('tokens_p95')} "
                    f"lat(med/p95)={m.get('latency_median_ms')}/{m.get('latency_p95_ms')} ms"
                )
                if door == "context":
                    note = m.get("silence_note") or "context is explicit search and is not gated on silence (only hook is)."
                    lines.append(f"  note   : {note}")
        by_cat = sdata.get("by_category") or {}
        if by_cat:
            lines.append("  by_category:")
            for cat, cdata in by_cat.items():
                cc = cdata.get("context") or {}
                ch = cdata.get("hook") or {}
                cp = cdata.get("pack") or {}
                extra = ""
                if "silent_cases" in ch:
                    extra += f" silent={ch.get('silent_cases')} hook_silence={ch.get('silence_precision')}"
                if cat == "multi_note":
                    extra += f" all@3(context={cc.get('all_expected_at_3')}, hook={ch.get('all_expected_at_3')})"
                lines.append(
                    f"    - {cat} ({cdata.get('cases_total')}): "
                    f"context(h@1={cc.get('hit_at_1')}, h@3={cc.get('hit_at_3')}, mrr={cc.get('mrr')}) "
                    f"hook(h@1={ch.get('hit_at_1')}, h@3={ch.get('hit_at_3')}, mrr={ch.get('mrr')}) "
                    f"pack(in_out={cp.get('expected_in_output')}, leaks={cp.get('scope_leaks')}){extra}"
                )
        by_split = sdata.get("by_split") or {}
        if by_split:
            lines.append("  by_split:")
            for sp, sinfo in by_split.items():
                sc = sinfo.get("context") or {}
                sh = sinfo.get("hook") or {}
                sp_pack = sinfo.get("pack") or {}
                lines.append(
                    f"    [{sp}] ({sinfo.get('cases_total')}): "
                    f"context(h@1={sc.get('hit_at_1')}, h@3={sc.get('hit_at_3')}, mrr={sc.get('mrr')}) "
                    f"hook(h@1={sh.get('hit_at_1')}, h@3={sh.get('hit_at_3')}, mrr={sh.get('mrr')}) "
                    f"pack(in_out={sp_pack.get('expected_in_output')}, leaks={sp_pack.get('scope_leaks')})"
                )
                for cat, cdata in (sinfo.get("by_category") or {}).items():
                    cc = cdata.get("context") or {}
                    ch = cdata.get("hook") or {}
                    cp = cdata.get("pack") or {}
                    lines.append(
                        f"      - {cat} ({cdata.get('cases_total')}): "
                        f"context(h@1={cc.get('hit_at_1')}, h@3={cc.get('hit_at_3')}, mrr={cc.get('mrr')}) "
                        f"hook(h@1={ch.get('hit_at_1')}, h@3={ch.get('hit_at_3')}, mrr={ch.get('mrr')}) "
                        f"pack(in_out={cp.get('expected_in_output')}, leaks={cp.get('scope_leaks')})"
                    )
    comp = result.get("comparison")
    if isinstance(comp, dict) and comp.get("status") == "OK":
        lines.append(f"\nCompare vs {comp.get('previous_at')}: {json.dumps(comp.get('deltas'), ensure_ascii=False)}")
    return "\n".join(lines)
