"""Tests for Stage 4: Brain-Eleven v2 hooks, budgets, dedup, fail-open, and latency."""

from __future__ import annotations

import io
import json
from pathlib import Path
import statistics
import subprocess
import sys
import time

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime import launcher
from brain_eleven.vault import (
    MAX_PROMPT_CHARS,
    MAX_SESSION_START_CHARS,
    MAX_SKILL_CHARS,
    MAX_SUBAGENT_CHARS,
    dispatch_hook,
    init_vault,
    note_create,
    note_edit,
    note_read,
    state_dir_for_vault,
    sync_vault,
    task_create,
    write_receipt,
)


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))


def _make_git_project(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(path), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Tester"], check=True)
    (path / "app.py").write_text("print('hi')\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "app.py"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-q", "-m", "init"], check=True)
    return path


def test_session_start_ordering_budget_and_privacy(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    proj_dir = _make_git_project(tmp_path / "ProjeAlpha")
    assert main(["--vault", str(vault), "project", "add", str(proj_dir), "--label", "ProjeAlpha"]) == 0

    note_create(
        vault,
        "Companion/karne-opus.md",
        "Model karnesi: Yama sonrası her zaman test çalıştır.",
        frontmatter={"title": "Model karnesi - Opus", "type": "model_card"},
    )
    core = note_read(vault, "Companion/Core.md")
    note_edit(vault, "Companion/Core.md", expected_hash=core["sha256"], append="Sahip: Eleven. Kısa ve net yanıt.")
    rules = note_read(vault, "Companion/Kurallar.md")
    note_edit(vault, "Companion/Kurallar.md", expected_hash=rules["sha256"], append="- **kural:** Test yaz **neden:** Güven")
    note_create(vault, "Projeler/ProjeAlpha/Kurallar.md", "# Alpha Kuralları\n\n- **kural:** DB migration geri alınabilir olmalı.")
    note_create(vault, "Projeler/ProjeAlpha/ProjeAlpha.md", "# ProjeAlpha\n\nÖdeme modülü.")
    note_create(vault, "Projeler/ProjeAlpha/gizli.md", "GIZLI_SATIR_LEAK_ETME", frontmatter={"visibility": "private"})
    note_create(vault, "Projeler/ProjeAlpha/red.md", "REDDEDILEN_SATIR_LEAK_ETME", frontmatter={"validity": "rejected"})

    ls = note_read(vault, "Projeler/ProjeAlpha/Last-Session.md")
    note_edit(vault, "Projeler/ProjeAlpha/Last-Session.md", expected_hash=ls["sha256"], append="## 2026-12-02\nÖdeme kilidi düzeltildi.")
    th = note_read(vault, "Projeler/ProjeAlpha/Threads.md")
    note_edit(vault, "Projeler/ProjeAlpha/Threads.md", expected_hash=th["sha256"], append="- Webhook retry bekliyor.")
    task_create(vault, "Webhook retry ekle", project="ProjeAlpha")
    write_receipt(vault, "Alpha kurulumu bitti.", project="ProjeAlpha", next_step="Retry yaz")

    out = launcher.hook(vault, "claude", "SessionStart", {"session_id": "s1", "cwd": str(proj_dir)})
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert len(ctx) <= MAX_SESSION_START_CHARS
    assert "MODEL KARNESİ" in ctx
    assert "Sahip: Eleven" in ctx
    assert "Alpha Kuralları" in ctx
    assert "Ödeme kilidi düzeltildi." in ctx
    assert "Webhook retry bekliyor." in ctx
    assert "Webhook retry ekle" in ctx
    assert "Alpha kurulumu bitti." in ctx
    assert "GIZLI_SATIR_LEAK_ETME" not in ctx
    assert "REDDEDILEN_SATIR_LEAK_ETME" not in ctx

    # Budget cap test with oversized notes
    big_core = note_read(vault, "Companion/Core.md")
    note_edit(vault, "Companion/Core.md", expected_hash=big_core["sha256"], append=("uzun satir " * 400))
    big_ls = note_read(vault, "Projeler/ProjeAlpha/Last-Session.md")
    note_edit(vault, "Projeler/ProjeAlpha/Last-Session.md", expected_hash=big_ls["sha256"], append=("devir " * 600))
    out2 = launcher.hook(vault, "claude", "SessionStart", {"session_id": "s2", "cwd": str(proj_dir)})
    assert len(out2["hookSpecificOutput"]["additionalContext"]) <= MAX_SESSION_START_CHARS

    # Ensure no .brain-eleven or .claude created inside vault
    assert not (vault / ".brain-eleven").exists()
    assert not (vault / ".claude").exists()


def test_user_prompt_cross_project_dedup_and_reinject_on_change(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    proj_b = _make_git_project(tmp_path / "ProjeBeta")
    main(["--vault", str(vault), "project", "add", str(proj_b), "--label", "ProjeBeta"])

    note_create(
        vault,
        "Bilgi/Kavramlar/kuyruk-deseni.md",
        "# Kuyruk Deseni\n\nDead-letter kuyrukta zehirli mesajlar ayrı tutulur.\n",
        frontmatter={"title": "Kuyruk Deseni", "tags": ["mimari"]},
    )

    launcher.hook(vault, "claude", "SessionStart", {"session_id": "s-dedup", "cwd": str(proj_b)})

    p1 = launcher.hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-dedup", "cwd": str(proj_b), "prompt": "zehirli mesaj kuyrukta nasıl tutulur?"},
    )
    ctx1 = p1["hookSpecificOutput"]["additionalContext"]
    assert len(ctx1) <= MAX_PROMPT_CHARS
    assert "Dead-letter kuyrukta zehirli mesajlar" in ctx1

    # Second prompt in same session must NOT repeat the unchanged note
    p2 = launcher.hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-dedup", "cwd": str(proj_b), "prompt": "zehirli mesaj kuyrukta nasıl tutulur?"},
    )
    assert p2 == {}

    # Editing the note changes its sha256 -> CAN be injected again!
    cur = note_read(vault, "Bilgi/Kavramlar/kuyruk-deseni.md")
    note_edit(
        vault,
        "Bilgi/Kavramlar/kuyruk-deseni.md",
        expected_hash=cur["sha256"],
        append="Güncel ek: max 3 deneme sonrası taşı.",
    )
    p3 = launcher.hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-dedup", "cwd": str(proj_b), "prompt": "zehirli mesaj kuyrukta nasıl tutulur?"},
    )
    assert "max 3 deneme sonrası taşı" in p3["hookSpecificOutput"]["additionalContext"]


