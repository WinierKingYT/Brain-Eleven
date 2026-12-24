"""B1 standard gate: do hooks deliver a matching standard card's *content* to the agent?

No model calls. SessionStart, SubagentStart and UserPromptSubmit are called directly on a
temporary copy of the retrieval fixture vault with ``standard_overlay/base`` (empty scenario)
and additionally ``standard_overlay/full`` (full scenario: Core, rules, long Last-Session...).
The fixture vault itself is never modified.
"""

from __future__ import annotations

import json
import os
import shutil
import statistics
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from brain_eleven.runtime.token_estimate import ConservativeTokenEstimator
from brain_eleven.vault.frontmatter import parse_note
from brain_eleven.vault.hooks import (
    MAX_SESSION_START_CHARS,
    handle_session_start,
    handle_subagent_start,
    handle_user_prompt,
)
from brain_eleven.vault.paths import state_dir_for_vault
from brain_eleven.vault.search_text import normalize_turkish

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FIXTURE_VAULT = REPO_ROOT / "evals" / "retrieval" / "fixture_vault"
DEFAULT_STANDARD_CASES = REPO_ROOT / "evals" / "retrieval" / "fixture_standard_cases.json"
DEFAULT_STANDARD_OVERLAY = REPO_ROOT / "evals" / "retrieval" / "standard_overlay"

HOOK_DOORS = ("session_start", "subagent_start", "user_prompt")
SCENARIOS = ("empty", "full")
_ITEM_PREFIX_CHARS = 32


def _section_items(body: str, heading: str) -> list[str]:
    items: list[str] = []
    inside = False
    for raw in body.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            inside = line[3:].strip().casefold() == heading.casefold()
            continue
        if inside and line.startswith("- "):
            text = line[2:].strip()
            if text.startswith("[ ]") or text.lower().startswith("[x]"):
                text = text[3:].strip()
            if text:
                items.append(text)
    return items


def load_standard_markers(vault_root: Path) -> dict[str, dict[str, Any]]:
    """Return ``slug -> {checklist, avoid, names}`` read from ``Bilgi/Standartlar/*/Kart.md``."""
    base = vault_root / "Bilgi" / "Standartlar"
    out: dict[str, dict[str, Any]] = {}
    if not base.is_dir():
        return out
    for entry in sorted(base.iterdir(), key=lambda p: p.name.casefold()):
        card = entry / "Kart.md"
        if not card.is_file():
            continue
        fm, body = parse_note(card.read_text(encoding="utf-8-sig", errors="replace"))
        slug = str(fm.get("standard") or entry.name)
        out[slug] = {
            "checklist": _section_items(body, "Kontrol Listesi"),
            "avoid": _section_items(body, "Kaçınılacaklar"),
            "names": [slug, f"Bilgi/Standartlar/{entry.name}/Kart", str(fm.get("title") or "")],
        }
    return out


def _fold(text: str) -> str:
    return normalize_turkish(text or "")


def _has_content(text_fold: str, marker: dict[str, Any]) -> bool:
    return any(_fold(item[:_ITEM_PREFIX_CHARS]) in text_fold for item in marker["checklist"] if item)


def _has_name(text_fold: str, marker: dict[str, Any]) -> bool:
    return any(n and _fold(n) in text_fold for n in marker["names"])


def _standard_lines(text: str, markers: dict[str, dict[str, Any]]) -> list[str]:
    needles: list[str] = []
    for m in markers.values():
        needles.extend(_fold(n) for n in m["names"] if n)
        needles.extend(_fold(i[:_ITEM_PREFIX_CHARS]) for i in m["checklist"] + m["avoid"] if i)
    kept: list[str] = []
    for line in text.splitlines():
        lf = _fold(line)
        if any(n and n in lf for n in needles):
            kept.append(line)
    return kept


