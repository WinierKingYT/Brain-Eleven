"""Tests for Stage 3: safe locked writer, intent recovery, tasks, and records."""

from __future__ import annotations

import json
import os
import random
from pathlib import Path
import subprocess
import sys
import time
import unicodedata

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import (
    NoteConflictError,
    NoteExistsError,
    NoteNotFoundError,
    TaskRevisionConflictError,
    VaultLockTimeout,
    VaultSafetyError,
    init_vault,
    list_tasks,
    note_create,
    note_edit,
    note_lock,
    note_read,
    recover_intents,
    search_notes,
    state_dir_for_vault,
    task_create,
    task_update,
    vault_recap,
    vault_yakala,
    write_learning,
    write_receipt,
)
from brain_eleven.vault.frontmatter import FrontmatterEditError, parse_note, update_frontmatter
from brain_eleven.vault.paths import VaultPathError
from brain_eleven.vault.writer import _lock_digest, sha256_bytes


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))


def test_note_crud_hash_conflict_and_secret_rejection(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)

    created = note_create(
        vault,
        "Projeler/Demo/karar.md",
        "# Mimari Karar\n\nİlk satır.\n",
        frontmatter={"type": "decision", "project": "Demo"},
    )
    assert created["status"] == "CREATED"
    assert len(search_notes(vault, "Mimari Karar", project="Demo", auto_sync=False)) == 1

    with pytest.raises(NoteExistsError):
        note_create(vault, "Projeler/Demo/karar.md", "tekrar")

    read1 = note_read(vault, "Projeler/Demo/karar.md")
    assert read1["sha256"] == created["sha256"]
    assert read1["frontmatter"]["project"] == "Demo"

    # Simulated concurrent Obsidian edit by human
    (vault / "Projeler" / "Demo" / "karar.md").write_text(
        "# Mimari Karar\n\nSahip elle düzenledi.\n", encoding="utf-8"
    )
    with pytest.raises(NoteConflictError) as exc_info:
        note_edit(vault, "Projeler/Demo/karar.md", expected_hash=read1["sha256"], append="Ajan satırı")
    assert exc_info.value.expected_hash == read1["sha256"]

    # Read fresh hash and edit cleanly
    read2 = note_read(vault, "Projeler/Demo/karar.md")
    edited = note_edit(
        vault,
        "Projeler/Demo/karar.md",
        expected_hash=read2["sha256"],
        replace_old="Sahip elle düzenledi.",
        replace_new="Sahip ve ajan güncelledi.",
        frontmatter_updates={"status": "active"},
    )
    assert edited["status"] == "UPDATED"
    read3 = note_read(vault, "Projeler/Demo/karar.md")
    assert read3["frontmatter"]["status"] == "active"
    assert "Sahip ve ajan güncelledi." in read3["body"]

    # Secret rejection leaves existing note untouched
    with pytest.raises(VaultSafetyError):
        note_create(vault, "Bilgi/Kavramlar/sir.md", "token: sk_live_1234567890abcdef1234")
    with pytest.raises(VaultSafetyError):
        note_edit(
            vault,
            "Projeler/Demo/karar.md",
            expected_hash=read3["sha256"],
            append="ghp_abcdefghijklmnopqrstuvwxyz1234",
        )
    assert note_read(vault, "Projeler/Demo/karar.md")["sha256"] == read3["sha256"]

    with pytest.raises(NoteNotFoundError):
        note_read(vault, "Bilgi/olmayan.md")
    with pytest.raises(VaultPathError):
        note_create(vault, "../escape.md", "hayir")


