"""Tests for G6: 11-Orchestration CLI contract & hook silence mode."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from brain_eleven import __version__
from brain_eleven.__main__ import main
from brain_eleven.runtime import launcher
from brain_eleven.vault import dispatch_hook, init_vault, note_create, note_read, state_dir_for_vault


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_g6_orchestra_mode_silences_all_hooks_and_leaves_state_unchanged(tmp_path, monkeypatch, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)
    note_create(vault, "Bilgi/Kavramlar/orc.md", "# Orc\n\norkestrasyon test notu")
    before_state = _snapshot_tree(state_dir_for_vault(vault))

    monkeypatch.setenv("BRAIN_ELEVEN_MODE", "orchestra")
    events = (
        ("SessionStart", {"session_id": "s1", "cwd": str(tmp_path)}),
        ("UserPromptSubmit", {"session_id": "s1", "cwd": str(tmp_path), "prompt": "orkestrasyon test notu"}),
        ("PreCompact", {"session_id": "s1", "cwd": str(tmp_path), "compact_summary": "ozet"}),
        ("Stop", {"session_id": "s1", "cwd": str(tmp_path)}),
        ("SessionEnd", {"session_id": "s1", "cwd": str(tmp_path)}),
        ("SubagentStart", {"session_id": "s1", "cwd": str(tmp_path)}),
        ("PostToolUse", {"session_id": "s1", "tool_name": "Skill", "tool_input": {"skill": "beyin"}}),
        ("UserPromptExpansion", {"session_id": "s1", "prompt": "/beyin"}),
    )
    for event, payload in events:
        assert dispatch_hook(vault, "claude", event, payload) == {}
        capsys.readouterr()
        monkeypatch.setattr(
            "sys.stdin",
            type("FakeStdin", (), {"buffer": io.BytesIO(json.dumps(payload).encode("utf-8"))})(),
        )
        assert launcher.main(["--vault", str(vault), "--client", "claude", "--event", event]) == 0
        assert json.loads(capsys.readouterr().out) == {}

    after_state = _snapshot_tree(state_dir_for_vault(vault))
    assert after_state == before_state


def test_g6_contract_context_filters_receipt_event_id_and_standard_list(tmp_path, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)

    # contract --json works even without passing --vault
    capsys.readouterr()
    assert main(["contract", "--json"]) == 0
    contract = json.loads(capsys.readouterr().out)
    assert contract["contract"] == 1
    assert contract["version"] == __version__
    cmd_names = {c["name"] for c in contract["commands"]}
    assert {"context", "receipt", "standard-init", "standard-list", "standard-record", "contract"} <= cmd_names

    # context --type and --tag repeatable filters + G2 scope + stable keys
    note_create(
        vault,
        "Projeler/ProjeX/k1.md",
        "# K1\n\norkestra tasarim kurali",
        frontmatter={"type": "decision", "project": "ProjeX", "tags": ["mimari", "cli"]},
    )
    note_create(
        vault,
        "Projeler/ProjeX/k2.md",
        "# K2\n\norkestra tasarim kavrami",
        frontmatter={"type": "learning", "project": "ProjeX", "tags": ["mimari"]},
    )
    note_create(
        vault,
        "Projeler/Baska/gizli-k3.md",
        "# K3\n\norkestra tasarim kurali",
        frontmatter={"type": "decision", "project": "Baska", "tags": ["mimari"]},
    )

    assert (
        main(
            [
                "--vault",
                str(vault),
                "context",
                "orkestra tasarim",
                "--project",
                "ProjeX",
                "--type",
                "decision",
                "--tag",
                "mimari",
            ]
        )
        == 0
    )
    ctx_out = json.loads(capsys.readouterr().out)
    assert [h["rel_path"] for h in ctx_out["hits"]] == ["Projeler/ProjeX/k1.md"]
    hit = ctx_out["hits"][0]
    assert {"rel_path", "title", "note_type", "project", "sha256", "score", "snippet"} <= set(hit.keys())

    # receipt --client orchestra --event-id deduplicates even with different summary
    assert (
        main(
            [
                "--vault",
                str(vault),
                "receipt",
                "İlk orkestra koşusu bitti",
                "--project",
                "ProjeX",
                "--client",
                "orchestra",
                "--event-id",
                "ev-orc-42",
            ]
        )
        == 0
    )
    r1 = json.loads(capsys.readouterr().out)
    assert r1["status"] == "CREATED"
    assert note_read(vault, r1["path"])["frontmatter"]["event_id"] == "ev-orc-42"

    assert (
        main(
            [
                "--vault",
                str(vault),
                "receipt",
                "Tamamen farklı özet metni aynı event id ile",
                "--project",
                "ProjeX",
                "--client",
                "orchestra",
                "--event-id",
                "ev-orc-42",
            ]
        )
        == 0
    )
    r2 = json.loads(capsys.readouterr().out)
    assert r2["status"] == "DUPLICATE"
    assert r2["path"] == r1["path"]

    # standard-init with --tag/--project and standard-list --json fields
    assert (
        main(
            [
                "--vault",
                str(vault),
                "standard-init",
                "Roblox UI",
                "--domain",
                "roblox",
                "--project",
                "ProjeX",
                "--tag",
                "ui",
                "--tag",
                "luau",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert main(["--vault", str(vault), "standard-list", "--json"]) == 0
    slist = json.loads(capsys.readouterr().out)
    assert slist["count"] == 1
    item = slist["standards"][0]
    assert item["slug"] == "roblox-ui"
    assert item["domain"] == "roblox"
    assert item["project"] == "ProjeX"
    assert item["tags"] == ["ui", "luau"]
    assert item["card_path"] == "Bilgi/Standartlar/roblox-ui/Kart.md"
    assert item["trials_path"] == "Bilgi/Standartlar/roblox-ui/Denemeler.md"
