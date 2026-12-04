from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.retrieval_eval import (
    check_retrieval_gate,
    run_retrieval_eval,
)
from brain_eleven.vault import (
    canonicalize_tags,
    doctor,
    init_vault,
    load_tag_dictionary,
    note_create,
    note_edit,
    note_read,
)
from brain_eleven.vault.writer import NoteConflictError


def _setup_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state_dir = tmp_path / "state"
    vault = tmp_path / "vault"
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(state_dir))
    init_vault(vault)
    return vault


def _write_dictionary(vault: Path, body_lines: list[str]) -> None:
    rel_path = "Bilgi/Etiketler.md"
    existing = note_read(vault, rel_path)
    body = "\n".join(body_lines) + "\n"
    note_edit(
        vault,
        rel_path,
        body=body,
        expected_hash=existing["sha256"],
    )


def _run_cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, dict]:
    rc = main(argv)
    out = capsys.readouterr().out.strip()
    return rc, json.loads(out)


def test_tag_dictionary_parsing_and_canonicalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    _write_dictionary(
        vault,
        [
            "# Etiketler",
            "- oyun ← game, games, oyunlar",
            "- iletişim <- iletisim, #İLETİŞİM, Işık",
            "- veritabanı ← db, postgres",
        ],
    )

    loaded = load_tag_dictionary(vault)
    assert loaded["exists"] is True
    assert "oyun" in loaded["canonical_aliases"]
    assert "iletişim" in loaded["canonical_aliases"]
    assert "veritabanı" in loaded["canonical_aliases"]

    canon = canonicalize_tags(
        vault,
        ["#Games", "#İLETİŞİM", "IŞIK", "#ÖzelEtiket", "DB", "oyunlar", ""],
    )
    assert canon == ["oyun", "iletişim", "özeletiket", "veritabanı"]


def test_note_create_and_edit_canonicalize_frontmatter_tags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    _write_dictionary(
        vault,
        [
            "- oyun ← game, games, oyunlar",
            "- hata-yönetimi ← error-handling, bugfix",
        ],
    )

    created = note_create(
        vault,
        "Bilgi/Oyun-Mekanigi.md",
        "Temel döngü notu.\n",
        frontmatter={
            "title": "Oyun Mekaniği",
            "type": "knowledge",
            "scope": "global",
            "tags": ["#GAMES", "Oyunlar", "Özel"],
        },
    )
    rel_path = created["path"]
    after_create = note_read(vault, rel_path)
    assert after_create["frontmatter"]["tags"] == ["oyun", "özel"]

    edited = note_edit(
        vault,
        rel_path,
        frontmatter_updates={"tags": ["Error-Handling", "#game", "yeni"]},
        expected_hash=after_create["sha256"],
    )
    after_edit = note_read(vault, rel_path)
    assert edited["sha256"] == after_edit["sha256"]
    assert after_edit["frontmatter"]["tags"] == ["hata-yönetimi", "oyun", "yeni"]


def test_context_and_context_pack_alias_aware_tag_filtering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    _write_dictionary(
        vault,
        [
            "- oyun ← game, games, oyunlar",
            "- performans ← perf, speed",
        ],
    )

    note_create(
        vault,
        "Bilgi/Performans-Notu.md",
        "Kare hızı bütçesi 16ms altında kalmalı.\n",
        frontmatter={
            "title": "Performans Notu",
            "type": "knowledge",
            "scope": "global",
            "tags": ["#perf"],
        },
    )
    note_create(
        vault,
        "Bilgi/Diger-Not.md",
        "Farklı etiketli not.\n",
        frontmatter={
            "title": "Diğer Not",
            "type": "knowledge",
            "scope": "global",
            "tags": ["oyun"],
        },
    )

    rc, ctx_out = _run_cli(
        [
            "--vault",
            str(vault),
            "context",
            "kare hızı",
            "--tag",
            "speed",
        ],
        capsys,
    )
    assert rc == 0
    ctx_paths = [item["rel_path"] for item in ctx_out.get("hits", [])]
    assert "Bilgi/Performans-Notu.md" in ctx_paths
    assert "Bilgi/Diger-Not.md" not in ctx_paths

    rc2, pack_out = _run_cli(
        [
            "--vault",
            str(vault),
            "context-pack",
            "--task",
            "kare hızı",
            "--tag",
            "speed",
            "--json",
        ],
        capsys,
    )
    assert rc2 == 0
    assert "Performans Notu" in pack_out["markdown"]
    assert "Diğer Not" not in pack_out["markdown"]


