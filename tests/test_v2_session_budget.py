"""SessionStart budget: rules are never cut silently, spare room goes to the cut sections, doctor says what is hidden."""

from __future__ import annotations

from pathlib import Path
import random
import re
import time

import pytest

from brain_eleven.vault import dispatch_hook, init_vault
from brain_eleven.vault import hooks

GENERAL = [
    f"- **kural:** Genel kural {i:02d}, dosyayı kaydetmeden önce {i:02d} numaralı denetimi yap. "
    f"**neden:** Geçen ay {i:02d}. işte bu atlandı, yarım gün geri dönüş yapıldı."
    for i in range(1, 31)
]
PROJECT = [
    f"- **kural:** Proje kuralı {i:02d}, sahneyi {i:02d} numaralı şablonla kur ve adını yaz. "
    f"**neden:** Şablonsuz kurulan {i:02d}. sahnede ses kaydı görüntüden ayrı düştü ve bölümün o parçası baştan yapıldı."
    for i in range(1, 16)
]
TOPICS = [
    f"## Konu {i:02d}: jenerik düzeni\n**Durum:** açık, 2026-12-{i:02d}\n**Sonraki adım:** {i:02d}. sürümü dene\n"
    "Ayrıntı: iki yol denendi, ikisi de yavaş kaldı, ölçüm bekleniyor."
    for i in range(1, 16)
]
CARDS = [f"## 2026-12-{d:02d} · Kurgu\n" + f"{d}. günün işi anlatıldı. " * 28 + f"\nKART-SONU-{d}" for d in (18, 20, 22)]


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("BRAIN_ELEVEN_MODE", raising=False)


def _put(vault: Path, rel: str, body: str, extra: str = "") -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\ntitle: x\n{extra}---\n\n{body}\n", encoding="utf-8")


def _full_vault(tmp_path: Path) -> tuple[Path, Path]:
    vault = tmp_path / "kasa"
    init_vault(vault)
    proj = tmp_path / "Film"
    proj.mkdir()
    _put(vault, "Companion/Core.md", "# Core\n\n" + "\n".join(f"- Çalışma biçimi {i}: kısa ve açık yaz." for i in range(20)))
    _put(vault, "Companion/Kurallar.md", "# Kurallar\n\n" + "\n".join(GENERAL))
    _put(vault, "Projeler/Film/Kurallar.md", "# Film Kuralları\n\n" + "\n".join(PROJECT))
    _put(vault, "Projeler/Film/Threads.md", "# Açık Konular\n\n" + "\n\n".join(TOPICS))
    _put(vault, "Projeler/Film/Last-Session.md", "# Son Oturumlar\n\n" + "\n\n".join(CARDS))
    return vault, proj


def _start(vault: Path, cwd: Path, client: str = "claude", sid: str = "s1") -> str:
    out = dispatch_hook(vault, client, "SessionStart", {"session_id": sid, "cwd": str(cwd)})
    return (out.get("hookSpecificOutput") or {}).get("additionalContext", "")


def _counts(ctx: str) -> dict[str, tuple[int, int]]:
    """path -> (total, shown), read from the count lines."""
    found = re.findall(r"^\((\d+) kuraldan (\d+)'\w+ gösterildi, tamamı: (.+)\)$", ctx, re.M)
    return {rel: (int(total), int(shown)) for total, shown, rel in found}


def test_full_vault_shows_every_rule_topic_and_the_last_handoff(tmp_path):
    vault, proj = _full_vault(tmp_path)
    ctx = _start(vault, proj)
    assert [r for r in GENERAL + PROJECT if r.split(" **neden:**")[0] not in ctx] == []
    assert [i for i in range(1, 16) if f"Konu {i:02d}: jenerik düzeni" not in ctx or f"{i:02d}. sürümü dene" not in ctx] == []
    assert CARDS[-1] in ctx
    assert len(ctx) <= hooks.MAX_SESSION_START_CHARS
    for title in ("## Core (Sahip Profili)", "## Genel Kurallar", "## Proje Kuralları (Film)", "## Son Oturum Devir Kartı (Film)", "## Açık Konular (Film)"):
        assert title in ctx


