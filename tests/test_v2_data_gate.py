"""B35: one line says whether there is enough real data to re-measure search on the owner's notes."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain_eleven.runtime.data_gate import data_sufficiency
from brain_eleven.runtime.weekly_report import format_weekly_report, weekly_report
from brain_eleven.vault import dispatch_hook, doctor, init_vault, note_create
from brain_eleven.vault.paths import state_dir_for_vault

_WORDS = ["kale", "zıpkın", "envanter", "kuyruk", "harita", "ateş", "buz", "rüzgar", "kum", "taş", "orman"]


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


def _files(root: Path) -> dict[str, bytes]:
    # rapor/doctor already synced the index before B35; that bookkeeping is not checked here.
    skip = ("index.sqlite", "last_full_sync.json")
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file() and not p.name.startswith(skip)}


def _fill(vault: Path, notes: int, questions: int) -> None:
    for i in range(notes):
        a, b = _WORDS[i % len(_WORDS)], _WORDS[(i * 7 + 3) % len(_WORDS)]
        note_create(
            vault,
            f"Bilgi/Kavramlar/Not{i:03d}.md",
            f"# Konu {i} {a} {b}\n\n{a} ile {b} arasındaki ayrıntı numarası {i}.",
            frontmatter={"title": f"Konu {i} {a} {b}", "type": "learning", "scope": "shared"},
            allow_similar=True,
        )
    lines = [f"- [genel] konu {i} için {_WORDS[i % len(_WORDS)]} ayrıntısı nedir → [[Not{i:03d}]]" for i in range(questions)]
    note_create(vault, "Bilgi/Sınav/Hafıza-Sınavı.md", "# Hafıza Sınavı\n\n" + "\n".join(lines) + "\n", allow_similar=True)


def test_b35_fresh_vault_counts_no_starter_notes(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    gate = data_sufficiency(vault)
    assert gate["real_notes"] == 0 and gate["real_questions"] == 0 and gate["usage_days"] == 0
    assert gate["ready"] is False and gate["missing"] == ["not", "soru"]
    assert gate["line"] == "Gerçek not 0/50, gerçek soru 0/20, kullanım günü 0 → henüz yetersiz (eksik: not, soru)."


def test_b35_below_threshold_names_what_is_missing(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    _fill(vault, notes=55, questions=5)
    gate = data_sufficiency(vault)
    assert gate["real_notes"] == 56  # 55 notes + the exam note
    assert gate["real_questions"] == 5
    assert gate["missing"] == ["soru"] and gate["ready"] is False


def test_b35_enough_data_says_ready_in_rapor_and_doctor(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    _fill(vault, notes=55, questions=22)
    dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s1", "cwd": str(tmp_path)})
    before_vault, before_state = _files(vault), _files(state_dir_for_vault(vault))
    data = weekly_report(vault)
    assert data["data_sufficiency"]["ready"] is True
    assert data["data_sufficiency"]["usage_days"] == 1
    text = format_weekly_report(data)
    assert "## Ölçüm verisi" in text
    assert "- Gerçek not 56/50, gerçek soru 22/20, kullanım günü 1 → yeterli" in text
    assert doctor(vault)["data_sufficiency"]["ready"] is True
    assert _files(vault) == before_vault
    assert _files(state_dir_for_vault(vault)) == before_state
