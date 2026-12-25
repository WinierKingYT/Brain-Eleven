"""Paket 2: open topics and handoff decisions never disappear silently into ``Arşiv/``."""

from __future__ import annotations

from datetime import date, timedelta
import json

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import (
    build_query_context,
    companion_compact,
    dispatch_hook,
    init_vault,
    note_create,
    note_edit,
    note_read,
)
from brain_eleven.vault import compact as compact_mod

THREADS = "Companion/Threads.md"
CARDS = "Companion/Last-Session.md"
OLD = "2026-10-01"


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    root = tmp_path / "kasa"
    init_vault(root)
    return root


def _append(vault, rel, text, **fm):
    cur = note_read(vault, rel)
    note_edit(vault, rel, expected_hash=cur["sha256"], append=text, frontmatter_updates=fm or None)


def _body(vault, rel):
    return note_read(vault, rel)["body"]


def _all(vault):
    return {p.relative_to(vault).as_posix(): p.read_bytes() for p in vault.rglob("*.md")}


def _start(vault, sid="s"):
    out = dispatch_hook(vault, "claude", "SessionStart", {"session_id": sid, "cwd": ""})
    return (out.get("hookSpecificOutput") or {}).get("additionalContext", "")


def _cards(first_card, count=4):
    """The first card is old enough to be archived; the last two stay."""
    rest = [f"## 2026-12-0{n} · Kart\n" + "dolgu " * 200 for n in range(1, count)]
    return "\n\n".join([first_card, *rest])


def test_thirty_open_topics_stay_and_one_line_warns(vault):
    fresh = date.today().isoformat()
    topics = [f"## {OLD if n < 12 else fresh} · Konu {n:02d}\n" + "bekliyor " * 14 for n in range(30)]
    _append(vault, THREADS, "\n\n".join(topics))
    before = _all(vault)
    ctx = _start(vault)
    assert _body(vault, THREADS).count("· Konu ") == 30
    assert not list((vault / "Arşiv").glob("*Threads*"))
    warnings = [ln for ln in ctx.splitlines() if "sınırı aşıyor" in ln]
    assert len(warnings) == 1 and "30 açık konu var, 12 tanesi 14 gündür" in warnings[0]
    assert companion_compact(vault)["open_topics"] == [{"source": THREADS, "open": 30}]
    assert _all(vault) == before


def test_plain_checkbox_file_moves_only_ticked_items(vault):
    items = [f"- [{'x' if n % 3 == 0 else ' '}] {OLD} iş {n:02d} " + "ayrıntı " * 14 + f"\n  devam {n:02d}" for n in range(30)]
    _append(vault, THREADS, "\n".join(items))
    ctx = _start(vault)
    body, arch = _body(vault, THREADS), _body(vault, "Arşiv/Threads-2026-10.md")
    for n in range(30):
        assert (f"iş {n:02d} " in body, f"devam {n:02d}" in body) == ((n % 3 != 0,) * 2)
        assert (f"iş {n:02d} " in arch) == (n % 3 == 0)
    assert "20 açık konu var, 20 tanesi" in ctx
    after = _all(vault)
    companion_compact(vault)
    assert _all(vault) == after


