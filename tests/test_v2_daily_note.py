"""Tests for G16: daily note activity logging, cap, secret filter, failure isolation, concurrency, day boundary."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from brain_eleven.vault import (
    companion_compact,
    get_note_links,
    init_vault,
    log_daily_activity,
    note_create,
    note_edit,
    note_read,
    records as vault_records,
    search_notes,
    standard_init,
    standard_record,
    task_create,
    task_update,
    write_learning,
    write_receipt,
)
from brain_eleven.vault.records import format_daily_line


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)


def test_g16_all_operations_log_resolvable_links_trace_caps_and_exclusions(tmp_path, monkeypatch):
    vault = tmp_path / "kasa"
    init_vault(vault)

    fixed_now = datetime(2026, 12, 4, 14, 5, tzinfo=timezone(timedelta(hours=3)))
    monkeypatch.setattr(vault_records, "_local_now", lambda: fixed_now)

    trace = "tr-20261204-aabbccdd"
    r1 = write_receipt(vault, "Orkestra işi bitti", project="ai-tv", trace_id=trace)
    l1 = write_learning(
        vault,
        "Kilitleme Dersi",
        "Paylaşılan ders içeriği burada.",
        project="ai-tv",
        trace_id=trace,
    )
    n1 = note_create(
        vault,
        "Projeler/ai-tv/MimariKarar.md",
        "# Mimari Karar\n\nModüler yapı.",
        frontmatter={"title": "Mimari Karar", "project": "ai-tv", "type": "decision", "trace_id": trace},
    )
    s1 = standard_init(vault, "Sahne Kartı", domain="video", project="ai-tv")
    s2 = standard_record(vault, "sahne-karti", outcome="92/100 temiz", mode="with_card")
    t1 = task_create(vault, "Ses karışımı kontrolü", project="ai-tv")
    t2 = task_update(vault, t1["id"], expected_revision=1, status="done")

    # Direct writes inside Günlük/ and Sonuçlar/ and companion_compact must NOT add daily lines
    note_create(vault, "Günlük/özel-not.md", "# Özel\n\nGünlük altı manuel not.", allow_similar=True)
    note_create(vault, "Sonuçlar/manuel-sonuc.md", "# Manuel Sonuç\n\nÇıktı notu.", allow_similar=True)

    big_text = "# ai-tv — Son Oturumlar\n\n" + "\n\n".join(
        f"## 2026-12-0{idx} · ai-tv\n\n" + ("uzun devir metni " * 30) for idx in range(1, 7)
    )
    note_create(vault, "Projeler/ai-tv/Last-Session.md", big_text, allow_similar=True)
    companion_compact(vault, max_chars=800, keep_sections=2)

    daily_rel = "Günlük/2026-12-04.md"
    daily = note_read(vault, daily_rel)
    lines = [ln for ln in daily["body"].splitlines() if ln.startswith("- 14:05 ")]

    # Exactly 7 activity lines (receipt, learn, note_create, standard_init, standard_record, task_create, task_update)
    assert len(lines) == 7
    assert any(f"· trace {trace}" in ln for ln in lines)
    assert all("özel-not" not in ln and "manuel-sonuc" not in ln and "Last-Session" not in ln for ln in lines)

    # Every link on the daily note resolves in G14's link table
    links_info = get_note_links(vault, daily_rel)
    resolved_targets = {item["target_rel"] for item in links_info["outgoing"] if item["status"] == "resolved"}
    expected_targets = {
        r1["path"],
        l1["path"],
        n1["path"],
        s1["card_path"],
        s2["trials_path"],
        t1["path"],
        t2["path"],
    }
    assert expected_targets <= resolved_targets

    # Long summary (> 250 chars) truncated <= 160 chars while link remains intact and resolvable
    long_note = note_create(
        vault,
        "Bilgi/Kavramlar/UzunOzet.md",
        "# Uzun\n\nİçerik gövdesi.",
        frontmatter={"title": "Bu başlık çok uzun bir özet metnidir " * 8},
    )
    assert long_note["status"] == "CREATED"
    daily_after = note_read(vault, daily_rel)
    uzun_lines = [ln for ln in daily_after["body"].splitlines() if "Bilgi/Kavramlar/UzunOzet" in ln]
    assert len(uzun_lines) == 1
    assert len(uzun_lines[0]) <= 160
    assert uzun_lines[0].endswith("([[Bilgi/Kavramlar/UzunOzet]])")
    assert "İçerik gövdesi." not in uzun_lines[0]

    # Daily note does not leak into other project's search_notes by default, only with --type daily
    default_other = search_notes(vault, "Mimari Karar", project="BaskaProje")
    assert all(not h["rel_path"].startswith("Günlük/") for h in default_other)
    explicit_daily = search_notes(vault, "Mimari Karar", note_types=["daily"])
    assert any(h["rel_path"] == daily_rel for h in explicit_daily)

    # Secret filter on daily line
    fake_tok = "ghp_" + ("A1b2C3d4" * 5)
    scrubbed = format_daily_line("14:05", "ai-tv", "not", f"sır {fake_tok}", "Bilgi/Kavramlar/Test.md")
    assert fake_tok not in scrubbed
    assert "[gizli]" in scrubbed
    assert "([[Bilgi/Kavramlar/Test]])" in scrubbed


def test_g16_failure_isolation_concurrency_and_day_boundary(tmp_path, monkeypatch):
    vault = tmp_path / "kasa"
    init_vault(vault)

    # 1. Pre-create a standard + task before breaking _append_daily_line
    standard_init(vault, "İzole Kart", project="P1")
    tsk = task_create(vault, "İzole Görev", project="P1")

    def boom_daily(*args, **kwargs):
        raise OSError("simulated locked daily file")

    monkeypatch.setattr(vault_records, "_append_daily_line", boom_daily)

    res_r = write_receipt(vault, "Günlük bozukken fiş", project="P1")
    res_l = write_learning(vault, "Günlük bozukken ders", "İçerik", project="P1")
    res_n = note_create(vault, "Bilgi/Kavramlar/IzoleNot.md", "# İzole Not\n\nKayıt tamamlanmalı.")
    res_si = standard_init(vault, "İzole Kart 2", project="P1")
    res_sr = standard_record(vault, "izole-kart", outcome="başarılı", mode="with_card")
    res_tc = task_create(vault, "İzole Görev 2", project="P1")
    res_tu = task_update(vault, tsk["id"], expected_revision=1, status="done")

    for res in (res_r, res_l, res_n, res_si, res_sr, res_tc, res_tu):
        assert res["status"] in ("CREATED", "UPDATED", "RECORDED")
        assert res["daily_note"] == "skipped"
    assert (vault / res_n["path"]).is_file()

    # 2. Local-date midnight rollover writes to separate day files
    monkeypatch.undo()
    tz = timezone(timedelta(hours=3))
    monkeypatch.setattr(vault_records, "_local_now", lambda: datetime(2026, 12, 4, 23, 59, tzinfo=tz))
    log_daily_activity(vault, rel_path="Bilgi/Kavramlar/Gece.md", summary="Gece kaydı", action="not")
    monkeypatch.setattr(vault_records, "_local_now", lambda: datetime(2026, 12, 5, 0, 1, tzinfo=tz))
    log_daily_activity(vault, rel_path="Bilgi/Kavramlar/Sabah.md", summary="Sabah kaydı", action="not")

    assert "Gece kaydı" in note_read(vault, "Günlük/2026-12-04.md")["content"]
    assert "Sabah kaydı" in note_read(vault, "Günlük/2026-12-05.md")["content"]

    # 3. 50 parallel threads writing to daily note -> 50 lines, zero lost
    def _worker(idx: int) -> str:
        return log_daily_activity(
            vault,
            rel_path=f"Bilgi/Kavramlar/Paralel-{idx}.md",
            summary=f"Paralel olay {idx:02d}",
            project="P1",
            action="not",
            now=datetime(2026, 12, 6, 10, 0, tzinfo=tz),
        )

    with ThreadPoolExecutor(max_workers=12) as pool:
        statuses = list(pool.map(_worker, range(50)))
    assert all(s == "ok" for s in statuses)

    conc_content = note_read(vault, "Günlük/2026-12-06.md")["content"]
    for idx in range(50):
        assert f"Paralel olay {idx:02d}" in conc_content


def test_private_notes_do_not_reach_the_daily_note(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    fm = {"title": "Panik atak tedavisi", "visibility": "private"}
    note_create(vault, "Bilgi/Kavramlar/panik-atak-tedavisi.md", "özel", frontmatter=fm)
    write_learning(vault, "Panik atak tedavisi", "ek bilgi")
    task = task_create(vault, "Diş randevusu")
    cur = note_read(vault, task["path"])
    note_edit(vault, task["path"], expected_hash=cur["sha256"], frontmatter_updates={"visibility": "private"})
    task_update(vault, task["id"], expected_revision=1, status="done")
    note_create(vault, "Bilgi/Acik.md", "# Açık konu\n")
    day = "".join(p.read_text(encoding="utf-8") for p in (vault / "Günlük").glob("*.md"))
    assert "Açık konu" in day
    assert "anik" not in day and "görev (done)" not in day
