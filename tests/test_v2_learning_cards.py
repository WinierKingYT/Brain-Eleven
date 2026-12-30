"""B10: six-section standard cards, dated learned differences, supersede/promote, technique mining, tools."""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import dispatch_hook, enqueue_mining_job, init_vault, mine_apply, mine_prepare, note_edit, note_read
from brain_eleven.vault.standards import (
    essence_from_body,
    standard_essence,
    standard_init,
    standard_list,
    standard_promote,
    standard_record,
)

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "mining"
OLD_FOUR = ("Teknikler", "Kaçınılacaklar", "Öğrenilen Farklar", "Kontrol Listesi")

OLD_CARD = """---
title: "Standart: Eski"
type: standard
standard: eski
---
# Standart: Eski

## Referans

- ref.png

## Teknikler

- Eski teknik.

## Kaçınılacaklar

- Eski hata.

## Kontrol Listesi

- [ ] Eski madde.

## Araçlar

- Bir not.

## Öğrenilen Farklar

- (2026-11-01) Eski fark.
"""


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("BRAIN_ELEVEN_MODE", raising=False)


def _split_by_heading(body: str) -> dict[str, str]:
    """What 11 Orchestration does: cut the card at `## ` headings and keep sections by name."""
    out: dict[str, str] = {}
    for chunk in re.split(r"^## ", body, flags=re.MULTILINE)[1:]:
        name, _, rest = chunk.partition("\n")
        out[name.strip()] = rest.strip()
    return out


def _vault(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    return vault


def test_new_card_has_six_sections_and_old_four_headings_split_the_same(tmp_path):
    vault = _vault(tmp_path)
    res = standard_init(vault, "Sahne Işığı", domain="render")
    body = note_read(vault, res["card_path"])["body"]
    for heading in ("Referans", "Teknikler", "Kaçınılacaklar", "Kontrol Listesi", "Doğrulama", "Örnekler", "Araçlar"):
        assert f"\n## {heading}\n" in body
    standard_record(vault, res["slug"], outcome="iyi", diff_note="Yeni fark", source="test")
    new_sections = _split_by_heading(note_read(vault, res["card_path"])["body"])

    old_path = vault / "Bilgi/Standartlar/eski/Kart.md"
    old_path.parent.mkdir(parents=True)
    old_path.write_text(OLD_CARD, encoding="utf-8")
    (old_path.parent / "Denemeler.md").write_text("# Denemeler: Eski\n", encoding="utf-8")
    old_sections = _split_by_heading(note_read(vault, "Bilgi/Standartlar/eski/Kart.md")["body"])
    for name in OLD_FOUR:
        assert name in new_sections and name in old_sections
    assert "Yeni fark" in new_sections["Öğrenilen Farklar"]
    assert old_sections["Kontrol Listesi"] == "- [ ] Eski madde."


def test_essence_adds_verification_and_clips_avoid_list_first(tmp_path):
    vault = _vault(tmp_path)
    path = vault / "Bilgi/Standartlar/dogru/Kart.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\ntitle: Standart\ntype: standard\nstandard: dogru\n---\n# Standart\n\n"
        "## Kaçınılacaklar\n\n" + "".join(f"- Kaçın {i} " + "x" * 60 + "\n" for i in range(10)) + "\n"
        "## Kontrol Listesi\n\n- [ ] Kontrol bir.\n\n"
        "## Doğrulama\n\n- Render al ve referansla yan yana bak.\n",
        encoding="utf-8",
    )
    full = standard_essence(vault, "dogru", max_chars=5000)["text"]
    assert full.index("### Kontrol Listesi") < full.index("### Doğrulama") < full.index("### Kaçınılacaklar")
    small = standard_essence(vault, "dogru", max_chars=400)
    assert small["chars"] <= 400
    assert "Render al" in small["text"] and "Kontrol bir" in small["text"]
    assert small["truncated"]


