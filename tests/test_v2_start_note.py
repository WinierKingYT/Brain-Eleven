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
