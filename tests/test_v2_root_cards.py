"""Handover cards (Last-Session, Threads, Kurallar) are refused in the vault root and doctor shows ones already there."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from brain_eleven.runtime.mcp_server import BrainMcpServer
from brain_eleven.vault import doctor, init_vault, note_create, note_delete, note_edit, note_read, note_restore, sync_vault
from brain_eleven.vault.doctor import format_doctor_summary

ROOT = Path(__file__).resolve().parents[1]
CARDS = ["Last-Session.md", "Threads.md", "Kurallar.md", "last-session.md", "THREADS.MD"]


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "Kasa"
    init_vault(root)
    return root


def _cli(vault, tmp_path, *argv):
    env = {**os.environ, "BRAIN_ELEVEN_STATE_DIR": str(tmp_path / "state")}
    return subprocess.run(
        [sys.executable, "-m", "brain_eleven", "--vault", str(vault), *argv],
        cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8",
    )


def _mcp(server, name, args):
    resp = server.handle_message(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    )
    return resp["result"]


@pytest.mark.parametrize("card", CARDS)
def test_note_create_and_edit_refuse_root_card_with_right_path(vault, card):
    with pytest.raises(ValueError) as e:
        note_create(vault, card, "# x\n")
    assert "Projeler/" in str(e.value) and "Companion/" in str(e.value)
    with pytest.raises(ValueError) as e2:
        note_edit(vault, card, expected_hash="abc", append="x")
    assert "Projeler/" in str(e2.value) and "Companion/" in str(e2.value)
    assert not any(p.name.casefold() == card.casefold() for p in vault.iterdir())


@pytest.mark.parametrize("card", ["Last-Session.md", "Threads.md", "Kurallar.md"])
def test_cli_and_mcp_return_same_error(vault, tmp_path, card):
    with pytest.raises(ValueError) as direct:
        note_create(vault, card, "# x\n")
    msg = str(direct.value)

    out = _cli(vault, tmp_path, "note-create", card, "--content", "# x\n")
    assert out.returncode != 0 and msg in (out.stdout + out.stderr)
    out = _cli(vault, tmp_path, "note-edit", card, "--expected-hash", "abc", "--append", "x")
    assert out.returncode != 0 and msg in (out.stdout + out.stderr)

    for server in (BrainMcpServer(vault, client="t", allow_all_projects=True), BrainMcpServer(vault, project="Alpha", client="t")):
        res = _mcp(server, "brain_note_create", {"path": card, "content": "# x\n"})
        assert res["isError"] is True and res["structuredContent"]["error"] == msg
        res = _mcp(server, "brain_note_edit", {"path": card, "expected_sha256": "abc", "append": "x"})
        assert res["isError"] is True and res["structuredContent"]["error"] == msg
    assert not (vault / card).exists()


def test_right_places_still_work(vault):
    # init_vault already creates Companion/Last-Session.md: editing it must still work.
    cur = note_read(vault, "Companion/Last-Session.md")
    assert note_edit(vault, "Companion/Last-Session.md", expected_hash=cur["sha256"], append="- yeni\n")["status"] == "UPDATED"
    r = note_create(vault, "Projeler/Alpha/Threads.md", "# Konular\n\nicerik\n")
    assert r["status"] == "CREATED"
    cur = note_read(vault, "Projeler/Alpha/Threads.md")
    assert note_edit(vault, "Projeler/Alpha/Threads.md", expected_hash=cur["sha256"], append="- yeni\n")["status"] == "UPDATED"
    server = BrainMcpServer(vault, project="Alpha", client="t")
    res = _mcp(server, "brain_note_create", {"path": "Projeler/Alpha/Kurallar.md", "content": "# K\n\nx\n"})
    assert res["isError"] is False


def test_preexisting_root_card_in_doctor_and_still_readable(vault, tmp_path):
    card = vault / "Last-Session.md"
    card.write_text("# Eski\n\nkökte kalmış\n", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    before = card.read_bytes()
    res = doctor(vault, home=home)
    assert [c["path"] for c in res["root_cards"]] == ["Last-Session.md"]
    assert any("Last-Session.md" in a and "Companion/" in a for a in res["advice"])
    summary = format_doctor_summary(res)
    warn = [ln for ln in summary.splitlines() if "devir kartı" in ln]
    assert len(warn) == 1 and "Last-Session.md" in warn[0] and "Projeler/<proje>/Last-Session.md" in warn[0]
    out = _cli(vault, tmp_path, "doctor", "--home", str(home), "--ozet")
    assert "Last-Session.md" in out.stdout
    assert card.read_bytes() == before
    assert "kökte kalmış" in note_read(vault, "Last-Session.md")["body"]


def test_doctor_without_root_cards_has_empty_list(vault, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    res = doctor(vault, home=home)
    assert res["root_cards"] == []
    assert "devir kartı" not in format_doctor_summary(res)


def test_restore_brings_a_deleted_root_card_back(vault):
    # Accepted: restore is undo, so it may recreate a card that create/edit refuse.
    card = vault / "Threads.md"
    card.write_text("# Eski kart\n", encoding="utf-8")
    sync_vault(vault)
    note_delete(vault, "Threads.md", expected_hash=note_read(vault, "Threads.md")["sha256"], reason="kök kart")
    assert not card.exists()
    assert note_restore(vault, "Threads.md")["status"] == "RESTORED"
    assert card.read_text(encoding="utf-8") == "# Eski kart\n"