def test_multiprocess_concurrent_note_edits_lose_no_updates(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    note_create(vault, "Companion/shared.md", "# Shared\n")

    worker_code = (
        "import sys, time\n"
        "from brain_eleven.vault import note_read, note_edit, NoteConflictError\n"
        "vault, rel, tag, count = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])\n"
        "for i in range(count):\n"
        "    while True:\n"
        "        cur = note_read(vault, rel)\n"
        "        try:\n"
        "            note_edit(vault, rel, expected_hash=cur['sha256'], append=f'{tag}-{i}')\n"
        "            break\n"
        "        except NoteConflictError:\n"
        "            time.sleep(0.005)\n"
    )
    env = os.environ.copy()
    repo_root = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = repo_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    p1 = subprocess.Popen(
        [sys.executable, "-c", worker_code, str(vault), "Companion/shared.md", "W1", "15"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    p2 = subprocess.Popen(
        [sys.executable, "-c", worker_code, str(vault), "Companion/shared.md", "W2", "15"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    out1, err1 = p1.communicate(timeout=30)
    out2, err2 = p2.communicate(timeout=30)
    assert p1.returncode == 0, err1 or out1
    assert p2.returncode == 0, err2 or out2

    final = note_read(vault, "Companion/shared.md")
    lines = set(final["content"].splitlines())
    for i in range(15):
        assert f"W1-{i}" in lines
        assert f"W2-{i}" in lines


def test_interrupted_write_intent_recovery_and_corrupted_temp_protection(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    res = note_create(vault, "Bilgi/Kavramlar/kurtarma.md", "# Kurtarma\n\nİlk sürüm.\n")
    target = vault / "Bilgi" / "Kavramlar" / "kurtarma.md"
    intents_dir = state_dir_for_vault(vault) / "intents"
    intents_dir.mkdir(parents=True, exist_ok=True)

    # Case 1: Crash after writing valid temp + intent before os.replace -> completes atomically
    new_bytes = b"# Kurtarma\n\nTamamlanan kesinti yazimi.\n"
    temp1 = target.parent / ".b11tmp-crash1.md"
    temp1.write_bytes(new_bytes)
    (intents_dir / "0001-valid.json").write_text(
        json.dumps(
            {
                "rel_path": "Bilgi/Kavramlar/kurtarma.md",
                "target_path": str(target),
                "temp_path": str(temp1),
                "expected_sha256": res["sha256"],
                "new_sha256": sha256_bytes(new_bytes),
            }
        ),
        encoding="utf-8",
    )
    rec1 = recover_intents(vault)
    assert rec1["recovered"] == 1
    assert not temp1.exists()
    assert "Tamamlanan kesinti yazimi." in note_read(vault, "Bilgi/Kavramlar/kurtarma.md")["content"]

    # Case 2: Crash with corrupted/partial temp file -> target stays completely intact
    good_before = note_read(vault, "Bilgi/Kavramlar/kurtarma.md")
    temp2 = target.parent / ".b11tmp-corrupt.md"
    temp2.write_bytes(b"bozuk yarim icerik")
    (intents_dir / "0002-corrupt.json").write_text(
        json.dumps(
            {
                "rel_path": "Bilgi/Kavramlar/kurtarma.md",
                "target_path": str(target),
                "temp_path": str(temp2),
                "expected_sha256": good_before["sha256"],
                "new_sha256": sha256_bytes(b"beklenen tam icerik"),
            }
        ),
        encoding="utf-8",
    )
    rec2 = recover_intents(vault)
    assert rec2["cleaned"] == 1
    assert not temp2.exists()
    assert note_read(vault, "Bilgi/Kavramlar/kurtarma.md")["sha256"] == good_before["sha256"]

    # Case 3: Interrupted note_create (target didn't exist yet)
    create_target = vault / "Bilgi" / "Kavramlar" / "yarim-olusturma.md"
    create_bytes = "# Yarım Oluşturma\n\nKurtarıldı.\n".encode("utf-8")
    temp3 = create_target.parent / ".b11tmp-create.md"
    temp3.write_bytes(create_bytes)
    (intents_dir / "0003-create.json").write_text(
        json.dumps(
            {
                "rel_path": "Bilgi/Kavramlar/yarim-olusturma.md",
                "target_path": str(create_target),
                "temp_path": str(temp3),
                "expected_sha256": None,
                "new_sha256": sha256_bytes(create_bytes),
            }
        ),
        encoding="utf-8",
    )
    assert note_read(vault, "Bilgi/Kavramlar/yarim-olusturma.md")["content"] == create_bytes.decode("utf-8")


def test_tasks_receipts_learn_recap_yakala_and_cli(tmp_path, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)

    # Tasks with optimistic revision
    t = task_create(vault, "İndeks doğrulama", project="Brain-Eleven", priority="high", body="Testleri yaz.")
    assert t["revision"] == 1
    assert len(list_tasks(vault, project="Brain-Eleven")) == 1

    u1 = task_update(vault, t["id"], expected_revision=1, status="in_progress", append="İlk adım bitti.")
    assert u1["revision"] == 2
    with pytest.raises(TaskRevisionConflictError):
        task_update(vault, t["id"], expected_revision=1, status="done")

    u2 = task_update(vault, t["id"], expected_revision=2, status="done")
    assert u2["revision"] == 3
    assert list_tasks(vault, project="Brain-Eleven", active_only=True) == []
    assert len(list_tasks(vault, project="Brain-Eleven", active_only=False)) == 1

    # Receipts: idempotent, rejects absolute path, writes Günlük
    with pytest.raises(ValueError):
        write_receipt(vault, "Tam yol sızmasın", sources=[r"C:\Users\secret\file.py"])
    r1 = write_receipt(
        vault,
        "Güvenli yazıcı ve kilit tamamlandı.",
        project="Brain-Eleven",
        next_step="4. aşamaya geç",
        sources=["brain_eleven/vault/writer.py", "#121"],
        client="claude",
    )
    assert r1["status"] == "CREATED"
    r2 = write_receipt(
        vault,
        "Güvenli yazıcı ve kilit tamamlandı.",
        project="Brain-Eleven",
        next_step="4. aşamaya geç",
        sources=["#121", "brain_eleven/vault/writer.py"],
        client="claude",
    )
    assert r2["status"] == "DUPLICATE"
    daily_files = list((vault / "Günlük").glob("*.md"))
    assert len(daily_files) == 1
    assert "Güvenli yazıcı ve kilit tamamlandı." in daily_files[0].read_text(encoding="utf-8")

    # Learn & recap
    lr = write_learning(vault, "Windows msvcrt Kilidi", "Kilitlemeden önce seek(0) şart.", tags=["windows", "lock"])
    assert lr["status"] == "CREATED"
    rc = vault_recap(vault, days=7, project="Brain-Eleven")
    assert rc["count"] == 1
    assert "Güvenli yazıcı" in rc["text"]

    # Yakala v2
    y1 = vault_yakala(vault, "ekle", "https://example.com/makale")
    assert y1["status"] == "CAPTURED"
    assert vault_yakala(vault, "liste")["count"] == 1
    y_done = vault_yakala(vault, "bitti", y1["item"], note="Bilgi/Kavramlar/windows-msvcrt-kilidi.md")
    assert y_done["status"] == "DONE"
    assert vault_yakala(vault, "liste")["count"] == 0

    # CLI smoke for new v2 commands
    assert main(["--vault", str(vault), "note-create", "Projeler/Demo/cli.md", "--content", "Başlangıç"]) == 0
    cli_created = json.loads(capsys.readouterr().out)
    assert main(["--vault", str(vault), "note-read", "Projeler/Demo/cli.md"]) == 0
    cli_read = json.loads(capsys.readouterr().out)
    assert cli_read["sha256"] == cli_created["sha256"]
    assert (
        main(
            [
                "--vault",
                str(vault),
                "note-edit",
                "Projeler/Demo/cli.md",
                "--expected-hash",
                cli_read["sha256"],
                "--append",
                "CLI satırı",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert main(["--vault", str(vault), "learn", "CLI Öğrenim", "Kısa not"]) == 0
    capsys.readouterr()
    assert main(["--vault", str(vault), "recap", "--days", "7", "--json"]) == 0
    cli_recap = json.loads(capsys.readouterr().out)
    assert cli_recap["count"] == 1


def test_stage3_counterexample_fixes(tmp_path, monkeypatch, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)

    # 1. CRLF replace_old and empty replace_old rejection and conflicting flags
    crlf_path = vault / "Bilgi" / "Kavramlar" / "crlf.md"
    crlf_path.write_bytes(b"# Baslik\r\nsatir1\r\nsatir2\r\n")
    r_crlf = note_read(vault, "Bilgi/Kavramlar/crlf.md")
    edited = note_edit(
        vault,
        "Bilgi/Kavramlar/crlf.md",
        expected_hash=r_crlf["sha256"],
        replace_old="satir1\r\nsatir2",
        replace_new="satir1\nyeni",
    )
    assert edited["status"] == "UPDATED"
    r_crlf2 = note_read(vault, "Bilgi/Kavramlar/crlf.md")
    with pytest.raises(ValueError):
        note_edit(vault, "Bilgi/Kavramlar/crlf.md", expected_hash=r_crlf2["sha256"], replace_old="", replace_new="x")
    with pytest.raises(ValueError):
        note_edit(vault, "Bilgi/Kavramlar/crlf.md", expected_hash=r_crlf2["sha256"], content="a", append="b")

    # 2. Frontmatter block scalar indicator value "|" does not swallow visibility/revision
    note_create(
        vault,
        "Bilgi/Kavramlar/pipe.md",
        "govde",
        frontmatter={"sym": "|", "visibility": "private", "revision": 1},
    )
    pipe_read = note_read(vault, "Bilgi/Kavramlar/pipe.md")
    assert pipe_read["frontmatter"]["sym"] == "|"
    assert pipe_read["frontmatter"]["visibility"] == "private"
    assert pipe_read["frontmatter"]["revision"] == 1

    # 3. task_update body containing "---" does not break frontmatter
    t = task_create(vault, "Ayırıcı Görev")
    t_upd = task_update(
        vault,
        f"görevler/{Path(t['path']).name}",
        expected_revision=1,
        body="---\nstatus: sahte\n---\nGerçek gövde",
    )
    assert t_upd["revision"] == 2
    t_read = note_read(vault, t["path"])
    assert t_read["frontmatter"]["id"] == t["id"]
    assert "Gerçek gövde" in t_read["body"]

    # 4. Receipt rejects traversal, env vars, malformed http:///, and https://user:pass@
    for bad_src in (
        "../../../etc/passwd",
        "./~/secret.txt",
        "$HOME/.ssh/id_rsa",
        "http:///etc/passwd",
        "https://admin:s3cr3tpass@example.com/repo",
    ):
        with pytest.raises(ValueError):
            write_receipt(vault, "Kötü kaynak engeli", sources=[bad_src])

    # 5. Yakala catches secrets in UTF-16LE files and leaves no orphaned attachments
    utf16_secret = tmp_path / "secret16.txt"
    utf16_secret.write_bytes("api_key=super_secret_token_12345".encode("utf-16"))
    with pytest.raises(VaultSafetyError):
        vault_yakala(vault, "ekle", str(utf16_secret))
    assert list((vault / "Gelen" / "Ekler").iterdir()) == []

    # 6. Failed replace cleans up .b11tmp-* and intent so vault is never bricked
    target_edit = note_create(vault, "Companion/failclean.md", "# Clean\n")
    orig_replace = os.replace

    def boom_replace(src, dst):
        if Path(dst).name == "failclean.md":
            raise PermissionError("simulated read-only target")
        return orig_replace(src, dst)

    monkeypatch.setattr(os, "replace", boom_replace)
    with pytest.raises(PermissionError):
        note_edit(vault, "Companion/failclean.md", expected_hash=target_edit["sha256"], append="ek")
    monkeypatch.undo()
    assert list((vault / "Companion").glob(".b11tmp-*")) == []
    assert list((state_dir_for_vault(vault) / "intents").glob("*.json")) == []
    assert note_read(vault, "Companion/failclean.md")["sha256"] == target_edit["sha256"]

    # 7. Illegal Windows path chars / reserved names rejected
    with pytest.raises(VaultPathError):
        note_create(vault, "Bilgi/CON.md", "reserved")
    with pytest.raises(VaultPathError):
        note_create(vault, "Bilgi/bad?.md", "illegal")

    # 8. CLI non-dict --frontmatter returns exit code 2 cleanly
    assert main(["--vault", str(vault), "note-create", "Bilgi/badfm.md", "--frontmatter", '["x"]']) == 2
    err_out = json.loads(capsys.readouterr().out)
    assert err_out["status"] == "FAILED"


def test_g5_busy_index_returns_stale_orphan_cleanup_and_md_only(tmp_path, capsys):
    import os
    import sqlite3
    import time
    from brain_eleven.vault.index import index_db_path
    from brain_eleven.vault.writer import recover_intents

    vault = tmp_path / "kasa"
    init_vault(vault)

    # 1. Non-.md paths must be refused by note_create and CLI note-create
    with pytest.raises(ValueError):
        note_create(vault, "Projeler/a.txt", "yasak uzanti")
    capsys.readouterr()
    assert main(["--vault", str(vault), "note-create", "Projeler/a.txt", "--content", "yasak"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "FAILED"
    assert not (vault / "Projeler" / "a.txt").exists()

    # 2. Orphan .b11tmp-*.md older than 1 hour without intent is cleaned by recover_intents
    orphan = vault / "Companion" / ".b11tmp-orphan.md"
    orphan.write_text("eski artik", encoding="utf-8")
    stale_epoch = time.time() - 7200
    os.utime(orphan, (stale_epoch, stale_epoch))
    fresh = vault / "Companion" / ".b11tmp-fresh.md"
    fresh.write_text("yeni gecici", encoding="utf-8")
    rec_res = recover_intents(vault)
    assert rec_res["cleaned"] >= 1
    assert not orphan.exists()
    assert fresh.exists()

    # 3. Busy index during note_edit: file replace succeeds with index_stale=True, next search repairs it
    created = note_create(vault, "Bilgi/Kavramlar/kilit-test.md", "# Test\n\neski icerik\n")
    db_path = index_db_path(vault)
    blocker = sqlite3.connect(os.fspath(db_path), isolation_level=None)
    blocker.execute("BEGIN EXCLUSIVE")
    try:
        edited = note_edit(
            vault,
            "Bilgi/Kavramlar/kilit-test.md",
            expected_hash=created["sha256"],
            body="# Test\n\nyeni guncel benzersiz_g5_metin\n",
        )
    finally:
        blocker.rollback()
        blocker.close()

    assert edited["status"] == "UPDATED"
    assert edited["index_stale"] is True
    assert "benzersiz_g5_metin" in note_read(vault, "Bilgi/Kavramlar/kilit-test.md")["body"]

    # Next search even with auto_sync=False notices index-stale marker and repairs index
    hits = search_notes(vault, "benzersiz_g5_metin", auto_sync=False)
    assert [h["rel_path"] for h in hits] == ["Bilgi/Kavramlar/kilit-test.md"]


def _subproc_env() -> dict[str, str]:
    env = os.environ.copy()
    repo_root = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = repo_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def test_g11_two_processes_50_appends_each_100_unique_lines(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    note_create(vault, "Companion/g11-concurrent.md", "# Concurrent\n")

    worker_code = (
        "import sys, time\n"
        "from brain_eleven.vault import note_read, note_edit, NoteConflictError\n"
        "vault, rel, tag, count = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])\n"
        "for i in range(count):\n"
        "    while True:\n"
        "        cur = note_read(vault, rel)\n"
        "        try:\n"
        "            note_edit(vault, rel, expected_hash=cur['sha256'], append=f'{tag}-{i}')\n"
        "            break\n"
        "        except NoteConflictError:\n"
        "            time.sleep(0.005)\n"
    )
    env = _subproc_env()

    p1 = subprocess.Popen(
        [sys.executable, "-c", worker_code, str(vault), "Companion/g11-concurrent.md", "W1", "50"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    p2 = subprocess.Popen(
        [sys.executable, "-c", worker_code, str(vault), "Companion/g11-concurrent.md", "W2", "50"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    out1, err1 = p1.communicate(timeout=90)
    out2, err2 = p2.communicate(timeout=90)
    assert p1.returncode == 0, err1 or out1
    assert p2.returncode == 0, err2 or out2

    final = note_read(vault, "Companion/g11-concurrent.md")
    worker_lines = [ln for ln in final["content"].splitlines() if ln.startswith(("W1-", "W2-"))]
    assert len(worker_lines) == 100
    line_set = set(worker_lines)
    for i in range(50):
        assert f"W1-{i}" in line_set
        assert f"W2-{i}" in line_set


def test_g11_crash_between_temp_and_intent_preserves_note_and_cleans_orphan(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    created = note_create(vault, "Bilgi/Kavramlar/g11-temp-only.md", "# Temp Only\n\nOrijinal icerik.\n")
    target = vault / "Bilgi" / "Kavramlar" / "g11-temp-only.md"

    orphan = target.parent / ".b11tmp-crash-no-intent.md"
    orphan.write_bytes(b"# Crash\n\nYarida kalan temp.\n")

    current = note_read(vault, "Bilgi/Kavramlar/g11-temp-only.md")
    assert current["sha256"] == created["sha256"]
    assert "Orijinal icerik." in current["content"]

    stale_epoch = time.time() - 7200
    os.utime(orphan, (stale_epoch, stale_epoch))
    rec = recover_intents(vault)
    assert rec["cleaned"] >= 1
    assert not orphan.exists()

    after = note_read(vault, "Bilgi/Kavramlar/g11-temp-only.md")
    assert after["sha256"] == created["sha256"]
    assert "Orijinal icerik." in after["content"]


def test_g11_crash_between_intent_and_replace_recovers_on_read(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    rel = "Bilgi/Kavramlar/g11-intent-crash.md"
    created = note_create(vault, rel, "# Intent\n\nIlk icerik.\n")
    target = vault / "Bilgi" / "Kavramlar" / "g11-intent-crash.md"

    new_bytes = b"# G11\n\nIntent sonrasi kurtarildi.\n"
    temp_file = target.parent / ".b11tmp-intent-crash.md"
    temp_file.write_bytes(new_bytes)

    intents_dir = state_dir_for_vault(vault) / "intents"
    intents_dir.mkdir(parents=True, exist_ok=True)
    digest = _lock_digest(rel)
    intent_file = intents_dir / f"{digest}--crash.json"
    intent_file.write_text(
        json.dumps(
            {
                "rel_path": rel,
                "target_path": str(target),
                "temp_path": str(temp_file),
                "expected_sha256": created["sha256"],
                "new_sha256": sha256_bytes(new_bytes),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    recovered = note_read(vault, rel)
    assert recovered["sha256"] == sha256_bytes(new_bytes)
    assert recovered["content"] == new_bytes.decode("utf-8")
    assert not temp_file.exists()
    assert not intent_file.exists()


def _spawn_lock_holder(vault: Path, rel_path: str) -> subprocess.Popen[str]:
    holder_code = (
        "import sys\n"
        "from brain_eleven.vault import note_lock\n"
        "vault, rel = sys.argv[1], sys.argv[2]\n"
        "with note_lock(vault, rel):\n"
        "    print('LOCKED', flush=True)\n"
        "    sys.stdin.readline()\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_code, str(vault), rel_path],
        env=_subproc_env(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    ready = proc.stdout.readline().strip() if proc.stdout else ""
    if ready != "LOCKED":
        stderr = proc.stderr.read() if proc.stderr else ""
        proc.kill()
        proc.wait(timeout=5)
        raise AssertionError(f"Lock holder failed to signal ready: {ready!r} stderr={stderr!r}")
    return proc


def test_g11_stale_hash_rejected_and_lock_timeout_raised(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    rel = "Bilgi/Kavramlar/g11-stale.md"
    v1 = note_create(vault, rel, "# Stale\n\nv1\n")
    v2 = note_edit(vault, rel, expected_hash=v1["sha256"], body="# Stale\n\nv2\n")

    with pytest.raises(NoteConflictError):
        note_edit(vault, rel, expected_hash=v1["sha256"], body="# Stale\n\nv3\n")

    on_disk = note_read(vault, rel)
    assert on_disk["sha256"] == v2["sha256"]
    assert "v2" in on_disk["content"]

    holder = _spawn_lock_holder(vault, rel)
    try:
        with pytest.raises(VaultLockTimeout):
            with note_lock(vault, rel, timeout=0.25, poll_interval=0.02):
                pass
        if holder.stdin:
            holder.stdin.write("\n")
            holder.stdin.flush()
            holder.stdin.close()
        assert holder.wait(timeout=15) == 0
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=5)


def test_g11_nfc_nfd_and_case_variants_share_lock(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)

    nfc = unicodedata.normalize("NFC", "Bilgi/Örnek.md")
    nfd = unicodedata.normalize("NFD", "Bilgi/Örnek.md")
    lower = "bilgi/örnek.md"
    upper = "BILGI/ÖRNEK.MD"
    assert nfc != nfd
    assert _lock_digest(nfc) == _lock_digest(nfd) == _lock_digest(lower) == _lock_digest(upper)

    holder = _spawn_lock_holder(vault, nfc)
    try:
        with pytest.raises(VaultLockTimeout):
            with note_lock(vault, nfd, timeout=0.25, poll_interval=0.02):
                pass
        with pytest.raises(VaultLockTimeout):
            with note_lock(vault, lower, timeout=0.25, poll_interval=0.02):
                pass
        if holder.stdin:
            holder.stdin.write("\n")
            holder.stdin.flush()
            holder.stdin.close()
        assert holder.wait(timeout=15) == 0
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=5)


_HAND_YAML = """---
# elle yazıldı
surum: 2.10
not: |+
  satır bir

  # yorum değil
kisiler:
  - ad: Ali
    tel: 0532
durum: açık  # bekliyor
tags:
  - oyun
uzun: birinci parça
  devam eden parça
---

gövde
"""


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_frontmatter_edit_changes_only_the_named_key(tmp_path, eol):
    vault = tmp_path / "kasa"
    init_vault(vault)
    path = vault / "Bilgi/Elle.md"
    raw = _HAND_YAML.replace("\n", eol)
    path.write_bytes(raw.encode())

    def edit(**kw):
        return note_edit(vault, "Bilgi/Elle.md", expected_hash=note_read(vault, "Bilgi/Elle.md")["sha256"], **kw)

    edit(frontmatter_updates={"durum": "bitti", "yeni": ["a: b"], "surum": 2.1})
    expected = raw.replace("durum: açık", "durum: bitti").replace(f"parça{eol}---", f"parça{eol}yeni:{eol}  - \"a: b\"{eol}---")
    assert path.read_bytes() == expected.encode()
    edit(body="yeni gövde")
    assert path.read_bytes() == expected.replace("gövde", "yeni gövde").encode()
    edit(append="ek", frontmatter_updates={"tags": ["oyun", "ses"]})
    expected = expected.replace("gövde", "yeni gövde").replace(f"  - oyun{eol}", f"  - oyun{eol}  - ses{eol}") + f"ek{eol}"
    assert path.read_bytes() == expected.encode()
    for key in ("kisiler", "uzun"):
        with pytest.raises(ValueError, match="was not changed"):
            edit(frontmatter_updates={key: "x"})
    with pytest.raises(ValueError, match="was not changed"):
        edit(frontmatter_updates={"liste": [{"ad": "Ali"}]})
    assert path.read_bytes() == expected.encode()


def test_frontmatter_update_fuzz():
    rnd = random.Random(2)
    values = ["2.10", "a: b", "x # y", "'t'", "- x", "C:\\y\\", "İğne", "", None, True, 7, 2.5, [], ["ı", "#a"], {"k": "v"}, "iki\nsatır"]
    shapes = [
        ["K: 1.50"], ["K: düz  # yorum"], ["K:", "  - a", "  - b c"], ["K:", "- a"], ["K: |", "  x: y", "", "  # z"],
        ["K:", "  - ad: A", "    tel: 05"], ["K: uzun", "  devam"], ["K:", "  a: 1"], ["K:", "  - a", "  # iç", "  - b"], ["K: {a: 1}"], ["# K: yorum"],
        ["K:", "  - a", "  -", "  - b"], ["K: [a, b] # not"], ["K: # not", "  - a"], ["K: [a,", "  b]"], ["K: [", "  a,", "]"],
    ]
    done = refused = 0
    for _ in range(3000):
        keys = rnd.sample("abcdef", 4)
        blocks = {k: [ln.replace("K", k, 1) for ln in rnd.choice(shapes)] for k in keys}
        eol = rnd.choice(["\n", "\r\n"])
        text = eol.join(["---", *(ln for b in blocks.values() for ln in b), "---", "", "gövde", ""])
        key, value = rnd.choice([*keys, "yeni"]), rnd.choice(values)
        try:
            new = update_frontmatter(text, {key: value})
        except FrontmatterEditError:
            refused += 1
            continue
        done += 1
        assert parse_note(new)[0][key] == ("iki satır" if value == "iki\nsatır" else value)
        kept = [ln for k, b in blocks.items() if k != key or b[0].startswith("#") for ln in b]
        lines = iter(new.split(eol))
        assert all(ln in lines for ln in kept), (text, new)
        assert new.endswith(eol.join(["---", "", "gövde", ""]))
    assert done > 1500 and refused > 100


@pytest.mark.parametrize(
    ("old", "value", "new"),
    [
        ("tags:\n  - a\n  -\n  - b", ["x"], "tags:\n  - x"),
        ("tags:\n  - a\n  - ", ["x"], "tags:\n  - x"),
        ("tags: [a, b] # not", ["x", "y"], "tags:  # not\n  - x\n  - y"),
        ("tags: # not\n  - a\n  - b", ["x"], "tags:  # not\n  - x"),
        ("tags: [a,\n  b]", ["x"], "tags:\n  - x"),
        ("tags: [\n  a,\n  b\n]", ["x"], "tags:\n  - x"),
        ("tags: a", "bir\r\niki", "tags: bir iki"),
        ("tags: a", ["bir\niki"], "tags:\n  - bir iki"),
    ],
)
def test_ordinary_frontmatter_edits_are_accepted(old, value, new):
    note = "---\ntitle: T\n{}\nson: z\n---\ngövde\n"
    if "\n" in old or "[" in old:
        assert parse_note(note.format(old))[0]["tags"][0] == "a"  # a merge must see the old items
    out = update_frontmatter(note.format(old), {"tags": value})
    assert out == note.format(new)
    assert parse_note(out)[0]["tags"] == (["x", "y"] if "y" in value else ["x"] if "x" in value else "bir iki" if isinstance(value, str) else ["bir iki"])


def test_comment_inside_a_flow_list_is_not_lost():
    with pytest.raises(FrontmatterEditError):
        update_frontmatter("---\ntags: [a,\n  b, # ikinci\n  c]\n---\n", {"tags": ["x"]})


def test_content_that_starts_with_a_rule_keeps_title_and_project(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    note_create(vault, "Bilgi/Cizgi.md", "eski", frontmatter={"title": "Çizgi", "type": "note", "project": "Alfa"})
    note_edit(
        vault, "Bilgi/Cizgi.md", expected_hash=note_read(vault, "Bilgi/Cizgi.md")["sha256"],
        content="---\nilk bölüm\n\n---\nikinci bölüm\n", frontmatter_updates={"tags": ["x"]},
    )
    note = note_read(vault, "Bilgi/Cizgi.md")
    assert note["frontmatter"]["title"] == "Çizgi" and note["frontmatter"]["project"] == "Alfa"
    assert "ilk bölüm" in note["body"] and "ikinci bölüm" in note["body"]
