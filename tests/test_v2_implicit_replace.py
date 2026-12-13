"""B14: a same-title note in the same folder with a newer frontmatter date hides the older version."""

from __future__ import annotations

import pytest

from brain_eleven.vault import build_query_context, init_vault, search_notes
from brain_eleven.vault import index as index_mod
from brain_eleven.vault.hooks import handle_user_prompt
from brain_eleven.vault.index import sync_vault


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)


def _note(vault, rel, body, *, date=None, note_type="decision", title="Kapak Görseli Boyutu"):
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    fm = [f"title: {title}", f"type: {note_type}", "project: demo"]
    if date:
        fm.append(f"updated_at: {date}")
    path.write_text("---\n" + "\n".join(fm) + f"\n---\n# {title}\n\n{body}\n", encoding="utf-8")


def _vault(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    return vault


def _paths(vault, query="kapak gorseli boyutu piksel"):
    return [h["rel_path"] for h in search_notes(vault, query, project="demo", limit=8)]


def test_older_same_title_note_is_hidden_and_context_points_to_it(tmp_path):
    vault = _vault(tmp_path)
    _note(vault, "Projeler/demo/Kararlar/Kapak-Eski.md", "Kapak görseli 1280x720 piksel.", date="2026-10-06T10:00:00+00:00")
    _note(vault, "Projeler/demo/Kararlar/Kapak-Yeni.md", "Kapak görseli artık 1920x1080 piksel.", date="2026-12-05T10:00:00+00:00")
    sync_vault(vault)

    paths = _paths(vault)
    assert "Projeler/demo/Kararlar/Kapak-Yeni.md" in paths
    assert "Projeler/demo/Kararlar/Kapak-Eski.md" not in paths

    text = build_query_context(vault, "kapak gorseli boyutu piksel", project="demo")["text"]
    assert "← eskisi: [[Projeler/demo/Kararlar/Kapak-Eski]]" in text
    assert "1280x720" not in text

    res = handle_user_prompt(
        vault, {"session_id": "b14", "cwd": str(vault / "Projeler" / "demo"), "prompt": "kapak gorseli boyutu kac piksel"}
    )
    hook_text = (res.get("hookSpecificOutput") or {}).get("additionalContext", "")
    assert "1920x1080" in hook_text and "1280x720" not in hook_text


@pytest.mark.parametrize(
    "eski_rel, eski_date, yeni_date",
    [
        ("Projeler/demo/Baska/Kapak-Eski.md", "2026-10-06", "2026-12-05"),  # other folder
        ("Projeler/demo/Kararlar/Kapak-Eski.md", None, "2026-12-05"),  # no frontmatter date
        ("Projeler/demo/Kararlar/Kapak-Eski.md", "2026-12-05", "2026-12-05"),  # same date: no order
    ],
)
def test_both_versions_stay_when_the_rule_does_not_apply(tmp_path, eski_rel, eski_date, yeni_date):
    vault = _vault(tmp_path)
    _note(vault, eski_rel, "Kapak görseli 1280x720 piksel.", date=eski_date)
    _note(vault, "Projeler/demo/Kararlar/Kapak-Yeni.md", "Kapak görseli artık 1920x1080 piksel.", date=yeni_date)
    sync_vault(vault)
    paths = _paths(vault)
    assert eski_rel in paths and "Projeler/demo/Kararlar/Kapak-Yeni.md" in paths


def test_receipts_and_disabled_flag_hide_nothing(tmp_path, monkeypatch):
    vault = _vault(tmp_path)
    _note(vault, "Projeler/demo/Kararlar/Kapak-Eski.md", "Kapak görseli 1280x720 piksel.", date="2026-10-06", note_type="receipt")
    _note(vault, "Projeler/demo/Kararlar/Kapak-Yeni.md", "Kapak görseli artık 1920x1080 piksel.", date="2026-12-05", note_type="receipt")
    _note(vault, "Projeler/demo/Notlar/A.md", "Kapak görseli 1280x720 piksel.", date="2026-10-06", title="Kapak Notu")
    _note(vault, "Projeler/demo/Notlar/B.md", "Kapak görseli 1920x1080 piksel.", date="2026-12-05", title="Kapak Notu")
    sync_vault(vault)
    assert {"Projeler/demo/Kararlar/Kapak-Eski.md", "Projeler/demo/Kararlar/Kapak-Yeni.md"} <= set(_paths(vault))
    assert "Projeler/demo/Notlar/A.md" not in _paths(vault)

    monkeypatch.setattr(index_mod, "IMPLICIT_REPLACE", False)
    assert "Projeler/demo/Notlar/A.md" in _paths(vault)
