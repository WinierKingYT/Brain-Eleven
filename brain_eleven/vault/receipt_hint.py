"""Spots lasting decisions or lessons in a receipt summary and builds a ready `learn` command."""

from __future__ import annotations

import re
import unicodedata

# Receipts mostly report finished events (past tense), status or next steps. Lasting text either names a
# decision (_CUES), or has a sentence about how something behaves or must be done, which ends a clause in
# a non-past verb. Patterns see lower-case ASCII, so "çalışmıyor" and "calismiyor" are the same word.
_CUES = re.compile(
    r"""\bkarari?\s*: | \bkararlastir | \bkarar\s+(?:ver|al|kil) | \bvazgec | \bsecildi[;:] | \bdonuldu\b
    | \w\s+yerine\s[^.;,]*(?:secildi|gecildi|kullan|[ae]c[ae]k|m[ae]li)  # not "14 dk yerine 6 dk sürdü"
    | \bdegil\s+(?!ama\b|ancak\b|fakat\b|ve\b)\w
    | \beleven\b.*\b(?:iste(?:di|medi)|dedi|secti|onayladi|reddetti)\b
    | \b(?:hatasiydi|sorunuydu) | yuzundendi | \bkok\s+neden
    | \b(?:sebebi|nedeni)(?:yle)?\b(?!\s+(?:arastir|aran|bil|bul|belli))
    # "çünkü pili bitmişti" and "kırık olduğu için silindi" are one-off causes
    | (?:\bcunku|[dt][iu]g[iu]\s+icin)\b(?!(?:[^.;]|\.\w)*(?:(?<!yor)[dt][iu]|bekliyor)\b)
    | \bmeger\b | (?:yor|[aeiu]y)m[iu]s\b
    | \bbundan\s+(?:sonra|boyle)\b | \bartik\b.*[ae]c[ae]k | \bogrenildi\b | \basla\b | \bders\s*:
    | \b(?:root\ cause|decided|instead\ of|because|lesson|from\ now\ on|never|always|cannot|can't|do(?:es)?(?:\ not|n't))\b
    """,
    re.X,
)
_SENTENCE = re.compile(r"[.;!?]+(?:\s+|$)")
_CLAUSE = re.compile(r"[,:()]+(?:\s+|$)|\s+(?:ama|ancak|fakat|cunku|yoksa)\s+")
# A sentence with one of these is about unfinished work, a release or the delivered work itself.
_STATUS = re.compile(
    r"\b(?:henuz|hala|simdilik|sirada\w*|yarin|haftaya|cuma\w*|pazartesi\w*|bu\s+(?:aksam|hafta)|sonraki|kaldi|eksik|artik|onay(?:i|a|in)?|bekl(?:iyor|en|er|emede)\w*"
    r"|(?:duzeltil|tamamlan|bitiril|bakil|arastiril|birlestiril|incelen)(?:m[ae]|[ae]c|[iu]y)\w*"
    r"|main'de|birlesti|yayinda|yayinlandi|surum\w*)\b|\d\.\d+\.\d"
)
_DONE = re.compile(r"\b(?!(?:kendi|simdi|alti|kredi)\b)[a-z]+(?:d|(?<!n)t)[iu](?:lar|ler)?\b|\b(?:hazir|tamam)\b")
_NEVER = re.compile(r"(?:\w{2}m[ae](?:z|zlar|zler|yiz)|[iu]yoruz|m[ae]y[ae]c[ae]k)$")
_RULE = re.compile(
    r"(?:m[ae]li|\w{2}s[iu]n(?:lar|ler)?|m[ae](?:k|s[iu]|l[ae]ri)\s+(?:gerek\w*|lazim)|\b(?:sart|zorunlu|yasak|kullan(?:ma)?)"
    r"|m[iu]yor(?:lar)?|\w{2}(?<![ae]b)[aeiu][ln][iu]r|\b(?:kalir|olur|eder|verir))$"
)
# "Düğme lambayı açıyor" only describes a feature, so a positive "-yor" needs a sign of harm or of a limit.
_BEHAVES = re.compile(r"\w[iu]yor(?:lar)?$")
_HARM = re.compile(
    r"\b(?:boz|bozul|kiril|cok|kes|kesil|kilitl|kilitlen|redded|engell|engellen|dusur|kaybol|kaybed|yut|atl|kop|kopar|takil"
    r"|yanil|yanilt|sap|kis|ez|ezil|cakis|sis|sizdir|gecik|yavasl|zorl|cek[iu]l|hata\s+ver|yok\s+say|geri\s+cevir)[iu]yor"
)
_LIMIT = re.compile(
    r"\w[dt][ae]n\s+(?:\w+\s+)?(?:fazla|cok|uzun|kisa|buyuk|kucuk|sik|sonra)\w*\b|\w{2}m[ae]d[ae]n\b"
    r"|\b(?:varsayilan|sessizce|bile|yanlis|hatali|bozuk|yarida)\b"
)
_TITLE_MAX = 60
PLACEHOLDER = "<dersi buraya yaz>"


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").replace("’", "'").lower().replace("ı", "i"))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


def _states_a_rule(sentence: str) -> bool:
    if _STATUS.search(sentence):
        return False
    for clause in _CLAUSE.split(sentence):
        if _NEVER.search(clause) or _RULE.search(clause):
            return True
        if _BEHAVES.search(clause) and (_HARM.search(clause) or _LIMIT.search(clause)):
            return True
        if _DONE.search(clause):
            return False  # what follows a finished event describes the result: "eklendi, 3 öğe gösteriyor"
    return False


def looks_lasting(text: str) -> bool:
    folded = _fold(text[:4000] if text else "")  # keeps the scan fast on a pasted wall of text
    return bool(_CUES.search(folded)) or any(map(_states_a_rule, _SENTENCE.split(folded)))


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
        "ask": (
            "Bu kayıtta kalıcı bir karar ya da ders var mı? Varsa ve kasada notu yoksa başlığı ve dersi yazıp komutu çalıştır. "
            "Koşul, işlem, gözlenen sonuç ve varsa istisna ile ajanın çıkarımını ayrı yaz. "
            "Geri alınan yöntemi başarı olarak kaydetme."
        ),
        "command": " ".join(parts),
    }
