"""B3b: a project's tied standards are told apart by the prompt's overlap with the card body."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain_eleven.runtime import standard_eval as se
from brain_eleven.vault.index import sync_vault
from brain_eleven.vault.hooks import _tied_standard_for_prompt, handle_user_prompt
from brain_eleven.vault.search_text import meaningful_tokens


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


def _vault(tmp_path: Path) -> Path:
    dst = tmp_path / "kasa"
    se._prepare_vault(dst, se.DEFAULT_FIXTURE_VAULT, se.DEFAULT_STANDARD_OVERLAY, "full")  # full: project note has no tags, so a tie
    sync_vault(dst)
    return dst


def _ctx(vault: Path, prompt: str, sid: str) -> str:
    res = handle_user_prompt(vault, {"session_id": sid, "cwd": str(vault / "Projeler" / "roblox-ui"), "prompt": prompt})
    return str((res.get("hookSpecificOutput") or {}).get("additionalContext") or "")


def test_tied_project_standards_pick_card_by_body_overlap(tmp_path):
    vault = _vault(tmp_path)
    # full overlay: roblox-ui has two standards with the same match score; the words are in roblox-sahne's body only
    item = _tied_standard_for_prompt(vault, "roblox-ui", meaningful_tokens("ayarlar menüsündeki yazıların kontrastını iyileştir"))
    assert item is not None and item["slug"] == "roblox-sahne"
    out = _ctx(vault, "mağaza paneline yeni satın al düğmesi ekle, dokunma alanı küçük kalmasın", "tie-1")
    assert "## Standart Özü (roblox-sahne)" in out
    assert "48 piksel" in out


def test_tie_ignores_card_heading_short_words_and_equal_overlap(tmp_path):
    vault = _vault(tmp_path)
    # "ui" only appears in the card's H1 heading and is too short: no standard
    assert _tied_standard_for_prompt(vault, "roblox-ui", meaningful_tokens("ui testlerini çalıştıran CI dosyasını düzelt")) is None
    out = _ctx(vault, "ui testlerini çalıştıran CI dosyasını düzelt", "tie-2")
    assert "Standart Özü" not in out
    # one word from each card: equal overlap stays silent
    assert _tied_standard_for_prompt(vault, "roblox-ui", meaningful_tokens("kontrast ve poligon")) is None
    # no project, or a project without a tie: nothing
    assert _tied_standard_for_prompt(vault, None, meaningful_tokens("kontrast oranı")) is None
    assert _tied_standard_for_prompt(vault, "ai-tv", meaningful_tokens("kontrast oranı")) is None
