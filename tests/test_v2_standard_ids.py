"""Promote and supersede by a lesson's stable id, guarded by the hash of the line the caller read."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import time

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import build_context_pack, init_vault, note_edit, note_read, search_notes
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
# The fields and order AI Asset Studio's tools/aday.py writes.
PROOF = "Hata: b. Karar: k. Neden: n. Geçerli: taş. Aile: ev. Teknik: gecti. Beğeni: yok. Kalite: iyi (bağımsız, kapı). Kaynak: s."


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
    standard_add_candidate(vault, SLUG, f"[{lesson}] {text}; geçerli değil: cam. {PROOF} {EVIDENCE}", source="ai-asset-studio")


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


def test_changed_line_is_refused_and_nothing_is_written(kasa):
    _add(kasa, A)
    line = _line(kasa, "Denemeler.md", A)
    path = _file(kasa, "Denemeler.md")
    path.write_text(_text(kasa, "Denemeler.md").replace("yumuşat;", "keskinleştir;"), encoding="utf-8")
    before = _snapshot(kasa)
    with pytest.raises(ValueError, match="değişmiş"):
        standard_promote(kasa, SLUG, A, expected_hash=_hash(line))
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


def test_a_lesson_does_not_replace_itself(kasa):
    _add(kasa, A)
    standard_promote(kasa, SLUG, A, expected_hash=_hash(_line(kasa, "Denemeler.md", A)))
    line, before = _line(kasa, "Kart.md", A), _snapshot(kasa)
    with pytest.raises(ValueError, match="aynı"):
        standard_record(kasa, SLUG, outcome="ok", diff_note=line.split(" · ", 2)[2], supersedes=A, expected_hash=_hash(line))
    assert _snapshot(kasa) == before


def test_same_id_with_other_text_does_not_join_the_card(kasa):
    _add(kasa, A)
    standard_promote(kasa, SLUG, A, expected_hash=_hash(_line(kasa, "Denemeler.md", A)))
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
        standard_promote(kasa, SLUG, lesson, expected_hash=_hash(_line(kasa, "Denemeler.md", lesson)))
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
    _assert_retired_is_history(kasa)
    monkeypatch.setattr(standards, "note_edit", real)
    standard_record(kasa, SLUG, outcome="ok", diff_note="Yeni", supersedes=A, expected_hash=digest)
    card = _text(kasa, "Kart.md")
    assert A not in card and B in card and card.count("· Yeni") == 1
    assert _text(kasa, "Denemeler.md").count("yerine: Yeni") == 1


def _assert_retired_is_history(vault):
    assert A not in standard_essence(vault, SLUG)["text"]
    assert B in standard_essence(vault, SLUG)["text"]
    assert A not in str(search_notes(vault, "yumuşat"))
    assert A not in str(build_context_pack(vault, "yumuşat", budget=1500))
    assert A in str(search_notes(vault, "yumuşat", note_types=["standard_log"]))


def test_withdrawal_hides_only_the_named_version_even_when_card_is_unchanged(kasa):
    from brain_eleven.vault.hooks import _standard_essence_block

    for lesson, text in ((A, "Kenarı yumuşat"), (B, "İzi incelt")):
        _add(kasa, lesson, text)
        standard_promote(kasa, SLUG, lesson, expected_hash=_hash(_line(kasa, "Denemeler.md", lesson)))
    assert A in str(build_context_pack(kasa, "yumuşat", budget=1500))
    log = note_read(kasa, f"Bilgi/Standartlar/{SLUG}/Denemeler.md")
    note_edit(kasa, f"Bilgi/Standartlar/{SLUG}/Denemeler.md", expected_hash=log["sha256"],
              body=log["body"] + f"\n- GERİ ÇEKİLDİ [{A}] Kenarı yumuşat\n")
    _assert_retired_is_history(kasa)
    assert not search_notes(kasa, "yumuşat")
    assert A not in _standard_essence_block(kasa, {"slug": SLUG}, 2000)[0]
    assert A in _text(kasa, "Kart.md")


def test_active_log_retains_new_experiment_and_history_retains_old_lesson(kasa):
    _add(kasa, A)
    standard_promote(kasa, SLUG, A, expected_hash=_hash(_line(kasa, "Denemeler.md", A)))
    standard_record(kasa, SLUG, outcome="mor zirkon", diff_note="Yeni", supersedes=A,
                    expected_hash=_hash(_line(kasa, "Kart.md", A)))
    assert not search_notes(kasa, "yumuşat")
    assert A in str(search_notes(kasa, "yumuşat", note_types=["standard_log"]))
    assert "mor zirkon" in str(search_notes(kasa, "zirkon"))
    assert A not in str(build_context_pack(kasa, "zirkon", budget=1500, note_types=["standard_log"]))


def test_candidate_without_independent_proof_cannot_leak_via_log(kasa):
    standard_add_candidate(kasa, SLUG, f"[{A}] Çakıl ekle; geçerli değil: cam. {PROOF} {EVIDENCE}".replace(
        "bağımsız, kapı", "bağımsız, ev"), source="ai-asset-studio")
    assert not search_notes(kasa, "çakıl")
    assert A not in str(build_context_pack(kasa, "çakıl", budget=1500))
    assert A in str(search_notes(kasa, "çakıl", note_types=["standard_log"]))


def test_pack_budget_never_sends_the_rule_without_its_exclusion(kasa):
    _add(kasa, A, "Çakıl ekle " + "uzun " * 35)
    standard_promote(kasa, SLUG, A, expected_hash=_hash(_line(kasa, "Denemeler.md", A)))
    pack = str(build_context_pack(kasa, "çakıl", budget=300))
    assert "Çakıl ekle" not in pack or "geçerli değil: cam." in pack


def test_retired_number_is_also_removed_from_experiment_summary(kasa):
    from brain_eleven.vault.index import build_query_context

    old = "Zambak ışıltısı MorKule"
    standard_record(kasa, SLUG, outcome="denendi", diff_note=old, source="Fes")
    standard_record(kasa, SLUG, outcome="denendi", diff_note="Zambak saati Akşam", source="Fes", supersedes=1)
    assert not search_notes(kasa, "MorKule")
    assert old not in str(build_query_context(kasa, "Zambak"))
    assert old not in str(build_context_pack(kasa, "Zambak", budget=4000))
    assert old in str(search_notes(kasa, "MorKule", note_types=["standard_log"]))


@pytest.mark.parametrize("marker", ["geçerli değil:", "GEÇERLİ DEĞİL:"])
def test_long_exclusion_survives_query_and_log_pack(kasa, marker):
    from brain_eleven.vault import note_create
    from brain_eleven.vault.hooks import prompt_candidates
    from brain_eleven.vault.index import build_query_context

    rule = "Zirveye çık. " + "Çimen " * 480 + marker + " cam."
    standard_record(kasa, SLUG, outcome=rule, diff_note=rule, source="Fes")
    query = build_query_context(kasa, "Zirveye", project="Fes", max_chars=1200)
    pack = build_context_pack(kasa, "Zirveye", budget=4000, note_types=["standard_log"])
    note_create(kasa, "Bilgi/Kavramlar/Bag.md", "# Bağ\n\nKobalt [[Bilgi/Standartlar/sis-karti/Denemeler]]")
    linked = build_query_context(kasa, "Kobalt", with_links=True)
    hook = list(prompt_candidates(kasa, "Zirveye çık", ["zirveye", "cik"], "Fes", {}))
    for result in (query["text"], pack["markdown"], linked["text"], str([x.get("block") for x in hook])):
        assert "Zirveye" not in result or marker + " cam." in result


def test_supersede_by_id_stops_when_the_line_changes_midway(kasa, monkeypatch):
    from brain_eleven.vault import standards

    _add(kasa, A)
    standard_promote(kasa, SLUG, A, expected_hash=_hash(_line(kasa, "Denemeler.md", A)))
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
    standard_add_candidate(kasa, SLUG, "Kimliksiz aday", source="el")
    base = ["--vault", str(kasa), "standard-record", SLUG]
    assert main([*base, "--promote", A]) == 2
    assert main([*base, "--promote", A, "--expected-hash", _hash(_line(kasa, "Denemeler.md", A))]) == 0
    assert main([*base, "--promote", "1"]) == 0  # the old way
    assert main([*base, "--promote", "0"]) == 2
    digest = _hash(_line(kasa, "Kart.md", A))
    assert main([*base, "--outcome", "ok", "--diff-note", "Yeni", "--supersedes", A, "--expected-hash", digest]) == 0
    assert A not in _text(kasa, "Kart.md") and "Kimliksiz aday" in _text(kasa, "Kart.md")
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


@pytest.mark.parametrize(
    ("diff", "source"),
    [(f"[{A}] kanıtsız", "x"), ("kimliksiz ders", "ai-asset-studio"), ("kimliksiz ders", "AI Asset Studio 0.216")],
)
def test_aas_lesson_cannot_reach_the_card_as_a_diff_note(kasa, diff, source):
    before = _snapshot(kasa)
    with pytest.raises(ValueError, match="aday olarak ekle"):
        standard_record(kasa, SLUG, outcome="ok", diff_note=diff, source=source)
    assert _snapshot(kasa) == before
    standard_record(kasa, SLUG, outcome="ok", source=source)  # a result without a difference is still recorded


@pytest.mark.parametrize("source", ["", "köy evi", "asset studio", "ai-asset-studiosu değil"])
def test_other_projects_keep_the_diff_note_and_the_number(kasa, source):
    standard_record(kasa, SLUG, outcome="ok", diff_note="Kenar 2 px", source=source)
    standard_record(kasa, SLUG, outcome="ok", diff_note="Kenar 3 px", source=source, supersedes=1)
    standard_add_candidate(kasa, SLUG, "Kalite: kanıtlanmadı ama bizim aday", source="maden")
    standard_promote(kasa, SLUG, 1)
    card = _text(kasa, "Kart.md")
    assert "Kenar 2 px" not in card and "Kenar 3 px" in card and "bizim aday" in card


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Kalite: iyi (bağımsız, kapı).", "Kalite: kanıtlanmadı."),
        ("(bağımsız, kapı)", "(bağımsız, Ev)"),
        ("(bağımsız, kapı)", "(bağımsız, ev); 7/10"),
        ("(bağımsız, kapı)", "(bağımsız, ev) not"),
        ("(bağımsız, kapı)", "(bağımsız, ev) (not)"),
        ("(bağımsız, kapı)", "(bağımsız, )"),
        ("Aile: ev. ", ""),
        ("Geçerli: taş. ", ""),
        ("; geçerli değil: cam", ""),
        (f" {EVIDENCE}", ""),
    ],
)
def test_aas_candidate_without_proof_stays_a_candidate(kasa, old, new):
    line = f"[{A}] Kenarı yumuşat; geçerli değil: cam. {PROOF} {EVIDENCE}"
    assert old in line
    standard_add_candidate(kasa, SLUG, line.replace(old, new), source="ai-asset-studio")
    before = _snapshot(kasa)
    with pytest.raises(ValueError, match="aday olarak kalır"):
        standard_promote(kasa, SLUG, A, expected_hash=_hash(_line(kasa, "Denemeler.md", A)))
    assert _snapshot(kasa) == before


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("bağımsız, kapı", "bağımsız, kule (taş)"),
        ("Kalite: iyi", "Kalite: .glb iyi (7/10)"),
        ("Aile: ev", "Aile: .glb ev (taş)"),
        ("Geçerli: taş", "Geçerli: .glb teslimi v1.2 vb.; ..."),
        ("değil: cam", "değil: .blend teslimi"),
        ("Kaynak: s", "Kaynak: s (köy)"),
        ("Kanıt: runs/a.json", "Kanıt: runs/b c.json sha256 0123456789ab, runs/a.json"),
    ],
)
def test_aas_candidate_with_unusual_but_full_fields_is_promoted(kasa, old, new):
    line = f"[{A}] Kenarı yumuşat; geçerli değil: cam. {PROOF} {EVIDENCE}"
    assert old in line
    standard_add_candidate(kasa, SLUG, line.replace(old, new), source="ai-asset-studio")
    line = _line(kasa, "Denemeler.md", A)
    assert standard_promote(kasa, SLUG, A, expected_hash=_hash(line))["item"] == line and line in _text(kasa, "Kart.md")


def test_repeated_field_names_are_checked_quickly():
    from brain_eleven.vault.standards import _aas_proof_ok

    started = time.perf_counter()
    assert not _aas_proof_ok(f"[{A}] x; geçerli değil: cam. " + PROOF * 2000)
    assert time.perf_counter() - started < 1


def test_aas_lesson_does_not_reach_the_card_as_taste(kasa):
    before = _snapshot(kasa)
    with pytest.raises(ValueError, match="beğeni olarak"):
        standard_record(kasa, SLUG, outcome="ok", source="demirci", verdict="begendi", reason=f"[{A}] şunu yap", soz="eleven-fikir")
    assert _snapshot(kasa) == before
    standard_record(kasa, SLUG, outcome="ok", source="AI Asset Studio köyü", verdict="begendi", reason="sıcak", soz="eleven-fikir")
    assert "sıcak" in _text(kasa, "Kart.md")


def test_aas_candidate_is_not_promoted_by_number_or_without_an_id(kasa):
    _add(kasa, A)
    standard_add_candidate(kasa, SLUG, "Kimliksiz", source="ai-asset-studio")
    before = _snapshot(kasa)
    for number in (1, 2):
        with pytest.raises(ValueError, match="numarayla"):
            standard_promote(kasa, SLUG, number)
    assert _snapshot(kasa) == before


def test_second_promote_and_return_of_a_retired_lesson_are_refused(kasa):
    _add(kasa, A)
    line = _line(kasa, "Denemeler.md", A)
    standard_promote(kasa, SLUG, A, expected_hash=_hash(line))
    before = _snapshot(kasa)
    with pytest.raises(ValueError, match="yok"):
        standard_promote(kasa, SLUG, A, expected_hash=_hash(line))
    assert _snapshot(kasa) == before
    # A newer version that is on the card already may replace the old one.
    _add(kasa, "aas-0123456789 v2", "Yeni hâli")
    v2 = _line(kasa, "Denemeler.md", "aas-0123456789 v2")
    standard_promote(kasa, SLUG, "aas-0123456789 v2", expected_hash=_hash(v2))
    standard_record(kasa, SLUG, outcome="ok", diff_note=v2.split(" · ", 2)[2], supersedes=A, expected_hash=_hash(line))
    assert v2 in _text(kasa, "Kart.md") and A not in _text(kasa, "Kart.md")
    _add(kasa, A)
    before = _snapshot(kasa)
    with pytest.raises(ValueError, match="emekli"):
        standard_promote(kasa, SLUG, A, expected_hash=_hash(_line(kasa, "Denemeler.md", A)))
    assert _snapshot(kasa) == before and line[2:] in _text(kasa, "Denemeler.md")


_RACE = """
import sys, time
from pathlib import Path
from brain_eleven.vault.standards import standard_add_candidate, standard_promote
vault, go, job, ref, digest = sys.argv[1:]
print("hazır", flush=True)
while not Path(go).exists():
    time.sleep(0.002)
