"""Deterministic safety gate for content entering canonical memory."""

import re
from dataclasses import dataclass
from typing import Dict

from .secret_check import contains_secret


POLICY_NAME = "capture_safety_v1"
MAX_MEMORY_LENGTH = 6000
MAX_MULTILINE_COUNT = 80
MAX_RAW_TRANSCRIPT_LIKENESS = 4


@dataclass(frozen=True)
class CaptureSafetyResult:
    """The stable, content-free result returned by the capture safety gate."""

    accepted: bool
    reason: str = ""
    policy: str = POLICY_NAME

    def to_dict(self) -> Dict[str, object]:
        return {
            "accepted": self.accepted,
            "reason": self.reason,
            "policy": self.policy,
        }


class CaptureSafetyError(ValueError):
    """Raised when unsafe content attempts to enter a canonical write path."""

    def __init__(self, result: CaptureSafetyResult):
        self.result = result
        super().__init__(result.reason)


_PRIVATE_KEY = re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")
_BEARER_TOKEN = re.compile(
    r"(?:authorization\s*:\s*)?bearer\s+[A-Za-z0-9._~+/=-]{16,}",
    re.IGNORECASE,
)
_API_KEY = re.compile(
    r"(?:"
    r"gh[pousr]_[A-Za-z0-9_]{20,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|"
    # Not inside a word: "task-..." / "risk-..." note slugs are not keys.
    # An escaped newline (\\n) or URL escape (%3D) right before the key still counts as a boundary.
    r"(?:(?<![A-Za-z0-9])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))sk-(?:proj-)?[A-Za-z0-9_-]{20,}|"
    r"sk_(?:live|test)_[A-Za-z0-9]{16,}|"
    r"AKIA[0-9A-Z]{16}"
    r")"
)
_NAMED_SECRET = re.compile(
    r"\b(?:api[_-]?key|secret[_-]?key|client[_-]?secret|"
    r"access[_-]?token|refresh[_-]?token|bearer[_-]?token)\s*[:=]\s*(?:"
    r"['\"][^'\"\r\n]{12,}['\"]|[A-Za-z0-9._~+/=-]{16,})",
    re.IGNORECASE,
)
_PASSWORD_ASSIGNMENT = re.compile(
    r"(?:^|[^A-Za-z0-9])(?:password|passwd|pwd)\s*[:=]\s*(?:"
    r"['\"][^'\"\r\n]{4,}['\"]|[^\s;,\r\n]{8,})",
    re.IGNORECASE,
)
_AUTHORIZATION_VALUE = re.compile(
    r"\bauthorization\s*:\s*(?:basic\s+[A-Za-z0-9+/=]{8,}|"
    r"[A-Za-z][A-Za-z0-9_-]*\s+[A-Za-z0-9._~+/=-]{16,})",
    re.IGNORECASE,
)
_SESSION_SECRET = re.compile(
    r"\b(?:session(?:_id)?|sid|access_token|auth(?:_token)?)\s*[:=]\s*[^\s;,\r\n]{12,}",
    re.IGNORECASE,
)
_COOKIE_SECRET = re.compile(
    r"\bcookie\s*:\s*(?:(?!\bcookie\s*:)[^\r\n])*\b"  # stops at the next "cookie:", so one long line stays fast
    r"(?:session|sid|access_token|auth(?:_token)?)=[^\s;,\r\n]{12,}",
    re.IGNORECASE,
)
_CONNECTION_SECRET = re.compile(
    r"\b(?:https?|postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp)://"
    r"[^\s:@/]+:[^\s@/]{4,}@",
    re.IGNORECASE,
)
_TRANSCRIPT_ROLE = re.compile(r"^\s*(?:user|assistant|system|human|claude|chatgpt)\s*:", re.IGNORECASE)


class CaptureSafetyPolicy:
    """Single deterministic policy for every memory-capture write path."""

    name = POLICY_NAME

    def evaluate(self, content: str) -> CaptureSafetyResult:
        return _evaluate_capture(content)


DEFAULT_CAPTURE_SAFETY_POLICY = CaptureSafetyPolicy()


def evaluate_capture(content: str) -> CaptureSafetyResult:
    """Evaluate content against the default canonical capture policy."""
    return DEFAULT_CAPTURE_SAFETY_POLICY.evaluate(content)


def contains_any_secret(content: str) -> bool:
    """Return True if *content* matches any structural secret/credential pattern."""
    value = str(content or "")
    if _PRIVATE_KEY.search(value):
        return True
    return any(
        pattern.search(value)
        for pattern in (
            _BEARER_TOKEN,
            _API_KEY,
            _NAMED_SECRET,
            _PASSWORD_ASSIGNMENT,
            _AUTHORIZATION_VALUE,
            _SESSION_SECRET,
            _COOKIE_SECRET,
            _CONNECTION_SECRET,
        )
    )


