"""B33: count whether the agent later read or cited the notes the prompt hook gave it."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from brain_eleven.runtime.weekly_report import format_weekly_report, weekly_report
from brain_eleven.vault import dispatch_hook, hook_events, init_vault
from brain_eleven.vault.hook_events import events_path, read_hook_events
from brain_eleven.vault.index import sync_vault


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)


def _note(vault: Path, rel: str, title: str, body: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\ntitle: {title}\ntype: decision\nproject: demo\n---\n# {title}\n\n{body}\n", encoding="utf-8")


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "kasa"
    init_vault(vault)
    _note(vault, "Projeler/demo/Kararlar/Kapak-Boyutu.md", "Kapak Görseli Boyutu", "Kapak görseli 1920x1080 piksel olur.")
    _note(vault, "Projeler/demo/Kararlar/Render-Kuyrugu.md", "Render Kuyruğu Sırası", "Kapak görseli render kuyruğunda önce gelir.")
    _note(vault, "Projeler/demo/Kararlar/Kapak-Rengi.md", "Kapak Arka Plan Rengi", "Kapak görseli arka planı koyu lacivert.")
    sync_vault(vault)
    return vault


def _prompt(vault: Path, sid: str, prompt: str, client: str = "claude", transcript: Path | None = None) -> str:
    payload = {"session_id": sid, "cwd": str(vault / "Projeler" / "demo"), "prompt": prompt}
    if transcript is not None:
        payload["transcript_path"] = str(transcript)
    out = dispatch_hook(vault, client, "UserPromptSubmit", payload)
    return (out.get("hookSpecificOutput") or {}).get("additionalContext", "")


def _stop(vault: Path, sid: str, transcript: Path, client: str = "claude") -> None:
    dispatch_hook(
        vault,
        client,
        "Stop",
        {"session_id": sid, "cwd": str(vault / "Projeler" / "demo"), "transcript_path": str(transcript), "stop_hook_active": False},
    )


def _append(path: Path, rows: list[dict]) -> None:
    with path.open("a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _assistant(*blocks: dict) -> dict:
    return {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}}


def _usage_rows(vault: Path) -> list[dict]:
    return [r for r in read_hook_events(vault) if r.get("event") == "NoteUsage"]


@pytest.mark.parametrize(("opened", "output", "expected"), [
    (False, "1920x1080", "doğru"),
    (True, "1080x1920", "yanlış"),
    (False, None, "bilinmiyor"),
])
def test_task_output_is_the_only_application_evidence(tmp_path, opened, output, expected):
    vault = _vault(tmp_path)
    ctx = _prompt(vault, "s1", "kapak görseli boyutu")
    assert "1920x1080" in ctx
    transcript = tmp_path / "t.jsonl"
    blocks = []
    if opened:
        note = vault / "Projeler/demo/Kararlar/Kapak-Boyutu.md"
        blocks.append({"type": "tool_use", "name": "Read", "input": {"file_path": str(note)}})
    artifact = tmp_path / "boyut.txt"
    if output is not None:
        artifact.write_text(output, encoding="utf-8")
    blocks.append({"type": "text", "text": "Kapak görseli boyutu kararını uyguladım." if output is None else "Tamam."})
    _append(transcript, [_assistant(*blocks)])
    _stop(vault, "s1", transcript)

    observed = "bilinmiyor"
    if artifact.exists():
        observed = "doğru" if artifact.read_text(encoding="utf-8") == "1920x1080" else "yanlış"
    assert observed == expected
    data = weekly_report(vault)
    usage = data["note_usage"]
    assert usage["given"] > 0
    assert (usage["read"], usage["cited"]) == (int(opened), int(output is None))
    assert "Doğru uygulama bilinmiyor" in format_weekly_report(data)


@pytest.mark.parametrize("cited", [0, 1])
def test_late_reads_and_citations_keep_counts_without_a_percentage(tmp_path, monkeypatch, cited):
    vault = _vault(tmp_path)
    ctx = _prompt(vault, "s1", "kapak gorseli boyutu render kuyrugu arka plan")
    assert ctx.count("### [[") == 3
    transcript = tmp_path / "t.jsonl"
    _append(transcript, [_assistant({"type": "text", "text": "Tamam."})])

    now = datetime.now(timezone.utc).replace(microsecond=0)

    class Earlier(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) - timedelta(days=days_ago)

    days_ago = 8
    with monkeypatch.context() as clock:
        clock.setattr(hook_events, "datetime", Earlier)
        _stop(vault, "s1", transcript)
    assert hook_events.record_note_usage(
        vault, client="claude", given=1, read=0, cited=0, now=now - timedelta(days=3)
    )
    blocks = [{"type": "tool_use", "name": "Read", "input": {"file_path": str(vault / "Projeler/demo/Kararlar/Kapak-Boyutu.md")}}]
    if cited:
        blocks.append({"type": "text", "text": "Render kuyruğu sırası notunu gördüm."})
    _append(transcript, [_assistant(*blocks)])
    days_ago = 1
    with monkeypatch.context() as clock:
        clock.setattr(hook_events, "datetime", Earlier)
        _stop(vault, "s1", transcript)
    for days in (1, 7):
        data = weekly_report(vault, days=days, now=now)
        usage = data["note_usage"]
        assert usage["given"] == (0 if days == 1 else 1)
        assert (usage["read"], usage["cited"]) == (1, cited)
        assert usage["used_rate"] == (0 if days == 1 else 1 + cited)
        line = next(line for line in format_weekly_report(data).splitlines() if "Mesajda verilen not" in line)
        assert f"sonra okunan 1, yanıtta anılan {cited}" in line
        assert "önceki dönemlerde" in line
        assert "%" not in line
        assert "Doğru uygulama bilinmiyor" in line


def test_b33_read_cited_and_unused_notes_are_counted_once(tmp_path):
    vault = _vault(tmp_path)
    ctx = _prompt(vault, "s1", "kapak gorseli boyutu render kuyrugu arka plan")
    given = ctx.count("### [[")
    assert given == 3

    t = tmp_path / "t.jsonl"
    _append(t, [
        {"type": "user", "message": {"role": "user", "content": "kapak gorseli boyutu render kuyrugu arka plan"}},
        _assistant({"type": "tool_use", "name": "Read", "input": {"file_path": str(vault / "Projeler/demo/Kararlar/Kapak-Boyutu.md")}}),
        _assistant({"type": "text", "text": "Render kuyruğu sırası notuna göre kapak önce gelir."}),
    ])
    _stop(vault, "s1", t)
    rows = _usage_rows(vault)
    assert rows == [{**rows[0], "given": 3, "read": 1, "cited": 1}]
    assert set(rows[0]) == {"ts", "client", "event", "given", "read", "cited"}  # counts only, no paths or text

    # A later turn re-reads the same note and finally names the third one: only the third counts.
    _append(t, [
        _assistant({"type": "tool_use", "name": "Bash", "input": {"command": "cat Projeler/demo/Kararlar/Kapak-Boyutu.md"}}),
        _assistant({"type": "text", "text": "Arka plan için [[Projeler/demo/Kararlar/Kapak-Rengi]] notu geçerli."}),
    ])
    _stop(vault, "s1", t)
    rows = _usage_rows(vault)
    assert len(rows) == 2 and (rows[1]["given"], rows[1]["read"], rows[1]["cited"]) == (0, 0, 1)

    # Nothing new: no row, and the scan resumes at the end of the file.
    _stop(vault, "s1", t)
    assert len(_usage_rows(vault)) == 2

    data = weekly_report(vault)
    assert data["note_usage"] == {"given": 3, "read": 1, "cited": 2, "used_rate": 1.0}
    assert "NoteUsage" not in data["hooks"]["events"]
    assert "Mesajda verilen not: 3, sonra okunan 1, yanıtta anılan 2" in format_weekly_report(data)


def test_b33_user_text_and_hook_context_do_not_count_as_use(tmp_path):
    vault = _vault(tmp_path)
    ctx = _prompt(vault, "s2", "kapak gorseli boyutu render kuyrugu arka plan")
    t = tmp_path / "t.jsonl"
    _append(t, [
        {"type": "user", "message": {"role": "user", "content": ctx}},  # the hook's own text lands as a user/meta entry
        _assistant({"type": "text", "text": "Tamam, başka bir dosyaya bakıyorum."}),
        _assistant({"type": "tool_use", "name": "Read", "input": {"file_path": "/repo/src/main.py"}}),
    ])
    _stop(vault, "s2", t)
    rows = _usage_rows(vault)
    assert (rows[0]["given"], rows[0]["read"], rows[0]["cited"]) == (3, 0, 0)
    assert weekly_report(vault)["note_usage"]["used_rate"] == 0.0


def test_b33_codex_transcript_and_mcp_read(tmp_path):
    vault = _vault(tmp_path)
    _prompt(vault, "c1", "kapak gorseli boyutu render kuyrugu arka plan", client="codex")
    t = tmp_path / "rollout.jsonl"
    _append(t, [
        {"timestamp": "x", "type": "response_item", "payload": {
            "type": "function_call", "name": "mcp__brain__brain_note_read",
            "arguments": json.dumps({"path": "Projeler/demo/Kararlar/Kapak-Boyutu"}),
        }},
        {"timestamp": "x", "type": "response_item", "payload": {
            "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": "Kapak Arka Plan Rengi notu lacivert diyor."}],
        }},
    ])
    _stop(vault, "c1", t, client="codex")
    rows = _usage_rows(vault)
    assert (rows[0]["client"], rows[0]["given"], rows[0]["read"], rows[0]["cited"]) == ("codex", 3, 1, 1)


def test_b33_no_hits_means_no_scan_and_no_rows(tmp_path, monkeypatch):
    vault = _vault(tmp_path)
    import brain_eleven.vault.note_usage as nu

    calls = []
    real = nu.track_note_usage
    monkeypatch.setattr(nu, "track_note_usage", lambda *a, **k: calls.append(1) or real(*a, **k))
    t = tmp_path / "t.jsonl"
    _append(t, [_assistant({"type": "text", "text": "Kapak Görseli Boyutu"})])
    _stop(vault, "s3", t)
    assert calls == []
    assert _usage_rows(vault) == []
    assert not events_path(vault).is_file() or all(r.get("event") != "NoteUsage" for r in read_hook_events(vault))


def test_b33_text_written_before_the_note_was_given_is_not_a_use(tmp_path):
    vault = _vault(tmp_path)
    t = tmp_path / "t.jsonl"
    _append(t, [_assistant({"type": "text", "text": "Kapak Görseli Boyutu ve Render Kuyruğu Sırası daha önce konuşuldu."})])
    _prompt(vault, "s4", "kapak gorseli boyutu render kuyrugu arka plan", transcript=t)
    _append(t, [_assistant({"type": "text", "text": "Kapak Arka Plan Rengi notuna baktım."})])
    _stop(vault, "s4", t)
    rows = _usage_rows(vault)
    assert (rows[0]["given"], rows[0]["read"], rows[0]["cited"]) == (3, 0, 1)
