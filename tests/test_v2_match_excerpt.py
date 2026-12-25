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
    for start in ("```\n" + "satir\n" * 100 + "```", "```a``` b"):
        body = f"# Not\n\n{start}\n\nZıpkın burada.\n\n```\nson\n```\n\n{_pad(5)}"
        assert build_match_excerpt(body, ["zipkin"], max_chars=32) == "# Not\n…\nZıpkın burada.\n…"


def test_heading_and_same_stem_point_to_the_answer():
    body = f"# Not\n\n{_pad(8)}\n\n## Zıpkın bakımı\n\nHer ay yağ sürülür.\n\n## Son\n\nÖlçerken cetvel şart.\n\n{_pad(8)}"
    assert "Her ay yağ sürülür." in build_match_excerpt(body, ["zipkin", "kayit"], max_chars=120)
    assert "Ölçerken cetvel şart." in build_match_excerpt(body, ["olcerin"], max_chars=120)
