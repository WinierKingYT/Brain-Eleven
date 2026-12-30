import hashlib
import json
import subprocess
import sys

import pytest

from tests import measure_pilot as pilot


def fixture_files():
    cases = [
        dict(id=i, lesson=f"DataStore otomatik kayıt aralığı {i} saniye.",
             apply_task=f"DataStore otomatik kayıt aralığı neydi {i}", counter_task=f"Merhaba {i}",
             apply_expected="ANSWER_SECRET", counter_expected="ANSWER_SECRET")
        for i in range(1, 11)
    ]
    rows = [
        dict(case=case["id"], task=task, arm=arm, blind=f"{index:016x}")
        for index, (case, task, arm) in enumerate(
            (case, task, arm) for arm in "ABC" for case in cases for task in ("apply", "counter"))
    ]
    raw = json.dumps(cases).encode()
    order = dict(cases_sha256=hashlib.sha256(raw).hexdigest(), baseline="abc1234",
                 candidate="def5678", order=rows)
    return raw, order


def test_design_and_blinding():
    raw, order = fixture_files()
    tasks = pilot.validate(raw, order)
    assert len(tasks) == 20
    assert "ANSWER_SECRET" not in repr(tasks)
    with pytest.raises(ValueError):
        pilot.validate(raw + b" ", order)
    for key in ("blind", "arm", "task", "case"):
        changed = json.loads(json.dumps(order))
        rows = changed["order"]
        other = next(row for row in rows if row[key] != rows[0][key])
        rows[0][key] = other[key]
        with pytest.raises(ValueError):
            pilot.validate(raw, changed)


def test_duplicate_task_or_incomplete_block():
    raw, order = fixture_files()
    cases = json.loads(raw)
    cases[0]["apply_task"] = cases[1]["counter_task"]
    duplicate = json.dumps(cases).encode()
    with pytest.raises(ValueError):
        pilot.validate(duplicate, dict(order, cases_sha256=hashlib.sha256(duplicate).hexdigest()))
    rows = order["order"]
    rows[0], rows[21] = rows[21], rows[0]
    with pytest.raises(ValueError):
        pilot.validate(raw, order)


def test_aggregate_only(monkeypatch):
    raw, order = fixture_files()
    calls = []

    def sample(root, lesson, task):
        calls.append((root, lesson, task))
        return task

    monkeypatch.setattr(pilot, "sample", sample)
    tasks = pilot.validate(raw, order)
    report = pilot.compare(tasks, ("B", "C"))
    assert len(calls) == 40
    assert report["equal"] == 20
    assert report["distinguishable"] is False
    assert report["chars"]["A"] == 0
    assert report["nonempty"] == {
        "A": {"apply": 0, "counter": 0},
        "B": {"apply": 10, "counter": 10},
        "C": {"apply": 10, "counter": 10},
    }
    assert "DataStore" not in str(report)
    assert "ANSWER_SECRET" not in str(calls)
    monkeypatch.setattr(pilot, "sample", lambda root, lesson, task: root)
    assert pilot.compare(tasks, ("B", "C"))["distinguishable"] is True
    monkeypatch.setattr(pilot, "sample", lambda root, lesson, task: " ")
    assert pilot.compare(tasks, ("B", "C"))["distinguishable"] is None
    monkeypatch.setattr(pilot, "sample", lambda root, lesson, task: "" if task.startswith("Merhaba") else root)
    assert pilot.compare(tasks, ("B", "C"))["nonempty"]["B"] == {"apply": 10, "counter": 0}


def test_identical_source_trees_rejected(monkeypatch):
    monkeypatch.setattr(pilot, "check_source", lambda root, ref: b"same")
    with pytest.raises(ValueError):
        pilot.check_sources(("B", "C"), {"baseline": "abc1234", "candidate": "def5678"})


def test_source_tree(monkeypatch, tmp_path):
    outputs = {"abc1234^{commit}:brain_eleven": b"same", "HEAD:brain_eleven": b"same",
               "brain_eleven": b""}
    monkeypatch.setattr(subprocess, "check_output", lambda args, **kwargs: outputs[args[-1]])
    pilot.check_source(tmp_path, "abc1234")
    outputs["HEAD:brain_eleven"] = b"changed"
    with pytest.raises(ValueError):
        pilot.check_source(tmp_path, "abc1234")
    outputs["HEAD:brain_eleven"] = b"same"
    outputs["brain_eleven"] = b"dirty"
    with pytest.raises(ValueError):
        pilot.check_source(tmp_path, "abc1234")


def test_real_hook_and_clean_state(monkeypatch, tmp_path):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "outside"))
    task = "DataStore otomatik kayıt aralığı neydi"
    result = pilot.sample(pilot.ROOT, "DataStore otomatik kayıt aralığı 60 saniye.", task)
    assert "60 saniye" in result
    assert "60 saniye" not in pilot.sample(pilot.ROOT, "DataStore otomatik kayıt aralığı 30 saniye.", task)
    assert not (tmp_path / "outside").exists()


def test_invalid_input_does_not_print_paths_or_answers(tmp_path):
    cases = tmp_path / "private.json"
    order = tmp_path / "order.json"
    raw, design = fixture_files()
    cases.write_bytes(raw)
    design["cases_sha256"] = "invalid"
    order.write_text(json.dumps(design))
    run = subprocess.run([sys.executable, "-B", pilot.__file__, "--baseline", str(tmp_path),
                          "--cases", str(cases), "--order", str(order)], capture_output=True)
    assert run.returncode == 1
    assert run.stdout == b""
    assert run.stderr == b""