@pytest.mark.parametrize("client", ["claude", "codex", "antigravity"])
def test_small_vault_is_shown_as_it_is_written(tmp_path, client):
    vault, proj = tmp_path / "kasa", tmp_path / "Film"
    init_vault(vault)
    proj.mkdir()
    _put(vault, "Companion/Core.md", "# Core\n\n- Kısa yaz.")
    _put(vault, "Companion/Kurallar.md", "# Kurallar\n\n<!-- not -->\n- **kural:** Sor. **neden:** Bir kez silindi.")
    _put(vault, "Projeler/Film/Kurallar.md", "## Ses\n\n- Müziği kıs.")
    _put(vault, "Projeler/Film/Last-Session.md", "# Oturum\n\n## 1\nEski.\n\n## 2\nYeni.")
    _put(vault, "Projeler/Film/Threads.md", "# Konular\n\n- [ ] jenerik\n- [x] afiş")
    assert _start(vault, proj, client) == (
        "## Core (Sahip Profili)\n# Core\n\n- Kısa yaz.\n\n"
        "## Genel Kurallar\n# Kurallar\n\n<!-- not -->\n- **kural:** Sor. **neden:** Bir kez silindi.\n\n"
        "## Ses\n\n- Müziği kıs.\n\n"
        "## Son Oturum Devir Kartı (Film)\n## 2\nYeni.\n\n## 1\nEski.\n\n"
        "## Açık Konular (Film)\n# Konular\n\n- [ ] jenerik\n- [x] afiş"
    )


@pytest.mark.parametrize("client", ["claude", "codex", "antigravity"])
def test_dropped_rules_are_counted_whole_and_newest_first(tmp_path, client):
    vault, proj = _full_vault(tmp_path)
    many = [f"- **kural:** Uzun kural {i:03d} başlar, {'ölçü ' * 20}ve {i:03d} biter. **neden:** eski iş." for i in range(150)]
    _put(vault, "Companion/Kurallar.md", "# Kurallar\n\n" + "\n".join(many))
    ctx = _start(vault, proj, client)
    assert len(ctx) <= hooks.MAX_SESSION_START_CHARS
    if client == "codex":
        assert len(ctx.encode("utf-8")) <= hooks.CODEX_MAX_CONTEXT_BYTES
    shown = [i for i in range(150) if f"Uzun kural {i:03d} başlar" in ctx]
    assert shown == [i for i in range(150) if f"ve {i:03d} biter." in ctx]  # none cut in the middle
    assert _counts(ctx)["Companion/Kurallar.md"] == (150, len(shown))
    assert {149, 148, 0} <= set(shown) and 75 not in shown
    project_shown = sum(f"Proje kuralı {i:02d}" in ctx for i in range(1, 16))
    assert project_shown == 15 or _counts(ctx)["Projeler/Film/Kurallar.md"] == (15, project_shown)


def test_codex_never_drops_a_rules_file_without_a_count(tmp_path):
    vault, proj = _full_vault(tmp_path)
    _put(vault, "Bilgi/Kavramlar/karne.md", "Model karnesi: " + "ölçüm " * 200, "type: model_card\ntopic: model karnesi\n")
    _put(vault, "Companion/Core.md", "\n".join(f"- Çok uzun çalışma alışkanlığı {i}" for i in range(200)))
    for k in range(3):  # leaves no room after Core
        _put(vault, f"Bilgi/Standartlar/film{k}/Kart.md", "x")
    ctx = _start(vault, proj, "codex")
    shown = sum(f"Genel kural {i:02d}" in ctx for i in range(1, 31))
    assert shown == 30 or _counts(ctx)["Companion/Kurallar.md"] == (30, shown)
    shown = sum(f"Proje kuralı {i:02d}" in ctx for i in range(1, 16))
    assert shown == 15 or _counts(ctx)["Projeler/Film/Kurallar.md"] == (15, shown)
    assert len(ctx.encode("utf-8")) <= hooks.CODEX_MAX_CONTEXT_BYTES


