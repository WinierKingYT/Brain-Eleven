"""B8: weekly tidy-up (dream prepare / apply) and its SessionStart reminder."""

from __future__ import annotations

from datetime import datetime
import json

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import init_vault, note_create, note_read, search_notes
from brain_eleven.vault import dream as dream_mod
from brain_eleven.vault.dream import dream_apply, dream_prepare, session_start_dream_reminder

NOW = datetime(2026, 12, 13, 10, 0, 0)


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)


def _decision(vault, rel, title, body, updated, tags=("kuyruk",)):
    note_create(
        vault,
        rel,
        f"# {title}\n\n{body}\n",
        frontmatter={
            "type": "decision",
            "project": "demo",
            "scope": "project",
            "tags": list(tags),
            "updated_at": updated,
        },
        allow_similar=True,
    )


def _vault_with_conflict(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    _decision(vault, "Projeler/demo/Kuyruk-Eski.md", "Kuyruk Boyutu", "Kuyruk boyutu 8 olacak.", "2026-12-08T09:00:00")
    _decision(vault, "Projeler/demo/Kuyruk-Yeni.md", "Kuyruk Boyutu", "Kuyruk boyutu 12 olacak.", "2026-12-12T09:00:00")
    return vault


def _write_plan(tmp_path, items, name="plan.json"):
    path = tmp_path / name
    path.write_text(json.dumps({"project": "demo", "items": items}, ensure_ascii=False), encoding="utf-8")
    return path


def test_prepare_flags_two_conflicting_decisions(tmp_path):
    vault = _vault_with_conflict(tmp_path)
    res = dream_prepare(vault, project="demo", days=7, now=NOW)
    paths = {n["rel_path"] for n in res["packet"]["notes"]}
    assert {"Projeler/demo/Kuyruk-Eski.md", "Projeler/demo/Kuyruk-Yeni.md"} <= paths
    pair = res["candidates"]["conflicts"][0]
    assert pair["newer"] == "Projeler/demo/Kuyruk-Yeni.md" and pair["older"] == "Projeler/demo/Kuyruk-Eski.md"
    assert pair["reason"] == "same_title"
    assert res["used_tokens"] <= res["token_cap"]


def test_apply_retires_old_note_and_links_new_one(tmp_path):
    vault = _vault_with_conflict(tmp_path)
    plan = _write_plan(
        tmp_path,
        [
            {
                "action": "eskit",
                "target": "Projeler/demo/Kuyruk-Eski.md",
                "new": "Projeler/demo/Kuyruk-Yeni.md",
                "reason": "yeni karar 12 diyor",
                "quote": "Kuyruk boyutu 12 olacak.",
            },
            {"action": "dokunma", "target": "Projeler/demo/Kuyruk-Yeni.md", "reason": "güncel"},
        ],
    )
    files_before = sorted(p.relative_to(vault).as_posix() for p in vault.rglob("*.md") if "Günlük" not in p.parts)
    res = dream_apply(vault, plan, now=NOW)
    assert res["retired"] == 1
    old = note_read(vault, "Projeler/demo/Kuyruk-Eski.md")
    new = note_read(vault, "Projeler/demo/Kuyruk-Yeni.md")
    assert old["frontmatter"]["validity"] == "rejected"
    assert new["frontmatter"]["yerine"] == ["[[Projeler/demo/Kuyruk-Eski]]"]
    files_after = sorted(p.relative_to(vault).as_posix() for p in vault.rglob("*.md") if "Günlük" not in p.parts)
    assert files_before == files_after  # nothing deleted or moved
    hits = [h["rel_path"] for h in search_notes(vault, "kuyruk boyutu", project="demo")]
    assert "Projeler/demo/Kuyruk-Eski.md" not in hits and "Projeler/demo/Kuyruk-Yeni.md" in hits
    # Notes log to today's daily file, dream to NOW's: once the real date differs there are two files.
    daily = [p.read_text(encoding="utf-8") for p in (vault / "Günlük").glob("*.md")]
    assert any("Toparlama: eskit 1" in text for text in daily)


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        json.dumps({"items": [{"action": "sil", "target": "Projeler/demo/Kuyruk-Eski.md", "reason": "x", "quote": "x"}]}),
        json.dumps({"items": [{"action": "eskit", "target": "Projeler/demo/Kuyruk-Eski.md", "new": "Projeler/demo/Yok.md", "reason": "x", "quote": "Kuyruk"}]}),
        json.dumps({"items": [{"action": "eskit", "target": "Projeler/demo/Kuyruk-Eski.md", "new": "Projeler/demo/Kuyruk-Yeni.md", "reason": "x", "quote": "uydurma alıntı"}]}),
        json.dumps({"items": [{"action": "eskit", "target": "Projeler/demo/Kuyruk-Eski.md", "new": "Projeler/demo/Kuyruk-Yeni.md", "quote": "Kuyruk"}]}),
    ],
)
def test_invalid_plan_is_rejected_without_writing(tmp_path, content):
    vault = _vault_with_conflict(tmp_path)
    plan = tmp_path / "bad.json"
    plan.write_text(content, encoding="utf-8")
    before = note_read(vault, "Projeler/demo/Kuyruk-Eski.md")["sha256"]
    with pytest.raises(ValueError):
        dream_apply(vault, plan, now=NOW)
    assert note_read(vault, "Projeler/demo/Kuyruk-Eski.md")["sha256"] == before


