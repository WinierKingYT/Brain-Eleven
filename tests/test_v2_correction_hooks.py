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
        ({"agent_id": "x1", "agent_type": "coder"}, MSG),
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
    p.write_text(f"# Kurallar\n\n- {RULE}, istisnasız\n", encoding="utf-8")
    os.utime(p, (t.timestamp() - 9999,) * 2)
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


LINE = "Önceki oturum"


def _count(ctx):
    return sum(ln.startswith(LINE) and "düzeltme" in ln for ln in ctx.splitlines())


def test_bes_duzeltme_bir_kez_hatirlatilir(env):
    vault, tmp = env
    now = datetime.now(timezone.utc)
    for i in range(5):  # a minute ahead: later than every file init_vault has just written
        correction_log.record(
            vault, session_id="s1", project="A", kind="yeni", rule_hash=None, now=now + timedelta(minutes=i + 1)
        )
    assert [_count(_ss(tmp, f"n{i}")) for i in range(4)] == [1, 0, 0, 0]


def test_kural_degisince_hepsi_kapanir(env):
    vault, tmp = env
    now = datetime.now(timezone.utc)
    for i in range(3):
        correction_log.record(
            vault, session_id="s1", project="A", kind="yeni", rule_hash=None, now=now - timedelta(minutes=i)
        )
    _rules(vault, "- Yeni kural\n", rel="Projeler/A/Kurallar.md")
    assert [_count(_ss(tmp, f"n{i}")) for i in range(3)] == [0, 0, 0]
    assert all(e["shown"] for e in correction_log.read_entries(vault))


def test_karar_notu_yazilinca_kapanir(env):
    vault, tmp = env
    _prompt(vault, tmp)
    _rules(vault, "---\ntype: karar\nproject: A\n---\n# K\n\nRapor dili\n", rel="Projeler/A/Kararlar/K.md")
    assert _count(_ss(tmp, "s2")) == 0


def test_baska_projenin_kurali_kapatmaz(env):
    vault, tmp = env
    _prompt(vault, tmp)
    _rules(vault, "- Yeni kural\n", rel="Projeler/B/Kurallar.md")
    assert _count(_ss(tmp, "s2")) == 1


def test_sirli_kural_adi_cikmaz(env):
    vault, tmp = env
    key = "sk-" + "ant-api03-" + "AbCdEf1234567890" * 2
    _rules(vault, f"# K\n\n- {RULE} api_key={key}\n")
    _prompt(vault, tmp)
    assert correction_log.read_entries(vault)[0]["rule"] is None
    ctx = _ss(tmp, "s2")
    assert _count(ctx) == 1 and key[:12] not in ctx and f'"{RULE}' not in ctx


def test_yalniz_agent_type_ana_oturumdur(env):
    vault, tmp = env
    handle_user_prompt(vault, _payload(tmp, MSG, agent_type="reviewer"))
    assert len(correction_log.read_entries(vault)) == 1


@pytest.mark.parametrize("new", [None, f"---\nvisibility: private\n---\n- {RULE}\n"])
def test_kaybolan_kural_kaydi_kapanir(env, monkeypatch, new):
    vault, tmp = env
    p = _rules(vault, f"- {RULE}\n")
    _prompt(vault, tmp)
    p.unlink() if new is None else p.write_text(new, encoding="utf-8")
    # Even when the change itself is not noticed (no stored fingerprint), the record must not stay open.
    (state_dir_for_vault(vault) / correction_log.PRINT_NAME).unlink()
    assert _count(_ss(tmp, "s2")) == 0
    assert correction_log.read_entries(vault)[0]["shown"]


def test_isaretleyemeyen_oturum_gostermez(env, monkeypatch):
    vault, tmp = env
    _prompt(vault, tmp)
    monkeypatch.setattr(correction_log, "mark_shown", lambda *a, **k: False)  # the other session was first
    assert _count(_ss(tmp, "s2")) == 0


