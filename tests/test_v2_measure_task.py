import hashlib
import json
import os
import shutil
import subprocess
import sys

import pytest

from brain_eleven.runtime.mcp_server import BrainMcpServer
from tests import measure_task


@pytest.mark.parametrize("client", ["claude", "codex"])
@pytest.mark.parametrize("output", [
    {},
    {"decision": "block", "reason": "x"},
    {"decision": "block", "systemMessage": "x"},
    {"decision": "block", "reason": "x", "systemMessage": "y"},
    {"decision": "allow", "reason": "x", "systemMessage": "x"},
    {"decision": "block", "reason": " ", "systemMessage": " "},
])
def test_rejects_invalid_stop(client, output):
    with pytest.raises(ValueError):
        measure_task.hook_text(output, client, "Stop")


@pytest.mark.parametrize("step", ["SessionStart", "UserPromptSubmit", "SubagentStart"])
def test_rejects_wrong_event(step):
    output = {"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": "x"}}
    with pytest.raises(ValueError):
        measure_task.hook_text(output, "claude", step)


@pytest.mark.parametrize("change", [
    {"isError": True},
    {"status": "FAILED"},
    {"path": "wrong.md"},
    {"content": "wrong"},
    {"structuredContent": {"status": "FAILED"}},
])
def test_rejects_invalid_note(tmp_path, monkeypatch, capsys, change):
    path = tmp_path / measure_task.NOTE
    path.parent.mkdir(parents=True)
    path.write_bytes(b"private")
    note = {"status": "OK", "path": measure_task.NOTE, "content": "private"}
    note.update({key: value for key, value in change.items() if key in note})
    result = {"isError": change.get("isError", False),
              "structuredContent": change.get("structuredContent", note),
              "content": [{"type": "text", "text": json.dumps(note)}]}
    monkeypatch.setattr(BrainMcpServer, "__init__", lambda *a, **kw: None)
    monkeypatch.setattr(BrainMcpServer, "handle_message", lambda *a: {"result": result})
    with pytest.raises(ValueError):
        measure_task.read_note(tmp_path)
    assert not capsys.readouterr().out


def test_read_child_only_returns_metrics(tmp_path):
    vault = tmp_path / "vault"
    shutil.copytree(measure_task.ROOT / "evals/retrieval/fixture_vault", vault)
    env = dict(os.environ, PYTHONPATH=str(measure_task.ROOT),
               BRAIN_ELEVEN_STATE_DIR=str(tmp_path / "state"),
               HOME=str(tmp_path), USERPROFILE=str(tmp_path))
    run = subprocess.run([sys.executable, "-B", measure_task.__file__, "--read", str(vault)],
                         env=env, cwd=tmp_path, capture_output=True, check=True, timeout=30)
    data = json.loads(run.stdout)
    assert data.keys() == {"chars", "bytes", "service_ms", "digest"}
    assert all(isinstance(data[key], (int, float)) and data[key] > 0
               for key in ("chars", "bytes", "service_ms"))
    assert len(bytes.fromhex(data["digest"])) == hashlib.sha256().digest_size
    assert not run.stderr
