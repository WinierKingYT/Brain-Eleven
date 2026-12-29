import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from tests import measure_hooks
from tests.measure_hooks import compare, lengths, summarize


def test_rejects_stale_hook_record(tmp_path, monkeypatch):
    state = tmp_path / "state"
    last = state / "digest" / "last-hook.json"
    last.parent.mkdir(parents=True)
    last.write_text(json.dumps({"event": "UserPromptSubmit", "status": "OK", "latency_ms": 15}))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=b"{}"))
    with pytest.raises(RuntimeError, match="missing hook record"):
        measure_hooks.sample(tmp_path, tmp_path / "vault", state, "simple", 1, None)


def test_missing_latencies_are_counted_separately():
    rows = [{"sections": [], "hook_ms": 0}, {"sections": []}]
    summary = measure_hooks.aggregate(rows)
    assert summary["hook_ms"]["n"] == 1
    assert summary["hook_ms"]["missing"] == 1
    assert summary["hook_ms"]["p50"] == 0
    assert measure_hooks.aggregate(rows[1:])["hook_ms"]["missing"] == 1


@pytest.mark.parametrize("args", [["--cold", "-1"], ["--baseline", "private-path"], ["--child", "on", "private-path"]])
def test_cli_errors_exclude_paths_and_tracebacks(args):
    run = subprocess.run([sys.executable, measure_hooks.__file__, *args], capture_output=True)
    assert run.returncode != 0
    assert not run.stdout
    assert b"Traceback" not in run.stderr
    assert b"private-path" not in run.stderr
    assert b"measure_hooks.py" not in run.stderr


def test_spans_keep_missing_separate_and_show_overlap():
    spans = [("sync", 0, 10), ("sql", 2, 6), ("sql", 5, 8)]
    result = summarize(spans)
    assert result["sync"] == 10
    assert result["sql"] == 6
    assert result["overlap"] == 6
    assert result["model_wait"] is None


def test_sections_only_count_delivered_text():
    text = "## private title\nfirst\n\n## second\ncut"
    result = lengths(text)
    assert result == [len("## private title\nfirst"), len("## second\ncut")]
    assert lengths("") == []


@pytest.mark.parametrize("interval", [None, 3])
def test_detail_samples_whole_pairs_and_separates_deltas(monkeypatch, interval):
    calls = []

    def sample(root, vault, state, case, number, probe):
        if case == "search":
            calls.append((number, probe))
        elapsed = 20 if probe == "on" else 10
        return b"{}", {"process_ms": elapsed, "hook_ms": elapsed, "sections": []}

    monkeypatch.setattr(measure_hooks, "sample", sample)
    options = {} if interval is None else {"sample_every": interval}
    report = compare(warm=11, cold=1, detail=True, **options)["search"]
    selected = range(0, 11, interval or 10)
    for number in range(11):
        probes = [probe for index, probe in calls if index == number]
        if number in selected:
            assert probes == (["off", "on"] if selected.index(number) % 2 == 0 else ["on", "off"])
        else:
            assert probes == [None, None]
    assert report["sampled"]["process_ms_delta"]["n"] == len(selected)
    assert report["sampled"]["process_ms_delta"]["p95"] == 10
    assert report["direct"]["process_ms_delta"]["n"] == 11 - len(selected)
    assert report["direct"]["process_ms_delta"]["p95"] == 0
    assert "process_ms_delta" not in report


def test_baseline_uses_direct_launcher_for_both_versions(tmp_path, monkeypatch):
    calls = []

    def sample(root, vault, state, case, number, probe):
        calls.append((root, probe))
        return b"{}", {"process_ms": 10, "hook_ms": 5, "sections": []}

    monkeypatch.setattr(measure_hooks, "sample", sample)
    report = compare(warm=1, cold=1, baseline=tmp_path)
    assert calls == [(tmp_path.resolve(), None), (measure_hooks.ROOT, None)] * 4
    assert report["search"]["process_ms_delta"]["n"] == 1


def test_launcher_pairs_are_isolated_and_only_report_numbers(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "unused"))
    report = compare(warm=1, cold=1, detail=True)
    assert not (tmp_path / "unused").exists()
    assert set(report) == {"cold_start", "warm_start", "simple", "search"}
    for result in report.values():
        assert result["equal"]
        assert result["direct"]["process_ms_delta"]["n"] == 0
        case = result["sampled"]
        assert case["before"]["process_ms"]["n"] == 1
        assert case["after"]["hook_ms"]["n"] == 1
        assert case["after"]["model_wait"] is None
        assert case["after"]["vector"] is None
    assert report["search"]["sampled"]["after"]["excerpt"]["n"] == 1
    assert report["warm_start"]["sampled"]["after"]["sync"]["n"] == 1
    assert report["warm_start"]["sampled"]["after"]["sql"]["n"] == 1
    assert report["simple"]["sampled"]["after"]["sections"] == [[]]
    assert report["search"]["sampled"]["after"]["sections"][0]
    assert "Tween" not in json.dumps(report)
    assert str(tmp_path) not in json.dumps(report)
