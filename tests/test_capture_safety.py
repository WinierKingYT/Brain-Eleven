#!/usr/bin/env python3
"""Adversarial coverage for the deterministic canonical capture safety gate."""

import time

import pytest

from brain_eleven.runtime.capture_safety import (
    CaptureSafetyError,
    POLICY_NAME,
    _COOKIE_SECRET,
    contains_any_secret,
    evaluate_capture,
    require_safe_capture,
)
from brain_eleven.vault.init_vault import init_vault
from brain_eleven.vault.writer import VaultSafetyError, note_create, validate_note_content_safe


@pytest.mark.parametrize(
    "content",
    [
        "OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwxyz123456",
        "github_token=ghp_abcdefghijklmnopqrstuvwxyz1234567890",
        "Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345",
        'DATABASE_PASSWORD="correct-horse-battery-staple"',
        "-----BEGIN PRIVATE KEY-----\nvery-secret-material\n-----END PRIVATE KEY-----",
        "Cookie: session=abcdefghijklmnopqrstuvwxyz0123456789",
        "api_key=not-a-real-but-secret-looking-value",
        "postgresql://brain:secret-password@db.example.test:5432/brain",
        "https://user:secret-pass@api.example.test/v1",
    ],
)
def test_structural_secret_evidence_is_rejected(content):
    result = evaluate_capture(content)

    assert result.accepted is False
    assert result.reason == "potential_secret"
    assert result.policy == POLICY_NAME
    assert contains_any_secret(content) is True
    with pytest.raises(CaptureSafetyError):
        require_safe_capture(content)


def test_transcript_and_large_payloads_are_rejected():
    transcript = "\n".join(
        [
            "User: " + "A" * 100,
            "Assistant: " + "B" * 100,
            "User: " + "C" * 100,
            "Assistant: " + "D" * 100,
        ]
    )

    assert evaluate_capture(transcript).reason == "transcript_like"
    assert evaluate_capture("x" * 6001).reason == "payload_too_large"
    assert evaluate_capture("\n".join(["line"] * 81)).reason == "too_many_lines"


@pytest.mark.parametrize(
    "content",
    [
        "Token budgeting should reserve context for tool results.",
        "Password reset architecture needs rate limiting and audit logs.",
        "GitHub token rotation should be documented as an operational rule.",
    ],
)
def test_security_discussion_without_credential_structure_is_allowed(content):
    result = evaluate_capture(content)

    assert result.accepted is True
    assert result.to_dict() == {"accepted": True, "reason": "", "policy": POLICY_NAME}
    assert contains_any_secret(content) is False


def test_v2_vault_writer_rejects_secrets_before_creating_note(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    vault = tmp_path / "vault"
    init_vault(vault)

    with pytest.raises(VaultSafetyError):
        note_create(
            vault,
            "Bilgi/Kararlar/gizli.md",
            content="Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345",
        )

    assert not (vault / "Bilgi/Kararlar/gizli.md").exists()


_FAKE = "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r"


@pytest.mark.parametrize(
    "content",
    [
        "Gemini: AIza" + _FAKE,
        "GEMINI_API_KEY=AIza" + _FAKE,
        "hf_" + _FAKE,
        "npm_" + _FAKE,
        "https://discord.com/api/webhooks/123456789012345678/" + _FAKE * 2,
        "_|WARNING:-DO-NOT-SHARE-THIS.--" + _FAKE,
        "şifre: CokGizli123!",
        "Şifresi: CokGizli123!",
        "parola = CokGizli123!",
        "parola: `CokGizli123!`",
        "anahtar sk-" + _FAKE,
        "line\\nsk-" + _FAKE,
        "key%3Dsk-" + _FAKE,
        "**Şifre:** CokGizli123!",
        "- **Parola**: CokGizli123!",
        "wifi_sifre=CokGizli123",
    ],
)
def test_vault_write_rejects_common_key_formats(content):
    with pytest.raises(VaultSafetyError):
        validate_note_content_safe(content)


@pytest.mark.parametrize(
    "content",
    [
        "[[task-management-system-overview]]",
        "[[risk-degerlendirme-ve-planlama-notu]]",
        "Parola: kullanıcıdan alınır, notlara yazılmaz.",
        "Şifre: en az 12 karakter olmalı.",
        "Parola sıfırlama 24 saat geçerli.",
        "Şifre: argon2id ile saklanır",
        "Şifre: bcrypt(cost=12)",
        "Parola: https://site.com/reset/v2",
        "şifre: ${DB_PASS_V2}",
    ],
)
def test_vault_write_allows_ordinary_slugs_and_prose(content):
    validate_note_content_safe(content)


def test_long_line_of_cookie_labels_stays_fast():
    start = time.perf_counter()
    assert not contains_any_secret("cookie: x; " * 20_000)
    assert time.perf_counter() - start < 2.0
    assert contains_any_secret("cookie: x; " * 50 + "session=" + "abcdefgh" * 3)


def test_cookie_value_after_a_name_ending_in_cookie_is_caught():
    assert _COOKIE_SECRET.search("cookie: a_cookie: sid=" + "abcdefgh" * 2)
