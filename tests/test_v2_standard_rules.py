"""B5: path-scoped Claude Code rule files (`standard-rules`) and the AGENTS.md fallback block."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import agents_block, init_vault, standard_init, standard_list, standard_rules


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))


def _git_project(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True)
    return path


def _setup(tmp_path: Path) -> tuple[Path, Path]:
    vault = tmp_path / "kasa"
    init_vault(vault)
    proj = _git_project(tmp_path / "Proje3D")
    assert main(["--vault", str(vault), "project", "add", str(proj), "--label", "Proje3D"]) == 0
    standard_init(
        vault, "Blockbench Model", domain="3d", project="Proje3D", paths=["**/*.bbmodel", "**/*.glb"]
    )
    standard_init(vault, "Genel Not", domain="3d", project="Proje3D")  # no paths: no rule file
    card = vault / "Bilgi/Standartlar/blockbench-model/Kart.md"
    text = card.read_text(encoding="utf-8")
    text = text.replace(
        "- [ ] Çıktı standart kartı ölçütlerini karşılıyor.",
        "- [ ] Üçgen sayısı 2.000'in altında.\n- [ ] Doku 64x64.",
    ).replace("- (Kaçınılacak hata ve anti-pattern'ler.)", "- Görünmeyen iç yüzler.")
    card.write_text(text, encoding="utf-8")
    return vault, proj


def test_b5_init_paths_listed_and_validated(tmp_path):
    vault, _ = _setup(tmp_path)
    items = {s["slug"]: s for s in standard_list(vault)["standards"]}
    assert items["blockbench-model"]["paths"] == ["**/*.bbmodel", "**/*.glb"]
    assert items["genel-not"]["paths"] == []
    for bad in ("../dis/*.md", "/etc/*", 'a"b', "x\ny"):
        with pytest.raises(ValueError):
            standard_init(vault, "Kotu", paths=[bad])


def test_b5_rule_file_paths_owner_text_idempotent_and_exclude(tmp_path):
    vault, proj = _setup(tmp_path)
    rule = proj / ".claude" / "rules" / "brain-blockbench-model.md"

    dry = standard_rules(vault, proj, dry_run=True)
    assert dry["files"][0]["status"] == "would_create" and not rule.exists()
    assert dry["git_exclude"] == "missing" and "--exclude" in dry["advice"]
    assert {"slug": "genel-not", "reason": "no_paths"} in dry["skipped"]

    res = standard_rules(vault, proj)
    assert res["files"][0]["status"] == "created"
    text = rule.read_text(encoding="utf-8")
    assert text.startswith('---\npaths:\n  - "**/*.bbmodel"\n  - "**/*.glb"\n---\n<!-- b11-rules:start -->\n')
    assert "Üçgen sayısı 2.000'in altında." in text and "Görünmeyen iç yüzler." in text
    assert "Tam kart: Bilgi/Standartlar/blockbench-model/Kart.md" in text
    assert not (proj / ".claude" / "rules" / "brain-genel-not.md").exists()

    # Owner text outside the markers survives a regeneration.
    rule.write_text(text + "\nSahip notu: bunu koru.\n", encoding="utf-8")
    card = vault / "Bilgi/Standartlar/blockbench-model/Kart.md"
    card.write_text(card.read_text(encoding="utf-8").replace("Doku 64x64.", "Doku 32x32."), encoding="utf-8")
    upd = standard_rules(vault, proj)
    assert upd["files"][0]["status"] == "updated"
    new_text = rule.read_text(encoding="utf-8")
    assert "Doku 32x32." in new_text and "Doku 64x64." not in new_text
    assert "Sahip notu: bunu koru." in new_text and new_text.count("<!-- b11-rules:start -->") == 1

    # Second run without changes leaves the file untouched.
    mtime = rule.stat().st_mtime_ns
    again = standard_rules(vault, proj)
    assert again["files"][0]["status"] == "unchanged" and rule.stat().st_mtime_ns == mtime

    # --exclude adds the line once; .gitignore is never touched.
    exclude = proj / ".git" / "info" / "exclude"
    assert standard_rules(vault, proj, exclude=True)["git_exclude"] == "added"
    assert standard_rules(vault, proj, exclude=True)["git_exclude"] == "present"
    assert exclude.read_text(encoding="utf-8").count(".claude/rules/brain-*.md") == 1
    assert not (proj / ".gitignore").exists()


def test_b5_refuses_vault_dir_and_symlinked_rules(tmp_path):
    vault, proj = _setup(tmp_path)
    with pytest.raises(ValueError):
        standard_rules(vault, vault)
    outside = tmp_path / "baska"
    outside.mkdir()
    try:
        (proj / ".claude").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not available")
    with pytest.raises(ValueError):
        standard_rules(vault, proj)
    assert not any(outside.iterdir())


def test_b5_agents_block_max_15_lines_and_cli(tmp_path, capsys):
    vault, proj = _setup(tmp_path)
    card = vault / "Bilgi/Standartlar/blockbench-model/Kart.md"
    many = "\n".join(f"- [ ] Uzun kontrol maddesi {i}." for i in range(30))
    card.write_text(card.read_text(encoding="utf-8").replace("- [ ] Doku 64x64.", many), encoding="utf-8")

    text = agents_block(vault, "Proje3D")
    lines = text.splitlines()
    assert len(lines) <= 15
    assert lines[0] == "<!-- b11-agents:start -->" and lines[-1] == "<!-- b11-agents:end -->"
    assert "Bilgi/Standartlar/blockbench-model/Kart.md" in text and "brain_standard_load" in text
    assert "- [ ] Üçgen sayısı 2.000'in altında." in text

    capsys.readouterr()
    assert main(["--vault", str(vault), "standard-rules", "--project-dir", str(proj), "--format", "agents"]) == 0
    out = capsys.readouterr().out
    assert out.strip() == text
    assert not (proj / ".claude").exists()  # agents format only prints

    assert main(["--vault", str(vault), "standard-rules", "--project-dir", str(proj), "--exclude"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["files"][0]["status"] == "created" and data["git_exclude"] == "added"

    assert main(["--vault", str(vault), "contract", "--json"]) == 0
    contract = json.loads(capsys.readouterr().out)
    cmds = {c["name"]: c for c in contract["commands"]}
    assert "standard-rules" in cmds and "--paths" in cmds["standard-init"]["flags"]