CLOSED = [
    "## T\n**Durum:** kapandı",
    "## T\nmetin\n- **Durum**: Bitti. (2026-12-01)",
    "## T\n**Durum:** İptal 2026-12-01.",
    "## Kapananlar\n\n### T\nbitti",
    "## Kapananlar\n- iş AA\n\nserbest BB",
    "  ## T\n**Durum:** kapandı",
    "   ## Kapananlar\n- iş",
    "## T\n**Durum:** kapandı\n\n### Alt\nmetin",
]
OPEN = [
    "## T\n**Durum:** iptal edilmedi",
    "## T\n**Durum:** kapandı ama yeniden bakılacak",
    "## T\n**Durum:** kapandı, 2 iş kaldı",
    "## T\n**Durum:** kapandı | bitti | iptal",
    "## T\n**Durum:** açık, kapandı sanıldı",
    "## T\n**Durum:** kapandı\n**Durum:** açık",
    "## T\n**Durum:** bitti\n**Durum:** bitti",
    "## T\n**Durum:** kapandı\n- [ ] ama bu kaldı",
    "## T\n**Durum:** kapandı\n> - [ ] alıntıda kalan",
    "## T\n**Durum:** kapandı\n\n### Alt\n**Durum:** açık",
    "## T\n#### Alt\n**Durum:** kapandı",
    "## T\n- adım\n  - **Durum:** kapandı",
    "## T\n- adım\n  - alt\n**Durum:** kapandı",
    "## T\nBanka cevabında **Durum:** kapandı",
    "## T\n`**Durum:** kapandı`",
    "## T\n`örnek\n**Durum:** kapandı\nsatırı`",
    "## T\n> **Durum:** kapandı",
    "## T\n<!-- örnek:\n**Durum:** kapandı\n-->",
    "## T\n```\n**Durum:** kapandı\n```",
    "## T\n- adım\n    ```\n**Durum:** kapandı\n    ```",
    "## T\n**Durum:** kapandı\n```\nkapanmamış\n\n## T2\nsürüyor",
    "## Açık işler\n- [x] bitti\n- [ ] sürüyor",
    "## Açık işler\n- [x] araştırıldı",
    "## Aktif\n**Durum:** açık\n### T\n**Durum:** kapandı",
    "## Kapananlar\n\n### T\n- [ ] kaldı",
    "## Kapananlar\n\n### T\n**Durum:** açık",
    "## Kapananlar neden taşınıyor T",
    "- [x] T\n  - [ ] alt iş",
    "- [x] T\nhemen altındaki satır",
    "```\n- [x] T\n```",
    "### T\n- [x] adım",
]


@pytest.mark.parametrize("topic, closed", [(t, True) for t in CLOSED] + [(t, False) for t in OPEN])
def test_what_counts_as_closed(vault, topic, closed):
    # The big open topic comes first: an unclosed fence must not hide it.
    _append(vault, THREADS, topic + "\n\n" if topic[0] in "-`" else "")
    _append(vault, THREADS, "## Uzun açık konu\n" + "bekliyor " * 400 + "\n\n" + ("" if topic[0] in "-`" else topic))
    before = _body(vault, THREADS)
    res = companion_compact(vault)
    if not closed:
        assert (res["status"], _body(vault, THREADS)) == ("UNCHANGED", before)
        return
    assert topic not in _body(vault, THREADS) and _body(vault, res["archived_files"][0]).endswith(topic.lstrip() + "\n")
    after = _all(vault)
    assert main(["--vault", str(vault), "companion-compact", "--kurtar", "--uygula"]) == 0
    assert _all(vault) == after


def test_h3_topics_close_one_by_one_when_there_is_no_h2(vault):
    _append(vault, THREADS, "### A\n**Durum:** kapandı\n\n### B\n" + "bekliyor " * 400)
    companion_compact(vault)
    assert "### A" not in _body(vault, THREADS) and "### B" in _body(vault, THREADS)


def test_archived_decision_is_found_and_open_point_moves_to_threads(vault):
    card = (
        f"## {OLD} · Oyun\n- **Karar:** Kayıt formatı için MessagePack\n  kullanılacak\n**Açık:** Bulut kaydı fiyatı sorulacak\n"
        "- **Açık:** yok\n```\n**Karar:** kod bloğundaki sahte karar\n**Açık:** kod bloğundaki sahte konu\n```\n" + "dolgu " * 200
    )
    note_create(vault, "Projeler/Oyun/Last-Session.md", _cards(card), frontmatter={"type": "session_card", "project": "Oyun"})
    companion_compact(vault)
    decisions = note_read(vault, "Projeler/Oyun/Kararlar.md")
    link = f"({OLD}, [[Arşiv/Oyun-Last-Session-2026-10|arşiv]])"
    assert f"- Kayıt formatı için MessagePack kullanılacak {link}\n" in decisions["body"]
    assert "soz" not in decisions["frontmatter"] and "Söz" not in decisions["body"]
    threads = _body(vault, "Projeler/Oyun/Threads.md")
    assert threads.count("- [ ] ") == 1 and f"- [ ] Bulut kaydı fiyatı sorulacak {link}" in threads
    assert "sahte" not in decisions["body"] + threads
    found = build_query_context(vault, "MessagePack kayıt formatı kararı", project="Oyun")
    assert "MessagePack" in json.dumps(found, ensure_ascii=False)
    assert "Projeler/Oyun/Kararlar.md" in json.dumps(found, ensure_ascii=False)
    after = _all(vault)
    assert companion_compact(vault)["status"] == "UNCHANGED"
    assert _all(vault) == after


