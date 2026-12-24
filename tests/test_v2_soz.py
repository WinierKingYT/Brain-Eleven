"""2.9.0: a note says whose word it is (``soz``), and only the owner's new decision replaces the owner's decision."""

from __future__ import annotations

import json

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.mcp_server import BrainMcpServer
from brain_eleven.vault import (
    build_context_pack,
    build_query_context,
    doctor,
    init_vault,
    note_create,
    note_edit,
    note_read,
    search_notes,
    write_learning,
)
from brain_eleven.vault.doctor import format_doctor_summary
from brain_eleven.vault.dream import dream_apply
from brain_eleven.vault.hooks import handle_user_prompt
from brain_eleven.vault.index import sync_vault
from brain_eleven.vault.mining import enqueue_mining_job, mine_apply, mine_prepare

OLD, NEW = "Projeler/demo/Kapak-Eski.md", "Projeler/demo/Kapak-Yeni.md"
QUERY = "kapak gorseli boyutu piksel"


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "kasa"
    init_vault(root)
    return root


def _note(vault, rel, body, *, soz="", title="Kapak Görseli Boyutu", date="2026-10-06", **extra):
    fm = {"title": title, "type": "decision", "project": "demo", "updated_at": date, **extra}
    if soz:
        fm["soz"] = soz
    return note_create(vault, rel, f"# {title}\n\n{body}\n", frontmatter=fm, allow_similar=True, log_daily=False)


def _paths(vault):
    return [h["rel_path"] for h in search_notes(vault, QUERY, project="demo", limit=8)]


@pytest.mark.parametrize(
    ("soz", "label"),
    [("eleven-karar", "Eleven'ın kararı"), ("eleven-fikir", "Eleven'ın fikri"), ("ajan", "ajanın çıkarımı"), ("", "")],
)
def test_context_pack_and_hook_show_whose_word_it_is(vault, soz, label):
    _note(vault, OLD, "Kapak görseli 1280x720 piksel.", soz=soz)
    heading = "### [[Projeler/demo/Kapak-Eski]] (Kapak Görseli Boyutu)" + (f" · {label}" if label else "") + "\n"

    ctx = build_query_context(vault, QUERY, project="demo")
    assert heading in ctx["text"]
    assert ctx["hits"][0].get("soz", "") == soz
    assert heading in build_context_pack(vault, QUERY, project="demo")["markdown"]
    res = handle_user_prompt(vault, {"session_id": "s", "cwd": str(vault / "Projeler" / "demo"), "prompt": QUERY})
    assert heading in res["hookSpecificOutput"]["additionalContext"]


def test_unknown_value_is_refused_but_old_hand_written_one_does_not_block_edits(vault):
    with pytest.raises(ValueError, match="soz must be one of"):
        _note(vault, OLD, "Kapak görseli 1280x720 piksel.", soz="kesin")
    _note(vault, OLD, "Kapak görseli 1280x720 piksel.")
    cur = note_read(vault, OLD)
    with pytest.raises(ValueError, match="soz must be one of"):
        note_edit(vault, OLD, expected_hash=cur["sha256"], frontmatter_updates={"soz": "kesin"})
    assert note_read(vault, OLD)["sha256"] == cur["sha256"]

    path = vault / OLD
    path.write_text(path.read_text(encoding="utf-8").replace("type: decision", "type: decision\nsoz: kesin"), encoding="utf-8")
    note_edit(vault, OLD, expected_hash=note_read(vault, OLD)["sha256"], append="Ek satır.")
    assert "Eleven" not in build_query_context(vault, QUERY, project="demo")["text"]
    assert any("`soz` alanı tanınmayan not" in a and OLD in a for a in doctor(vault, home=vault.parent)["advice"])


@pytest.mark.parametrize("explicit", [True, False])
@pytest.mark.parametrize(
    ("old", "new", "hidden"),
    [
        ("eleven-karar", "ajan", False),
        ("eleven-karar", "eleven-fikir", False),
        ("eleven-karar", "", False),
        ("eleven-karar", "eleven-karar", True),
        ("eleven-fikir", "ajan", True),
        ("ajan", "", True),
        ("", "", True),
    ],
)
def test_only_a_new_decision_of_the_owner_hides_the_owners_decision(vault, old, new, hidden, explicit):
    _note(vault, OLD, "Kapak görseli 1280x720 piksel.", soz=old)
    extra = {"yerine": ["[[Projeler/demo/Kapak-Eski]]"]} if explicit else {}
    res = _note(vault, NEW, "Kapak görseli 1920x1080 piksel.", soz=new, date="2026-12-05", **extra)

    assert (OLD not in _paths(vault)) is hidden
    assert NEW in _paths(vault)
    assert ("← eskisi" in build_query_context(vault, QUERY, project="demo")["text"]) is hidden
    assert ("soz_warning" in res) is (explicit and not hidden)
    if explicit and not hidden:
        assert OLD in res["soz_warning"]
        assert any("yerine geçemez" in a and OLD in a for a in doctor(vault, home=vault.parent)["advice"])
        cur = note_read(vault, NEW)
        fixed = note_edit(vault, NEW, expected_hash=cur["sha256"], frontmatter_updates={"soz": "eleven-karar"})
        assert "soz_warning" not in fixed
        assert OLD not in _paths(vault)


