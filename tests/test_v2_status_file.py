"""NEXT.md is read at the start of every agent session, so it has to stay short."""

from pathlib import Path

MAX_STATUS_BYTES = 16 * 1024


def test_status_file_stays_short():
    size = len((Path(__file__).resolve().parents[1] / "NEXT.md").read_bytes())
    assert size <= MAX_STATUS_BYTES, f"NEXT.md {size} bayt: biten işleri sil, ayrıntı PR'da ve CHANGELOG'da"