def test_precompact_fallback_and_stop_one_time_reminder(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    proj = _make_git_project(tmp_path / "ProjeGamma")
    main(["--vault", str(vault), "project", "add", str(proj), "--label", "ProjeGamma"])

    # PreCompact saves fallback card (scrubbing secrets) and emits reminder
    pc = dispatch_hook(
        vault,
        "claude",
        "PreCompact",
        {
            "session_id": "s-comp",
            "cwd": str(proj),
            "compact_summary": "Ödeme servisi refactor edildi.\nsecret=sk_live_1234567890abcdef1234",
            "last_prompt": "Testleri koş",
        },
    )
    assert "Last-Session.md" in pc["stdout"]

    # Next SessionStart uses fallback card when Last-Session.md wasn't updated by agent
    ss1 = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-after1", "cwd": str(proj)})
    ctx1 = ss1["hookSpecificOutput"]["additionalContext"]
    assert "Otomatik Yedek Kart" in ctx1
    assert "Ödeme servisi refactor edildi." in ctx1
    assert "sk_live_" not in ctx1

    # Once agent updates Projeler/<proj>/Last-Session.md later, fallback card is superseded and hidden
    time.sleep(0.03)
    ls = note_read(vault, "Projeler/ProjeGamma/Last-Session.md")
    note_edit(
        vault,
        "Projeler/ProjeGamma/Last-Session.md",
        expected_hash=ls["sha256"],
        append="## 2026-12-02\nAjanın kendi temiz devir kartı.",
    )
    ss2 = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-after2", "cwd": str(proj)})
    ctx2 = ss2["hookSpecificOutput"]["additionalContext"]
    assert "Ajanın kendi temiz devir kartı." in ctx2
    assert "Otomatik Yedek Kart" not in ctx2

    # Stop reminder: dirty git + no receipt -> fires once, then stays silent
    dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-stop", "cwd": str(proj)})
    (proj / "app.py").write_text("print('changed')\n", encoding="utf-8")
    stop1 = dispatch_hook(vault, "claude", "Stop", {"session_id": "s-stop", "cwd": str(proj)})
    assert "receipt" in stop1["systemMessage"]
    stop2 = dispatch_hook(vault, "claude", "SessionEnd", {"session_id": "s-stop", "cwd": str(proj)})
    assert stop2 == {}

    # If a receipt IS written in a session, Stop stays silent
    dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-ok", "cwd": str(proj)})
    write_receipt(vault, "App değişimi tamam.", project="ProjeGamma")
    stop_ok = dispatch_hook(vault, "claude", "Stop", {"session_id": "s-ok", "cwd": str(proj)})
    assert stop_ok == {}


def test_subagent_skill_hooks_fail_open_and_launcher_cli(tmp_path, monkeypatch, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)
    proj = _make_git_project(tmp_path / "ProjeSub")
    main(["--vault", str(vault), "project", "add", str(proj), "--label", "ProjeSub"])
    note_create(vault, "Projeler/ProjeSub/Kurallar.md", "# Kurallar\n\n- Kısa yanıt ver.")
    note_create(
        vault,
        "Bilgi/Kavramlar/skill-beyin.md",
        "Skill kuralı: Her zaman hash ile düzenle.",
        frontmatter={"title": "Skill - beyin", "topic": "Skill - beyin"},
    )

    sub = dispatch_hook(vault, "claude", "SubagentStart", {"session_id": "s1", "agent_id": "a1", "cwd": str(proj)})
    assert len(sub["hookSpecificOutput"]["additionalContext"]) <= MAX_SUBAGENT_CHARS
    assert "Kısa yanıt ver." in sub["hookSpecificOutput"]["additionalContext"]

    sk1 = dispatch_hook(
        vault,
        "claude",
        "PostToolUse",
        {"session_id": "s1", "tool_name": "Skill", "tool_input": {"skill": "beyin"}},
    )
    assert len(sk1["hookSpecificOutput"]["additionalContext"]) <= MAX_SKILL_CHARS
    assert "Her zaman hash ile düzenle." in sk1["hookSpecificOutput"]["additionalContext"]

    sk2 = dispatch_hook(
        vault,
        "claude",
        "UserPromptExpansion",
        {"session_id": "s1", "expansion_type": "slash_command", "command_name": "beyin"},
    )
    assert "Her zaman hash ile düzenle." in sk2["hookSpecificOutput"]["additionalContext"]

    # Fail-open test: bad payload / broken vault returns {} and never raises
    assert dispatch_hook(vault, "claude", "SessionStart", "not-a-dict") == {}  # type: ignore[arg-type]
    last_hook = json.loads((state_dir_for_vault(vault) / "last-hook.json").read_text(encoding="utf-8"))
    assert last_hook["status"] == "ERROR"

    # launcher.main stdin test on v2 vault
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", type("FakeStdin", (), {"buffer": io.BytesIO(json.dumps({"session_id": "s-cli", "cwd": str(proj)}).encode())})())
    assert launcher.main(["--vault", str(vault), "--client", "claude", "--event", "PreCompact"]) == 0
    # Claude hands plain stdout to its summarizer and drops systemMessage; Codex parses JSON.
    plain = capsys.readouterr().out
    assert plain.startswith("Brain-Eleven (PreCompact)") and "kullanıcının geçerli son isteği" in plain
    monkeypatch.setattr(sys, "stdin", type("FakeStdin", (), {"buffer": io.BytesIO(json.dumps({"session_id": "s-cli", "cwd": str(proj)}).encode())})())
    assert launcher.main(["--vault", str(vault), "--client", "codex", "--event", "PreCompact"]) == 0
    assert "PreCompact" in json.loads(capsys.readouterr().out)["systemMessage"]


def test_hook_latency_benchmark_on_100_notes(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    proj = _make_git_project(tmp_path / "BenchProj")
    main(["--vault", str(vault), "project", "add", str(proj), "--label", "BenchProj"])

    for i in range(100):
        (vault / "Bilgi" / "Kavramlar" / f"not-{i:03d}.md").write_text(
            f"# Kavram {i}\n\nPerformans ve SQLite indeksleme notu {i} anahtar_{i % 10}.\n",
            encoding="utf-8",
        )
    sync_vault(vault)

    timings: dict[str, list[float]] = {ev: [] for ev in ("SessionStart", "UserPromptSubmit", "PreCompact", "Stop", "SubagentStart")}
    for i in range(7):
        t0 = time.perf_counter()
        dispatch_hook(vault, "claude", "SessionStart", {"session_id": f"b-{i}", "cwd": str(proj)})
        timings["SessionStart"].append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        dispatch_hook(vault, "claude", "UserPromptSubmit", {"session_id": f"b-{i}", "cwd": str(proj), "prompt": f"SQLite indeksleme anahtar_{i}"})
        timings["UserPromptSubmit"].append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        dispatch_hook(vault, "claude", "PreCompact", {"session_id": f"b-{i}", "cwd": str(proj), "compact_summary": "ozet"})
        timings["PreCompact"].append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        dispatch_hook(vault, "claude", "Stop", {"session_id": f"b-{i}", "cwd": str(proj)})
        timings["Stop"].append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        dispatch_hook(vault, "claude", "SubagentStart", {"session_id": f"b-{i}", "agent_id": f"a-{i}", "cwd": str(proj)})
        timings["SubagentStart"].append((time.perf_counter() - t0) * 1000)

    summary = {
        ev: {"median_ms": round(statistics.median(vals), 2), "max_ms": round(max(vals), 2)}
        for ev, vals in timings.items()
    }
    print("HOOK_LATENCY_MS:", json.dumps(summary))
    # Sanity bound: all hooks finish well under 500ms per invocation on 100 notes
    for ev, stats in summary.items():
        assert stats["median_ms"] < 500.0, f"{ev} too slow: {stats}"


def test_stage4_counterexample_fixes(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    proj_a = _make_git_project(tmp_path / "ProjeA")
    proj_b = _make_git_project(tmp_path / "ProjeB")
    unreg = tmp_path / "UnregisteredDir"
    unreg.mkdir()
    main(["--vault", str(vault), "project", "add", str(proj_a), "--label", "ProjeA"])
    main(["--vault", str(vault), "project", "add", str(proj_b), "--label", "ProjeB"])

    # CE-10: Invalid --label with traversal rejected
    assert main(["--vault", str(vault), "project", "add", str(unreg), "--label", "../Companion"]) == 2

    # CE-01: Receipt in ProjeB must NOT suppress Stop reminder in ProjeA
    dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-ce01", "cwd": str(proj_a)})
    (proj_a / "app.py").write_text("dirty\n", encoding="utf-8")
    write_receipt(vault, "ProjeB bitirdi.", project="ProjeB")
    stop_a = dispatch_hook(vault, "claude", "Stop", {"session_id": "s-ce01", "cwd": str(proj_a)})
    assert "receipt" in stop_a["systemMessage"]

    # CE-02 & CE-03: Unregistered cwd hides project-scoped cards/receipts; private task & secret next scrubbed
    note_create(
        vault,
        "Companion/karne-a.md",
        "ALPHA_ONLY_CARD",
        frontmatter={"title": "Model karnesi - A", "type": "model_card", "project": "ProjeA"},
    )
    note_create(
        vault,
        "Görevler/TSK-20261202-priv11-priv.md",
        "# Private\n",
        frontmatter={
            "id": "TSK-20261202-priv11",
            "title": "PRIVATE_TASK_SHOULD_HIDE",
            "type": "task",
            "status": "open",
            "project": "ProjeA",
            "visibility": "private",
        },
    )
    # Simulate human editing Obsidian directly with secrets in metadata
    (vault / "Sonuçlar" / "2026-12-02-projea-deadbeef11.md").write_text(
        "---\nid: deadbeef11\ntype: receipt\nproject: ProjeA\n"
        "created_at: 2026-12-02T12:00:00+00:00\nnext: use sk_live_1234567890abcdef1234\n---\n"
        "# Receipt\n\nTamamlandı.\n",
        encoding="utf-8",
    )
    (vault / "Bilgi" / "Kavramlar" / "title-secret.md").write_text(
        "---\ntitle: Key sk-proj-1234567890abcdefghij\n---\n# Başlık\n\nuniq_title_secret_query.\n",
        encoding="utf-8",
    )

    ss_unreg = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-unreg", "cwd": str(unreg)})
    ctx_unreg = (ss_unreg.get("hookSpecificOutput") or {}).get("additionalContext", "")
    assert "ALPHA_ONLY_CARD" not in ctx_unreg

    ss_a = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-ce03", "cwd": str(proj_a)})
    ctx_a = ss_a["hookSpecificOutput"]["additionalContext"]
    assert "PRIVATE_TASK_SHOULD_HIDE" not in ctx_a
    assert "sk_live_1234567890abcdef1234" not in ctx_a

    up_secret = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-ce03", "cwd": str(proj_a), "prompt": "uniq_title_secret_query"},
    )
    assert "sk-proj-" not in up_secret["hookSpecificOutput"]["additionalContext"]

    # CE-04: Zero-sleep same-tick Last-Session.md update supersedes PreCompact fallback card
    dispatch_hook(vault, "claude", "PreCompact", {"session_id": "s-tick", "cwd": str(proj_b), "compact_summary": "Eski yedek"})
    ls = note_read(vault, "Projeler/ProjeB/Last-Session.md")
    note_edit(vault, "Projeler/ProjeB/Last-Session.md", expected_hash=ls["sha256"], append="## Yeni\nHemen güncellendi.")
    ss_b = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-tick2", "cwd": str(proj_b)})
    assert "Otomatik Yedek Kart" not in ss_b["hookSpecificOutput"]["additionalContext"]

    # CE-08: "/" prompt doesn't crash and "plugin:skill" matches Skill - beyin
    assert dispatch_hook(vault, "claude", "UserPromptExpansion", {"session_id": "s1", "prompt": "/"}) == {}
    note_create(
        vault,
        "Bilgi/Kavramlar/skill-beyin-ce08.md",
        "Skill kuralı: Kısa yaz.",
        frontmatter={"title": "Skill - beyin", "topic": "Skill - beyin"},
    )
    sk = dispatch_hook(
        vault,
        "claude",
        "PostToolUse",
        {"session_id": "s1", "tool_name": "Skill", "tool_input": {"skill": "brain-eleven:beyin"}},
    )
    assert "Skill kuralı: Kısa yaz." in sk["hookSpecificOutput"]["additionalContext"]

    # CE-09: Corrupt index.sqlite does not break SessionStart
    db_path = state_dir_for_vault(vault) / "index.sqlite"
    db_path.write_bytes(b"corrupted sqlite header")
    ss_corrupt = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-corrupt", "cwd": str(proj_b)})
    assert "Hemen güncellendi." in ss_corrupt["hookSpecificOutput"]["additionalContext"]


def test_g1_six_cards_keeps_newest_and_auto_compacts_verbatim(tmp_path):
    vault = tmp_path / "kasa"
    assert main(["init-vault", str(vault)]) == 0
    proj_a = _make_git_project(tmp_path / "ProjeA")
    proj_b = _make_git_project(tmp_path / "ProjeB")
    assert main(["--vault", str(vault), "project", "add", str(proj_a), "--label", "ProjeA"]) == 0
    assert main(["--vault", str(vault), "project", "add", str(proj_b), "--label", "ProjeB"]) == 0

    exact_card_1 = "## 2026-10-01 · ProjeA\nEXACT_CARD_1_TEXT\nSatır iki.\n" + ("detay " * 110)
    proj_a_cards = [
        exact_card_1,
        "## 2026-10-15 · ProjeA\nİkinci eski kart.\n" + ("uzunluk " * 110),
        "## 2026-11-01 · ProjeA\nÜçüncü eski kart.\n" + ("notlar " * 110),
        "## 2026-11-15 · ProjeA\nDördüncü kart.\n" + ("kayit " * 110),
        "## 2026-12-01 · ProjeA\nBeşinci kart.\n" + ("sonuc " * 80),
        "## 2026-12-03 · ProjeA\nCARD_6_PROJE_A En güncel devir kartı burada.",
    ]
    ls_a = note_read(vault, "Projeler/ProjeA/Last-Session.md")
    note_edit(vault, "Projeler/ProjeA/Last-Session.md", expected_hash=ls_a["sha256"], append="\n\n".join(proj_a_cards))

    proj_a_threads = [
        "## 2026-10-01 · Eski konu 1\n" + ("takip " * 140),
        "## 2026-10-15 · Eski konu 2\n" + ("takip " * 140),
        "## 2026-11-01 · Eski konu 3\n" + ("takip " * 140),
        "## 2026-12-01 · Konu 4\n" + ("takip " * 60),
        "## 2026-12-03 · Konu 5\nTHREAD_5_PROJE_A Güncel açık konu.",
    ]
    th_a = note_read(vault, "Projeler/ProjeA/Threads.md")
    note_edit(vault, "Projeler/ProjeA/Threads.md", expected_hash=th_a["sha256"], append="\n\n".join(proj_a_threads))

    exact_global_1 = "## 2026-10-02 · Genel\nEXACT_GLOBAL_1_TEXT\n" + ("global " * 120)
    global_cards = [
        exact_global_1,
        "## 2026-10-18 · Genel\nGlobal iki.\n" + ("genel " * 120),
        "## 2026-11-03 · Genel\nGlobal üç.\n" + ("genel " * 120),
        "## 2026-11-20 · Genel\nGlobal dört.\n" + ("genel " * 120),
        "## 2026-12-01 · Genel\nGlobal beş.\n" + ("genel " * 80),
        "## 2026-12-03 · Genel\nCARD_6_GLOBAL Genel son devir kartı.",
    ]
    ls_g = note_read(vault, "Companion/Last-Session.md")
    note_edit(vault, "Companion/Last-Session.md", expected_hash=ls_g["sha256"], append="\n\n".join(global_cards))

    th_g = note_read(vault, "Companion/Threads.md")
    note_edit(
        vault,
        "Companion/Threads.md",
        expected_hash=th_g["sha256"],
        append="## 2026-12-03 · Ortak\nGLOBAL_THREAD_ITEM Ortak takip.",
    )

    ss_a = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-g1-a", "cwd": str(proj_a)})
    ctx_a = ss_a["hookSpecificOutput"]["additionalContext"]
    assert len(ctx_a) <= MAX_SESSION_START_CHARS
    assert "CARD_6_PROJE_A" in ctx_a
    assert "THREAD_5_PROJE_A" in ctx_a
    assert "GLOBAL_THREAD_ITEM" in ctx_a
    assert "CARD_6_GLOBAL" not in ctx_a

    # Auto-compacted Projeler/ProjeA/Last-Session.md and byte-for-byte archive
    assert len(note_read(vault, "Projeler/ProjeA/Last-Session.md")["body"]) <= 3000
    # Open topics are never archived, however large the file is; one line says so instead.
    threads_a = note_read(vault, "Projeler/ProjeA/Threads.md")["body"]
    assert all(topic.strip() in threads_a for topic in proj_a_threads)
    assert not list((vault / "Arşiv").glob("ProjeA-Threads-*.md"))
    assert ctx_a.count("5 açık konu var") == 1
    arch_a = note_read(vault, "Arşiv/ProjeA-Last-Session-2026-10.md")["body"]
    assert exact_card_1.strip() in arch_a

    # Project B never sees ProjeA's handoff or threads, only global threads
    ss_b = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-g1-b", "cwd": str(proj_b)})
    ctx_b = ss_b["hookSpecificOutput"]["additionalContext"]
    assert "CARD_6_PROJE_A" not in ctx_b
    assert "THREAD_5_PROJE_A" not in ctx_b
    assert "GLOBAL_THREAD_ITEM" in ctx_b

    # No-project session reads global Companion/Last-Session.md newest card and auto-compacts it
    ss_none = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-g1-none", "cwd": ""})
    ctx_none = ss_none["hookSpecificOutput"]["additionalContext"]
    assert "CARD_6_GLOBAL" in ctx_none
    assert "CARD_6_PROJE_A" not in ctx_none
    assert len(note_read(vault, "Companion/Last-Session.md")["body"]) <= 3000
    arch_g = note_read(vault, "Arşiv/Last-Session-2026-10.md")["body"]
    assert exact_global_1.strip() in arch_g


def test_g1_precompact_tracks_per_project_handoff(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    proj_a = _make_git_project(tmp_path / "ProjeA")
    proj_b = _make_git_project(tmp_path / "ProjeB")
    assert main(["--vault", str(vault), "project", "add", str(proj_a), "--label", "ProjeA"]) == 0
    assert main(["--vault", str(vault), "project", "add", str(proj_b), "--label", "ProjeB"]) == 0

    pc = dispatch_hook(
        vault,
        "claude",
        "PreCompact",
        {"session_id": "s-pc-a", "cwd": str(proj_a), "compact_summary": "ProjeA yarım kaldı"},
    )
    msg = pc["stdout"]
    assert "Projeler/ProjeA/Last-Session.md" in msg
    assert "Projeler/ProjeA/Threads.md" in msg

    ss_a1 = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-pc-a1", "cwd": str(proj_a)})
    assert "ProjeA yarım kaldı" in ss_a1["hookSpecificOutput"]["additionalContext"]

    ss_b1 = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-pc-b1", "cwd": str(proj_b)})
    assert "ProjeA yarım kaldı" not in (ss_b1.get("hookSpecificOutput") or {}).get("additionalContext", "")

    ls_a = note_read(vault, "Projeler/ProjeA/Last-Session.md")
    note_edit(
        vault,
        "Projeler/ProjeA/Last-Session.md",
        expected_hash=ls_a["sha256"],
        append="## 2026-12-03 · ProjeA\nTemiz kart yazıldı.",
    )
    ss_a2 = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-pc-a2", "cwd": str(proj_a)})
    ctx_a2 = ss_a2["hookSpecificOutput"]["additionalContext"]
    assert "Temiz kart yazıldı." in ctx_a2
    assert "Otomatik Yedek Kart" not in ctx_a2


def test_g3_noise_stopwords_threshold_and_max_three_notes(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)

    note_create(vault, "Bilgi/Kavramlar/Yemek.md", "# Yemek\n\nbu hafta düzeltme yapılacak tarif")
    note_create(vault, "Bilgi/Kavramlar/Git.md", "# Git Rebase\n\ngit rebase kullanımı")
    rules = note_read(vault, "Companion/Kurallar.md")
    note_edit(vault, "Companion/Kurallar.md", expected_hash=rules["sha256"], append="- fonksiyon düzeltme kuralı")

    # Generic prompt with only filler/stop words + single weak token -> zero injection
    noisy = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-g3-1", "prompt": "bu fonksiyonu düzelt lütfen"},
    )
    assert noisy == {}

    # Real topic query still injects matching note
    focused = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-g3-2", "prompt": "git rebase kullanımı nasıl yapılır?"},
    )
    assert "Bilgi/Kavramlar/Git" in focused["hookSpecificOutput"]["additionalContext"]

    # At most 3 notes injected per prompt
    for idx in range(1, 6):
        note_create(
            vault,
            f"Bilgi/Kavramlar/kuantum-{idx}.md",
            f"# Kuantum {idx}\n\nkuantum algoritma optimizasyon notu {idx}",
            allow_similar=True,
        )
    capped = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-g3-3", "prompt": "kuantum algoritma optimizasyon"},
    )
    ctx_capped = capped["hookSpecificOutput"]["additionalContext"]
    assert ctx_capped.count("### [[") == 3


