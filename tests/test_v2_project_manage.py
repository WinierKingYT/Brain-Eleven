"""B45-B47: `project liste`, `project arsivle` / `geri-al`, and `doctor --ozet` naming enrolled projects.

An archived enrollment no longer maps its folder in hooks (folder-name matching still applies);
`project add` on an archived folder brings it back.
"""

from __future__ import annotations

import json

import pytest

from brain_eleven.__main__ import format_project_list, main
from brain_eleven.vault import init_vault
from brain_eleven.vault.doctor import format_doctor_summary
from brain_eleven.vault.hooks import resolve_project_label


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


@pytest.fixture
def env(tmp_path, capsys):
    vault = tmp_path / "Kasa"
    init_vault(vault)
    repo = tmp_path / "kod" / "eski-ad"
    (repo / "src").mkdir(parents=True)
    other = tmp_path / "kod" / "ikinci"
    other.mkdir(parents=True)
    assert main(["--vault", str(vault), "project", "add", str(repo), "--label", "Oyun"]) == 0
    assert main(["--vault", str(vault), "project", "add", str(other), "--client-project"]) == 0
    capsys.readouterr()
    return vault, repo, other


def _run(capsys, *args):
    code = main(list(args))
    return code, capsys.readouterr().out


def test_liste_json_and_text(env, capsys):
    vault, repo, other = env
    code, out = _run(capsys, "--vault", str(vault), "project", "liste")
    data = json.loads(out)
    assert code == 0 and data["count"] == 2
    assert [p["project_label"] for p in data["projects"]] == ["ikinci", "Oyun"]
    assert all(p["root_exists"] and p["status"] == "active" for p in data["projects"])
    assert data["projects"][0]["client_project"] is True
    code, text = _run(capsys, "--vault", str(vault), "project", "liste", "--ozet")
    assert code == 0 and text.startswith("Kayıtlı proje: 2\n")
    assert "- ikinci: " in text and "(müşteri)" in text and "- Oyun: " in text


def test_liste_on_vault_without_registry(tmp_path, capsys):
    vault = tmp_path / "Bos"
    init_vault(vault)
    code, out = _run(capsys, "--vault", str(vault), "project", "liste")
    assert code == 0 and json.loads(out)["count"] == 0
    assert format_project_list({"projects": []}).startswith("Kayıtlı proje yok.")


def test_archive_stops_mapping_and_restore_or_add_brings_it_back(env, capsys):
    vault, repo, _ = env
    sub = str(repo / "src")
    assert resolve_project_label(vault, sub) == "Oyun"

    code, out = _run(capsys, "--vault", str(vault), "project", "arsivle", str(repo))
    res = json.loads(out)
    assert code == 0 and res["status"] == "ARCHIVED" and res["project_status"] == "archived"
    assert resolve_project_label(vault, sub) != "Oyun"
    code, text = _run(capsys, "--vault", str(vault), "project", "liste", "--ozet")
    assert "- Oyun: " in text and "arşivli" in text

    code, out = _run(capsys, "--vault", str(vault), "project", "geri-al", str(repo))
    res = json.loads(out)
    assert code == 0 and res["status"] == "RESTORED" and res["proactive_capture"] is True
    assert resolve_project_label(vault, sub) == "Oyun"

    _run(capsys, "--vault", str(vault), "project", "arsivle", str(repo))
    code, out = _run(capsys, "--vault", str(vault), "project", "add", str(repo))
    res = json.loads(out)
    assert res["status"] == "ALREADY_ENROLLED" and res["project_status"] == "active" and res["proactive_capture"] is True
    assert resolve_project_label(vault, sub) == "Oyun"


def test_archive_errors(env, tmp_path, capsys):
    vault, _, _ = env
    code, out = _run(capsys, "--vault", str(vault), "project", "arsivle")
    assert code == 2 and "needs the project folder" in out
    code, out = _run(capsys, "--vault", str(vault), "project", "arsivle", str(tmp_path / "yok"))
    assert code == 2 and "not enrolled" in out
    code, out = _run(capsys, "--vault", str(vault), "project", "add")
    assert code == 2 and "needs the project folder" in out


def test_doctor_summary_names_active_projects(env, capsys):
    vault, repo, _ = env
    _run(capsys, "--vault", str(vault), "project", "arsivle", str(repo))
    _, out = _run(capsys, "--vault", str(vault), "doctor")
    result = json.loads(out)
    assert result["projects_enrolled"] == 1 and result["project_labels"] == ["ikinci"]
    assert "Kayıtlı projeler: ikinci" in format_doctor_summary(result)
    many = dict(result, project_labels=[f"p{i}" for i in range(7)])
    assert "Kayıtlı projeler: p0, p1, p2, p3, p4 ve 2 tane daha" in format_doctor_summary(many)
    none = dict(result, project_labels=[])
    assert "Kayıtlı projeler: yok" in format_doctor_summary(none)


def test_add_reports_enrolled_status_and_keeps_project_status(tmp_path, capsys):
    vault = tmp_path / "Kasa"
    init_vault(vault)
    repo = tmp_path / "depo"
    repo.mkdir()
    code, out = _run(capsys, "--vault", str(vault), "project", "add", str(repo))
    res = json.loads(out)
    assert code == 0 and res["status"] == "ENROLLED" and res["project_status"] == "active"
    code, out = _run(capsys, "--vault", str(vault), "project", "add", str(repo))
    assert json.loads(out)["status"] == "ALREADY_ENROLLED"


def test_a_client_project_is_known_by_any_spelling_and_its_folder(tmp_path):
    from brain_eleven.projects.registry import ProjectRegistry

    reg = ProjectRegistry(tmp_path / "project-registry.json")
    (tmp_path / "acme-web").mkdir()
    (tmp_path / "oyun").mkdir()
    reg.register(str(tmp_path / "acme-web"), project_label="Müşteri İş", proactive_capture=True, client_project=True)
    reg.register(str(tmp_path / "oyun"), project_label="Oyun", proactive_capture=True)
    for folder, label, client in (("web", "Roket", True), ("benim", "Web", False), ("r", "🚀", True)):
        (tmp_path / folder).mkdir()
        reg.register(str(tmp_path / folder), project_label=label, proactive_capture=True, client_project=client)
    for name in ("Müşteri İş", "musteri-is", "MÜŞTERİ  İŞ", "[[Müşteri İş]]", "acme_web", "🚀"):
        assert reg.is_client_project(name), name
    for name in ("Oyun", "", "--", "Müşteri", "Web"):
        assert not reg.is_client_project(name), name
    (tmp_path / "baska" / "oyun").mkdir(parents=True)
    reg.register(str(tmp_path / "baska" / "oyun"), project_label="Oyun", proactive_capture=True, client_project=True)
    assert reg.is_client_project("Oyun")
