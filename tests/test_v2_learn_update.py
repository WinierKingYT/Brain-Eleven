"""B42: `learn` on an existing title updates that note; untested paths until now.

Covers: same title (also after Turkish normalization) appends a dated section and merges tags,
a different title with the same slug does not overwrite the first note, and an appended
section starts after a blank line instead of being glued to the previous paragraph.
"""

from __future__ import annotations

import pytest

from brain_eleven.vault import init_vault
from brain_eleven.vault.index import search_notes
from brain_eleven.vault.frontmatter import parse_note
from brain_eleven.vault.records import vault_yakala, write_learning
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


def test_same_event_keeps_each_independent_source_once(vault):
    lesson = dict(title="Önbellek", content="Sıcak önbellekte\nSüre kısaldı.", soz="ajan")
    first = write_learning(vault, **lesson, source="Sonuçlar/a.md")
    daily, = (vault / "Günlük").glob("*.md")
    before = daily.read_bytes()
    repeat = write_learning(vault, **lesson, source="Sonuçlar/a.md")
    assert repeat["status"] == "UPDATED" and repeat["sha256"] == first["sha256"]
    assert daily.read_bytes() == before
    result = write_learning(vault, **lesson, source="Sonuçlar/ab.md")
    note = note_read(vault, result["path"])
    assert note["sha256"] == result["sha256"]
    assert note["body"].count("## Öğrenim (") == 1
    for source in ("Sonuçlar/a.md", "Sonuçlar/ab.md"):
        assert note["body"].count(f"- Kaynak: {source}\n") == 1


def test_ambiguous_appended_lesson_is_written_again(vault):
    write_learning(vault, title="Önbellek", content="İlk", source="ilk.md")
    for _ in range(2):
        result = write_learning(vault, title="Önbellek", content="İkinci", source="ikinci.md")
    assert note_read(vault, result["path"])["body"].count("- Kaynak: ikinci.md\n") == 2


def test_shared_lesson_keeps_evidence_and_daily_entry_for_each_project(vault):
    lesson = dict(title="Önbellek", content="Süre kısaldı.", source="a.md", soz="ajan")
    first = write_learning(vault, **lesson, project="P")
    second = write_learning(vault, **lesson, project="Q")
    assert first["path"] == second["path"]
    assert note_read(vault, second["path"])["body"].count("- Kaynak: a.md\n") == 2
    daily, = (vault / "Günlük").glob("*.md")
    assert "[Q] ders: Önbellek" in daily.read_text(encoding="utf-8")


def test_repeat_with_metadata_keeps_update(vault):
    lesson = dict(title="Önbellek", content="Süre kısaldı.", source="a.md", soz="ajan")
    write_learning(vault, **lesson)
    result = write_learning(vault, **lesson, tags=["süre"], description="Ölçüm")
    note = note_read(vault, result["path"])
    assert note["frontmatter"]["tags"] == ["süre"]
    assert note["frontmatter"]["description"] == "Ölçüm"
    assert "## Öğrenim (" not in note["body"]


def test_different_content_authority_and_missing_source_are_kept(vault):
    lesson = dict(title="Önbellek", content="Kısa.", source="a.md", soz="ajan")
    write_learning(vault, **lesson)
    write_learning(vault, **{**lesson, "content": "Çok kısa."})
    write_learning(vault, **{**lesson, "soz": "eleven-fikir"})
    for _ in range(2):
        result = write_learning(vault, **{**lesson, "source": ""})
    body = note_read(vault, result["path"])["body"]
    assert body.count("## Öğrenim (") == 4
    assert body.count("- Söz: Eleven'ın fikri") == 1


def test_source_in_text_is_not_evidence(vault):
    write_learning(vault, title="Önbellek", content="Kısa.\n\n- Kaynak: a.md")
    result = write_learning(vault, title="Önbellek", content="Kısa.", source="a.md")
    assert "## Öğrenim (" in note_read(vault, result["path"])["body"]


