from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import dispatch_hook, init_vault, note_create, note_read, standard_init, standard_record, write_learning


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    root = tmp_path / "kasa"
    init_vault(root)
    return root


def _add(vault: Path, tmp_path: Path, capsys, label: str, *extra: str) -> tuple[int, dict]:
    folder = tmp_path / label.replace(" ", "-")
    folder.mkdir(exist_ok=True)
    code = main(["--vault", str(vault), "project", "add", str(folder), "--label", label, *extra])
    return code, json.loads(capsys.readouterr().out)


def _rule(vault: Path, project: str, text: str) -> None:
    note_create(
        vault, f"Projeler/{project}/Kurallar.md", f"# {project} kuralları\n\n- **kural:** {text}\n",
        frontmatter={"title": f"{project} kuralları", "type": "rules", "project": project, "soz": "eleven-karar"}, allow_similar=True,
    )


def test_a_new_project_starts_with_earlier_decisions_style_and_lessons(vault, tmp_path, capsys):
    _add(vault, tmp_path, capsys, "robloxdisign")
    _add(vault, tmp_path, capsys, "Eski Oyun")
    _add(vault, tmp_path, capsys, "Müşteri Roblox", "--client-project")
    _rule(vault, "robloxdisign", "Evler kır evi stilinde olsun.")
    _rule(vault, "Eski Oyun", "Müzik kısa olsun.")
    _rule(vault, "Müşteri Roblox", "Gizli müşteri rengi mor.")
    write_learning(vault, "Roblox kasaba haritası parça sınırı", "Kasaba haritası tek parça yüklenirse donar.", project="robloxdisign", soz="ajan")
    slug = standard_init(vault, "Roblox evi", tags=["roblox", "ev"])["slug"]
    standard_record(vault, slug, outcome="ok", source="kır evi", verdict="begendi", reason="sıcak renkler", soz="eleven-fikir")
    standard_record(vault, slug, outcome="ok", source="taş ev", verdict="begendi", reason="kalın duvar")

    code, out = _add(vault, tmp_path, capsys, "Yeni Kasaba", "--konu", "Roblox için kasaba haritası ve ev", "--benzer", "eski oyun")
    assert code == 0 and out["start_note"]["status"] == "CREATED"
    assert out["start_note"]["similar_projects"] == ["Eski Oyun", "robloxdisign"]
    note = note_read(vault, "Projeler/Yeni Kasaba/Başlangıç.md")
    body = note["body"]
    assert "Eleven'ın kararı" in body and "kır evi stilinde" in body and "Müzik kısa" in body
    assert "tek parça yüklenirse donar" in body
    assert "beğendi · kır evi · Eleven: sıcak renkler" in body
    assert "kalın duvar" not in body  # the agent's guess is not given as his word
    assert "mor" not in body and "Müşteri" not in body

    start = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s", "cwd": str(tmp_path / "Yeni-Kasaba"), "source": "startup"})
    assert "Projeler/Yeni Kasaba/Başlangıç" in start["hookSpecificOutput"]["additionalContext"]

    # a second run never overwrites the note or adds the reminder again
    threads = note_read(vault, "Projeler/Yeni Kasaba/Threads.md")["sha256"]
    _, again = _add(vault, tmp_path, capsys, "Yeni Kasaba", "--konu", "başka konu Roblox")
    assert again["start_note"]["status"] == "EXISTS"
    assert note_read(vault, "Projeler/Yeni Kasaba/Başlangıç.md")["sha256"] == note["sha256"]
    assert note_read(vault, "Projeler/Yeni Kasaba/Threads.md")["sha256"] == threads


def test_nothing_that_fits_writes_no_note_and_bad_input_is_refused(vault, tmp_path, capsys):
    _add(vault, tmp_path, capsys, "Gizli İş", "--client-project")
    _rule(vault, "Gizli İş", "Logo mor.")
    code, out = _add(vault, tmp_path, capsys, "Boş Proje", "--konu", "esnaf randevu sitesi")
    assert code == 0 and out["start_note"] == {"status": "NOTHING_FOUND", "path": None}
    assert not (vault / "Projeler/Boş Proje/Başlangıç.md").exists()
    for extra in (["--benzer", "x"], ["--konu", " "], ["--konu", "site", "--benzer", "yok böyle"], ["--konu", "site", "--benzer", "Gizli İş"]):
        code, out = _add(vault, tmp_path, capsys, "Hatalı", *extra)
        assert code == 2 and out["status"] == "FAILED"


def test_client_notes_stay_out_however_the_name_is_written(vault, tmp_path, capsys):
    _add(vault, tmp_path, capsys, "Müşteri İş", "--client-project")
    for i, (folder, project) in enumerate([("x", "musteri-is"), ("x", "MÜŞTERİ  İŞ"), ("Müşteri İş", "Eski")]):
        note_create(vault, f"Projeler/{folder}/k{i}.md", f"# Fener kararı {i}\n\nFener gizli{i} renkte olsun.\n",
                    frontmatter={"title": f"Fener kararı {i}", "type": "decision", "project": project}, allow_similar=True)
    _, out = _add(vault, tmp_path, capsys, "Yeni Fener", "--konu", "fener kararı musteri rengi")
    assert out["start_note"]["status"] == "NOTHING_FOUND"
    code, _ = _add(vault, tmp_path, capsys, "Yeni Fener", "--konu", "fener", "--benzer", "musteri-is")
    assert code == 2


def test_one_bad_source_and_a_changed_threads_note_do_not_lose_the_start_note(vault, tmp_path, capsys, monkeypatch):
    from brain_eleven.vault import writer

    for name, extra in (("iyi", ""), ("kotu", "description: 'fener password=Hunter2xyz9988 kullan'\n")):
        path = vault / f"Projeler/eski/{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\ntitle: Fener {name}\ntype: decision\nproject: eski\n{extra}---\n\nFener {name} kararı.\n", encoding="utf-8")
    real, raced = writer.note_edit, []

    def racing(root, rel, **kw):
        if rel.endswith("Threads.md") and not raced:
            raced.append(1)
            real(root, rel, expected_hash=note_read(root, rel)["sha256"], append="- [ ] Elle eklenen satır\n")
        return real(root, rel, **kw)

    monkeypatch.setattr(writer, "note_edit", racing)
    long_topic = "fener <!-- " + "uzun " * 200
    _, out = _add(vault, tmp_path, capsys, "Yeni Fener", "--konu", long_topic, "--benzer", "eski")
    assert out["start_note"]["status"] == "CREATED" and out["start_note"]["notes"] == 1
    body = note_read(vault, "Projeler/Yeni Fener/Başlangıç.md")["body"]
    assert "Fener iyi kararı" in body and "kotu" not in body and "<!--" not in body and len(body) < 1200
    threads = note_read(vault, "Projeler/Yeni Fener/Threads.md")["body"]
    assert threads.count("Yeni Fener/Başlangıç]]") == 1 and "Elle eklenen satır" in threads


def test_a_secret_in_the_topic_is_refused_before_anything_is_written(vault, tmp_path, capsys):
    code, _ = _add(vault, tmp_path, capsys, "Gizli Konu", "--konu", "fener password=Hunter2xyz9988")
    assert code == 2 and not (vault / "Projeler/Gizli Konu").exists()
