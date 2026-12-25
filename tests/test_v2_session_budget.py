"""SessionStart budget: rules are never cut silently, spare room goes to the cut sections, doctor says what is hidden."""

from __future__ import annotations

from pathlib import Path
import re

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

1. Numaralı kural **neden:** alışkanlık **istisna:** acil iş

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
        "Önce sor, sonra sil.",
        "## Yasak olanlar",
        "- Emoji koyma.",
        "- **kural:** Tabloyu elle bozma.",
        "  Şu iki durumda da geçerli:",
        "  - boş tablo",
        "  - eski tablo",
        "- **kural:** Dalı silme.",
        "1. Numaralı kural **istisna:** acil iş",
        "Commit yazarken:",
        "- Türkçe yaz.",
        "(6 kuralın hepsi gösterildi, gerekçeler: Companion/Kurallar.md)",
    ]
    whole = {"Önce sor, sonra sil.", "- Emoji koyma.", "- **kural:** Dalı silme.", "- Türkçe yaz.", "1. Numaralı kural **istisna:** acil iş",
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


def test_doctor_line_matches_the_hook_and_writes_nothing(tmp_path):
    from brain_eleven.vault.doctor import doctor, format_doctor_summary

    vault, proj = _full_vault(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    assert "oturum başında görünmüyor" not in format_doctor_summary(doctor(vault, home=home))

    _put(vault, "Companion/Kurallar.md", "\n".join(f"- Kural {i}: " + "uzun metin " * 12 for i in range(120)))
    before = {p: p.read_bytes() for root in (vault, tmp_path / "state") for p in root.rglob("*") if p.is_file()}
    hidden = hooks.hidden_rule_count(vault, "claude")
    assert {p: p.read_bytes() for root in (vault, tmp_path / "state") for p in root.rglob("*") if p.is_file()} == before
    counts = _counts(_start(vault, proj))
    assert hidden == sum(total - shown for total, shown in counts.values()) > 0
    line = next(ln for ln in format_doctor_summary(doctor(vault, home=home)).splitlines() if "görünmüyor" in ln)
    assert re.fullmatch(rf"Kuralların {hidden}'\w+ oturum başında görünmüyor", line)