def test_g7_standards_hint_in_session_and_subagent_start(tmp_path):
    from brain_eleven.vault import standard_init

    vault = tmp_path / "kasa"
    init_vault(vault)
    proj_web = _make_git_project(tmp_path / "ProjeWeb")
    proj_bos = _make_git_project(tmp_path / "ProjeBos")
    assert main(["--vault", str(vault), "project", "add", str(proj_web), "--label", "ProjeWeb"]) == 0
    assert main(["--vault", str(vault), "project", "add", str(proj_bos), "--label", "ProjeBos"]) == 0

    note_create(
        vault,
        "Projeler/ProjeWeb/ProjeWeb.md",
        "# ProjeWeb\n\nWeb arayüzü.",
        frontmatter={"project": "ProjeWeb", "tags": ["frontend"]},
    )
    standard_init(
        vault,
        "React Kart",
        domain="frontend",
        project="ProjeWeb",
        tags=["frontend", "ui"],
        summary="8pt grid ve kontrast",
    )
    standard_init(
        vault,
        "Luau Sahne",
        domain="roblox",
        project="ProjeRoblox",
        tags=["luau"],
    )

    ss_web = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-g7-1", "cwd": str(proj_web)})
    sub_web = dispatch_hook(vault, "claude", "SubagentStart", {"session_id": "s-g7-1", "cwd": str(proj_web)})
    for ctx in (
        ss_web["hookSpecificOutput"]["additionalContext"],
        sub_web["hookSpecificOutput"]["additionalContext"],
    ):
        assert "Bilgi/Standartlar/react-kart/Kart.md" in ctx
        assert "luau-sahne" not in ctx
        # B3: the essence (Kontrol Listesi + Kaçınılacaklar) replaces the pointer line, never the full card
        assert "## Standart Özü (react-kart)" in ctx
        assert "### Kontrol Listesi" in ctx
        assert "## Teknikler" not in ctx and "## Referans" not in ctx
        assert "Tam kart: Bilgi/Standartlar/react-kart/Kart.md" in ctx

    ss_bos = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-g7-2", "cwd": str(proj_bos)})
    sub_bos = dispatch_hook(vault, "claude", "SubagentStart", {"session_id": "s-g7-2", "cwd": str(proj_bos)})
    for out in (ss_bos, sub_bos):
        ctx_bos = (out.get("hookSpecificOutput") or {}).get("additionalContext", "")
        assert "Bilgi/Standartlar/" not in ctx_bos


