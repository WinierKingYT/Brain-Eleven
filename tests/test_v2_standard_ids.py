"""Promote and supersede by a lesson's stable id, guarded by the hash of the line the caller read."""

from __future__ import annotations

import hashlib

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import init_vault
from brain_eleven.vault.standards import (
    essence_from_body,
    standard_add_candidate,
    standard_essence,
    standard_init,
    standard_promote,
    standard_record,
)

SLUG = "sis-karti"
A, B = "aas-0123456789 v1", "aas-abcdef0123 v2"
EVIDENCE = "Kanıt: runs/a.json sha256 0123456789ab."


@pytest.fixture
def kasa(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("BRAIN_ELEVEN_MODE", raising=False)
    vault = tmp_path / "kasa"
    init_vault(vault)
    standard_init(vault, "Sis Kartı")
    return vault


def _file(vault, name):
    return vault / "Bilgi" / "Standartlar" / SLUG / name


def _text(vault, name):
    return _file(vault, name).read_text(encoding="utf-8")


def _snapshot(vault):
    return [_file(vault, n).read_bytes() for n in ("Kart.md", "Denemeler.md")]


def _add(vault, lesson, text="Kenarı yumuşat"):
    standard_add_candidate(vault, SLUG, f"[{lesson}] {text}; geçerli değil: cam. {EVIDENCE}", source="ai-asset-studio")


def _line(vault, name, lesson):
    return next(ln for ln in _text(vault, name).splitlines() if f" · [{lesson}] " in ln and ln.startswith("- "))


def _hash(line):
    return hashlib.sha256(line.encode("utf-8")).hexdigest()


def test_promote_by_id_survives_a_line_inserted_above(kasa):
    _add(kasa, A)
    line = _line(kasa, "Denemeler.md", A)
    path = _file(kasa, "Denemeler.md")
    path.write_text(_text(kasa, "Denemeler.md").replace(line, f"- 2026-12-01 · el · [{B}] Başka ders\n{line}"), encoding="utf-8")
    res = standard_promote(kasa, SLUG, f"[{A}]", expected_hash=_hash(line))
    assert res["item"] == line
    assert line in _text(kasa, "Kart.md") and B not in _text(kasa, "Kart.md")
    assert line not in _text(kasa, "Denemeler.md") and B in _text(kasa, "Denemeler.md")


def test_id_is_matched_only_at_the_start_and_must_be_unique(kasa):
    _add(kasa, B, f"[{A}] yerine bunu kullan")
    line = _line(kasa, "Denemeler.md", B)
    before = _snapshot(kasa)
    with pytest.raises(ValueError, match="yok"):  # another lesson only mentions A
        standard_promote(kasa, SLUG, A, expected_hash=_hash(line))
    assert _snapshot(kasa) == before
    _add(kasa, B, "Aynı kimlikle ikinci satır")
    before = _snapshot(kasa)
    with pytest.raises(ValueError, match="birden çok"):
        standard_promote(kasa, SLUG, B, expected_hash=_hash(line))
    with pytest.raises(ValueError, match="yok"):  # another version is another lesson
        standard_promote(kasa, SLUG, "aas-abcdef0123 v20", expected_hash=_hash(line))
    assert _snapshot(kasa) == before


@pytest.mark.parametrize("ref", [A, 1])
def test_changed_line_is_refused_and_nothing_is_written(kasa, ref):
    _add(kasa, A)
    line = _line(kasa, "Denemeler.md", A)
    path = _file(kasa, "Denemeler.md")
    path.write_text(_text(kasa, "Denemeler.md").replace("yumuşat;", "keskinleştir;"), encoding="utf-8")
    before = _snapshot(kasa)
    with pytest.raises(ValueError, match="değişmiş"):
        standard_promote(kasa, SLUG, ref, expected_hash=_hash(line))
    assert _snapshot(kasa) == before


@pytest.mark.parametrize("bad", ["aas-0123456789", "aas-XYZ v1", "", "0", "aas-0123456789 v0"])
def test_bad_id_or_missing_hash_is_refused(kasa, bad):
    _add(kasa, A)
    before = _snapshot(kasa)
    with pytest.raises(ValueError):
        standard_promote(kasa, SLUG, bad, expected_hash="0" * 64)
    with pytest.raises(ValueError, match="expected-hash"):
        standard_promote(kasa, SLUG, A)
    with pytest.raises(ValueError, match="expected-hash"):
        standard_record(kasa, SLUG, outcome="ok", diff_note="Yeni", supersedes=A)
    with pytest.raises(ValueError, match="supersedes"):
        standard_record(kasa, SLUG, outcome="ok", diff_note="Yeni", expected_hash="0" * 64)
    assert _snapshot(kasa) == before


def test_withdrawn_candidate_is_refused_by_id_and_by_number(kasa):
    _add(kasa, A)
    _add(kasa, "aas-0123456789 v2")
    standard_add_candidate(kasa, SLUG, f"GERİ ÇEKİLDİ [{A}]: ölçüm yanlıştı.", source="ai-asset-studio")
    before = _snapshot(kasa)
    line = _line(kasa, "Denemeler.md", A)
    with pytest.raises(ValueError, match="geri çekilmiş"):
        standard_promote(kasa, SLUG, A, expected_hash=_hash(line))
    for number in (1, 3):  # the lesson and the withdrawal line itself
        with pytest.raises(ValueError, match="geri çekilmiş"):
            standard_promote(kasa, SLUG, number)
    assert _snapshot(kasa) == before
    v2 = _line(kasa, "Denemeler.md", "aas-0123456789 v2")
    assert standard_promote(kasa, SLUG, "aas-0123456789 v2", expected_hash=_hash(v2))["status"] == "PROMOTED"


def test_supersede_by_id_takes_the_rule_off_the_card_and_keeps_its_evidence(kasa):
    for lesson in (A, B):
        _add(kasa, lesson)
        standard_promote(kasa, SLUG, lesson, expected_hash=_hash(_line(kasa, "Denemeler.md", lesson)))
    line = _line(kasa, "Kart.md", A)
    before = _snapshot(kasa)
    with pytest.raises(ValueError, match="değişmiş"):
        standard_record(kasa, SLUG, outcome="ok", diff_note="Yeni", supersedes=A, expected_hash=_hash(line + "x"))
    assert _snapshot(kasa) == before
    res = standard_record(kasa, SLUG, outcome="ok", diff_note="Yeni", supersedes=A, expected_hash=_hash(line))
    assert res["superseded"] == line
    card, trials = _text(kasa, "Kart.md"), _text(kasa, "Denemeler.md")
    assert A not in card and B in card and "· Yeni" in card
    assert f"{line[2:]} · yerine: Yeni" in trials and EVIDENCE in trials
    assert A not in standard_essence(kasa, SLUG)["text"]

    # Again with the same id: already retired, nothing else moves and the card stays the same.
    again = standard_record(kasa, SLUG, outcome="ok", diff_note="Yeni", supersedes=A, expected_hash=_hash(line))
    assert A in again["warning"] and _text(kasa, "Kart.md") == card
    # A second rule replaced by the same difference also leaves the card; the difference is not doubled.
    standard_record(kasa, SLUG, outcome="ok", diff_note="Yeni", supersedes=B, expected_hash=_hash(_line(kasa, "Kart.md", B)))
    assert B not in _text(kasa, "Kart.md") and _text(kasa, "Kart.md").count("· Yeni") == 1


def test_supersede_by_the_same_text_does_not_lose_the_rule(kasa):
    _add(kasa, A)
    standard_promote(kasa, SLUG, 1)
    line = _line(kasa, "Kart.md", A)
    standard_record(kasa, SLUG, outcome="ok", diff_note=line.split(" · ", 2)[2], supersedes=A, expected_hash=_hash(line))
    assert _text(kasa, "Kart.md").count(f"[{A}]") == 1


def test_same_id_with_other_text_does_not_join_the_card(kasa):
    _add(kasa, A)
    standard_promote(kasa, SLUG, 1)
    _add(kasa, A, "Düzeltilmiş metin")
    before = _snapshot(kasa)
    with pytest.raises(ValueError, match="başka metinle"):
        standard_promote(kasa, SLUG, A, expected_hash=_hash(_line(kasa, "Denemeler.md", A)))
    assert _snapshot(kasa) == before


@pytest.mark.parametrize("written", [False, True])
def test_supersede_by_id_can_be_retried_after_a_crash(kasa, monkeypatch, written):
    from brain_eleven.vault import standards

    for lesson in (A, B):
        _add(kasa, lesson)
        standard_promote(kasa, SLUG, 1)
    digest, real = _hash(_line(kasa, "Kart.md", A)), standards.note_edit

    def edit(root, rel, **kw):
        if rel.endswith("Kart.md"):
            if written:
                real(root, rel, **kw)
            raise RuntimeError("öldü")
        return real(root, rel, **kw)

    monkeypatch.setattr(standards, "note_edit", edit)
    with pytest.raises(RuntimeError):
        standard_record(kasa, SLUG, outcome="ok", diff_note="Yeni", supersedes=A, expected_hash=digest)
    monkeypatch.setattr(standards, "note_edit", real)
    standard_record(kasa, SLUG, outcome="ok", diff_note="Yeni", supersedes=A, expected_hash=digest)
    card = _text(kasa, "Kart.md")
    assert A not in card and B in card and card.count("· Yeni") == 1
    assert _text(kasa, "Denemeler.md").count("yerine: Yeni") == 1


def test_supersede_by_id_stops_when_the_line_changes_midway(kasa, monkeypatch):
    from brain_eleven.vault import standards

    _add(kasa, A)
    standard_promote(kasa, SLUG, 1)
    digest, real = _hash(_line(kasa, "Kart.md", A)), standards._edit_trials_section

    def edit(*args):
        real(*args)
        _file(kasa, "Kart.md").write_text(_text(kasa, "Kart.md").replace("yumuşat;", "keskinleştir;"), encoding="utf-8")

    monkeypatch.setattr(standards, "_edit_trials_section", edit)
    with pytest.raises(ValueError, match="bu sırada değişti"):
        standard_record(kasa, SLUG, outcome="ok", diff_note="Yeni", supersedes=A, expected_hash=digest)
    assert "keskinleştir" in _text(kasa, "Kart.md") and "· Yeni" not in _text(kasa, "Kart.md")


def test_essence_exclusion_does_not_end_at_an_abbreviation():
    body = f"## Öğrenilen Farklar\n\n- 2026-12-27 · s · [{A}] {'k' * 250}; geçerli değil: cam vd. Şeffaf yüzeyler. Hata: uzun.\n"
    assert "cam vd. Şeffaf yüzeyler." in essence_from_body(body, SLUG)


def test_cli_takes_an_id_or_a_number(kasa, capsys):
    _add(kasa, A)
    _add(kasa, B)
    base = ["--vault", str(kasa), "standard-record", SLUG]
    assert main([*base, "--promote", A]) == 2
    assert main([*base, "--promote", A, "--expected-hash", _hash(_line(kasa, "Denemeler.md", A))]) == 0
    assert main([*base, "--promote", "1"]) == 0  # the old way
    assert main([*base, "--promote", "0"]) == 2
    digest = _hash(_line(kasa, "Kart.md", A))
    assert main([*base, "--outcome", "ok", "--diff-note", "Yeni", "--supersedes", A, "--expected-hash", digest]) == 0
    assert A not in _text(kasa, "Kart.md") and B in _text(kasa, "Kart.md")
    capsys.readouterr()


@pytest.mark.parametrize("rule", [40, 150, 205, 300])
@pytest.mark.parametrize("marker", ["geçerli değil:", "Geçerli değil:"])
def test_essence_never_cuts_the_exclusion(rule, marker):
    exclusion = f"{marker} cam ve su yüzeyi"
    body = f"## Öğrenilen Farklar\n\n- 2026-12-27 · ai-asset-studio · [{A}] {'k' * rule}; {exclusion}. Hata: {'h' * 300}. {EVIDENCE}\n"
    line = next(ln for ln in essence_from_body(body, SLUG).splitlines() if A in ln)
    assert exclusion in line and line.endswith("…") and EVIDENCE not in line
    assert len(line) <= 240 or line == f"- [{A}] {'k' * rule}; {exclusion}.…"


def test_essence_keeps_a_full_240_character_first_sentence():
    head, tail = f"[{A}] ", "; geçerli değil: cam."
    sentence = head + "k" * (240 - len(head) - len(tail)) + tail
    text = essence_from_body(f"## Öğrenilen Farklar\n\n- 2026-12-27 · s · {sentence} Hata: uzun.\n", SLUG)
    assert len(sentence) == 240 and sentence in text
