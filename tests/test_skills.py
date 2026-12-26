"""Turkish v2 skill set installed and managed by `install` / `uninstall`."""

import re

import pytest

from brain_eleven.runtime.install import SKILLS, SKILL_TEMPLATES, install, render_skill, uninstall
from brain_eleven.vault.init_vault import init_vault


@pytest.fixture()
def v2_vault(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    vault = tmp_path / "vault"
    init_vault(vault)
    return vault


def _skill(home, name):
    return home / ".claude" / "skills" / name / "SKILL.md"


def test_templates_have_frontmatter_and_only_known_placeholders():
    for name in SKILLS:
        text = (SKILL_TEMPLATES / name / "SKILL.md").read_text(encoding="utf-8")
        assert text.startswith("---\nname: " + name + "\ndescription: ")
        assert set(re.findall(r"{{[A-Z_]+}}", text)) <= {"{{PYTHON}}", "{{VAULT_PATH}}", "{{REPO_PATH}}"}


def test_install_writes_skills_and_uninstall_removes_them(v2_vault, tmp_path):
    home = tmp_path / "home"
    result = install(v2_vault, home=home, set_default=False)
    assert result["skills"] == sorted(SKILLS) and result["skills_skipped_modified"] == []
    text = _skill(home, "beyin").read_text(encoding="utf-8")
    assert "{{" not in text and str(v2_vault.resolve()) in text
    assert install(v2_vault, home=home, set_default=False)["skills_skipped_modified"] == []  # repeat is harmless
    uninstall(v2_vault, home=home)
    assert not any(_skill(home, name).exists() for name in SKILLS)


def test_a_skill_the_owner_changed_is_never_overwritten_or_removed(v2_vault, tmp_path):
    home = tmp_path / "home"
    install(v2_vault, home=home, set_default=False)
    path = _skill(home, "beyin-doktor")
    path.write_text("benim notlarım", encoding="utf-8")
    assert install(v2_vault, home=home, set_default=False)["skills_skipped_modified"] == ["beyin-doktor"]
    assert path.read_text(encoding="utf-8") == "benim notlarım"
    uninstall(v2_vault, home=home)
    assert path.read_text(encoding="utf-8") == "benim notlarım"
    assert not _skill(home, "beyin").exists()


def test_a_foreign_skill_with_the_same_name_is_left_alone(v2_vault, tmp_path):
    home = tmp_path / "home"
    path = _skill(home, "beyin")
    path.parent.mkdir(parents=True)
    path.write_text("başka bir beyin skill", encoding="utf-8")
    assert install(v2_vault, home=home, set_default=False)["skills_skipped_modified"] == ["beyin"]
    assert path.read_text(encoding="utf-8") == "başka bir beyin skill"


def test_render_fills_paths(tmp_path):
    text = render_skill("beyin-guncelle", tmp_path)
    assert str(tmp_path.resolve()) in text and "{{" not in text


def test_b7_skill_descriptions_short_with_trigger_in_first_sentence():
    # Claude Code trims skill descriptions to a shared budget and Codex lists skills in ~2% of context:
    # keep each one short and put the "when to use" trigger in the first sentence.
    for name in SKILLS:
        text = (SKILL_TEMPLATES / name / "SKILL.md").read_text(encoding="utf-8")
        desc = next(line for line in text.split("\n")[:5] if line.startswith("description: "))[len("description: ") :]
        assert len(desc) <= 250, (name, len(desc))
        first_sentence = re.split(r"(?<=[.!?])\s", desc, maxsplit=1)[0]
        assert "kullan" in first_sentence, (name, first_sentence)


def test_short_commands_are_owner_typed_and_talk_only_ones_cannot_edit_files():
    for name in ("devam", "durum", "birlestir", "konus"):
        head, body = (SKILL_TEMPLATES / name / "SKILL.md").read_text(encoding="utf-8").split("\n---\n", 1)
        assert "\ndisable-model-invocation: true" in head, name  # never fires by itself, costs no context
        assert "$ARGUMENTS" in body, name
        assert ("\ndisallowed-tools: Edit, Write, NotebookEdit" in head) == (name in ("durum", "konus")), name
    devam = (SKILL_TEMPLATES / "devam" / "SKILL.md").read_text(encoding="utf-8")
    assert all(word in devam for word in ("silme", "yayınlama", "para", "birleştirme", "hiçbir adıma onay sayılmaz"))
