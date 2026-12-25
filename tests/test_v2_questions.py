from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.retrieval_eval import (
    check_retrieval_gate,
    run_retrieval_eval,
)
from brain_eleven.vault import (
    ask_question,
    build_context_pack,
    init_vault,
    list_questions,
    note_edit,
    note_read,
    parse_questions_markdown,
)


def _setup_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state_dir = tmp_path / "state"
    vault = tmp_path / "vault"
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(state_dir))
    init_vault(vault)
    return vault


def test_ask_append_format_project_global_and_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    fixed_now = datetime(2026, 12, 4, 10, 30)

    res_proj = ask_question(
        vault,
        "Oyun içi mağaza fiyatları sunucudan mı okunsun?",
        project="Alpha",
        context_note="Projeler/Alpha/Mimari.md",
        client="claude",
        trace_id="tr-20261204-a1b2c3d4",
        now=fixed_now,
    )
    assert res_proj["status"] == "ASKED"
    assert res_proj["path"] == "Projeler/Alpha/Açık-Sorular.md"
    assert (
        res_proj["line"]
        == "- [ ] 2026-12-04 · claude · Oyun içi mağaza fiyatları sunucudan mı okunsun? · bağlam: [[Projeler/Alpha/Mimari]]"
    )
    note_proj = note_read(vault, "Projeler/Alpha/Açık-Sorular.md")
    assert note_proj["frontmatter"]["type"] == "open_questions"
    assert note_proj["frontmatter"]["scope"] == "project"
    assert note_proj["frontmatter"]["project"] == "Alpha"

    # Global note without --context
    res_glob = ask_question(
        vault,
        "Standart log biçimi JSON mu olsun?",
        client="codex",
        now=fixed_now,
    )
    assert res_glob["status"] == "ASKED"
    assert res_glob["path"] == "Bilgi/Açık-Sorular.md"
    assert res_glob["line"] == "- [ ] 2026-12-04 · codex · Standart log biçimi JSON mu olsun?"
    note_glob = note_read(vault, "Bilgi/Açık-Sorular.md")
    assert note_glob["frontmatter"]["type"] == "open_questions"
    assert note_glob["frontmatter"]["scope"] == "global"

    # G16 daily lines written for both questions
    daily = note_read(vault, "Günlük/2026-12-04.md")
    assert "soru: Oyun içi mağaza fiyatları sunucudan mı okunsun?" in daily["body"]
    assert "soru: Standart log biçimi JSON mu olsun?" in daily["body"]
    assert "trace tr-20261204-a1b2c3d4" in daily["body"]


def test_ask_duplicate_open_question_returns_existing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    first = ask_question(
        vault,
        "Veritabanı bağlantı havuzu boyutu kaç olmalı?",
        project="Alpha",
        client="claude",
    )
    assert first["status"] == "ASKED"

    dup = ask_question(
        vault,
        "Veritabani baglanti havuzu boyutu kac olmali?",
        project="Alpha",
        client="gemini",
    )
    assert dup["status"] == "DUPLICATE_OPEN"
    assert dup["path"] == "Projeler/Alpha/Açık-Sorular.md"
    assert "Veritabanı bağlantı havuzu boyutu kaç olmalı?" in dup["existing"]["raw_line"]

    note_after = note_read(vault, "Projeler/Alpha/Açık-Sorular.md")
    assert len(parse_questions_markdown(note_after["body"])) == 1


def test_parse_open_and_answered_formats() -> None:
    sample = "\n".join(
        [
            "# Açık Sorular",
            "- [ ] 2026-12-04 · claude · Açık soru 1?",
            "- [x] 2026-12-04 · claude · Aynı satır unicode ok? · bağlam: [[Mimari]] → Evet, v2 kullan.",
            "- [X] 2026-12-04 · codex · ASCII ok ile cevap? -> Redis önbellek kullan.",
            "- [x] 2026-12-04 · gemini · Alt satırda cevap verilen soru?",
            "  → Sonraki girintili satırda verilen cevap.",
            "- [ ] 2026-12-04 · manual · İşaretlenmemiş ama ok ile yanıtlı -> Yine de yanıtlandı sayılmalı.",
        ]
    )
    items = parse_questions_markdown(sample)
    assert len(items) == 5

    assert items[0]["status"] == "open"
    assert items[0]["answer"] == ""
    assert items[0]["question"] == "Açık soru 1?"

    assert items[1]["status"] == "answered"
    assert items[1]["context_link"] == "Mimari"
    assert items[1]["answer"] == "Evet, v2 kullan."

    assert items[2]["status"] == "answered"
    assert items[2]["answer"] == "Redis önbellek kullan."

    assert items[3]["status"] == "answered"
    assert items[3]["answer"] == "Sonraki girintili satırda verilen cevap."

    assert items[4]["status"] == "answered"
    assert items[4]["answer"] == "Yine de yanıtlandı sayılmalı."


