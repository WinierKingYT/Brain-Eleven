"""Secret-leakage protection for model-facing context."""

from __future__ import annotations

import re


_SECRET_PATTERNS = (
    re.compile(r"\b(?:sk|rk|pk)_[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\b(?:api[_ -]?key|secret|password|passwd|token|credential|aws[_ -]?secret[_ -]?access[_ -]?key)\s*[:=]\s*['\"]?[^\s'\"]{12,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{30,}"),  # Google / Gemini
    re.compile(r"(?<![A-Za-z0-9])hf_[A-Za-z0-9]{30,}"),  # Hugging Face
    re.compile(r"(?<![A-Za-z0-9])npm_[A-Za-z0-9]{30,}"),
    re.compile(r"(?i)discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d{15,}/[A-Za-z0-9_-]{30,}"),
    re.compile(r"_\|WARNING:-DO-NOT-SHARE-THIS"),  # Roblox login cookie
    # Turkish labels. The value must mix letters and digits, so prose such as "parola: kullanıcıdan alınır" passes.
    re.compile(
        r"(?i)(?<![^\W_])(?:[şs]ifre|parola)(?:m|s[iıİ])?[*_]{0,3}\s{0,5}[:=][*_]{0,3}\s{0,5}['\"`]?"
        r"(?!https?://|\$\{|argon2|bcrypt|scrypt|pbkdf2|sha-?\d)"
        r"(?=[^\s'\"`]{0,200}\d)(?=[^\s'\"`]{0,200}[^\W\d_])[^\s'\"`]{8,}"
    ),
    # Bold/marked English labels ("**password:** value"); value must mix letters and digits.
    re.compile(
        r"(?i)(?<![^\W_])(?:password|passwd|secret|token|api[_ -]?key)[*_]{0,3}\s{0,5}[:=][*_]{0,3}\s{0,5}['\"`]?"
        r"(?!https?://|\$\{|argon2|bcrypt|scrypt|pbkdf2|sha-?\d)"
        r"(?=[^\s'\"`]{0,200}\d)(?=[^\s'\"`]{0,200}[^\W\d_])[^\s'\"`]{8,}"
    ),
    # Markdown table: label cell, then a value cell with mixed letters and digits.
    re.compile(
        r"(?i)\|\s*[*_`]{0,3}(?:[şs]ifre(?:m|s[iıİ])?|parola(?:m|s[iıİ])?|password|passwd|secret|token|api[_ -]?key)[*_`]{0,3}\s*\|\s*['\"`]?"
        r"(?!https?://|\$\{|argon2|bcrypt|scrypt|pbkdf2|sha-?\d)"
        r"(?=[^\s|'\"`]{0,200}\d)(?=[^\s|'\"`]{0,200}[^\W\d_])[^\s|'\"`]{8,}"
    ),
)


def contains_secret(text: str) -> bool:
    return any(pattern.search(text) is not None for pattern in _SECRET_PATTERNS)

