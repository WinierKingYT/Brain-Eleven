"""B27: a linked git worktree belongs to its main repository's project."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import pytest

from brain_eleven.projects.registry import ProjectRegistry
from brain_eleven.vault import init_vault, note_create
from brain_eleven.vault.hooks import _repo_name_hint, resolve_project_label
from brain_eleven.vault.paths import state_dir_for_vault

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git yok")


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "ev"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "ev"))


def _git(*args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


def _repo_with_worktrees(base: Path, name: str) -> tuple[Path, Path, Path]:
    repo = base / "kod" / name
    repo.mkdir(parents=True)
    _git("-C", str(repo), "init", "-q")
    (repo / "a.txt").write_text("a", encoding="utf-8")
    _git("-C", str(repo), "add", "a.txt")
    _git("-C", str(repo), "commit", "-q", "-m", "ilk")
    sibling = base / "kod" / f"{name}-ozellik"
    _git("-C", str(repo), "worktree", "add", "-q", str(sibling), "-b", "ozellik")
    inner = repo / ".claude" / "worktrees" / "duzeltme"
    _git("-C", str(repo), "worktree", "add", "-q", str(inner), "-b", "duzeltme")
    return repo, sibling, inner


def test_b27_sibling_and_inner_worktrees_find_the_vault_project(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    note_create(vault, "Projeler/oyun-motoru/Last-Session.md", "# Son Oturum\n\nMotor işi.\n", allow_similar=True)
    _repo, sibling, inner = _repo_with_worktrees(tmp_path, "oyun-motoru")
    assert resolve_project_label(vault, str(sibling)) == "oyun-motoru"
    assert resolve_project_label(vault, str(inner)) == "oyun-motoru"


def test_b27_registered_root_covers_its_sibling_worktree(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    repo, sibling, _inner = _repo_with_worktrees(tmp_path, "depo")
    reg = state_dir_for_vault(vault) / "project-registry.json"
    reg.parent.mkdir(parents=True, exist_ok=True)
    ProjectRegistry(reg).register(repo, project_label="Kayitli")
    assert resolve_project_label(vault, str(sibling)) == "Kayitli"


def test_b27_unknown_repo_worktrees_share_the_main_repo_card(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    repo, sibling, inner = _repo_with_worktrees(tmp_path, "yeni-depo")
    assert resolve_project_label(vault, str(sibling)) is None
    assert _repo_name_hint(Path(vault), str(repo)) == "yeni-depo"
    assert _repo_name_hint(Path(vault), str(sibling)) == "yeni-depo"
    assert _repo_name_hint(Path(vault), str(inner)) == "yeni-depo"


def test_b27_submodule_stays_its_own_repo(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    lib = tmp_path / "kaynak" / "kutuphane"
    lib.mkdir(parents=True)
    _git("-C", str(lib), "init", "-q")
    (lib / "l.txt").write_text("l", encoding="utf-8")
    _git("-C", str(lib), "add", "l.txt")
    _git("-C", str(lib), "commit", "-q", "-m", "l")
    app = tmp_path / "kod" / "uygulama"
    app.mkdir(parents=True)
    _git("-C", str(app), "init", "-q")
    _git("-C", str(app), "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib), "kutuphane")
    assert (app / "kutuphane" / ".git").is_file()
    assert _repo_name_hint(Path(vault), str(app / "kutuphane")) == "kutuphane"
    assert _repo_name_hint(Path(vault), str(app)) == "uygulama"
