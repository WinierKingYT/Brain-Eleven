"""Developer benchmark. Run with python tests/measure_hooks.py --warm 100 --cold 20.

Use --baseline to compare two checkouts, or --detail to compare the same
launcher with and without probes every tenth pair, starting at pair one.
--sample-every changes that interval. Direct pairs are reported separately.
Only a temporary fixture and state are used.
"""

import argparse
from collections import Counter
from functools import wraps
import json
import math
import os
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns


ROOT = Path(__file__).resolve().parents[1]
STAGES = ("sync", "model_wait", "sql", "vector", "excerpt", "card", "record")
CASES = {
    "cold_start": None,
    "warm_start": None,
    "simple": "Merhaba",
    "search": "TweenService gecikme düşürme",
}


def summarize(spans):
    """Union within each stage. Overlap measures time shared by distinct stages."""
    edges = sorted((t, name, delta) for name, start, end in spans
                   for t, delta in ((start, 1), (end, -1)))
    active = Counter()
    totals = Counter()
    previous = 0
    for now, name, delta in edges:
        for stage in active:
            totals[stage] += now - previous
        if len(active) > 1:
            totals["overlap"] += now - previous
        active[name] += delta
        if not active[name]:
            del active[name]
        previous = now
    return {key: totals[key] if key in totals else None for key in (*STAGES, "overlap")}


def lengths(text):
    """Count sections in the final delivered context, excluding separators."""
    return [len(block) for block in re.split(r"\n\n(?=#{2,3} )", text) if block]


def install_probes(spans):
    """Child-process-only wrappers. Never record arguments, results or SQL."""
    import sqlite3
    from brain_eleven.vault import embeddings, hook_events, hooks

    def timed(stage, func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            start = perf_counter_ns()
            try:
                return func(*args, **kwargs)
            finally:
                spans.append((stage, start, perf_counter_ns()))
        return wrapper

    for module, stage, names in (
        (hooks, "sync", ("sync_vault", "sync_vault_if_needed")),
        (hooks, "excerpt", ("build_match_excerpt",)),
        (hooks, "card", ("_collect_model_cards", "_compact_card_text")),
        (hooks, "record", ("_save_session_state", "_atomic_write_json")),
        (hook_events, "record", ("record_hook_event",)),
        (embeddings, "model_wait", ("call_ollama_embed",)),
        (embeddings, "vector", ("_DOT_FN",)),
    ):
        for name in names:
            setattr(module, name, timed(stage, getattr(module, name)))

    class Cursor(sqlite3.Cursor):
        execute = timed("sql", sqlite3.Cursor.execute)
        executemany = timed("sql", sqlite3.Cursor.executemany)
        fetchone = timed("sql", sqlite3.Cursor.fetchone)
        fetchall = timed("sql", sqlite3.Cursor.fetchall)

    class Connection(sqlite3.Connection):
        def execute(self, *args):
            return self.cursor(Cursor).execute(*args)

        def executemany(self, *args):
            return self.cursor(Cursor).executemany(*args)

    connect = sqlite3.connect
    sqlite3.connect = lambda *args, **kwargs: connect(*args, factory=Connection, **kwargs)


def child(args):
    from brain_eleven.runtime import launcher

    spans = []
    if args[0] == "on":
        install_probes(spans)
    code = launcher.main(args[1:])
    if spans:
        detail = {key: value / 1e6 if value is not None else None
                  for key, value in summarize(spans).items()}
        print(json.dumps(detail), file=sys.stderr)
    return code


def sample(root, vault, state, case, number, probe):
    prompt = CASES[case]
    event = "SessionStart" if prompt is None else "UserPromptSubmit"
    payload = {"session_id": f"{case}-{number}", "cwd": str(vault.parent / "roblox-ui"), "prompt": prompt}
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("BRAIN_ELEVEN_", "PYTHON"))}
    env.update(PYTHONPATH=str(root), BRAIN_ELEVEN_STATE_DIR=str(state),
               HOME=str(vault.parent), USERPROFILE=str(vault.parent))
    # Read existing local bytecode without writing into either checkout.
    argv = [sys.executable, "-B"]
    if probe is None:
        argv += ["-m", "brain_eleven.runtime.launcher"]
    else:
        argv += [str(Path(__file__).resolve()), "--child", probe]
    argv += ["--vault", str(vault), "--client", "claude", "--event", event]
    data = json.dumps(payload).encode()
    # The launcher can return success even when writing the diagnostic fails.
    for stale in state.glob("*/last-hook.json"):
        stale.unlink()
    start = perf_counter_ns()
    run = subprocess.run(argv, input=data, capture_output=True, cwd=root, env=env, timeout=30)
    elapsed = (perf_counter_ns() - start) / 1e6
    if run.returncode or not run.stdout:
        raise RuntimeError(f"{case}: launcher failed")
    records = list(state.glob("*/last-hook.json"))
    if len(records) != 1:
        raise RuntimeError(f"{case}: missing hook record")
    last = records[0]
    record = json.loads(last.read_bytes())
    if record["event"] != event or record["status"] != "OK":
        raise RuntimeError(f"{case}: hook failed")
    context = json.loads(run.stdout).get("hookSpecificOutput", {}).get("additionalContext", "")
    if case != "simple" and not context:
        raise RuntimeError(f"{case}: no context")
    row = {"process_ms": elapsed, "hook_ms": record.get("latency_ms"), "sections": lengths(context)}
    if probe == "on":
        row.update(json.loads(run.stderr))
    return run.stdout, row


