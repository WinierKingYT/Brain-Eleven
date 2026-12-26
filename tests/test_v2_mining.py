from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
import time

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.install import SKILLS, render_skill
from brain_eleven.runtime.retrieval_eval import (
    check_retrieval_gate,
    run_retrieval_eval,
)
from brain_eleven.vault import (
    dispatch_hook,
    doctor,
    enqueue_mining_job,
    init_vault,
    list_questions,
    mine_apply,
    mine_prepare,
    mine_report,
    note_create,
    note_read,
    parse_transcript_jsonl,
    state_dir_for_vault,
    standard_init,
    write_learning,
)

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "mining"


def _setup_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state_dir = tmp_path / "state"
    vault = tmp_path / "vault"
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(state_dir))
    monkeypatch.delenv("BRAIN_ELEVEN_MODE", raising=False)
    init_vault(vault)
    return vault


def test_hooks_queue_mining_fast_skip_short_orchestra_and_remind_daily(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    t_file = FIXTURES_DIR / "claude_session.jsonl"

    # 1. Fail-open on bad payload
    assert dispatch_hook(vault, "claude", "SessionEnd", "not-a-dict") == {}  # type: ignore[arg-type]

    # 2. Short session (< 6 user turns) is not queued
    short_t = tmp_path / "short.jsonl"
    short_t.write_text(
        "\n".join(
            [
                '{"type": "user", "message": {"role": "user", "content": "Merhaba"}}',
                '{"type": "assistant", "message": {"role": "assistant", "content": "Selam"}}',
                '{"type": "user", "message": {"role": "user", "content": "Bitti"}}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    res_short = enqueue_mining_job(
        vault,
        {"session_id": "s-short", "transcript_path": str(short_t)},
        client="claude",
    )
    assert res_short["status"] == "SKIPPED"
    assert res_short["reason"] == "too_short"

    # 3. BRAIN_ELEVEN_MODE=orchestra is not queued
    monkeypatch.setenv("BRAIN_ELEVEN_MODE", "orchestra")
    res_orch = enqueue_mining_job(
        vault,
        {"session_id": "s-orch", "transcript_path": str(t_file)},
        client="claude",
    )
    assert res_orch["status"] == "SKIPPED"
    assert res_orch["reason"] == "orchestra_mode"
    monkeypatch.delenv("BRAIN_ELEVEN_MODE", raising=False)

    # 4. Normal SessionEnd hook queues within budget (<1s, well within 3s)
    t0 = time.perf_counter()
    dispatch_hook(
        vault,
        "claude",
        "SessionEnd",
        {"session_id": "s-long-1", "transcript_path": str(t_file), "cwd": str(tmp_path)},
    )
    elapsed = time.perf_counter() - t0
    assert elapsed < 3.0

    q_file = state_dir_for_vault(vault) / "mining" / "queue.jsonl"
    assert q_file.is_file()
    lines = [json.loads(x) for x in q_file.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(lines) == 1
    assert lines[0]["status"] == "pending"
    assert lines[0]["turn_count"] >= 6

    # 5. SessionStart adds reminder once per day while pending jobs exist
    out1 = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-next-1", "cwd": str(tmp_path)})
    ctx1 = (out1.get("hookSpecificOutput") or {}).get("additionalContext", "")
    assert "1 oturum madencilik bekliyor: `beyin-maden`" in ctx1

    out2 = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-next-2", "cwd": str(tmp_path)})
    ctx2 = (out2.get("hookSpecificOutput") or {}).get("additionalContext", "")
    assert "madencilik bekliyor" not in ctx2


def test_transcript_parsers_drop_tool_outputs_secrets_and_cap_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)

    c_parsed = parse_transcript_jsonl(FIXTURES_DIR / "claude_session.jsonl")
    assert c_parsed["user_turns"] == 6
    assert c_parsed["skipped_entries"] >= 1
    assert "pool_config.py" in c_parsed["changed_files"]
    assert any("database table is locked" in e for e in c_parsed["tool_errors"])
    assert "RAW_TOOL_OUTPUT_SHOULD_BE_DROPPED_FILE_BODY" not in c_parsed["extract_text"]
    assert "ghp_" not in c_parsed["extract_text"]
    assert "geçici ara mesaj" not in c_parsed["extract_text"]
    assert "busy_timeout 5000ms" in c_parsed["extract_text"]
    assert "INV-YYYY" in c_parsed["extract_text"]

    o_parsed = parse_transcript_jsonl(FIXTURES_DIR / "openai_session.jsonl")
    assert o_parsed["user_turns"] == 6
    assert o_parsed["skipped_entries"] >= 1
    assert "rate_limiter.py" in o_parsed["changed_files"]
    assert any("HTTP 429" in e for e in o_parsed["tool_errors"])
    assert "RAW_OPENAI_TOOL_OUTPUT_MUST_DROP" not in o_parsed["extract_text"]
    assert "RAW_FILE_SHOULD_NOT_APPEAR_OPENAI" not in o_parsed["extract_text"]
    assert "sk-proj-" not in o_parsed["extract_text"]
    assert "kayan pencere" in o_parsed["extract_text"]

    # Bounded token cap
    capped = parse_transcript_jsonl(FIXTURES_DIR / "claude_session.jsonl", token_cap=110)
    assert capped["used_tokens"] <= 110


def test_mine_apply_validation_client_guard_routing_and_daily_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)

    # Enroll Alpha normally, and ClientCo as a client project via CLI `--client-project`
    alpha_root = tmp_path / "Alpha"
    client_root = tmp_path / "ClientCo"
    alpha_root.mkdir()
    client_root.mkdir()
    assert main(["--vault", str(vault), "project", "add", str(alpha_root), "--label", "Alpha"]) == 0
    assert (
        main(
            [
                "--vault",
                str(vault),
                "project",
                "add",
                str(client_root),
                "--label",
                "ClientCo",
                "--client-project",
            ]
        )
        == 0
    )
    capsys.readouterr()

    # Pre-existing similar note so G15 merges Ek Kanıt instead of creating a second note
    existing = note_create(
        vault,
        "Bilgi/Kavramlar/SQLite-Busy-Timeout.md",
        "# SQLite WAL ve busy_timeout Havuz Ayarı\n\nSQLite eşzamanlı erişimde WAL kipi ve busy_timeout gerektirir.\n",
        frontmatter={
            "title": "SQLite WAL ve busy_timeout Havuz Ayarı",
            "type": "learning",
            "project": "Alpha",
            "scope": "project",
        },
        allow_similar=True,
    )

    # Queue + prepare Alpha job
    q_res = enqueue_mining_job(
        vault,
        {"session_id": "alpha-s1", "transcript_path": str(FIXTURES_DIR / "claude_session.jsonl")},
        project="Alpha",
        client="claude",
    )
    job_id = q_res["job"]["job_id"]
    prep = mine_prepare(vault, client="claude", pick_next=True)
    assert prep["status"] == "OK"
    assert prep["job"]["job_id"] == job_id

    bad_file = tmp_path / "bad.json"
    # Invalid schema (> 5 items)
    bad_file.write_text(
        json.dumps(
            [
                {
                    "kind": "lesson",
                    "title": f"L{i}",
                    "body": "B",
                    "project": "Alpha",
                    "evidence": "INV-YYYY",
                    "confidence": "high",
                }
                for i in range(6)
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        mine_apply(vault, job_id=job_id, file_path=bad_file)

    # Valid apply payload exercising:
    # 1) similar -> Ek Kanıt append
    # 2) novel decision -> created with maturity: learning, author, mined_from
    # 3) question -> G22 Açık-Sorular.md
    # 4) low confidence -> dropped
    # 5) fabricated evidence not in extract -> dropped
    items = [
        {
            "kind": "lesson",
            "title": "SQLite WAL ve busy_timeout Havuz Ayarı",
            "body": "Bağlantı havuzunda WAL kipi yanında busy_timeout 5000ms kullanılmalıdır.",
            "project": "Alpha",
            "evidence": "WAL kipi yanında busy_timeout 5000ms ayarlamak kilitleme hatasını önledi.",
            "confidence": "high",
        },
        {
            "kind": "decision",
            "title": "Fatura Önek Sıfırlama Kuralı",
            "body": "Fatura önekleri her mali yıl başında INV-YYYY biçimine sıfırlanır.",
            "project": "Alpha",
            "evidence": "Fatura önekleri her mali yıl başında INV-YYYY biçiminde sıfırlanır.",
            "confidence": "high",
        },
        {
            "kind": "question",
            "title": "Redis önbellek TTL süresi ne olsun?",
            "body": "Redis önbellek TTL süresi henüz netleşmedi?",
            "project": "Alpha",
            "evidence": "Redis önbellek TTL süresi sahip onayına açık soru olarak bırakıldı.",
            "confidence": "medium",
        },
        {
            "kind": "mistake",
            "title": "Düşük Güven Öğesi",
            "body": "Bu öğe low olduğu için atlanmalı.",
            "project": "Alpha",
            "evidence": "Tüm veritabanı havuzu testleri geçti.",
            "confidence": "low",
        },
        {
            "kind": "lesson",
            "title": "Uydurma Kanıt Öğesi",
            "body": "Bu öğenin kanıtı özette geçmiyor.",
            "project": "Alpha",
            "evidence": "özette_asla_geçmeyen_sahte_kanıt_12345",
            "confidence": "high",
        },
    ]
    good_file = tmp_path / "good.json"
    good_file.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")

    fixed_now = datetime(2026, 12, 4, 12, 0)
    applied = mine_apply(vault, job_id=job_id, file_path=good_file, client="claude", now=fixed_now)
    assert applied["status"] == "APPLIED"
    assert existing["path"] in applied["updated"]
    assert len(applied["created"]) == 1
    assert len(applied["questions"]) == 1
    drop_reasons = {d["reason"] for d in applied["dropped"]}
    assert drop_reasons == {"low_confidence", "evidence_not_in_extract"}

    # Similar note got Ek Kanıt appended rather than creating a second note
    updated_note = note_read(vault, existing["path"])
    assert "## Ek Kanıt (2026-12-04)" in updated_note["body"]

    # Novel note has mining metadata
    created_note = note_read(vault, applied["created"][0])
    assert created_note["frontmatter"]["maturity"] == "learning"
    assert created_note["frontmatter"]["author"] == "miner:claude"
    assert created_note["frontmatter"]["mined_from"] == q_res["job"]["session_hash"]

    # Question went into G22
    qs = list_questions(vault, project="Alpha", status="open")
    assert any("Redis önbellek TTL" in it["question"] for it in qs["items"])

    # ONE G16 daily line written per job
    daily = note_read(vault, "Günlük/2026-12-04.md")
    maden_lines = [ln for ln in daily["body"].splitlines() if "maden:" in ln]
    assert len(maden_lines) == 1
    assert "1 not, 1 güncelleme, 1 soru" in maden_lines[0]

    # Client project refuses free: clients at prepare time (before any extract or cache)
    c_job = enqueue_mining_job(
        vault,
        {"session_id": "client-s1", "transcript_path": str(FIXTURES_DIR / "openai_session.jsonl")},
        project="ClientCo",
        client="claude",
    )
    cid = c_job["job"]["job_id"]
    cache_file = state_dir_for_vault(vault) / "mining" / "extracts" / f"{cid}.json"
    with pytest.raises(PermissionError):
        mine_prepare(vault, client="free:deepseek-r1", job_id=cid)
    assert not cache_file.exists()
    q_entries = [
        json.loads(x)
        for x in (state_dir_for_vault(vault) / "mining" / "queue.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]
    assert next(j for j in q_entries if j["job_id"] == cid)["status"] == "pending"

    # Normal client prepares extract & records prepared_by_client
    c_prep = mine_prepare(vault, client="claude", job_id=cid)
    assert c_prep["status"] == "OK"
    assert "kayan pencere" in c_prep["extract"]
    assert json.loads(cache_file.read_text(encoding="utf-8"))["prepared_by_client"] == "claude"

    c_file = tmp_path / "client.json"
    c_file.write_text(
        json.dumps(
            [
                {
                    "kind": "lesson",
                    "title": "Kayan Pencere Hız Limiti",
                    "body": "Kayan pencere algoritması patlamaları engelledi.",
                    "project": "ClientCo",
                    "evidence": "Sabit pencere yerine kayan pencere algoritması patlamaları engelledi.",
                    "confidence": "high",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    # Apply mismatch (prepared by claude, applied by free:x or codex) -> refused, stays pending
    for bad_client in ("free:deepseek-r1", "codex"):
        with pytest.raises(PermissionError):
            mine_apply(vault, job_id=cid, file_path=c_file, client=bad_client)
    q_after = [
        json.loads(x)
        for x in (state_dir_for_vault(vault) / "mining" / "queue.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]
    assert next(j for j in q_after if j["job_id"] == cid)["status"] == "pending"

    # Non-client project + free: client is allowed cleanly
    free_job = enqueue_mining_job(
        vault,
        {"session_id": "alpha-free-s1", "transcript_path": str(FIXTURES_DIR / "openai_session.jsonl")},
        project="Alpha",
        client="free:gemini",
    )
    fid = free_job["job"]["job_id"]
    free_prep = mine_prepare(vault, client="free:gemini", job_id=fid)
    assert "kayan pencere" in free_prep["extract"]
    free_file = tmp_path / "alpha_free.json"
    free_file.write_text(
        json.dumps(
            [
                {
                    "kind": "lesson",
                    "title": "Alpha Kayan Pencere Kuralı",
                    "body": "Sabit pencere yerine kayan pencere algoritması patlamaları engelledi.",
                    "project": "Alpha",
                    "evidence": "Sabit pencere yerine kayan pencere algoritması patlamaları engelledi.",
                    "confidence": "high",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    free_app = mine_apply(vault, job_id=fid, file_path=free_file, client="free:gemini")
    assert free_app["status"] == "APPLIED"

    # CLI `mine prepare` requires `--client`
    with pytest.raises(SystemExit) as exc_info:
        main(["--vault", str(vault), "mine", "prepare", "--next"])
    assert exc_info.value.code == 2


def test_mine_report_doctor_stale_notes_skill_and_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    old_date = (datetime.now() - timedelta(days=75)).strftime("%Y-%m-%dT%H:%M:%S")
    recent_date = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

    # Old unlinked uncompiled mined note -> MUST appear in doctor stale_mined_notes
    note_create(
        vault,
        "Bilgi/Kavramlar/Eski-Maden.md",
        "# Eski Maden\n\nGeri bağlantısı ve derlemesi yok.\n",
        frontmatter={
            "title": "Eski Maden",
            "type": "learning",
            "author": "miner:claude",
            "mined_from": "deadbeef12345678",
            "updated_at": old_date,
        },
        allow_similar=True,
    )
    # Old mined note WITH a backlink -> MUST NOT appear as stale
    note_create(
        vault,
        "Bilgi/Kavramlar/Onbellek-TTL-Maden.md",
        "# Önbellek TTL Maden\n\nRedis anahtar süresi 120 saniye seçildi.\n",
        frontmatter={
            "title": "Önbellek TTL Maden",
            "type": "learning",
            "author": "miner:claude",
            "mined_from": "cafe123456789012",
            "updated_at": old_date,
        },
        allow_similar=True,
    )
    note_create(
        vault,
        "Bilgi/Baglayan-Not.md",
        "Bakınız [[Bilgi/Kavramlar/Onbellek-TTL-Maden]].\n",
        frontmatter={"title": "Bağlayan Not", "type": "knowledge", "updated_at": recent_date},
        allow_similar=True,
    )
    # Old mined note ALREADY compiled -> MUST NOT appear as stale
    note_create(
        vault,
        "Bilgi/Kavramlar/Derlenmis-Maden.md",
        "# Derlenmiş Maden\n\nBu ders zaten kontrol listesine girdi.\n",
        frontmatter={
            "title": "Derlenmiş Maden",
            "type": "learning",
            "author": "miner:codex",
            "mined_from": "babe123456789012",
            "compiled_into": "[[Bilgi/Derlemeler/resilience]]",
            "updated_at": old_date,
        },
        allow_similar=True,
    )

    rep = mine_report(vault, last=10)
    assert rep["count"] == 3
    by_path = {n["rel_path"]: n for n in rep["notes"]}
    assert by_path["Bilgi/Kavramlar/Onbellek-TTL-Maden.md"]["backlinks_count"] == 1
    assert by_path["Bilgi/Kavramlar/Eski-Maden.md"]["backlinks_count"] == 0

    diag = doctor(vault, home=tmp_path)
    assert diag["quality"]["stale_mined_notes_count"] == 1
    assert diag["quality"]["stale_mined_notes"][0]["rel_path"] == "Bilgi/Kavramlar/Eski-Maden.md"
    assert any("mine report" in adv for adv in diag["advice"])

    # Skill & contract
    assert "beyin-maden" in SKILLS
    rendered = render_skill("beyin-maden", vault)
    assert str(vault.resolve()) in rendered
    assert "mine prepare" in rendered

    capsys.readouterr()
    assert main(["--vault", str(vault), "contract", "--json"]) == 0
    cmds = {c["name"]: c for c in json.loads(capsys.readouterr().out)["commands"]}
    assert "mine" in cmds


def test_g24_retrieval_gate_after_mining_notes_added(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "eval_state"))
    repo_root = Path(__file__).resolve().parents[1]
    copy_vault = tmp_path / "fixture_copy"
    shutil.copytree(repo_root / "evals" / "retrieval" / "fixture_vault", copy_vault)

    # Mine real extracted notes into the fixture copy and confirm G18 gate still passes cleanly
    q_res = enqueue_mining_job(
        copy_vault,
        {"session_id": "fix-eval-s1", "transcript_path": str(FIXTURES_DIR / "openai_session.jsonl")},
        project="ai-tv",
        client="codex",
    )
    job_id = q_res["job"]["job_id"]
    mine_prepare(copy_vault, client="codex", job_id=job_id)
    out_file = tmp_path / "mined.json"
    out_file.write_text(
        json.dumps(
            [
                {
                    "kind": "lesson",
                    "title": "Maden Kayan Pencere Hız Sınırı",
                    "body": "Sabit pencere yerine kayan pencere algoritması patlamaları engelledi.",
                    "project": "ai-tv",
                    "evidence": "Sabit pencere yerine kayan pencere algoritması patlamaları engelledi.",
                    "confidence": "high",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    mine_apply(copy_vault, job_id=job_id, file_path=out_file, client="codex")

    report = run_retrieval_eval(vault=copy_vault, case_set="fixture")
    failures = check_retrieval_gate(report)
    assert failures == [], f"Retrieval gate failed after mining: {failures}"


def test_a_long_first_message_does_not_hide_the_session(tmp_path: Path) -> None:
    def line(role: str, text: str) -> str:
        return json.dumps({"type": role, "message": {"role": role, "content": text}}, ensure_ascii=False)

    log = "günlük satırı 42 " * 3000
    lines = [line("user", log), line("assistant", "Baktım")]
    for i in range(8):
        lines += [line("user", f"Karar {i}: menü mavi kalsın"), line("assistant", "tamam")]
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(lines), encoding="utf-8")
    out = parse_transcript_jsonl(path)
    assert "[Kullanıcı 1] günlük satırı" in out["extract_text"]
    assert "[Asistan 1] Baktım" in out["extract_text"]
    assert "Karar 7: menü mavi kalsın" in out["extract_text"]
    assert out["used_tokens"] <= out["token_cap"]


def test_a_shared_lesson_reaches_another_project_and_names_its_origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    roots = {}
    for label, extra in (("Alfa", []), ("Beta", []), ("Musteri", ["--client-project"])):
        roots[label] = tmp_path / label
        roots[label].mkdir()
        assert main(["--vault", str(vault), "project", "add", str(roots[label]), "--label", label, *extra]) == 0

    def mine(project: str, items: list[dict]) -> dict:
        transcript = tmp_path / f"{project}.jsonl"
        rows = [{"type": "user", "message": {"role": "user", "content": f"{project} şema görevleri paralel yürümesin {i}"}} for i in range(6)]
        transcript.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        enqueue_mining_job(vault, {"session_id": project + items[0]["body"], "transcript_path": str(transcript)}, project=project, client="claude")
        job_id = mine_prepare(vault, client="claude", pick_next=True)["job"]["job_id"]
        out = tmp_path / f"{project}.json"
        out.write_text(json.dumps(items), encoding="utf-8")
        return mine_apply(vault, job_id=job_id, file_path=out, client="claude")

    base = {"kind": "lesson", "confidence": "high", "evidence": "şema görevleri paralel yürümesin 1"}
    schema = {**base, "title": "Veritabanı şemasını değiştiren görevler paralel yürümez", "body": "Şemayı değiştiren iki görev sırayla yapılır."}
    port = {**base, "title": "Panel kapısı sabit kalsın", "body": "Panel 4310 kapısında açılır."}
    created = mine("Alfa", [{**schema, "scope": "shared"}, port])["created"]
    assert [note_read(vault, p)["frontmatter"]["scope"] for p in created] == ["shared", "project"]

    def ask(root: str, prompt: str) -> str:
        out = dispatch_hook(vault, "claude", "UserPromptSubmit", {"session_id": root + prompt, "cwd": str(roots[root]), "prompt": prompt})
        return (out.get("hookSpecificOutput") or {}).get("additionalContext", "")

    question = "veritabanı şemasını değiştiren iki görev paralel yürür mü?"
    answer = ask("Beta", question)
    assert "· başka projeden" in answer and "Alfa" not in answer
    assert "yürümez" in ask("Alfa", question) and "başka projeden" not in ask("Alfa", question + " peki")
    assert "4310" not in ask("Beta", "panel kapısı sabit mi, hangi kapıda açılır?")

    client = mine("Musteri", [{**base, "scope": "shared", "title": "Ödeme ekranı yavaş ağda donar", "body": "Zaman aşımı eklenir."}])
    assert note_read(vault, client["created"][0])["frontmatter"]["scope"] == "project"
    before = note_read(vault, created[0])["sha256"]
    again = mine("Musteri", [{**schema, "body": "Şemayı değiştiren iki görev sırayla yapılır, müşteri böyle istedi."}])
    assert again["updated"] == [] and note_read(vault, again["created"][0])["frontmatter"]["scope"] == "project"
    assert note_read(vault, created[0])["sha256"] == before

    # `learn` keeps a client's lesson too, and its technique does not reach a shared card
    learned = write_learning(vault, "Zımpara ince olmalı", "Kaplama öncesi ince zımpara.", project="Musteri")
    assert note_read(vault, learned["path"])["frontmatter"]["scope"] == "project"
    slug = standard_init(vault, "Kaplama")["slug"]
    tech = mine("Musteri", [{**base, "kind": "technique", "standard": slug, "title": "Astar iki kat", "body": "Astar iki kat sürülür."}])
    assert tech["candidates"] == [] and note_read(vault, tech["created"][0])["frontmatter"]["scope"] == "project"

    # a kept lesson does not join another project's shared note, a shared one is not hidden in a kept note
    kept = mine("Beta", [{**schema, "body": "Şemayı değiştiren iki görev sırayla yapılır, Beta düzeni."}])
    assert kept["updated"] == [] and note_read(vault, created[0])["sha256"] == before
    port_all = mine("Alfa", [{**port, "body": "Panel 4310 kapısında açılır, her projede.", "scope": "shared"}])
    assert port_all["updated"] == [] and note_read(vault, port_all["created"][0])["frontmatter"]["scope"] == "shared"
    more = mine("Alfa", [{**port, "body": "Panel yine 4310 kapısında açılır."}])
    assert more["updated"] == [created[1]]

    # an old project note without a scope is kept too: a shared lesson of the same title does not open it
    note_create(vault, "Bilgi/Kavramlar/tugla-islatilir.md", "# Tuğla ıslatılır\n\nAlfa'ya özel eski içerik.\n",
                frontmatter={"title": "Tuğla ıslatılır", "type": "learning", "project": "Alfa"}, allow_similar=True)
    brick = mine("Alfa", [{**base, "scope": "shared", "title": "Tuğla ıslatılır", "body": "Örmeden önce tuğla ıslatılır."}])
    assert brick["updated"] == [] and brick["created"] != ["Bilgi/Kavramlar/tugla-islatilir.md"]
    assert "scope" not in note_read(vault, "Bilgi/Kavramlar/tugla-islatilir.md")["frontmatter"]

    with pytest.raises(ValueError, match="shared"):
        mine("Beta", [{**schema, "kind": "decision", "scope": "shared"}])