def test_g8_stop_hook_blocks_once_and_respects_stop_hook_active(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    proj = _make_git_project(tmp_path / "ProjeStop")
    assert main(["--vault", str(vault), "project", "add", str(proj), "--label", "ProjeStop"]) == 0

    (proj / "app.py").write_text("print('dirty')\n", encoding="utf-8")

    # Session 1: first Stop blocks once with reason naming receipt & per-project Last-Session.md
    dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-g8-1", "cwd": str(proj)})
    s1 = dispatch_hook(vault, "claude", "Stop", {"session_id": "s-g8-1", "cwd": str(proj)})
    assert s1.get("decision") == "block"
    assert "receipt" in s1.get("reason", "")
    assert "Projeler/ProjeStop/Last-Session.md" in s1.get("reason", "")

    # Second Stop or SessionEnd in same session stays silent (stop_reminded=True)
    assert dispatch_hook(vault, "claude", "Stop", {"session_id": "s-g8-1", "cwd": str(proj)}) == {}
    assert dispatch_hook(vault, "claude", "SessionEnd", {"session_id": "s-g8-1", "cwd": str(proj)}) == {}

    # Fresh session with stop_hook_active=True stays silent (never infinite loops)
    dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-g8-2", "cwd": str(proj)})
    assert dispatch_hook(
        vault, "claude", "Stop", {"session_id": "s-g8-2", "cwd": str(proj), "stop_hook_active": True}
    ) == {}

    # SessionEnd uses systemMessage (not block)
    dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-g8-3", "cwd": str(proj)})
    se = dispatch_hook(vault, "claude", "SessionEnd", {"session_id": "s-g8-3", "cwd": str(proj)})
    assert "decision" not in se
    assert "receipt" in se.get("systemMessage", "")






def _vault_file_list(vault: Path) -> list[str]:
    return sorted(p.relative_to(vault).as_posix() for p in vault.rglob("*") if p.is_file())


def _usage_rows(vault: Path) -> list[dict]:
    from brain_eleven.vault.standard_usage import read_usage

    return read_usage(vault)


def _b2_setup(tmp_path: Path) -> tuple[Path, Path]:
    from brain_eleven.vault import standard_init

    vault = tmp_path / "kasa"
    init_vault(vault)
    proj = _make_git_project(tmp_path / "ProjeWeb")
    assert main(["--vault", str(vault), "project", "add", str(proj), "--label", "ProjeWeb"]) == 0
    note_create(
        vault,
        "Projeler/ProjeWeb/ProjeWeb.md",
        "# ProjeWeb\n\nWeb arayüzü.",
        frontmatter={"project": "ProjeWeb", "tags": ["frontend"]},
    )
    standard_init(vault, "React Kart", domain="frontend", project="ProjeWeb", tags=["frontend"])
    return vault, proj


def test_b2_usage_counter_injected_read_rule_loaded_and_vault_untouched(tmp_path, monkeypatch):
    from brain_eleven.vault.standard_usage import usage_path, usage_summary

    vault, proj = _b2_setup(tmp_path)
    other = _make_git_project(tmp_path / "ProjeBos")
    assert main(["--vault", str(vault), "project", "add", str(other), "--label", "ProjeBos"]) == 0
    sync_vault(vault)
    before = _vault_file_list(vault)

    ss = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-b2", "cwd": str(proj)})
    assert "react-kart" in ss["hookSpecificOutput"]["additionalContext"]
    rows = _usage_rows(vault)
    assert len(rows) == 1
    row = rows[0]
    assert row["event"] == "injected" and row["slug"] == "react-kart"
    assert row["project"] == "ProjeWeb" and row["session_id"] == "s-b2"
    assert row["client"] == "claude" and row["source"] == "hook"
    assert row["chars"] > 0 and row.get("ts") and row["hook_event"] == "SessionStart"
    assert usage_path(vault).parent == state_dir_for_vault(vault)

    # Non-matching project: no usage line.
    dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-b2-bos", "cwd": str(other)})
    assert len(_usage_rows(vault)) == 1

    # CLI note-read of the card -> read (source cli); non-card read -> nothing.
    assert main(["--vault", str(vault), "note-read", "Bilgi/Standartlar/react-kart/Kart.md"]) == 0
    assert main(["--vault", str(vault), "note-read", "Projeler/ProjeWeb/ProjeWeb.md"]) == 0
    reads = [r for r in _usage_rows(vault) if r["event"] == "read"]
    assert len(reads) == 1 and reads[0]["source"] == "cli" and reads[0]["slug"] == "react-kart"

    # Orchestra mode: the read is tagged orchestra and hooks stay silent.
    monkeypatch.setenv("BRAIN_ELEVEN_MODE", "orchestra")
    assert main(["--vault", str(vault), "note-read", "Bilgi/Standartlar/react-kart/Kart.md"]) == 0
    assert dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-b2-o", "cwd": str(proj)}) == {}
    monkeypatch.delenv("BRAIN_ELEVEN_MODE")
    reads = [r for r in _usage_rows(vault) if r["event"] == "read"]
    assert [r["source"] for r in reads] == ["cli", "orchestra"]

    # Fake InstructionsLoaded for a brain-<slug>.md rule file -> rule_loaded, no context.
    payload = {
        "session_id": "s-b2",
        "cwd": str(proj),
        "file_path": str(proj / ".claude" / "rules" / "brain-react-kart.md"),
        "load_reason": "path_glob_match",
        "memory_type": "Project",
    }
    assert dispatch_hook(vault, "claude", "InstructionsLoaded", payload) == {}
    assert dispatch_hook(vault, "claude", "InstructionsLoaded", {**payload, "load_reason": "session_start"}) == {}
    assert dispatch_hook(vault, "claude", "InstructionsLoaded", {**payload, "file_path": "/x/other.md"}) == {}
    loaded = [r for r in _usage_rows(vault) if r["event"] == "rule_loaded"]
    assert len(loaded) == 1 and loaded[0]["slug"] == "react-kart" and loaded[0]["hook_event"] == "InstructionsLoaded"

    # standard-record -> recorded
    assert main(["--vault", str(vault), "standard-record", "react-kart", "--outcome", "success"]) == 0
    rec = [r for r in _usage_rows(vault) if r["event"] == "recorded"]
    assert len(rec) == 1 and rec[0]["mode"] == "with_card"

    summary = usage_summary(vault, days=7)
    entry = summary["standards"]["react-kart"]
    assert (entry["injected"], entry["read"], entry["rule_loaded"], entry["recorded"]) == (1, 1, 1, 1)
    assert entry["orchestra"]["read"] == 1
    assert summary["lines"] == [
        "react-kart: 1 enjeksiyon, 1 okuma, 1 kural yüklemesi, 1 deneme (orchestra: 1 okuma)"
    ]

    after = _vault_file_list(vault)
    # standard-record writes Denemeler.md through standards.py by design; nothing else is new.
    assert set(after) - set(before) <= {"Bilgi/Standartlar/react-kart/Denemeler.md"}
    assert not any("usage" in p for p in after)


def test_b2_usage_counter_fail_open_when_state_unwritable(tmp_path):
    from brain_eleven.vault.standard_usage import record_usage, usage_path

    vault, proj = _b2_setup(tmp_path)
    target = usage_path(vault)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.mkdir()  # a directory where the jsonl file should be -> every append fails
    ss = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-b2-ro", "cwd": str(proj)})
    assert "react-kart" in ss["hookSpecificOutput"]["additionalContext"]
    assert record_usage(vault, "read", "react-kart", source="cli") is False
    last = json.loads((state_dir_for_vault(vault) / "last-hook.json").read_text(encoding="utf-8"))
    assert last["status"] == "OK"


def test_b2_usage_counter_rotation_and_secret_filter(tmp_path, monkeypatch):
    from brain_eleven.vault import standard_usage as su

    vault = tmp_path / "kasa"
    init_vault(vault)
    monkeypatch.setattr(su, "_ROTATE_CHECK_BYTES", 0)
    monkeypatch.setattr(su, "_ROTATE_KEEP_BYTES", 3000)
    for i in range(45):
        assert su.record_usage(vault, "read", "react-kart", source="cli", session_id=f"s{i}")
    rows = su.read_usage(vault)
    assert len(rows) < 40
    assert rows[-1]["session_id"] == "s44"
    assert su.record_usage(vault, "read", "react-kart", source="cli", project="sk-ant-api03-" + "a" * 40)
    assert su.read_usage(vault)[-1]["project"] is None
    assert su.record_usage(vault, "bogus", "react-kart", source="cli") is False


def test_b2_user_prompt_injection_of_standard_card_is_counted(tmp_path):
    vault, proj = _b2_setup(tmp_path)
    sync_vault(vault)
    out = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-b2-up", "cwd": str(proj), "prompt": "React Kart standart teknikleri kontrol listesi"},
    )
    assert "## Standart Özü (react-kart)" in out["hookSpecificOutput"]["additionalContext"]  # B3 essence
    rows = [r for r in _usage_rows(vault) if r["event"] == "injected"]
    assert len(rows) == 1  # Denemeler.md link is not a card, counted once
    assert rows[0]["hook_event"] == "UserPromptSubmit" and rows[0]["slug"] == "react-kart"