@pytest.mark.parametrize(
    "line, note_soz, expected",
    [
        ("**Söz:** eleven-karar", None, " · Söz: Eleven'ın kararı"),
        ("- Söz: ajanın çıkarımı", "eleven-karar", " · Söz: ajanın çıkarımı"),
        ("", "eleven-fikir", " · Söz: Eleven'ın fikri"),
        ("", None, ""),
        ("**Söz:** belki Eleven", "eleven-karar", ""),
        ("- **Karar:** B\n  - Söz: eleven-karar", None, ""),
    ],
)
def test_soz_comes_from_the_card_and_is_never_guessed(vault, line, note_soz, expected):
    fm = {"soz": note_soz} if note_soz else {}
    _append(vault, CARDS, _cards(f"## {OLD}\n**Karar:** A\n{line}\n\n" + "dolgu " * 200), **fm)
    companion_compact(vault)
    assert f"- A{expected} ({OLD}, " in _body(vault, "Companion/Kararlar.md")


def test_every_failed_write_step_loses_nothing_and_rerun_adds_no_duplicate(vault, monkeypatch):
    card = f"## {OLD} · Genel\n**Karar:** Port 8123 olacak\n**Açık:** Yedek diski alınacak\n" + "dolgu " * 200
    _append(vault, CARDS, _cards(card))
    _append(vault, THREADS, "- [ ] eski iş")
    order = []
    real = {"note_create": compact_mod.note_create, "note_edit": compact_mod.note_edit}
    steps = ["Arşiv/Last-Session-2026-10.md", "Companion/Kararlar.md", THREADS, CARDS]
    for failing in steps:

        def wrap(name):
            def call(root, rel, *args, **kwargs):
                order.append(rel)
                if rel == failing:
                    raise RuntimeError("kesildi")
                return real[name](root, rel, *args, **kwargs)

            return call

        order.clear()
        for name in real:
            monkeypatch.setattr(compact_mod, name, wrap(name))
        with pytest.raises(RuntimeError, match="kesildi"):
            companion_compact(vault)
        assert order[-1] == failing and card.strip() in _body(vault, CARDS)
    monkeypatch.undo()
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(vault.parent / "state"))
    assert companion_compact(vault)["status"] == "COMPACTED"
    assert card.strip() not in _body(vault, CARDS)
    assert _body(vault, steps[0]).count(card.strip()) == 1
    assert _body(vault, steps[1]).count("Port 8123") == 1
    assert _body(vault, THREADS).count("Yedek diski") == 1 and "- [ ] eski iş\n- [ ] Yedek" in _body(vault, THREADS)
    after = _all(vault)
    assert companion_compact(vault)["status"] == "UNCHANGED"
    assert _all(vault) == after


def test_closed_topic_survives_a_failed_prune(vault, monkeypatch):
    closed = [f"## Kapananlar\n- {OLD} iş AA\n\nserbest BB", "- [x] ufak iş"]
    _append(vault, THREADS, f"{closed[1]}\n\n## Açık konu\n" + "bekliyor " * 400 + "\n\n" + closed[0])
    real = compact_mod.note_edit

    def fail(root, rel, **kwargs):
        if rel == THREADS:
            raise RuntimeError("kesildi")
        return real(root, rel, **kwargs)

    monkeypatch.setattr(compact_mod, "note_edit", fail)
    with pytest.raises(RuntimeError):
        companion_compact(vault)
    monkeypatch.setattr(compact_mod, "note_edit", real)
    companion_compact(vault)
    archived = "".join(p.read_text(encoding="utf-8") for p in (vault / "Arşiv").glob("Threads-*.md"))
    assert archived.count("iş AA") == archived.count("serbest BB") == archived.count("- [x] ufak iş") == 1
    assert "iş AA" not in _body(vault, THREADS)