FREE_TEXT = """# Kurallar

<!-- Biçim: - **kural:** ...
- örnek satır **neden:** ... -->
Önce sor, sonra sil.

## Yasak olanlar

- Emoji koyma.
- **kural:** Tabloyu elle bozma.
  Şu iki durumda da geçerli:
  - boş tablo
  - eski tablo
  **neden:** Bir kez bozuldu.
- **kural:** Dalı silme.
  - **neden:** Dal bir kez kayboldu.

1. Numaralı kural. **neden:** alışkanlık **istisna:** acil iş

Commit yazarken:
- Türkçe yaz.
"""


def test_rules_file_is_free_text():
    from brain_eleven.vault.session_fit import rules_fitter

    fit = rules_fitter("Genel Kurallar", "Companion/Kurallar.md", FREE_TEXT)
    full = fit(10_000, len)
    assert full == f"## Genel Kurallar\n{FREE_TEXT}"
    short = fit(len(full) - 1, len)
    assert short.splitlines() == [
        "## Genel Kurallar",
        "# Kurallar",
        "Önce sor, sonra sil.",
        "## Yasak olanlar",
        "- Emoji koyma.",
        "- **kural:** Tabloyu elle bozma.",
        "  Şu iki durumda da geçerli:",
        "  - boş tablo",
        "  - eski tablo",
        "- **kural:** Dalı silme.",
        "1. Numaralı kural. **istisna:** acil iş",
        "",
        "Commit yazarken:",
        "- Türkçe yaz.",
        "(6 kuralın hepsi gösterildi, gerekçeler: Companion/Kurallar.md)",
    ]
    whole = {"Önce sor, sonra sil.", "- Emoji koyma.", "- **kural:** Dalı silme.", "- Türkçe yaz.", "1. Numaralı kural. **istisna:** acil iş",
             "- **kural:** Tabloyu elle bozma.\n  Şu iki durumda da geçerli:\n  - boş tablo\n  - eski tablo"}
    for limit in range(0, len(short)):
        text = fit(limit, len)
        assert len(text) <= limit
        if text:
            shown = sum(rule in text for rule in whole)
            assert text.splitlines()[-1].startswith(f"(6 kuraldan {shown}'")
            if "Emoji koyma" in text:
                assert "## Yasak olanlar" in text  # without its heading the rule would say something else


def test_rules_written_as_headings_or_nothing_but_text():
    from brain_eleven.vault.session_fit import rules_fitter

    heads = "\n".join(f"## Kural {i}: kısa yaz" for i in range(20))
    text = rules_fitter("Genel Kurallar", "K.md", heads)(200, len)
    assert "Kural 19: kısa yaz" in text and text.endswith("gösterildi, tamamı: K.md)")
    assert text.count("kısa yaz") == int(re.search(r"\(20 kuraldan (\d+)'", text).group(1))


def test_topics_without_headings_shrink_to_one_line_each():
    from brain_eleven.vault.session_fit import topics_fitter

    body = "\n".join(f"- [ ] Konu {i}: seslendirme\n  **Sonraki adım:** {i}. kaydı al\n  " + "ayrıntı " * 20 for i in range(8))
    text = topics_fitter("Açık Konular", "T.md", body)(700, len)
    assert text.splitlines()[1] == "- Konu 7: seslendirme → 7. kaydı al"
    assert text.splitlines()[-1] == "(8 konunun hepsi tek satırla gösterildi, tamamı: T.md)"


def test_secrets_and_private_notes_stay_out_of_a_shortened_section(tmp_path):
    vault, proj = _full_vault(tmp_path)
    secret = "sk-proj-" + "Ab1" * 16
    _put(vault, "Companion/Kurallar.md", "\n".join(GENERAL * 3 + [f"- anahtar {secret}"]))
    _put(vault, "Projeler/Film/Kurallar.md", "\n".join(PROJECT), "visibility: private\n")
    ctx = _start(vault, proj)
    assert secret not in ctx and "Proje kuralı" not in ctx and "Projeler/Film/Kurallar.md" not in ctx


def _rules(text: str, limit: int) -> str:
    from brain_eleven.vault.session_fit import rules_fitter

    return rules_fitter("Genel Kurallar", "K.md", text)(limit, len)


