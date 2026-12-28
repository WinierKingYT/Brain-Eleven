"""Sentence-based excerpts of long notes."""

from __future__ import annotations

import json

import pytest

from brain_eleven.runtime.capture_safety import scrub_text
from brain_eleven.vault.context_pack import build_context_pack
from brain_eleven.vault.dream import dream_prepare
from brain_eleven.vault.embeddings import chunk_note_for_embedding
from brain_eleven.vault.hooks import handle_user_prompt
from brain_eleven.vault.index import build_match_excerpt, build_query_context, note_summaries, sync_vault
from brain_eleven.vault.init_vault import init_vault
from brain_eleven.vault.questions import list_questions
from brain_eleven.vault.standards import essence_from_body
from brain_eleven.vault.start_note import clean_topic, write_start_note

FILLER = "Bu kayıt düzeni her hafta gözden geçiriliyor ve kayıt listesi kısa tutuluyor."


def _pad(n: int) -> str:
    return " ".join(f"{FILLER} Sıra{i} geçti." for i in range(n))


def test_rare_word_wins_over_a_paragraph_full_of_common_words():
    near = "Önceki cümle burada. Zıpkın dolapta duruyor. Sonraki cümle burada."
    body = f"# Not\n\n## Düzen\n\n{_pad(12)}\n\n## Dolap\n\n{_pad(4)} {near} {_pad(4)}\n"
    out = build_match_excerpt(body, ["kayit", "duzeni", "zipkin"], max_chars=300)
    assert "## Dolap\n…\n" in out
    assert near in out
    assert out.endswith("\n…")
    assert len(out) <= 300


def test_numbers_file_names_and_abbreviations_do_not_end_a_sentence():
    sentence = "Zıpkın için ayar.json içinde 3.5 değeri, 2.12.5 sürümü vb. Diğer ayarlar ve Dr. Kaya notu 3. Rafta durur."
    out = build_match_excerpt(f"# Not\n\n{_pad(10)} {sentence} {_pad(10)}", ["zipkin"], max_chars=len(sentence) + 15)
    assert sentence in out  # no room for neighbours: the sentence itself stays whole


def test_list_item_table_row_and_code_block_stay_whole():
    item = "- Zıpkın: yağlanır. Sonra kurutulur. Kılıfa girer."
    row = "| Zıpkın | Yağlanır. Kurutulur. | 3.5 |"
    code = "```sh\nzipkin --yagla\nkurut. Sonra\nkaldir\n```"
    for piece in (item, row, code):
        out = build_match_excerpt(f"# Not\n\n{_pad(10)}\n\n{piece}\n\n{_pad(10)}", ["zipkin"], max_chars=80)
        assert piece in out


def test_oversized_pieces_are_cut_and_short_notes_are_unchanged():
    assert build_match_excerpt("# Not\n\nZıpkın. Dolap.", ["zipkin"], max_chars=300) == "# Not\nZıpkın. Dolap."
    out = build_match_excerpt(f"# Not\n\nzıpkın {'uzun ' * 100}", ["zipkin"], max_chars=80)
    assert out.startswith("zıpkın") and out.endswith("…") and len(out) <= 80
    block = "```\n" + "satir\n" * 100 + "zipkin ayari\n" + "satir\n" * 100 + "```"
    assert "zipkin ayari" in build_match_excerpt(f"# Not\n\n{block}", ["zipkin"], max_chars=80)


def test_a_cut_block_or_inline_fence_does_not_open_a_new_block():
    cut = "```\n" + "satir\n" * 100 + "```"
    for start, limit, before in ((cut, 27, "…"), ("```a``` b", 32, "```a``` b")):
        body = f"# Not\n\n{start}\n\nZıpkın burada.\n\n```\nson\n```\n\n{_pad(5)}"
        assert build_match_excerpt(body, ["zipkin"], max_chars=limit) == f"# Not\n{before}\nZıpkın burada.\n…"


def test_heading_and_same_stem_point_to_the_answer():
    body = f"# Not\n\n{_pad(8)}\n\n## Zıpkın bakımı\n\nHer ay yağ sürülür.\n\n## Son\n\nÖlçerken cetvel şart.\n\n{_pad(8)}"
    assert "Her ay yağ sürülür." in build_match_excerpt(body, ["zipkin", "kayit"], max_chars=120)
    assert "Ölçerken cetvel şart." in build_match_excerpt(body, ["olcerin"], max_chars=120)