def test_private_card_never_reaches_a_public_note(vault):
    _append(vault, CARDS, _cards(f"## {OLD}\n**Karar:** GIZLIKARAR\n**Açık:** GIZLIKONU\n" + "dolgu " * 200), visibility="private")
    companion_compact(vault)
    holders = [p for p in vault.rglob("*.md") if "GIZLI" in p.read_text(encoding="utf-8")]
    assert len(holders) == 3
    for path in holders:
        assert note_read(vault, path.relative_to(vault).as_posix())["frontmatter"]["visibility"] == "private"
    assert "GIZLI" not in _start(vault)


def test_secret_looking_line_skips_its_file_only(vault):
    path = vault / CARDS
    secret = "**Karar:** api_key = abcd1234efgh5678ijkl"
    path.write_text(path.read_text(encoding="utf-8") + "\n" + _cards(f"## {OLD}\n{secret}\n" + "dolgu " * 200), encoding="utf-8")
    before = path.read_bytes()
    _append(vault, THREADS, "- [x] bitti\n- [ ] sürüyor " + "x " * 1600)
    res = companion_compact(vault)
    assert [s["source"] for s in res["skipped"]] == [CARDS]
    assert path.read_bytes() == before
    assert not list((vault / "Arşiv").glob("Last-Session*")) and not (vault / "Companion/Kararlar.md").exists()
    assert "- [x] bitti" not in _body(vault, THREADS)


def test_open_point_is_not_put_under_a_closed_heading_or_into_an_open_fence(vault):
    _append(vault, CARDS, _cards(f"## {OLD}\n**Açık:** Fiyat sorulacak\n" + "dolgu " * 200))
    _append(vault, THREADS, "## Konu\nsürüyor\n\n## Kapananlar\n- eski\n\n```\nkapanmamış blok")
    companion_compact(vault)
    body = _body(vault, THREADS)
    assert "kapanmamış blok\n```\n\n## Açık kalanlar\n\n- [ ] Fiyat sorulacak" in body


def _old_archive(vault, rel, body, source):
    note_create(vault, rel, body, frontmatter={"title": "Arşiv", "type": "archive", "source": source}, allow_similar=True)


def test_kurtar_lists_then_restores_once(vault, capsys):
    _old_archive(
        vault,
        "Arşiv/Threads-2026-10.md",
        f"# Threads-2026-10\n\n## {OLD} · Açık konu\nmetin\n- [ ] adım\n\n## {OLD} · Biten\n**Durum:** kapandı\n\n"
        f"## {OLD} · Zaten var\nmetin\n- [ ] adım\n\n## Kapananlar\n- eski iş\n\n## {OLD} · Sonra kapandı\nmetin",
        THREADS,
    )
    _old_archive(vault, "Arşiv/Threads-2026-11.md", f"# Threads-2026-11\n\n## {OLD} · Sonra kapandı\n**Durum:** bitti\nmetin", THREADS)
    _old_archive(vault, "Arşiv/Yok-Threads-2026-10.md", "# Yok\n\n## Kayıp proje\nmetin", "Projeler/Yok/Threads.md")
    _append(vault, THREADS, f"## {OLD} · Zaten var\nmetin\nsonradan eklenen\n- [x] adım\n\n## Kapananlar\n- son")
    before = _all(vault)

    def run(*flags):
        assert main(["--vault", str(vault), "companion-compact", *flags]) == 0
        return json.loads(capsys.readouterr().out)

    listed = run("--kurtar")
    assert [t["title"] for t in listed["topics"]] == [f"{OLD} · Açık konu"] and listed["status"] == "LISTED"
    assert {t["title"] for t in listed["already_present"]} == {f"{OLD} · Zaten var", f"{OLD} · Sonra kapandı"}
    assert listed["unplaced"] == ["Arşiv/Yok-Threads-2026-10.md"]
    assert _all(vault) == before
    assert run("--kurtar", "--uygula")["restored"] == 1
    assert _body(vault, THREADS).endswith(f"- son\n\n## {OLD} · Açık konu\nmetin\n- [ ] adım\n")
    after = _all(vault)
    again = run("--kurtar", "--uygula")
    assert (again["status"], again["found"]) == ("UNCHANGED", 0)
    assert _all(vault) == after
    assert main(["--vault", str(vault), "companion-compact", "--uygula"]) == 2
    assert _all(vault) == after