def test_plain_lines_and_table_rows_are_rules_of_their_own():
    text = _rules("\n".join(f"Düz kural {i:03d}, dosyayı kaydetmeden önce denetle" for i in range(200)), 1500)
    shown = text.count("Düz kural")
    assert shown > 20 and "Düz kural 199" in text and f"(200 kuraldan {shown}'" in text

    table = "Bunlar yasak\n\n| Araç | Kural |\n|---|---|\n" + "\n".join(f"| araç{i:03d} | elle çalıştırma, önce sor |" for i in range(160))
    text = _rules(table, 1500)
    shown = text.count("elle çalıştırma")
    assert shown > 20 and "araç159" in text and f"(160 kuraldan {shown}'" in text
    assert text.splitlines()[1:4] == ["Bunlar yasak", "| Araç | Kural |", "|---|---|"]


def test_one_giant_rule_is_cut_at_a_sentence_and_says_so(tmp_path):
    giant = "- **kural:** " + " ".join(f"Adım {i} şöyle yapılır." for i in range(300))
    vault, proj = _full_vault(tmp_path)
    _put(vault, "Companion/Kurallar.md", giant)
    ctx = _start(vault, proj, "codex")
    assert "yapılır.\n(1 kuraldan 1'i kesilerek gösterildi, tamamı: Companion/Kurallar.md)" in ctx
    assert "Adım 5 şöyle" in ctx


@pytest.mark.parametrize(
    ("rule", "short"),
    [
        ("- Notlarda **neden:** alanı zorunlu, boşsa kaydetme.", None),
        ("- Kart adını `**neden:**` ile başlatma, reddedilir.", None),
        ("- Şöyle yazma: `Sil. **neden:** eski`.", None),
        ("- Örnek.\n  ```\n  **neden:** x\n  ```\n  Buna uy.", None),
        ("- **neden:** alanı boş kalmaz.", None),
        ("- Sor. **neden:** uzun bir gerekçe ki\n  alt satırda biter.", None),
        ("- Sor.\n  **neden:** şunlar oldu:\n  - dal silindi", None),
        ("- **kural:** Dalı silme. **neden:** Bir kez kayboldu.\n  Etiketi de silme.", "- **kural:** Dalı silme.\n  Etiketi de silme."),
        ("- **Dalı silme.** **Neden:** Kayboldu. **istisna:** acil iş", "- **Dalı silme.** **istisna:** acil iş"),
    ],
)
def test_only_a_clear_reason_is_dropped(rule, short):
    from brain_eleven.vault.session_fit import _without_reason

    assert _without_reason(rule) == (short or rule)


@pytest.mark.parametrize(
    "intro",
    ["**Bunları asla yapma** (Eleven onayı olmadan)\n", "Bunları asla yapma\nonay olmadan\n\n", "# Bunları asla yapma\n", "- Bunları asla yapma:\n",
     "- Kısa yaz.\nBunları asla yapma:\n"],
)
def test_a_list_keeps_the_line_that_gives_it_its_meaning(intro):
    text = _rules("Selam ver.\n\n" + intro + "\n".join(f"- Dalı {i} sil" for i in range(60)), 400)
    assert "- Dalı 59 sil" in text and text.index("Bunları asla yapma") < text.index("- Dalı")
    for line in intro.strip().splitlines():
        assert line in text or line == "- Kısa yaz."


def test_a_wrapped_paragraph_line_stays_with_its_sentence():
    text = _rules("\n\n".join(f"Dalı {i} silme,\nEleven onaylarsa sil" for i in range(40)), 400)
    assert text.count("silme,") == text.count("Eleven onaylarsa sil") > 0


@pytest.mark.parametrize("lead", ["Şunları asla yapma:\n", "**Yasak**\n\n", "| Araç | Yasak |\n|---|---|\n"])
def test_a_list_intro_ends_with_its_list(lead):
    row = "| %s | sil |" if lead[0] == "|" else "- %s sil"
    text = lead + "\n".join(row % f"Dalı{i}" for i in range(30)) + "\n\nHer işten sonra yedek al."
    seen = 0
    for limit in range(60, 400):
        shown = _rules(text, limit)
        if "yedek al" in shown and lead.strip() in shown:
            assert "\n\nHer işten sonra yedek al." in shown
            seen += 1
    assert seen


