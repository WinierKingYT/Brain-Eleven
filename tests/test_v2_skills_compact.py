"""Tests for Stage 5: companion-compact, v2 skill templates, and agent protocol E2E."""

from __future__ import annotations

import json
import re

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.install import SKILLS, SKILL_TEMPLATES, render_skill
from brain_eleven.vault import (
    companion_compact,
    dispatch_hook,
    init_vault,
    note_edit,
    note_read,
    search_notes,
    write_learning,
    write_receipt,
)


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))


def test_companion_compact_verbatim_archive_and_fenced_headings(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)

    # Create 4 dated cards in Last-Session.md; section 1 contains a fenced ## inside code
    ls = note_read(vault, "Companion/Last-Session.md")
    cards = [
        "## 2026-10-01 · ProjeA\nİlk kart eski.\n```md\n## Kod icindeki baslik bolunmemeli\n```\n" + ("detay " * 180),
        "## 2026-10-15 · ProjeA\nİkinci kart eski.\n" + ("uzunluk " * 420),
        "## 2026-12-01 · ProjeA\nÜçüncü kart yeni kalsın.",
        "## 2026-12-02 · ProjeB\nDördüncü kart en yeni kalsın.",
    ]
    note_edit(vault, "Companion/Last-Session.md", expected_hash=ls["sha256"], append="\n\n".join(cards))

    th = note_read(vault, "Companion/Threads.md")
    threads = [
        "## 2026-11-01 · Eski Konu 1\n**Durum:** kapandı\n" + ("aciklama " * 420),
        "## 2026-11-10 · Eski Konu 2\n" + ("takipte " * 120),
        "## 2026-12-02 · Güncel Konu\nAktif takip.",
    ]
    note_edit(vault, "Companion/Threads.md", expected_hash=th["sha256"], append="\n\n".join(threads))

    res = companion_compact(vault, max_chars=3000, keep_sections=2)
    assert res["status"] == "COMPACTED"
    assert res["moved_sections"] >= 3
    assert "Arşiv/Last-Session-2026-10.md" in res["archived_files"]
    assert "Arşiv/Threads-2026-11.md" in res["archived_files"]

    ls_after = note_read(vault, "Companion/Last-Session.md")
    assert "Üçüncü kart yeni kalsın." in ls_after["body"]
    assert "Dördüncü kart en yeni kalsın." in ls_after["body"]
    assert "İlk kart eski." not in ls_after["body"]

    arch_ls = note_read(vault, "Arşiv/Last-Session-2026-10.md")
    assert "## Kod icindeki baslik bolunmemeli" in arch_ls["body"]
    assert "İlk kart eski." in arch_ls["body"]
    assert "İkinci kart eski." in arch_ls["body"]
    assert arch_ls["frontmatter"]["type"] == "archive"

    # Archived content must NOT appear in SessionStart or default search
    ss = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-arch"})
    ctx = ss["hookSpecificOutput"]["additionalContext"]
    assert "İlk kart eski." not in ctx
    assert "Dördüncü kart en yeni kalsın." in ctx
    assert search_notes(vault, "Kod icindeki baslik bolunmemeli", auto_sync=False) == []
    assert len(search_notes(vault, "Kod icindeki baslik bolunmemeli", include_archive=True, auto_sync=False)) == 1


def test_companion_compact_archive_before_prune_crash_safety(tmp_path, monkeypatch):
    vault = tmp_path / "kasa"
    init_vault(vault)
    ls = note_read(vault, "Companion/Last-Session.md")
    cards = [
        "## 2026-11-05 · Eski\n" + ("arsivlenecek " * 260),
        "## 2026-12-01 · Yeni1\nKısa kart 1.",
        "## 2026-12-02 · Yeni2\nKısa kart 2.",
    ]
    note_edit(vault, "Companion/Last-Session.md", expected_hash=ls["sha256"], append="\n\n".join(cards))

    from brain_eleven.vault import compact as compact_mod

    orig_note_edit = compact_mod.note_edit

    def fail_on_source_prune(v, rel_path, **kwargs):
        if rel_path == "Companion/Last-Session.md":
            raise RuntimeError("simulated crash during source prune")
        return orig_note_edit(v, rel_path, **kwargs)

    monkeypatch.setattr(compact_mod, "note_edit", fail_on_source_prune)
    with pytest.raises(RuntimeError, match="simulated crash"):
        companion_compact(vault, max_chars=1200, keep_sections=2)
    monkeypatch.setattr(compact_mod, "note_edit", orig_note_edit)  # undo() would also drop the state folder's isolation

    # Archive ALREADY has the verbatim section and source wasn't corrupted
    arch = note_read(vault, "Arşiv/Last-Session-2026-11.md")
    assert arch["body"].count("## 2026-11-05 · Eski") == 1
    assert "## 2026-11-05 · Eski" in note_read(vault, "Companion/Last-Session.md")["body"]

    # Re-running succeeds idempotently without duplicating the archived section
    res2 = companion_compact(vault, max_chars=1200, keep_sections=2)
    assert res2["status"] == "COMPACTED"
    arch_after = note_read(vault, "Arşiv/Last-Session-2026-11.md")
    assert arch_after["body"].count("## 2026-11-05 · Eski") == 1


