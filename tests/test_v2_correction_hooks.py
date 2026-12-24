"""handle_user_prompt: düzeltme kaydı metinsiz, hata kancayı bozmaz."""
from __future__ import annotations

import pytest

from brain_eleven.vault import correction_log
from brain_eleven.vault.hooks import handle_user_prompt
from brain_eleven.vault.init_vault import init_vault
from brain_eleven.vault.paths import state_dir_for_vault

MSG = "bundan sonra raporları Türkçe yaz"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    vault = tmp_path / "vault"
    init_vault(vault)
    (vault / "Projeler" / "A").mkdir(parents=True, exist_ok=True)
    (vault / "Projeler" / "B").mkdir(parents=True, exist_ok=True)
    return vault, tmp_path


def _payload(tmp_path, prompt, **extra):
    p = {"prompt": prompt, "cwd": str(tmp_path / "A"), "session_id": "SESSION-secret-123"}
    p.update(extra)
    return p


def test_kayit_yazilir(env):
    vault, tmp = env
    out = handle_user_prompt(vault, _payload(tmp, MSG))
    assert isinstance(out, dict)
    entries = correction_log.read_entries(vault)
    assert len(entries) == 1
    assert entries[0]["kind"] == "yeni"


def test_kural_vardi(env):
    vault, tmp = env
    kural = vault / "Companion" / "Kurallar.md"
    kural.parent.mkdir(parents=True, exist_ok=True)
    kural.write_text("# Kurallar\n\n- Raporları Türkçe yaz\n", encoding="utf-8")
    handle_user_prompt(vault, _payload(tmp, MSG))
    entries = correction_log.read_entries(vault)
    assert len(entries) == 1
    assert entries[0]["kind"] in ("yeni", "kural_vardi")


@pytest.mark.parametrize(
    "extra,prompt",
    [
        ({"agent_id": "x1"}, MSG),
        ({"agent_type": "coder"}, MSG),
        ({}, "<task-notification>" + MSG + "</task-notification>"),
        ({}, "/komut " + MSG),
        ({}, MSG + " " + "uzun metin " * 80),
    ],
)
def test_sayilmayanlar(env, extra, prompt):
    vault, tmp = env
    handle_user_prompt(vault, _payload(tmp, prompt, **extra))
    assert correction_log.read_entries(vault) == []


def test_tek_sozcuk_akis_bozulmaz(env):
    vault, tmp = env
    assert handle_user_prompt(vault, _payload(tmp, "demiştim")) == {}


def test_state_metin_ve_oturum_icermez(env):
    vault, tmp = env
    handle_user_prompt(vault, _payload(tmp, MSG))
    files = [f for f in (tmp / "state").rglob("*") if f.is_file()]
    assert files
    for f in files:
        data = f.read_bytes().decode("utf-8", "replace").lower()
        for bad in ("raporları", "raporlari", "türkçe", "turkce", "session-secret-123"):
            assert bad not in data, f


def test_bozuk_jsonl(env):
    vault, tmp = env
    path = state_dir_for_vault(vault) / correction_log.LOG_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xfe\x00garbage\x80\n{{{\n" * 20)
    assert isinstance(handle_user_prompt(vault, _payload(tmp, MSG)), dict)


def test_record_hatasi(env, monkeypatch):
    vault, tmp = env

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(correction_log, "record", boom)
    assert isinstance(handle_user_prompt(vault, _payload(tmp, MSG)), dict)


# --- handle_session_start: önceki düzeltme için tek satır hatırlatma ---
import os
from datetime import datetime, timedelta, timezone

from brain_eleven.vault.hooks import MAX_SESSION_START_CHARS, handle_session_start

RULE = "Raporları Türkçe yaz"


def _rules(vault, text, rel="Companion/Kurallar.md"):
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _ss(tmp, sid, project="A"):
    out = handle_session_start(
        tmp / "vault", {"cwd": str(tmp / project), "session_id": sid, "source": "startup"}
    )
    return out.get("hookSpecificOutput", {}).get("additionalContext", "")


def _prompt(vault, tmp, sid="s1", project="A"):
    handle_user_prompt(vault, {"prompt": MSG, "cwd": str(tmp / project), "session_id": sid})


def test_hatirlatma_bir_kez(env):
    vault, tmp = env
    _rules(vault, f"# Kurallar\n\n- {RULE}\n")
    _prompt(vault, tmp)
    assert correction_log.read_entries(vault)[0]["kind"] == "kural_vardi"
    ctx = _ss(tmp, "s2")
    assert "Önceki oturumdaki düzeltme" in ctx and RULE in ctx
    assert "Önceki oturumdaki düzeltme" not in _ss(tmp, "s3")


def test_kural_degisince_yok(env):
    vault, tmp = env
    p = _rules(vault, f"# Kurallar\n\n- {RULE}\n")
    t = datetime.now(timezone.utc) - timedelta(minutes=5)
    from brain_eleven.vault.corrections import classify

    res = classify(vault, MSG, "A")
    correction_log.record(vault, session_id="s1", project="A", kind=res["kind"], rule_hash=res["rule_hash"], now=t)
    future = (t + timedelta(minutes=2)).timestamp()
    os.utime(p, (future, future))
    assert "Önceki oturumdaki düzeltme" not in _ss(tmp, "s2")
    assert "Önceki oturumda bir düzeltme" not in _ss(tmp, "s3")


def test_baska_proje_yok(env):
    vault, tmp = env
    _prompt(vault, tmp, project="A")
    assert "Önceki oturumda bir düzeltme" not in _ss(tmp, "s2", project="B")


def test_kural_yoksa_kurallar_md_hatirlatmasi(env):
    vault, tmp = env
    _prompt(vault, tmp)
    assert "Kurallar.md'ye yazılmadı" in _ss(tmp, "s2")


def test_gizli_kural_gorunmez(env):
    vault, tmp = env
    _rules(vault, f"---\nvisibility: private\n---\n# Kurallar\n\n- {RULE}\n")
    _prompt(vault, tmp)
    assert RULE not in _ss(tmp, "s2")


def test_session_start_bozuk_jsonl(env):
    vault, tmp = env
    path = state_dir_for_vault(vault) / correction_log.LOG_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xfe\x00garbage\x80\n{{{\n" * 20)
    assert isinstance(handle_session_start(vault, {"cwd": str(tmp / "A"), "session_id": "s2"}), dict)


def test_hatirlatma_butce_asilmaz(env):
    vault, tmp = env
    _rules(vault, f"# Kurallar\n\n- {RULE}\n")
    _prompt(vault, tmp)
    assert len(_ss(tmp, "s2")) <= MAX_SESSION_START_CHARS
