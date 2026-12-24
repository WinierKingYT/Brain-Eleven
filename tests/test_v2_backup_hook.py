"""Daily backup wired to the CLI, the SessionEnd hook and doctor --ozet."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime import backup
from brain_eleven.vault import dispatch_hook, init_vault
from brain_eleven.vault.doctor import doctor, format_doctor_summary


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


@pytest.fixture
def vault(tmp_path):
    v = tmp_path / "vault"
    init_vault(v)
    return v


class _FakeProc:
    def wait(self, *a, **k):
        raise AssertionError("hook must not wait")

    communicate = poll = wait


def _spy(monkeypatch):
    calls = []

    def fake_popen(cmd, *a, **k):
        calls.append(cmd)
        return _FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    return calls


def _backup_calls(calls):
    return [c for c in calls if "brain_eleven.runtime.backup" in c]


def _snapshot(root: Path):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_session_end_starts_detached_backup_without_waiting(vault, monkeypatch):
    backup.ac(vault)
    calls = _spy(monkeypatch)
    dispatch_hook(vault, "claude", "SessionEnd", {"session_id": "s1", "cwd": str(vault)})
    assert len(_backup_calls(calls)) == 1


def test_off_runs_nothing(vault, monkeypatch):
    calls = _spy(monkeypatch)
    dispatch_hook(vault, "claude", "SessionEnd", {"session_id": "s1", "cwd": str(vault)})
    assert not _backup_calls(calls)
    # The hook's own read-only `git status` (existing change tracking) may run; no backup git step may.
    backup_steps = {"add", "commit", "push", "fetch", "ls-remote"}
    assert not [c for c in calls if c and str(c[0]).lower().startswith("git") and backup_steps & set(map(str, c))]
    assert backup.baslat_arka_planda(vault) == {"started": False, "reason": "kapali"}


def test_stop_does_not_start_backup(vault, monkeypatch):
    backup.ac(vault)
    calls = _spy(monkeypatch)
    dispatch_hook(vault, "claude", "Stop", {"session_id": "s1", "cwd": str(vault)})
    assert not _backup_calls(calls)


def test_hook_failure_is_swallowed(vault, monkeypatch):
    backup.ac(vault)

    def boom(_v):
        raise RuntimeError("x")

    monkeypatch.setattr(backup, "baslat_arka_planda", boom)
    dispatch_hook(vault, "codex", "SessionEnd", {"session_id": "s1", "cwd": str(vault)})


def test_cli_yedek_writes_nothing_into_vault(vault, capsys):
    before = _snapshot(vault)
    for action, enabled in (("ac", True), ("durum", True), ("kapat", False)):
        assert main(["--vault", str(vault), "yedek", action]) == 0
        assert json.loads(capsys.readouterr().out)["enabled"] is enabled
    assert _snapshot(vault) == before


@pytest.mark.parametrize(
    "status,code",
    [("tamam", 0), ("degisiklik_yok", 0), ("ertelendi", 0)]
    + [(s, 1) for s in ("gizli_anahtar", "yarim_islem", "uzak_ileride", "ozel_dogrulanamadi", "git_hata", "okunamadi", "push_hata", "git_yok")],
)
def test_cli_yedek_simdi_exit_code(vault, monkeypatch, capsys, status, code):
    backup.ac(vault)
    monkeypatch.setattr(backup, "_attempt", lambda root: {"status": status, "reason": "neden"})
    assert main(["--vault", str(vault), "yedek", "simdi"]) == code
    assert json.loads(capsys.readouterr().out)["status"] == status
    assert main(["--vault", str(vault), "yedek", "durum"]) == 0


def test_doctor_lines_off_on_warning(vault):
    result = doctor(vault)
    assert result["backup"] == ["Yedek: kapalı"]
    assert "Yedek: kapalı" in format_doctor_summary(result)

    backup.ac(vault)
    state = backup._read_state(vault)
    state["last_success"] = datetime.now(timezone.utc).isoformat()
    state["last_status"] = "ok"
    backup._write_state(vault, state)
    lines = doctor(vault)["backup"]
    assert lines == [f"Yedek: son başarılı {datetime.now().date().isoformat()}"]
    assert lines[0] in format_doctor_summary(doctor(vault))

    state["last_success"] = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
    backup._write_state(vault, state)
    assert "Uyarı: son başarılı yedek" in format_doctor_summary(doctor(vault))

    state["last_success"] = datetime.now(timezone.utc).isoformat()
    state["last_status"] = "gizli_anahtar"
    state["reason"] = "Notlar/a.md"
    backup._write_state(vault, state)
    assert "Uyarı: son yedek denemesi durdu" in format_doctor_summary(doctor(vault))
