"""Secret-leakage protection for model-facing context."""

from __future__ import annotations

import re


# What follows a password label but only points somewhere: a file path (line number optional) or a task id. The whole
# value must be the reference: only a few closing marks may follow it.
_PASSWORD_REFERENCE = (
    r"(?:(?:task-\d{8}-\d{6}|tsk-\d{8}-[0-9a-f]{6})(?:-[a-z0-9-]{1,80})?"  # orchestrator tasks, tasks.py ids
    r"|[\w./\\~-]{0,200}\.(?:(?:py|md|txt|json|toml|ya?ml|ini|cfg|env|jsx?|tsx?|cs|java|go|rs|sh|ps1|sql|html|css|lua|csv|"
    r"xml|log)(?::L?\d{1,7}(?:-L?\d{1,7})?)?|[a-z]{1,6}:L?\d{1,7}(?:-L?\d{1,7})?))"
    r"[*_`'\".,;:)\]]{0,6}(?=[\s|]|$)"
)
# Checked behind any markup, but the markup itself still counts toward the value's length; only markup that wraps a
# quote is skipped.
_PASSWORD_VALUE_START = (
    r"(?![*_`'\"]{0,3}+(?:https?://|\$\{|argon2|bcrypt|scrypt|pbkdf2|sha-?\d|" + _PASSWORD_REFERENCE + r"))"
    r"(?:[*_]{0,3}['\"`])?"
)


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
    # Bold/marked "password:" labels; value must mix letters and digits and not be a file:line reference.
    re.compile(
        r"(?i)(?<![^\W_])(?:password|passwd)[*_`]{0,3}\s{0,5}[:=][*_`]{0,3}\s{0,5}" + _PASSWORD_VALUE_START +
        r"(?=[^\s'\"`]{0,200}\d)(?=[^\s'\"`]{0,200}[^\W\d_])[^\s'\"`]{8,}"
    ),
    # Markdown table: a cell ending in a password label, then a value cell like the one above.
    re.compile(
        r"(?i)\|[^|\n]{0,40}?(?<![^\W_])(?:[şs]ifre(?:m|s[iıİ])?|parola(?:m|s[iıİ])?|password|passwd)"
        r"[*_`]{0,3}:?[*_`]{0,3}\s{0,20}\|\s{0,20}" + _PASSWORD_VALUE_START +
        r"(?=[^\s|'\"`]{0,200}\d)(?=[^\s|'\"`]{0,200}[^\W\d_])[^\s|'\"`]{8,}"
    ),
    # token/secret/api key in bold or table form: notes use these words for counts, models and paths, so only a
    # clearly key-like value counts (16+ characters, an unbroken run of 12, no . / : ~).
    re.compile(
        r"(?i)(?<![^\W_])(?:secret|token|api[_ -]?key)[*_`]{0,3}"
        r"(?:\s{0,5}[:=][*_`]{0,3}\s{0,5}|:?[*_`]{0,3}\s{0,20}\|\s{0,20})[*_`'\"]{0,3}+"
        r"(?=[a-z0-9_+=-]{0,200}\d)(?=[a-z0-9_+=-]{0,200}[a-z])(?=[a-z0-9_+=-]{0,200}?[a-z0-9]{12})"
        r"[a-z0-9_+=-]{16,200}(?=\.?(?:[\s|'\"`*,;)\]]|$))"
    ),
)


def contains_secret(text: str) -> bool:
    return any(pattern.search(text) is not None for pattern in _SECRET_PATTERNS)

