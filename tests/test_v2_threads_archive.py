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


@pytest.mark.parametrize(
    "topic, closed",
    [
        ("## T\n**Durum:** kapandı", True),
        ("## T\n- **Durum**: Bitti (2026-12-01)", True),
        ("### T\n**Durum:** İptal.", True),
        ("## Kapananlar\n\n### T\nbitti", True),
        ("## Kapananlar\n- T", True),
        ("## T\n**Durum:** iptal edilmedi", False),
        ("## T\n**Durum:** kapandı | bitti | iptal", False),
        ("## T\n**Durum:** açık, kapandı sanıldı", False),
        ("## T\n**Durum:** kapandı\nsonra yeniden\n**Durum:** açık", False),
        ("## T\n**Durum:** kapandı\n- [ ] ama bu kaldı", False),
        ("## T\n**Durum:** kapandı\n> - [ ] alıntıda kalan", False),
        ("## Kapananlar\n\n### T\n- [ ] kaldı", False),
        ("## T\n```\n**Durum:** kapandı\n```", False),
        ("## T\nbitti gibi", False),
        ("## Kapananlar neden taşınıyor T", False),
        ("- [x] T\n  - [ ] alt iş", False),
        ("## T\n**Durum:** kapandı\n\n### Alt\n**Durum:** açık", False),
    ],
)
def test_what_counts_as_closed(vault, topic, closed):
    _append(vault, THREADS, topic + "\n\n## Uzun açık konu\n" + "bekliyor " * 400)
    res = companion_compact(vault)
    marker = topic.splitlines()[-1]
    assert (marker not in _body(vault, THREADS)) == closed == (res["status"] == "COMPACTED")
    if closed:
        assert marker in _body(vault, res["archived_files"][0])
        assert main(["--vault", str(vault), "companion-compact", "--kurtar", "--uygula"]) == 0
        assert marker not in _body(vault, THREADS)


def test_a_closed_step_leaves_without_its_open_topic(vault):
    _append(vault, THREADS, f"## {OLD} · Uzun konu\n- adım\n  - **Durum:** kapandı\n- [x] öbür adım\n\n" + "bekliyor " * 400)
    companion_compact(vault)
    body, arch = _body(vault, THREADS), _body(vault, "Arşiv/Threads-2026-10.md")
    assert f"## {OLD} · Uzun konu" in body and "adım" not in body
    assert f"## {OLD} · Uzun konu\n\n- adım\n  - **Durum:** kapandı\n\n- [x] öbür adım" in arch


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
    closed = [f"## Kapananlar\n\n### {OLD} · A\nayrıntı A", "- [x] ufak iş"]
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
    assert archived.count("ayrıntı A") == archived.count("- [x] ufak iş") == 1
    assert "ayrıntı A" not in _body(vault, THREADS) and "## Kapananlar" in _body(vault, THREADS)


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
        f"## {OLD} · Zaten var\neski metin\n\n## Kapananlar\n- eski iş\n\n## {OLD} · Sonra kapandı\nmetin",
        THREADS,
    )
    _old_archive(vault, "Arşiv/Threads-2026-11.md", f"# Threads-2026-11\n\n## {OLD} · Sonra kapandı\n**Durum:** bitti", THREADS)
    _old_archive(vault, "Arşiv/Yok-Threads-2026-10.md", "# Yok\n\n## Kayıp proje\nmetin", "Projeler/Yok/Threads.md")
    _append(vault, THREADS, f"## {OLD} · Zaten var\nyeni metin\n\n## Kapananlar\n- son")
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
