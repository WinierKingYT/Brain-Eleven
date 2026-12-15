"""B39: `doctor --ozet` gives the owner a short Turkish reading with the next steps; the JSON is unchanged."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from brain_eleven.vault import doctor, init_vault
from brain_eleven.vault.doctor import format_doctor_summary

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


def _base(**over):
    res = {
        "status": "READY",
        "version": "9.9.9",
        "vault": {"path": "C:/Kasa Klasörü", "valid": True, "missing_dirs": []},
        "index": {"ok": True, "notes_total": 42},
        "clients": {"claude": {"configured": True}},
        "skills": {"installed": ["a", "b"], "missing": []},
        "last_hook": {"status": "OK"},
        "embeddings": {"enabled": False, "mode": "off"},
        "advice": [],
        "data_sufficiency": {"line": "Gerçek not 3/50 → henüz yetersiz."},
    }
    res.update(over)
    return res


def test_ready_summary_says_nothing_to_do():
    text = format_doctor_summary(_base())
    assert text.splitlines()[0] == "Brain-Eleven 9.9.9: hazır."
    assert "Kasa: C:/Kasa Klasörü (42 not)" in text
    assert "Beceriler: 2/2" in text
    assert "Ölçüm verisi: Gerçek not 3/50" in text
    assert text.rstrip().endswith("Yapılacak bir şey yok.")


def test_owner_steps_come_with_commands_and_upkeep_is_only_counted():
    res = _base(
        status="ATTENTION",
        clients={"claude": {"configured": False}, "codex": {"configured": True, "last_seen": None}},
        skills={"installed": ["a"], "missing": ["b"]},
        last_hook={"status": "ERROR", "error": "ValueError"},
        embeddings={"enabled": True, "mode": "auto", "model": "bge-m3", "auto": {"active": False, "reason": "model_missing"}},
        advice=[
            "Claude hooks are not configured; run `python -m brain_eleven --vault \"x\" install`.",
            "Missing skill(s): b; run `install`.",
            "3 unresolved [[wikilink]](s) detected; update or repair target notes.",
            "Kart özü uzun, kısalt: Bilgi/Standartlar/x/Kart.md",
        ],
    )
    text = format_doctor_summary(res)
    assert "dikkat gerekiyor" in text.splitlines()[0]
    steps = [ln for ln in text.splitlines() if ln[:2] in ("1.", "2.", "3.", "4.", "5.")]
    assert steps[0] == '1. Kurulumu çalıştır: python -m brain_eleven --vault "C:/Kasa Klasörü" install'
    assert len([s for s in steps if "install" in s]) == 1
    assert any("/hooks" in s for s in steps)
    assert any("Son hook hata verdi" in s for s in steps)
    assert any(s.endswith("ollama pull bge-m3") for s in steps)
    assert "Vektör arama: model bekliyor" in text
    assert "Bakım önerisi: 2 " in text


def test_cli_ozet_prints_text_and_keeps_exit_code(tmp_path):
    vault = tmp_path / "vault"
    init_vault(vault)
    home = tmp_path / "home"
    home.mkdir()
    env = {**__import__("os").environ, "BRAIN_ELEVEN_STATE_DIR": str(tmp_path / "state")}
    out = subprocess.run(
        [sys.executable, "-m", "brain_eleven", "--vault", str(vault), "doctor", "--home", str(home), "--ozet"],
        cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8",
    )
    assert out.returncode == 1
    assert out.stdout.startswith("Brain-Eleven ")
    assert "Kurulumu çalıştır:" in out.stdout
    js = subprocess.run(
        [sys.executable, "-m", "brain_eleven", "--vault", str(vault), "doctor", "--home", str(home)],
        cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8",
    )
    assert js.returncode == 1 and json.loads(js.stdout)["status"] == "ATTENTION"
    assert format_doctor_summary(doctor(vault, home=home)).splitlines()[0] == out.stdout.splitlines()[0]
