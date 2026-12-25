"""Tests for G6: 11-Orchestration CLI contract & hook silence mode."""

from __future__ import annotations

from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3

import pytest

from brain_eleven import __version__
from brain_eleven.__main__ import main
from brain_eleven.runtime import launcher
from brain_eleven.vault import dispatch_hook, init_vault, note_create, note_read, search_notes, state_dir_for_vault, sync_vault
from brain_eleven.vault.index import SCHEMA_VERSION, index_db_path


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)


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
    assert "standard-load" in cmd_names  # B3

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


def test_g13_trace_id_flag_env_fallback_validation_and_dedup_unchanged(tmp_path, monkeypatch, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)

    # 1. Explicit --trace-id stored on receipt; multiple receipts share trace_id while event_id still deduplicates
    t_id = "tr-20261204-a1b2c3d4"
    capsys.readouterr()
    assert (
        main(
            [
                "--vault",
                str(vault),
                "receipt",
                "Birinci orkestra adımı",
                "--project",
                "ProjeX",
                "--client",
                "orchestra",
                "--event-id",
                "ev-1",
                "--trace-id",
                t_id,
            ]
        )
        == 0
    )
    r1 = json.loads(capsys.readouterr().out)
    assert r1["status"] == "CREATED"
    assert r1["trace_id"] == t_id
    assert note_read(vault, r1["path"])["frontmatter"]["trace_id"] == t_id

    assert (
        main(
            [
                "--vault",
                str(vault),
                "receipt",
                "İkinci orkestra adımı",
                "--project",
                "ProjeX",
                "--client",
                "orchestra",
                "--event-id",
                "ev-2",
                "--trace-id",
                t_id,
            ]
        )
        == 0
    )
    r2 = json.loads(capsys.readouterr().out)
    assert r2["status"] == "CREATED"
    assert r2["path"] != r1["path"]
    assert note_read(vault, r2["path"])["frontmatter"]["trace_id"] == t_id

    assert (
        main(
            [
                "--vault",
                str(vault),
                "receipt",
                "Tekrar eden olay",
                "--project",
                "ProjeX",
                "--client",
                "orchestra",
                "--event-id",
                "ev-1",
                "--trace-id",
                t_id,
            ]
        )
        == 0
    )
    dup = json.loads(capsys.readouterr().out)
    assert dup["status"] == "DUPLICATE"
    assert dup["path"] == r1["path"]

    # 2. ORCHESTRA_TRACE_ID env fallback on learn + explicit --trace-id overrides env
    env_trace = "tr-20261204-deadbeef"
    monkeypatch.setenv("ORCHESTRA_TRACE_ID", env_trace)
    assert (
        main(
            [
                "--vault",
                str(vault),
                "learn",
                "Env Dersi",
                "Orkestra ortam değişkeninden iz kimliği gelir.",
                "--project",
                "ProjeX",
            ]
        )
        == 0
    )
    l1 = json.loads(capsys.readouterr().out)
    assert l1["status"] == "CREATED"
    assert l1["trace_id"] == env_trace
    assert note_read(vault, l1["path"])["frontmatter"]["trace_id"] == env_trace

    override_trace = "tr-20261204-cafe1234"
    assert (
        main(
            [
                "--vault",
                str(vault),
                "learn",
                "Açık Bayrak Dersi",
                "Bayrak ortam değişkenini geçersiz kılar.",
                "--trace-id",
                override_trace,
            ]
        )
        == 0
    )
    l2 = json.loads(capsys.readouterr().out)
    assert l2["trace_id"] == override_trace
    assert note_read(vault, l2["path"])["frontmatter"]["trace_id"] == override_trace

    # 3. Invalid trace_id (flag or env) rejected cleanly with exit code 2
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)
    for bad in ("bad", "tr-20261204-zzzzzzzz", "tr-20261301-a1b2c3d4", "tr-20261204-1234", ""):
        assert main(["--vault", str(vault), "receipt", "Hata", "--trace-id", bad]) == 2
        assert json.loads(capsys.readouterr().out)["status"] == "FAILED"
        assert main(["--vault", str(vault), "learn", "Baslik", "Icerik", "--trace-id", bad]) == 2
        assert json.loads(capsys.readouterr().out)["status"] == "FAILED"
        assert main(["--vault", str(vault), "context", "sorgu", "--trace-id", bad]) == 2
        assert json.loads(capsys.readouterr().out)["status"] == "FAILED"
        assert main(["--vault", str(vault), "search", "sorgu", "--trace-id", bad]) == 2
        assert json.loads(capsys.readouterr().out)["status"] == "FAILED"

    monkeypatch.setenv("ORCHESTRA_TRACE_ID", "not-a-trace")
    assert main(["--vault", str(vault), "receipt", "Bozuk env"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "FAILED"
    assert main(["--vault", str(vault), "learn", "Bozuk env", "icerik"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "FAILED"


def test_g13_trace_id_index_rebuild_v1_upgrade_context_search_and_contract(tmp_path, monkeypatch, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)

    t1 = "tr-20261204-1111aaaa"
    t2 = "tr-20261204-2222bbbb"

    assert (
        main(
            [
                "--vault",
                str(vault),
                "receipt",
                "ProjeA ortak izli çıktı benzersiz_terim",
                "--project",
                "ProjeA",
                "--client",
                "orchestra",
                "--trace-id",
                t1,
            ]
        )
        == 0
    )
    pa_rcpt = json.loads(capsys.readouterr().out)["path"]

    assert (
        main(
            [
                "--vault",
                str(vault),
                "receipt",
                "ProjeB gizli aynı izli çıktı benzersiz_terim",
                "--project",
                "ProjeB",
                "--client",
                "orchestra",
                "--trace-id",
                t1,
            ]
        )
        == 0
    )
    pb_rcpt = json.loads(capsys.readouterr().out)["path"]

    assert (
        main(
            [
                "--vault",
                str(vault),
                "learn",
                "Ortak İz Dersi",
                "Bu öğrenim aynı izle paylaşılır benzersiz_terim.",
                "--project",
                "ProjeA",
                "--trace-id",
                t1,
            ]
        )
        == 0
    )
    shared_learn = json.loads(capsys.readouterr().out)["path"]

    assert (
        main(
            [
                "--vault",
                str(vault),
                "receipt",
                "Farklı izli çıktı benzersiz_terim",
                "--project",
                "ProjeA",
                "--client",
                "orchestra",
                "--trace-id",
                t2,
            ]
        )
        == 0
    )
    other_rcpt = json.loads(capsys.readouterr().out)["path"]

    # 1. Index rebuild from scratch restores trace_id from vault frontmatter
    db_file = index_db_path(vault)
    db_file.unlink()
    sync_vault(vault)

    # 2. Setting ORCHESTRA_TRACE_ID in env does not silently filter context/search without --trace-id
    monkeypatch.setenv("ORCHESTRA_TRACE_ID", t2)
    assert main(["--vault", str(vault), "search", "benzersiz_terim", "--project", "ProjeA"]) == 0
    unfiltered_paths = {h["rel_path"] for h in json.loads(capsys.readouterr().out)["hits"]}
    assert {pa_rcpt, shared_learn, other_rcpt} <= unfiltered_paths
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)

    # 3. context --trace-id and search --trace-id filter by trace_id and respect G2 scope isolation
    assert main(["--vault", str(vault), "context", "", "--project", "ProjeA", "--trace-id", t1]) == 0
    ctx_a = json.loads(capsys.readouterr().out)
    assert ctx_a["trace_id"] == t1
    ctx_a_paths = {h["rel_path"] for h in ctx_a["hits"]}
    assert ctx_a_paths == {pa_rcpt, shared_learn}
    assert pb_rcpt not in ctx_a_paths
    assert other_rcpt not in ctx_a_paths

    assert main(["--vault", str(vault), "search", "benzersiz_terim", "--all-projects", "--trace-id", t1]) == 0
    srch_all = json.loads(capsys.readouterr().out)
    assert {h["rel_path"] for h in srch_all["hits"]} == {pa_rcpt, pb_rcpt, shared_learn}

    # 4. Simulated v1 SQLite schema automatically upgrades + rebuilds trace_id even when auto_sync=False
    conn = sqlite3.connect(db_file)
    try:
        conn.executescript(
            """
            DROP TABLE IF EXISTS note_terms;
            DROP TABLE IF EXISTS notes;
            CREATE TABLE notes (
                rel_path TEXT PRIMARY KEY,
                mtime_ns INTEGER NOT NULL,
                size INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                title TEXT NOT NULL,
                note_type TEXT NOT NULL,
                project TEXT NOT NULL,
                status TEXT NOT NULL,
                validity TEXT NOT NULL,
                visibility TEXT NOT NULL,
                topic TEXT NOT NULL,
                tags_json TEXT NOT NULL,
                links_json TEXT NOT NULL,
                frontmatter_json TEXT NOT NULL,
                body TEXT NOT NULL,
                norm_title TEXT NOT NULL,
                norm_body TEXT NOT NULL,
                norm_tokens_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE note_terms (
                term TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                field TEXT NOT NULL,
                freq INTEGER NOT NULL,
                PRIMARY KEY (term, rel_path, field)
            );
            INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '1');
            """
        )
        conn.commit()
    finally:
        conn.close()

    upgraded_hits = search_notes(vault, "", all_projects=True, trace_id=t1, auto_sync=False)
    assert {h["rel_path"] for h in upgraded_hits} == {pa_rcpt, pb_rcpt, shared_learn}
    conn = sqlite3.connect(db_file)
    try:
        ver = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0]
        assert ver == SCHEMA_VERSION
    finally:
        conn.close()

    # 5. contract --json lists --trace-id on context, search, receipt, and learn
    assert main(["contract", "--json"]) == 0
    contract = json.loads(capsys.readouterr().out)
    assert contract["trace_env"] == "ORCHESTRA_TRACE_ID"
    by_name = {c["name"]: c for c in contract["commands"]}
    for cmd_name in ("context", "search", "receipt", "learn"):
        assert "--trace-id" in by_name[cmd_name]["flags"]


def test_index_of_the_previous_version_is_read_again_and_keeps_vectors(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    vault = tmp_path / "kasa"
    init_vault(vault)
    note_create(vault, "Bilgi/Gizli.md", "metin", frontmatter={"title": "Gizli", "type": "note", "visibility": "private"})
    sync_vault(vault)
    with closing(sqlite3.connect(index_db_path(vault))) as conn, conn:
        conn.execute("UPDATE meta SET value = '5' WHERE key = 'schema_version'")
        conn.execute("UPDATE notes SET visibility = 'public' WHERE rel_path = 'Bilgi/Gizli.md'")  # as 5 read it
        conn.execute("INSERT INTO vectors VALUES ('Bilgi/Gizli.md', 'x', 0, 'm', 1, 1.0, x'00')")
    sync_vault(vault)
    with closing(sqlite3.connect(index_db_path(vault))) as conn:
        assert conn.execute("SELECT visibility FROM notes WHERE rel_path = 'Bilgi/Gizli.md'").fetchone()[0] == "private"
        assert conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == 1
