"""B24: a session that ends without a handoff still leaves a fallback card for the next session."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import dispatch_hook, init_vault, note_edit, note_read


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


def _setup(tmp_path: Path) -> tuple[Path, Path]:
    vault = tmp_path / "kasa"
    init_vault(vault)
    proj = tmp_path / "ProjeKuzey"
    proj.mkdir()
    subprocess.run(["git", "-C", str(proj), "init", "-q"], check=True)
    main(["--vault", str(vault), "project", "add", str(proj), "--label", "ProjeKuzey"])
    return vault, proj


def _transcript(path: Path, requests: list[str], files: list[str]) -> Path:
    rows = []
    for req in requests:
        rows.append({"type": "user", "message": {"role": "user", "content": req}})
    for fp in files:
        rows.append({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "name": "Edit", "input": {"file_path": f"/repo/{fp}", "old_string": "a", "new_string": "b"}},
        ]}})
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


def _ctx(vault: Path, proj: Path, session_id: str) -> str:
    out = dispatch_hook(vault, "claude", "SessionStart", {"session_id": session_id, "cwd": str(proj)})
    return out.get("hookSpecificOutput", {}).get("additionalContext", "")


def _stop(vault: Path, proj: Path, session_id: str, transcript: Path | None) -> dict:
    payload = {"session_id": session_id, "cwd": str(proj), "hook_event_name": "Stop", "stop_hook_active": False}
    if transcript is not None:
        payload["transcript_path"] = str(transcript)
    return dispatch_hook(vault, "claude", "Stop", payload)


def test_b24_session_without_handoff_leaves_card_for_next_session(tmp_path):
    vault, proj = _setup(tmp_path)
    _ctx(vault, proj, "s1")
    t = _transcript(tmp_path / "t.jsonl", ["Ödeme ekranını yeniden yaz", "Hata mesajlarını Türkçe yap"], ["odeme.py"])
    _stop(vault, proj, "s1", t)
    ctx = _ctx(vault, proj, "s2")
    assert "Otomatik Yedek Kart (Oturum Sonu)" in ctx
    assert "güncel olmayabilir:** Hata mesajlarını Türkçe yap" in ctx
    assert "**Önceki istekler:** Ödeme ekranını yeniden yaz" in ctx
    assert "**Değişen dosyalar:** odeme.py" in ctx


def test_b24_last_stop_of_the_session_wins(tmp_path):
    vault, proj = _setup(tmp_path)
    _ctx(vault, proj, "s1")
    t = tmp_path / "t.jsonl"
    _stop(vault, proj, "s1", _transcript(t, ["Birinci iş"], []))
    _stop(vault, proj, "s1", _transcript(t, ["Birinci iş", "İkinci iş"], ["b.py"]))
    ctx = _ctx(vault, proj, "s2")
    assert "güncel olmayabilir:** İkinci iş" in ctx


def test_b24_agent_written_handoff_suppresses_the_card(tmp_path):
    vault, proj = _setup(tmp_path)
    _ctx(vault, proj, "s1")
    rel = "Projeler/ProjeKuzey/Last-Session.md"
    cur = note_read(vault, rel)
    note_edit(vault, rel, expected_hash=cur["sha256"], append="## 2026-12-14\n\nÖdeme ekranı bitti, sırada testler.")
    t = _transcript(tmp_path / "t.jsonl", ["Ödeme ekranını yeniden yaz"], ["odeme.py"])
    _stop(vault, proj, "s1", t)
    ctx = _ctx(vault, proj, "s2")
    assert "Ödeme ekranı bitti, sırada testler." in ctx
    assert "Otomatik Yedek Kart" not in ctx


def test_b24_old_card_hidden_once_handoff_is_written_later(tmp_path):
    vault, proj = _setup(tmp_path)
    _ctx(vault, proj, "s1")
    _stop(vault, proj, "s1", _transcript(tmp_path / "t1.jsonl", ["Eski iş"], []))
    _ctx(vault, proj, "s2")
    rel = "Projeler/ProjeKuzey/Last-Session.md"
    cur = note_read(vault, rel)
    note_edit(vault, rel, expected_hash=cur["sha256"], append="## 2026-12-14\n\nYeni devir.")
    _stop(vault, proj, "s2", _transcript(tmp_path / "t2.jsonl", ["Yeni iş"], []))
    ctx = _ctx(vault, proj, "s3")
    assert "Yeni devir." in ctx
    assert "Otomatik Yedek Kart" not in ctx and "Eski iş" not in ctx


def test_b24_no_transcript_writes_nothing_and_stop_output_is_unchanged(tmp_path):
    vault, proj = _setup(tmp_path)
    _ctx(vault, proj, "s1")
    (proj / "yeni.txt").write_text("x", encoding="utf-8")
    out = _stop(vault, proj, "s1", None)
    assert out.get("decision") == "block"  # receipt reminder still fires once
    assert "Otomatik Yedek Kart" not in _ctx(vault, proj, "s2")


def test_b24_keeps_same_session_precompact_summary(tmp_path):
    vault, proj = _setup(tmp_path)
    _ctx(vault, proj, "s1")
    dispatch_hook(vault, "claude", "PreCompact", {"session_id": "s1", "cwd": str(proj), "compact_summary": "Kuyruk tasarımı konuşuldu"})
    _stop(vault, proj, "s1", _transcript(tmp_path / "t.jsonl", ["Kuyruğu bitir"], []))
    ctx = _ctx(vault, proj, "s2")
    assert "Kuyruk tasarımı konuşuldu" in ctx
    assert "güncel olmayabilir:** Kuyruğu bitir" in ctx


def test_b24_secrets_and_paths_stay_out(tmp_path):
    vault, proj = _setup(tmp_path)
    _ctx(vault, proj, "s1")
    _stop(vault, proj, "s1", _transcript(tmp_path / "t.jsonl", ["anahtar sk_live_1234567890abcdef1234 kaydet"], ["gizli/a.py"]))
    ctx = _ctx(vault, proj, "s2")
    assert "sk_live_" not in ctx and "/repo/" not in ctx
