"""Turkish-aware normalization and suffix-friendly prefix matching."""

from __future__ import annotations

import re
import unicodedata

_TR_FOLD = str.maketrans(
    {
        "İ": "i",
        "I": "i",
        "ı": "i",
        "Ğ": "g",
        "ğ": "g",
        "Ü": "u",
        "ü": "u",
        "Ş": "s",
        "ş": "s",
        "Ö": "o",
        "ö": "o",
        "Ç": "c",
        "ç": "c",
    }
)
_TOKEN_RE = re.compile(r"[a-z0-9]{2,}|\d+")

STOP_WORDS: frozenset[str] = frozenset(
    {
        # Turkish filler, pronouns, conjunctions, generic prompt verbs/nouns
        "acaba", "al", "ama", "ancak", "artik", "az", "bak", "bana", "bazi", "ben", "beni", "benim",
        "bir", "biraz", "biri", "birkaç", "biz", "bize", "bizi", "bu", "buna", "bunu", "bunlar",
        "burada", "cunku", "cok", "da", "daha", "dahi", "de", "degil", "di", "diye", "dosya", "dosyayi",
        "duzelt", "duzeltme", "ekle", "en", "et", "fakat", "fonksiyon", "fonksiyonu", "gel", "gibi",
        "gore", "goster", "hafta", "hangi", "hani", "hem", "hep", "hepsi", "her", "hic", "icin", "ile",
        "ise", "iste", "kadar", "karsi", "kez", "ki", "kim", "kime", "kimi", "kod", "kodu", "lutfen",
        "mi", "mu", "nasil", "ne", "neden", "nerede", "nereye", "niye", "ol", "olan", "olarak", "oldu",
        "olsun", "on", "ona", "onlar", "onu", "orada", "oyle", "satir", "sen", "seni", "senin", "sey",
        "simdi", "siz", "sonra", "su", "suna", "sunu", "sunlar", "tum", "var", "ve", "veya", "ver", "ya",
        "yada", "yani", "yap", "yapilacak", "yapilir", "yaz", "yok", "zaman", "zaten",
        # English filler & generic coding prompt words
        "about", "add", "all", "an", "and", "any", "are", "as", "at", "be", "been", "but", "by",
        "can", "change", "check", "code", "could", "did", "do", "does", "done", "file", "fix", "for",
        "from", "function", "get", "had", "has", "have", "help", "here", "how", "in", "into", "is",
        "it", "its", "just", "like", "line", "make", "may", "me", "more", "my", "need", "no", "not",
        "now", "of", "on", "one", "or", "our", "out", "please", "put", "see", "she", "should", "show",
        "so", "some", "such", "than", "that", "the", "their", "them", "then", "there", "these", "they",
        "this", "those", "to", "too", "up", "update", "use", "very", "was", "we", "were", "what",
        "when", "where", "which", "who", "why", "will", "with", "would", "you", "your",
    }
)


def normalize_turkish(text: str) -> str:
    """Fold Turkish and Latin characters cleanly into lowercase ASCII-friendly form."""
    if not text:
        return ""
    folded = text.translate(_TR_FOLD).lower()
    decomposed = unicodedata.normalize("NFKD", folded)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return unicodedata.normalize("NFKC", stripped)


def tokenize(text: str) -> list[str]:
    """Return normalized search tokens (words >= 2 chars or numeric tokens)."""
    return _TOKEN_RE.findall(normalize_turkish(text))


def meaningful_tokens(text: str) -> list[str]:
    """Return normalized tokens excluding common Turkish/English stop and filler words."""
    return [tok for tok in tokenize(text) if tok not in STOP_WORDS]


def _common_prefix_len(a: str, b: str) -> int:
    limit = min(len(a), len(b))
    idx = 0
    while idx < limit and a[idx] == b[idx]:
        idx += 1
    return idx


def token_matches(query_tok: str, doc_tok: str) -> float:
    """Score match strength between a normalized query token and document token."""
    if not query_tok or not doc_tok:
        return 0.0
    if query_tok == doc_tok:
        return 1.0
    shorter = min(len(query_tok), len(doc_tok))
    if shorter >= 3 and (doc_tok.startswith(query_tok) or query_tok.startswith(doc_tok)):
        return 0.75 if shorter >= 4 else 0.65
    shared = _common_prefix_len(query_tok, doc_tok)
    if shorter >= 6 and shared >= 5 and (shared / shorter) >= 0.80:
        return 0.55
    return 0.0


# Reports the harness sends as a prompt: the agent asked for them and their words match notes by chance.
# In real use they took about half of the note text given on messages.
_NOT_TYPED = (
    "<task-notification>",
    "another claude session sent a message:",
    "<agent-message from=",  # the same message as the hook gets it: the line above is added afterwards
    "<cross-session-message from=",
    "[system notification - not user input]",
    "stop hook feedback:",
    "this session is being continued from a previous conversation",
)


# Settings of the program itself, no request to the agent.
_SETTING_COMMANDS = frozenset(
    "add-dir agents clear compact config context copy cost doctor effort exit export fast help hooks ide login logout mcp memory"
    " model output-style permissions plugin privacy-settings quit release-notes rename resume rewind status statusline"
    " terminal-setup theme usage vim".split()
)


def is_setting_command(text: str) -> bool:
    words = text.split(maxsplit=1)
    return bool(words) and words[0].startswith("/") and words[0][1:] in _SETTING_COMMANDS


def is_harness_report(prompt: str) -> bool:
    return prompt.lstrip()[:60].casefold().startswith(_NOT_TYPED)
