"""B48-B49: `project tasi` keeps an enrollment when its folder moves; `doctor` names enrolled folders that are gone."""

from __future__ import annotations

import json

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import init_vault
from brain_eleven.vault.doctor import doctor, format_doctor_summary
from brain_eleven.vault.hooks import resolve_project_label


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


@pytest.fixture
def env(tmp_path, capsys):
    vault = tmp_path / "Kasa"
    init_vault(vault)
    repo = tmp_path / "kod" / "eski-yer"
    (repo / "src").mkdir(parents=True)
    assert main(["--vault", str(vault), "project", "add", str(repo), "--label", "Oyun", "--client-project"]) == 0
    capsys.readouterr()
    return vault, repo


def _run(capsys, *args):
    code = main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_b48_tasi_moves_the_enrollment_and_keeps_its_settings(env, tmp_path, capsys):
    vault, repo = env
    new = tmp_path / "yeni" / "yer"
    repo.rename(tmp_path / "gecici")
    new.parent.mkdir(parents=True)
    (tmp_path / "gecici").rename(new)
    # Before the move is recorded, the moved folder is no longer this project.
    assert resolve_project_label(vault, str(new / "src")) != "Oyun"

    code, out, _ = _run(capsys, "--vault", str(vault), "project", "tasi", str(repo), str(new))
    assert code == 0
    data = json.loads(out)
    assert data["status"] == "MOVED"
    assert data["project_label"] == "Oyun"
    assert data["client_project"] is True
    assert data["project_status"] == "active"
    assert data["previous_root"] != data["root"]
    assert resolve_project_label(vault, str(new / "src")) == "Oyun"

    code, out, _ = _run(capsys, "--vault", str(vault), "project", "liste")
    rows = json.loads(out)["projects"]
    assert len(rows) == 1 and rows[0]["root_exists"] is True


def test_b48_tasi_refuses_bad_input_and_changes_nothing(env, tmp_path, capsys):
    vault, repo = env
    other = tmp_path / "kod" / "baska"
    other.mkdir(parents=True)
    assert main(["--vault", str(vault), "project", "add", str(other)]) == 0
    capsys.readouterr()
    reg = vault.parent / "state"
    before = sorted((p.name, p.read_bytes()) for p in reg.rglob("project-registry.json"))

    cases = [
        ("project", "tasi", str(repo)),  # no new folder
        ("project", "tasi", str(repo), str(tmp_path / "yok")),  # new folder does not exist
        ("project", "tasi", str(tmp_path / "hic-kayitli-degil"), str(other)),  # old folder not enrolled
        ("project", "tasi", str(repo), str(other)),  # new folder belongs to another enrollment
        ("project", "arsivle", str(repo), str(other)),  # arsivle takes one folder
        ("project", "add", str(repo), str(other)),  # add takes one folder
    ]
    for case in cases:
        code, out, _ = _run(capsys, "--vault", str(vault), *case)
        assert code == 2, case
    after = sorted((p.name, p.read_bytes()) for p in reg.rglob("project-registry.json"))
    assert after == before


def test_b49_doctor_names_a_gone_folder_and_the_commands(env, tmp_path, capsys):
    vault, repo = env
    result = doctor(vault, home=tmp_path / "home")
    assert result["project_roots_missing"] == []

    repo.rename(tmp_path / "kod" / "tasindi")
    result = doctor(vault, home=tmp_path / "home")
    missing = result["project_roots_missing"]
    assert [m["project_label"] for m in missing] == ["Oyun"]
    assert any("Proje klasörü bulunamadı: Oyun" in a for a in result["advice"])

    text = format_doctor_summary(result)
    assert "Oyun klasörü yerinde yok" in text
    assert "project tasi" in text and "project arsivle" in text
    # The step is the owner's; it is not also counted as upkeep.
    assert "Bakım önerisi" not in text or "Proje klasörü bulunamadı" not in text

    # Archiving a gone folder clears the warning.
    root = missing[0]["root"]
    assert main(["--vault", str(vault), "project", "arsivle", root]) == 0
    capsys.readouterr()
    assert doctor(vault, home=tmp_path / "home")["project_roots_missing"] == []


def test_b48_contract_lists_tasi(capsys):
    assert main(["contract", "--json"]) == 0
    cmd = {c["name"]: c for c in json.loads(capsys.readouterr().out)["commands"]}["project"]
    assert "tasi" in cmd["actions"]
    assert "[<new-root>]" in cmd["args"]