def _prepare_vault(dst: Path, fixture_vault: Path, overlay: Path, scenario: str) -> None:
    shutil.copytree(fixture_vault, dst)
    for layer in ("base", "full") if scenario == "full" else ("base",):
        src = overlay / layer
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
    # One mtime for every copied file: notes without frontmatter dates take their date from mtime, and the
    # generated project map (Harita.md) orders notes by it. Checkout timing (seconds apart on Windows CI) used
    # to reorder the map, so an excerpt sometimes reached the standards section (flaky false injection).
    stamp = time.time()
    for path in dst.rglob("*"):
        if path.is_file():
            os.utime(path, (stamp, stamp))


def _run_hooks(vault_root: Path, case: dict[str, Any], nonce: str) -> dict[str, str]:
    project = case.get("project")
    cwd = str(vault_root / "Projeler" / project) if project else ""
    sid = f"std-eval-{nonce}-{case['id']}"
    outputs: dict[str, str] = {}

    def _ctx(res: dict[str, Any]) -> str:
        return str((res.get("hookSpecificOutput") or {}).get("additionalContext") or "")

    outputs["session_start"] = _ctx(
        handle_session_start(vault_root, {"session_id": sid, "cwd": cwd, "source": "startup"}, track_corrections=False)
    )
    outputs["subagent_start"] = _ctx(handle_subagent_start(vault_root, {"session_id": sid, "cwd": cwd}))
    outputs["user_prompt"] = _ctx(
        handle_user_prompt(
            vault_root, {"session_id": sid, "cwd": cwd, "prompt": str(case["prompt"])}, track_corrections=False
        )
    )
    return outputs


def _score_scenario(vault_root: Path, cases: list[dict[str, Any]]) -> dict[str, Any]:
    estimator = ConservativeTokenEstimator()
    markers = load_standard_markers(vault_root)
    nonce = uuid.uuid4().hex[:8]
    per_case: list[dict[str, Any]] = []
    session_start_chars: list[int] = []

    for case in cases:
        outputs = _run_hooks(vault_root, case, nonce)
        outputs["any"] = "\n\n".join(outputs[d] for d in HOOK_DOORS if outputs[d])
        session_start_chars.append(len(outputs["session_start"]))
        expected = str(case.get("expected_standard") or "")
        entry: dict[str, Any] = {
            "id": case["id"],
            "kind": case.get("kind"),
            "project": case.get("project"),
            "expected_standard": expected,
            "doors": {},
        }
        for door, text in outputs.items():
            tf = _fold(text)
            content = sorted(s for s, m in markers.items() if _has_content(tf, m))
            names = sorted(s for s, m in markers.items() if _has_name(tf, m))
            std_lines = _standard_lines(text, markers)
            std_text = "\n".join(std_lines)
            entry["doors"][door] = {
                "content": content,
                "names": names,
                "std_chars": len(std_text),
                "std_tokens": estimator.estimate(std_text).count if std_text else 0,
                "total_chars": len(text),
                "std_lines": [ln[:160] for ln in std_lines[:3]],
            }
        per_case.append(entry)

    summary: dict[str, Any] = {}
    matching = [c for c in per_case if c["expected_standard"]]
    nonmatching = [c for c in per_case if not c["expected_standard"]]
    for door in HOOK_DOORS + ("any",):
        content_hits = sum(1 for c in matching if c["expected_standard"] in c["doors"][door]["content"])
        name_hits = sum(
            1
            for c in matching
            if c["expected_standard"] in c["doors"][door]["names"] or c["expected_standard"] in c["doors"][door]["content"]
        )
        wrong = sum(
            1
            for c in matching
            if any(s != c["expected_standard"] for s in c["doors"][door]["content"])
        )
        false_inj = sum(1 for c in nonmatching if c["doors"][door]["content"] or c["doors"][door]["names"])
        false_content = sum(1 for c in nonmatching if c["doors"][door]["content"])
        std_chars = [c["doors"][door]["std_chars"] for c in per_case]
        std_tokens = [c["doors"][door]["std_tokens"] for c in per_case]
        injected_chars = [x for x in std_chars if x > 0]
        summary[door] = {
            "matching_cases": len(matching),
            "content_hits": content_hits,
            "content_rate": round(content_hits / len(matching), 4) if matching else 0.0,
            "name_or_content_hits": name_hits,
            "wrong_standard_content": wrong,
            "nonmatching_cases": len(nonmatching),
            "false_injections": false_inj,
            # which non-matching cases leaked a standard (ids + standards), to diagnose flaky runs
            "false_injection_cases": [
                {
                    "id": c["id"],
                    "content": c["doors"][door]["content"],
                    "names": c["doors"][door]["names"],
                    "lines": c["doors"][door]["std_lines"],
                }
                for c in nonmatching
                if c["doors"][door]["content"] or c["doors"][door]["names"]
            ],
            "false_content": false_content,
            "std_chars_mean": round(statistics.mean(std_chars), 2) if std_chars else 0.0,
            "std_chars_mean_when_injected": round(statistics.mean(injected_chars), 2) if injected_chars else 0.0,
            "std_tokens_mean": round(statistics.mean(std_tokens), 2) if std_tokens else 0.0,
        }
    summary["session_start_chars_max"] = max(session_start_chars) if session_start_chars else 0
    summary["session_start_limit"] = MAX_SESSION_START_CHARS
    return {"summary": summary, "cases": per_case}


