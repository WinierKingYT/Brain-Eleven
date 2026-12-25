"""Tests for G18: retrieval exam runner, owner-note parser, leak detector, history/compare, and gate."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime import retrieval_eval
from brain_eleven.runtime.retrieval_eval import (
    _is_scope_leak,
    check_retrieval_gate,
    parse_owner_exam_note,
    run_retrieval_eval,
)
from brain_eleven.vault import init_vault, note_create


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)


# The in-repo fixture vault is read-only here and its exam is deterministic, yet these tests ran the
# same 100-case hard exam six times (CLI json, text, `both` twice, API) - most of this module's run
# time, several minutes on Windows CI.  Reuse one result per (fixture vault, cases); every test still
# goes through the CLI and the report code, and any other vault is evaluated fresh.
_FIXTURE_EXAM_CACHE: dict[tuple[str, str], dict] = {}


@pytest.fixture(autouse=True)
def reuse_fixture_exam(monkeypatch):
    real = retrieval_eval.evaluate_vault_cases
    fixture_root = str(retrieval_eval.DEFAULT_FIXTURE_VAULT.resolve())

    def cached(vault, cases, *args, **kwargs):
        if str(Path(vault).resolve()) != fixture_root:
            return real(vault, cases, *args, **kwargs)
        key = (json.dumps(cases, sort_keys=True, ensure_ascii=False), json.dumps([args, kwargs], sort_keys=True, default=str))
        key = (fixture_root, key[0] + key[1])
        if key not in _FIXTURE_EXAM_CACHE:
            _FIXTURE_EXAM_CACHE[key] = real(vault, cases, *args, **kwargs)
        return copy.deepcopy(_FIXTURE_EXAM_CACHE[key])

    monkeypatch.setattr(retrieval_eval, "evaluate_vault_cases", cached)


def test_g18_owner_note_parser_stale_metrics_leak_and_history_compare(tmp_path, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)

    note_create(
        vault,
        "Projeler/Alpha/Karar1.md",
        "# Zıpkın Mekaniği\n\nSu altı çift halat gerginliği hesabı.",
        frontmatter={"title": "Zıpkın Mekaniği", "project": "Alpha", "type": "decision"},
    )
    note_create(
        vault,
        "Bilgi/Kavramlar/WalNot.md",
        "# SQLite WAL Kilitleme\n\nWAL kipi ve busy_timeout birlikte kullanılır.",
        frontmatter={"title": "SQLite WAL Kilitleme", "type": "learning", "scope": "shared"},
    )
    note_create(
        vault,
        "Bilgi/Sınav/Hafıza-Sınavı.md",
        (
            "# Hafıza Sınavı\n\n"
            "- [Alpha] zıpkın mekaniği çift halat gerginliği → [[Karar1]]\n"
            "- [genel] SQLite WAL busy_timeout kilitleme -> [[Bilgi/Kavramlar/WalNot]]\n"
            "- [Alpha] bu fonksiyonu düzelt lütfen → (sessiz)\n"
            "- [Alpha] kırık linkli soru → [[OlmayanNot]]\n"
            "- [Alpha] wikilinksiz satır → düz metin\n"
        ),
        allow_similar=True,
    )

    parsed = parse_owner_exam_note(vault)
    assert parsed["exists"] is True
    assert len(parsed["cases"]) == 3
    assert len(parsed["stale_cases"]) == 2
    assert parsed["cases"][0]["project"] == "Alpha"
    assert parsed["cases"][0]["expected"] == ["Projeler/Alpha/Karar1.md"]
    assert parsed["cases"][1]["project"] is None
    assert parsed["cases"][2]["silent"] is True

    # Hand-checked tiny metrics + history --save & --compare last via CLI
    capsys.readouterr()
    assert main(["--vault", str(vault), "eval-retrieval", "--set", "vault", "--save", "--json"]) == 0
    r1 = json.loads(capsys.readouterr().out)
    v1 = r1["sets"]["vault"]
    assert v1["context"]["active_query_cases"] == 2
    assert v1["context"]["silent_cases"] == 1
    assert v1["context"]["stale_cases_count"] == 2
    assert v1["context"]["hit_at_1"] == 1.0
    assert v1["context"]["scope_leaks"] == 0
    assert v1["hook"]["silence_precision"] == 1.0
    assert Path(r1["history_path"]).is_file()
    # History lives outside vault
    assert not Path(r1["history_path"]).resolve().is_relative_to(vault.resolve())

    assert main(["--vault", str(vault), "eval-retrieval", "--set", "vault", "--compare", "last", "--json"]) == 0
    r2 = json.loads(capsys.readouterr().out)
    assert r2["comparison"]["status"] == "OK"
    assert r2["comparison"]["deltas"]["vault"]["hook"]["hit_at_3"] == 0.0

    # Explicit scope leak detection check
    scope_map = {
        "Projeler/Beta/Secret.md": ("beta", False, True),
        "Bilgi/Kavramlar/WalNot.md": ("", True, False),
    }
    assert _is_scope_leak("Projeler/Beta/Secret.md", "alpha", {"beta"}, scope_map) is True
    assert _is_scope_leak("Bilgi/Kavramlar/WalNot.md", "alpha", {"beta"}, scope_map) is False


def test_g18_fixture_gate_and_contract_and_recall_probe(capsys):
    capsys.readouterr()
    assert main(["eval-retrieval", "--set", "fixture", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    failures = check_retrieval_gate(out)
    assert failures == [], f"G18 gate failed: {failures}"

    assert main(["contract", "--json"]) == 0
    contract = json.loads(capsys.readouterr().out)
    by_name = {c["name"]: c for c in contract["commands"]}
    assert "eval-retrieval" in by_name
    assert "--compare" in by_name["eval-retrieval"]["flags"]

    # recall-probe remains working on fixture_vault
    assert (
        main(
            [
                "--vault",
                "evals/retrieval/fixture_vault",
                "recall-probe",
                "--mode",
                "bootstrap",
            ]
        )
        == 0
    )
    probe_out = json.loads(capsys.readouterr().out)
    assert probe_out["mode"] == "bootstrap"


def test_no_answer_set_file_shape():
    path = retrieval_eval.DEFAULT_NO_ANSWER_CASES
    cases = json.loads(path.read_text(encoding="utf-8"))["cases"]
    assert len(cases) >= 60
    assert all(c["silent"] is True and c["category"] for c in cases)
    assert len({c["id"] for c in cases}) == len(cases)
    dev = sum(1 for c in cases if c["split"] == "dev")
    holdout = sum(1 for c in cases if c["split"] == "holdout")
    assert dev + holdout == len(cases) and abs(dev - holdout) <= 1
    assert {"gunluk_soru", "ajan_komutu", "konuya_yakin"} <= {c["category"] for c in cases}


def test_no_answer_set_reports_noise_and_leaves_other_sets_alone(capsys):
    capsys.readouterr()
    assert main(["eval-retrieval", "--set", "no_answer", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    na = out["sets"]["no_answer"]
    total = len(json.loads(retrieval_eval.DEFAULT_NO_ANSWER_CASES.read_text(encoding="utf-8"))["cases"])
    for door in ("hook", "context"):
        m = na[door]
        assert m["cases_total"] == total
        assert 0 <= m["noisy"] <= total
        assert m["noise_rate"] == round(m["noisy"] / total, 4)
        assert set(m["by_split"]) == {"dev", "holdout"}
        assert sum(s["cases_total"] for s in m["by_split"].values()) == total
    text = retrieval_eval.format_retrieval_eval_text(out)
    assert "noise=" in text and "[dev]" in text and "[holdout]" in text

    # existing sets keep their structure; no_answer does not leak into them
    assert main(["eval-retrieval", "--set", "both", "--json"]) == 0
    both = json.loads(capsys.readouterr().out)
    assert set(both["sets"]) == {"fixture", "hard"}
    assert set(both["sets"]["fixture"]) == {"vault", "context", "hook", "pack"}
    assert set(both["sets"]["hard"]) == {
        "vault", "gated", "context", "hook", "pack", "by_category", "by_split"
    }


def test_g26_hard_set_loads_per_category_and_gate_ignores_hard(tmp_path, capsys):
    # TUNING RULE (G28): Synonyms (G29), hook floors, and ranking parameters may ONLY be
    # tuned by inspecting 'dev'. The 'holdout' split is frozen and reported only.
    vault = tmp_path / "kasa"
    init_vault(vault)
    note_create(
        vault,
        "Bilgi/Sınav/Hafıza-Sınavı.md",
        "# Hafıza Sınavı\n- [genel] kasa testi → [[Bilgi/index]]\n",
        allow_similar=True,
    )

    hard_file = Path(__file__).resolve().parents[1] / "evals" / "retrieval" / "fixture_hard_cases.json"
    raw_hard = json.loads(hard_file.read_text(encoding="utf-8"))
    assert "holdout" in raw_hard.get("rule", "").lower()
    raw_cases = raw_hard["cases"]
    assert len(raw_cases) == 100
    for cat, expected_n in (
        ("paraphrase", 24),
        ("language_switch", 18),
        ("typo_ascii", 12),
        ("concept", 6),
        ("update", 10),
        ("temporal", 10),
        ("abstain", 10),
        ("multi_note", 10),
    ):
        cat_items = [c for c in raw_cases if c["category"] == cat]
        assert len(cat_items) == expected_n
        assert sum(1 for c in cat_items if c["split"] == "dev") == expected_n // 2
        assert sum(1 for c in cat_items if c["split"] == "holdout") == expected_n // 2

    capsys.readouterr()
    assert main(["eval-retrieval", "--set", "hard", "--json"]) == 0
    hard_out = json.loads(capsys.readouterr().out)
    hard = hard_out["sets"]["hard"]
    assert hard["gated"] is False
    assert hard["context"]["cases_total"] == 100
    by_cat = hard["by_category"]
    all_cats = {"concept", "language_switch", "paraphrase", "typo_ascii", "update", "temporal", "abstain", "multi_note"}
    assert set(by_cat.keys()) == all_cats
    assert by_cat["paraphrase"]["cases_total"] == 24
    assert by_cat["language_switch"]["cases_total"] == 18
    assert by_cat["typo_ascii"]["cases_total"] == 12
    assert by_cat["concept"]["cases_total"] == 6

    by_split = hard["by_split"]
    assert set(by_split.keys()) == {"dev", "holdout"}
    for sp in ("dev", "holdout"):
        # 30 old + 15 new active cases per split (abstain cases are silent and reported separately)
        assert by_split[sp]["cases_total"] == 45
        assert set(by_split[sp]["by_category"].keys()) == all_cats
        assert "hit_at_1" not in by_split[sp]["pack"]
        assert "expected_in_output" in by_split[sp]["pack"]

    # Text report displays per-category and dev/holdout split breakdown
    assert main(["eval-retrieval", "--set", "hard"]) == 0
    txt = capsys.readouterr().out
    assert "[hard] (not gated)" in txt
    assert "paraphrase" in txt
    assert "language_switch" in txt
    assert "typo_ascii" in txt
    assert "concept" in txt
    assert "[dev] (45)" in txt
    assert "[holdout] (45)" in txt
    assert "hook_silence=" in txt
    assert "all@3(" in txt

    # --set both runs fixture + hard (+ vault when provided), and gate ignores hard
    assert main(["--vault", str(vault), "eval-retrieval", "--set", "both", "--json"]) == 0
    both_out = json.loads(capsys.readouterr().out)
    assert set(both_out["sets"].keys()) == {"fixture", "hard", "vault"}
    assert check_retrieval_gate(both_out) == []

    # Without --vault, --set both still evaluates fixture + hard cleanly
    assert main(["eval-retrieval", "--set", "both", "--json"]) == 0
    both_no_vault = json.loads(capsys.readouterr().out)
    assert set(both_no_vault["sets"].keys()) == {"fixture", "hard"}
    assert check_retrieval_gate(both_no_vault) == []


def test_g27_exam_housekeeping_pack_shape_silence_note_baseline_and_help(capsys):
    import subprocess
    import sys

    capsys.readouterr()
    assert main(["eval-retrieval", "--set", "fixture", "--json"]) == 0
    fix_out = json.loads(capsys.readouterr().out)
    fix = fix_out["sets"]["fixture"]
    assert check_retrieval_gate(fix_out) == []

    # pack exposes only expected_in_output, scope_leaks, tokens_mean/p95, latency_median_ms/p95_ms
    pack = fix["pack"]
    for forbidden in ("hit_at_1", "hit_at_3", "mrr", "silence_precision"):
        assert forbidden not in pack
    for required in ("expected_in_output", "scope_leaks", "tokens_mean", "latency_median_ms"):
        assert required in pack

    # context keeps ranking + silence_precision AND explicit silence_note explanation
    ctx = fix["context"]
    assert ctx["hit_at_1"] == 1.0
    assert ctx["hit_at_3"] == 1.0
    assert "silence_precision" in ctx
    assert "silence_note" in ctx
    assert "only hook" in ctx["silence_note"].lower()

    # Text output displays cleaned pack line and context silence note
    assert main(["eval-retrieval", "--set", "fixture"]) == 0
    txt = capsys.readouterr().out
    assert "context is explicit search and is not gated on silence (only hook is)." in txt
    pack_line = next(ln for ln in txt.splitlines() if ln.strip().startswith("pack"))
    assert "hit@1" not in pack_line
    assert "in_out=" in pack_line

    # hard category breakdown omits ranking fields for pack too
    assert main(["eval-retrieval", "--set", "hard", "--json"]) == 0
    hard = json.loads(capsys.readouterr().out)["sets"]["hard"]
    for cdata in hard["by_category"].values():
        assert "hit_at_1" not in cdata["pack"]
        assert "hit_at_3" not in cdata["pack"]
        assert "mrr" not in cdata["pack"]
        assert "expected_in_output" in cdata["pack"]

    # baseline.json refreshed to 36 cases and clean pack keys
    baseline = json.loads(
        (Path(__file__).resolve().parents[1] / "evals" / "retrieval" / "baseline.json").read_text(encoding="utf-8")
    )
    assert baseline["cases_total"] == 36
    assert baseline["context"]["cases_total"] == 36
    assert "hit_at_1" not in baseline["pack"]
    assert "expected_in_output" in baseline["pack"]

    # eval-retrieval --help documents output shapes
    help_proc = subprocess.run(
        [sys.executable, "-m", "brain_eleven", "eval-retrieval", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    for token in ("context", "hook", "pack", "hard", "expected_in_output"):
        assert token in help_proc.stdout


def test_b1_new_categories_shape_and_fixture_untouched():
    root = Path(__file__).resolve().parents[1]
    raw = json.loads((root / "evals" / "retrieval" / "fixture_hard_cases.json").read_text(encoding="utf-8"))
    by_id = {c["id"]: c for c in raw["cases"]}
    for c in raw["cases"]:
        if c["category"] == "update":
            assert len(c["expected"]) == 1 and c["expected"][0].endswith("-Yeni.md")
            old = root / "evals" / "retrieval" / "fixture_vault" / c["expected"][0].replace("-Yeni.md", "-Eski.md")
            assert old.is_file()
            assert "validity: valid" in old.read_text(encoding="utf-8")
        if c["category"] == "temporal":
            assert len(c["today"]) == 10
        if c["category"] == "abstain":
            assert c["silent"] is True and c["expected"] == []
        if c["category"] == "multi_note":
            assert len(c["expected"]) == 2
    assert by_id["h01"]["category"] == "paraphrase"

    res = run_retrieval_eval(case_set="hard")
    by_cat = res["sets"]["hard"]["by_category"]
    assert by_cat["abstain"]["hook"]["silent_cases"] == 10
    assert 0.0 <= by_cat["abstain"]["hook"]["silence_precision"] <= 1.0
    assert "all_expected_at_3" in by_cat["multi_note"]["context"]
    assert by_cat["multi_note"]["context"]["cases_total"] == 10


def test_b1_standard_gate_runs_on_copies_without_touching_fixture(capsys):
    root = Path(__file__).resolve().parents[1]
    fixture = root / "evals" / "retrieval" / "fixture_vault"
    before = sorted((p.relative_to(fixture).as_posix(), p.stat().st_mtime_ns) for p in fixture.rglob("*") if p.is_file())

    raw = json.loads((root / "evals" / "retrieval" / "fixture_standard_cases.json").read_text(encoding="utf-8"))
    cases = raw["cases"]
    assert len(cases) == 20
    matching = [c for c in cases if c["expected_standard"]]
    assert len(matching) == 10
    assert {c["expected_standard"] for c in matching} == {"roblox-sahne", "video-kompozisyon", "3d-model"}
    assert sum(1 for c in cases if c["kind"] == "misleading") >= 4

    assert main(["eval-retrieval", "--set", "standard", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    std = out["sets"]["standard"]
    assert std["gated"] is False
    assert set(std["scenarios"].keys()) == {"empty", "full"}
    for scen in std["scenarios"].values():
        for door in ("session_start", "subagent_start", "user_prompt", "any"):
            m = scen[door]
            assert m["matching_cases"] == 10 and m["nonmatching_cases"] == 10
            assert 0 <= m["content_hits"] <= 10
            assert "std_tokens_mean" in m
        assert scen["session_start_chars_max"] <= scen["session_start_limit"]
        # B3: session start gives the card essence; ai-tv (4 cases, one standard) always gets it
        assert scen["session_start"]["content_hits"] >= 4
        assert scen["any"]["content_hits"] >= 7
        assert scen["user_prompt"]["false_injections"] <= 1, scen["user_prompt"]["false_injection_cases"]
    assert std["scenarios"]["full"]["session_start_chars_max"] > std["scenarios"]["empty"]["session_start_chars_max"]

    after = sorted((p.relative_to(fixture).as_posix(), p.stat().st_mtime_ns) for p in fixture.rglob("*") if p.is_file())
    assert before == after

    assert main(["eval-retrieval", "--set", "standard"]) == 0
    txt = capsys.readouterr().out
    assert "[standard] (not gated)" in txt
    assert "session_start" in txt


def test_uzun_not_set_shape_and_cli_text(monkeypatch, capsys):
    data = json.loads(retrieval_eval.DEFAULT_UZUN_NOT.read_text(encoding="utf-8"))
    notes = {n["path"]: n for n in data["notes"]}
    assert len(notes) >= 25 and len(data["cases"]) >= 40
    assert all(c["answer"] in notes[c["target"]]["body"] and c["split"] == notes[c["target"]]["split"] for c in data["cases"])

    # The holdout part is measured by hand once per change, so the tests run dev only.
    real = retrieval_eval.evaluate_uzun_not_cases
    monkeypatch.setattr(retrieval_eval, "evaluate_uzun_not_cases", lambda vault: real(vault, splits=("dev",)))
    assert main(["eval-retrieval", "--set", "uzun_not", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    dev = out["sets"]["uzun_not"]["by_split"]["dev"]
    # One question below the measured 7/22 and 14/22.
    assert dev["answer_in_hook"] >= 0.27 and dev["answer_in_excerpt"] >= 0.59
    assert dev["chars_max"] <= 3500
    assert "[dev] answer in hook=" in retrieval_eval.format_retrieval_eval_text(out)