def has_secret(text: str) -> bool:
    """True when either detector matches; every path that writes a note or gives one to an agent uses both."""
    return contains_secret(text) or contains_any_secret(text)


_KEY_BLOCK_MARK = re.compile(r"-----(BEGIN|END) (?:[A-Z0-9 ]+ )?PRIVATE KEY(?: BLOCK)?-----")
# A label alone on its line ("password:") hides its value on the next one. Only a value-like word counts, so
# "password:" above "minimum_length: 12" stays.
_VALUE_WORD = re.compile(r"\s*(?:(?=\S*\d)(?=\S*[^\W\d_])\S{8,}|[^\s:]{12,}\s*$)")
_PUTTY_KEY = re.compile(r"\bPrivate-Lines:\s*(\d{1,4})", re.IGNORECASE)  # anywhere: a quoted key has "> " before it
_HEADING = re.compile(r"\s*(#{1,6}(?:\s+\d{4}-\d\d-\d\d(?!\S))?)\s")


def _hidden_line(raw: str) -> str | None:
    """A hidden heading leaves an empty one: without it the text below would read as part of the section above."""
    head = _HEADING.match(raw)
    return f"{head[1]} [redacted]" if head else None


def scrub_lines(text: str) -> list[str | None]:
    """The lines of *text*, with ``None`` in place of each line of a private-key block or with a secret (a heading: ``# [redacted]``)."""
    lines = (text or "").splitlines()
    if not _KEY_BLOCK_MARK.search(text or "") and not _PUTTY_KEY.search(text or "") and not has_secret(text or ""):
        return list(lines)  # one look at the whole text: a hit in a line is always a hit here too
    out: list[str | None] = []
    in_block = False
    putty_lines = 0
    for raw in lines:
        marks = _KEY_BLOCK_MARK.findall(raw)
        in_key = in_block or bool(marks) or putty_lines > 0
        putty_lines = int(found[1]) if (found := _PUTTY_KEY.search(raw)) else max(0, putty_lines - 1)
        if marks:
            in_block = marks[-1] == "BEGIN"  # one line can close a block and open the next
        out.append(None if in_key or found else _hidden_line(raw) if has_secret(raw) else raw)
    if has_secret("\n".join(line for line in out if line)):
        label = -1
        for idx, line in enumerate(out):
            if not line or not line.strip():
                continue
            if label >= 0 and _VALUE_WORD.match(line) and has_secret(f"{lines[label]}\n{line}"):
                out[label], out[idx] = _hidden_line(lines[label]), None  # a label left alone would read as a list item of its own
            else:
                label = idx
    return out


def scrub_text(text: str) -> str:
    """*text* without its private-key blocks and secret lines."""
    return "\n".join(line for line in scrub_lines(text) if line is not None).strip()


def _evaluate_capture(content: str) -> CaptureSafetyResult:
    """Accept atomic memories and reject structural credential/transcript evidence."""
    value = str(content or "")
    if contains_any_secret(value):
        return CaptureSafetyResult(False, "potential_secret")
    if len(value) > MAX_MEMORY_LENGTH:
        return CaptureSafetyResult(False, "payload_too_large")

    lines = value.splitlines()
    if len(lines) > MAX_MULTILINE_COUNT:
        return CaptureSafetyResult(False, "too_many_lines")
    role_lines = sum(1 for line in lines if _TRANSCRIPT_ROLE.match(line))
    if role_lines >= MAX_RAW_TRANSCRIPT_LIKENESS and len(value) >= 350:
        return CaptureSafetyResult(False, "transcript_like")
    return CaptureSafetyResult(True)


def require_safe_capture(content: str) -> CaptureSafetyResult:
    """Return an accepted result or raise before any canonical write occurs."""
    result = evaluate_capture(content)
    if not result.accepted:
        raise CaptureSafetyError(result)
    return result


__all__ = [
    "POLICY_NAME",
    "MAX_MEMORY_LENGTH",
    "MAX_MULTILINE_COUNT",
    "MAX_RAW_TRANSCRIPT_LIKENESS",
    "CaptureSafetyResult",
    "CaptureSafetyError",
    "CaptureSafetyPolicy",
    "DEFAULT_CAPTURE_SAFETY_POLICY",
    "contains_any_secret",
    "evaluate_capture",
    "has_secret",
    "require_safe_capture",
    "scrub_lines",
    "scrub_text",
]
