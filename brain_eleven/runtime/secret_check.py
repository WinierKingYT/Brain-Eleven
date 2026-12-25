"""Secret-leakage protection for model-facing context."""

from __future__ import annotations

import re
import unicodedata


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


# Start of a key. An escaped newline or a URL escape right before it also counts ("\\nsk-...", "%3Dsk-...").
_B = r"(?:(?<![A-Za-z0-9])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))"
_PEM_HEADER = r"-----BEGIN (?:[A-Z0-9]{2,12} ){0,3}PRIVATE KEY(?: BLOCK)?-----"

# "şifre", "parola" with a possessive ending; "ş" and "ı" also as a note that mixes ANSI and UTF-8 lines stores them:
# U+FFFD, or the two ANSI letters of their UTF-8 bytes ("ÅŸ", "Ä±").
_I = r"(?:[iıİ\ufffd]|Ä[±°])"
_TR_PASSWORD = r"(?:(?:[şs\ufffd]|Å[Ÿž])" + _I + r"fre|parola)(?:m|s" + _I + r"|[mn]" + _I + r"z)?"

# Keys known by their own shape: precise enough for program code too.
KEY_PATTERNS = (
    re.compile(_B + r"gh[pousr]_[A-Za-z0-9_]{20,}"),
    re.compile(_B + r"xox[baprs]-[A-Za-z0-9-]{16,}"),
    re.compile(_B + r"(?:AKIA|ASIA)(?![0-9A-Z]{9}EXAMPLE)[0-9A-Z]{16}\b"),
    re.compile(_B + r"[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"),  # Stripe
    re.compile(r"(?<![0-9])\d{8,10}:AA[A-Za-z0-9_-]{32,}"),  # Telegram bot
    re.compile(r"(?i)\b(?:Account|SharedAccess)Key=[A-Za-z0-9+/]{40,}"),  # Azure
    re.compile(r"\bPrivate-Lines: \d"),  # PuTTY .ppk
    # A key block with a body; the bare header is also a string constant in crypto libraries.
    re.compile(_PEM_HEADER + r"[\s\S]{0,200}?[A-Za-z0-9+/]{40}"),
    # OpenAI, Anthropic, OpenRouter; a digit is required so a worded placeholder passes.
    re.compile(_B + r"sk-(?:(?:proj|ant|svcacct|admin|or)-(?=[A-Za-z_-]{0,200}\d)[A-Za-z0-9_-]{20,}|(?=[A-Za-z]{0,200}\d)[A-Za-z0-9]{32,})"),
    re.compile(_B + r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(_B + r"glpat-[A-Za-z0-9_-]{20,}"),
    re.compile(_B + r"(?:gsk_|whsec_|GOCSPX-|pypi-AgE)[A-Za-z0-9_-]{24,}"),  # Groq, Stripe webhook, Google OAuth, PyPI
    re.compile(_B + r"xapp-\d-[A-Za-z0-9-]{20,}"),
    re.compile(_B + r"SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"),  # SendGrid
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(_B + r"AIza[0-9A-Za-z_-]{30,}"),  # Google / Gemini
    re.compile(_B + r"hf_[A-Za-z0-9]{30,}"),  # Hugging Face
    re.compile(_B + r"npm_[A-Za-z0-9]{30,}"),
    re.compile(r"(?i)discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d{15,}/[A-Za-z0-9_-]{30,}"),
    re.compile(r"_\|WARNING:-DO-NOT-SHARE-THIS"),  # Roblox login cookie
)

# A label or a loose prefix followed by some value: right for notes, but in program code these are ordinary expressions.
LABEL_PATTERNS = (
    re.compile(r"\b(?:sk|rk|pk)_[A-Za-z0-9_-]{16,}\b"),
    re.compile(_PEM_HEADER),
    re.compile(r"(?i)\b(?:api[_ -]?key|secret|password|passwd|token|credential|aws[_ -]?secret[_ -]?access[_ -]?key)\s*[:=]\s*['\"]?[^\s'\"]{12,}"),
    # Turkish labels. The value must mix letters and digits, so prose such as "parola: kullanıcıdan alınır" passes.
    re.compile(
        r"(?i)(?<![^\W_])" + _TR_PASSWORD + r"[*_]{0,3}\s{0,5}[:=][*_]{0,3}\s{0,5}['\"`]?"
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
        r"(?i)\|[^|\n]{0,40}?(?<![^\W_])(?:" + _TR_PASSWORD + r"|password|passwd)"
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


_SECRET_PATTERNS = KEY_PATTERNS + LABEL_PATTERNS


def contains_secret(text: str) -> bool:
    text = unicodedata.normalize("NFC", text)  # "ş" typed as s + cedilla
    return any(pattern.search(text) is not None for pattern in _SECRET_PATTERNS)