def test_a_hand_wrapped_rule_is_never_shown_by_half():
    text = "Eski notları ve dosyaları sil ama bunu yalnız\nEleven açıkça isterse yap.\n" + "\n".join(f"Kısa yaz {i}." for i in range(30))
    halves = {("bunu yalnız" in shown, "Eleven açıkça" in shown) for shown in (_rules(text, limit) for limit in range(80, 420))}
    assert halves == {(False, False), (True, True)}


def _random_note(rng: random.Random) -> tuple[str, dict[str, tuple[str, tuple[str, ...], str]]]:
    """A rules note and what each of its rules must be shown with: id -> (rule, headings, intro)."""
    blocks: list[str] = []
    rules: dict[str, tuple[str, tuple[str, ...], str]] = {}
    heads: list[str] = []

    def rule(shape: str, intro: str = "") -> str:
        key = f"K{len(rules):03d}"
        rules[key] = (shape.replace("%", key), tuple(heads), intro)
        return rules[key][0]

    def heading(level: int) -> None:
        del heads[level - 1 :]
        heads.append(f"{'#' * level} Başlık {len(blocks)}")
        blocks.append(heads[-1])

    before = ""
    for n in range(rng.randrange(1, 9)):
        kind = rng.choice(["list", "led list", "table", "led table", "wrapped", "lines"])
        # A plain list right after a list is the same list, and a paragraph right above a list leads it.
        if rng.random() < 0.4 or before in ("wrapped", "lines") or (before.endswith("list") and kind == "list"):
            heading(rng.randrange(1, min(len(heads) + 2, 4)))
        intro = rng.choice([f"Şunları asla yapma {n}:", f"**Yasak {n}**", f"Eleven onayı olmadan\nyapma {n}"]) if "led" in kind else ""
        top = intro + rng.choice(["\n", "\n\n"]) if intro else ""
        count = range(rng.randrange(1, 9))
        if kind.endswith("table"):
            header = f"| Araç {n} | Yasak |\n|---|:-:|"
            under = f"{intro}\n{header}" if intro else header
            blocks.append(top + header + "\n" + "\n".join(rule("| % | silme |", under) for _ in count))
        elif kind.endswith("list"):
            shapes = ["- % sil", "- **kural:** % sil.\n  Ama sor:\n  - iç\n  Yoksa dur.", "- % uzun\nsatır", "- % sil\n  ```\n  # kod\n  ```\n  bitti"]
            blocks.append(top + "\n".join(rule(rng.choice(shapes), intro) for _ in count))
        elif kind == "wrapped":
            blocks.append("\n".join(rule("% işini sil ama bunu yalnız\nEleven isterse yap.") for _ in count))
        else:
            blocks.append("\n".join(rule("% işini yap") for _ in count))
        before = kind
    return "\n\n".join(blocks), rules


def test_random_notes_show_whole_rules_under_their_own_headings():
    rng = random.Random(11)
    for _ in range(150):
        note, rules = _random_note(rng)
        intros = {intro for _, _, intro in rules.values() if intro}
        for limit in range(60, len(note), 7):
            shown = _rules(note, limit)
            assert len(shown) <= limit
            if not shown or shown == f"## Genel Kurallar\n{note}" or "kesilerek" in shown:
                assert "kesilerek" not in shown or len(rules) == 1
                continue
            *body, count = shown.split("\n")[1:]
            left, heads, intro, seen = "\n".join(body), [], "", 0
            while left:  # read it the way an agent does: a blank line ends what an intro leads
                key = re.search(r"K\d{3}", left)
                rule = rules[key.group()][0] if key else ""
                lead = next((x for x in sorted(intros, key=len, reverse=True) if left.startswith(x + "\n")), "")
                if left[0] == "\n":
                    piece, intro = "", ""
                elif left[0] == "#":
                    piece, intro = left.split("\n")[0], ""
                    heads = [*heads[: piece.index(" ") - 1], piece]
                elif lead:
                    piece = intro = lead
                else:
                    assert rule and left.startswith(rule), (note, limit, left)
                    piece, seen = rule, seen + 1
                    assert (tuple(heads), intro) == rules[key.group()][1:], (note, limit, shown)
                left = left[len(piece) + 1 :]
            assert count.startswith(f"({len(rules)} kuraldan {seen}'"), (note, limit, shown)


