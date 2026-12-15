"""B36: the contract other systems rely on only grows; nothing in the committed baseline may disappear.

11 Orchestration calls Brain through `contract --json` commands and flags, the MCP tool names and
the standard card headings (Tek altyapı: Brain adds, never removes or renames). When a new name
becomes relied on, add it to ``tests/data/contract_baseline.json``; never delete a line there.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.mcp_server import _tool_definitions
from brain_eleven.vault import init_vault
from brain_eleven.vault.standards import LEARNED_SECTION, standard_init

BASELINE = json.loads((Path(__file__).parent / "data" / "contract_baseline.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


def _contract(capsys) -> dict:
    assert main(["contract", "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def missing_from_contract(contract: dict, baseline: dict) -> list[str]:
    missing: list[str] = []
    for key in ("contract", "mode_env", "trace_env"):
        if contract.get(key) != baseline[key]:
            missing.append(f"{key} changed")
    commands = {c["name"]: c for c in contract.get("commands", [])}
    for name, fields in baseline["commands"].items():
        cmd = commands.get(name)
        if cmd is None:
            missing.append(f"command {name}")
            continue
        for field, items in fields.items():
            have = set(cmd.get(field) or [])
            missing += [f"{name} {field} {item}" for item in items if item not in have]
    return missing


def missing_from_tools(tools: list[dict], baseline: dict) -> list[str]:
    have = {t["name"]: set((t.get("inputSchema") or {}).get("properties", {})) for t in tools}
    missing: list[str] = []
    for name, props in baseline["mcp_tools"].items():
        if name not in have:
            missing.append(f"mcp tool {name}")
            continue
        missing += [f"{name} argument {p}" for p in props if p not in have[name]]
    return missing


def test_b36_contract_keeps_every_baseline_command_and_flag(capsys):
    assert missing_from_contract(_contract(capsys), BASELINE) == []


def test_b36_mcp_tools_keep_every_baseline_name_and_argument():
    assert missing_from_tools(_tool_definitions(read_only=False), BASELINE) == []


def test_b36_new_standard_card_keeps_its_headings(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    res = standard_init(vault, "Sözleşme Deneme", domain="genel")
    body = (vault / res["card_path"]).read_text(encoding="utf-8")
    for heading in BASELINE["standard_card_template_headings"]:
        assert f"\n## {heading}\n" in body
    # "Öğrenilen Farklar" is added on the first learned difference; its name is fixed.
    assert LEARNED_SECTION == BASELINE["standard_learned_section"]


def test_b36_guard_catches_a_removed_or_renamed_flag(capsys):
    contract = _contract(capsys)
    broken = copy.deepcopy(contract)
    receipt = next(c for c in broken["commands"] if c["name"] == "receipt")
    receipt["flags"] = [f if f != "--trace-id" else "--trace" for f in receipt["flags"]]
    broken["commands"] = [c for c in broken["commands"] if c["name"] != "standard-list"]
    assert sorted(missing_from_contract(broken, BASELINE)) == ["command standard-list", "receipt flags --trace-id"]
    tools = [t for t in _tool_definitions(read_only=False) if t["name"] != "brain_receipt"]
    assert missing_from_tools(tools, BASELINE) == ["mcp tool brain_receipt"]
