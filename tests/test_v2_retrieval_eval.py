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
    vault = tmp_path / "kasa"
    init_vault(vault)
    note_create(
        vault,
        "Bilgi/Sınav/Hafıza-Sınavı.md",
        "# Hafıza Sınavı\n- [genel] kasa testi → [[Bilgi/index]]\n",
        allow_similar=True,
    )

    capsys.readouterr()
    assert main(["eval-retrieval", "--set", "hard", "--json"]) == 0
    hard_out = json.loads(capsys.readouterr().out)
    hard = hard_out["sets"]["hard"]
    assert hard["gated"] is False
    assert hard["context"]["cases_total"] == 20
    by_cat = hard["by_category"]
    assert set(by_cat.keys()) == {"language_switch", "paraphrase", "typo_ascii"}
    assert by_cat["paraphrase"]["cases_total"] == 8
    assert by_cat["language_switch"]["cases_total"] == 6
    assert by_cat["typo_ascii"]["cases_total"] == 6

    # Text report displays per-category breakdown
    assert main(["eval-retrieval", "--set", "hard"]) == 0
    txt = capsys.readouterr().out
    assert "[hard] (not gated)" in txt
    assert "paraphrase" in txt
    assert "language_switch" in txt
    assert "typo_ascii" in txt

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
