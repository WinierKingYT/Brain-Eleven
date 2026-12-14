"""B23: an unrecognized git repository gets its own handoff card instead of the shared global one."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from brain_eleven.vault import init_vault, note_create, note_edit, note_read
from brain_eleven.vault.hooks import (
    handle_pre_compact,
    handle_session_start,
    handle_stop_or_end,
    resolve_project_label,
)


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.setenv("HOME", str(tmp_path / "ev"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "ev"))


def _repo(tmp_path: Path, name: str) -> Path:
    root = tmp_path / "kod" / name
    (root / ".git").mkdir(parents=True)
    (root / "src").mkdir()
    return root


def _global_card(vault: Path, line: str) -> None:
    cur = note_read(vault, "Companion/Last-Session.md")
    note_edit(vault, "Companion/Last-Session.md", expected_hash=cur["sha256"], append=f"## 2026-12-14\n\n{line}")


def _ctx(out: dict) -> str:
    return json.dumps(out, ensure_ascii=False)


def _start(vault: Path, cwd: Path | str, sid: str = "s") -> str:
    return _ctx(handle_session_start(vault, {"session_id": sid, "cwd": str(cwd), "source": "startup"}))


def test_global_card_does_not_leak_into_another_repo(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    _global_card(vault, "A deposunda ödeme ekranı yarım kaldı.")
    repo_b = _repo(tmp_path, "depo-b")
    assert "ödeme ekranı yarım kaldı" not in _start(vault, repo_b / "src", "b1")
    # A plain folder outside any repository keeps the shared card as before.
    plain = tmp_path / "kod" / "notlar"
    plain.mkdir(parents=True)
    assert "ödeme ekranı yarım kaldı" in _start(vault, plain, "p1")


def test_precompact_card_stays_with_its_repo(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    repo_a, repo_b = _repo(tmp_path, "depo-a"), _repo(tmp_path, "depo-b")
    out = handle_pre_compact(vault, {"cwd": str(repo_a), "last_prompt": "giriş ekranındaki hatayı düzelt"})
    assert "Projeler/depo-a/Last-Session.md" in out["systemMessage"]
    assert "giriş ekranındaki hatayı düzelt" in _start(vault, repo_a, "a1")
    assert "giriş ekranındaki hatayı düzelt" not in _start(vault, repo_b, "b1")


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_stop_points_to_repo_card_and_project_appears(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    repo = tmp_path / "kod" / "Kingdom-dle"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "yeni.lua").write_text("print(1)\n", encoding="utf-8")

    handle_session_start(vault, {"session_id": "k1", "cwd": str(repo), "source": "startup"})
    out = handle_stop_or_end(vault, "Stop", {"session_id": "k1", "cwd": str(repo)})
    assert "Projeler/Kingdom-dle/Last-Session.md" in _ctx(out)

    # Once the agent writes that card, the folder exists and the project is recognized (B22).
    note_create(vault, "Projeler/Kingdom-dle/Last-Session.md", "# Son Oturum\n\nKale yükseltme dengesi sırada.\n", allow_similar=True)
    assert resolve_project_label(vault, str(repo / "src")) == "Kingdom-dle"
    text = _start(vault, repo / "src", "k2")
    assert "Son Oturum Devir Kartı (Kingdom-dle)" in text
    assert "Kale yükseltme dengesi sırada" in text


def test_vault_itself_is_never_a_repo_project(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    (vault / ".git").mkdir()
    _global_card(vault, "Kasa düzeni gözden geçirildi.")
    out = handle_pre_compact(vault, {"cwd": str(vault / "Bilgi"), "last_prompt": "x"})
    assert "Companion/Last-Session.md" in out["systemMessage"]
    assert "Kasa düzeni gözden geçirildi" in _start(vault, vault, "v1")


def test_recognized_project_unchanged(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    (vault / "Projeler" / "ai-tv").mkdir(parents=True)
    note_create(vault, "Projeler/ai-tv/Last-Session.md", "# Son\n\nAltyazı senkronu sırada.\n", allow_similar=True)
    repo = _repo(tmp_path, "ai-tv")
    text = _start(vault, repo, "t1")
    assert "Son Oturum Devir Kartı (ai-tv)" in text
    assert "Altyazı senkronu sırada" in text