@pytest.mark.parametrize("event", ["SessionStart", "UserPromptSubmit"])
def test_standard_record_hint_is_compact_and_keeps_feedback_options(tmp_path, event):
    from brain_eleven.runtime.token_estimate import ConservativeTokenEstimator

    vault, proj = _b2_setup(tmp_path)
    sync_vault(vault)
    out = dispatch_hook(
        vault, "claude", event,
        {"session_id": "hint", "cwd": str(proj), "prompt": "React Kart standart teknikleri kontrol listesi"},
    )
    lines = out["hookSpecificOutput"]["additionalContext"].splitlines()
    hint = next(line for line in lines if "standard-record" in line)
    assert 'standard-record react-kart --outcome "..." --diff-note "..."' in hint
    assert '--verdict begendi|begenmedi --source "<iş>"' in hint
    assert '--reason "..." --soz eleven-fikir' in hint
    assert ConservativeTokenEstimator().estimate(hint).count <= 90


def _write_card(vault: Path, slug: str, *, checklist: list[str], avoid: list[str], extra: str = "") -> None:
    card = vault / f"Bilgi/Standartlar/{slug}/Kart.md"
    text = card.read_text(encoding="utf-8")
    head, _, _ = text.partition("## Referans")
    body = (
        "## Referans\n\n- REFERANS-METNI\n\n## Teknikler\n\n- TEKNIK-METNI\n\n## Kaçınılacaklar\n\n"
        + "\n".join(f"- {a}" for a in avoid)
        + "\n\n## Kontrol Listesi\n\n"
        + "\n".join(f"- [ ] {c}" for c in checklist)
        + "\n\n## Öğrenilen Farklar\n\n- FARK-METNI\n"
        + extra
    )
    card.write_text(head + body, encoding="utf-8")


