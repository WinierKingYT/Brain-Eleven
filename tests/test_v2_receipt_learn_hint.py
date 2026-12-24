import json
import shlex

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import write_learning, write_receipt

LASTING = "Karar: Redux yerine Zustand kullanılacak"


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    root = tmp_path / "kasa"
    for name in (".obsidian", "Companion"):
        (root / name).mkdir(parents=True)
    return root


def test_hint_only_on_a_new_lasting_receipt(vault):
    first = write_receipt(vault, LASTING, project="Oyun")
    assert set(first["learn_hint"]) == {"ask", "command"}
    assert not (vault / "Bilgi").exists()  # the receipt itself writes no note
    assert "learn_hint" not in write_receipt(vault, LASTING, project="Oyun")
    assert "learn_hint" not in write_receipt(vault, "Ana sayfa tasarımı bitti", project="Oyun")


@pytest.mark.parametrize("summary,project", [(LASTING, "Oyun"), ('--sil: "a" yerine `b` $(c) çünkü \'d\'', '-p"`$ x')])
def test_filled_command_writes_one_sourced_note(vault, capsys, summary, project):
    res = write_receipt(vault, summary, project=project)
    argv = shlex.split(res["learn_hint"]["command"].replace("<dersi buraya yaz>", "Zustand daha az kod istiyor."))
    capsys.readouterr()
    assert main(["--vault", str(vault), *argv[3:]]) in (0, None)
    out = json.loads(capsys.readouterr().out)
    note = (vault / out["path"]).read_text(encoding="utf-8")
    assert res["path"] in note and "soz: ajan" in note


def test_project_name_survives_and_unfilled_command_is_refused(vault):
    command = shlex.split(write_receipt(vault, LASTING, project="C# & R+D (yeni)")["learn_hint"]["command"])
    assert command[command.index("--project") + 1] == "C# & R+D (yeni)"
    with pytest.raises(ValueError):
        write_learning(vault, command[4], command[5])