def test_questions_scope_and_context_pack_integration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)

    ask_question(vault, "Alpha ödeme geçidi zaman aşımı kaç saniye olmalı?", project="Alpha", client="claude")
    ask_question(vault, "Beta özel mimari sırrı ne?", project="Beta", client="claude")
    ask_question(vault, "Ortak telemetry biçimi ne olsun?", client="codex")

    # Mark one Alpha question answered on next indented line and add second open one
    ask_question(vault, "Alpha oturum yenileme stratejisi nedir?", project="Alpha", client="claude")
    alpha_cur = note_read(vault, "Projeler/Alpha/Açık-Sorular.md")
    lines = alpha_cur["body"].splitlines()
    for i, ln in enumerate(lines):
        if "oturum yenileme" in ln:
            lines[i] = ln.replace("- [ ]", "- [x]", 1)
            lines.insert(i + 1, "  → Refresh token 7 gün geçerli olsun.")
            break
    note_edit(
        vault,
        "Projeler/Alpha/Açık-Sorular.md",
        expected_hash=alpha_cur["sha256"],
        body="\n".join(lines) + "\n",
    )

    scoped = list_questions(vault, project="Alpha", status="all")
    questions_text = [it["question"] for it in scoped["items"]]
    assert any("ödeme geçidi" in q for q in questions_text)
    assert any("telemetry" in q for q in questions_text)
    assert not any("Beta özel mimari sırrı" in q for q in questions_text)

    only_open = list_questions(vault, project="Alpha", status="open")
    assert all(it["status"] == "open" for it in only_open["items"])
    assert any("ödeme geçidi" in it["question"] for it in only_open["items"])

    only_ans = list_questions(vault, project="Alpha", status="answered")
    assert [it["question"] for it in only_ans["items"]] == ["Alpha oturum yenileme stratejisi nedir?"]

    # G20 context pack includes open + answered questions clearly separated
    pack = build_context_pack(vault, "ödeme geçidi oturum yenileme", project="Alpha", budget=2000)
    md = pack["markdown"]
    assert "Açık (henüz karar verilmedi):" in md
    assert "Alpha ödeme geçidi zaman aşımı kaç saniye olmalı?" in md
    assert "Yanıtlanan kararlar:" in md
    assert "Refresh token 7 gün geçerli olsun." in md
    assert "Beta özel mimari sırrı" not in md

    # CLI ask + questions + contract
    capsys.readouterr()
    assert main(["--vault", str(vault), "questions", "--project", "Alpha", "--open", "--json"]) == 0
    cli_q = json.loads(capsys.readouterr().out)
    assert cli_q["filter"] == "open"
    assert cli_q["open_count"] >= 2

    assert main(["--vault", str(vault), "contract", "--json"]) == 0
    contract = json.loads(capsys.readouterr().out)
    cmds = {c["name"]: c for c in contract["commands"]}
    assert "ask" in cmds
    assert "questions" in cmds


def test_mcp_brain_ask_respects_fixed_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "mcp_state"
    vault = tmp_path / "vault"
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(state_dir))
    init_vault(vault)

    env = {"BRAIN_ELEVEN_STATE_DIR": str(state_dir)}
    import os

    full_env = {**os.environ, **env}
    proc = subprocess.Popen(
        [sys.executable, "-m", "brain_eleven", "--vault", str(vault), "mcp", "--project", "Alpha", "--client", "codex"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=full_env,
    )
    try:
        assert proc.stdin and proc.stdout
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "brain_ask", "arguments": {"question": "MCP üstünden gelen soru?", "context": "Projeler/Alpha/Plan"}}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "brain_ask", "arguments": {"question": "Başka proje?", "project": "Beta"}}},
        ]
        for r in reqs:
            proc.stdin.write((json.dumps(r) + "\n").encode("utf-8"))
        proc.stdin.flush()
        proc.stdin.close()

        r1 = json.loads(proc.stdout.readline().decode("utf-8"))
        assert "result" in r1
        r2 = json.loads(proc.stdout.readline().decode("utf-8"))["result"]
        assert r2["isError"] is False
        assert r2["structuredContent"]["path"] == "Projeler/Alpha/Açık-Sorular.md"
        assert "codex" in r2["structuredContent"]["line"]

        r3 = json.loads(proc.stdout.readline().decode("utf-8"))["result"]
        assert r3["isError"] is True
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_g22_retrieval_gate_matches_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "eval_state"))
    repo_root = Path(__file__).resolve().parents[1]
    fixture_vault = repo_root / "evals" / "retrieval" / "fixture_vault"
    report = run_retrieval_eval(vault=fixture_vault, case_set="fixture")
    failures = check_retrieval_gate(report)
    assert failures == [], f"Retrieval gate failed: {failures}"


def test_an_arrow_in_the_question_does_not_answer_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    for text in ("Menü Giriş → Kayıt mı olsun?", "Dosya a.png -> b.png mi taşınsın?"):
        assert ask_question(vault, text, project="Kafe")["status"] == "ASKED"
    items = list_questions(vault, project="Kafe", status="open")["items"]
    assert [i["question"] for i in items] == ["Menü Giriş ⇒ Kayıt mı olsun?", "Dosya a.png ⇒ b.png mi taşınsın?"]


def test_questions_that_differ_in_a_number_are_both_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    assert ask_question(vault, "Sürüm 3.1 yayınlansın mı?")["status"] == "ASKED"
    assert ask_question(vault, "Sürüm 3.2 yayınlansın mı?")["status"] == "ASKED"
    assert ask_question(vault, "Sürüm 3.1 yayınlansın mı")["status"] == "DUPLICATE_OPEN"
    assert ask_question(vault, "Sürüm 1.12 ile 3 birleşsin mi?")["status"] == "ASKED"
    assert ask_question(vault, "Sürüm 1.3 ile 12 birleşsin mi?")["status"] == "ASKED"