def test_unclosed_comments_do_not_slow_the_start():
    started = time.perf_counter()
    _rules("<!-- a\n" * 20_000, 1500)
    assert time.perf_counter() - started < 2


def test_core_with_one_long_paragraph_still_shows_its_start():
    from brain_eleven.vault.session_fit import text_fitter

    text = text_fitter("Core", "C.md", "# Core\n\n" + "uzun anlatım " * 400)(1200, len)
    assert text.count("uzun anlatım") > 70 and text.endswith("…\n(2 satırdan 1'i gösterildi, tamamı: C.md)")


def test_subsections_are_topics_of_their_own():
    from brain_eleven.vault.session_fit import topics_fitter

    body = "## Film\n" + "\n".join(f"### Konu {i}\nayrıntı {'a' * 80}" for i in range(9)) + "\n## Bitti\n**Durum:** kapandı"
    text = topics_fitter("Açık Konular", "T.md", body)(500, len)
    assert text.splitlines()[1:] == [f"- Konu {i}" for i in range(8, -1, -1)] + ["(9 konunun hepsi tek satırla gösterildi, tamamı: T.md)"]


def test_doctor_names_the_client_and_project_that_miss_rules(tmp_path, monkeypatch):
    from brain_eleven.vault.doctor import doctor, format_doctor_summary

    vault, proj = _full_vault(tmp_path)
    home = tmp_path / "home"
    home.mkdir()

    def lines() -> list[str]:
        return [ln for ln in format_doctor_summary(doctor(vault, home=home)).splitlines() if "görünmüyor" in ln]

    _start(vault, proj)
    assert lines() == []  # Claude shows all; Codex was never opened
    hidden = sum(total - shown for total, shown in _counts(_start(vault, proj, "codex")).values())
    assert hidden > 0
    assert len(lines()) == 1
    assert re.fullmatch(rf"Codex'te kuralların {hidden}'\w+ oturum başında görünmüyor \(Film\)", lines()[0])

    _put(vault, "Companion/Kurallar.md", "- Kısa.")
    _put(vault, "Projeler/Film/Kurallar.md", "- Kısa.")
    _start(vault, proj, "codex")
    assert lines() == []

    state = next((tmp_path / "state").rglob(hooks.HIDDEN_RULES))
    state.write_text('{"codex": 3, "claude": ["Film", "x"]}', encoding="utf-8")
    assert lines() == []
    monkeypatch.setattr(hooks, "HIDDEN_RULES", "yok/\0")  # a failing write must not cost the session its context
    _put(vault, "Companion/Kurallar.md", "\n".join(GENERAL * 9))
    assert "## Genel Kurallar" in _start(vault, proj, "codex")


@pytest.mark.parametrize(
    "box",
    [
        "> [!danger] Bunları asla yapma\n" + "".join(f"> - Yedek {n} temizle\n" for n in range(4)),
        "Bunları asla yapma\n" + "".join(f"• Yedek {n} temizle\n" for n in range(4)),
    ],
)
def test_a_callout_or_dot_list_keeps_its_first_line(box):
    note = "".join(f"- Kural {k} geçerli.\n" for k in range(40)) + "\n" + box + "\n## Yazım\n\n" + "".join(f"- Yaz {k} kısa.\n" for k in range(30))
    seen = 0
    for limit in range(300, len(note), 10):
        text = _rules(note, limit)
        assert "Yedek" not in text or "Bunları asla yapma" in text, limit
        seen += "Yedek" in text
    assert seen


def test_sections_without_room_are_named_with_their_note(tmp_path, monkeypatch):
    vault, proj = _full_vault(tmp_path)
    monkeypatch.setattr(hooks, "_context_budget", lambda client, chars: (900, len))
    ctx = _start(vault, proj)
    line = ctx.splitlines()[-1]
    assert line.startswith("Sığmayan bölümler: ") and "Film/Last-Session.md" in line and len(ctx) <= 900
    assert "Son Oturum Devir Kartı" not in ctx.replace(line, "")
