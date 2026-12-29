"""Compare isolated task flows with --baseline ../opt-base [--rounds 20].

Counts model-facing text once, not JSON envelopes or token estimates.
The first round starts cold. Later rounds reuse only that side's state.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

ROOT = Path(__file__).resolve().parents[1]
NOTE = "Projeler/roblox-ui/Tween-Performans.md"
STEPS = ("SessionStart", "UserPromptSubmit", "SubagentStart", "brain_note_read", "Stop")
PROMPT = "TweenService gecikme düşürme"


def metrics(text, service_ms):
    encoded = text.encode()
    return {"chars": len(text), "bytes": len(encoded), "service_ms": service_ms,
            "digest": hashlib.sha256(encoded).hexdigest()}


def read_note(vault):
    from brain_eleven.runtime.mcp_server import BrainMcpServer

    server = BrainMcpServer(vault, project="roblox-ui", read_only=True)
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": "brain_note_read", "arguments": {"path": NOTE}}}
    start = perf_counter_ns()
    response = server.handle_message(json.dumps(request))
    elapsed = (perf_counter_ns() - start) / 1e6
    if "error" in response:
        raise ValueError
    result = response["result"]
    if result["isError"] is not False or len(result["content"]) != 1:
        raise ValueError
    item = result["content"][0]
    if item["type"] != "text":
        raise ValueError
    text = item["text"]
    note = json.loads(text)
    if (note["status"] != "OK" or note["path"] != NOTE
            or result["structuredContent"] != note
            or note["content"].encode() != (vault / NOTE).read_bytes()):
        raise ValueError
    print(json.dumps(metrics(text, elapsed)))


def hook_text(output, client, step):
    if client == "antigravity":
        text = "\n".join(item["systemMessage"]["systemMessage"] for item in output["injectSteps"])
    elif step == "Stop":
        text = output.get("systemMessage")
        if output.get("decision") != "block" or output.get("reason") != text:
            raise ValueError
    else:
        hook = output["hookSpecificOutput"]
        if hook.get("hookEventName") != step:
            raise ValueError
        text = hook.get("additionalContext")
    if not isinstance(text, str) or not text.strip():
        raise ValueError
    return text


def sample(root, home, client, step, number):
    vault = home / "vault"
    state = home / "state"
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("BRAIN_ELEVEN_", "PYTHON", "GIT_"))}
    env.update(PYTHONPATH=str(root), BRAIN_ELEVEN_STATE_DIR=str(state),
               HOME=str(home), USERPROFILE=str(home))
    argv = [sys.executable, "-B"]
    session = f"task-{number}"
    payload = {"session_id": session, "cwd": str(home / "roblox-ui")}
    if step == "brain_note_read":
        argv += [str(Path(__file__).resolve()), "--read", str(vault)]
    else:
        event = step
        if step == "UserPromptSubmit":
            payload["prompt"] = PROMPT
        if step == "SubagentStart":
            payload.update(agent_id="worker", agent_type="general-purpose")
        if client == "antigravity":
            if step in ("SubagentStart", "Stop"):
                return None
            payload.update(conversationId=session, invocationNum=0, lastUserInput=PROMPT)
            if step == "UserPromptSubmit":
                event = "PreInvocation"
        argv += ["-m", "brain_eleven.runtime.launcher", "--vault", str(vault),
                 "--client", client, "--event", event]
        for stale in state.glob("*/last-hook.json"):
            stale.unlink()
    data = json.dumps(payload).encode()
    start = perf_counter_ns()
    run = subprocess.run(argv, input=data, capture_output=True, cwd=root, env=env, timeout=30)
    process_ms = (perf_counter_ns() - start) / 1e6
    if run.returncode:
        raise ValueError
    output = json.loads(run.stdout or b"{}")
    if step == "brain_note_read":
        row = output
    else:
        record, = state.glob("*/last-hook.json")
        diagnostic = json.loads(record.read_bytes())
        if (diagnostic["event"], diagnostic["client"], diagnostic["status"]) != (step, client, "OK"):
            raise ValueError
        row = metrics(hook_text(output, client, step), diagnostic["latency_ms"])
    row["process_ms"] = process_ms
    return row


def summary(rows):
    if __package__:
        from .measure_hooks import stats
    else:
        from measure_hooks import stats

    result = {key: [row[key] for row in rows] for key in ("chars", "bytes")}
    for key in ("process_ms", "service_ms"):
        result[key] = {"cold": round(rows[0][key], 2),
                       "warm": stats(row[key] for row in rows[1:])}
    return result


def compare(roots, client, rounds):
    with TemporaryDirectory() as tmp:
        homes = [Path(tmp) / side for side in ("a", "b")]
        for home in homes:
            project = home / "roblox-ui"
            project.mkdir(parents=True)
            shutil.copytree(ROOT / "evals/retrieval/fixture_vault", home / "vault")
            subprocess.run(["git", "init", "--quiet", "--template="], cwd=project,
                           capture_output=True, check=True, timeout=10)
            (project / "task.txt").touch()
        report = {step: [] for step in STEPS}
        totals = [[], []]
        for number in range(rounds):
            task = [[], []]
            for step in STEPS:
                pair = [None, None]
                for side in ((0, 1) if number % 2 == 0 else (1, 0)):
                    pair[side] = sample(roots[side], homes[side], client, step, number)
                    if pair[side] is not None:
                        task[side].append(pair[side])
                report[step].append(pair)
            for side, rows in enumerate(task):
                totals[side].append({key: sum(row[key] for row in rows)
                                     for key in ("chars", "bytes", "process_ms", "service_ms")})
        result = {}
        for step, pairs in report.items():
            if pairs[0][0] is None:
                result[step] = None
                continue
            result[step] = {"equal": sum(a["digest"] == b["digest"] for a, b in pairs),
                            "before": summary([a for a, _ in pairs]),
                            "after": summary([b for _, b in pairs])}
        result["total"] = ({"before": summary(totals[0]), "after": summary(totals[1])}
                           if None not in result.values() else None)
        return result


def main():
    if sys.argv[1:2] == ["--read"]:
        return read_note(Path(sys.argv[2]))
    from measure_hooks import Parser

    parser = Parser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=1)
    args = parser.parse_args()
    if args.rounds < 1 or not (args.baseline / "brain_eleven").is_dir():
        parser.error("Invalid benchmark arguments.")
    roots = (args.baseline.resolve(), ROOT)
    report = {client: compare(roots, client, args.rounds)
              for client in ("claude", "codex", "antigravity")}
    print(json.dumps({"rounds": args.rounds, "model_ms": 0, "clients": report}))


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt):
        sys.exit("Task benchmark failed.")