def stats(values):
    values = list(values)
    present = sorted(v for v in values if v is not None)
    count = len(present)
    missing = len(values) - count
    if not present:
        return {"n": 0, "missing": missing, "p50": None, "p95": None}
    return {"n": count, "missing": missing, "p50": round(median(present), 2),
            "p95": round(present[math.ceil(count * 0.95) - 1], 2)}


def aggregate(rows):
    result = {key: stats(row.get(key) for row in rows)
              for key in ("process_ms", "hook_ms", *STAGES, "overlap")}
    for key in (*STAGES, "overlap"):
        if not result[key]["n"]:
            result[key] = None
    result["sections"] = [row["sections"] for row in rows]
    return result


def paired_stats(rows):
    result = {"before": aggregate(rows[0]), "after": aggregate(rows[1])}
    for key in ("hook_ms", "process_ms"):
        result[key + "_delta"] = stats(
            right[key] - left[key] if None not in (left[key], right[key]) else None
            for left, right in zip(*rows)
        )
    return result


def compare(*, warm, cold, detail=False, baseline=ROOT, sample_every=10):
    if min(warm, cold, sample_every) < 1:
        raise ValueError("Sample counts must be positive")
    roots = (Path(baseline).resolve(), ROOT)
    report = {}
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "roblox-ui").mkdir()
        vault = folder / "vault"
        shutil.copytree(ROOT / "evals/retrieval/fixture_vault", vault)
        states = [folder / "before", folder / "after"]
        for case in CASES:
            direct = [[], []]
            sampled = [[], []]
            count = cold if case == "cold_start" else warm
            for number in range(count):
                use_probes = detail and number % sample_every == 0
                probes = ("off", "on") if use_probes else (None, None)
                rows = sampled if use_probes else direct
                outputs = [None, None]
                # Alternate within each group even when the interval is even.
                for side in ((0, 1) if len(rows[0]) % 2 == 0 else (1, 0)):
                    state = states[side]
                    # Keep the first cold pair as the warm baseline for both sides.
                    if case == "cold_start" and number:
                        state = folder / f"cold-{number}-{side}"
                    outputs[side], row = sample(roots[side], vault, state, case, number, probes[side])
                    rows[side].append(row)
                if outputs[0] != outputs[1]:
                    raise RuntimeError(f"{case}: context mismatch at pair {number}")
            report[case] = {"equal": True}
            if detail:
                report[case].update(sampled=paired_stats(sampled), direct=paired_stats(direct))
            else:
                report[case].update(paired_stats(direct))
    return report


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid benchmark arguments.\n")


def main():
    if sys.argv[1:2] == ["--child"]:
        return child(sys.argv[2:])
    parser = Parser(description=__doc__)
    parser.add_argument("--warm", type=int, default=1)
    parser.add_argument("--cold", type=int, default=1)
    parser.add_argument("--sample-every", type=int, default=10, help="Probe every Nth pair in --detail mode")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--detail", action="store_true")
    group.add_argument("--baseline", type=Path, default=ROOT)
    args = parser.parse_args()
    if min(args.warm, args.cold, args.sample_every) < 1:
        parser.error("Sample counts must be positive")
    print(json.dumps(compare(**vars(args))))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Exception, KeyboardInterrupt):
        sys.exit("Hook benchmark failed.")