def test_ayni_anda_iki_oturum_bir_satir(env):
    import threading

    vault, tmp = env
    _prompt(vault, tmp)
    _ss(tmp, "isit", project="B")
    out = []
    threads = [threading.Thread(target=lambda i=i: out.append(_count(_ss(tmp, f"n{i}")))) for i in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(out) == [0, 0, 0, 1]


def test_olcum_kaydetmez_ve_hatirlatmayi_harcamaz(env):
    import json

    from brain_eleven.runtime import recall_probe, retrieval_eval

    vault, tmp = env
    _prompt(vault, tmp)
    q = tmp / "q.json"
    q.write_text(json.dumps({"questions": [{"id": "1", "question": MSG, "groups": [["rapor"]]}]}), encoding="utf-8")
    recall_probe.probe(vault, tmp / "A", questions_path=q, mode="prompt")
    retrieval_eval._run_door("hook", vault, MSG, "A", "n", 0, tmp, [])
    assert [e["shown"] for e in correction_log.read_entries(vault)] == [False]
    assert _count(_ss(tmp, "s2")) == 1


def test_kilit_kancayi_bekletmez(env):
    import time

    from brain_eleven.infrastructure.locking import file_lock

    vault, tmp = env
    _prompt(vault, tmp)
    timed = []
    real = correction_log.record
    with file_lock(correction_log._path(vault)):
        t = time.monotonic()
        assert not real(vault, session_id="s", project="A", kind="yeni", rule_hash=None)
        timed.append(time.monotonic() - t)
    assert timed[0] < 0.5


def test_devam_eden_oturum_kendi_kaydini_kapatmaz(env):
    vault, tmp = env
    now = datetime.now(timezone.utc)
    for sid in ("s1", "s2"):
        correction_log.record(vault, session_id=sid, project="A", kind="yeni", rule_hash=None, now=now)
    assert _count(_ss(tmp, "s2")) == 1  # s2 resumed: shows s1's record, keeps its own
    assert [_count(_ss(tmp, sid)) for sid in ("s3", "s4")] == [1, 0]


def _stop(vault, tmp, sid, event="Stop"):
    from brain_eleven.vault.hooks import handle_stop_or_end

    return handle_stop_or_end(vault, event, {"session_id": sid, "cwd": str(tmp / "A")})


def _rule(vault):
    with (vault / "Companion" / "Kurallar.md").open("a", encoding="utf-8") as f:
        f.write("\n- **kural:** Raporlar Türkçe.\n")


def test_oturum_bitmeden_bir_kez_hatirlatir(env):
    vault, tmp = env
    assert _stop(vault, tmp, "s0") == {}
    handle_user_prompt(vault, _payload(tmp, MSG, session_id="s1"))
    first = _stop(vault, tmp, "s1")
    assert first["decision"] == "block" and "kural yazılmadı" in first["reason"] and "`receipt` de yaz" in first["reason"]
    assert _stop(vault, tmp, "s1") == {} and _stop(vault, tmp, "s1", "SessionEnd") == {}
    assert _stop(vault, tmp, "s2") == {}  # another session's correction


def test_kural_ya_da_eleven_karari_yazildiysa_susar(env):
    from brain_eleven.vault import write_learning

    vault, tmp = env
    handle_user_prompt(vault, _payload(tmp, MSG, session_id="s1"))
    _rule(vault)
    assert _stop(vault, tmp, "s1") == {}
    handle_user_prompt(vault, _payload(tmp, MSG, session_id="s2"))
    write_learning(vault, "Rapor dili", "Raporlar her zaman Türkçe yazılır.", soz="eleven-karar")
    assert _stop(vault, tmp, "s2") == {}


def test_okunamayan_kural_dosyasi_yanlis_uyarmaz(env, monkeypatch):
    vault, tmp = env
    handle_user_prompt(vault, _payload(tmp, MSG, session_id="s1"))
    monkeypatch.setattr(correction_log, "rules_print", lambda *a: None)
    assert _stop(vault, tmp, "s1") == {}


def test_eski_surumun_parmak_izi_kural_yazildi_sayilmaz(env):
    import hashlib
    import json

    vault, tmp = env
    handle_user_prompt(vault, _payload(tmp, MSG, session_id="s1"))
    old = {hashlib.sha256(b"A").hexdigest()[:12]: "0" * 16}
    correction_log._path(vault).with_name(correction_log.PRINT_NAME).write_text(json.dumps(old))
    handle_user_prompt(vault, _payload(tmp, MSG, session_id="s2"))
    assert correction_log.sessions_last_7_days(vault) == (2, 0)


def test_kurala_donusen_oturum_sayilir(env):
    vault, tmp = env
    handle_user_prompt(vault, _payload(tmp, MSG, session_id="s1"))
    assert correction_log.sessions_last_7_days(vault) == (1, 0)
    _rule(vault)
    assert correction_log.sessions_last_7_days(vault) == (1, 1)
    handle_user_prompt(vault, _payload(tmp, "hayır öyle değil, grafikleri bundan sonra mavi çiz", session_id="s2"))
    assert correction_log.sessions_last_7_days(vault) == (2, 1)
    assert MSG[:14].encode() not in correction_log._path(vault).read_bytes()


def test_otomatik_sikistirma_duzeltmeyi_kapatmaz(env):
    from brain_eleven.vault.compact import companion_compact

    vault, tmp = env
    handle_user_prompt(vault, _payload(tmp, MSG, session_id="s1"))
    cards = "".join(f"## 2026-01-0{n}\n- **Karar:** başka iş {n}\n{'x ' * 600}\n\n" for n in range(1, 8))
    (vault / "Companion/Last-Session.md").write_text(f"---\ntype: handoff\n---\n# Son\n\n{cards}", encoding="utf-8")
    companion_compact(vault)
    assert (vault / "Companion/Kararlar.md").exists()
    assert "kural yazılmadı" in _stop(vault, tmp, "s1")["reason"]
