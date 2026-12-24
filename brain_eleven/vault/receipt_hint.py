"""Spots lasting decisions or lessons in a receipt summary and builds a ready `learn` command."""

from __future__ import annotations

import re

# Why these patterns: they must catch >= 70% of lasting items in evals/receipt_hint/dev.json
# while raising <= 10% false alarms, so bare words (karar, ders, hata, seçilen) are not signs.
_PATTERNS = tuple(
    re.compile(p)
    for p in (
        r"^karar\s*:",
        r"\bkararlaştır\w*",
        r"\bkarar\s+(?:ver|al)\w*",
        r"\bvazgeç\w*",
        r"\b\w+\s+yerine\s+(?!\d)\w+",  # "14 dk yerine 6 dk" is a measurement
        r"\bseçildi\b",
        r"\beleven\b.*\b(?:iste(?:di|medi)|dedi|seçti|onayladı|reddetti)\b",
        r"\bkural(?:ı|ıyla|ları|larıyla)\b.*\b(?:ekle|işle|güncelle|kon)\w*",
        r"\b(?:hatasıydı|sorunuydu|yüzündendi)\b",
        r"\b\w+\s+ile\s+değil\s+\w+",
        r"\bkök\s+neden\w*",
        r"\b(?:sebebi|nedeni|sebebiyle)\b",
        r"\bçünkü\b",
        r"\b\w*(?:dığı|diği|duğu|düğü|tığı|tiği|tuğu|tüğü)\s+için\b",
        r"\b\w*(?:madığı|mediği)\s+için\b",
        r"\bbundan\s+sonra\b",
        r"\bartık\b.*\b\w+(?:acak|ecek)\w*",
        r"\böğrenildi\b",
        r"(?:^|\s)ders\s*:",
        r"\broot\s+cause\b",
        r"\bdecided\b",
        r"\binstead\s+of\b",
        r"\bbecause\b",
        r"\blesson\b",
        r"\bfrom\s+now\s+on\b",
    )
)
_TITLE_MAX = 60
PLACEHOLDER = "<dersi buraya yaz>"


def _fold(text: str) -> str:
    text = (text or "").replace("İ", "i").replace("I", "ı").lower()
    return re.sub(r"\s+", " ", text).strip()


def looks_lasting(text: str) -> bool:
    folded = _fold(text)
    return bool(folded) and any(p.search(folded) for p in _PATTERNS)


def _clean(text: str, extra: str = "") -> str:
    out = []
    for c in text or "":
        if c.isalnum() or c in " ._-" or c in extra:
            out.append(c)
        elif c.isspace():
            out.append(" ")
    return re.sub(r" +", " ", "".join(out)).strip().lstrip("- ")  # a leading dash would read as an option


def build_hint(summary: str, *, project: str, receipt_path: str) -> dict | None:
    if not looks_lasting(summary):
        return None
    title = _clean(summary)[:_TITLE_MAX].strip() or "Ders"
    parts = ["python -m brain_eleven learn", f'"{title}"', f'"{PLACEHOLDER}"']
    proj = _clean(project, "#+&(),")  # harmless inside double quotes in every shell
    if proj:
        parts.append(f'--project "{proj}"')
    parts.append(f'--source "{_clean(receipt_path, "/")}"')
    parts.append("--soz ajan")
    return {
        "ask": "Bu kayıtta kalıcı bir karar ya da ders var mı? Varsa ve kasada notu yoksa başlığı ve dersi yazıp komutu çalıştır.",
        "command": " ".join(parts),
    }