def test_b3_standard_essence_sections_order_clip_secret_and_placeholder(tmp_path):
    from brain_eleven.vault import standard_essence, standard_init

    vault = tmp_path / "kasa"
    init_vault(vault)
    standard_init(vault, "React Kart", domain="frontend", project="ProjeWeb", tags=["frontend"])
    empty = standard_essence(vault, "react-kart")
    # untouched template: the placeholder Kaçınılacaklar item is skipped, the default checklist item stays
    assert "(Kaçınılacak hata" not in empty["text"] and "### Kontrol Listesi" in empty["text"]
    _write_card(
        vault,
        "react-kart",
        checklist=[f"Madde {i} " + "k" * 60 for i in range(10)] + ["api_key = sk-ant-api03-" + "a" * 40],
        avoid=["Sabit genişlikli düğmeler.", "Gri üstüne gri yazı."],
    )
    res = standard_essence(vault, "react-kart", max_chars=2000)
    text = res["text"]
    assert text.index("### Kontrol Listesi") < text.index("### Kaçınılacaklar")
    for banned in ("REFERANS-METNI", "sk-ant-api03"):
        assert banned not in text
    assert text.index("FARK-METNI") < text.index("TEKNIK-METNI") < text.index("### Kaçınılacaklar")
    assert text.endswith("Tam kart: Bilgi/Standartlar/react-kart/Kart.md")
    small = standard_essence(vault, "react-kart", max_chars=400)
    assert len(small["text"]) <= 400 and small["truncated"] is True
    assert "- [ ] Madde 0" in small["text"] and set(small["text"].splitlines()) < set(text.splitlines())  # whole items only