def test_tags_cli_and_doctor_unknown_tag_suggestions_and_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    _write_dictionary(
        vault,
        [
            "- oyun ← game, games",
            "- test ← tests, testing",
        ],
    )

    raw_note = vault / "Bilgi" / "Eski-Not.md"
    raw_note.write_text(
        "---\n"
        "id: eski-not\n"
        "title: Eski Not\n"
        "type: knowledge\n"
        "scope: global\n"
        "tags: [oyn, games]\n"
        "---\n\n"
        "Eski not gövdesi.\n",
        encoding="utf-8",
    )

    rc, tags_out = _run_cli(["--vault", str(vault), "tags", "--json"], capsys)
    assert rc == 0
    assert tags_out["dictionary_exists"] is True
    unknown_map = {item["tag"]: item for item in tags_out["unknown"]}
    assert "oyn" in unknown_map
    assert unknown_map["oyn"]["suggestion"] == "oyun"
    assert "games" in unknown_map

    diag = doctor(vault, fix_tags=False)
    assert diag["quality"]["unknown_tags_count"] >= 2
    assert any(
        item["tag"] == "oyn" and item["suggestion"] == "oyun"
        for item in diag["quality"]["unknown_tags"]
    )
    assert any("etiket" in adv.lower() or "fix-tags" in adv.lower() for adv in diag["advice"])

    rc_doc, doc_fixed = _run_cli(
        ["--vault", str(vault), "doctor", "--home", str(tmp_path), "--fix-tags"],
        capsys,
    )
    assert rc_doc in (0, 1)
    assert "tags_fixed" in doc_fixed
    assert any(
        item["path"] == "Bilgi/Eski-Not.md"
        for item in doc_fixed["tags_fixed"]["updated"]
    )
    fixed_note = note_read(vault, "Bilgi/Eski-Not.md")
    assert fixed_note["frontmatter"]["tags"] == ["oyn", "oyun"]


def test_fix_vault_tags_handles_concurrent_conflict_safely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    _write_dictionary(vault, ["- oyun ← games"])

    raw_note = vault / "Bilgi" / "Cakisan.md"
    raw_note.write_text(
        "---\n"
        "id: cakisan\n"
        "title: Çakışan\n"
        "type: knowledge\n"
        "scope: global\n"
        "tags: [games]\n"
        "---\n\n"
        "İlk içerik.\n",
        encoding="utf-8",
    )

    from brain_eleven.vault import tags as tags_mod

    original_note_edit = tags_mod.note_edit

    def _conflicting_edit(*args, **kwargs):
        raise NoteConflictError("expected", "actual", "Bilgi/Cakisan.md")

    monkeypatch.setattr(tags_mod, "note_edit", _conflicting_edit)
    res = tags_mod.fix_vault_tags(vault)
    monkeypatch.setattr(tags_mod, "note_edit", original_note_edit)

    assert "Bilgi/Cakisan.md" in res["conflicts"]
    assert res["updated"] == []
    assert "tags: [games]" in raw_note.read_text(encoding="utf-8")


def test_contract_lists_tags_and_doctor_fix_tags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    rc, contract = _run_cli(["--vault", str(vault), "contract", "--json"], capsys)
    assert rc == 0
    commands = {cmd["name"]: cmd for cmd in contract["commands"]}
    assert "tags" in commands
    assert "--fix-tags" in commands["doctor"]["flags"]


def test_g21_retrieval_gate_matches_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "eval_state"))
    repo_root = Path(__file__).resolve().parents[1]
    fixture_vault = repo_root / "evals" / "retrieval" / "fixture_vault"
    report = run_retrieval_eval(vault=fixture_vault, case_set="fixture")
    failures = check_retrieval_gate(report)
    assert failures == [], f"Retrieval gate failed: {failures}"
