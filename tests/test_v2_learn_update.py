"""B42: `learn` on an existing title updates that note; untested paths until now.

Covers: same title (also after Turkish normalization) appends a dated section and merges tags,
a different title with the same slug does not overwrite the first note, and an appended
section starts after a blank line instead of being glued to the previous paragraph.
"""

from __future__ import annotations

import pytest

from brain_eleven.vault import init_vault
from brain_eleven.vault.frontmatter import parse_note
from brain_eleven.vault.records import write_learning
from brain_eleven.vault.writer import note_create, note_edit, note_read


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "Kasa"
    init_vault(root)
    return root


def test_same_title_appends_section_and_merges_tags(vault):
    first = write_learning(vault, title="Önbellek süresi", content="TTL 5 dk iyi.", tags=["cache"])
    assert first["status"] == "CREATED"
    second = write_learning(vault, title="Önbellek süresi", content="TTL 10 dk daha iyi.", tags=["perf", "cache"])
    assert second["status"] == "UPDATED" and second["path"] == first["path"]

    text = (vault / first["path"]).read_text(encoding="utf-8")
    fm, body = parse_note(text)
    assert fm["tags"] == ["cache", "perf"]
    assert fm["title"] == "Önbellek süresi" and fm["updated_at"]
    assert body.index("TTL 5 dk iyi.") < body.index("## Öğrenim (") < body.index("TTL 10 dk daha iyi.")
    assert "TTL 5 dk iyi.\n\n## Öğrenim (" in body


def test_title_matching_after_turkish_normalization_updates_same_note(vault):
    first = write_learning(vault, title="Önbellek süresi", content="ilk")
    again = write_learning(vault, title="onbellek suresi", content="ikinci")
    assert again["status"] == "UPDATED" and again["path"] == first["path"]
    assert len(list((vault / "Bilgi" / "Kavramlar").glob("*.md"))) == 1


def test_different_title_same_slug_never_overwrites(vault):
    first = write_learning(vault, title="Önbellek süresi", content="asıl içerik")
    before = (vault / first["path"]).read_bytes()
    other = write_learning(vault, title="Önbellek Süresi!", content="başka bir not")
    assert other["path"] != first["path"]
    assert other["path"].startswith("Bilgi/Kavramlar/onbellek-suresi-")
    assert (vault / first["path"]).read_bytes() == before


def test_appended_heading_gets_blank_line_but_list_lines_do_not(vault):
    created = note_create(vault, "Bilgi/Kavramlar/deneme.md", "Paragraf.", frontmatter={"title": "Deneme", "type": "note"})
    cur = note_read(vault, created["path"])
    note_edit(vault, created["path"], expected_hash=cur["sha256"], append="## Ek\n\nyeni\n")
    cur = note_read(vault, created["path"])
    assert "Paragraf.\n\n## Ek\n" in cur["content"]
    note_edit(vault, created["path"], expected_hash=cur["sha256"], append="- satır\n")
    cur = note_read(vault, created["path"])
    assert cur["content"].endswith("yeni\n- satır\n")
    note_edit(vault, created["path"], expected_hash=cur["sha256"], append="#etiket satırı\n")
    assert note_read(vault, created["path"])["content"].endswith("- satır\n#etiket satırı\n")