def test_b3_session_start_full_vault_keeps_essence_within_budget(tmp_path):
    vault, proj = _b2_setup(tmp_path)
    _write_card(vault, "react-kart", checklist=["Her düğme 48 piksel."], avoid=["Gri üstüne gri yazı."])
    filler = "\n".join(f"- Uzun madde {i}: " + "dolgu " * 30 for i in range(80))
    for rel in ("Companion/Core.md", "Companion/Kurallar.md", "Companion/Threads.md", "Projeler/ProjeWeb/Kurallar.md"):
        path = vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\ntype: rules\n---\n\n# Başlık\n\n{filler}\n", encoding="utf-8")
    out = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-b3-full", "cwd": str(proj)})
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert len(ctx) <= MAX_SESSION_START_CHARS
    assert "## Standart Özü (react-kart)" in ctx and "Her düğme 48 piksel." in ctx
    assert ctx.index("## Standart Özü") < ctx.index("Core (Sahip Profili)")

    sub = dispatch_hook(vault, "claude", "SubagentStart", {"session_id": "s-b3-full", "cwd": str(proj)})
    sub_ctx = sub["hookSpecificOutput"]["additionalContext"]
    assert len(sub_ctx) <= MAX_SUBAGENT_CHARS and "Her düğme 48 piksel." in sub_ctx


def test_b3_ambiguous_match_gives_names_only_and_prompt_dedup_with_compact(tmp_path):
    from brain_eleven.vault import standard_init

    vault, proj = _b2_setup(tmp_path)
    standard_init(vault, "Vue Kart", domain="frontend", project="ProjeWeb", tags=["frontend"])
    ss = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-amb", "cwd": str(proj)})
    ctx = ss["hookSpecificOutput"]["additionalContext"]
    assert "Standart Özü" not in ctx
    assert "standard-load --project ProjeWeb" in ctx and "react-kart" in ctx and "vue-kart" in ctx

    # A prompt that names one standard strongly gets its essence once per session.
    payload = {"session_id": "s-amb", "cwd": str(proj), "prompt": "react kart düğmelerini frontend için düzenle"}
    first = dispatch_hook(vault, "claude", "UserPromptSubmit", payload)
    assert "## Standart Özü (react-kart)" in first["hookSpecificOutput"]["additionalContext"]
    again = dispatch_hook(vault, "claude", "UserPromptSubmit", payload)
    assert "Standart Özü" not in ((again.get("hookSpecificOutput") or {}).get("additionalContext") or "")
    # After compaction the session's injected set is reset: the essence may come back.
    dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-amb", "cwd": str(proj), "source": "compact"})
    third = dispatch_hook(vault, "claude", "UserPromptSubmit", payload)
    assert "## Standart Özü (react-kart)" in third["hookSpecificOutput"]["additionalContext"]


