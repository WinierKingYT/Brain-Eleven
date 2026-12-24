"""Tests for G19: pure-stdlib stdio JSON-RPC 2.0 MCP server, scope lock, read-only, concurrency, mcp-config."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.mcp_server import SUPPORTED_PROTOCOL_VERSIONS
from brain_eleven.vault import init_vault, note_create, note_read, standard_init


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)


def _subproc_env() -> dict[str, str]:
    env = os.environ.copy()
    repo_root = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = repo_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def _spawn_mcp(vault: Path, *extra_args: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-m", "brain_eleven", "--vault", str(vault), "mcp", *extra_args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_subproc_env(),
    )


def _rpc(proc: subprocess.Popen[bytes], obj: dict | str) -> dict:
    assert proc.stdin and proc.stdout
    raw = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    proc.stdin.write((raw + "\n").encode("utf-8"))
    proc.stdin.flush()
    line = proc.stdout.readline()
    assert line, f"MCP server exited prematurely: stderr={proc.stderr.read() if proc.stderr else b''!r}"
    return json.loads(line.decode("utf-8"))


def test_g19_mcp_subprocess_protocol_tools_scope_readonly_and_errors(tmp_path, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)
    standard_init(vault, "MCP Standart", domain="ui", project="Alpha")
    note_create(
        vault,
        "Projeler/Alpha/Hedef.md",
        "# Alpha Hedef\n\nMCP bağlam hedefi benzersiz_odak_terimi.",
        frontmatter={"title": "Alpha Hedef", "project": "Alpha", "type": "decision"},
    )
    note_create(
        vault,
        "Projeler/Beta/Gizli.md",
        "# Beta Gizli\n\nMCP üzerinden asla sızmamalı benzersiz_odak_terimi.",
        frontmatter={"title": "Beta Gizli", "project": "Beta", "type": "decision"},
    )
    note_create(
        vault,
        "Bilgi/Kavramlar/Ozel.md",
        "# Gizli Not\n\nPrivate MCP test.",
        frontmatter={"title": "Gizli Not", "visibility": "private"},
    )

    # 1. Full read+write server scoped to Alpha with client='codex'
    proc = _spawn_mcp(vault, "--project", "Alpha", "--client", "codex")
    try:
        # Negotiate known version
        init_old = _rpc(
            proc,
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        )
        assert init_old["result"]["protocolVersion"] == "2024-11-05"

        # Unknown version falls back to latest supported
        init_new = _rpc(
            proc,
            {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}},
        )
        assert init_new["result"]["protocolVersion"] == SUPPORTED_PROTOCOL_VERSIONS[0]

        # Notification emits nothing; verified because next ping reply matches id=3 immediately
        assert proc.stdin
        proc.stdin.write((json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n").encode("utf-8"))
        proc.stdin.flush()

        pong = _rpc(proc, {"jsonrpc": "2.0", "id": 3, "method": "ping"})
        assert pong["id"] == 3 and pong["result"] == {}

        # Malformed JSON -> -32700 parse error, server keeps running
        bad_json = _rpc(proc, "{not valid json")
        assert bad_json["error"]["code"] == -32700
        pong2 = _rpc(proc, {"jsonrpc": "2.0", "id": 4, "method": "ping"})
        assert pong2["id"] == 4 and pong2["result"] == {}

        # Unknown tool -> -32601
        unk = _rpc(proc, {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "nope", "arguments": {}}})
        assert unk["error"]["code"] == -32601

        # tools/list exposes all 9 tools + annotations
        tlist = _rpc(proc, {"jsonrpc": "2.0", "id": 6, "method": "tools/list"})
        tools = {t["name"]: t for t in tlist["result"]["tools"]}
        assert {
            "brain_context",
            "brain_context_pack",
            "brain_note_read",
            "brain_links",
            "brain_standard_list",
            "brain_standard_load",
            "brain_contract",
            "brain_note_create",
            "brain_note_edit",
            "brain_note_delete",
            "brain_note_history",
            "brain_note_restore",
            "brain_receipt",
            "brain_learn",
            "brain_ask",
        } == set(tools.keys())
        assert len(tools) == 15
        assert tools["brain_standard_load"]["annotations"]["readOnlyHint"] is True
        assert tools["brain_context"]["annotations"]["readOnlyHint"] is True
        assert tools["brain_context_pack"]["annotations"]["readOnlyHint"] is True
        assert tools["brain_note_edit"]["annotations"]["destructiveHint"] is False

        # Call each read tool
        ctx = _rpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "brain_context", "arguments": {"query": "benzersiz_odak_terimi"}},
            },
        )["result"]
        assert ctx["isError"] is False
        assert [h["rel_path"] for h in ctx["structuredContent"]["hits"]] == ["Projeler/Alpha/Hedef.md"]

        # Scope cannot be widened by arguments
        for bad_args in ({"query": "benzersiz_odak_terimi", "all_projects": True}, {"query": "benzersiz_odak_terimi", "project": "Beta"}):
            widen = _rpc(
                proc,
                {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "brain_context", "arguments": bad_args}},
            )["result"]
            assert widen["isError"] is True

        # Cross-project & private note read blocked
        beta_read = _rpc(
            proc,
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "brain_note_read", "arguments": {"path": "Projeler/Beta/Gizli.md"}}},
        )["result"]
        assert beta_read["isError"] is True
        priv_read = _rpc(
            proc,
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "brain_note_read", "arguments": {"path": "Bilgi/Kavramlar/Ozel.md"}}},
        )["result"]
        assert priv_read["isError"] is True

        # Call brain_note_create, brain_note_read, brain_note_edit, brain_links
        created = _rpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "brain_note_create",
                    "arguments": {
                        "path": "Projeler/Alpha/Yeni.md",
                        "content": "# Yeni MCP Notu\n\nBağ [[Hedef]].",
                        "frontmatter": {"title": "Yeni MCP Notu", "project": "Alpha", "type": "decision"},
                    },
                },
            },
        )["result"]
        assert created["isError"] is False
        sha = created["structuredContent"]["sha256"]

        edited = _rpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "brain_note_edit",
                    "arguments": {"path": "Projeler/Alpha/Yeni.md", "expected_sha256": sha, "append": "Ek satır."},
                },
            },
        )["result"]
        assert edited["isError"] is False and edited["structuredContent"]["status"] == "UPDATED"

        links_r = _rpc(
            proc,
            {"jsonrpc": "2.0", "id": 13, "method": "tools/call", "params": {"name": "brain_links", "arguments": {"note": "Projeler/Alpha/Yeni.md"}}},
        )["result"]
        assert links_r["structuredContent"]["outgoing"][0]["target_rel"] == "Projeler/Alpha/Hedef.md"

        # brain_receipt & brain_learn record client='codex' + project='Alpha' + trace_id
        rcpt = _rpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 14,
                "method": "tools/call",
                "params": {
                    "name": "brain_receipt",
                    "arguments": {"summary": "MCP fişi", "event_id": "mcp-ev-1", "trace_id": "tr-20261204-deadbeef"},
                },
            },
        )["result"]
        assert rcpt["structuredContent"]["status"] == "CREATED"
        rcpt_fm = note_read(vault, rcpt["structuredContent"]["path"])["frontmatter"]
        assert rcpt_fm["client"] == "codex" and rcpt_fm["project"] == "Alpha" and rcpt_fm["trace_id"] == "tr-20261204-deadbeef"

        lrn = _rpc(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 15,
                "method": "tools/call",
                "params": {"name": "brain_learn", "arguments": {"title": "MCP Öğrenimi", "content": "Codex MCP ders içeriği."}},
            },
        )["result"]
        assert lrn["structuredContent"]["status"] == "CREATED"
        assert note_read(vault, lrn["structuredContent"]["path"])["frontmatter"]["client"] == "codex"

        slist = _rpc(proc, {"jsonrpc": "2.0", "id": 16, "method": "tools/call", "params": {"name": "brain_standard_list", "arguments": {}}})["result"]
        assert slist["structuredContent"]["count"] == 1

        ctr = _rpc(proc, {"jsonrpc": "2.0", "id": 17, "method": "tools/call", "params": {"name": "brain_contract", "arguments": {}}})["result"]
        assert ctr["structuredContent"]["contract"] == 1

        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    # 2. --read-only hides writes and rejects write calls
    ro = _spawn_mcp(vault, "--project", "Alpha", "--read-only")
    try:
        ro_tools = {t["name"] for t in _rpc(ro, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}
        assert "brain_note_create" not in ro_tools
        assert "brain_note_edit" not in ro_tools
        assert "brain_receipt" not in ro_tools
        assert "brain_learn" not in ro_tools
        assert "brain_ask" not in ro_tools
        assert "brain_context" in ro_tools
        assert "brain_standard_load" in ro_tools  # B3: open in read-only mode too
        denied = _rpc(ro, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "brain_receipt", "arguments": {"summary": "hayır"}}})
        assert denied["error"]["code"] == -32601
        assert ro.stdin
        ro.stdin.close()
        assert ro.wait(timeout=10) == 0
    finally:
        if ro.poll() is None:
            ro.kill()
            ro.wait(timeout=5)

    # 3. mcp-config generates snippets for all 4 clients without modifying files
    capsys.readouterr()
    for cli_name in ("claude", "codex", "gemini", "opencode"):
        assert main(["--vault", str(vault), "mcp-config", cli_name, "--project", "Alpha", "--json"]) == 0
        cfg = json.loads(capsys.readouterr().out)
        assert cfg["client"] == cli_name
        assert "brain_eleven" in cfg["snippet"]


def test_g19_two_concurrent_mcp_servers_lose_no_updates(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    note_create(vault, "Projeler/Alpha/Shared.md", "# Shared\n", frontmatter={"project": "Alpha"})

    worker_code = (
        "import json, subprocess, sys\n"
        "vault, tag, count = sys.argv[1], sys.argv[2], int(sys.argv[3])\n"
        "proc = subprocess.Popen([sys.executable, '-m', 'brain_eleven', '--vault', vault, 'mcp', '--project', 'Alpha'], stdin=subprocess.PIPE, stdout=subprocess.PIPE)\n"
        "rid = 0\n"
        "def call(tool, arguments):\n"
        "    global rid\n"
        "    rid += 1\n"
        "    proc.stdin.write((json.dumps({'jsonrpc': '2.0', 'id': rid, 'method': 'tools/call', 'params': {'name': tool, 'arguments': arguments}}) + '\\n').encode('utf-8'))\n"
        "    proc.stdin.flush()\n"
        "    return json.loads(proc.stdout.readline().decode('utf-8'))['result']\n"
        "for i in range(count):\n"
        "    while True:\n"
        "        cur = call('brain_note_read', {'path': 'Projeler/Alpha/Shared.md'})['structuredContent']\n"
        "        upd = call('brain_note_edit', {'path': 'Projeler/Alpha/Shared.md', 'expected_sha256': cur['sha256'], 'append': f'{tag}-{i}'})\n"
        "        if not upd['isError']:\n"
        "            break\n"
        "proc.stdin.close()\n"
        "sys.exit(proc.wait(timeout=10))\n"
    )
    env = _subproc_env()
    p1 = subprocess.Popen([sys.executable, "-c", worker_code, str(vault), "M1", "15"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    p2 = subprocess.Popen([sys.executable, "-c", worker_code, str(vault), "M2", "15"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out1, err1 = p1.communicate(timeout=60)
    out2, err2 = p2.communicate(timeout=60)
    assert p1.returncode == 0, err1 or out1
    assert p2.returncode == 0, err2 or out2

    lines = set(note_read(vault, "Projeler/Alpha/Shared.md")["content"].splitlines())
    for i in range(15):
        assert f"M1-{i}" in lines
        assert f"M2-{i}" in lines


def test_b2_mcp_note_read_counts_standard_card(tmp_path, monkeypatch):
    from brain_eleven.runtime.mcp_server import BrainMcpServer
    from brain_eleven.vault.standard_usage import read_usage

    vault = tmp_path / "kasa"
    init_vault(vault)
    standard_init(vault, "React Kart", domain="frontend", project="ProjeWeb", tags=["frontend"])
    server = BrainMcpServer(vault, project="ProjeWeb", client="codex")
    server._call_tool("brain_note_read", {"path": "Bilgi/Standartlar/react-kart/Kart.md"})
    rows = read_usage(vault)
    assert len(rows) == 1
    assert rows[0]["event"] == "read" and rows[0]["source"] == "mcp" and rows[0]["client"] == "codex"
    assert rows[0]["project"] == "ProjeWeb"
    monkeypatch.setenv("BRAIN_ELEVEN_MODE", "orchestra")
    server._call_tool("brain_note_read", {"path": "Bilgi/Standartlar/react-kart/Kart.md"})
    assert read_usage(vault)[-1]["source"] == "orchestra"


def test_b3_mcp_standard_load_by_slug_and_project_scope(tmp_path):
    from brain_eleven.runtime.mcp_server import BrainMcpServer

    vault = tmp_path / "kasa"
    init_vault(vault)
    standard_init(vault, "React Kart", domain="frontend", project="ProjeWeb", tags=["frontend"])
    standard_init(vault, "Gizli Kart", domain="musteri", project="Baska", tags=["musteri"])
    server = BrainMcpServer(vault, project="ProjeWeb", client="claude", read_only=True)
    one = server._call_tool("brain_standard_load", {"slug": "react-kart"})
    assert one["count"] == 1 and "### Kontrol Listesi" in one["text"]
    assert one["text"].endswith("Tam kart: Bilgi/Standartlar/react-kart/Kart.md")
    proj = server._call_tool("brain_standard_load", {})
    assert [c["slug"] for c in proj["standards"]] == ["react-kart"]
    with pytest.raises(PermissionError):
        server._call_tool("brain_standard_load", {"slug": "gizli-kart"})
