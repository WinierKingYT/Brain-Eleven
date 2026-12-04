"""Tests for G18: retrieval exam runner, owner-note parser, leak detector, history/compare, and gate."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.retrieval_eval import (
    _is_scope_leak,
    check_retrieval_gate,
    evaluate_vault_cases,
    parse_owner_exam_note,
    run_retrieval_eval,
)
from brain_eleven.vault import init_vault, note_create


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)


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
    assert len(raw_cases) == 60
    for cat, expected_n in (("paraphrase", 24), ("language_switch", 18), ("typo_ascii", 12), ("concept", 6)):
        cat_items = [c for c in raw_cases if c["category"] == cat]
        assert len(cat_items) == expected_n
        assert sum(1 for c in cat_items if c["split"] == "dev") == expected_n // 2
        assert sum(1 for c in cat_items if c["split"] == "holdout") == expected_n // 2

    capsys.readouterr()
    assert main(["eval-retrieval", "--set", "hard", "--json"]) == 0
    hard_out = json.loads(capsys.readouterr().out)
    hard = hard_out["sets"]["hard"]
    assert hard["gated"] is False
    assert hard["context"]["cases_total"] == 60
    by_cat = hard["by_category"]
    assert set(by_cat.keys()) == {"concept", "language_switch", "paraphrase", "typo_ascii"}
    assert by_cat["paraphrase"]["cases_total"] == 24
    assert by_cat["language_switch"]["cases_total"] == 18
    assert by_cat["typo_ascii"]["cases_total"] == 12
    assert by_cat["concept"]["cases_total"] == 6

    by_split = hard["by_split"]
    assert set(by_split.keys()) == {"dev", "holdout"}
    for sp in ("dev", "holdout"):
        assert by_split[sp]["cases_total"] == 30
        assert set(by_split[sp]["by_category"].keys()) == {"concept", "language_switch", "paraphrase", "typo_ascii"}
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
    assert "[dev] (30)" in txt
    assert "[holdout] (30)" in txt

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
