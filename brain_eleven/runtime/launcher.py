"""Fast, stdlib-only native hook entrypoint for Brain-Eleven v2."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from brain_eleven.vault.hooks import dispatch_hook  # noqa: E402
from brain_eleven.vault.paths import state_dir_for_vault  # noqa: E402

SKILL_EVENTS = ("PostToolUse", "UserPromptExpansion")
# Pasted logs and long tool results must not switch the hook off; this only stops a runaway input.
MAX_HOOK_INPUT_BYTES = 8 * 1024 * 1024
ALL_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PreInvocation",
    "PreCompact",
    "Stop",
    "SessionEnd",
    "SubagentStart",
    *SKILL_EVENTS,
    "InstructionsLoaded",
)


def hook(vault: str | Path, client: str, event: str, payload: dict) -> dict:
    """Dispatch a single hook event against a v2 vault (fail-open)."""
    return dispatch_hook(vault, client, event, payload)


def _emit(client: str, result: dict) -> None:
    """Write the hook result. Codex adds plain stdout as developer context, so it gets nothing when empty."""
    if client == "codex" and not result:
        return
    if isinstance(result.get("stdout"), str):  # Claude's PreCompact reads plain text, not JSON
        sys.stdout.buffer.write(result["stdout"].encode("utf-8") + b"\n")
        sys.stdout.buffer.flush()
        return
    print(json.dumps(result, ensure_ascii=True), flush=True)


def _main_antigravity(args: argparse.Namespace) -> int:
    """Antigravity: always one line of valid JSON on stdout and exit code 0."""
    result: dict = {}
    try:
        raw = sys.stdin.buffer.read(MAX_HOOK_INPUT_BYTES + 1)
        if len(raw) <= MAX_HOOK_INPUT_BYTES:
            payload = json.loads(raw)
            if isinstance(payload, dict):
                from brain_eleven.runtime import antigravity_hook

                result = antigravity_hook.run(args.vault, args.event, payload)
    except Exception:
        result = {}
    if not isinstance(result, dict):
        result = {}
    print(json.dumps(result, ensure_ascii=True), flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m brain_eleven.runtime.launcher")
    parser.add_argument("--vault", required=True)
    parser.add_argument("--client", default="claude", choices=["claude", "codex", "antigravity"])
    parser.add_argument("--event", required=True, choices=list(ALL_EVENTS))
    args = parser.parse_args(argv)

    if os.environ.get("BRAIN_ELEVEN_MODE", "").strip().lower() == "orchestra":
        _emit(args.client, {})
        return 0

    if args.client == "antigravity":
        return _main_antigravity(args)

    try:
        raw = sys.stdin.buffer.read(MAX_HOOK_INPUT_BYTES + 1)
        if len(raw) > MAX_HOOK_INPUT_BYTES:
            raise ValueError("Hook input too large")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("Invalid hook input")
        result = hook(args.vault, args.client, args.event, payload)
    except Exception as exc:
        result = {}
        try:
            sd = state_dir_for_vault(args.vault)
            sd.mkdir(parents=True, exist_ok=True)
            (sd / "last-hook.json").write_text(
                json.dumps(
                    {
                        "client": args.client,
                        "event": args.event,
                        "status": "ERROR",
                        "error": type(exc).__name__,
                    }
                ),
                encoding="utf-8",
            )
        except (OSError, ValueError):
            pass

    _emit(args.client, result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