def run_standard_eval(
    *,
    fixture_dir: str | Path | None = None,
    cases_path: str | Path | None = None,
    overlay_dir: str | Path | None = None,
    include_cases: bool = False,
) -> dict[str, Any]:
    """Run the standard gate for both scenarios on temp vault copies; never writes the fixture."""
    f_vault = Path(fixture_dir or DEFAULT_FIXTURE_VAULT)
    c_path = Path(cases_path or DEFAULT_STANDARD_CASES)
    overlay = Path(overlay_dir or DEFAULT_STANDARD_OVERLAY)
    if not f_vault.is_dir() or not c_path.is_file():
        raise FileNotFoundError("Fixture vault or fixture_standard_cases.json not found")
    raw = json.loads(c_path.read_text(encoding="utf-8-sig"))
    cases = raw["cases"] if isinstance(raw, dict) else raw

    out: dict[str, Any] = {"gated": False, "cases_total": len(cases), "scenarios": {}}
    with tempfile.TemporaryDirectory(prefix="b11-std-eval-") as tmp:
        for scenario in SCENARIOS:
            vault_root = Path(tmp) / scenario
            _prepare_vault(vault_root, f_vault, overlay, scenario)
            try:
                scored = _score_scenario(vault_root, cases)
            finally:
                shutil.rmtree(state_dir_for_vault(vault_root), ignore_errors=True)
            entry: dict[str, Any] = dict(scored["summary"])
            if include_cases:
                entry["cases"] = scored["cases"]
            out["scenarios"][scenario] = entry
    return out


def format_standard_eval_text(res: dict[str, Any]) -> list[str]:
    lines = [f"\n[standard] (not gated) cases={res.get('cases_total')}"]
    for scenario, data in (res.get("scenarios") or {}).items():
        lines.append(
            f"  {scenario}: session_start_chars_max={data.get('session_start_chars_max')}/{data.get('session_start_limit')}"
        )
        for door in HOOK_DOORS + ("any",):
            m = data.get(door) or {}
            lines.append(
                f"    {door:14s}: content={m.get('content_hits')}/{m.get('matching_cases')} "
                f"name_or_content={m.get('name_or_content_hits')} wrong={m.get('wrong_standard_content')} "
                f"false_inj={m.get('false_injections')}/{m.get('nonmatching_cases')} "
                f"std_chars(mean/inj)={m.get('std_chars_mean')}/{m.get('std_chars_mean_when_injected')} "
                f"std_tok={m.get('std_tokens_mean')}"
            )
    return lines
