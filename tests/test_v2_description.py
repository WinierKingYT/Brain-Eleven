"""B7: note description field, context-pack index / skip-section, concise MCP answers, guiding errors."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.mcp_server import BrainMcpServer
from brain_eleven.vault import (
    build_context_pack,
    doctor,
    init_vault,
    note_create,
    note_read,
    search_notes,
    standard_init,
    standard_list,
    write_learning,
    write_receipt,
)
from brain_eleven.vault.frontmatter import first_meaningful_sentence, validate_description


@pytest.fixture()
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    v = tmp_path / "Kasa"
    init_vault(v)
    return v


def _call(server: BrainMcpServer, name: str, args: dict) -> dict:
    resp = server.handle_message(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    )
    assert resp is not None
    return resp["result"]


def test_b7_description_validation_and_first_sentence() -> None:
    assert validate_description("  Kısa bir açıklama  ") == "Kısa bir açıklama"
    assert validate_description(None) == ""
    with pytest.raises(ValueError):
        validate_description("x" * 161)
    with pytest.raises(ValueError):
        validate_description("iki\nsatır")
    body = "# Başlık\n\n```\nkod\n```\n- [ ] Önce ölç. Sonra değiştir.\n"
    assert first_meaningful_sentence(body) == "Önce ölç."


def test_b7_writers_store_description_and_search_finds_it(vault: Path) -> None:
    note_create(
        vault,
        "Bilgi/Kavramlar/Fbx.md",
        "# Dışa Aktarma\n\nApply Scalings seçeneği kullanılır.\n",
        frontmatter={"title": "Dışa Aktarma", "type": "learning", "description": "zeplinkelime ölçek hatası çözümü"},
        allow_similar=True,
    )
    with pytest.raises(ValueError):
        note_create(vault, "Bilgi/Kavramlar/Uzun.md", "# U\n\nx\n", frontmatter={"description": "y" * 200})
    learn = write_learning(vault, "Ders Başlığı", "Ders içeriği burada.", description="öğrenim açıklaması")
    rcpt = write_receipt(vault, "İş bitti", project="Demo", description="iş sonucu açıklaması")
    standard_init(vault, "Ses Miksi", domain="ses", description="ses miksi kontrol kartı")

    assert note_read(vault, learn["path"])["frontmatter"]["description"] == "öğrenim açıklaması"
    assert note_read(vault, rcpt["path"])["frontmatter"]["description"] == "iş sonucu açıklaması"
    std = {s["slug"]: s for s in standard_list(vault)["standards"]}
    assert std["ses-miksi"]["description"] == "ses miksi kontrol kartı"

    hits = search_notes(vault, "zeplinkelime", limit=3)
    assert hits and hits[0]["rel_path"] == "Bilgi/Kavramlar/Fbx.md"


def test_b7_cli_description_flag_and_doctor_count(vault: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--vault", str(vault), "note-create", "Bilgi/Kavramlar/Cli.md", "--content", "# Cli\n\nGövde.\n",
                 "--description", "komut satırı açıklaması"]) == 0
    assert note_read(vault, "Bilgi/Kavramlar/Cli.md")["frontmatter"]["description"] == "komut satırı açıklaması"
    capsys.readouterr()
    assert main(["--vault", str(vault), "contract", "--json"]) == 0
    contract = json.loads(capsys.readouterr().out)
    cmds = {c["name"]: c for c in contract["commands"]}
    for name in ("note-create", "learn", "receipt", "standard-init"):
        assert "--description" in cmds[name]["flags"]
    assert {"--index", "--skip-section"} <= set(cmds["context-pack"]["flags"])
    assert "description" in cmds["standard-list"]["fields"]
    res = doctor(vault, home=vault.parent / "home")
    assert res["index"]["without_description"] >= 1


def _seed_pack(vault: Path) -> None:
    note_create(
        vault,
        "Bilgi/Kurallar.md",
        "# Kurallar\n\nPaketkelime ile çalışırken önce ölç.\n",
        frontmatter={"title": "Kurallar", "type": "rule"},
        allow_similar=True,
    )
    for i in range(3):
        note_create(
            vault,
            f"Bilgi/Kavramlar/Paket-{i}.md",
            f"# Paket {i}\n\nPaketkelime notu {i}. İkinci cümle.\n",
            frontmatter={"title": f"Paket Notu {i}", "type": "learning", "description": f"paket açıklaması {i}"},
            allow_similar=True,
        )
    standard_init(vault, "Paket Std", domain="paket", summary="paketkelime standardı")


def test_b7_context_pack_default_unchanged_index_and_skip(vault: Path) -> None:
    _seed_pack(vault)
    plain = build_context_pack(vault, "paketkelime", budget=1500)
    again = build_context_pack(vault, "paketkelime", budget=1500, index=False, skip_sections=None)
    assert plain["markdown"] == again["markdown"]
    assert "Dizin" not in plain["markdown"] and "index" not in plain

    indexed = build_context_pack(vault, "paketkelime", budget=1500, index=True)
    lines = indexed["markdown"].split("\n")
    assert lines[2] == "## Dizin"
    assert any("paket açıklaması" in line and "[[Bilgi/Kavramlar/Paket-" in line for line in indexed["index"])
    assert indexed["used"] <= 1500

    skipped = build_context_pack(vault, "paketkelime", budget=1500, skip_sections=["standards"])
    std_sec = next(s for s in skipped["sections"] if s["name"] == "standards")
    assert std_sec["items"] == [] and std_sec["skipped"] is True
    assert "Standart Kartları" not in skipped["markdown"]
    with pytest.raises(ValueError):
        build_context_pack(vault, "paketkelime", skip_sections=["yok"])


def test_b7_mcp_concise_index_default_and_guiding_errors(vault: Path) -> None:
    _seed_pack(vault)
    server = BrainMcpServer(vault, project=None)

    tools = server.handle_message(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))["result"]["tools"]
    # Every session pays for this list. 2.8.0 added delete, history and restore (about 330 tokens).
    assert len(tools) <= 15
    assert len(json.dumps(tools)) <= 9000

    detailed = _call(server, "brain_context", {"query": "paketkelime"})["structuredContent"]
    concise = _call(server, "brain_context", {"query": "paketkelime", "response_format": "concise"})["structuredContent"]
    assert concise["notes"] and set(concise["notes"][0]) == {"title", "description", "rel_path"}
    assert len(json.dumps(concise, ensure_ascii=False)) < len(json.dumps(detailed, ensure_ascii=False))

    pack = _call(server, "brain_context_pack", {"task": "paketkelime"})["structuredContent"]
    assert "## Dizin" not in pack["markdown"]  # off by default (B7 decision rule did not hold)
    pack_on = _call(server, "brain_context_pack", {"task": "paketkelime", "index": True})["structuredContent"]
    assert "## Dizin" in pack_on["markdown"]
    pack_c = _call(server, "brain_context_pack", {"task": "paketkelime", "response_format": "concise"})["structuredContent"]
    assert len(json.dumps(pack_c, ensure_ascii=False)) < len(json.dumps(pack, ensure_ascii=False))

    std_c = _call(server, "brain_standard_list", {"response_format": "concise"})["structuredContent"]
    assert std_c["standards"][0]["rel_path"].endswith("Kart.md")
    links_c = _call(server, "brain_links", {"note": "Bilgi/Kurallar.md", "response_format": "concise"})["structuredContent"]
    assert set(links_c) == {"note", "outgoing", "backlinks"}
    bad = _call(server, "brain_context", {"query": "x", "response_format": "kisa"})
    assert bad["isError"] is True

    missing = _call(server, "brain_note_read", {"path": "Bilgi/Kavramlar/Paket-9.md"})
    assert missing["isError"] is True
    err = missing["structuredContent"]
    assert len(err["suggestions"]) == 3
    assert "Paket" in err["suggestions"][0]["rel_path"] and "brain_note_read" in err["error"]

    dup = _call(
        server,
        "brain_note_create",
        {"path": "Bilgi/Kavramlar/Paket-Yeni.md", "content": "# Paket Notu 1\n\nPaketkelime notu 1.\n",
         "frontmatter": {"title": "Paket Notu 1", "type": "learning"}},
    )["structuredContent"]
    assert dup["status"] == "SIMILAR_EXISTS" and "brain_note_edit" in dup["next"] and "allow_similar" in dup["next"]

    made = _call(
        server,
        "brain_learn",
        {"title": "Mcp Dersi", "content": "Mcp üzerinden ders.", "description": "mcp ders açıklaması"},
    )["structuredContent"]
    assert note_read(vault, made["path"])["frontmatter"]["description"] == "mcp ders açıklaması"
