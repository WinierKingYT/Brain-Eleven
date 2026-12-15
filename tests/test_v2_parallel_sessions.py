"""B34: parallel sessions in one project each keep their own fallback card."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from brain_eleven.vault import dispatch_hook, init_vault
from brain_eleven.vault.paths import state_dir_for_vault

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git yok")


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "ev"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "ev"))


def _git(*args: str) -> None:
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], check=True, capture_output=True)


def _setup(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A vault and an unregistered repo with a sibling worktree (both map to one project, B23/B27)."""
    vault = tmp_path / "kasa"
    init_vault(vault)
    repo = tmp_path / "kod" / "oyun"
    repo.mkdir(parents=True)
    _git("-C", str(repo), "init", "-q")
    (repo / "a.txt").write_text("a", encoding="utf-8")
    _git("-C", str(repo), "add", "a.txt")
    _git("-C", str(repo), "commit", "-q", "-m", "ilk")
    sibling = tmp_path / "kod" / "oyun-envanter"
    _git("-C", str(repo), "worktree", "add", "-q", str(sibling), "-b", "envanter")
    return vault, repo, sibling


def _transcript(path: Path, requests: list[str], files: list[str]) -> Path:
    rows = [{"type": "user", "message": {"role": "user", "content": req}} for req in requests]
    for fp in files:
        rows.append({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "name": "Edit", "input": {"file_path": f"/repo/{fp}", "old_string": "a", "new_string": "b"}},
        ]}})
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


def _start(vault: Path, cwd: Path, sid: str, source: str = "startup") -> str:
    out = dispatch_hook(vault, "claude", "SessionStart", {"session_id": sid, "cwd": str(cwd), "source": source})
    return out.get("hookSpecificOutput", {}).get("additionalContext", "")


def _stop(vault: Path, cwd: Path, sid: str, t: Path) -> None:
    dispatch_hook(vault, "claude", "Stop", {"session_id": sid, "cwd": str(cwd), "hook_event_name": "Stop",
                                             "stop_hook_active": False, "transcript_path": str(t)})


def test_b34_new_session_sees_both_parallel_sessions(tmp_path):
    vault, repo, sibling = _setup(tmp_path)
    _start(vault, repo, "a")
    _start(vault, sibling, "b")
    _stop(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Savaş sistemini yeniden yaz"], ["savas.py"]))
    _stop(vault, sibling, "b", _transcript(tmp_path / "b.jsonl", ["Envanter ekranını bitir"], ["envanter.py"]))
    ctx = _start(vault, repo, "c")
    assert "**Son istek:** Envanter ekranını bitir" in ctx
    assert "Paralel Oturumlar" in ctx
    line = next(ln for ln in ctx.splitlines() if "Savaş sistemini yeniden yaz" in ln)
    assert "**oyun**" in line and "savas.py" in line


def test_b34_resumed_session_gets_its_own_card(tmp_path):
    vault, repo, sibling = _setup(tmp_path)
    _start(vault, repo, "a")
    _start(vault, sibling, "b")
    _stop(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Savaş sistemini yeniden yaz"], []))
    _stop(vault, sibling, "b", _transcript(tmp_path / "b.jsonl", ["Envanter ekranını bitir"], []))
    ctx = _start(vault, repo, "a", source="resume")
    assert "**Son istek:** Savaş sistemini yeniden yaz" in ctx
    line = next(ln for ln in ctx.splitlines() if "Envanter ekranını bitir" in ln)
    assert "**oyun-envanter**" in line


def test_b34_precompact_summary_survives_another_sessions_stop(tmp_path):
    vault, repo, sibling = _setup(tmp_path)
    _start(vault, repo, "a")
    _start(vault, sibling, "b")
    dispatch_hook(vault, "claude", "PreCompact", {"session_id": "a", "cwd": str(repo), "compact_summary": "Hasar formülü konuşuldu"})
    _stop(vault, sibling, "b", _transcript(tmp_path / "b.jsonl", ["Envanter ekranını bitir"], []))
    _stop(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Savaş sistemini yeniden yaz"], []))
    ctx = _start(vault, repo, "c")
    assert "Hasar formülü konuşuldu" in ctx
    assert "**Son istek:** Savaş sistemini yeniden yaz" in ctx


def test_b34_sequential_sessions_output_is_unchanged(tmp_path):
    vault, repo, _sibling = _setup(tmp_path)
    _start(vault, repo, "a")
    _stop(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Savaş sistemini yeniden yaz"], []))
    _start(vault, repo, "b")
    _stop(vault, repo, "b", _transcript(tmp_path / "b.jsonl", ["Envanter ekranını bitir"], []))
    ctx = _start(vault, repo, "c")
    assert "Paralel Oturumlar" not in ctx
    assert "Savaş sistemini" not in ctx
    cards = state_dir_for_vault(vault) / "fallback-cards"
    for d in cards.glob("*.sessions"):
        shutil.rmtree(d)
    assert _start(vault, repo, "d") == ctx


def test_b34_session_cards_are_capped(tmp_path):
    vault, repo, _sibling = _setup(tmp_path)
    for i in range(12):
        _start(vault, repo, f"s{i}")
        _stop(vault, repo, f"s{i}", _transcript(tmp_path / f"t{i}.jsonl", [f"İş numarası {i} bitir"], []))
    cards = state_dir_for_vault(vault) / "fallback-cards"
    files = [p for d in cards.glob("*.sessions") for p in d.glob("*.json")]
    assert 0 < len(files) <= 8
    ctx = _start(vault, repo, "son")
    assert ctx.count("İş numarası") == 1