def test_free_room_goes_to_the_rest_of_the_section_in_order():
    steps = " ".join(f"Adım {i} uygulanır." for i in range(1, 9))
    body = f"# Not\n\n{_pad(12)}\n\n## Bakım\n\nZıpkın sökülür. {steps}\n\n## Son\n\n{_pad(2)}"
    out = build_match_excerpt(body, ["zipkin"], max_chars=400)
    assert f"## Bakım\nZıpkın sökülür. {steps}" in out
    assert FILLER not in out  # other sections stay out
    assert "Adım 1 uygulanır. Adım 2 uygulanır.\n…" in build_match_excerpt(body, ["zipkin"], max_chars=70)


def test_hand_wrapped_sentence_is_one_piece():
    wrapped = "Zıpkının ucu her denemeden sonra tatlı suyla\nyıkanır, kurutulur ve yağlı beze sarılıp\nkutuya konur."
    for start in ("", "- "):
        out = build_match_excerpt(f"# Not\n\n{_pad(8)}\n\n{start}{wrapped}\n\n{_pad(8)}", ["zipkinin"], max_chars=130)
        assert wrapped.replace("\n", " ") in out


def test_a_long_piece_is_cut_around_the_match():
    text = "dolgu " * 500 + "zıpkın burada " + "dolgu " * 500
    out = build_match_excerpt(f"# Not\n\n{text}", ["zipkin"], max_chars=200)
    assert "zıpkın burada" in out and len(out) <= 200
    assert out.startswith("…") and out.endswith("…")


def test_weaker_neighbours_do_not_crowd_out_a_stronger_match():
    answer = "Arıza halinde devreye girer."
    body = f"# Not\n\nKayıt tutulur. Kayıt arıza listesinde. Kayıt güncellenir.\n\n{answer}\n\n{_pad(4)}"
    out = build_match_excerpt(body, ["kayit", "ariza"], max_chars=65)
    assert answer in out
    assert "Kayıt arıza listesinde." in out


def test_a_shorter_match_is_used_after_one_that_does_not_fit():
    long_match = "Zıpkın olta " + "uzun " * 40 + "biter."
    body = f"# Not\n\n{_pad(4)}\n\n## A\n\nZıpkın olta kova.\n\n## B\n\n{long_match}\n\n## C\n\nOlta rafta.\n\n{_pad(4)}"
    assert "Olta rafta." in build_match_excerpt(body, ["zipkin", "olta", "kova"], max_chars=100)


def test_address_and_company_abbreviations_do_not_end_a_sentence():
    sentence = "Zıpkın Lale Mah. Gül Cad. Ada Apt. Deniz Ltd. Şti. Gen. Kaya ve Alb. Er adına kayıtlı."
    out = build_match_excerpt(f"# Not\n\n{_pad(6)} {sentence} {_pad(6)}", ["zipkin"], max_chars=len(sentence) + 15)
    assert sentence in out


def test_long_log_without_punctuation_keeps_its_records_apart():
    records = [f"2026-12-{i:02d} kayıt{i:02d} olta denemesi yapıldı ve sonuç deftere işlendi numara {i * 7}" for i in range(1, 29)]
    records[3] += " zıpkın"
    records[22] += " makara"
    out = build_match_excerpt("# Not\n\n" + "\n".join(records), ["zipkin", "makara"], max_chars=400)
    assert records[3] in out and records[22] in out


def test_long_hand_wrapped_paragraph_still_splits_at_sentences():
    line = "biter. Bu sıradan cümle bir satırda başlar ve sonraki satırda"
    body = "# Not\n\n" + "\n".join([line] * 8) + "\nbiter. Zıpkının ucu her denemeden sonra tatlı\nsuyla yıkanır. " + "\n".join([line] * 8) + "\nbiter."
    assert "Zıpkının ucu her denemeden sonra tatlı suyla yıkanır." in build_match_excerpt(body, ["zipkinin"], max_chars=300)


