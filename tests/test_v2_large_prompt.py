"""A pasted log must not switch the prompt hook off."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from brain_eleven.vault.init_vault import init_vault
from brain_eleven.vault.records import write_learning

LAUNCHER = Path(__file__).resolve().parents[1] / "brain_eleven" / "runtime" / "launcher.py"
ASK = "DataStore otomatik kayıt aralığı neydi"


@pytest.mark.parametrize("prompt", [ASK + "\n" + "x1 log satırı\n" * 20000, "x1 log satırı\n" * 20000 + ASK], ids=["ask-first", "ask-last"])
def test_large_prompt_still_gets_notes(tmp_path, monkeypatch, prompt):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    vault = tmp_path / "kasa"
    init_vault(vault)
    write_learning(vault, "Kayıt sistemi", "DataStore otomatik kayıt aralığı 60 saniye.")
    payload = {"session_id": "s1", "cwd": str(tmp_path), "prompt": prompt}
    done = subprocess.run(
        [sys.executable, str(LAUNCHER), "--vault", str(vault), "--event", "UserPromptSubmit"],
        input=json.dumps(payload).encode("utf-8"),
        capture_output=True,
        env=os.environ.copy(),
        timeout=60,
    )
    assert done.returncode == 0
    assert "60 saniye" in json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]