@pytest.mark.parametrize("prefix", ["", "Örnek\n\n## Öğrenim (2026-01-01)\n\n"])
def test_uncited_append_cannot_hide_a_real_lesson(vault, prefix):
    source = "deneme-23"
    text = "Mor taşlar soğukta parlar."
    write_learning(vault, title="Taşlar", content="Başka", source=source, log_daily=False)
    write_learning(vault, title="Taşlar", content=f"{prefix}{text}\n\n- Kaynak: {source}", log_daily=False)
    result = write_learning(vault, title="Taşlar", content=text, source=source)
    assert note_read(vault, result["path"])["body"].count(f"- Kaynak: {source}\n") == 3
    daily, = (vault / "Günlük").glob("*.md")
    assert "ders: Taşlar" in daily.read_text(encoding="utf-8")


def test_appended_examples_and_longer_sources_are_not_evidence(vault):
    write_learning(vault, title="Önbellek", content="Örnek", source="ilk.md")
    write_learning(vault, title="Önbellek", content="Kısa.", source="a.md.ek")
    example = "```md\n\n## Öğrenim (2026-01-01)\n\nKısa.\n\n- Kaynak: a.md\n\n```"
    write_learning(vault, title="Önbellek", content=example)
    result = write_learning(vault, title="Önbellek", content="Kısa.", source="a.md")
    body = note_read(vault, result["path"])["body"]
    assert body.split("```")[-1].endswith("Kısa.\n\n- Kaynak: a.md\n")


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


def test_lesson_is_not_added_to_a_rejected_note(vault):
    first = write_learning(vault, title="Işık ayarı", content="ilk")
    note_edit(vault, first["path"], expected_hash=first["sha256"], frontmatter_updates={"validity": "rejected"})
    second = write_learning(vault, title="Işık ayarı", content="zambakmor doğru bilgi")
    assert second["status"] == "CREATED" and second["path"] != first["path"]
    assert [h["rel_path"] for h in search_notes(vault, "zambakmor")] == [second["path"]]
    assert write_learning(vault, title="Işık ayarı", content="üçüncü")["path"] == second["path"]


def test_update_records_replaced_notes_and_description(vault):
    write_learning(vault, title="Eski kural", content="eski")
    rel = write_learning(vault, title="Yeni kural", content="yeni", allow_similar=True, dayanir="Bilgi/A")["path"]
    write_learning(vault, title="Yeni kural", content="ek", yerine="Bilgi/Kavramlar/eski-kural", dayanir="Bilgi/B", description="kısa")
    fm = note_read(vault, rel)["frontmatter"]
    assert fm["yerine"] == ["[[Bilgi/Kavramlar/eski-kural]]"]
    assert fm["dayanir"] == ["[[Bilgi/A]]", "[[Bilgi/B]]"] and fm["description"] == "kısa"


def test_update_keeps_the_scope_and_does_not_open_another_projects_note(vault):
    own = write_learning(vault, title="Müşteri fiyatı", content="gizemli", project="Ajans", scope="project")["path"]
    before = (vault / own).read_bytes()
    other = write_learning(vault, title="Müşteri fiyatı", content="selam", project="Oyun", allow_similar=True)
    assert other["status"] == "CREATED" and (vault / own).read_bytes() == before
    write_learning(vault, title="Müşteri fiyatı", content="ek", project="Ajans")
    assert note_read(vault, own)["frontmatter"]["scope"] == "project"


def test_shared_note_still_takes_lessons_from_every_project(vault):
    first = write_learning(vault, title="Ortak ders", content="a", project="Ajans")
    second = write_learning(vault, title="Ortak ders", content="b", project="Oyun")
    assert second["status"] == "UPDATED" and second["path"] == first["path"]


def test_text_starting_with_a_tilde_is_captured(vault, tmp_path, monkeypatch):
    for name in ("HOME", "USERPROFILE"):  # a home folder not named after the user makes "~200" an unknown user
        monkeypatch.setenv(name, str(tmp_path / "ev"))
    res = vault_yakala(vault, "ekle", "~200 TL harcadım")
    assert "~200 TL harcadım" in note_read(vault, res["path"])["body"]