try:
    if job == "promote":
        standard_promote(vault, "sis-karti", ref, expected_hash=digest)
    else:
        standard_add_candidate(vault, "sis-karti", f"GERİ ÇEKİLDİ [{ref}]: yanlış.", source="ai-asset-studio")
    print("tamam")
except ValueError:
    print("ret")
"""


@pytest.mark.parametrize("other", ["promote", "withdraw"])
def test_two_processes_at_once_leave_one_clean_result(kasa, tmp_path, other):
    _add(kasa, A)
    line = _line(kasa, "Denemeler.md", A)
    go = tmp_path / "basla"
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    runs = [
        subprocess.Popen([sys.executable, "-c", _RACE, str(kasa), str(go), job, A, _hash(line)], env=env, encoding="utf-8",
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for job in ("promote", other)
    ]
    try:
        for run in runs:
            assert run.stdout.readline().strip() == "hazır", run.stderr.read()
        go.touch()
        out = [run.communicate(timeout=60)[0].strip() for run in runs]
    finally:
        for run in runs:
            run.kill()
    card, trials = _text(kasa, "Kart.md"), _text(kasa, "Denemeler.md")
    if other == "promote":
        assert sorted(out) == ["ret", "tamam"] and card.count(line) == 1 and line not in trials
    else:
        assert out[1] == "tamam" and "GERİ ÇEKİLDİ" in trials
        assert (card.count(line), trials.count(line)) == ((1, 0) if out[0] == "tamam" else (0, 1))
