import json
import shlex
from pathlib import Path

import pytest

from brain_eleven.vault.receipt_hint import build_hint, looks_lasting

DEV = Path(__file__).resolve().parents[1] / "evals" / "receipt_hint" / "dev.json"


def _cases():
    return json.loads(DEV.read_text(encoding="utf-8"))["cases"]


def test_dev_set_catch_and_false_alarm_rates():
    cases = _cases()
    lasting = [c for c in cases if c["expected"] == "kalici"]
    other = [c for c in cases if c["expected"] == "degil"]
    caught = sum(looks_lasting(c["text"]) for c in lasting)
    false = sum(looks_lasting(c["text"]) for c in other)
    assert caught / len(lasting) >= 0.70
    assert false / len(other) <= 0.05


@pytest.mark.parametrize("text", [
    "Karar notları listesi ekranına arama kutusu eklendi",
    "Ders programı sayfası yayına hazır",
    "Hata raporu sayfası eklendi",
    "Seçilen ürünler sepete ekleniyor",
    "",
])
def test_bare_words_are_not_signs(text):
    assert not looks_lasting(text)
    assert build_hint(text, project="p", receipt_path="a/b.md") is None


def test_turkish_case_folding():
    assert looks_lasting("ÇÜNKÜ geçici klasör paylaşılıyordu")
    assert looks_lasting("KARAR: İKİ KLASÖR KULLANILACAK")
    assert looks_lasting("BUNDAN SONRA her sürüm ayrı dalda")


def test_command_shape_and_parse(monkeypatch, tmp_path):
    hint = build_hint("Karar: Redux yerine Zustand kullanılacak", project="Brain-Eleven", receipt_path="Projeler/x/Kayıt 1.md")
    assert set(hint) == {"ask", "command"}
    assert "\n" not in hint["ask"] and "Zustand" not in hint["ask"]
    argv = shlex.split(hint["command"])
    assert argv[:4] == ["python", "-m", "brain_eleven", "learn"]
    assert argv[argv.index("--soz") + 1] == "ajan"
    assert argv[argv.index("--project") + 1] == "Brain-Eleven"
    assert argv[argv.index("--source") + 1] == "Projeler/x/Kayıt 1.md"
    assert "eleven-karar" not in hint["command"]

    import brain_eleven.vault as vault_mod
    from brain_eleven.__main__ import main

    seen = {}

    def fake(vault, title, content, **kw):
        seen.update(title=title, content=content, **kw)
        return {"status": "CREATED"}

    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(vault_mod, "write_learning", fake)
    monkeypatch.setattr("brain_eleven.__main__._require_vault", lambda v: None)
    main(["--vault", "x"] + argv[3:])
    assert seen["title"].startswith("Karar") and seen["project"] == "Brain-Eleven"
    assert seen["source"] == "Projeler/x/Kayıt 1.md"


def test_no_dangerous_chars_and_limits():
    nasty = 'Karar: "x" yerine `y` $(rm) \\ evet\nsatır'
    hint = build_hint(nasty, project='p"`$\\\nq', receipt_path='a/"b`$\\\n.md')
    cmd = hint["command"]
    for ch in '`$\\\n\r':
        assert ch not in cmd
    assert cmd.count('"') == 8
    argv = shlex.split(cmd)
    assert argv[argv.index("--project") + 1] == "p q"


def test_title_limit_empty_title_and_empty_project():
    hint = build_hint("Karar: " + "a" * 200, project="  ", receipt_path="r.md")
    argv = shlex.split(hint["command"])
    assert len(argv[4]) <= 60
    assert "--project" not in argv
    hint = build_hint("bundan sonra", project="p", receipt_path="r.md")
    assert shlex.split(hint["command"])[4] == "bundan sonra"
    hint = build_hint("çünkü '''", project="p", receipt_path="r.md")
    assert shlex.split(hint["command"])[4] == "çünkü"


def test_unsafe_vault_path_gives_no_command():
    for bad in ('C:/a"b', "C:/a$(b)", "C:/a`b", "C:/%TEMP%"):
        assert build_hint("Karar: x", project="p", receipt_path="r.md", vault=bad) is None


@pytest.mark.parametrize("text,lasting", [
    ("Eklenti gizli sekmede çalışmıyor", True),
    ("Eklenti gizli sekmede calismiyor", True),
    ("Fiyatlar kuruş olarak saklanır", True),
    ("Testler geçiyor, CI bekliyor", False),
    ("2.4.1 birleşti: boş liste hata vermiyor", False),
    ("Sayfa eklendi, artık donmuyor", False),
    ("Kapı açılmıyor, yarın bakılacak", False),
    ("Kart eklendi. Düğme lambayı açıyor", False),
    ("Kart eklendi. Köprü 10 komuttan fazlasını alınca kilitleniyor", True),
    ("Derleme kırıktı çünkü app.tsx içinde parantez eksikti", False),
])
def test_rule_clauses_against_status_and_release_notes(text, lasting):
    assert looks_lasting(text) is lasting