def test_v2_skill_templates_rendered_cleanly_without_v1_remnants(tmp_path):
    forbidden = ("MemoryStore", "digest", "decide --", "🔮", "📥", "🧠")
    for name in SKILLS:
        raw = (SKILL_TEMPLATES / name / "SKILL.md").read_text(encoding="utf-8")
        assert set(re.findall(r"{{[A-Z_]+}}", raw)) <= {"{{PYTHON}}", "{{VAULT_PATH}}", "{{REPO_PATH}}"}
        rendered = render_skill(name, tmp_path)
        assert "{{" not in rendered and "}}" not in rendered
        assert str(tmp_path.resolve()) in rendered
        for dead in forbidden:
            assert dead not in rendered, f"Dead v1.5 token {dead!r} found in {name}"


def test_agent_protocol_e2e_session_following_beyin_skill(tmp_path, capsys):
    vault = tmp_path / "kasa"
    assert main(["init-vault", str(vault)]) == 0
    capsys.readouterr()

    proj1 = tmp_path / "ProjeBir"
    proj2 = tmp_path / "ProjeIki"
    proj1.mkdir()
    proj2.mkdir()
    assert main(["--vault", str(vault), "project", "add", str(proj1), "--label", "ProjeBir"]) == 0
    assert main(["--vault", str(vault), "project", "add", str(proj2), "--label", "ProjeIki"]) == 0
    capsys.readouterr()

    # 1. Agent reads Projeler/<proje>/Last-Session.md and writes handoff card via CLI
    assert main(["--vault", str(vault), "note-read", "Projeler/ProjeBir/Last-Session.md"]) == 0
    ls_sha = json.loads(capsys.readouterr().out)["sha256"]
    assert (
        main(
            [
                "--vault",
                str(vault),
                "note-edit",
                "Projeler/ProjeBir/Last-Session.md",
                "--expected-hash",
                ls_sha,
                "--append",
                "## 2026-12-02 · ProjeBir\n- Kalınan yer: Auth token yenileme bitti.\n- Sıradaki: Rate limit ekle.",
            ]
        )
        == 0
    )
    capsys.readouterr()

    # 2. Agent records receipt & general knowledge learning
    r = write_receipt(vault, "Auth token yenileme tamamlandı.", project="ProjeBir", next_step="Rate limit ekle")
    assert r["status"] == "CREATED"
    lr = write_learning(
        vault,
        "Windows SQLite Kapatma",
        "contextlib.closing kullanılmazsa Windows'ta index.sqlite dosyası silinemez.",
        project="ProjeBir",
        tags=["windows", "sqlite"],
    )
    assert lr["status"] == "CREATED"

    # 3. CLI companion-compact runs cleanly
    assert main(["--vault", str(vault), "companion-compact", "--max-chars", "3000"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "UNCHANGED"

    # 4. New session in ProjeBir gets handoff card + receipt; ProjeIki finds the knowledge note via prompt
    ss = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-new-1", "cwd": str(proj1)})
    ctx1 = ss["hookSpecificOutput"]["additionalContext"]
    assert "Auth token yenileme bitti." in ctx1
    assert "Rate limit ekle" in ctx1

    up2 = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-new-2", "cwd": str(proj2), "prompt": "Windows SQLite dosyası silinmiyor neden?"},
    )
    ctx2 = up2["hookSpecificOutput"]["additionalContext"]
    assert "contextlib.closing" in ctx2


def test_stage5_compact_counterexample_fixes(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)

    # CE-04.2: Short card that looks like a substring of an existing archive entry must NOT be skipped
    (vault / "Arşiv" / "Last-Session-2026-09.md").write_text(
        "---\ntitle: Arşiv\ntype: archive\n---\n\n# Arşiv\n\n## 2026-09-01 · Demo\nDone.\nExtra details.\n",
        encoding="utf-8",
    )
    ls = note_read(vault, "Companion/Last-Session.md")
    cards = [
        "## 2026-09-01 · Demo\nDone.",
        "## 2026-10-01 · Fenced\n````markdown\n```python\n## Sahte\n```\n````\n" + ("icerik " * 250),
        "## 2026-12-01 · Aktif1\n" + ("kalacak " * 150),
        "## 2026-12-02 · Aktif2\nSon kart.",
    ]
    note_edit(vault, "Companion/Last-Session.md", expected_hash=ls["sha256"], append="\n\n".join(cards))

    # CE-07: Single ## umbrella + 3 ### cards in Threads.md splits on ###
    th = note_read(vault, "Companion/Threads.md")
    threads = (
        "## Aktif İşler\n\n"
        "### 2026-11-01 · Konu1\n**Durum:** bitti\n```inline```\n" + ("uzun " * 600) + "\n\n"
        "### 2026-12-01 · Konu2\nOrta.\n\n"
        "### 2026-12-02 · Konu3\nYeni.\n"
    )
    note_edit(vault, "Companion/Threads.md", expected_hash=th["sha256"], append=threads)

    res = companion_compact(vault, max_chars=2500, keep_sections=2)
    assert res["status"] == "COMPACTED"
    arch_sep = note_read(vault, "Arşiv/Last-Session-2026-09.md")["body"]
    # Both the earlier longer entry AND the exact short card are preserved as separate sections
    assert arch_sep.count("## 2026-09-01 · Demo") == 2
    assert "## 2026-11-01 · Konu1" in note_read(vault, "Arşiv/Threads-2026-11.md")["body"]

    with pytest.raises(ValueError):
        companion_compact(vault, keep_sections=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        companion_compact(vault, max_chars=True)  # type: ignore[arg-type]
