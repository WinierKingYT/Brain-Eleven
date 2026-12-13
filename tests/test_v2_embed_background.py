"""B16: vectors stay current by themselves (detached `embed sync` on SessionStart) and install turns on auto mode."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain_eleven.runtime.install import install
from brain_eleven.vault import (
    disable_embeddings,
    enable_embeddings,
    init_vault,
    load_embed_config,
    note_create,
    set_embed_fn_override,
    sync_embeddings,
)
from brain_eleven.vault import embeddings as emb_mod
from brain_eleven.vault.doctor import doctor
from brain_eleven.vault.hooks import handle_session_start
from brain_eleven.vault.index import sync_vault


def _fake_embed(texts, model, dims, timeout):
    return [[1.0, 0.0, 0.0, 0.0] for _ in texts]


@pytest.fixture(autouse=True)
def _reset() -> None:
    set_embed_fn_override(None)
    emb_mod.set_bg_spawn_override(None)
    yield
    set_embed_fn_override(None)
    emb_mod.set_bg_spawn_override(None)


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    vault = tmp_path / "Kasa"
    init_vault(vault)
    note_create(
        vault,
        "Bilgi/Kavramlar/Ilk.md",
        "# Ilk Not\n\nilk notun govdesi\n",
        frontmatter={"title": "Ilk Not", "type": "learning", "scope": "global"},
        allow_similar=True,
    )
    return vault, home


def _write_outside_brain(vault: Path) -> str:
    rel = "Bilgi/Kavramlar/Obsidian-Notu.md"
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\ntitle: Obsidian Notu\ntype: learning\n---\n# Obsidian Notu\n\nelle yazildi\n", encoding="utf-8")
    return rel


def test_b16_install_turns_on_auto_mode_once_and_keeps_owner_choice(tmp_path, monkeypatch):
    vault, home = _setup(tmp_path, monkeypatch)
    res = install(vault, home=home, set_default=False)
    assert res["embeddings"] == {"changed": True, "mode": "auto"}
    cfg = load_embed_config(vault)
    assert cfg["enabled"] is True and cfg["auto"] is True

    again = install(vault, home=home, set_default=False)
    assert again["embeddings"] == {"changed": False, "mode": "auto"}

    disable_embeddings(vault)
    kept = install(vault, home=home, set_default=False)
    assert kept["embeddings"] == {"changed": False, "mode": "off"}
    assert load_embed_config(vault)["enabled"] is False


def test_b16_backlog_and_background_start_rules(tmp_path, monkeypatch):
    vault, _ = _setup(tmp_path, monkeypatch)
    started: list[Path] = []

    # Vectors off: nothing starts.
    assert emb_mod.maybe_start_background_sync(vault)["reason"] == "disabled"

    set_embed_fn_override(_fake_embed)
    emb_mod.set_bg_spawn_override(lambda root: started.append(root))
    enable_embeddings(vault, model="fake-embed", dims=4)
    sync_embeddings(vault)
    assert emb_mod.embed_backlog(vault) == ("", [])
    assert emb_mod.maybe_start_background_sync(vault, now=1000.0)["reason"] == "up_to_date"

    rel = _write_outside_brain(vault)
    sync_vault(vault)
    digest, paths = emb_mod.embed_backlog(vault)
    assert paths == [rel] and digest

    out = emb_mod.maybe_start_background_sync(vault, now=2000.0)
    assert out == {"started": True, "notes": 1}
    assert started == [vault]
    # Within the interval nothing starts again.
    assert emb_mod.maybe_start_background_sync(vault, now=2100.0)["reason"] == "recent"
    # The same unchanged backlog is not retried for hours (e.g. a note that keeps failing).
    assert emb_mod.maybe_start_background_sync(vault, now=2000.0 + 3600)["reason"] == "same_backlog"
    assert emb_mod.maybe_start_background_sync(vault, now=2000.0 + 7 * 3600)["started"] is True

    # Once synced, the backlog is empty.
    sync_embeddings(vault)
    assert emb_mod.embed_backlog(vault) == ("", [])


def test_b16_auto_mode_without_ollama_never_starts(tmp_path, monkeypatch):
    vault, _ = _setup(tmp_path, monkeypatch)
    enable_embeddings(vault, model="fake-embed", dims=4, auto=True)
    monkeypatch.setattr(emb_mod, "_check_ollama_reachable", lambda url, timeout=0.8: (False, []))
    emb_mod.set_bg_spawn_override(lambda root: pytest.fail("must not start"))
    assert emb_mod.maybe_start_background_sync(vault)["reason"] == "inactive:ollama_unreachable"


def test_b16_session_start_starts_sync_for_note_edited_outside_brain(tmp_path, monkeypatch):
    vault, _ = _setup(tmp_path, monkeypatch)
    set_embed_fn_override(_fake_embed)
    enable_embeddings(vault, model="fake-embed", dims=4)
    sync_embeddings(vault)
    rel = _write_outside_brain(vault)

    started: list[Path] = []
    emb_mod.set_bg_spawn_override(lambda root: (started.append(root), sync_embeddings(root)))
    handle_session_start(vault, {"cwd": str(tmp_path), "session_id": "s1"})
    assert started == [vault]
    assert emb_mod.embed_backlog(vault) == ("", [])

    monkeypatch.setattr(emb_mod, "BACKGROUND_SYNC", False)
    (vault / rel).write_text((vault / rel).read_text(encoding="utf-8") + "\nyeni satir\n", encoding="utf-8")
    handle_session_start(vault, {"cwd": str(tmp_path), "session_id": "s2"})
    assert started == [vault]


def test_b16_spawn_uses_fixed_argv_and_detaches(tmp_path, monkeypatch):
    calls: list[tuple[list[str], dict]] = []

    class _P:
        def __init__(self, cmd, **kw):
            calls.append((cmd, kw))

    import subprocess

    monkeypatch.setattr(subprocess, "Popen", _P)
    emb_mod._spawn_embed_sync_process(tmp_path)
    cmd, kw = calls[0]
    assert cmd[1:] == ["-m", "brain_eleven", "--vault", str(tmp_path), "embed", "sync", "--batch-size", "8"]
    assert kw["stdout"] is subprocess.DEVNULL and kw["stdin"] is subprocess.DEVNULL
    assert kw.get("start_new_session") or kw.get("creationflags")
    assert "shell" not in kw
    # The repo root is on the child's path even when Brain-Eleven is not pip-installed.
    assert kw["env"]["PYTHONPATH"].split(__import__("os").pathsep)[0] == str(Path(emb_mod.__file__).resolve().parents[2])


def test_b16_doctor_names_the_one_command_when_model_missing(tmp_path, monkeypatch):
    vault, home = _setup(tmp_path, monkeypatch)
    install(vault, home=home, set_default=False)
    monkeypatch.setattr(emb_mod, "_check_ollama_reachable", lambda url, timeout=0.8: (True, ["llama3:latest"]))
    res = doctor(vault, home=home)
    assert res["embeddings"]["auto"] == {"active": False, "reason": "model_missing"}
    assert any("ollama pull bge-m3" in a for a in res["advice"])

    monkeypatch.setattr(emb_mod, "_check_ollama_reachable", lambda url, timeout=0.8: (False, []))
    res = doctor(vault, home=home)
    assert res["embeddings"]["auto"]["reason"] == "ollama_unreachable"
    assert not any("ollama pull" in a for a in res["advice"])
