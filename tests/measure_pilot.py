"""Validate the 2.42 blind design and compare isolated hook contexts without running agents."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
TASKS = ("apply", "counter")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError


def validate(raw, order):
    if hashlib.sha256(raw).hexdigest() != order["cases_sha256"]:
        raise ValueError
    cases = json.loads(raw.decode("utf-8"))
    ids = set(range(1, 11))
    if len(cases) != len(ids) or any(type(case["id"]) is not int for case in cases):
        raise ValueError
    if {case["id"] for case in cases} != ids:
        raise ValueError
    tasks = []
    for case in cases:
        for field in ("lesson", "apply_task", "counter_task", "apply_expected", "counter_expected"):
            if not isinstance(case[field], str) or not case[field].strip():
                raise ValueError
        tasks.extend((kind, case["lesson"], case[f"{kind}_task"]) for kind in TASKS)
    if len({task.strip() for _, _, task in tasks}) != len(tasks):
        raise ValueError

    expected = {(i, kind, arm) for i in ids for kind in TASKS for arm in "ABC"}
    blind = set()
    block = set()
    for index, row in enumerate(order["order"]):
        if index % len(tasks) == 0:
            block.clear()
        code = row["blind"]
        if not re.fullmatch("[0-9a-fA-F]{16}", code) or code.lower() in blind:
            raise ValueError
        blind.add(code.lower())
        if type(row["case"]) is not int:
            raise ValueError
        key = row["case"], row["task"], row["arm"]
        if key not in expected or key[:2] in block:
            raise ValueError
        block.add(key[:2])
        expected.remove(key)
    if expected:
        raise ValueError
    return tasks


def check_source(root, revision):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.PIPE,
                                       timeout=10).strip()

    if not re.fullmatch("[0-9a-fA-F]{7,40}", revision):
        raise ValueError
    tree = git("rev-parse", "--verify", "HEAD:brain_eleven")
    if git("rev-parse", "--verify", f"{revision}^{{commit}}:brain_eleven") != tree:
        raise ValueError
    if git("status", "--porcelain", "--untracked-files=all", "--", "brain_eleven"):
        raise ValueError
    return tree


def check_sources(roots, order):
    baseline = check_source(roots[0], order["baseline"])
    candidate = check_source(roots[1], order["candidate"])
    if baseline == candidate:
        raise ValueError


SETUP = """
import json
import sys
from brain_eleven.vault.embeddings import load_embed_config
from brain_eleven.vault.init_vault import init_vault
from brain_eleven.vault.records import write_learning

vault = sys.argv[1]
init_vault(vault)
if load_embed_config(vault)["enabled"]:
    raise ValueError
lesson = json.load(sys.stdin)
result = write_learning(vault, "Ajan dersi", lesson, soz="ajan", log_daily=False)
if result["status"] != "CREATED":
    raise ValueError
"""


def sample(root, lesson, task):
    with TemporaryDirectory() as tmp:
        home = Path(tmp)
        vault, state = home / "vault", home / "state"
        project = home / "project"
        project.mkdir()
        env = {key: value for key, value in os.environ.items()
               if not key.upper().startswith(("BRAIN_ELEVEN_", "PYTHON", "GIT_"))}
        env.update(PYTHONPATH=str(root), BRAIN_ELEVEN_STATE_DIR=str(state),
                   HOME=tmp, USERPROFILE=tmp, PYTHONIOENCODING="utf-8")

        def run(args, data):
            return subprocess.run([sys.executable, "-B", "-s", *args], cwd=project, env=env,
                                  input=json.dumps(data).encode(), capture_output=True,
                                  timeout=30, check=True).stdout

        run(["-c", SETUP, str(vault)], lesson)
        payload = {"session_id": "pilot", "cwd": str(project), "prompt": task}
        output = json.loads(run(["-m", "brain_eleven.runtime.launcher", "--vault", str(vault),
                                 "--client", "claude", "--event", "UserPromptSubmit"], payload))
        record, = state.glob("*/last-hook.json")
        diagnostic = json.loads(record.read_bytes())
        if (diagnostic["client"], diagnostic["event"], diagnostic["status"]) != (
                "claude", "UserPromptSubmit", "OK"):
            raise ValueError
        if output == {}:
            return ""
        hook = output["hookSpecificOutput"]
        text = hook["additionalContext"]
        if hook["hookEventName"] != "UserPromptSubmit" or not isinstance(text, str):
            raise ValueError
        return text


def compare(tasks, roots):
    chars = dict.fromkeys("ABC", 0)
    nonempty = {arm: dict.fromkeys(TASKS, 0) for arm in "ABC"}
    equal = 0
    for kind, lesson, task in tasks:
        before, after = (sample(root, lesson, task) for root in roots)
        for arm, text in (("B", before), ("C", after)):
            chars[arm] += len(text)
            nonempty[arm][kind] += bool(text.strip())
        equal += before == after
    has_context = any(count for counts in nonempty.values() for count in counts.values())
    return {"tasks": len(tasks), "chars": chars, "nonempty": nonempty, "equal": equal,
            "distinguishable": equal != len(tasks) if has_context else None}


def main():
    parser = Parser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--order", type=Path, required=True)
    args = parser.parse_args()
    order = json.loads(args.order.read_text(encoding="utf-8"))
    tasks = validate(args.cases.read_bytes(), order)
    roots = (args.baseline.resolve(), ROOT)
    check_sources(roots, order)
    print(json.dumps(compare(tasks, roots)))


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt):
        sys.exit(1)
