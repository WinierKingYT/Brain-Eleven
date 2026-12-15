"""B32: `exam build` freezes real vault questions into a dev/holdout exam outside the vault."""

from __future__ import annotations

import json
from pathlib import Path

from brain_eleven.__main__ import main
from brain_eleven.runtime.exam_build import (
    HOLDOUT_PERCENT,
    build_vault_exam,
    built_exam_path,
    split_for_question,
)
from brain_eleven.vault import init_vault, note_create


def _vault_files(vault: Path) -> dict[str, int]:
    return {str(p.relative_to(vault)): p.stat().st_size for p in vault.rglob("*") if p.is_file()}


def _make_vault(tmp_path: Path) -> Path:
    vault = tmp_path / "kasa"
    init_vault(vault)
    note_create(
        vault,
        "Projeler/Alpha/Karar1.md",
        "# Zıpkın Mekaniği\n\nSu altı çift halat gerginliği hesabı.",
        frontmatter={"title": "Zıpkın Mekaniği", "project": "Alpha", "type": "decision"},
    )
    note_create(
        vault,
        "Projeler/Alpha/Render.md",
        "# Render Kuyruğu\n\nKapak görselleri 1920x1080 olarak kuyruğa girer.",
        frontmatter={"title": "Render Kuyruğu", "project": "Alpha", "type": "decision"},
    )
    note_create(
        vault,
        "Bilgi/Kavramlar/WalNot.md",
        "# SQLite WAL Kilitleme\n\nWAL kipi ve busy_timeout birlikte kullanılır.",
        frontmatter={"title": "SQLite WAL Kilitleme", "type": "learning", "scope": "shared"},
    )
    note_create(
        vault,
        "Bilgi/Sınav/Hafıza-Sınavı.md",
        (
            "# Hafıza Sınavı\n\n"
            "- [Alpha] zıpkın mekaniği çift halat gerginliği → [[Karar1]]\n"
            "- [genel] SQLite WAL busy_timeout kilitleme -> [[Bilgi/Kavramlar/WalNot]]\n"
            "- [Alpha] bu fonksiyonu düzelt lütfen → (sessiz)\n"
            "- [Alpha] kırık linkli soru → [[OlmayanNot]]\n"
        ),
        allow_similar=True,
    )
    note_create(
        vault,
        "Projeler/Alpha/Açık-Sorular.md",
        (
            "# Alpha Açık Sorular\n\n"
            "- [x] 2026-12-01 · claude · kapak görseli hangi boyutta → [[Render]] 1920x1080\n"
            "- [x] 2026-12-02 · claude · neden kuyruk yavaş → bilmiyoruz, ölçülecek\n"
            "- [x] 2026-12-03 · claude · eski karar nerede → [[SilinmisNot]]\n"
            "- [ ] 2026-12-04 · claude · açık kalan soru\n"
            "- [x] 2026-12-05 · claude · Zıpkın mekaniği ÇİFT halat gerginliği → [[Karar1]]\n"
        ),
        frontmatter={"title": "Alpha Açık Sorular", "type": "open_questions", "project": "Alpha", "scope": "project"},
        allow_similar=True,
    )
    return vault


def test_b32_build_collects_real_questions_without_touching_vault(tmp_path):
    vault = _make_vault(tmp_path)
    before = _vault_files(vault)

    res = build_vault_exam(vault)

    assert _vault_files(vault) == before  # the vault itself is never written
    path = built_exam_path(vault)
    assert Path(res["path"]) == path and path.is_file()
    assert not path.resolve().is_relative_to(vault.resolve())

    assert res["by_source"] == {"owner": 3, "answered": 1}
    assert res["active_cases"] == 3 and res["silent_cases"] == 1
    assert res["skipped"] == {
        "owner_stale": 1,
        "answered_no_link": 1,
        "answered_unresolved_link": 1,
        "duplicate_question": 1,  # same question as the owner note, differently cased
    }
    assert res["ready"] is False

    data = json.loads(path.read_text(encoding="utf-8"))
    answered = [c for c in data["cases"] if c["source"] == "answered"]
    assert answered[0]["expected"] == ["Projeler/Alpha/Render.md"]
    assert answered[0]["project"] == "Alpha"
    assert {c["split"] for c in data["cases"]} <= {"dev", "holdout"}


def test_b32_split_is_stable_and_disjoint(tmp_path):
    vault = _make_vault(tmp_path)
    first = json.loads(Path(build_vault_exam(vault)["path"]).read_text(encoding="utf-8"))
    second = json.loads(Path(build_vault_exam(vault)["path"]).read_text(encoding="utf-8"))
    assert [(c["id"], c["split"]) for c in first["cases"]] == [(c["id"], c["split"]) for c in second["cases"]]

    assert split_for_question("Kapak görseli HANGİ boyutta") == split_for_question("kapak  gorseli hangi boyutta")
    questions = [f"soru numarası {i} hakkında" for i in range(2000)]
    holdout = [q for q in questions if split_for_question(q) == "holdout"]
    dev = [q for q in questions if split_for_question(q) == "dev"]
    assert not set(holdout) & set(dev)
    assert abs(len(holdout) / len(questions) * 100 - HOLDOUT_PERCENT) < 4


def test_b32_eval_vault_uses_built_exam_and_reports_missing_notes(tmp_path, capsys):
    vault = _make_vault(tmp_path)

    capsys.readouterr()
    assert main(["--vault", str(vault), "eval-retrieval", "--set", "vault", "--json"]) == 0
    plain = json.loads(capsys.readouterr().out)["sets"]["vault"]
    assert "exam_source" not in plain  # no built exam: the owner-note path, unchanged
    assert plain["context"]["active_query_cases"] == 2

    assert main(["--vault", str(vault), "exam", "build", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["active_cases"] == 3

    assert main(["--vault", str(vault), "eval-retrieval", "--set", "vault", "--json"]) == 0
    built = json.loads(capsys.readouterr().out)["sets"]["vault"]
    assert built["exam_source"] == "built"
    assert built["context"]["active_query_cases"] == 3
    assert built["context"]["silent_cases"] == 1
    assert sum(s["cases_total"] for s in built["by_split"].values()) == 3

    (vault / "Projeler" / "Alpha" / "Render.md").unlink()
    assert main(["--vault", str(vault), "eval-retrieval", "--set", "vault", "--json"]) == 0
    after = json.loads(capsys.readouterr().out)["sets"]["vault"]
    assert after["context"]["active_query_cases"] == 2
    assert len(after["stale_cases"]) == 1
    assert "Render.md" in after["stale_cases"][0]["reason"]


def test_b32_dry_run_and_text_output(tmp_path, capsys):
    vault = _make_vault(tmp_path)
    capsys.readouterr()
    assert main(["--vault", str(vault), "exam", "build", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "Sınav kuruldu: 3 soru" in out
    assert "yeterli: hayır" in out
    assert not built_exam_path(vault).exists()
