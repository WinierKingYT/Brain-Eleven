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
    SYNONYM_EXPANSION_WEIGHT,
    dispatch_hook,
    expand_query_tokens,
    init_vault,
    load_synonyms,
    note_create,
    note_edit,
    note_read,
    search_notes,
)


def _setup_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state_dir = tmp_path / "state"
    vault = tmp_path / "vault"
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(state_dir))
    init_vault(vault)
    return vault


def test_builtin_synonyms_load_and_init_vault_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)

    # init creates Bilgi/Eşanlamlılar.md with no active entries, separate from Etiketler.md
    syn_note = vault / "Bilgi" / "Eşanlamlılar.md"
    assert syn_note.is_file()
    syn_read = note_read(vault, "Bilgi/Eşanlamlılar.md")
    assert syn_read["frontmatter"]["type"] == "synonyms"
    assert (vault / "Bilgi" / "Etiketler.md").is_file()

    # Built-in has >= 140 non-empty groups and bidirectional software/game/video terms
    builtin_path = Path(__file__).resolve().parents[1] / "brain_eleven" / "vault" / "synonyms_builtin.txt"
    group_lines = [
        ln.strip()
        for ln in builtin_path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#") and "|" in ln
    ]
    assert len(group_lines) >= 140

    smap = load_synonyms(vault)
    assert "onbellek" in smap["cache"]
    assert "cache" in smap["onbellek"]
    assert "kare" in smap["frame"]


def test_owner_extend_and_override_and_query_weights(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    cur = note_read(vault, "Bilgi/Eşanlamlılar.md")
    note_edit(
        vault,
        "Bilgi/Eşanlamlılar.md",
        expected_hash=cur["sha256"],
        body=(
            "# Arama Eşanlamlıları\n"
            "frame | storyboard\n"
            "!cache | redisbuffer\n"
        ),
    )

    smap = load_synonyms(vault)
    # Extend added 'storyboard' to 'frame' group while preserving 'kare'
    assert "storyboard" in smap["frame"]
    assert "kare" in smap["frame"]
    # Override replaced 'cache' peers with ONLY 'redisbuffer' (no longer 'onbellek')
    assert smap["cache"] == ["redisbuffer"]
    assert "cache" not in smap.get("onbellek", [])

    weighted, exps = expand_query_tokens(["frame"], vault=vault)
    assert weighted[0] == ("frame", 1.0, True)
    assert all(w == SYNONYM_EXPANSION_WEIGHT and not orig for _, w, orig in weighted[1:])
    assert "kare" in exps["frame"]


def test_original_outranks_synonym_and_hook_expansion_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)

    # Exact original-term hit vs synonym-only hit
    exact_note = note_create(
        vault,
        "Bilgi/Kavramlar/Exact-Cache.md",
        "# Cache Politika Rehberi\n\nCache boyutlandırma kuralları.\n",
        frontmatter={"title": "Cache Politika Rehberi", "type": "learning", "scope": "global"},
        allow_similar=True,
    )
    syn_note = note_create(
        vault,
        "Bilgi/Kavramlar/Syn-Onbellek.md",
        "# Önbellek Politika Rehberi\n\nÖnbellek boyutlandırma kuralları.\n",
        frontmatter={"title": "Önbellek Politika Rehberi", "type": "learning", "scope": "global"},
        allow_similar=True,
    )

    hits = search_notes(vault, "cache boyutlandırma", limit=5)
    assert hits[0]["rel_path"] == exact_note["path"]
    assert any(h["rel_path"] == syn_note["path"] for h in hits)

    # Weak expansion-only body match must NOT pass hook threshold (require_strong_match + min_score=1.5)
    note_create(
        vault,
        "Bilgi/Kavramlar/Zayif-Eslesme.md",
        "# Genel Mimari Notu\n\nBu belgede sadece tek kelime geçer: fuzebaslik.\n",
        frontmatter={"title": "Genel Mimari Notu", "type": "learning", "scope": "global"},
        allow_similar=True,
    )
    cur = note_read(vault, "Bilgi/Eşanlamlılar.md")
    note_edit(
        vault,
        "Bilgi/Eşanlamlılar.md",
        expected_hash=cur["sha256"],
        body="# Arama Eşanlamlıları\nuzayroketsorgu | fuzebaslik\n",
    )
    # 1 body match via synonym gives weight 0.5 * 1.0 = 0.5 (< 1.5), so hook stays silent!
    weak_hook = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-weak", "cwd": str(tmp_path), "prompt": "uzayroketsorgu incelensin lütfen"},
    )
    assert weak_hook == {}

    # Strong title+body match via built-in synonyms passes hook cleanly
    note_create(
        vault,
        "Bilgi/Kavramlar/Kare-Onbellek.md",
        "# Kare Önbellek Stratejisi\n\nKlip klipleri yerel önbellek klasöründe tutulur.\n",
        frontmatter={"title": "Kare Önbellek Stratejisi", "type": "learning", "scope": "global"},
        allow_similar=True,
    )
    strong_hook = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-strong", "cwd": str(tmp_path), "prompt": "frame caching strategy check"},
    )
    ctx_hook = (strong_hook.get("hookSpecificOutput") or {}).get("additionalContext", "")
    assert "Kare-Onbellek" in ctx_hook

    # Inflected Turkish suffix lookup falls back to longest prefix key >= 4 chars
    from brain_eleven.vault.synonyms import expand_query_tokens

    weighted_inf, exp_inf = expand_query_tokens(["onbellekleri", "karelerin", "kale"], vault=vault)
    inf_tokens = {tok for tok, _, _ in weighted_inf}
    assert "cache" in inf_tokens and "caching" in inf_tokens
    assert "frame" in inf_tokens and "fps" in inf_tokens
    assert "kale" not in exp_inf

    # CLI context --explain shows expansions + contract lists --explain
    capsys.readouterr()
    assert main(["--vault", str(vault), "context", "frame caching", "--explain"]) == 0
    ctx_json = json.loads(capsys.readouterr().out)
    assert "expansions" in ctx_json
    assert "kare" in ctx_json["expansions"].get("frame", [])

    assert main(["--vault", str(vault), "contract", "--json"]) == 0
    cmds = {c["name"]: c for c in json.loads(capsys.readouterr().out)["commands"]}
    assert "--explain" in cmds["context"]["flags"]


def test_synonyms_with_plural_possessive_and_case_endings() -> None:
    from brain_eleven.vault.synonyms import expand_query_tokens

    words = ["seslerimizden", "renklerimizdeki", "sesiyle", "sesli", "seslendirme"]
    _, expanded = expand_query_tokens(words, synonyms_map={"ses": ["audio"], "renk": ["color"]})
    assert expanded == {"seslerimizden": ["audio"], "renklerimizdeki": ["color"]}


def test_negative_suffix_does_not_expand_positive_synonyms() -> None:
    from brain_eleven.vault.synonyms import expand_query_tokens

    words = ["anlamsiz", "butcesiz", "sorunsuz", "renksiz"]
    _, expanded = expand_query_tokens(words)
    assert expanded == {}

    custom = {"anlam": ["semantic"], "anlamsiz": ["meaningless"]}
    _, expanded = expand_query_tokens(["anlamsiz"], synonyms_map=custom)
    assert expanded == {"anlamsiz": ["meaningless"]}


def test_g29_retrieval_gate_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "eval_state"))
    report = run_retrieval_eval(case_set="fixture")
    assert check_retrieval_gate(report) == []
