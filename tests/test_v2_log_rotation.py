"""B30: runtime JSONL logs rotate on size and keep whole, newest lines; no full read on every append."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain_eleven.vault import hook_events as he
from brain_eleven.vault import init_vault
from brain_eleven.vault import standard_usage as su

ROW = {"ts": "2026-12-14T09:25:54+00:00", "client": "claude", "event": "Stop", "status": "OK", "latency_ms": 1.0}


def _vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    vault = tmp_path / "kasa"
    init_vault(vault)
    return vault


def test_append_below_size_limit_never_reads_whole_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path, monkeypatch)
    path = he.events_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Old behaviour: past 600 KB but under 5000 lines (mixed rows are ~180 bytes), every append read and split the whole file.
    mixed = dict(ROW, event="UserPromptSubmit", chars=756, tokens=252, notes=2, standard=False)
    path.write_text((json.dumps(mixed) + "\n") * 4000, encoding="utf-8")
    assert 600_000 < path.stat().st_size < 750_000

    reads: list[Path] = []
    real_read_text = Path.read_text

    def counting_read_text(self: Path, *a, **k):
        reads.append(self)
        return real_read_text(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", counting_read_text)
    assert he.record_hook_event(vault, client="claude", event="Stop", status="OK", latency_ms=1.0, result={})
    assert path not in reads


def test_rotation_keeps_newest_whole_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path, monkeypatch)
    path = he.events_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [dict(ROW, latency_ms=float(i)) for i in range(9000)]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    assert path.stat().st_size >= he._ROTATE_CHECK_BYTES

    assert he.record_hook_event(vault, client="claude", event="Stop", status="OK", latency_ms=-1.0, result={})

    raw = path.read_text(encoding="utf-8")
    lines = raw.splitlines()
    assert raw.endswith("\n")
    assert all(json.loads(line)["event"] == "Stop" for line in lines)  # no cut line at the top
    assert len(lines) >= 2500  # at least what the old halving kept
    assert path.stat().st_size <= he._ROTATE_KEEP_BYTES
    assert json.loads(lines[-1])["latency_ms"] == -1.0
    assert json.loads(lines[-2])["latency_ms"] == 8999.0


def test_standard_usage_log_uses_same_rotation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path, monkeypatch)
    path = su.usage_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"ts": "2026-12-14T09:25:54+00:00", "event": "read", "slug": "react-kart", "source": "cli"}
    path.write_text((json.dumps(row) + "\n") * 3000, encoding="utf-8")  # old: >256 KB, <5000 lines

    reads: list[Path] = []
    real_read_text = Path.read_text

    def counting_read_text(self: Path, *a, **k):
        reads.append(self)
        return real_read_text(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", counting_read_text)
    assert su.record_usage(vault, "read", "react-kart", source="cli")
    assert path not in reads