# Synthetic values only; every one of them holds MARK.
MARK = "Zq7Zq7"
SECRETS = {
    "bearer": f"Authorization: Bearer {MARK}abcdefghijklmnop",
    "pwd": f"pwd: {MARK}Kedi12",
    "connection": f"postgresql://brain:{MARK}pass@db.example.test/x",
    "cookie": f"Cookie: session={MARK}abcdefghijkl",
    "basic": f"Authorization: Basic {MARK}abcdefgh",
    "api key": f"api_key: {MARK}abcdefghijkl",
    "pem": f"-----BEGIN RSA PRIVATE KEY-----\n{MARK}\n-----END RSA PRIVATE KEY-----",
    "pgp": f"-----BEGIN PGP PRIVATE KEY BLOCK-----\n\n{MARK}\n-----END PGP PRIVATE KEY BLOCK-----",
    "two keys on one line": f"-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY----------BEGIN PRIVATE KEY-----\n{MARK}\n-----END PRIVATE KEY-----",
    "label above value": f"password:\n\n{MARK}Kedi1234",
    "bearer above value": f"Authorization: Bearer\n{MARK}abcdefghijklmnop",
}
HARMLESS = [
    "| password | auth.py:123 |",
    "token: gpt-4o-mini",
    "Parola: kullanıcıdan alınır, notlara yazılmaz.",
    "[[task-20261224-124154-sifre-filtresi]]",
    "Bearer ile gelen istek src/auth/check2.py içinde denetlenir.",
    "https://example.test/docs/v2?page=3",
    "password:\n  minimum_length: 12",
    "Yeni token:\n2.24.0 sürümünde geldi.",
]


@pytest.mark.parametrize("secret", SECRETS.values(), ids=SECRETS)
def test_no_context_path_gives_a_secret_line(secret):
    body = f"# Not\n\n## Kontrol Listesi\n- zıpkın yağlanır\n{secret}\n- zıpkın kurutulur\n"
    for text in (build_match_excerpt(body, ["zipkin"]), essence_from_body(body, "x"), scrub_text(body), "\n".join(chunk_note_for_embedding("Not", body))):
        assert MARK not in text
        assert "yağlanır" in text and "kurutulur" in text


@pytest.mark.parametrize("line", HARMLESS)
def test_harmless_lines_stay(line):
    assert build_match_excerpt(f"# Not\n\n{line}\nson", ["not"]) == "# Not\n" + "\n".join(p.strip() for p in line.split("\n")) + "\nson"


def test_a_removed_key_block_neither_joins_its_neighbours_nor_hides_the_rest():
    above = "Zıpkın dolabının anahtarı bu cümlenin hemen altında duruyor"
    for block in (SECRETS["pem"], SECRETS["pem"].replace("\n", " "), SECRETS["bearer"]):
        out = build_match_excerpt(f"# Not\n\n{_pad(8)}\n\n{above}\n{block}\nBaşka bölüm başlar.\n\n{_pad(8)}", ["zipkin"], max_chars=250)
        assert MARK not in out
        assert f"{above}\nBaşka bölüm başlar." in out


