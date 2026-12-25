"""B22: a session's project is found from a subfolder and despite separator differences in the name."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain_eleven.vault import init_vault, note_create
from brain_eleven.vault.hooks import _repo_name_hint, handle_session_start, resolve_project_label
from brain_eleven.vault.paths import state_dir_for_vault


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.setenv("HOME", str(tmp_path / "ev"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "ev"))


def _vault(tmp_path: Path, *projects: str) -> Path:
    vault = tmp_path / "kasa"
    init_vault(vault)
    for name in projects:
        (vault / "Projeler" / name).mkdir(parents=True, exist_ok=True)
    return vault


def test_exact_match_unchanged(tmp_path):
    vault = _vault(tmp_path, "ai-tv", "roblox-ui")
    assert resolve_project_label(vault, str(tmp_path / "kod" / "ai-tv")) == "ai-tv"
    assert resolve_project_label(vault, str(tmp_path / "kod" / "AI-TV")) == "ai-tv"
    assert resolve_project_label(vault, str(tmp_path / "kod" / "baska")) is None
    assert resolve_project_label(vault, None) is None


def test_subfolder_finds_nearest_project(tmp_path):
    vault = _vault(tmp_path, "ai-tv", "roblox-ui")
    assert resolve_project_label(vault, str(tmp_path / "kod" / "ai-tv" / "src" / "sahne")) == "ai-tv"
    # Nearest wins: a project folder inside another project's tree.
    assert resolve_project_label(vault, str(tmp_path / "kod" / "ai-tv" / "roblox-ui" / "src")) == "roblox-ui"


def test_separator_differences_match(tmp_path):
    vault = _vault(tmp_path, "11 Orchestration", "Brain Eleven", "ASLS-Sistemi")
    assert resolve_project_label(vault, str(tmp_path / "kod" / "11-orchestration")) == "11 Orchestration"
    assert resolve_project_label(vault, str(tmp_path / "kod" / "Brain_Eleven" / "tests")) == "Brain Eleven"
    assert resolve_project_label(vault, str(tmp_path / "kod" / "asls.sistemi")) == "ASLS-Sistemi"
    assert resolve_project_label(vault, str(tmp_path / "kod" / "11orchestrationx")) is None


def test_exact_beats_loose_and_ambiguous_is_skipped(tmp_path):
    vault = _vault(tmp_path, "ai-tv", "ai tv", "oyun")
    # Exact match picks the right one even though both fold to the same loose key.
    assert resolve_project_label(vault, str(tmp_path / "kod" / "ai tv")) == "ai tv"
    # Only a loose match, and it is ambiguous: this level is skipped and the parent decides.
    assert resolve_project_label(vault, str(tmp_path / "kod" / "oyun" / "ai_tv")) == "oyun"
    assert resolve_project_label(vault, str(tmp_path / "kod" / "ai_tv")) is None


def test_walk_stops_at_home_folder(tmp_path):
    home = tmp_path / "ev"
    vault = _vault(tmp_path, "ev", "kod")
    # The home folder itself (and anything above it) is never a project, even if a vault folder shares its name.
    assert resolve_project_label(vault, str(home)) is None
    assert resolve_project_label(vault, str(home / "belgeler" / "notlar")) is None
    # Outside home the walk works as usual.
    assert resolve_project_label(vault, str(tmp_path / "kod" / "a" / "b")) == "kod"


def test_walk_is_bounded(tmp_path):
    vault = _vault(tmp_path, "ai-tv")
    deep = tmp_path / "kod" / "ai-tv" / "a" / "b" / "c" / "d" / "e" / "f" / "g"
    assert resolve_project_label(vault, str(deep)) is None
    assert resolve_project_label(vault, str(deep.parent)) == "ai-tv"


def test_registry_still_wins(tmp_path):
    vault = _vault(tmp_path, "ai-tv")
    repo = tmp_path / "kod" / "ai-tv"
    repo.mkdir(parents=True)
    reg = state_dir_for_vault(vault) / "project-registry.json"
    reg.parent.mkdir(parents=True, exist_ok=True)
    from brain_eleven.projects.registry import ProjectRegistry

    ProjectRegistry(reg).register(repo, project_label="Kayitli")
    assert resolve_project_label(vault, str(repo / "src")) == "Kayitli"


def test_session_start_from_subfolder_brings_handoff_card(tmp_path):
    vault = _vault(tmp_path, "ai-tv")
    note_create(vault, "Projeler/ai-tv/Last-Session.md", "# Son Oturum\n\nKamera geçişi yarım kaldı.\n", allow_similar=True)
    out = handle_session_start(
        vault,
        {"session_id": "s1", "cwd": str(tmp_path / "kod" / "ai-tv" / "src"), "source": "startup"},
    )
    text = json.dumps(out, ensure_ascii=False)
    assert "Kamera geçişi yarım kaldı" in text


def test_a_namesake_of_an_enrolled_folder_is_another_project(tmp_path):
    from brain_eleven.projects.registry import ProjectRegistry

    vault = _vault(tmp_path, "site")
    ours = tmp_path / "musteriA" / "site"
    theirs = tmp_path / "musteriB" / "site"
    ours.mkdir(parents=True)
    (ours / "a.txt").write_text("a", encoding="utf-8")
    (theirs / ".git").mkdir(parents=True)
    registry = ProjectRegistry(state_dir_for_vault(vault) / "project-registry.json")
    entry = registry.register(ours, project_label="site")
    assert resolve_project_label(vault, str(ours / "src")) == "site"
    assert resolve_project_label(vault, str(theirs / "src")) is None
    note_create(vault, "Projeler/site/Last-Session.md", "# Son Oturum\n\nA müşterisinin işi.\n", allow_similar=True)
    out = handle_session_start(vault, {"session_id": "s", "cwd": str(theirs), "source": "startup"})
    assert "A müşterisinin işi" not in json.dumps(out, ensure_ascii=False)
    assert _repo_name_hint(vault, str(theirs / "src")) == "musteriB-site"

    # The enrolled folder is inside this one (site/site), or it moved away: the name still finds the project.
    inner = theirs / "site"
    inner.mkdir()
    registry.relocate(entry["project_id"], inner)
    assert resolve_project_label(vault, str(theirs)) == "site"
    registry.relocate(entry["project_id"], tmp_path / "artik-yok" / "site")
    assert resolve_project_label(vault, str(theirs)) == "site"


@pytest.mark.parametrize("why", ["same_origin", "not_on_this_disk", "left_empty", "same_folder"])
def test_a_namesake_that_is_the_same_project_keeps_its_name(tmp_path, monkeypatch, why):
    from brain_eleven.projects.registry import ProjectRegistry

    vault = _vault(tmp_path, "site")
    ours = tmp_path / "is" / "site"
    second = tmp_path / "yedek" / "site"
    for folder, url in ((ours, "https://ornek.test/a/site.git"), (second, "https://ornek.test/a/site")):
        (folder / ".git").mkdir(parents=True)
        if why == "same_origin":
            (folder / ".git" / "config").write_text(f'[core]\n\tbare = false\n[remote "origin"]\n\turl = {url}\n', encoding="utf-8")
    ProjectRegistry(state_dir_for_vault(vault) / "project-registry.json").register(ours, project_label="site")
    if why == "not_on_this_disk":
        second = tmp_path / "mnt" / "c" / "site"
    elif why == "left_empty":
        (ours / ".git").rmdir()
    elif why == "same_folder":
        monkeypatch.setattr("os.path.samefile", lambda a, b: True)  # \\\\localhost\\C$\\... and C:\\...
    assert resolve_project_label(vault, str(second / "src")) == "site"
