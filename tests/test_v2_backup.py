"""Daily vault backup: every state against a local bare remote in tmp_path."""

from __future__ import annotations

import json
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from brain_eleven.infrastructure.locking import file_lock
from brain_eleven.runtime import backup
from brain_eleven.vault.paths import state_dir_for_vault

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
SECRET = "sk" + "_live_" + "ABCDEF0123456789" + "abcdef0123"  # built at runtime, not a literal


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@t", *args],
        cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
    vault = tmp_path / "vault"
    vault.mkdir()
    _git(vault, "init", "-b", "main")
    _git(vault, "remote", "add", "origin", str(bare))
    (vault / "not.md").write_text("ilk not\n", encoding="utf-8")
    backup.ac(vault)
    return vault, bare, tmp_path


def _remote_count(bare: Path) -> int:
    return int(_git(bare, "rev-list", "--count", "main").strip())


def test_ilk_yedek(env):
    vault, bare, _ = env
    result = backup.simdi(vault, NOW)
    assert result["status"] == "tamam"
    assert _remote_count(bare) == 1
    info = backup.durum(vault)
    assert info["last_success"] and info["last_status"] == "tamam"
    assert (vault / "not.md").read_text(encoding="utf-8") == "ilk not\n"
    assert not (vault / ".gitignore").exists()


def test_degisiklik_yok(env):
    vault, bare, _ = env
    backup.simdi(vault, NOW)
    result = backup.simdi(vault, NOW + timedelta(days=1))
    assert result["status"] == "degisiklik_yok"
    assert _remote_count(bare) == 1


def test_gunde_bir_kez(env):
    vault, bare, _ = env
    assert backup.gunluk(vault, NOW)["status"] == "tamam"
    (vault / "ikinci.md").write_text("yeni\n", encoding="utf-8")
    assert backup.gunluk(vault, NOW + timedelta(hours=3))["status"] == "bugun_denendi"
    assert _remote_count(bare) == 1
    assert backup.gunluk(vault, NOW + timedelta(days=1))["status"] == "tamam"
    assert _remote_count(bare) == 2


def test_uzak_ileride(env):
    vault, bare, tmp = env
    backup.simdi(vault, NOW)
    clone = tmp / "clone"
    _git(tmp, "clone", str(bare), str(clone))
    (clone / "baska.md").write_text("baska makine\n", encoding="utf-8")
    _git(clone, "add", "-A")
    _git(clone, "commit", "-m", "uzak")
    _git(clone, "push", "origin", "main")
    (vault / "yerel.md").write_text("yerel\n", encoding="utf-8")
    result = backup.simdi(vault, NOW + timedelta(days=1))
    assert result["status"] == "uzak_ileride"
    assert _remote_count(bare) == 2
    assert not (vault / "baska.md").exists()  # no merge/pull happened
    assert "yerel.md" in _git(vault, "status", "--porcelain", "-uall")


def test_erisilemeyen_remote(env, monkeypatch, capsys):
    vault, _, tmp = env
    _git(vault, "remote", "set-url", "origin", str(tmp / "yok.git"))  # nothing there: fetch must fail
    monkeypatch.setattr(backup, "_is_private", lambda v, u: True)  # privacy is tested elsewhere
    result = backup.simdi(vault, NOW)
    assert result["status"] == "ertelendi"
    assert capsys.readouterr().out == ""  # silent
    # that day counts as tried
    assert backup.gunluk(vault, NOW + timedelta(hours=1))["status"] == "bugun_denendi"


def test_gizli_anahtar(env, capsys):
    vault, bare, _ = env
    (vault / "Bilgi").mkdir()
    (vault / "Bilgi" / "kasa.md").write_text(f"api_key = {SECRET}\n", encoding="utf-8")
    result = backup.simdi(vault, NOW)
    assert result["status"] == "gizli_anahtar"
    assert result["not"] == "Bilgi/kasa.md"
    captured = capsys.readouterr()
    state_text = (state_dir_for_vault(vault) / "backup.json").read_text(encoding="utf-8")
    for blob in (json.dumps(result), captured.out, captured.err, state_text):
        assert SECRET not in blob
    assert _git(bare, "rev-list", "--all", "--count").strip() == "0"
    assert "Bilgi/kasa.md" in _git(vault, "status", "--porcelain", "-uall")  # nothing committed


