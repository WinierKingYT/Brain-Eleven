"""Hook event log (counts only) and the one-page weekly report (`rapor`)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.weekly_report import format_weekly_report, weekly_report
from brain_eleven.vault import hook_events as he
from brain_eleven.vault import init_vault, note_create
from brain_eleven.vault.hooks import dispatch_hook
from brain_eleven.vault.standard_usage import record_usage

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("BRAIN_ELEVEN_MODE", raising=False)


def _vault(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    note_create(
        vault,
        "Bilgi/Kavramlar/Render-Kuyrugu-Siniri.md",
        "# Render Kuyruğu Sınırı\n\nRender kuyruğu sınırı en fazla 12 iş.\n",
        frontmatter={"type": "decision", "created_at": "2026-12-12T09:00:00+00:00"},
        allow_similar=True,
    )
    return vault


def test_dispatch_hook_logs_counts_without_prompt_text(tmp_path):
    vault = _vault(tmp_path)
    prompt = "render kuyruğu sınırı kaç iş gizli-ifade-xyz"
    dispatch_hook(vault, "claude", "UserPromptSubmit", {"session_id": "s1", "cwd": "", "prompt": prompt})
    dispatch_hook(vault, "claude", "UserPromptSubmit", {"session_id": "s1", "cwd": "", "prompt": "hiç ilgisiz bir soru"})
    dispatch_hook(vault, "codex", "Stop", {"session_id": "s1"})
    dispatch_hook(vault, "claude", "Bilinmeyen", {})
    raw = he.events_path(vault).read_text(encoding="utf-8")
    assert "gizli-ifade-xyz" not in raw and "Render-Kuyrugu" not in raw
    rows = he.read_hook_events(vault)
    assert [r["event"] for r in rows] == ["UserPromptSubmit", "UserPromptSubmit", "Stop"]  # ignored events skipped
    spoke, silent = rows[0], rows[1]
    assert spoke["chars"] > 0 and spoke["tokens"] > 0 and spoke["notes"] >= 1 and spoke["standard"] is False
    assert silent["chars"] == 0 and silent["tokens"] == 0
    assert "chars" not in rows[2] and rows[2]["client"] == "codex"


def test_hook_event_log_rotates_and_fails_open(tmp_path, monkeypatch):
    vault = _vault(tmp_path)
    monkeypatch.setattr(he, "_ROTATE_CHECK_BYTES", 1500)
    monkeypatch.setattr(he, "_ROTATE_KEEP_BYTES", 700)
    for _ in range(25):
        assert he.record_hook_event(vault, client="claude", event="Stop", status="OK", latency_ms=1.0, result={})
    assert len(he.read_hook_events(vault)) <= 10
    # unwritable state dir: no exception, just False
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(he, "events_path", lambda v: blocker / "hook_events.jsonl")
    assert he.record_hook_event(vault, client="claude", event="Stop", status="OK", latency_ms=1.0, result={}) is False


def test_weekly_report_counts_and_one_page_text(tmp_path):
    vault = _vault(tmp_path)
    ctx = {"hookSpecificOutput": {"additionalContext": "### [[A]] (A)\nmetin\n\n## Standart Özü (x)\n- madde"}}
    for i, res in enumerate([ctx, {}, {}, ctx]):
        he.record_hook_event(
            vault, client="claude", event="UserPromptSubmit", status="OK", latency_ms=10.0 + i, result=res,
            now=NOW - timedelta(hours=i),
        )
    he.record_hook_event(vault, client="codex", event="SessionStart", status="ERROR", latency_ms=5.0, result={}, now=NOW)
    # older than the window: not counted
    he.record_hook_event(vault, client="claude", event="UserPromptSubmit", status="OK", latency_ms=1.0, result=ctx,
                         now=NOW - timedelta(days=9))
    record_usage(vault, "injected", "video-kompozisyon", source="hook", client="claude")
    state = he.events_path(vault).parent / "dream-state.json"
    state.write_text(json.dumps({"demo": "2026-12-10", "reminded_on": "2026-12-13"}), encoding="utf-8")

    data = weekly_report(vault, days=7, now=NOW)
    ups = data["hooks"]["events"]["UserPromptSubmit"]
    assert ups["runs"] == 4 and ups["spoke"] == 2 and ups["silent_rate"] == 0.5
    assert ups["standard_rate"] == 0.5 and ups["notes_mean_when_spoke"] == 1.0
    assert data["hooks"]["events"]["SessionStart"]["errors"] == 1
    assert data["hooks"]["clients"] == {"claude": 4, "codex": 1}
    assert data["notes"]["new_by_type"] == {"decision": 1}
    assert data["upkeep"]["dream_last_by_project"] == {"demo": "2026-12-10"}
    text = format_weekly_report(data)
    for heading in ("# Brain haftalık rapor (son 7 gün)", "## Hook'lar", "## Standartlar", "## Notlar", "## Bakım"):
        assert heading in text
    assert "sessiz %50" in text and "decision 1" in text and "1 hata" in text
    assert len(text.splitlines()) <= 25


def test_weekly_report_includes_both_boundaries_and_excludes_future_events(tmp_path):
    vault = _vault(tmp_path)
    start = NOW - timedelta(days=3)
    second = timedelta(seconds=1)
    for stamp in (start - second, start, NOW, NOW + second):
        assert he.record_hook_event(
            vault, client="claude", event="Stop", status="OK", latency_ms=1.0, result={}, now=stamp,
        )
        assert he.record_note_usage(vault, client="claude", given=1, read=0, cited=0, now=stamp)

    data = weekly_report(vault, days=3, now=NOW)
    assert (data["hooks"]["events"]["Stop"]["runs"], data["note_usage"]["given"]) == (2, 2)
    assert "kullanılan %0" in format_weekly_report(data)


def test_weekly_report_empty_vault_and_cli(tmp_path, capsys):
    vault = tmp_path / "bos"
    init_vault(vault)
    data = weekly_report(vault, days=7, now=NOW)
    assert data["note_usage"] == {"given": 0, "read": 0, "cited": 0, "used_rate": 0.0}
    text = format_weekly_report(data)
    assert "Not kullanımı ölçülemedi." in text and "kullanılan %0" not in text
    assert "Bu dönemde hook kaydı yok." in text and "Henüz toparlama yok." in text
    assert main(["--vault", str(vault), "rapor", "--days", "3"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "OK" and out["days"] == 3 and out["text"].startswith("# Brain haftalık rapor (son 3 gün)")
    assert main(["--vault", str(vault), "rapor", "--days", "0"]) != 0


def test_b41_rapor_ozet_prints_the_page_not_json(tmp_path, capsys):
    vault = tmp_path / "bos"
    init_vault(vault)
    assert main(["--vault", str(vault), "rapor", "--days", "3"]) == 0
    page = json.loads(capsys.readouterr().out)["text"]
    assert main(["--vault", str(vault), "rapor", "--days", "3", "--ozet"]) == 0
    out = capsys.readouterr().out
    assert out == page + "\n"
    assert out.startswith("# Brain haftalık rapor (son 3 gün)") and "## Ölçüm verisi" in out
    assert main(["--vault", str(vault), "rapor", "--days", "0", "--ozet"]) == 2
