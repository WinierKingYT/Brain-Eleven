"""Detect corrections / lasting preferences in a short user message and match them to existing rules.

Stdlib + sibling helpers only. Never logs and never writes; callers decide what to store
(and must never store the message text).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from .frontmatter import decode_note_bytes, parse_note
from .paths import is_safe_vault_file
from .search_text import meaningful_tokens, normalize_turkish, token_matches

# A correction is a short, hand-typed sentence; longer text is almost always pasted logs/code/specs.
MAX_CHARS = 400
MAX_LINES = 5
# Rule files are small; cap reads so a huge or hostile file cannot slow the hook.
_MAX_RULE_BYTES = 200_000
_MAX_RULE_LINES = 300
# One shared word ("rapor") is too weak a sign of the same rule, so at least two must match.
_MIN_SHARED = 2
# The user paraphrases a rule, so 60% of the shorter side is enough; demanding the whole sentence would miss repeats.
_MIN_COVERAGE = 0.6
# token_matches gives 0.65 for a 3-letter shared prefix and 1.0 for equal words; below that is unrelated.
_MIN_TOKEN_MATCH = 0.65
_HEAD_CHARS = 60

_TAG_RE = re.compile(r"</?(task-notification|system-reminder|agent-message|command-[a-z-]+|local-command[a-z-]*)\b")

# All patterns run on normalize_turkish() output (ASCII, lowercase), so suffixes/case need no extra care.
_QUESTION_RE = re.compile(r"\?|\b(ne|nasil|neden|niye|kim|kac|hangi|nerede)\b|\bm[iu]\b|\bmisin\w*|\bmusun\w*")
_PROGRESSIVE_RE = re.compile(r"\b\w+(iyor|uyor)\w*\b")  # "-yor" = a report, not an instruction
_NEG_IMPERATIVE_RE = re.compile(r"\b[a-z]{3,}m[ae](masin|mesin|yin|yiniz|dan)?\b")  # silme, sormadan, dokunmayin
_PAST_2ND_RE = re.compile(r"\b[a-z]{3,}(m[iu]ssin|m[iu]ssiniz|[td][iu]n|[td][iu]niz)\b")  # yapmissin, yaptin

_STRONG_PATTERNS = tuple(
    re.compile(p)
    for p in (
        # "I had said / had not said / had wanted": reference to an earlier instruction
        r"\bde(me)?(mis|di)(tim|m|k|n|niz)\b",
        r"\b[a-z]{2,}m[iu]s(tim|tum|tik|tuk)\b",
        r"\b(istemedim|kastetmedim|kastetmemistim)\b",
        # explicit "not like that / misunderstood"
        r"\b(oyle|boyle|soyle) degil\b",
        r"\byanlis (anla|yap|olmus|oldu)\w*",
        r"\b(bu|bunu|o|onu) (olmamis|olmadi|yanlis)\b",
        r"^hayir\W+hayir\b",
        r"\bhayir\b.*\bdegil\b",
        # first-person lasting preference
        r"\b(istemiyorum|istemem|istemiyoruz)\b.{3,}|.{3,}\b(istemiyorum|istemem|istemiyoruz)\b",
        r"\btercih (ederim|ediyorum|ederiz)\b",
        r"\baklinda (tut|olsun)\b",
    )
)


def _blocked(text: object, is_subagent: bool) -> bool:
    if is_subagent or not isinstance(text, str):
        return True
    stripped = text.strip()
    if not stripped:
        return True
    # Tagged / wrapped automatic messages and slash commands are not the user's own words.
    if stripped.startswith(("<", "/")) or _TAG_RE.search(stripped):
        return True
    if len(stripped) > MAX_CHARS or stripped.count("\n") >= MAX_LINES or "```" in stripped:
        return True
    return False


def is_correction(text: str, *, is_subagent: bool = False) -> bool:
    try:
        if _blocked(text, is_subagent):
            return False
        n = " ".join(normalize_turkish(text.strip()).split())
        if len(n.split()) < 2:  # one word alone is never enough
            return False
        for pat in _STRONG_PATTERNS:
            if pat.search(n):
                return True
        if len(n.split()) < 3:  # a marker phrase alone ("bundan sonra") carries no instruction
            return False
        asked = bool(_QUESTION_RE.search(n))
        # "bundan sonra" + an instruction (not a question about the future)
        if re.search(r"\bbundan (sonra|boyle)\b", n) and not asked:
            return True
        # "bir daha" + negative imperative
        if re.search(r"\bbir daha\b", n) and _NEG_IMPERATIVE_RE.search(n) and not asked:
            return True
        # "again / still" + a past-tense verb addressed to the agent
        if re.search(r"\b(yine|tekrar|gene)\b", n) and _PAST_2ND_RE.search(n):
            return True
        # absolute words + negative imperative
        if re.search(r"\b(asla|hicbir zaman|kesinlikle)\b", n) and _NEG_IMPERATIVE_RE.search(n) and not asked:
            return True
        # "always" + instruction: not a question, not a "-yor" observation
        if re.search(r"\b(her zaman|daima)\b", n) and not asked and not _PROGRESSIVE_RE.search(n):
            return True
        return False
    except Exception:
        return False


def rule_hash(line: str) -> str:
    return hashlib.sha256(normalize_turkish(line.strip()).encode("utf-8")).hexdigest()[:12]


def _safe_project(project: object) -> str | None:
    if not isinstance(project, str):
        return None
    clean = project.strip()
    if not clean or any(c in clean for c in "/\\:") or ".." in clean or any(ord(c) < 32 for c in clean):
        return None
    return clean


_BULLET_RE = re.compile(r"^(?:[-*+]\s+|\d+[.)]\s+)")


def _rule_files(project: object) -> list[str]:
    files = ["Companion/Kurallar.md"]
    safe = _safe_project(project)
    if safe:  # another project's file is never in this list
        files.append(f"Projeler/{safe}/Kurallar.md")
    return files


def _rules_in(vault: str | Path, rel: str) -> list[str]:
    try:
        root = Path(vault)
        path = root / rel
        if not path.is_file() or not is_safe_vault_file(root, path):
            return []
        with path.open("rb") as fh:
            raw = fh.read(_MAX_RULE_BYTES)
        fm, body = parse_note(decode_note_bytes(raw))
        if str(fm.get("visibility") or "public").strip().lower() == "private":
            return []
        if str(fm.get("validity") or "valid").strip().lower() == "rejected":
            return []
    except Exception:
        return []
    out: list[str] = []
    for line in body.splitlines()[:_MAX_RULE_LINES]:
        s = line.strip()
        if not s or s.startswith(("#", "<!--", "---", ">")):
            continue
        s = _BULLET_RE.sub("", s).strip()
        if s:
            out.append(s)
    return out


def _similarity(msg_tokens: list[str], rule_tokens: list[str]) -> float:
    if not msg_tokens or not rule_tokens:
        return 0.0
    m, r = set(msg_tokens), set(rule_tokens)
    shared = sum(1 for q in m if any(token_matches(q, d) >= _MIN_TOKEN_MATCH for d in r))
    if shared < _MIN_SHARED:
        return 0.0
    cover = shared / min(len(m), len(r))
    return cover if cover >= _MIN_COVERAGE else 0.0


def find_similar_rule(vault: str | Path, text: str, project: str | None) -> dict | None:
    try:
        msg = meaningful_tokens(text)
        if len(msg) < _MIN_SHARED:
            return None
        best: tuple[float, str, str] | None = None
        for rel in _rule_files(project):
            for line in _rules_in(vault, rel):
                score = _similarity(msg, meaningful_tokens(line))
                if score and (best is None or score > best[0]):
                    best = (score, line, rel)
        if best is None:
            return None
        _, line, rel = best
        return {"head": line[:_HEAD_CHARS], "hash": rule_hash(line), "rel_path": rel}
    except Exception:
        return None


def classify(vault: str | Path, text: str, project: str | None, *, is_subagent: bool = False) -> dict | None:
    if not is_correction(text, is_subagent=is_subagent):
        return None
    hit = find_similar_rule(vault, text, project)
    if hit:
        return {"kind": "kural_vardi", "rule_hash": hit["hash"], "rule_head": hit["head"]}
    return {"kind": "yeni", "rule_hash": None, "rule_head": None}


def rule_head_for_hash(vault: str | Path, project: str | None, h: str) -> str | None:
    if not h:
        return None
    try:
        for rel in _rule_files(project):
            for line in _rules_in(vault, rel):
                if rule_hash(line) == h:
                    return line[:_HEAD_CHARS]
    except Exception:
        return None
    return None