def test_ozel_dogrulanamadi(env, monkeypatch):
    vault, bare, _ = env
    _git(vault, "remote", "set-url", "origin", "https://github.com/o/r.git")
    real_gh = backup._gh_repo_private
    monkeypatch.setattr(backup, "_gh_repo_private", lambda slug: False)
    assert backup.simdi(vault, NOW)["status"] == "ozel_dogrulanamadi"
    # gh missing: the real _gh_repo_private runs and _run reports "cannot start" (-2)
    real_run = backup._run
    monkeypatch.setattr(backup, "_gh_repo_private", real_gh)
    monkeypatch.setattr(backup, "_run", lambda argv, *a, **k: (-2, b"") if argv[0] == "gh" else real_run(argv, *a, **k))
    assert backup.simdi(vault, NOW)["status"] == "ozel_dogrulanamadi"
    assert _git(bare, "rev-list", "--all", "--count").strip() == "0"


def test_pushurl_ozel_degilse_push_yok(env, monkeypatch):
    vault, bare, _ = env
    _git(vault, "config", "remote.origin.pushurl", "https://github.com/o/public.git")
    monkeypatch.setattr(backup, "_gh_repo_private", lambda slug: False)
    assert backup.simdi(vault, NOW)["status"] == "ozel_dogrulanamadi"
    assert _git(bare, "rev-list", "--all", "--count").strip() == "0"


def test_gizli_anahtar_eski_yerel_committe(env, capsys):
    vault, bare, _ = env
    backup.simdi(vault, NOW)
    (vault / "gizli.md").write_text(f"token: {SECRET}\n", encoding="utf-8")
    _git(vault, "add", "-A")
    _git(vault, "commit", "-m", "A")
    _git(vault, "rm", "-q", "gizli.md")
    _git(vault, "commit", "-m", "B")  # HEAD no longer holds the secret
    result = backup.simdi(vault, NOW + timedelta(days=1))
    assert result["status"] == "gizli_anahtar" and result["not"] == "gizli.md"
    captured = capsys.readouterr()
    assert SECRET not in json.dumps(result) + captured.out + captured.err
    assert _remote_count(bare) == 1


def test_kapali_git_cagrilmaz(env, monkeypatch):
    vault, _, _ = env
    backup.kapat(vault)
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: calls.append(a))
    assert backup.simdi(vault, NOW) == {"status": "kapali"}
    assert backup.gunluk(vault, NOW) == {"status": "kapali"}
    assert backup.baslat_arka_planda(vault)["started"] is False
    assert calls == []


def test_es_zamanli_iki_islem(env):
    vault, bare, _ = env
    with file_lock(state_dir_for_vault(vault) / "backup", timeout=1):
        assert backup.simdi(vault, NOW) == {"status": "mesgul"}
    assert _remote_count_or_zero(bare) == 0


def _remote_count_or_zero(bare: Path) -> int:
    return int(_git(bare, "rev-list", "--all", "--count").strip())


def test_git_yok_ve_remote_yok(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    vault = tmp_path / "v"
    vault.mkdir()
    backup.ac(vault)
    assert backup.simdi(vault, NOW)["status"] == "git_yok"
    _git(vault, "init", "-b", "main")
    assert backup.simdi(vault, NOW)["status"] == "remote_yok"


def test_baslat_arka_planda_beklemez(env, monkeypatch):
    vault, _, _ = env
    seen = {}

    class FakePopen:
        def __init__(self, cmd, **kwargs):
            seen["cmd"], seen["kwargs"] = cmd, kwargs

        def wait(self, *a, **k):  # pragma: no cover - must never be called
            raise AssertionError("hook must not wait")

    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    start = time.monotonic()
    assert backup.baslat_arka_planda(vault) == {"started": True}
    assert time.monotonic() - start < 1
    assert seen["cmd"][-3:-1] == ["brain_eleven.runtime.backup", "--vault"] or "--vault" in seen["cmd"]
    assert seen["kwargs"]["stdout"] == subprocess.DEVNULL


def test_ozet_satirlari(env):
    vault, _, _ = env
    assert backup.ozet_satirlari(vault, NOW)[0].startswith("Yedek: henüz")
    backup.simdi(vault, NOW)
    lines = backup.ozet_satirlari(vault, NOW)
    assert lines == ["Yedek: son başarılı 2026-12-24"]
    old = backup.ozet_satirlari(vault, NOW + timedelta(days=4))
    assert any("3 günden eski" in x for x in old)
    # stopped
    (vault / "x.md").write_text(f"password: {SECRET}\n", encoding="utf-8")
    backup.simdi(vault, NOW + timedelta(days=1))
    stopped = backup.ozet_satirlari(vault, NOW + timedelta(days=1))
    assert any("durdu" in x and "x.md" in x for x in stopped)
    assert all(SECRET not in x for x in stopped)
    backup.kapat(vault)
    assert backup.ozet_satirlari(vault, NOW) == ["Yedek: kapalı"]


def test_kodda_yasak_git_komutu_yok():
    src = Path(backup.__file__).read_text(encoding="utf-8")
    for word in ('"--force"', '"-f"', '"merge"', '"rebase"', '"pull"', "--force-with-lease"):
        assert word not in src