def test_more_than_ten_retirements_are_deferred(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    _decision(vault, "Projeler/demo/Ana.md", "Ana Karar", "Ana karar metni.", "2026-12-12T09:00:00", tags=("ana",))
    items = []
    for i in range(12):
        rel = f"Projeler/demo/Eski-{i:02d}.md"
        _decision(vault, rel, f"Eski {i}", f"Eski karar {i}.", "2026-12-01T09:00:00", tags=(f"t{i}",))
        items.append({"action": "eskit", "target": rel, "new": "Projeler/demo/Ana.md", "reason": "yerini aldı", "quote": f"Eski karar {i}."})
    res = dream_apply(vault, _write_plan(tmp_path, items), now=NOW)
    assert res["retired"] == dream_mod.MAX_RETIRE_PER_RUN == 10
    assert [d["target"] for d in res["deferred"]] == ["Projeler/demo/Eski-10.md", "Projeler/demo/Eski-11.md"]
    assert "validity" not in note_read(vault, "Projeler/demo/Eski-11.md")["frontmatter"]
    for i in range(12):
        assert (vault / f"Projeler/demo/Eski-{i:02d}.md").is_file()


def test_reminder_once_a_day_and_quiet_after_a_run(tmp_path):
    vault = _vault_with_conflict(tmp_path)
    due = datetime(2026, 12, 15, 9, 0, 0)  # the oldest decision note is from 2026-12-08
    msg = session_start_dream_reminder(vault, project="demo", now=due)
    assert msg and "beyin-toparla" in msg
    assert session_start_dream_reminder(vault, project="demo", now=due) is None
    dream_apply(vault, _write_plan(tmp_path, [{"action": "dokunma", "target": "x", "reason": "yok"}]), now=NOW)
    later = datetime(2026, 12, 16, 10, 0, 0)
    assert session_start_dream_reminder(vault, project="demo", now=later) is None
    week_later = datetime(2026, 12, 21, 10, 0, 0)
    assert session_start_dream_reminder(vault, project="demo", now=week_later)


def test_reminder_silent_on_empty_vault(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    assert session_start_dream_reminder(vault, now=NOW) is None


def test_cli_dream_prepare_and_apply(tmp_path, capsys):
    vault = _vault_with_conflict(tmp_path)
    assert main(["--vault", str(vault), "dream", "prepare", "--project", "demo", "--days", "30"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "OK" and out["candidates"]["conflicts"]
    plan = _write_plan(tmp_path, [{"action": "dokunma", "target": "Projeler/demo/Kuyruk-Yeni.md", "reason": "tamam"}])
    assert main(["--vault", str(vault), "dream", "apply", str(plan)]) == 0
    assert json.loads(capsys.readouterr().out)["applied"] == []
    assert main(["--vault", str(vault), "contract"]) == 0
    assert "dream" in capsys.readouterr().out


def test_reminder_waits_until_the_oldest_note_is_a_week_old(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    _decision(vault, "Projeler/demo/Karar.md", "Karar", "Karar metni.", "2026-12-08T09:00:00")
    assert session_start_dream_reminder(vault, project="demo", now=datetime(2026, 12, 8, 10, 0, 0)) is None
    msg = session_start_dream_reminder(vault, project="demo", now=datetime(2026, 12, 16, 10, 0, 0))
    assert msg and "henüz hiç" in msg and "beyin-toparla" in msg


def test_reminder_survives_a_date_it_cannot_read(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    _decision(vault, "Projeler/demo/Elle.md", "Elle", "Elle yazılan tarih.", "01.11.2026")
    _decision(vault, "Projeler/demo/Eski.md", "Eski", "Eski karar.", "2026-10-01T09:00:00")
    assert session_start_dream_reminder(vault, project="demo", now=NOW)


def test_a_note_whose_field_cannot_be_edited_is_skipped_and_the_rest_goes_on(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    for i in range(2):
        _decision(vault, f"Projeler/demo/Eski-{i}.md", f"Eski {i}", f"Eski karar {i} metni.", "2026-11-01T09:00:00")
        _decision(vault, f"Projeler/demo/Yeni-{i}.md", f"Yeni {i}", f"Yeni karar {i} metni.", "2026-12-01T09:00:00")
    path = vault / "Projeler/demo/Eski-0.md"
    path.write_text(path.read_text(encoding="utf-8").replace("---\n", "---\nvalidity: &v valid\n", 1).replace("\nvalidity: valid\n", "\n"), encoding="utf-8")
    items = [
        {"action": "eskit", "target": f"Projeler/demo/Eski-{i}.md", "new": f"Projeler/demo/Yeni-{i}.md", "reason": "yeni", "quote": f"Yeni karar {i} metni."}
        for i in range(2)
    ]
    res = dream_apply(vault, _write_plan(tmp_path, items), now=NOW)
    assert [x["path"] for x in res["applied"]] == ["Projeler/demo/Eski-1.md"]
    assert "'validity' was not changed" in res["skipped"][0]["reason"]


def test_notes_that_retire_each_other_are_refused(tmp_path):
    vault = _vault_with_conflict(tmp_path)
    old, new = "Projeler/demo/Kuyruk-Eski.md", "Projeler/demo/Kuyruk-Yeni.md"
    items = [
        {"action": "eskit", "target": old, "new": new, "reason": "yeni", "quote": "Kuyruk boyutu 8 olacak."},
        {"action": "birlestir", "target": new, "new": old, "reason": "aynı", "quote": "Kuyruk boyutu 12 olacak."},
    ]
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"project": "demo", "items": items}), encoding="utf-8")
    with pytest.raises(ValueError, match="birbirini eskitiyor"):
        dream_apply(vault, plan, now=NOW)
    assert all(note_read(vault, rel)["frontmatter"].get("validity") != "rejected" for rel in (old, new))