def test_kurtar_does_not_leak_a_private_archive(vault, capsys):
    note_create(
        vault,
        "Arşiv/Threads-2026-10-gizli.md",
        "# A\n\n## GIZLI konu\nmetin",
        frontmatter={"type": "archive", "source": THREADS, "visibility": "private"},
    )
    assert main(["--vault", str(vault), "companion-compact", "--kurtar", "--uygula"]) == 0
    assert "GIZLI" not in capsys.readouterr().out and "GIZLI" not in _body(vault, THREADS)
    assert note_read(vault, "Companion/Threads-gizli.md")["frontmatter"]["visibility"] == "private"


def test_undated_topics_count_from_the_file_date():
    body = "- [ ] a\n- [ ] b 2099-01-01\n## Konu\nmetin\n"
    today = date.today()
    assert compact_mod.open_topic_counts(body, today) == (3, 0)
    assert compact_mod.open_topic_counts(body, today - timedelta(days=14)) == (3, 3)


def test_broken_compaction_never_stops_the_session(vault, monkeypatch):
    _append(vault, THREADS, "- [x] a\n- [ ] sürüyor " + "x " * 1600)
    monkeypatch.setattr("brain_eleven.vault.hooks.companion_compact", lambda *a, **k: 1 / 0)
    assert "sürüyor" in _start(vault)


def _kurtar(vault, capsys, *flags):
    assert main(["--vault", str(vault), "companion-compact", "--kurtar", *flags]) == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    "archived, live",
    [
        ("## Genel\nKAYIP iş", "## Genel\nbaşka iş"),  # same title, different text
        ("##\nKAYIP iş", ""),  # empty heading
        ("- KAYIP iş", "## Konu\nmetin"),
        ("### KAYIP iş\nmetin", "## Konu\nmetin"),
        ("## KAYIP iş\n```\nkapanmamış", "## Konu\nmetin"),
    ],
)
def test_kurtar_restores_exactly_once(vault, capsys, archived, live):
    _old_archive(vault, "Arşiv/Threads-2026-10.md", f"# Threads-2026-10\n\n{archived}", THREADS)
    if live:
        _append(vault, THREADS, live)
    assert (_kurtar(vault, capsys)["found"], _kurtar(vault, capsys, "--uygula")["restored"]) == (1, 1)
    assert _body(vault, THREADS).count("KAYIP iş") == 1 and live in _body(vault, THREADS)
    after = _all(vault)
    assert _kurtar(vault, capsys, "--uygula")["found"] == 0
    assert _all(vault) == after


@pytest.mark.parametrize(
    "field, lines",
    [
        ("**Karar:** Şunlar seçildi:\n  - Postgresql deposu", ["- Şunlar seçildi: (", "  - Postgresql deposu"]),
        ("**Karar:** Şunlar:\n- A\n\n- Postgresql\n    - alt", ["- Şunlar: (", "  - A", "  - Postgresql", "      - alt"]),
        ("**Karar:**\n\n- Postgresql\n  - neden\n\n- B", ["- Postgresql (", "  - neden", "- B ("]),
        ("- **Karar:** Postgresql\n  - **Neden:** hızlı\n- ALMA", ["- Postgresql (", "  - **Neden:** hızlı"]),
        ("**Karar:** Postgresql\n\nALMA düz paragraf\n- ALMA", ["- Postgresql ("]),
        ("**Karar:** Postgresql\n**Sıradaki:** ALMA\n- ALMA", ["- Postgresql ("]),
    ],
)
def test_the_whole_list_of_a_decision_is_kept(vault, field, lines):
    _append(vault, CARDS, _cards(f"## {OLD}\n{field}\n\n" + "dolgu " * 200))
    companion_compact(vault)
    body = _body(vault, "Companion/Kararlar.md")
    got = [ln for ln in body.splitlines()[1:] if ln]
    assert len(got) == len(lines) and all(a.startswith(b) for a, b in zip(got, lines)), body
    assert "Companion/Kararlar.md" in json.dumps(build_query_context(vault, "postgresql"), ensure_ascii=False)


