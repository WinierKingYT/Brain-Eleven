"""`doctor --mesaj` shows the message hook's own decision for each candidate note and writes nothing."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import random
import re
import shutil
import sqlite3
import tempfile

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import dispatch_hook, hooks, init_vault, set_embed_fn_override, state_dir_for_vault, sync_vault

WORDS = "zürafa akasya barınak yalak kiraz fener testere mantar deniz vapur gitar kilim soba bakır kuyu elek".split()
SESSION = "oturum-1"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("BRAIN_ELEVEN_MODE", raising=False)
    set_embed_fn_override(None)


def _write(vault: Path, rel: str, body: str, **fm: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    head = "".join(f"{k}: {v}\n" for k, v in fm.items())
    path.write_text(f"---\n{head}---\n{body}\n" if fm else f"{body}\n", encoding="utf-8")


def _tree(*roots: Path) -> dict[str, tuple[str, int]]:
    return {
        str(p): (hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "", p.stat().st_mtime_ns)
        for root in roots
        for p in [root, *root.rglob("*")]
        if p.exists()
    }


def _ask(capsys, vault: Path, message: str, *extra: str) -> list[str]:
    before = _tree(vault, vault.parent / "state")
    env = os.environ["BRAIN_ELEVEN_STATE_DIR"]
    capsys.readouterr()
    assert main(["--vault", str(vault), "doctor", "--mesaj", message, *extra]) == 0
    assert _tree(vault, vault.parent / "state") == before
    assert os.environ["BRAIN_ELEVEN_STATE_DIR"] == env
    return capsys.readouterr().out.splitlines()


def _given(lines: list[str]) -> list[str]:
    return [m[1] for ln in lines if (m := re.match(r"\d+\. (.+)\.md: verildi", ln))]


def _hook(vault: Path, message: str, cwd: Path, sid: str = SESSION) -> list[str]:
    out = dispatch_hook(vault, "claude", "UserPromptSubmit", {"session_id": sid, "cwd": str(cwd), "prompt": message})
    text = str((out.get("hookSpecificOutput") or {}).get("additionalContext") or "")
    standard = [f"Bilgi/Standartlar/{s}/Kart" for s in re.findall(r"^## Standart Özü \((.+?)\)", text, re.M)]
    return standard + re.findall(r"^### \[\[(.+?)\]\]", text, re.M)


@pytest.mark.parametrize("seed", range(10))
def test_given_notes_equal_the_hook_output_and_nothing_is_written(tmp_path, capsys, monkeypatch, seed):
    rnd = random.Random(seed)
    vault = tmp_path / "kasa"
    init_vault(vault)
    for i in range(rnd.randint(4, 30)):
        fm = rnd.choice([{}, {}, {}, {"visibility": "private"}, {"validity": "rejected"}, {"trust": "untrusted"}])
        folder = rnd.choice(["Bilgi/Kavramlar", "Bilgi/Kavramlar", "Projeler/Demo", "Projeler/Baska", "Gelen", "Arşiv"])
        lines = [" ".join(rnd.choices(WORDS, k=rnd.randint(3, 14))) for _ in range(rnd.choice([1, 4, 40]))]
        _write(vault, f"{folder}/not-{i}.md", f"# {' '.join(rnd.sample(WORDS, 2))}\n\n" + "\n".join(lines), **fm)
    _write(vault, "Bilgi/Standartlar/deniz-vapur/Kart.md", "# Deniz Vapur\n\n## Kontrol Listesi\n\n- fener yak\n",
           type="standard", domain="deniz", tags="[vapur, gitar]")
    (vault / "Projeler/Demo").mkdir(exist_ok=True)
    cwd = tmp_path / "Demo"
    cwd.mkdir()
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SESSION)
    seen_given = 0
    for turn in range(6):
        if turn == 3:  # the index is stale now
            _write(vault, "Bilgi/Kavramlar/yeni.md", f"# {WORDS[0]} {WORDS[1]}\n\n{' '.join(WORDS[:6])}")
        message = " ".join(rnd.sample(WORDS, rnd.randint(2, 7))) + rnd.choice(["", ". Selam, bugün yoğunum", " nerede kaldı?"])
        shown = _ask(capsys, vault, message, "--project", "Demo")
        assert len(shown) <= 9
        given = _given(shown)
        assert given == _hook(vault, message, cwd), message
        seen_given += len(given)
    assert seen_given


def test_each_outcome_is_named_and_a_private_note_stays_hidden(tmp_path, capsys, monkeypatch):
    vault = tmp_path / "kasa"
    init_vault(vault)
    body = "zürafa barınağında akasya yaprağı verilir"
    _write(vault, "Bilgi/Kavramlar/verilen.md", f"# Zürafa Bakımı\n\n{body}")
    _write(vault, "Bilgi/Kavramlar/zayif.md", "# Akasya\n\nbudama")
    _write(vault, "Bilgi/Kavramlar/saklanan.md", f"# Sırdaş\n\n{body}", visibility=["private"])
    _write(vault, "Bilgi/Kavramlar/eski.md", f"# Eski\n\n{body}", validity="rejected")
    _write(vault, "Projeler/Baska/onlarin.md", f"# Onların\n\n{body}")
    _write(vault, "Gelen/web.md", f"# Web\n\n{body}")
    _write(vault, "Arşiv/eskimis.md", f"# Eskimiş\n\n{body}")
    message = "zürafa barınağında akasya yaprağı"

    lines = _ask(capsys, vault, message)  # no index yet: it is built in the copy only
    text = "\n".join(lines)
    for want in (
        "verilen.md: verildi (eşik puanı", "zayif.md: eşikte elendi: puan 0.750, gereken 0.78", "eski.md: geçersiz",
        "Projeler/Baska/onlarin.md: başka proje", "Gelen/web.md: dış kaynak", "Arşiv/eskimis.md: Arşiv",
        "Oturum: bilinmiyor",
    ):
        assert text.count(want) == 1, want
    assert sum(re.fullmatch(r"\d+\. gizli not", ln) is not None for ln in lines) == 1
    assert "saklanan" not in text and "Sırdaş" not in text

    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SESSION)
    assert _hook(vault, message, tmp_path) == ["Bilgi/Kavramlar/verilen"]
    again = "\n".join(_ask(capsys, vault, message))
    assert "verilen.md: bu oturumda zaten verilmişti" in again and ": verildi" not in again
    assert "yaprağı" not in again


def test_replaced_empty_and_secret_named_notes(tmp_path, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)
    key = "ghp_" + "a1B2" * 9
    _write(vault, "Bilgi/Kavramlar/ilk.md", "# İlk\n\nzürafa akasya")
    _write(vault, "Bilgi/Kavramlar/son.md", "# Son\n\nzürafa akasya", yerine='"[[Bilgi/Kavramlar/ilk]]"')
    _write(vault, "Bilgi/Kavramlar/bos.md", "", title="Zürafa akasya")
    _write(vault, f"Bilgi/Kavramlar/{key}.md", "# Anahtar\n\nzürafa akasya")
    text = "\n".join(_ask(capsys, vault, "zürafa akasya"))
    for want in ("son.md: verildi", "ilk.md: yerine yenisi", "bos.md: verilecek metni yok", "[redacted]: adı şifreye"):
        assert text.count(want) == 1, (want, text)
    assert key not in text


def test_no_room_no_words_one_shared_word_and_pending_write(tmp_path, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)
    for i in range(5):
        _write(vault, f"Bilgi/Kavramlar/n{i}.md", f"# Not {i}\n\nzürafa akasya {WORDS[i + 4]}")
    _write(vault, "Bilgi/Kavramlar/soba-a.md", "# Soba\n\nkül")
    _write(vault, "Bilgi/Kavramlar/soba-b.md", "# Soba\n\nboru")
    sync_vault(vault)
    intents = next(p for p in (tmp_path / "state").iterdir() if p.is_dir()) / "intents"
    intents.mkdir(exist_ok=True)
    (intents / "x.json").write_text("{}", encoding="utf-8")
    shown = _ask(capsys, vault, "zürafa akasya")
    assert len(_given(shown)) == 3 and sum("yer doldu, eşiğe bakılmadı" in ln for ln in shown) == 2
    assert "yalnız bir kelime eşleşti" in "\n".join(_ask(capsys, vault, "soba helikopter"))
    assert _ask(capsys, vault, "tamam") == ["Not aranmadı: mesajda en az iki anlamlı kelime olmalı."]
    assert "Aday yok" in _ask(capsys, vault, "helikopter pervane")[-1]
    shutil.rmtree(intents)


@pytest.mark.parametrize("repairable", [True, False])
def test_broken_index_gives_a_clear_message_and_leaves_no_copy(tmp_path, capsys, monkeypatch, repairable):
    vault = tmp_path / "kasa"
    init_vault(vault)
    _write(vault, "Bilgi/Kavramlar/a.md", "# A\n\nzürafa akasya")
    sync_vault(vault)
    live = state_dir_for_vault(vault) / "index.sqlite"
    live.write_bytes(b"bozuk dizin " * 500)
    temp = tmp_path / "gecici"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    capsys.readouterr()
    if repairable:  # the hook rebuilds a damaged index and answers; here only the copy is rebuilt
        assert len(_given(_ask(capsys, vault, "zürafa akasya"))) == 1
    else:
        def fail(_path):
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr("brain_eleven.vault.index.drop_corrupt_index", fail)
        assert main(["--vault", str(vault), "doctor", "--mesaj", "zürafa akasya"]) == 2
        assert "Dizin okunamadı" in capsys.readouterr().out
    assert live.read_bytes() == b"bozuk dizin " * 500
    assert list(temp.iterdir()) == []


def test_only_the_state_files_the_selection_reads_are_copied(tmp_path, capsys, monkeypatch):
    vault = tmp_path / "kasa"
    init_vault(vault)
    _write(vault, "Bilgi/Kavramlar/a.md", "# A\n\nzürafa akasya")
    sync_vault(vault)
    for name in ("last-yakala.json", "baska.sqlite", "embedding.json"):
        (state_dir_for_vault(vault) / name).write_text("{}", encoding="utf-8")
    copied = []
    real = shutil.copy2
    monkeypatch.setattr(shutil, "copy2", lambda src, dst: (copied.append(Path(src).name), real(src, dst))[1])
    assert len(_given(_ask(capsys, vault, "zürafa akasya"))) == 1
    assert {"index.sqlite", "last_full_sync.json", "embedding.json"} <= set(copied)
    assert not {"last-yakala.json", "baska.sqlite"} & set(copied)


def test_messages_the_hook_never_answers_say_so(tmp_path, capsys, monkeypatch):
    vault = tmp_path / "kasa"
    init_vault(vault)
    _write(vault, "Bilgi/Kavramlar/a.md", "# A\n\nzürafa akasya")
    report = "<task-notification> zürafa akasya"
    assert _hook(vault, report, tmp_path) == []
    lines = _ask(capsys, vault, report)
    assert len(lines) == 1 and "otomatik bildirim" in lines[0]
    monkeypatch.setenv("BRAIN_ELEVEN_MODE", "orchestra")
    assert _hook(vault, "zürafa akasya", tmp_path) == []
    lines = _ask(capsys, vault, "zürafa akasya")
    assert len(lines) == 1 and "orchestra" in lines[0]


def test_a_note_that_passes_the_gate_but_does_not_fit(tmp_path, capsys, monkeypatch):
    vault = tmp_path / "kasa"
    init_vault(vault)
    for name in "ab":
        _write(vault, f"Bilgi/Kavramlar/{name}.md", "# Aynı\n\nzürafa akasya " + "kelime " * 8)
    monkeypatch.setattr(hooks, "MAX_PROMPT_CHARS", 230)
    text = "\n".join(_ask(capsys, vault, "zürafa akasya"))
    assert text.count(": verildi") == 1 and text.count("eşiği geçti ama kalan yere sığmadı") == 1, text