def test_technique_and_recorded_difference_reach_the_next_job(tmp_path):
    """The loop: a technique taken from the example and a difference recorded after a trial are given to the next agent."""
    vault = _vault(tmp_path)
    slug = standard_init(vault, "Karakter Model", domain="karakter", tags=["npc", "model"])["slug"]
    rel = f"Bilgi/Standartlar/{slug}/Kart.md"
    note = note_read(vault, rel)
    head, tail = note["body"].split("## Kaçınılacaklar", 1)
    body = head.split("## Teknikler")[0] + (
        "## Teknikler\n\n- **Baş büyük.** Baş boyun 1.5 katı geniş. Neden: uzaktan okunur.\n  Ek satır.\n\n## Kaçınılacaklar"
    ) + tail
    note_edit(vault, rel, expected_hash=note["sha256"], body=body)
    for i in range(7):
        standard_record(vault, slug, outcome="ok", diff_note=f"Fark no {i}", source="deneme")

    text = standard_essence(vault, slug, max_chars=2000)["text"]
    assert "- **Baş büyük.** Baş boyun 1.5 katı geniş.\n" in text and "Neden:" not in text
    assert text.index("- Fark no 6") < text.index("- Fark no 2")  # newest first, without date and source
    assert "Fark no 1" not in text and "deneme" not in text

    out = dispatch_hook(vault, "claude", "UserPromptSubmit", {"session_id": "s1", "prompt": "yeni bir npc karakter yap"})
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "Baş boyun 1.5 katı geniş." in ctx and "Fark no 6" in ctx
    assert f"`standard-record {slug} --outcome" in ctx and len(ctx) <= 1200