@pytest.mark.parametrize("field", ["**Açık:**\n- [x] YAPILDI\n- [ ] kalan", "- [x] **Açık:** YAPILDI\n- **Açık:** kalan", "**Açık:** Liste\n- [x] YAPILDI\n\n**Açık:** kalan"])
def test_a_finished_point_is_not_reopened(vault, field):
    _append(vault, CARDS, _cards(f"## {OLD}\n{field}\n\n" + "dolgu " * 200))
    companion_compact(vault)
    assert "YAPILDI" not in _body(vault, THREADS) and _body(vault, THREADS).count("- [ ] kalan (") == 1


def test_a_finished_point_with_an_open_step_is_kept(vault):
    _append(vault, CARDS, _cards(f"## {OLD}\n**Açık:**\n- [x] ana iş\n  - [ ] kalan adım\n\n" + "dolgu " * 200))
    companion_compact(vault)
    assert "  - [ ] kalan adım" in _body(vault, THREADS)


def test_recurring_work_opens_again_but_a_copied_line_does_not(vault):
    link = f"({OLD}, [[Arşiv/Last-Session-2026-10|arşiv]])"
    _old_archive(vault, "Arşiv/Threads-2026-09.md", f"# T\n\n## Kapananlar\n\n- [x] Sürüm notları\n- [x] Disk alınacak {link}", THREADS)
    _append(vault, THREADS, f"- [x] Yedek kontrolü\n- [x] Fiyat sorulacak {link}\n\n## İşler\n- [ ] başka\n- [x] Kasa taraması")
    points = ["Sürüm notları", "Yedek kontrolü", "Kasa taraması", "Disk alınacak", "Fiyat sorulacak"]
    _append(vault, CARDS, _cards(f"## {OLD}\n" + "\n".join(f"**Açık:** {p}" for p in points) + "\n\n" + "dolgu " * 200))
    companion_compact(vault)
    body = _body(vault, THREADS)
    assert [f"- [ ] {p} {link}" in body for p in points] == [True, True, True, False, False]


def test_topics_under_an_umbrella_close_and_count_one_by_one(vault):
    kids = [f"### Konu {n}\n" + ("**Durum:** kapandı\n" if n < 5 else "") + "bekliyor " * 130 for n in range(8)]
    _append(vault, THREADS, "## Aktif\n\n" + "\n\n".join(kids))
    res = companion_compact(vault)
    body, arch = _body(vault, THREADS), _body(vault, res["archived_files"][0])
    assert "## Aktif\n" in body and res["moved_sections"] == 5 and res["open_topics"][0]["open"] == 3
    for n, kid in enumerate(kids):
        assert (kid.strip() in arch, kid.strip() in body) == (n < 5, n >= 5)


def test_own_text_of_an_umbrella_stays_and_counts():
    body = "## Ödeme\nBanka bekleniyor\n\n### Alt\n**Durum:** bitti\n"
    units = compact_mod._units(body)
    assert [(u.text, u.closed) for u in units] == [("## Ödeme\nBanka bekleniyor", False), ("### Alt\n**Durum:** bitti", True)]


def test_an_indented_heading_starts_its_own_topic():
    units = compact_mod._units("## T\n**Durum:** kapandı\n\n  ## T2\nsürüyor\n")
    assert [u.closed for u in units] == [True, False]


def test_closed_topics_archived_under_each_other_are_not_restored(vault):
    _append(vault, THREADS, f"## 2026-10-01 · XX\n**Durum:** kapandı\n{'dolgu ' * 600}\n\n## Aktif\n### 2026-10-02 · AA\n**Durum:** kapandı\n\n### BB\nsürüyor")
    assert companion_compact(vault)["moved_sections"] == 2
    assert compact_mod.recover_threads(vault)["found"] == 0
