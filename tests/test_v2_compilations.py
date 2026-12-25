from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.install import SKILLS, render_skill
from brain_eleven.runtime.retrieval_eval import (
    check_retrieval_gate,
    run_retrieval_eval,
)
from brain_eleven.vault import (
    compile_apply,
    compile_candidates,
    compile_prepare,
    doctor,
    init_vault,
    note_create,
    note_edit,
    note_read,
    search_notes,
)
from brain_eleven.vault.writer import NoteConflictError


def _setup_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state_dir = tmp_path / "state"
    vault = tmp_path / "vault"
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(state_dir))
    init_vault(vault)
    return vault


def test_compile_candidates_by_tag_alias_cluster_and_doctor_top5(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    et_cur = note_read(vault, "Bilgi/Etiketler.md")
    note_edit(
        vault,
        "Bilgi/Etiketler.md",
        expected_hash=et_cur["sha256"],
        body="# Etiketler\n- roblox-ui ← ui, arayuz\n",
    )

    # 8 lessons alternating canonical/alias tags for G21 + G23 candidate detection
    for i in range(8):
        tag_used = "ui" if i % 2 == 0 else "roblox-ui"
        note_create(
            vault,
            f"Bilgi/Kavramlar/UI-Ders-{i}.md",
            f"UI düzeni dersi numara {i} için benzersiz kural #{i}.\n",
            frontmatter={
                "title": f"UI Ders {i}",
                "type": "learning",
                "scope": "global",
                "tags": [tag_used],
            },
            allow_similar=True,
        )

    # Create a separate link cluster of 3 lessons without shared tag (min_lessons=3 test)
    note_create(
        vault,
        "Bilgi/Kavramlar/Kume-Hub.md",
        "Merkez küme dersi [[Kume-Yaprak-1]] ve [[Kume-Yaprak-2]].\n",
        frontmatter={"title": "Küme Hub", "type": "learning", "scope": "global", "tags": ["a-tag"]},
        allow_similar=True,
    )
    note_create(
        vault,
        "Bilgi/Kavramlar/Kume-Yaprak-1.md",
        "Yaprak 1 dersi [[Kume-Hub]] bağlantılı.\n",
        frontmatter={"title": "Küme Yaprak 1", "type": "learning", "scope": "global", "tags": ["b-tag"]},
        allow_similar=True,
    )
    note_create(
        vault,
        "Bilgi/Kavramlar/Kume-Yaprak-2.md",
        "Yaprak 2 dersi [[Kume-Hub]] bağlantılı.\n",
        frontmatter={"title": "Küme Yaprak 2", "type": "learning", "scope": "global", "tags": ["c-tag"]},
        allow_similar=True,
    )

    cands_default = compile_candidates(vault)
    assert cands_default["count"] >= 1
    assert cands_default["candidates"][0]["kind"] == "tag"
    assert cands_default["candidates"][0]["key"] == "roblox-ui"
    assert cands_default["candidates"][0]["count"] == 8

    # doctor reports top 5 default candidates (>=8 lessons)
    diag = doctor(vault, home=tmp_path)
    assert diag["quality"]["compilation_candidates_count"] >= 1
    assert len(diag["quality"]["compilation_candidates"]) <= 5
    assert any("compile-candidates" in adv for adv in diag["advice"])

    # Cluster detection with min_lessons=3
    cands_3 = compile_candidates(vault, min_lessons=3)
    assert any(c["kind"] == "cluster" and c["count"] == 3 for c in cands_3["candidates"])


def test_compile_prepare_respects_token_cap_and_drops_oldest_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    created_paths: list[Path] = []
    for i in range(4):
        res = note_create(
            vault,
            f"Bilgi/Kavramlar/Ag-Ders-{i}.md",
            ("Ağ zaman aşımı kontrol kuralı maddesi. " * 12) + f" sırası {i}.\n",
            frontmatter={
                "title": f"Ağ Ders {i}",
                "type": "learning",
                "scope": "global",
                "tags": ["ag"],
            },
            allow_similar=True,
        )
        p = vault / res["path"]
        created_paths.append(p)
        # Explicit strictly increasing mtimes so oldest=0, newest=3
        ts = 1_700_000_000 + i * 100
        os.utime(p, (ts, ts))

    prep = compile_prepare(vault, tag="ag", token_cap=450)
    assert prep["used_tokens"] <= 450
    assert len(prep["included"]) >= 1
    assert len(prep["omitted"]) >= 1
    # Included must be newest, omitted must contain the oldest (Ag-Ders-0)
    assert prep["included"][0]["rel_path"] == "Bilgi/Kavramlar/Ag-Ders-3.md"
    omitted_paths = [o["rel_path"] for o in prep["omitted"]]
    assert "Bilgi/Kavramlar/Ag-Ders-0.md" in omitted_paths


def test_compile_apply_validation_reapply_conflict_and_ranking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    d1 = note_create(
        vault,
        "Bilgi/Kavramlar/Cache-1.md",
        "Önbellek TTL 60 saniye olmalıdır ve benzersiz_anahtar_derle kullanır.\n",
        frontmatter={"title": "Cache Dersi 1", "type": "learning", "scope": "global", "tags": ["cache"]},
        allow_similar=True,
    )
    d2 = note_create(
        vault,
        "Bilgi/Kavramlar/Cache-2.md",
        "Önbellek geçersiz kılma benzersiz_anahtar_derle olayında tetiklenir.\n",
        frontmatter={"title": "Cache Dersi 2", "type": "learning", "scope": "global", "tags": ["cache"]},
        allow_similar=True,
    )
    note_create(
        vault,
        "Projeler/Beta/GizliDers.md",
        "Beta projesine özel ders.\n",
        frontmatter={"title": "Beta Gizli", "type": "learning", "project": "Beta", "tags": ["cache"]},
        allow_similar=True,
    )

    draft = tmp_path / "draft.md"

    # 1. Refuses missing/non-existent source
    draft.write_text(
        "---\ntitle: Cache Derlemesi\nsources:\n  - \"[[Olmayan-Ders]]\"\n---\n\n- Kural [[Olmayan-Ders]]\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        compile_apply(vault, tag="cache", file_path=draft)

    # 2. Refuses out-of-scope source
    draft.write_text(
        "---\ntitle: Cache Derlemesi\nsources:\n  - \"[[Projeler/Beta/GizliDers]]\"\n---\n\n- Kural [[Projeler/Beta/GizliDers]]\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        compile_apply(vault, tag="cache", file_path=draft, project="Alpha")

    # 3. Refuses body missing wikilinks to listed source
    draft.write_text(
        "---\ntitle: Cache Derlemesi\nsources:\n  - \"[[Bilgi/Kavramlar/Cache-1]]\"\n  - \"[[Bilgi/Kavramlar/Cache-2]]\"\n---\n\n"
        "- [ ] Kural 1: [[Bilgi/Kavramlar/Cache-1]]\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        compile_apply(vault, tag="cache", file_path=draft)

    # 4. Valid apply creates compilation + sets compiled_into on sources + logs daily
    draft.write_text(
        "---\ntitle: Cache Stratejisi Derlemesi\nsources:\n  - \"[[Bilgi/Kavramlar/Cache-1]]\"\n  - \"[[Bilgi/Kavramlar/Cache-2]]\"\n---\n\n"
        "- [ ] TTL 60sn ayarla ve benzersiz_anahtar_derle kullan: [[Bilgi/Kavramlar/Cache-1]]\n"
        "- [ ] Olayda geçersiz kıl: [[Bilgi/Kavramlar/Cache-2]]\n",
        encoding="utf-8",
    )
    applied = compile_apply(vault, tag="cache", file_path=draft)
    assert applied["status"] == "CREATED"
    assert applied["path"] == "Bilgi/Derlemeler/cache.md"
    assert set(applied["updated_sources"]) == {"Bilgi/Kavramlar/Cache-1.md", "Bilgi/Kavramlar/Cache-2.md"}
    assert applied["skipped_conflicts"] == []

    c1_after = note_read(vault, d1["path"])
    assert c1_after["frontmatter"]["compiled_into"] == "[[Bilgi/Derlemeler/cache]]"
    comp_note = note_read(vault, applied["path"])
    assert comp_note["frontmatter"]["type"] == "compilation"

    # 5. Ranking: compilation ranks #1 above covered lessons, lessons stay searchable
    hits = search_notes(vault, "benzersiz_anahtar_derle Cache Dersi", limit=5)
    hit_paths = [h["rel_path"] for h in hits]
    assert hit_paths[0] == "Bilgi/Derlemeler/cache.md"
    assert "Bilgi/Kavramlar/Cache-1.md" in hit_paths

    # 6. Conflict skip on source update during re-apply + source merge
    d3 = note_create(
        vault,
        "Bilgi/Kavramlar/Cache-3.md",
        "Üçüncü cache dersi benzersiz_anahtar_derle.\n",
        frontmatter={"title": "Cache Dersi 3", "type": "learning", "scope": "global", "tags": ["cache"]},
        allow_similar=True,
    )
    draft2 = tmp_path / "draft2.md"
    draft2.write_text(
        "---\ntitle: Cache Stratejisi Derlemesi\nsources:\n  - \"[[Bilgi/Kavramlar/Cache-3]]\"\n---\n\n"
        "- [ ] TTL ve yeni kural: [[Bilgi/Kavramlar/Cache-3]]\n",
        encoding="utf-8",
    )
    from brain_eleven.vault import compilations as comp_mod

    real_note_edit = comp_mod.note_edit

    def _conflict_on_d3(v, rel_path, **kwargs):
        if rel_path == d3["path"]:
            raise NoteConflictError("exp", "act", rel_path)
        return real_note_edit(v, rel_path, **kwargs)

    monkeypatch.setattr(comp_mod, "note_edit", _conflict_on_d3)
    reapplied = compile_apply(vault, tag="cache", file_path=draft2)
    monkeypatch.setattr(comp_mod, "note_edit", real_note_edit)

    assert reapplied["status"] == "UPDATED"
    assert d3["path"] in reapplied["skipped_conflicts"]
    assert "[[Bilgi/Kavramlar/Cache-1]]" in reapplied["sources"]
    assert "[[Bilgi/Kavramlar/Cache-3]]" in reapplied["sources"]
    # Conflicted lesson was NOT overwritten
    assert "compiled_into" not in note_read(vault, d3["path"])["frontmatter"]

    # CLI contract & beyin-derle skill check
    assert "beyin-derle" in SKILLS
    rendered = render_skill("beyin-derle", vault)
    assert str(vault.resolve()) in rendered
    assert "compile-candidates" in rendered

    capsys.readouterr()
    assert main(["--vault", str(vault), "contract", "--json"]) == 0
    cmds = {c["name"]: c for c in json.loads(capsys.readouterr().out)["commands"]}
    for name in ("compile-candidates", "compile-prepare", "compile-apply"):
        assert name in cmds


def test_g23_retrieval_gate_with_compilation_fixture_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "eval_state"))
    repo_root = Path(__file__).resolve().parents[1]
    fixture_vault = repo_root / "evals" / "retrieval" / "fixture_vault"
    report = run_retrieval_eval(vault=fixture_vault, case_set="fixture")
    failures = check_retrieval_gate(report)
    assert failures == [], f"Retrieval gate failed: {failures}"
    # Verify fixture compilation cases actually ranked top-1 in context
    ctx = report["sets"]["fixture"]["context"]
    assert ctx["hit_at_3"] >= 0.99


def test_untitled_draft_and_a_source_that_cannot_be_edited(tmp_path, monkeypatch):
    vault = _setup_vault(tmp_path, monkeypatch)
    rels = [f"Bilgi/Kavramlar/Kaynak-{i}.md" for i in range(2)]
    for i, rel in enumerate(rels):
        note_create(vault, rel, f"Kaynak {i} metni.\n", frontmatter={"title": f"Kaynak {i}", "type": "learning", "scope": "global", "tags": ["cache"]}, allow_similar=True)
    first = vault / rels[0]
    first.write_text(first.read_text(encoding="utf-8").replace("---\n", "---\ncompiled_into: {a: 1}\n", 1), encoding="utf-8")
    draft = tmp_path / "draft.md"
    links = [f"[[{rel[:-3]}]]" for rel in rels]
    draft.write_text("---\nsources:\n" + "".join(f'  - "{x}"\n' for x in links) + "---\n\n- " + " ".join(links) + "\n", encoding="utf-8")
    res = compile_apply(vault, tag="cache", file_path=draft)
    assert res["skipped_conflicts"] == rels[:1] and res["updated_sources"] == rels[1:]
    assert note_read(vault, res["path"])["frontmatter"]["title"] == f"{res['tag']} Derlemesi"
