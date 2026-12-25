"""receipt --client: yeni araç etiketleri, manual varsayılanı, eski kayıtlar, MCP brain_receipt client."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.mcp_server import RECEIPT_CLIENTS
from brain_eleven.vault import init_vault, note_read

NEW = ["codex", "antigravity", "opencode", "gemini"]


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)
    v = tmp_path / "kasa"
    init_vault(v)
    return v


def _run(vault, capsys, *args):
    rc = main(["--vault", str(vault), *args])
    return rc, capsys.readouterr().out


def _receipt(vault, capsys, summary, *extra):
    rc, out = _run(vault, capsys, "receipt", summary, "--event-id", "ev-" + summary.replace(" ", "-"), *extra)
    assert rc == 0, out
    return json.loads(out)


def test_constant_order_and_contract(vault, capsys):
    assert RECEIPT_CLIENTS == ["claude", "manual", "orchestra", *NEW]
    rc, out = _run(vault, capsys, "contract", "--json")
    assert rc == 0
    commands = json.loads(out)["commands"]
    if isinstance(commands, list):
        receipt = next(c for c in commands if c["name"] == "receipt")
    else:
        receipt = commands["receipt"]
    assert receipt["clients"] == RECEIPT_CLIENTS


def test_cli_antigravity_and_all_new_names(vault, capsys):
    for name in NEW:
        res = _receipt(vault, capsys, f"is {name}", "--client", name)
        assert note_read(vault, res["path"])["frontmatter"]["client"] == name


def test_default_is_manual(vault, capsys):
    res = _receipt(vault, capsys, "varsayilan")
    assert note_read(vault, res["path"])["frontmatter"]["client"] == "manual"


def test_invalid_client_is_argparse_error(vault, capsys):
    with pytest.raises(SystemExit) as e:
        main(["--vault", str(vault), "receipt", "x", "--client", "vscode"])
    assert e.value.code == 2
    assert not list((vault / "Sonuçlar").glob("*.md"))


def test_old_manual_record_untouched_and_readable(vault, capsys):
    old = vault / "Sonuçlar" / "eski-kayit.md"
    old.parent.mkdir(exist_ok=True)
    text = "---\ntype: receipt\nclient: manual\nsummary: eskiozgunterim\n---\n\neskiozgunterim\n"
    old.write_bytes(text.encode("utf-8"))
    _receipt(vault, capsys, "yeni", "--client", "antigravity")
    assert old.read_bytes() == text.encode("utf-8")
    assert note_read(vault, "Sonuçlar/eski-kayit.md")["frontmatter"]["client"] == "manual"


def _spawn(vault, *extra):
    env = os.environ.copy()
    root = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return subprocess.Popen(
        [sys.executable, "-m", "brain_eleven", "--vault", str(vault), "mcp", *extra],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )


def _rpc(proc, obj):
    proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
    proc.stdin.flush()
    return json.loads(proc.stdout.readline().decode("utf-8"))


def test_mcp_brain_receipt_client(vault):
    proc = _spawn(vault, "--client", "codex")
    try:
        tools = _rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
        schema = next(t for t in tools if t["name"] == "brain_receipt")["inputSchema"]
        assert schema["properties"]["client"]["enum"] == RECEIPT_CLIENTS
        assert "client" not in schema["required"]

        def call(i, args):
            return _rpc(proc, {"jsonrpc": "2.0", "id": i, "method": "tools/call",
                               "params": {"name": "brain_receipt", "arguments": args}})

        r = call(2, {"summary": "mcp client", "event_id": "m1", "client": "antigravity"})["result"]
        assert note_read(vault, r["structuredContent"]["path"])["frontmatter"]["client"] == "antigravity"
        r = call(3, {"summary": "mcp default", "event_id": "m2"})["result"]
        assert note_read(vault, r["structuredContent"]["path"])["frontmatter"]["client"] == "codex"

        before = sorted(p.name for p in (vault / "Sonuçlar").glob("*.md"))
        bad = call(4, {"summary": "mcp bad", "event_id": "m3", "client": "vscode"})
        assert bad.get("error") or bad["result"]["isError"] is True
        assert sorted(p.name for p in (vault / "Sonuçlar").glob("*.md")) == before
        proc.stdin.close()
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_a_cut_off_write_is_not_taken_for_the_receipt(tmp_path, monkeypatch):
    from brain_eleven.vault import init_vault, note_read, write_receipt
    from brain_eleven.vault.hooks import _current_receipt_names

    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    vault = tmp_path / "kasa"
    init_vault(vault)
    (vault / "Sonuçlar").mkdir(exist_ok=True)
    (vault / "Sonuçlar" / ".b11tmp-abc.md").write_text("---\nid: x\ntype: receipt\nevent_id: ev-1\n---\n\nyarım\n", encoding="utf-8")
    assert _current_receipt_names(vault) == []
    res = write_receipt(vault, summary="iş bitti", event_id="ev-1")
    assert res["status"] == "CREATED" and note_read(vault, res["path"])["frontmatter"]["event_id"] == "ev-1"
    assert write_receipt(vault, summary="iş bitti", event_id="ev-1")["path"] == res["path"]


def test_receipt_in_an_unknown_repo_uses_the_repo_name(vault, tmp_path, capsys, monkeypatch):
    repo = tmp_path / "kod" / "Balık Oyunu"
    main_git = repo / ".git" / "worktrees" / "cesur"
    main_git.mkdir(parents=True)
    (main_git / "commondir").write_text("../..", encoding="utf-8")
    tree = repo / ".claude" / "worktrees" / "cesur"
    (repo / "src" / "ui").mkdir(parents=True)
    tree.mkdir(parents=True)
    (tree / ".git").write_text(f"gitdir: {main_git}", encoding="utf-8")
    plain = tmp_path / "kod" / "notlarim"  # not a repository: the folder name, as before
    plain.mkdir()
    for where, name in ((repo, "Balık Oyunu"), (repo / "src" / "ui", "Balık Oyunu"), (tree, "Balık Oyunu"), (plain, "notlarim")):
        monkeypatch.chdir(where)
        res = _receipt(vault, capsys, f"is {where.name}")
        assert note_read(vault, res["path"])["frontmatter"]["project"] == name