def test_b3_cli_standard_load_and_doctor_long_essence_warning(tmp_path, capsys):
    from brain_eleven.vault.doctor import doctor

    vault, _ = _b2_setup(tmp_path)
    capsys.readouterr()
    assert main(["--vault", str(vault), "standard-load", "react-kart"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("### Kontrol Listesi") and "Tam kart:" in out
    assert main(["--vault", str(vault), "standard-load", "--project", "ProjeWeb", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["count"] == 1 and data["standards"][0]["slug"] == "react-kart"
    assert data["standards"][0]["text"].startswith("## Standart: React Kart")
    assert main(["--vault", str(vault), "standard-load"]) == 2
    capsys.readouterr()

    assert doctor(vault)["quality"]["long_standard_essences"] == []
    _write_card(vault, "react-kart", checklist=[f"Uzun madde {i} " + "u" * 80 for i in range(30)], avoid=["x"])
    rep = doctor(vault)
    assert rep["quality"]["long_standard_essences"][0]["card_path"] == "Bilgi/Standartlar/react-kart/Kart.md"
    assert any("Kart özü uzun, kısalt" in a for a in rep["advice"])


def test_b12_codex_session_start_stays_under_token_cap_and_keeps_essence(tmp_path, monkeypatch):
    from brain_eleven.runtime.token_estimate import ConservativeTokenEstimator
    from brain_eleven.vault.hooks import CODEX_MAX_CONTEXT_TOKENS
    from brain_eleven.vault.standard_usage import usage_summary

    vault, proj = _b2_setup(tmp_path)
    _write_card(vault, "react-kart", checklist=["Her düğme 48 piksel."], avoid=["Gri üstüne gri yazı."])
    filler = "\n".join(f"- Uzun madde {i}: " + "dolgu çğüşıö " * 30 for i in range(80))
    short = "\n".join(f"- Kısa madde {i}: çğüşıö dolgu" for i in range(60))
    for rel in ("Projeler/ProjeWeb/Last-Session.md", "Projeler/ProjeWeb/Threads.md"):
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_text(f"---\ntype: companion\n---\n\n# Başlık\n\n{short}\n", encoding="utf-8")
    for rel in ("Companion/Core.md", "Companion/Kurallar.md", "Companion/Threads.md", "Projeler/ProjeWeb/Kurallar.md"):
        path = vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\ntype: rules\n---\n\n# Başlık\n\n{filler}\n", encoding="utf-8")
    est = ConservativeTokenEstimator()

    claude = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-b12", "cwd": str(proj)})
    claude_ctx = claude["hookSpecificOutput"]["additionalContext"]
    assert est.estimate(claude_ctx).count > CODEX_MAX_CONTEXT_TOKENS  # Claude output would be too large for Codex

    codex = dispatch_hook(vault, "codex", "SessionStart", {"session_id": "s-b12", "cwd": str(proj), "source": "startup"})
    ctx = codex["hookSpecificOutput"]["additionalContext"]
    assert est.estimate(ctx).count <= CODEX_MAX_CONTEXT_TOKENS
    assert "## Standart Özü (react-kart)" in ctx and "Her düğme 48 piksel." in ctx
    assert ctx.index("## Standart Özü") < ctx.index("Core (Sahip Profili)")

    long_prompt = {"session_id": "s-b12", "cwd": str(proj), "prompt": "react kart düğmelerini frontend için düzenle"}
    up = dispatch_hook(vault, "codex", "UserPromptSubmit", long_prompt)
    if up:
        assert est.estimate(up["hookSpecificOutput"]["additionalContext"]).count <= CODEX_MAX_CONTEXT_TOKENS
    sub = dispatch_hook(vault, "codex", "SubagentStart", {"session_id": "s-b12", "cwd": str(proj)})
    assert est.estimate(sub["hookSpecificOutput"]["additionalContext"]).count <= CODEX_MAX_CONTEXT_TOKENS

    # B2 counter keeps `client: codex` apart from Claude.
    summary = usage_summary(vault)
    data = summary["standards"]["react-kart"]
    assert data["client_events"]["codex"]["injected"] >= 2
    assert data["client_events"]["claude"]["injected"] == 1
    assert "(codex: " in summary["lines"][0]

    # Orchestra mode: Codex hook is silent too, and the launcher prints nothing for an empty Codex result.
    monkeypatch.setenv("BRAIN_ELEVEN_MODE", "orchestra")
    assert dispatch_hook(vault, "codex", "SessionStart", {"session_id": "s-orch", "cwd": str(proj)}) == {}


def test_b12_launcher_prints_nothing_for_empty_codex_result(tmp_path, monkeypatch, capsys):
    vault = tmp_path / "vault"
    init_vault(vault)
    monkeypatch.setenv("BRAIN_ELEVEN_MODE", "orchestra")
    assert launcher.main(["--vault", str(vault), "--client", "codex", "--event", "SessionStart"]) == 0
    assert capsys.readouterr().out == ""
    assert launcher.main(["--vault", str(vault), "--client", "claude", "--event", "SessionStart"]) == 0
    assert capsys.readouterr().out.strip() == "{}"


_WELL = "Pompa sigortası kilerdeki kırmızı kutuda duruyor."
_ROOF = "Oluk temizliği için merdiveni komşudan istemek gerekiyor."
_PADS = [f"Ara bilgi {i}: bahçe çitinin boyası {i} numaralı tenekeden yapıldı ve kapı menteşesi yağlandı." for i in range(24)]


def _home_note(tmp_path, body: str = ""):
    vault = tmp_path / "kasa"
    init_vault(vault)
    body = body or "\n\n".join(["## Kuyu", _WELL, *_PADS[:12], "## Çatı", _ROOF, *_PADS[12:]])
    note_create(vault, "Bilgi/Kavramlar/ev.md", f"# Ev\n\n{body}\n", frontmatter={"title": "Ev"})
    return vault


def _ask(vault, prompt: str, sid: str = "s", client: str = "claude") -> str:
    out = dispatch_hook(vault, client, "UserPromptSubmit", {"session_id": sid, "cwd": str(vault.parent), "prompt": prompt})
    return (out.get("hookSpecificOutput") or {}).get("additionalContext", "")


_ASK_WELL, _ASK_ROOF = "pompa sigortası kilerde nerede duruyor?", "oluk temizliği merdiveni kimden istemek gerekiyor?"


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_another_section_of_a_given_note_still_comes(tmp_path, order):
    vault = _home_note(tmp_path)
    asked = [((_ASK_WELL, _WELL), (_ASK_ROOF, _ROOF))[i] for i in order]
    first = _ask(vault, asked[0][0])
    assert asked[0][1] in first and asked[1][1] not in first
    assert _ask(vault, asked[0][0]) == ""
    second = _ask(vault, asked[1][0])
    assert asked[1][1] in second and asked[0][1] not in second
    # Nothing printed before is printed again.
    again = [p for p in _PADS if p in first and p in second]
    assert again == [] and _ask(vault, asked[1][0]) == "" and _ask(vault, asked[0][0]) == ""
    # A changed note and a compaction both forget.
    note = note_read(vault, "Bilgi/Kavramlar/ev.md")
    note_edit(vault, "Bilgi/Kavramlar/ev.md", expected_hash=note["sha256"], append="Ek satır.")
    assert asked[0][1] in _ask(vault, asked[0][0])
    dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s", "cwd": str(tmp_path), "source": "compact"})
    assert asked[0][1] in _ask(vault, asked[0][0])


def test_given_record_holds_no_note_text_and_stays_small(tmp_path):
    from brain_eleven.vault import given

    vault = _home_note(tmp_path)
    assert _WELL in _ask(vault, _ASK_WELL)
    state = "".join(p.read_text(encoding="utf-8") for p in (state_dir_for_vault(vault) / "sessions").glob("*.json"))
    assert '"pieces"' in state and "Pompa" not in state and "Ara bilgi" not in state
    book: dict = {"eski.md": "a" * 64}  # written by an older version
    body = "\n\n".join(_PADS)
    for i in range(given.MAX_NOTES * 2):
        given.record_given(book, f"n{i}.md", "s", body, body)
    assert len(book) <= given.MAX_NOTES and sum(len(r["pieces"]) for r in book.values()) <= given.MAX_PIECES
    assert f"n{given.MAX_NOTES * 2 - 1}.md" in book and "eski.md" not in book


def test_only_whole_pieces_count_as_given():
    from brain_eleven.vault.given import given_pieces, record_given

    twins: dict = {}
    text = "- Süre 5\n- Süre 5.5 saniye olmalı\n"
    record_given(twins, "n.md", "s", text, "- Süre 5.5 saniye olmalı")
    assert given_pieces(twins, "n.md", "s", text) == {"- Süre 5.5 saniye olmalı"}
    body = "## A\n\nBirinci cümle burada. İkinci cümle şurada.\n\n- madde\n\n## B\n\n- madde\n"
    for text, expected in (
        ("Birinci cümle burada. İkinci cümle şur…", {"Birinci cümle burada."}),
        ("Birinci cümle bur", set()),
        ("## A\n- madde", set()),  # which of the two it was is not known
        ("- madde\n…\n- madde", {"- madde"}),
        ("Birinci\ncümle burada.", {"Birinci cümle burada."}),
    ):
        book: dict = {}
        record_given(book, "n.md", "s", body, text)
        assert given_pieces(book, "n.md", "s", body) == expected, text
        assert given_pieces(book, "n.md", "t", body) == set()


def test_a_long_piece_that_can_only_be_cut_is_not_repeated_for_the_same_question(tmp_path):
    long_line = "- " + "bahçe çiti boyandı, " * 60 + "pompa sigortası kilerde duruyor, " + "menteşe yağlandı, " * 60 + "oluk merdiveni komşudan istenir"
    vault = _home_note(tmp_path, long_line)
    assert "pompa sigortası" in _ask(vault, _ASK_WELL)
    assert _ask(vault, _ASK_WELL) == ""
    assert "oluk merdiveni" in _ask(vault, _ASK_ROOF)


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_start_context_that_was_shortened_does_not_hide_the_rest(tmp_path, client, monkeypatch):
    from brain_eleven.vault.given import given_pieces
    from brain_eleven.vault.hooks import _session_state_path

    vault = tmp_path / "kasa"
    init_vault(vault)
    proj = _make_git_project(tmp_path / "Film")
    main(["--vault", str(vault), "project", "add", str(proj), "--label", "Film"])
    lines = ["Kısa giriş cümlesi burada.", *_PADS, _WELL]
    path = vault / "Projeler/Film/Film.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\ntitle: Film\nproject: Film\n---\n\n" + "\n\n".join(lines) + "\n", encoding="utf-8")
    ctx = dispatch_hook(vault, client, "SessionStart", {"session_id": "s", "cwd": str(proj)})["hookSpecificOutput"]["additionalContext"]
    assert "Kısa giriş cümlesi" in ctx and _WELL not in ctx
    out = dispatch_hook(vault, client, "UserPromptSubmit", {"session_id": "s", "cwd": str(proj), "prompt": _ASK_WELL})
    assert _WELL in out["hookSpecificOutput"]["additionalContext"]
    # Codex cuts by UTF-8 bytes: a sentence behind the cut is not counted as given.
    monkeypatch.setattr("brain_eleven.vault.hooks.CODEX_MAX_CONTEXT_BYTES", 260)
    first = dispatch_hook(vault, client, "UserPromptSubmit", {"session_id": "t", "cwd": str(proj), "prompt": _ASK_WELL})
    state = json.loads(_session_state_path(vault, client, "t").read_text(encoding="utf-8"))
    shown = first["hookSpecificOutput"]["additionalContext"]

    note = note_read(vault, "Projeler/Film/Film.md")
    given = given_pieces(state["injected"], "Projeler/Film/Film.md", note["sha256"], note["body"])
    assert all(piece in " ".join(shown.split()) for piece in given)
    assert client == "claude" or len(shown.encode("utf-8")) <= 260