def test_no_packet_or_metadata_holds_a_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    vault = tmp_path / "kasa"
    init_vault(vault)
    secret = SECRETS["bearer"]
    # The description holds the key across its 160-character cut: half a key no longer looks like one.
    cut = ("zıpkın bakım " * 20)[: 160 - len(secret) + 12] + secret
    notes = {
        "Bilgi/Kararlar/karar.md": f'---\ntype: decision\ntitle: "Zıpkın {secret}"\ntopic: "{secret}"\nproject: Eski\ndescription: "{cut}"\n---\n# K\n\nZıpkın bakım her ay.\n{secret}\n',
        "Bilgi/Kararlar/temiz.md": "---\ntype: decision\n---\n# Zıpkın bakım\n\nZıpkın bakım bahar başında.\n",
        f"Bilgi/Kararlar/zıpkın pwd={MARK}Kedi12.md": "---\ntype: decision\n---\n# Zıpkın bakım\n\nZıpkın bakım gizli adlı.\n",
        "Açık-Sorular.md": f"---\ntype: open_questions\n---\n# Açık Sorular\n\n- [ ] Zıpkın bakım {SECRETS['pwd']}\n- [ ] Zıpkın bakım ne zaman?\n",
        "Projeler/Yeni/Threads.md": "---\ntype: threads\nproject: Yeni\n---\n# T\n",
    }
    for rel, text in notes.items():
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_text(text, encoding="utf-8")
    sync_vault(vault)
    query = "zıpkın bakım"
    questions = list_questions(vault, all_projects=True)
    assert [q["question"] for q in questions["items"]] == ["[redacted]", "Zıpkın bakım ne zaman?"]
    outputs = {
        "context": build_query_context(vault, query, all_projects=True),
        "pack": build_context_pack(vault, query, all_projects=True, index=True),
        "summary": note_summaries(vault, ["Bilgi/Kararlar/karar.md"]),
        "prompt": handle_user_prompt(vault, {"prompt": "zıpkın bakım ne zaman yapılır", "session_id": "s"}),
        "dream": dream_prepare(vault, days=99999)["packet"],
        "questions": questions,
    }
    for name, out in outputs.items():
        assert "akım" in json.dumps(out, ensure_ascii=False), name
        assert MARK not in json.dumps(out, ensure_ascii=False), name
    assert write_start_note(vault, "Yeni", query)["status"] == "CREATED"
    assert MARK not in (vault / "Projeler/Yeni/Başlangıç.md").read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="secret"):
        clean_topic("zıpkın " * 35 + secret)


def test_hidden_heading_and_key_forms_leave_nothing_behind(tmp_path):
    from brain_eleven.runtime.capture_safety import scrub_text
    from brain_eleven.vault.mining import _extract_claude_blocks

    body = "## Eski sunucu\n- Kapatıldı.\n## Yeni sunucu password: Hunter2xyz99\n- Yedek her gece."
    for text in (scrub_text(body), build_match_excerpt(body, ["yedek"])):
        assert "- Kapatıldı.\n## [redacted]\n- Yedek her gece." in text
    assert scrub_text("## 2026-12-26 — password: Hunter2xyz99\n- iş") == "## 2026-12-26 [redacted]\n- iş"
    assert scrub_text("Önce\npassword:\nCorrectHorseBattery\nSonra") == "Önce\nSonra"
    putty = "Önce\nPuTTY-User-Key-File-3: ssh-ed25519\nPrivate-Lines: 2\nQUJDREVGR0hJSktMTU5PUFFS\nU1RVVldYWVo=\nSonra"
    assert "QUJDREVG" not in scrub_text(putty) and "U1RV" not in scrub_text(putty) and scrub_text(putty).endswith("Sonra")
    assert "QUJDREVG" not in scrub_text("private-lines:1\nQUJDREVGR0hJSktMTU5PUFFS\nSonra")
    quoted = scrub_text("\n".join(f"> {line}" for line in putty.splitlines()))
    assert "QUJDREVG" not in quoted and "U1RV" not in quoted and quoted.endswith("> Sonra")
    _, errors, _ = _extract_claude_blocks([{"type": "tool_result", "is_error": True, "content": "x " * 95 + SECRETS["bearer"]}])
    assert errors[0].endswith(SECRETS["bearer"][-6:])  # whole here, so the later check can see it


def test_tags_and_links_with_a_secret_stay_out_of_the_packets(tmp_path, monkeypatch):
    from brain_eleven.vault.compilations import compile_candidates, compile_prepare

    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    vault = tmp_path / "kasa"
    init_vault(vault)
    key = "AKIA" + "ABCDEFGHIJKLMNOP"  # its detector is case-sensitive: a lowered copy would pass
    for i in range(3):
        path = vault / f"Bilgi/Kavramlar/k{i}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\ntype: learning\ntitle: Kap {i}\ntags: [docker, {key}]\n---\n\nKap dersi {i}. [[{key}]] [[yok-{i}]]\n", encoding="utf-8")
    sync_vault(vault)
    for out in (compile_prepare(vault, tag="docker"), compile_candidates(vault, min_lessons=2), dream_prepare(vault, days=99999)):
        assert "docker" in json.dumps(out) and key.casefold() not in json.dumps(out).casefold()
