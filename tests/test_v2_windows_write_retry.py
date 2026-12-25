"""B21: note writes survive short Windows sharing errors, and the note lock is fair across processes."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from brain_eleven.runtime import path_safety
from brain_eleven.runtime.path_safety import is_transient_replace_error, replace_with_retry
from brain_eleven.vault import TaskRevisionConflictError, init_vault, note_create, note_delete, note_edit, note_history, note_read, note_restore, task_create, task_update
from brain_eleven.vault import writer
from brain_eleven.vault.paths import state_dir_for_vault


def _win_error(code: int = 32) -> PermissionError:
    exc = PermissionError(13, "The process cannot access the file")
    exc.winerror = code  # what Windows sets on a sharing violation
    return exc


def _flaky_replace(monkeypatch, failures: int, *, code: int = 32, only_suffix: str = "") -> list[str]:
    real = os.replace
    calls: list[str] = []

    def fake(src, dst):
        if only_suffix and not str(dst).endswith(only_suffix):
            return real(src, dst)
        calls.append(str(dst))
        if len(calls) <= failures:
            raise _win_error(code)
        return real(src, dst)

    monkeypatch.setattr(path_safety.os, "replace", fake)
    return calls


def test_transient_error_detection():
    assert is_transient_replace_error(_win_error(5))
    assert is_transient_replace_error(_win_error(32))
    assert is_transient_replace_error(_win_error(33))
    assert not is_transient_replace_error(PermissionError(13, "denied"))
    assert not is_transient_replace_error(_win_error(2))
    assert not is_transient_replace_error(FileNotFoundError(2, "missing"))


def test_replace_waits_out_sharing_violation(tmp_path, monkeypatch):
    src, dst = tmp_path / "a.tmp", tmp_path / "a.md"
    src.write_text("yeni", encoding="utf-8")
    dst.write_text("eski", encoding="utf-8")
    calls = _flaky_replace(monkeypatch, failures=2)
    replace_with_retry(src, dst)
    assert len(calls) == 3
    assert dst.read_text(encoding="utf-8") == "yeni"
    assert not src.exists()


def test_replace_gives_up_after_timeout(tmp_path, monkeypatch):
    src, dst = tmp_path / "a.tmp", tmp_path / "a.md"
    src.write_text("yeni", encoding="utf-8")
    _flaky_replace(monkeypatch, failures=10**6)
    t0 = time.monotonic()
    with pytest.raises(PermissionError):
        replace_with_retry(src, dst, timeout=0.05)
    assert time.monotonic() - t0 < 1.0


def test_replace_does_not_retry_real_permission_error(tmp_path, monkeypatch):
    calls: list[int] = []

    def fake(src, dst):
        calls.append(1)
        raise PermissionError(13, "denied")

    monkeypatch.setattr(path_safety.os, "replace", fake)
    with pytest.raises(PermissionError):
        replace_with_retry(tmp_path / "a", tmp_path / "b")
    assert calls == [1]


def test_note_edit_survives_short_sharing_violation(tmp_path, monkeypatch):
    vault = tmp_path / "kasa"
    init_vault(vault)
    note_create(vault, "Companion/ortak.md", "# Ortak\n")
    cur = note_read(vault, "Companion/ortak.md")
    calls = _flaky_replace(monkeypatch, failures=2, only_suffix="ortak.md")
    note_edit(vault, "Companion/ortak.md", expected_hash=cur["sha256"], append="ikinci oturum satırı")
    assert len(calls) == 3
    assert "ikinci oturum satırı" in note_read(vault, "Companion/ortak.md")["body"]
    assert not list((vault / "Companion").glob(".b11tmp-*"))
    assert not list((state_dir_for_vault(vault) / "intents").glob("*"))


def test_note_edit_persistent_error_cleans_up(tmp_path, monkeypatch):
    vault = tmp_path / "kasa"
    init_vault(vault)
    note_create(vault, "Companion/ortak.md", "# Ortak\n")
    cur = note_read(vault, "Companion/ortak.md")
    _flaky_replace(monkeypatch, failures=10**6, only_suffix="ortak.md")
    real = writer.replace_with_retry
    monkeypatch.setattr(writer, "replace_with_retry", lambda s, d, **kw: real(s, d, timeout=0.05, **kw))
    with pytest.raises(PermissionError):
        note_edit(vault, "Companion/ortak.md", expected_hash=cur["sha256"], append="kaybolmasın")
    monkeypatch.undo()
    assert note_read(vault, "Companion/ortak.md")["sha256"] == cur["sha256"]
    assert not list((vault / "Companion").glob(".b11tmp-*"))
    assert not list((state_dir_for_vault(vault) / "intents").glob("*"))


def _wait_marker(vault: Path, rel: str) -> Path:
    return state_dir_for_vault(vault) / "locks" / f"{writer._lock_digest(rel)}.wait"


def test_fresh_marker_of_other_process_makes_fast_acquirer_step_aside(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    marker = _wait_marker(vault, "Companion/ortak.md")
    marker.parent.mkdir(parents=True, exist_ok=True)

    marker.write_text(str(os.getpid() + 1), encoding="ascii")
    t0 = time.monotonic()
    with writer.note_lock(vault, "Companion/ortak.md"):
        pass
    assert time.monotonic() - t0 >= writer._GIVE_WAY_SECONDS * 0.9

    # Own marker, or one left long ago by a crashed process: no waiting.
    for content, age in ((str(os.getpid()), 0.0), (str(os.getpid() + 1), 5.0)):
        marker.write_text(content, encoding="ascii")
        if age:
            old = time.time() - age
            os.utime(marker, (old, old))
        t0 = time.monotonic()
        with writer.note_lock(vault, "Companion/ortak.md"):
            pass
        assert time.monotonic() - t0 < writer._GIVE_WAY_SECONDS * 0.9


def test_waiter_leaves_marker_and_clears_it(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    rel = "Companion/ortak.md"
    env = os.environ.copy()
    repo_root = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = repo_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys, time\n"
            "from brain_eleven.vault.writer import note_lock\n"
            "with note_lock(sys.argv[1], sys.argv[2]):\n"
            "    print('held', flush=True)\n"
            "    time.sleep(0.8)\n",
            str(vault),
            rel,
        ],
        env=env,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "held"
        done = threading.Event()

        def acquire():
            with writer.note_lock(vault, rel):
                pass
            done.set()

        t = threading.Thread(target=acquire)
        t.start()
        marker = _wait_marker(vault, rel)
        deadline = time.monotonic() + 0.6
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert marker.read_text(encoding="ascii") == str(os.getpid())
        t.join(timeout=10)
        assert done.is_set()
        assert not marker.exists()
    finally:
        holder.wait(timeout=10)


@pytest.mark.parametrize("op", ["edit", "delete", "restore", "task"])
def test_text_saved_by_another_program_during_the_wait_is_kept(tmp_path, monkeypatch, op):
    vault = tmp_path / "kasa"
    init_vault(vault)
    if op == "task":
        task = task_create(vault, "Kargo takibi")
        rel = task["path"]
    else:
        rel = "Bilgi/Bekleyen.md"
        note_create(vault, rel, "# Bekleyen\n")
    if op == "restore":
        note_edit(vault, rel, expected_hash=note_read(vault, rel)["sha256"], append="ara sürüm")
    note = note_read(vault, rel)
    target = vault / rel
    name = "unlink" if op == "delete" else "replace"
    real = getattr(os, name)
    waited = []

    def busy(*args, **kw):
        if Path(args[-1]) == target and not waited:
            waited.append(1)
            target.write_bytes(target.read_bytes() + "Elle yazılan satır\n".encode())
            raise _win_error()
        return real(*args, **kw)

    monkeypatch.setattr(os, name, busy)
    with pytest.raises((writer.NoteConflictError, TaskRevisionConflictError)):
        if op == "edit":
            note_edit(vault, rel, expected_hash=note["sha256"], append="ajan")
        elif op == "delete":
            note_delete(vault, rel, expected_hash=note["sha256"], reason="deneme")
        elif op == "task":
            task_update(vault, task["id"], expected_revision=1, status="done")
        else:
            note_restore(vault, rel)
    assert waited and "Elle yazılan satır" in target.read_text(encoding="utf-8")
    assert not [v for v in note_history(vault, rel)["versions"] if v["before"] == "delete"]
    assert not list(target.parent.glob(".b11tmp-*"))


def test_note_made_by_another_program_during_create_is_kept(tmp_path, monkeypatch):
    vault = tmp_path / "kasa"
    init_vault(vault)
    target = vault / "Bilgi/Yeni.md"
    real = writer._write_intent

    def slow(*args):
        target.write_text("elle", encoding="utf-8")
        return real(*args)

    monkeypatch.setattr(writer, "_write_intent", slow)
    with pytest.raises(writer.NoteExistsError):
        note_create(vault, "Bilgi/Yeni.md", "# Ajan\n")
    assert target.read_text(encoding="utf-8") == "elle"
