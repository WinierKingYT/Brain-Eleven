"""Benchmark test for G9: 2,000-note vault search latency."""

from __future__ import annotations

import statistics
import time

import pytest

from brain_eleven.vault import init_vault, search_notes, sync_vault


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))


def test_g9_search_speed_at_2000_notes(tmp_path):
    vault = tmp_path / "kasa_2k"
    init_vault(vault)

    base = vault / "Bilgi" / "Kavramlar"
    filler = " ".join(f"mimari karar performans indeksleme belge oturum kelime_{k}" for k in range(25))
    for i in range(2000):
        bucket = base / f"grup_{i // 100:02d}"
        bucket.mkdir(parents=True, exist_ok=True)
        extra = " ozel_zipkin_terimi" if i in (42, 777, 1599) else ""
        (bucket / f"not_{i:04d}.md").write_text(
            f"---\ntitle: Not {i:04d}\ntype: learning\n---\n\n# Not {i:04d}\n\n{filler}{extra}\n",
            encoding="utf-8",
        )

    t0 = time.perf_counter()
    sync_res = sync_vault(vault)
    first_sync_ms = (time.perf_counter() - t0) * 1000
    assert sync_res["total"] >= 2000

    queries = [
        "mimari karar",
        "performans indeksleme",
        "kararlari kelime_5",
        "ozel_zipkin_terimi",
        "oturum belge",
    ]

    search_ms: list[float] = []
    for q in queries:
        qs = time.perf_counter()
        hits = search_notes(vault, q, limit=8, auto_sync=False)
        search_ms.append((time.perf_counter() - qs) * 1000)
        assert len(hits) >= 1

    median_ms = statistics.median(search_ms)
    print(f"\nG9_PERF total={sync_res['total']} first_sync_ms={first_sync_ms:.1f} search_median_ms={median_ms:.1f} all_ms={[round(x, 1) for x in search_ms]}")
    assert median_ms < 300.0
