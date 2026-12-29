"""B15: model cards come from the index at SessionStart/SubagentStart; same text as walking the vault."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from brain_eleven.vault import hooks as hooks_mod
from brain_eleven.vault import init_vault
from brain_eleven.vault.index import sync_vault

FIXTURE = Path(__file__).resolve().parents[1] / "evals" / "retrieval" / "fixture_vault"


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)


def _write(vault, rel, fm, body):
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    head = "".join(f"{k}: {v}\n" for k, v in fm.items())
    path.write_text(f"---\n{head}---\n{body}\n", encoding="utf-8")


def _both(vault, project, monkeypatch):
    monkeypatch.setattr(hooks_mod, "MODEL_CARDS_FROM_INDEX", True)
    fast = hooks_mod._collect_model_cards(vault, project, max_chars=4000)
    monkeypatch.setattr(hooks_mod, "MODEL_CARDS_FROM_INDEX", False)
    slow = hooks_mod._collect_model_cards(vault, project, max_chars=4000)
    return fast, slow


def test_index_path_matches_walk_on_mixed_cards(tmp_path, monkeypatch):
    vault = tmp_path / "kasa"
    init_vault(vault)
    _write(vault, "Companion/karne-opus.md", {"title": "Model karnesi - Opus", "type": "model_card"}, "Her yamadan sonra test.")
    _write(vault, "Bilgi/Kavramlar/z.md", {"title": "Rastgele", "topic": "Model karnesi: Sonnet"}, "Uzun dosyada dikkat.")
    _write(vault, "Bilgi/a/b/derin.md", {"title": "Model Karnesi derin"}, "Derin klasörde kart.")
    _write(vault, "Bilgi/a.md", {"title": "Model karnesi kök"}, "Klasörden önce dosya.")
    _write(vault, "Projeler/demo/karne.md", {"title": "Model karnesi - demo", "type": "model_card", "project": "demo"}, "Demo kartı.")
    _write(vault, "Projeler/diger/karne.md", {"title": "Model karnesi - diger", "type": "model_card", "project": "diger"}, "Başka proje.")
    _write(vault, "Arşiv/eski-karne.md", {"title": "Model karnesi - eski", "type": "model_card"}, "Arşivde.")
    _write(vault, "Bilgi/gizli.md", {"title": "Model karnesi gizli", "visibility": "private"}, "Gizli.")
    sync_vault(vault)

    for project in (None, "demo"):
        fast, slow = _both(vault, project, monkeypatch)
        assert fast == slow
    text, refs = _both(vault, "demo", monkeypatch)[0]
    assert "Demo kartı." in text and "Başka proje." not in text
    assert "Arşivde." not in text and "Gizli." not in text
    assert "Companion/karne-opus.md" in refs


def test_index_path_reads_only_candidates_on_fixture(tmp_path, monkeypatch):
    vault = tmp_path / "kasa"
    shutil.copytree(FIXTURE, vault)
    sync_vault(vault)
    fast, slow = _both(vault, "ai-tv", monkeypatch)
    assert fast == slow and fast[0]

    reads = []
    real = hooks_mod._read_public_note
    monkeypatch.setattr(hooks_mod, "MODEL_CARDS_FROM_INDEX", True)
    monkeypatch.setattr(hooks_mod, "_read_public_note", lambda root, rel: reads.append(rel) or real(root, rel))
    hooks_mod._collect_model_cards(vault, "ai-tv")
    assert 0 < len(reads) <= 3


def test_hash_in_state_path_uses_index(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "s#1"))
    vault = tmp_path / "kasa"
    init_vault(vault)
    _write(vault, "Companion/karne.md", {"type": "model_card"}, "Her yamadan sonra test.")
    sync_vault(vault)

    def unexpected_walk(root):
        pytest.fail("Model kartı dizinden okunmalı")

    monkeypatch.setattr(hooks_mod, "_walk_model_card_candidates", unexpected_walk)
    text, refs = hooks_mod._collect_model_cards(vault, None)
    assert "Her yamadan sonra test." in text
    assert "Companion/karne.md" in refs


def test_missing_index_falls_back_to_walk(tmp_path, monkeypatch):
    vault = tmp_path / "kasa"
    init_vault(vault)
    _write(vault, "Companion/karne-opus.md", {"title": "Model karnesi - Opus", "type": "model_card"}, "Her yamadan sonra test.")
    calls = []

    def missing_index(root):
        calls.append(root)
        return tmp_path / "yok" / "index.sqlite"

    monkeypatch.setattr(hooks_mod, "index_db_path", missing_index)
    text, _ = hooks_mod._collect_model_cards(vault, None)
    assert calls == [vault]
    assert "Her yamadan sonra test." in text
