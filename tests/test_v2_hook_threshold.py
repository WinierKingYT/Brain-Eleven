"""Vault-size-independent relevance gate of the prompt hook."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path

import pytest

from brain_eleven.runtime.retrieval_eval import DEFAULT_FIXTURE_VAULT, DEFAULT_NO_ANSWER_CASES, evaluate_long_cases, evaluate_no_answer_cases, run_retrieval_eval
from brain_eleven.__main__ import main
from brain_eleven.vault import (
    build_query_context,
    dispatch_hook,
    enable_embeddings,
    init_vault,
    note_create,
    search_notes,
    set_embed_fn_override,
    sync_embeddings,
    sync_vault,
)
from brain_eleven.vault import hooks
from brain_eleven.vault.embeddings import HOOK_VECTOR_ALONE_SIM
from brain_eleven.vault.temporal import fixed_today, parse_temporal

NOTE = "Bilgi/Kavramlar/Zurafa-Bakimi.md"
BODY = "# Zürafa Bakımı\n\nZürafa barınağında akasya yaprağı verilir, su yalağı her sabah yıkanır.\n"
RELEVANT = "zürafa barınağında akasya yaprağı"
IRRELEVANT = "balkon boyası hangi mevsimde sürülür, akasya gölgesinde kahvaltı masası kurulur mu"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    set_embed_fn_override(None)
    yield
    set_embed_fn_override(None)


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "kasa"
    init_vault(vault)
    note_create(vault, NOTE, BODY, allow_similar=True)
    return vault


def _ask(vault: Path, prompt: str, sid: str) -> str:
    out = dispatch_hook(vault, "claude", "UserPromptSubmit", {"session_id": sid, "prompt": prompt})
    return str((out.get("hookSpecificOutput") or {}).get("additionalContext") or "")


def _v(*tokens: str) -> list[list[str]]:
    return [[t] for t in tokens]


def test_apostrophe_suffix_question_words_and_narrative_verbs_leave_the_count():
    assert hooks.prompt_gate_terms("17'ye kadar BES’teki birikim kaç") == ["17", "bes", "birikim"]
    assert hooks.prompt_gate_terms("neydi nasıldı hangisi devam ilgili hakkında") == []
    narrative = "konuşmuştuk görmüştüm yapacaktık gidecektiniz etmiştim birikim"
    assert hooks.prompt_gate_terms(narrative) == ["birikim"]


def test_gate_boundaries():
    keep = hooks.passes_prompt_gate
    body = "elma armut"
    others = [f"q{i}q" for i in range(5)]
    assert keep(_v("elma", "armut", *others[:4]), "", body)  # 2/sqrt(6) = 0.816
    assert not keep(_v("elma", "armut", *others), "", body)  # 2/sqrt(7) = 0.756
    assert keep(_v("elma", "armut", *others), "elma", body)  # title bonus: 2.5/sqrt(7)
    assert keep(_v("elma", "armut", *others), "", body, "Bilgi/elma.md")  # so does a path word
    assert keep(_v("elma", "armut"), "", "", "Bilgi/Elma-Armut.md")  # path words count without body text
    # sqrt(n): three matches of nine pass (3/3 = 1.0) although only a third of the prompt is covered
    assert keep(_v("elma", "armut", "kiraz", *[f"z{i}z" for i in range(6)]), "", "elma armut kiraz")
    assert not keep(_v("elma", "qqq"), "elma", body)  # one matched term is not enough
    assert keep(_v("elma"), "", body)
    assert not keep(_v("elmalar"), "", body)  # a single term must match fully
    assert not keep([], "elma", body)
    assert keep([["apple", "elma"], ["armut"]], "", body)  # synonym variant counts for its term


def test_one_sentence_of_a_long_message_is_judged_alone(tmp_path):
    keep = hooks.passes_prompt_gate
    seven = _v("elma", "armut", *[f"q{i}q" for i in range(5)])
    assert not keep(seven, "", "elma armut")
    assert keep(seven, "", "elma armut", sentence=True)  # 2/sqrt(6)
    question = "zürafa barınağında yalak ne zaman yıkanır"
    padded = f"Selam, toplantıdan sonra telefonla konuştuk, kargo gecikmiş. {question} Fatura kısmını muhasebeye ileteceğim."
    assert hooks.prompt_gate_terms(question) in hooks.prompt_gate_groups(padded)
    vault = _vault(tmp_path)
    assert NOTE[:-3] in _ask(vault, question, "short")
    assert NOTE[:-3] in _ask(vault, padded, "long")
    commas = f"selam bugün toplantıdan geç çıktım, {question}, bu arada fatura kısmını muhasebeye ileteceğim"
    assert NOTE[:-3] in _ask(vault, commas, "commas")


def test_words_every_note_shares_or_any_message_holds_are_no_evidence(tmp_path):
    keep = hooks.passes_prompt_gate
    assert keep(_v("elma", "armut"), "", "elma armut")
    assert not keep(_v("elma", "armut"), "", "elma armut", weights={"elma": 0.2, "armut": 0.3})
    assert hooks.prompt_gate_terms("yeni testleri çalıştırıp sonucu veriyor musun, zürafa bakımı aynı kaldı") == ["testleri", "sonucu", "zurafa", "bakimi"]
    nouns = ["alarm", "alanlar", "veriler", "kalip", "giderler", "gelir", "yapilandirma"]
    assert hooks.prompt_gate_terms(" ".join(nouns)) == nouns  # they only look like verb forms
    nouns = ["altin", "ciktilar", "gitar", "alintilar", "hata", "mesaji", "test", "suresi", "kontrol"]
    assert hooks.prompt_gate_terms(" ".join(nouns)) == nouns  # subjects people keep notes about

    vault = _vault(tmp_path)
    folder = vault / "Bilgi" / "Kavramlar"
    for i in range(20):
        (folder / f"Not-{i:02d}.md").write_text(f"# Konu {i}\n\nproje ajan {['metin', 'zencefil'][i == 7]} paragraf{i}\n", encoding="utf-8")
    sync_vault(vault)
    assert _ask(vault, "proje ajan zencefil", "rare") != ""
    assert _ask(vault, "proje ajan", "common") == ""


def test_the_asking_sentence_carries_the_date(tmp_path):
    vault = _vault(tmp_path)
    receipt = "Sonuçlar/2026-12-17-kilit.md"
    note_create(vault, receipt, "# Kilit\n\nDosya kilidi onarıldı.\n", frontmatter={"type": "receipt"}, allow_similar=True)
    with fixed_today("2026-12-24"):
        assert receipt[:-3] in _ask(vault, "Bugün dışarı çıkacağım, akşam dönerim. Geçen hafta kilitte ne yaptık?", "d")


def test_long_messages_keep_their_note_and_stay_as_quiet():
    rows = evaluate_long_cases(DEFAULT_FIXTURE_VAULT, splits=("holdout",))["by_split"]["holdout"]
    short = rows.pop("short")
    assert len(rows) == 4  # the last one holds commas only
    for row in rows.values():
        assert row["hit_at_3"] >= short["hit_at_3"] - 0.03
        assert row["noise_rate"] <= short["noise_rate"]


def test_clear_lead_rule():
    keep = hooks.passes_prompt_gate
    assert not keep(_v("elma", "qqq"), "elma", "")
    assert keep(_v("elma", "qqq"), "elma", "", clear_lead=True)  # 1.5/sqrt(2), one matched term
    assert keep(_v("elma", "qqq"), "", "elma", clear_lead=True)  # 1/sqrt(2) = 0.707
    assert not keep(_v("elma", "qqq", "www"), "", "elma", clear_lead=True)  # 1/sqrt(3) = 0.577
    assert not keep(_v("elmalar"), "elma", "", clear_lead=True)  # a single term still has to match fully
    assert not keep([], "elma", "", clear_lead=True)
    lead = hooks.has_clear_lead
    assert lead([{"score": 3.0}])
    assert lead([{"score": 3.0}, {"score": 1.5}])
    assert not lead([{"score": 2.9}, {"score": 1.5}])
    assert not lead([])


def test_single_hit_passes_until_an_equal_rival_appears(tmp_path):
    vault = _vault(tmp_path)
    assert NOTE[:-3] in _ask(vault, "zürafa helikopter", "one")
    note_create(vault, "Bilgi/Kavramlar/Zurafa-Nakli.md", "# Zürafa Nakli\n\nZürafa kasası yüksek olur.\n", allow_similar=True)
    assert _ask(vault, "zürafa helikopter", "two") == ""


def test_dated_receipt_needs_a_past_work_question(tmp_path):
    vault = _vault(tmp_path)
    receipt = "Sonuçlar/2026-12-23-kilit.md"
    note_create(vault, receipt, "# Kilit\n\nDosya kilidi onarıldı.\n", frontmatter={"type": "receipt"}, allow_similar=True)
    with fixed_today("2026-12-24"):
        assert receipt[:-3] in _ask(vault, "dün ne yaptık", "d1")
        assert receipt[:-3] in _ask(vault, "son oturumda nerede kalınmış", "d2")
        assert receipt[:-3] not in _ask(vault, "dün balığa çıkılır mı", "d3")
    hit = {"note_type": "receipt", "rel_path": receipt}
    day = parse_temporal("dün", date(2026, 12, 24))
    assert hooks.is_dated_evidence(hit, hooks.past_work_span("dün ne yaptık", day))
    assert hooks.past_work_span("dün balığa çıkılır mı", day) is None
    assert not hooks.is_dated_evidence(hit, parse_temporal("dün", date(2026, 12, 30)))  # outside the period
    assert not hooks.is_dated_evidence({**hit, "note_type": "concept"}, day)


def test_relevant_kept_irrelevant_dropped_and_unchanged_by_300_notes(tmp_path):
    vault = _vault(tmp_path)
    prompts = (RELEVANT, IRRELEVANT, "zürafa helikopter")
    before = [NOTE[:-3] in _ask(vault, q, f"a{i}") for i, q in enumerate(prompts)]
    assert before == [True, False, True]
    filler = vault / "Bilgi" / "Kavramlar"
    for i in range(300):
        (filler / f"Dolgu-{i:03d}.md").write_text(f"# Dolgu {i}\n\nkelime{i} metin{i} paragraf{i}\n", encoding="utf-8")
    sync_vault(vault)
    after = [NOTE[:-3] in _ask(vault, q, f"b{i}") for i, q in enumerate(prompts)]
    assert after == before


def test_synonym_question_passes(tmp_path):
    vault = _vault(tmp_path)
    (vault / "Bilgi" / "Eşanlamlılar.md").write_text("- zurafa | giraffe\n- akasya | acacia\n", encoding="utf-8")
    assert NOTE[:-3] in _ask(vault, "giraffe acacia feeding schedule", "syn")


def test_vector_hit_is_kept_and_default_results_unchanged(tmp_path):
    vault = _vault(tmp_path)
    plain = search_notes(vault, RELEVANT)
    assert plain and all("vector_hit" not in h for h in plain)

    set_embed_fn_override(
        lambda texts, model, dims, timeout: [
            [1.0, 0.0] if ("akasya" in t.lower() or "uzun boyunlu" in t.lower()) else [0.0, 1.0] for t in texts
        ]
    )
    enable_embeddings(vault, model="fake-embed", dims=2)
    sync_embeddings(vault)
    query = "uzun boyunlu misafirimizin menüsü"
    hits = {h["rel_path"]: h for h in search_notes(vault, query, mark_vector_hits=True)}
    assert hits[NOTE]["vector_hit"] is True
    assert NOTE[:-3] in _ask(vault, query, "sem")


@pytest.mark.parametrize(
    "prompt, similarity, given",
    [
        ("uzun boyunlu misafirimizin menüsü", HOOK_VECTOR_ALONE_SIM + 0.01, True),
        ("uzun boyunlu misafirimizin menüsü", HOOK_VECTOR_ALONE_SIM - 0.01, False),
        ("akasya misafirimizin menüsü", HOOK_VECTOR_ALONE_SIM - 0.01, False),  # one shared word of three
        ("akasya menüsü", HOOK_VECTOR_ALONE_SIM - 0.01, True),  # one of two
        ("akasya menüsü", 0.0, False),  # the same words without the vector (a rival note takes the clear lead)
        ("menüleri çalıştır", HOOK_VECTOR_ALONE_SIM + 0.01, False),  # one subject word
    ],
)
def test_weak_vector_hit_needs_shared_words(tmp_path, prompt, similarity, given):
    vault = _vault(tmp_path)
    note_create(vault, "Bilgi/Kavramlar/Akasya-Balı.md", "# Akasya Balı\n\nAkasya kovanı baharda dolar.\n", allow_similar=True)
    note_vec, prompt_vec = [1.0, 0.0, 0.0], [similarity, (1 - similarity**2) ** 0.5, 0.0]
    set_embed_fn_override(
        lambda texts, model, dims, timeout: [
            prompt_vec if t == prompt else note_vec if "zürafa" in t.lower() else [0.0, 0.0, 1.0] for t in texts
        ]
    )
    enable_embeddings(vault, model="fake-embed", dims=3)
    sync_embeddings(vault)
    assert (NOTE[:-3] in _ask(vault, prompt, "weak")) is given


def test_hard_set_hit_at_3():
    assert run_retrieval_eval(case_set="hard")["sets"]["hard"]["hook"]["hit_at_3"] >= 0.67


def test_fixture_set_and_dev_noise(monkeypatch):
    fixture = run_retrieval_eval(case_set="fixture")["sets"]["fixture"]
    assert fixture["hook"]["hit_at_3"] == 1.0

    cases = json.loads(DEFAULT_NO_ANSWER_CASES.read_text(encoding="utf-8-sig"))["cases"]
    dev = [c for c in cases if c["split"] == "dev"]

    def noise() -> float:
        return evaluate_no_answer_cases(DEFAULT_FIXTURE_VAULT, dev)["hook"]["noise_rate"]

    gated = noise()
    monkeypatch.setattr(hooks, "passes_prompt_gate", lambda *a, **k: True)
    assert gated < noise()


@pytest.mark.parametrize("subject", ["artık balığa çıkılır mı", "otomatik testleri çalıştır", "matematik ödevi",
                                     "pratik yemek tarifi", "kritik hava uyarısı", "plastik kutular", "periyodik tablo"])
def test_words_ending_like_a_past_verb_give_no_dated_evidence(subject):
    prompt = f"bugün {subject}"
    assert hooks.past_work_span(prompt, parse_temporal(prompt)) is None


@pytest.mark.parametrize("verb", ["yaptık", "ettik", "düzelttik", "bitirdik", "konuştuk", "ekledik", "çözdük"])
def test_past_we_verbs_give_dated_evidence(verb):
    prompt = f"bugün ne {verb}"
    assert hooks.past_work_span(prompt, parse_temporal(prompt)) is not None


@pytest.mark.parametrize(
    "prompt, day",
    [
        ("dün ne yaptım", "23"),
        ("dün ne yapıldı", "23"),
        ("dün neler yapıldı", "23"),
        ("dün hangi işler bitti", "23"),
        ("dünkü iş özeti", "23"),
        ("bugün yapılanları özetle", "24"),
        ("geçen hafta yaptıklarımızı özetle", "17"),
    ],
)
def test_work_report_questions_reach_the_dated_receipt(tmp_path, prompt, day):
    vault = _vault(tmp_path)
    receipt = f"Sonuçlar/2026-12-{day}-kilit.md"
    note_create(vault, receipt, "# Kilit\n\nDosya kilidi onarıldı.\n", frontmatter={"type": "receipt"}, allow_similar=True)
    with fixed_today("2026-12-24"):
        assert receipt[:-3] in _ask(vault, prompt, "work")


@pytest.mark.parametrize("prompt", ["bugün balığa çıkılır mı", "bu hafta sonu ne pişirsem"])
def test_small_talk_with_a_date_stays_without_evidence(prompt):
    assert hooks.past_work_span(prompt, parse_temporal(prompt)) is None


@pytest.mark.parametrize(
    "noun", "lastik jimnastik beklenmedik tanıdık düdük karakteristik didaktik realistik haptik antarktik".split()
)
def test_more_nouns_are_not_past_verbs(noun):
    prompt = f"bugün {noun} alalım"
    assert hooks.past_work_span(prompt, parse_temporal(prompt)) is None


def test_vector_mark_stays_out_of_context_and_cli(tmp_path, capsys):
    vault = _vault(tmp_path)
    set_embed_fn_override(lambda texts, model, dims, timeout: [[1.0, 0.0] for _ in texts])
    enable_embeddings(vault, model="fake-embed", dims=2)
    sync_embeddings(vault)
    context = build_query_context(vault, RELEVANT)
    assert context["vector"] == "on" and context["hits"]
    assert all("vector_hit" not in h for h in context["hits"])
    capsys.readouterr()
    assert main(["--vault", str(vault), "search", RELEVANT]) == 0
    hits = json.loads(capsys.readouterr().out)["hits"]
    assert hits and all("vector_hit" not in h for h in hits)


def test_words_gathered_from_separate_sections_are_no_evidence(tmp_path):
    vault = _vault(tmp_path)
    filler = " ".join(f"Sıradan cümle {i} burada durur." for i in range(40))
    for name, first, second in (("Dagilmis", "Zencefil rafta.", "Tarçın kavanozda."), ("Bir-Arada", "Zencefil ile tarçın rafta.", "Kapı kapalı.")):
        (vault / "Bilgi" / "Kavramlar" / f"{name}.md").write_text(
            f"# Kiler\n\n## Üst\n\n{first} {filler}\n\n## Orta\n\n{filler}\n\n## Alt\n\n{second} {filler}\n", encoding="utf-8")
    sync_vault(vault)
    out = _ask(vault, "zencefil tarçın", "parts")
    assert "Bir-Arada" in out and "Dagilmis" not in out


@pytest.mark.parametrize(
    "lead, given",
    [
        ("", True),
        ("[Scheduled task] ", True),  # the user's own words, sent later
        ("<system-reminder>\nnot\n</system-reminder>\n", True),
        ("Şunu gördüm: <task-notification> ", True),
        ("Stop hook feedback ne demek, ", True),
        ("<task-notification>\n<summary>", False),
        ("\nAnother Claude session sent a message:\n", False),
        ("[SYSTEM NOTIFICATION - NOT USER INPUT]\n", False),
        ("Stop hook feedback:\n", False),
        ("<agent-message from=\"a1\">\n[Subagent hand-back] ", False),
        ("<cross-session-message from=\"x\">\n", False),
        ("This session is being continued from a previous conversation.\n", False),
    ],
)
def test_messages_nobody_typed_get_no_notes(tmp_path, monkeypatch, lead, given):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    vault = tmp_path / "vault"
    init_vault(vault)
    note_create(vault, "Bilgi/Kavramlar/Zurafa.md", "# Zürafa bakım takvimi\n\nZürafa barınağı bakım takvimi salı günü.\n")
    out = hooks.handle_user_prompt(vault, {"prompt": lead + "zürafa bakım takvimi ne zaman", "session_id": "s", "cwd": str(tmp_path)})
    assert bool(out) is given