@pytest.mark.parametrize(("newer", "first"), [("ajan", OLD), ("eleven-karar", NEW)])
def test_recency_does_not_lift_an_agent_note_over_the_owners_decision(vault, newer, first):
    _note(vault, OLD, "Kapak görseli boyutu 1280x720 piksel.", soz="eleven-karar", title="Kapak Görseli Boyutu A")
    _note(vault, NEW, "Kapak görseli boyutu 1920x1080 piksel.", soz=newer, title="Kapak Görseli Boyutu B", date="2026-12-05")
    assert _paths(vault)[0] == first


def test_learn_labels_new_notes_and_marks_a_differing_addition(vault):
    created = write_learning(vault, "FBX Ölçeği", "FBX All seç.", soz="eleven-karar")
    assert note_read(vault, created["path"])["frontmatter"]["soz"] == "eleven-karar"
    write_learning(vault, "FBX Ölçeği", "Birim metre olmalı.", soz="ajan")
    write_learning(vault, "FBX Ölçeği", "Etiketsiz ek.")
    write_learning(vault, "FBX Ölçeği", "Eleven'dan ek.", soz="eleven-karar")
    note = note_read(vault, created["path"])
    assert note["frontmatter"]["soz"] == "eleven-karar"
    assert "Birim metre olmalı.\n\n- Söz: ajanın çıkarımı" in note["body"]
    assert "Etiketsiz ek.\n\n- Söz: belirtilmedi" in note["body"]
    assert note["body"].count("- Söz:") == 2


def test_cli_and_mcp_accept_soz(vault, capsys):
    base = ["--vault", str(vault)]
    assert main([*base, "note-create", OLD, "--content", "# Kapak Görseli Boyutu\n\n1280x720", "--soz", "eleven-fikir"]) == 0
    assert main([*base, "learn", "FBX Ölçeği", "FBX All seç.", "--soz", "ajan"]) == 0
    capsys.readouterr()
    assert note_read(vault, OLD)["frontmatter"]["soz"] == "eleven-fikir"
    assert note_read(vault, "Bilgi/Kavramlar/fbx-olcegi.md")["frontmatter"]["soz"] == "ajan"

    server = BrainMcpServer(vault, project="demo")
    server._call_tool("brain_note_create", {"path": NEW, "content": "# Işık Ayarı\n\nGün batımı.", "soz": "eleven-karar"})
    assert note_read(vault, NEW)["frontmatter"]["soz"] == "eleven-karar"
    concise = server._call_tool("brain_context", {"query": "ışık ayarı gün batımı", "response_format": "concise"})
    assert concise["notes"][0]["soz"] == "eleven-karar"


def test_tidy_up_never_retires_the_owners_decision_for_an_agent_note(vault, tmp_path):
    _note(vault, OLD, "Kapak görseli 1280x720 piksel.", soz="eleven-karar")
    _note(vault, NEW, "Kapak görseli 1920x1080 piksel.", soz="ajan", date="2026-12-05")
    plan = tmp_path / "plan.json"
    item = {"action": "eskit", "target": OLD, "new": NEW, "reason": "yeni", "quote": "1920x1080 piksel"}
    plan.write_text(json.dumps({"project": "demo", "items": [item]}), encoding="utf-8")

    res = dream_apply(vault, plan, project="demo")
    assert res["applied"] == [] and res["skipped"][0]["reason"] == "eleven_karari"
    assert note_read(vault, OLD)["frontmatter"].get("validity") != "rejected"
    assert "yerine" not in note_read(vault, NEW)["frontmatter"]


def test_mining_calls_it_the_owners_word_only_when_the_owner_typed_it(vault, tmp_path):
    transcript = tmp_path / "t.jsonl"
    entries = []
    for i in range(6):
        entries.append({"type": "user", "message": {"role": "user", "content": f"Kapak hep 1920x1080 olsun {i}"}})
        entries.append({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": f"Fontu Inter yaptım {i}"}]}})
    transcript.write_text("\n".join(json.dumps(e) for e in entries), encoding="utf-8")
    job = enqueue_mining_job(vault, {"session_id": "m", "cwd": str(vault / "Projeler" / "demo"), "transcript_path": str(transcript)})
    prepared = mine_prepare(vault, client="claude", pick_next=True)
    assert prepared["status"] == "OK", job
    base = {"kind": "decision", "confidence": "high", "soz": "eleven-karar"}
    out = tmp_path / "out.json"
    out.write_text(
        json.dumps(
            [
                {**base, "title": "Kapak çözünürlüğü", "body": "Kapak 1920x1080.", "evidence": "hep 1920x1080 olsun 1"},
                {**base, "title": "Yazı tipi seçimi", "body": "Arayüzde Inter.", "evidence": "Fontu Inter yaptım 2"},
            ]
        ),
        encoding="utf-8",
    )
    res = mine_apply(vault, job_id=prepared["job"]["job_id"], file_path=out, client="claude")
    assert res["soz_lowered"] == ["Yazı tipi seçimi"]
    assert [note_read(vault, p)["frontmatter"]["soz"] for p in res["created"]] == ["eleven-karar", "ajan"]


def test_doctor_counts_whose_word_and_summary_shows_it(vault):
    _note(vault, OLD, "Kapak görseli 1280x720 piksel.", soz="eleven-karar")
    _note(vault, NEW, "Işık gün batımı.", title="Işık Ayarı")
    sync_vault(vault)
    result = doctor(vault, home=vault.parent)
    assert result["index"]["soz"] == {"eleven-karar": 1, "eleven-fikir": 0, "ajan": 0, "belirtilmedi": 1}
    assert "1 Eleven kararı, 0 Eleven fikri, 0 ajan çıkarımı, 1 belirtilmemiş" in format_doctor_summary(result)
