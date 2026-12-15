"""B40: `kur.ps1 -Codex` installs both clients and ends with the short `doctor --ozet` reading.

A "dikkat gerekiyor" status (exit 1) is not an install failure there; only exit 2 stops the script.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from brain_eleven.__main__ import main

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


def _kur() -> str:
    return (ROOT / "kur.ps1").read_text(encoding="utf-8-sig")


def test_kur_has_codex_switch_installing_both_clients():
    text = _kur()
    assert re.search(r"\[switch\]\$Codex", text)
    assert "if ($Codex) { $kurArgs += @('--client', 'claude', '--client', 'codex') }" in text
    assert "Calistir python $kurArgs" in text


def test_kur_ends_with_summary_and_attention_is_not_a_failure():
    text = _kur()
    assert "Calistir python @('-m', 'brain_eleven', '--vault', $tamKasa, 'doctor')" not in text
    doctor_lines = [line for line in text.splitlines() if "doctor" in line and "brain_eleven" in line]
    assert doctor_lines == ["    & python -m brain_eleven --vault $tamKasa doctor --ozet"]
    assert "if ($LASTEXITCODE -ge 2) {" in text.split("doctor --ozet", 1)[1]


def test_install_both_clients_then_summary_names_codex_step(tmp_path, capsys):
    vault = tmp_path / "Kasa"
    home = tmp_path / "home"
    assert main(["--vault", str(vault), "init-vault"]) == 0
    capsys.readouterr()
    args = ["--vault", str(vault), "install", "--home", str(home), "--no-default", "--client", "claude", "--client", "codex"]
    assert main(args) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["clients"] == ["claude", "codex"]
    assert (home / ".claude" / "settings.json").is_file() and (home / ".codex" / "hooks.json").is_file()

    code = main(["--vault", str(vault), "doctor", "--home", str(home), "--ozet"])
    out = capsys.readouterr().out
    assert code in (0, 1)
    assert "Codex hook'ları" in out and "/hooks" in out
    assert not out.lstrip().startswith("{")