def test_experiment_card_keeps_the_limit_of_a_mixed_trial(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    slug = standard_init(vault, "Avlu", project="Alpha")["slug"]
    trial = (
        "Sahne, kamera ve cihaz aynı. Üçgen sayısı ve doku boyutu değişti. "
        "Kare süresi 20 ms iken 14 ms oldu. Geçerli değil: Tek değişkene bağlanamaz."
    )
    standard_record(vault, slug, outcome="ok", diff_note=trial, source="Deneme günlüğü")
    assert trial in standard_essence(vault, slug, max_chars=1200)["text"]


def test_essence_long_difference_does_not_silence_the_other_sections():
    checklist = "".join(f"- [ ] Madde {i} " + "k" * 85 + "\n" for i in range(6))
    body = (
        f"## Kontrol Listesi\n\n{checklist}\n## Doğrulama\n\n- Render al.\n\n## Teknikler\n\n- Baş büyük.\n\n"
        "## Kaçınılacaklar\n\n- Kopya.\n\n## Öğrenilen Farklar\n\n- 2026-12-01 · a · Kısa fark.\n"
        "- 2026-12-02 · b · " + "uzun " * 200 + "\n"
    )
    text = essence_from_body(body, "kart", max_chars=1200)
    assert len(text) <= 1200
    for part in ("uzun uzun", "Kısa fark.", "Render al.", "Baş büyük.", "Kopya."):
        assert part in text


@pytest.mark.parametrize(
    ("technique", "expected"),
    [
        ("1. Baş 1.5 kat. Neden: okunur.\n2. Kol 2 kat.", ["1. Baş 1.5 kat.", "2. Kol 2 kat."]),
        ("- 1. Baş büyük. İkinci.", ["- 1. Baş büyük."]),
        ("- Köşe 12. Gövde ince.", ["- Köşe 12."]),
        ("- Örn. Roblox'ta baş 1.5 kat. Neden: okunur.", ["- Örn. Roblox'ta baş 1.5 kat."]),
        ("- Pah vb. Kenarlar 2 mm. Sonra bak.", ["- Pah vb. Kenarlar 2 mm."]),
        ("- 3 renk. **Neden:** okunur.", ["- 3 renk."]),
        ("- **Önce ölç.** Sonra çiz. En son boya.", ["- **Önce ölç.** Sonra çiz."]),
        ("- parola:\n  hunter2Xy9!\n- Kol ince.", ["- Kol ince."]),
    ],
)
def test_essence_technique_first_sentence(technique, expected):
    text = essence_from_body(f"## Teknikler\n\n{technique}\n", "kart")
    assert text.splitlines()[1:-1] == expected


def test_supersedes_moves_item_to_trials_without_deleting(tmp_path):
    vault = _vault(tmp_path)
    slug = standard_init(vault, "Kesim")["slug"]
    standard_record(vault, slug, outcome="ok", diff_note="Kenar 2 px", source="ilk")
    standard_record(vault, slug, outcome="ok", diff_note="Gölge yumuşak", source="ikinci")
    res = standard_record(vault, slug, outcome="ok", diff_note="Kenar 3 px", source="üçüncü", supersedes=1)
    assert "Kenar 2 px" in res["superseded"]
    card = _split_by_heading(note_read(vault, f"Bilgi/Standartlar/{slug}/Kart.md")["body"])
    learned = card["Öğrenilen Farklar"]
    assert "Kenar 2 px" not in learned and "~~" not in learned
    lines = learned.splitlines()
    assert lines[0].endswith("· ikinci · Gölge yumuşak") and lines[1].endswith("· üçüncü · Kenar 3 px")
    assert re.match(r"^- \d{4}-\d{2}-\d{2} · ", lines[0])
    trials = note_read(vault, f"Bilgi/Standartlar/{slug}/Denemeler.md")["body"]
    retired = _split_by_heading(trials)["Eskiyen Farklar"]
    assert "Kenar 2 px" in retired and "yerine: Kenar 3 px" in retired
    assert standard_list(vault)["standards"][0]["trials_count"] == 3

    with pytest.raises(ValueError):
        standard_record(vault, slug, outcome="ok", diff_note="x", supersedes=9)
    with pytest.raises(ValueError):
        standard_record(vault, slug, outcome="ok", supersedes=1)


def test_technique_goes_to_candidates_and_promote_moves_it_to_card(tmp_path):
    vault = _vault(tmp_path)
    slug = standard_init(vault, "Veritabanı Havuzu")["slug"]
    card_before = note_read(vault, f"Bilgi/Standartlar/{slug}/Kart.md")["sha256"]
    job = enqueue_mining_job(
        vault,
        {"session_id": "tech-s1", "transcript_path": str(FIXTURES_DIR / "claude_session.jsonl")},
        project="Alpha",
        client="claude",
    )["job"]["job_id"]
    mine_prepare(vault, client="claude", job_id=job)
    plan = tmp_path / "items.json"
    plan.write_text(
        json.dumps(
            [
                {
                    "kind": "technique",
                    "title": "WAL ile busy_timeout",
                    "body": "Havuzda WAL kipi yanında busy_timeout 5000ms ver.",
                    "project": "Alpha",
                    "evidence": "WAL kipi yanında busy_timeout 5000ms ayarlamak kilitleme hatasını önledi.",
                    "confidence": "high",
                    "standard": slug,
                }
            ]
        ),
        encoding="utf-8",
    )
    res = mine_apply(vault, job_id=job, file_path=plan, client="claude")
    assert res["candidates"] and res["created"] == []
    assert note_read(vault, f"Bilgi/Standartlar/{slug}/Kart.md")["sha256"] == card_before
    trials = _split_by_heading(note_read(vault, f"Bilgi/Standartlar/{slug}/Denemeler.md")["body"])
    assert "WAL ile busy_timeout" in trials["Aday Farklar"]

    promoted = standard_promote(vault, slug, 1)
    assert promoted["status"] == "PROMOTED"
    card = _split_by_heading(note_read(vault, f"Bilgi/Standartlar/{slug}/Kart.md")["body"])
    assert "WAL ile busy_timeout" in card["Öğrenilen Farklar"]
    trials = _split_by_heading(note_read(vault, f"Bilgi/Standartlar/{slug}/Denemeler.md")["body"])
    assert "WAL ile busy_timeout" not in trials.get("Aday Farklar", "")
    with pytest.raises(ValueError):
        standard_promote(vault, slug, 1)


def test_standard_list_tools_field_keeps_old_fields(tmp_path, capsys):
    vault = _vault(tmp_path)
    slug = standard_init(vault, "Model Kontrol")["slug"]
    card = vault / f"Bilgi/Standartlar/{slug}/Kart.md"
    text = card.read_text(encoding="utf-8").replace(
        "## Araçlar\n\n", "## Araçlar\n\n- `tools/render_kontrol.py` — render alıp referansla yan yana koyar\n"
    )
    card.write_text(text, encoding="utf-8")
    (vault / f"Bilgi/Standartlar/{slug}/Araçlar/olc.py").write_text('"""Üçgen sayısını ölçer."""\n', encoding="utf-8")
    assert main(["--vault", str(vault), "standard-list", "--json"]) == 0
    item = json.loads(capsys.readouterr().out)["standards"][0]
    for key in ("slug", "title", "domain", "project", "tags", "reference", "validity", "card_path", "trials_path",
                "trials_count", "tools_count", "paths", "description"):
        assert key in item
    assert item["tools"] == [
        {"path": "tools/render_kontrol.py", "description": "render alıp referansla yan yana koyar", "source": "card"},
        {"path": f"Bilgi/Standartlar/{slug}/Araçlar/olc.py", "description": "Üçgen sayısını ölçer.", "source": "vault"},
    ]


def test_cli_promote_and_supersede_flags(tmp_path, capsys):
    vault = _vault(tmp_path)
    slug = standard_init(vault, "Ses")["slug"]
    assert main(["--vault", str(vault), "standard-record", slug, "--outcome", "ok", "--diff-note", "A", "--source", "s"]) == 0
    assert main(["--vault", str(vault), "standard-record", slug, "--outcome", "ok", "--diff-note", "B", "--supersedes", "1"]) == 0
    capsys.readouterr()
    assert main(["--vault", str(vault), "standard-record", slug]) == 2
    assert main(["--vault", str(vault), "standard-record", slug, "--promote", "1"]) == 2
    capsys.readouterr()
    assert main(["--vault", str(vault), "contract"]) == 0
    out = capsys.readouterr().out
    assert "--supersedes" in out and "--promote" in out


def test_promote_and_supersede_keep_every_line_and_a_refused_card_keeps_the_candidate(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    standard_init(vault, "Sis Kartı")
    folder = vault / "Bilgi" / "Standartlar" / "sis-karti"
    card, trials = folder / "Kart.md", folder / "Denemeler.md"
    trials.write_text(trials.read_text(encoding="utf-8") + "\n## Aday Farklar\n\n- Sis kullan\n  Neden: ufuk\n- İkinci aday\n", encoding="utf-8")
    standard_promote(vault, "sis-karti", 1)
    assert "- Sis kullan\n  Neden: ufuk" in card.read_text(encoding="utf-8")
    assert "Neden: ufuk" not in trials.read_text(encoding="utf-8")
    standard_record(vault, "sis-karti", outcome="ok", diff_note="Sis yok", supersedes=1)
    assert "Neden: ufuk" in trials.read_text(encoding="utf-8")

    before = trials.read_bytes()
    with pytest.raises(ValueError):
        standard_record(vault, "sis-karti", outcome="ok", diff_note="x", supersedes=99)
    card.write_text(card.read_text(encoding="utf-8") + "\npassword: " + "Kedi" + "1234xyz\n", encoding="utf-8")
    with pytest.raises(ValueError):
        standard_promote(vault, "sis-karti", 1)
    assert trials.read_bytes() == before


def test_promote_again_after_a_crash_does_not_double_the_item(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    standard_init(vault, "Sis Kartı")
    folder = vault / "Bilgi" / "Standartlar" / "sis-karti"
    card, trials = folder / "Kart.md", folder / "Denemeler.md"
    trials.write_text(trials.read_text(encoding="utf-8") + "\n## Aday Farklar\n\n- Sis kullan\n  Neden: ufuk\n", encoding="utf-8")
    before = trials.read_bytes()
    standard_promote(vault, "sis-karti", 1)
    trials.write_bytes(before)  # the crash: the card was written, the candidate was not removed
    standard_promote(vault, "sis-karti", 1)
    assert card.read_text(encoding="utf-8").count("Sis kullan") == 1
    assert "Sis kullan" not in trials.read_text(encoding="utf-8")


def test_trial_of_a_private_standard_stays_out_of_the_daily_note(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    standard_init(vault, "Maaş Kartı")
    card = vault / "Bilgi/Standartlar/maas-karti/Kart.md"
    text = card.read_text(encoding="utf-8")
    card.write_text(re.sub(r"(?m)^visibility:.*\n", "", text).replace("---\n", "---\nvisibility: Private\n", 1), encoding="utf-8")
    for path in (vault / "Günlük").glob("*.md"):
        path.unlink()
    res = standard_record(vault, "maas-karti", outcome="gizli sonuç")
    assert res["status"] == "RECORDED" and "daily_note" not in res
    assert not any("maas-karti" in p.read_text(encoding="utf-8") for p in (vault / "Günlük").glob("*.md"))


def test_supersede_that_dies_keeps_the_old_item_and_a_retry_retires_no_other(tmp_path, monkeypatch):
    from brain_eleven.vault import standards

    vault = tmp_path / "kasa"
    init_vault(vault)
    standard_init(vault, "Sis Kartı")
    folder = vault / "Bilgi" / "Standartlar" / "sis-karti"
    card, trials = folder / "Kart.md", folder / "Denemeler.md"
    for diff in ("Birinci", "İkinci"):
        standard_record(vault, "sis-karti", outcome="ok", diff_note=diff)
    real = standards.note_edit
    dies = {"before": False}

    def edit(root, rel, **kw):
        if rel.endswith("Kart.md") and dies["before"]:
            raise RuntimeError("öldü")
        res = real(root, rel, **kw)
        if rel.endswith("Kart.md"):
            raise RuntimeError("öldü")
        return res

    def items(path, heading):
        return [ln for ln in standards._section_lines(path.read_text(encoding="utf-8"), heading) if ln.startswith("- ")]

    monkeypatch.setattr(standards, "note_edit", edit)
    for before in (True, False):  # dies before, then right after the card is written
        dies["before"] = before
        with pytest.raises(RuntimeError):
            standard_record(vault, "sis-karti", outcome="ok", diff_note="Yeni", supersedes=1)
        assert len(items(trials, "Eskiyen Farklar")) == 1 and "Birinci" in items(trials, "Eskiyen Farklar")[0]
    monkeypatch.setattr(standards, "note_edit", real)
    assert "1. maddeye dokunulmadı" in standard_record(vault, "sis-karti", outcome="ok", diff_note="Yeni", supersedes=1)["warning"]
    assert [ln.split(" · ")[2] for ln in items(card, "Öğrenilen Farklar")] == ["İkinci", "Yeni"]
    assert len(items(trials, "Eskiyen Farklar")) == 1


def test_verdict_keeps_whose_word_the_reason_is_and_reaches_the_essence(tmp_path):
    from brain_eleven.vault import standards

    vault = tmp_path / "kasa"
    init_vault(vault)
    slug = standard_init(vault, "NPC Kartı")["slug"]
    rel = f"Bilgi/Standartlar/{slug}/Kart.md"

    def taste():
        return [ln for ln in standards._section_lines(note_read(vault, rel)["body"], "Eleven'ın Beğenisi") if ln[:2] == "- "]

    standard_record(vault, slug, outcome="ilk", source="postacı", verdict="begenmedi", reason="kalabalık", soz="eleven-fikir")
    standard_record(vault, slug, outcome="ilk", source="balıkçı", verdict="begendi")
    standard_record(vault, slug, outcome="ilk", source="demirci", verdict="begendi", reason="siluet güçlü")
    assert [ln.split(" · ", 1)[1] for ln in taste()] == [
        "beğenmedi · postacı · Eleven: kalabalık",
        "beğendi · balıkçı · nedenini söylemedi",
        "beğendi · demirci · nedenini söylemedi (ajanın tahmini: siluet güçlü)",
    ]
    # an agent's own word is a guess too; a new verdict on the same work replaces the old line
    standard_record(vault, slug, outcome="düzeldi", source="Postacı", verdict="begendi", reason="sade", soz="ajan")
    assert len(taste()) == 3 and taste()[-1].endswith("beğendi · Postacı · nedenini söylemedi (ajanın tahmini: sade)")
    log = note_read(vault, f"Bilgi/Standartlar/{slug}/Denemeler.md")["body"]
    assert "**Beğeni:** beğenmedi · postacı · Eleven: kalabalık" in log
    text = standard_essence(vault, slug)["text"]
    assert "### Eleven'ın Beğenisi (örnek, kural değil)\n- beğendi · Postacı\n- beğendi · demirci\n" in text
    assert "tahmini" not in text
    # one verdict never becomes a rule
    card = _split_by_heading(note_read(vault, rel)["body"])
    assert "Postacı" not in card["Teknikler"] + card["Kontrol Listesi"]
    ctx = dispatch_hook(
        vault, "claude", "UserPromptSubmit", {"session_id": "s1", "cwd": str(tmp_path), "prompt": "yeni bir npc kartı hazırla"}
    )["hookSpecificOutput"]["additionalContext"]
    assert "beğendi · balıkçı" in ctx and "--verdict begendi|begenmedi" in ctx


@pytest.mark.parametrize(
    "extra",
    [
        {"verdict": "guzel", "source": "x"},
        {"verdict": "begendi"},
        {"reason": "sade"},
        {"verdict": "begendi", "source": "x", "soz": "eleven-fikir"},
        {"verdict": "begendi", "source": "x", "reason": "sade", "soz": "eleven"},
    ],
)
def test_verdict_refuses_incomplete_input_before_writing(tmp_path, extra):
    vault = tmp_path / "kasa"
    init_vault(vault)
    slug = standard_init(vault, "NPC Kartı")["slug"]
    before = note_read(vault, f"Bilgi/Standartlar/{slug}/Denemeler.md")["sha256"]
    with pytest.raises(ValueError):
        standard_record(vault, slug, outcome="ilk", **extra)
    assert note_read(vault, f"Bilgi/Standartlar/{slug}/Denemeler.md")["sha256"] == before


def test_a_verdict_without_his_reason_keeps_the_reason_eleven_gave(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    slug = standard_init(vault, "NPC Kartı")["slug"]

    def record(**kw):
        standard_record(vault, slug, outcome="x", source="postacı", **kw)
        body = note_read(vault, f"Bilgi/Standartlar/{slug}/Kart.md")["body"]
        return [ln for ln in body.splitlines() if " · postacı · " in ln]

    record(verdict="begendi", reason="yüzü sade · renkler az", soz="eleven-fikir")
    for extra in ({}, {"reason": "renk"}):
        lines = record(verdict="begendi", **extra)
        assert len(lines) == 1 and lines[0].endswith("beğendi · postacı · Eleven: yüzü sade · renkler az")
    # a changed mind does not carry the old reason over
    lines = record(verdict="begenmedi")
    assert len(lines) == 1 and lines[0].endswith("beğenmedi · postacı · nedenini söylemedi")
    with pytest.raises(ValueError, match="too long"):
        record(verdict="begendi", reason="a" * 301)
