import time

import pytest

from brain_eleven.runtime.secret_check import contains_secret
from brain_eleven.vault.writer import validate_note_content_safe


def test_bold_english_label_rejected():
    assert contains_secret("**password:** Kedi1234!x")


def test_table_value_cell_rejected():
    assert contains_secret("| şifre | Kedi1234!x |")


def test_plain_prose_passes():
    assert not contains_secret("şifre filtresi düzeltildi")


def test_empty_table_passes():
    table = "| şifre | açıklama |\n|---|---|\n| parola | kullanıcıdan alınır |"
    assert not contains_secret(table)


def test_task_name_passes():
    assert not contains_secret("task-20261224-124154-sifre-filtresi")


@pytest.mark.parametrize(
    "line",
    [
        "| Token | 128k/200k |",
        "| token | 24821abc |",
        "| token | gpt-4o-mini |",
        "token: gpt-4o-mini",
        "| token | claude-opus-4-5 |",
        "| token | ~12K/istek |",
        "| token | p95=1200ms |",
        "| token | 2026-12-24T10:00 |",
        "max_token: 4096tokens",
        "| password | auth.py:123 |",
        "| secret | secret_check.py:24 |",
        "**token:** claude-opus-4-5-20261101",
        "| api key | src/brain_eleven/runtime/check2.py |",
        "| password | src/auth2.py |",
        "| şifre | brain_eleven/runtime/secret_check2.py |",
        "| password | auth.py:L123 |",
        "**password:** auth.py:L123",
        "**password:** **src/auth2.py**",
        "| parola | task-20261224-124154-sifre-filtresi |",
        "**password:** task-20261224-124154",
        "| token | **claude-opus-4-5** |",
        "| token | **2026-12-24T10:00** |",
        "| token | **128k/200k** |",
        "**password:** auth.py:123).",
        "**password:** foo.cpp:12",
        "| password | `auth.py`, |",
        "| password | TSK-20261224-ab12cd |",
        "**password:** TSK-20261224-ab12cd-sifre-filtresi",
    ],
)
def test_ordinary_note_lines_pass(line):
    assert not contains_secret(line)
    validate_note_content_safe(line)


@pytest.mark.parametrize(
    "line",
    [
        "**password:** Kedi1234!x",
        "| şifre | Kedi1234!x |",
        "| Şifre: | Kedi1234!x |",
        "| WiFi şifresi | Kedi1234!x |",
        "`password`: Kedi1234!x",
        "| token | 9f8a7b6c5d4e3f2a1b0c |",
        "**api key:** Zx81QmPl0aVn44TyRe",
        "| secret | 550e8400-e29b-41d4-a716-446655440000 |",
        "| token | **9f8a7b6c5d4e3f2a1b0c** |",
        "**token:** **9f8a7b6c5d4e3f2a1b0c**",
        "| şifre | **Kedi1234!x** |",
        "| password | **Kedi1234.x** |",
        "**password:** task-Kedi1234!x",
        "**password:** Kedi.abc:L4zy!Panda9",
        "| password | x.py:12-Kedi!x9 |",
        "| şifre | a.md,Kedi1234!x |",
        "**password:** auth.py,Kedi1234!x",
        "**password:** task-20261224-124154!Kedi9x",
        "**şifre:** task-Kedi12!x",
        "password: __Kedi12",
        "password: *_*Kedi123",
        "| password | __Kedi12 |",
        "**password:** **Kedi12**",
    ],
)
def test_credential_lines_rejected(line):
    assert contains_secret(line)


@pytest.mark.parametrize(
    "unit", ["| ", "|password", "| token | abcdefghij1-", "password: a1.", "token: a1-", "| a a a ", "password: ****", "|password|a.py:1.", "password: task-"]
)
def test_long_input_stays_fast(unit):
    text = (unit * 100_000)[:100_000]
    start = time.perf_counter()
    contains_secret(text)
    assert time.perf_counter() - start < 2.0


_BODY = "Ab1" * 16


@pytest.mark.parametrize(
    "prefix",
    ["sk-proj-", "sk-ant-api03-", "sk-", "github_pat_", "glpat-", "gsk_", "GOCSPX-", "xapp-1-", "ASIA", "-----BEGIN ENCRYPTED "],
)
def test_known_key_prefixes_rejected(prefix):
    tail = {"ASIA": "ABCDEFGH12345678", "-----BEGIN ENCRYPTED ": "PRIVATE KEY-----"}.get(prefix, _BODY)
    assert contains_secret(f"anahtar {prefix}{tail} burada")


@pytest.mark.parametrize(
    "line",
    ["sk-ant-your-api-key-goes-here-please", "task-20261224-124154-sifre-filtresi-ve-uzun-bir-ad", '"apiKey": "openai"', "risk-proj-2026-uzun-bir-proje-adi-burada"],
)
def test_key_prefix_lookalikes_pass(line):
    assert not contains_secret(line)
