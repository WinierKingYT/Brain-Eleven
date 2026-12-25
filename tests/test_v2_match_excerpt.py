"""Sentence-based excerpts of long notes."""

from __future__ import annotations

from brain_eleven.vault.index import build_match_excerpt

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
