"""Spots lasting decisions or lessons in a receipt summary and builds a ready `learn` command."""

from __future__ import annotations

import re
import unicodedata

# Receipts mostly report finished events (past tense), status or next steps. Lasting text either names a
# decision or cause (_CUES), or says how something behaves or must be done: a clause that ends in a
# non-past verb. Patterns see lower-case ASCII, so "çalışmıyor" and "calismiyor" are the same word.
_CUES = re.compile(
    r"""\bkarari?\s*: | \bkararlastir | \bkarar\s+(?:ver|al|kil) | \bvazgec | \bsecildi\b
    | \b(?:birakildi|donuldu|reddedildi)\b | \bise\s+yarama
    | \w\s+yerine\s.*(?:secildi|gecildi|kullan|[ae]c[ae]k|yor|m[ae]li)  # not "14 dk yerine 6 dk sürdü"
    | \bdegil\s+(?!ama\b|ancak\b|fakat\b|ve\b)\w
    | \beleven\b.*\b(?:iste(?:di|medi)|dedi|secti|onayladi|reddetti)\b
    | \bkural(?:i|iyla|lari|lariyla)\b.*\b(?:ekle|isle|guncelle|kon)
    | \b(?:hatasiydi|sorunuydu) | yuzunden | \bkok\s+neden | \b(?:sebebi|nedeni)(?:yle)?\b(?!\s+(?:arastir|aran|bil|bul|belli))
    | \bcunku\b
    | [dt][iu]g[iu](?:\s+icin|nd[ae]n)\b(?!.*\b(?:\w+m[ae]di|atlandi|isaretlendi|takildi|yeniden|tekrar|bekliyor)\b)
    | \bmeger\b | (?:yor|[aeiu]y)m[iu]s\b
    | \bbundan\s+(?:sonra|boyle)\b | \bartik\b.*[ae]c[ae]k | \bogrenildi\b | \basla\b | \bders\s*:
    | \b(?:root\ cause|decided|instead\ of|because|lesson|from\ now\ on
        |even\ when|unless|until|breaks|fails?\ (?:if|when|silently)|never|always|must|cannot|can't|do(?:es)?(?:\ not|n't))\b
    """,
    re.X,
)
_CLAUSE = re.compile(r"[.,;:!?()]+(?:\s+|$)|\s+(?:ama|ancak|fakat|cunku|yoksa)\s+")
_PENDING = re.compile(
    r"\b(?:henuz|hala|simdilik|sirada\w*|yarin|sonraki|kaldi"
    r"|bekl(?:iyor|en|er|emede)\w*|onay(?:i|a|in)?|(?:duzeltil|tamamlan|bitiril|bakil)m[ae]\w*)\b"
)
_OPEN_DEFECT = re.compile(r"\b(?:bakil|duzeltil|arastiril|birlestiril|incelen)(?:[ae]c[ae]k|[iu]yor)\b")
_RELEASE = re.compile(r"\d\.\d+\.\d|\b(?:main'de|birlesti|yayinda|yayinlandi|surum\w*)\b")
_DONE = re.compile(r"\b(?!(?:kendi|simdi|alti|kredi)\b)[a-z]+[dt][iu](?:lar|ler)?\b|\b(?:hazir|tamam)\b")
_CONDITION = re.compile(r"(?:[iu]nc[ae]|[dt][iu]g[iu]nd[ae]|[aeiu]rs[ae]|m[ae]d[ae]n|m[ae]k)\b")
# Clause endings, strongest first.
_MUST = re.compile(r"(?:m[ae]li|\w{2}s[iu]n(?:lar|ler)?|\bgerek(?:iyor|ir|li)?|\bsart|\blazim|\bzorunlu|\byasak|\bkullan(?:ma)?)$")
_NEVER = re.compile(r"(?:\w{2}m[ae](?:z|zlar|zler|yiz)|[iu]yoruz|m[ae]y[ae]c[ae]k)$")
_HABIT = re.compile(r"(?:m[iu]yor(?:lar)?|\w{2}(?<![ae]b)[aeiu][ln][iu]r|\b(?:kalir|olur|eder|verir))$")
_NOW = re.compile(r"\w[iu]yor(?:uz|lar)?$")
_NOW_STATUS = re.compile(r"\b(?:sur|gec|calis|gorun|incel|yaz|hazirl|ed|ist|\w{2,}(?<!boz)[aeiu][ln])[iu]yor(?:uz|lar)?$")
_TITLE_MAX = 60
PLACEHOLDER = "<dersi buraya yaz>"


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").replace("’", "'").lower().replace("ı", "i"))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


def _states_a_rule(clause: str, before: str, whole: str) -> bool:
    if _PENDING.search(clause):
        return False
    sentence = re.split(r"[.;]\s", before)[-1]
    done, condition = _DONE.search(sentence), _CONDITION.search(clause)
    if _MUST.search(clause):
        return not done  # "ses alındı ama tekrar alınmalı" is a to-do
    # "2.4 birleşti: liste sayfalı geliyor" and "artık donmuyor" describe the delivered work.
    if _RELEASE.search(sentence) or _OPEN_DEFECT.search(whole) or re.search(r"\bartik\b", clause):
        return False
    if _NEVER.search(clause):
        return True
    if _HABIT.search(clause):
        return bool(condition or not done)
    if not _NOW.search(clause) or _DONE.search(before):
        return False
    return not _NOW_STATUS.search(clause) or bool(condition and not _DONE.search(whole))


def looks_lasting(text: str) -> bool:
    folded = _fold(text[:4000] if text else "")  # keeps the scan fast on a pasted wall of text
    if _CUES.search(folded):
        return True
    start = 0
    for end in [m.span() for m in _CLAUSE.finditer(folded)] + [(len(folded), len(folded))]:
        if _states_a_rule(folded[start:end[0]], folded[:start], folded):
            return True
        start = end[1]
    return False


def _clean(text: str, extra: str = "") -> str:
    out = []
    for c in text or "":
        if c.isalnum() or c in " ._-" or c in extra:
            out.append(c)
        elif c.isspace():
            out.append(" ")
    return re.sub(r" +", " ", "".join(out)).strip().lstrip("- ")  # a leading dash would read as an option


def build_hint(summary: str, *, project: str, receipt_path: str, vault: str = "") -> dict | None:
    if not looks_lasting(summary):
        return None
    vault_arg = _clean(vault, "/:#+&(),'~[]{}=@")
    if vault_arg != vault:
        return None  # a path the shell could misread would send the lesson to another vault
    title = _clean(summary)[:_TITLE_MAX].strip() or "Ders"
    parts = ["python -m brain_eleven" + (f' --vault "{vault}"' if vault else "") + " learn", f'"{title}"', f'"{PLACEHOLDER}"']
    proj = _clean(project, "#+&(),")  # harmless inside double quotes in every shell
    if proj:
        parts.append(f'--project "{proj}"')
    parts.append(f'--source "{_clean(receipt_path, "/")}"')
    parts.append("--soz ajan")
    return {
        "ask": "Bu kayıtta kalıcı bir karar ya da ders var mı? Varsa ve kasada notu yoksa başlığı ve dersi yazıp komutu çalıştır.",
        "command": " ".join(parts),
    }
