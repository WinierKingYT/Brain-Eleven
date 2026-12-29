"""Detect corrections / lasting preferences in a short user message and match them to existing rules.

Stdlib + sibling helpers only. Never logs and never writes; callers decide what to store
(and must never store the message text).
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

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
# token_matches gives 0.55 for two suffix variants of one stem, 1.0 for equal words; below that is unrelated.
_MIN_TOKEN_MATCH = 0.55
_HEAD_CHARS = 60

# Harness tags have a "-" or "_" in the name (system-reminder, environment_context); people do not type them.
_TAG_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9]*[-_]")
_AUTO_PREFIXES = (
    "another claude session sent a message",
    "stop hook feedback",
    "[system notification",
    "[scheduled task]",
    "this session is being continued",
)

# --- Turkish surface patterns -------------------------------------------------------------------------------
# All patterns run on _normalize() output (ASCII, lowercase), so case and missing Turkish letters need no care.

_TYPOS = (
    (re.compile(r"([a-z])\1{2,}"), r"\1"),
    (re.compile(r"\b(bi|bir) ?da+ha+\b"), "bir daha"),
    (re.compile(r"\b(deil|diil|degl)\b"), "degil"),
    (re.compile(r"\bdegil(?:di|mis)\b"), "degil"),
    (re.compile(r"\byalnis(?!ca)"), "yanlis"),
    (re.compile(r"\bhi[cs]+bir ?zaman\b"), "hicbir zaman"),
    (re.compile(r"\bherzaman\b"), "her zaman"),
    (re.compile(r"\b(\w+[iu])yo(s[iu]n|m)\b"), r"\1yor\2"),  # yaziyosun -> yaziyorsun
    (re.compile(r"\b(\w+)m[iu]ssn\b"), r"\1missin"),
)
_QUOTED_RE = re.compile(r"\"[^\"]*\"|“[^”]*”|`[^`]*`")
_NAME_DATIVE_RE = re.compile(r"\w+['’]\w*m[ae]\b", re.IGNORECASE)  # PC'me, Drive'ıma: a name, never "do not"
_CLAUSE_RE = re.compile(r"[,;:!\n()]+|\.(?=\s|$)|\s-\s|\b(?:ama|fakat|cunku|yoksa)\b")

_TASK_QUESTION_RE = re.compile(
    r"\?|\b(ne|nasil|neden|niye|nicin|kim|kac|hangi|hangisi\w*|nerede|nerde|nereden|nereye)\b"
    r"|\bm[iu](s[iu]n\w*|y[iu]z|y[iu]m|yd[iu]\w*)?\b"
)
_QUESTION_RE = re.compile(rf"{_TASK_QUESTION_RE.pattern}|\b\w+(d[iu]|t[iu]|yor|var|yok)m[iu]\b")
_WHY_RE = re.compile(r"\b(niye|neden|nicin|ne diye)\b")

# Second person, about the agent's own act.
_NOT_2ND = r"(?!(?:paketin|boyutun|sepetin|komutun|kaydin|butun|kadin|altin|metin|dahatin)\b)"
_DID_2ND = rf"{_NOT_2ND}[a-z]{{2,}}(?:m[iu]ss[iu]n(?:iz)?|[td][iu]n(?:[iu]z)?)"
_DOING_2ND = r"[a-z]{2,}[iu]yors[iu]n(?:uz)?"
_DID_2ND_RE = re.compile(rf"\b{_DID_2ND}\b")
_AGENT_ACT_RE = re.compile(rf"\b(?:{_DID_2ND}|{_DOING_2ND})\b")
_DOING_RE = re.compile(rf"\b(?!(?:bili|goru|hatirli|anli|isti|soylu|diye?)yorsun){_DOING_2ND}\b")
_FAILED_2ND_RE = re.compile(r"\b[a-z]{2,}m(?:[ae](?:d[iu]n|m[iu]ss[iu]n)|[iu]yorsun)\b")  # yapmadin, duzeltmemissin
_SHOULD_2ND_RE = re.compile(r"\b[a-z]{2,}(?:[ae]cakt[iu]n|[ae]cekt[iu]n|m[ae]l[iu]yd[iu]n|m[ae]n (?:lazimdi|gerekirdi|gerekiyordu))\b")
_PRAISE_RE = re.compile(r"\b(guzel|harika|super|iyi|dogru|tesekkur\w*|sagol\w*|eline|aferin|helal|mukemmel|haklisin)\b")
_COMPLAINT_RE = re.compile(
    r"\b(yanlis\w*|eksik|gereksiz|bosuna|bos yere|fazla|cok|asiri|uzun|karisik|yine|gene|tekrar|hala|surekli|hep"
    r"|ters|baska|bambaska|kafana gore|kendi kafana|hata\w*|[a-z]+m[ae]d[ae]n|izinsiz|habersiz|haber vermeden|kendi basina)\b"
)
# "neden sildin": asking why something was done to existing work is a complaint, "neden bunu sectin" is not.
_DAMAGE_RE = re.compile(r"\b(sil|boz|degistir|kaldir|elle|dokun|calistir|kapat|ac|gonder|at|ekle|yukselt)(m[iu]ss[iu]n|[td][iu]n)\b")

# Imperatives. Turkish writes both "do not X" and "the act of X" as X-ma/-me, so nouns are listed out and
# the word must stand where a verb stands (see _forbids).
_NEG_WORD_RE = re.compile(r"[a-z]{2,}m[ae](?:y[iu]n(?:[iu]z)?|s[ae]n[ae])?$")
# Turkish verb stems end in a consonant, in -la/-le or in this closed list; any other vowel before -ma/-me means
# a noun with "my ... to": ekranima, repoma, listeme. A stem without a vowel ("pcme") is no verb either.
_VERB_STEM_RE = re.compile(
    r"(?=[a-z]*[aeiou])(?:[a-z]*(?:[^aeiou]|l[ae])"
    r"|(?:de|oku|koru|tasi|tani|yuru|uyu|buyu|kazi|eri|ara|oyna|kapa|iste|boya|dene|ode|yasa|tara|sina|uza|kuru))$"
)
_NOT_NEG = frozenset(
    # borrowed / plain nouns and datives that merely end in -ma/-me
    "ama cuma tema sema firma elma kume kelime resume readme theme name frame volume runtime time home some same resme "
    "sisteme bolume gundeme probleme isleme isme cisme mekanizma platforma forma diyagrama programa dogma "
    "plazma sinema klima drama roma yama alarma reklama rakama adama aksama kisma "
    # reassurance or a request about right now, not a rule
    "bekleme endiselenme korkma uzulme".split()
)
# Verbal nouns that software talk uses as names; as commands they need a marker or a definite object.
_NOUN_LIKE = frozenset(
    "arama derleme calisma yukleme uygulama guncelleme yapilandirma siralama dogrulama odeme deneme sinama ayiklama "
    "aciklama listeleme filtreleme onbellekleme temizleme yedekleme duzenleme tarama birlestirme inceleme gelistirme "
    "tasima sikistirma zamanlama ilerleme planlama numaralama puanlama surukleme kaydirma isaretleme oylama yonlendirme "
    "hatirlatma eslesme eslestirme olcme hesaplama yenileme sifirlama tanima tanimlama toplama baglanma animasyonlama".split()
)
_IDIOM_NEG_RE = re.compile(r"\b(merak|acele|dert|telas|zahmet) etme\w*|\b(kusura|takma|aldirma|bos ?ver)\b|\bcanini sikma\b")
_TEMPORARY_RE = re.compile(r"\b(simdilik|henuz|su an(lik)?|bu seferlik|bugunluk|ben (gelene|bakana|donene|diyene) kadar)\b")
_OBJECT_RE = re.compile(r"\b(?!(?:yeni|eski|iki|ayni|iyi)$)(?:[a-z0-9]+(?:y[iu]|s[iu]n[iu]|n[iu]|l[ae]r[iu]|[iu])|bana|sana|benden|m[ae]dan|[a-z]+m[ae]d[ae]n)$")
# What may follow a verb in the same clause: adverbs, "dedim", a new object or a new sentence.
_AFTER_NOUN_RE = re.compile(
    r"(?!(?:bunu|onu|sunu|bunlari|onlari|bizi|beni|simdi|kendi|hani|yeni|eski|iki|ayni|iyi|hepsini|altina|ustune|yerine)\b)"
    r"[a-z]+(?:[iu]|l[ae]r[iu])(?:n[iuae]|nd[ae]|nd[ae]n|n[iu]n|yl[ae])?$"
)
# "X-ma" followed by one of these is the subject or name of something: "derleme bitti", "satin alma kapansin".
_AFTER_NOUN_VERB_RE = re.compile(
    r"(?:ekle|bitti|bitince|basla|basladi|basarili|basarisiz|hata|yap|icin|ile|var|yok|lazim|gerek\w*|surdu|calisti|bitmedi"
    r"|tamam\w*|ve|veya|sirasinda|sonras\w+|onces\w+|once|sonra|sayfa\w*|olarak|nasil|s[iu]re\w*|[a-z]+(?:s[iu]n|[iu]yor))$"
)
_VERBS = (
    "yap yaz al sor kullan calistir konus et ol tut anlat goster soyle ver koy ekle bak at oku basla bitir don gonder ac "
    "kapat sil sec uygula hazirla guncelle kes birak bekle cevapla yanitla acikla ozetle kaydet olustur kur cevir "
    "kontrol et test et commitle pushla tasi yukselt duzelt degistir kaldir cagir ilerle dene sirala adlandir paylas bildir "
    "haber ver danis dogrula incele uret bas tasarla ciz yedekle not et belirt gec oner listele topla iste kopyala baslat yukle getir indir"
).split()
_IMPERATIVE_RE = re.compile(rf"\b(?:{'|'.join(sorted(set(_VERBS)))})(?:[iu]n|s[ae]n[ae]|[iu]ver)?$")
# After an imperative: "... yaz lutfen", "... yaz bana".
_TRAILER_RE = re.compile(
    r"(?:\s+(?:lutfen|artik|bana|benim icin|bir daha|ya|iste|tamam|hep|her zaman|sakin|asla|ok|oncelikle|kanka|abi"
    r"|mutlaka|kesinlikle|bundan (?:sonra|boyle)|dedim|demistim))+$"
)
# Impatience about the current step, not a rule: "artik basla", "artik devam et".
_NEXT_STEP_RE = re.compile(r"\b(devam|basla|bitir|gec|yayinla|birlestir|kapat|baslat)\b")

_LASTING_RE = re.compile(
    r"\b(hep(?! (?:birlikte|beraber))|her zaman|daima|surekli|her (?:seferinde|defasinda|durumda|oturum\w*|commit\w*|cevap\w*"
    r"|yanit\w*|degisiklik\w*|is(?:te|ten)?|mesaj\w*|rapor\w*|gorev\w*|adim\w*)|varsayilan olarak|asla|hicbir zaman|kesinlikle)\b"
)
_FROM_NOW_RE = re.compile(r"\b(bundan (?:sonra|boyle)|(?:bundan|su andan|bugunden) itibaren|bir dahaki sefere|sonraki sefer\w*)\b")
# The agent's own output; "olsun/olmasin" about these is a wish about how it works, about anything else it is a spec.
_AGENT_OUTPUT_RE = re.compile(
    r"\b(cevap\w*|cevab\w*|yanit\w*|rapor\w*|ozet\w*|aciklama\w*|yorum satir\w*|yorumlar\w*|commit\w*|emoji\w*|dal ad\w*|branch\w*"
    r"|mesajlarin\w*|yazdiklarin\w*|anlatim\w*|dilin\w*)\b"
)
_JUSSIVE_RE = re.compile(r"\b(?:ols[iu]n|olmas[iu]n|[a-z]+m[ae]s[iu]n)\b")

_NOT_CONTRAST = r"(?:acil|sorun|onemli|problem|sart|gerekli|gerek|mumkun|emin|belli|hazir|onemi|dert|lazim|zorunlu|kotu|fena|musait)"

_SAID = r"(?:demistim|demistik|demis idim|soylemistim|soylemistik|dememistim|soylememistim)"
_SAID_AGAIN = (
    r"(?:de(?:di|mis)(?:m|k|tim|tik)|soyledi(?:m|k)|soylemisti(?:m|k)|soyli?cem|soyleyece[gk]im|soyleyeyim|soyluyorum"
    r"|d[iy]+[iye]?cem|diyece[gk]im|diyeyim|diyorum|anlattim|anlatacagim|anlaticam|uyardim|yazdim|hatirlat\w+)"
)
_TO_OTHERS_RE = re.compile(r"\b(ona|onlara|musteriye|arkadas\w*|hocaya|patrona|ekibe|annem\w*|babam\w*|kendime|kendi kendime)\b")

# Each of these is enough alone. Patterns in _STRONG_UNASKED do not count inside a question.
_STRONG = tuple(
    re.compile(p)
    for p in (
        rf"\b(?:(?:kac|bin|yuz|on|bes|uc|iki) (?:kere|kez|defa|sefer)\w*|defalarca)\b.*\b{_SAID_AGAIN}\b",
        r"\bdemedim m[iu]\b|\bsoylemedim m[iu]\b|\bdememis m[iu]yd[iu]m\b",
        r"\b(?:sana|size)\b.*\b(?:dedim|demedim|soyledim|soylemedim|dememistim)\b",
        r"\b(?:kastetmedim|kastetmemistim|demek istemedim)\b",
        r"^(?:hayir|yok|yo)\W+(?:hayir|yok|yo)\b(?!\W+(?:sorun|gerek|problem))",
        r"\baklinda (?:tut|olsun|bulunsun)\w*",
        r"\bkural (?:olsun|olarak)\b|\bkurallar\w* (?:ekle|yaz)\b",
    )
)
_STRONG_UNASKED = tuple(
    re.compile(p)
    for p in (
        rf"\b{_SAID}\b",
        r"\bdemedim\b",
        r"(?<!m[ae]k )\b(?:istemistim|istememistim|istemedim)\b",
        r"\b(?:sadece|yalniz|yalnizca)\b.*\b(?:dedim|istedim|sordum|soyledim)\b",
        r"\b(?:boyle|oyle|soyle|bu sekilde) (?:degil|olmaz|olmamali|olmamis|istemi\w+)\b",
        r"\byanlis (?:anladin|anlamissin|anliyorsun|olmus|oldu|yaptin|yapmissin|yapiyorsun)\b",
        r"\b(?:bu|bunu|o|onu)(?: [a-z]+)? (?:olmamis|olmadi)\b|\b(?:bu|bunu|o|onu) yanlis\b",
        r"^(?:hayir|yok|yo)\b.*\b(?:diyorum|dedim|kastettim|obur\w*|oteki\w*|alttaki\w*|usttek\w*|digeri\w*)\b",
        r"\b(?:istedigim|soyledigim|dedigim|bahsettigim)\b.*\b(?:degil|yap|olsun|yapma\w*)\b|\bdemek istedigim\b",
        r"\btercih (?:ederim|ediyorum|ederiz)\b",
        r"\b(?:sevmiyorum|sevmem|hoslanmiyorum|begenmedim|begenmiyorum|nefret ediyorum)\b",
        r"\b(?:yine|gene|hala) yanlis\b",
        r"\bkeske\b.*\bs[ae]yd[iu]n\b",
        r"\beski hal\w+ (?:don|getir|cevir|al)\w*|\b(?:bunu|onu|sunu|yaptig\w+)\b.*\bgeri al\b",
        r"\b(?:once|mutlaka|muhakkak) (?:(?:hep|mutlaka|bana|benden) )*(?:sor|danis|goster|haber ver|onay al)\b",
        r"\b(?:turkce|ingilizce) (?:konus|cevap ver|yanit ver|yazs[ae]n[ae])\w*|\bkisa (?:kes|tut)\b|\bsadede gel\b",
        r"\bben (?:hep|her zaman|genelde|hicbir zaman|asla)\b.*(?:yorum|[ae]r[iu]m|m[ae]m)\b",
    )
)
_WANT_NOT_RE = re.compile(r"\b(istemiyorum|istemem|istemiyoruz)\b")
_CONTRAST_RE = re.compile(rf"\b(?!{_NOT_CONTRAST}\b)([a-z0-9]+) degil (?:de )?(?:bir )?([a-z0-9]+)\b(.*)")


def _normalize(text: str) -> str:
    text = _NAME_DATIVE_RE.sub("x", _QUOTED_RE.sub(" x ", text))
    n = normalize_turkish(text.replace("'", "").replace("’", ""))
    n = "\n".join(" ".join(line.split()) for line in n.splitlines())
    for pat, repl in _TYPOS:
        n = pat.sub(repl, n)
    return n.strip()


def _forbids(clause: str) -> bool:
    """True for "do not X" said to the agent; False when the -ma/-me word is a noun or a comfort phrase."""
    if _TEMPORARY_RE.search(clause) or _IDIOM_NEG_RE.search(clause) or _QUESTION_RE.search(clause):
        return False
    marked = bool(_LASTING_RE.search(clause) or re.search(r"\b(sakin|artik|bir daha|gereksiz|bosuna|oyle|boyle|lutfen)\b", clause))
    words = clause.split()
    for i, w in enumerate(words):
        if not _NEG_WORD_RE.match(w) or w in _NOT_NEG or w == "unutma":
            continue
        if re.search(r"(?:y[iu]n(?:[iu]z)?|s[ae]n[ae])$", w):  # yapmayin: never a noun
            return True
        if not _VERB_STEM_RE.match(w[:-2]):
            continue
        before = words[i - 1] if i else ""
        nxt = words[i + 1] if i + 1 < len(words) else ""
        if before in ("neden", "nasil"):
            continue
        definite = bool(before and _OBJECT_RE.search(before))
        if w in _NOUN_LIKE and not (before and (marked or definite)):
            continue
        if nxt and nxt == words[-1] and _commands(nxt) and not definite and w not in ("yapma", "etme"):  # "ziplama ekle", "yeni calisma baslat"
            continue
        if nxt == "once" and definite:  # "kodu yazma once plani goster"
            return True
        if nxt and (_AFTER_NOUN_VERB_RE.match(nxt) or (_AFTER_NOUN_RE.match(nxt) and not marked)):
            continue
        return True
    return False


def _commands(clause: str) -> bool:
    """True when the clause ends in an imperative addressed to the agent."""
    return bool(_IMPERATIVE_RE.search(_TRAILER_RE.sub("", clause)))


def _clause_hit(clause: str) -> bool:
    if _forbids(clause):
        return True
    asked = bool(_QUESTION_RE.search(clause))
    lasting = _LASTING_RE.search(clause)
    if not asked:
        if lasting and (_commands(clause) or (_AGENT_OUTPUT_RE.search(clause) and _JUSSIVE_RE.search(clause))):
            return True
        if re.search(r"\bartik\b", clause) and _commands(clause) and not _NEXT_STEP_RE.search(clause):
            return True
        if re.search(r"\bbir daha\b.*\b(olmasin|yasanmasin|gormeyeyim|istemiyorum)\b", clause):
            return True
    return False


def _contrast(n: str) -> bool:
    """ "X degil Y": counts when Y replaces X in what the agent did, not when it negates an adjective."""
    m = _CONTRAST_RE.search(n.replace(",", ""))
    if not m or _QUESTION_RE.search(n):
        return False
    a, b, rest = m.groups()
    if a.isdigit() and b.isdigit():
        return True
    if len(a) > 4 and len(b) > 4 and a[-3:] == b[-3:]:  # telefondan degil bilgisayardan
        return True
    return bool(re.search(r"\b(olacak|olacakti|olmaliydi|olmali|istedim|diyorum|dedim)\b", rest)) or bool(
        re.match(r"(?:obur|oteki|diger|alttaki|usttek|soldaki|sagdaki)", b)
    )


def _negated_answer(n: str) -> bool:
    """ "hayir, ... degil": a rejection, unless it only waves a worry away ("hayir sorun degil")."""
    if not re.match(r"(?:hayir|yok|yo)\b", n) or _QUESTION_RE.search(n):
        return False
    return any(not re.fullmatch(_NOT_CONTRAST, w) for w in re.findall(r"\b([a-z0-9]+) degil\b", n))


def _complains(n: str) -> bool:
    """The agent's own act ("-missin", "-yorsun") described as wrong, repeated, too much or unasked."""
    why = bool(_WHY_RE.search(n))
    asked = bool(_QUESTION_RE.search(_WHY_RE.sub("", n)))
    if asked:
        return False
    if why:
        return bool(_FAILED_2ND_RE.search(n) or _DAMAGE_RE.search(n) or (_AGENT_ACT_RE.search(n) and _COMPLAINT_RE.search(n)))
    if _FAILED_2ND_RE.search(n) or _SHOULD_2ND_RE.search(n):
        return True
    if _PRAISE_RE.search(n):
        return False
    # Telling the agent what it is doing ("adimlari atliyorsun") is itself a complaint; a past act needs a complaint word.
    return bool(_DOING_RE.search(n) or (_DID_2ND_RE.search(n) and _COMPLAINT_RE.search(n)))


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


def _automatic(text: str) -> bool:
    from .mining import _TRANSCRIPT_NOISE_PREFIXES  # imported only for a likely hit: mining is a heavy module

    return any(line.strip().casefold().startswith((*_TRANSCRIPT_NOISE_PREFIXES, *_AUTO_PREFIXES)) for line in text.splitlines())


def _reads_as_correction(n: str) -> bool:
    if len(n.split()) < 2:  # one word alone is never enough
        return False
    if any(p.search(n) for p in _STRONG):
        return True
    asked = bool(_QUESTION_RE.search(n))
    if not asked and not _TO_OTHERS_RE.search(n) and any(p.search(n) for p in _STRONG_UNASKED):
        return True
    clauses = [c.strip() for c in _CLAUSE_RE.split(n) if c.strip()]
    if any(_clause_hit(c) for c in clauses) or _complains(n) or _contrast(n) or _negated_answer(n):
        return True
    if not asked and _WANT_NOT_RE.search(n):
        # "bu sayfayi istemiyorum" / "ugrasmak istemiyorum" is about this moment; "tablo istemiyorum" is a preference.
        if not re.search(r"\bbu [a-z]+(?:y[iu]|[iu])\b|m[ae]k istem|\bbaska (?:bir )?sey\b", n) or _LASTING_RE.search(n):
            return True
    if len(n.split()) < 3:  # a marker phrase alone ("bundan sonra") carries no instruction
        return False
    if asked:
        return False
    return bool(_FROM_NOW_RE.search(n) or re.search(r"\bsakin\b|^unutma\b|\bunutma[.!]*$", n))


def _is_correction(text: str, is_subagent: bool, normalized: str | None = None) -> bool:
    try:
        return not _blocked(text, is_subagent) and _reads_as_correction(normalized or _normalize(text)) and not _automatic(text)
    except Exception:
        return False


def is_correction(text: str, *, is_subagent: bool = False) -> bool:
    return _is_correction(text, is_subagent)


_LIMIT_RE = re.compile(r"\b(?:only|never|must|do not|dont|without|at most|at least)\b")

# Task instructions can describe the desired result ("adı değişmesin") or protect a
# resource ("aynı kalsın") without implying the agent made a mistake.
_TASK_END_RE = re.compile(
    r"\b(?:[a-z]+[dt][ae]n uzak dur(?:un|unuz|alim|sun)?"
    r"|(?:aynen|ayni(?: sirada)?|oldugu gibi|bu haliyle|yerinde|sabit|bos) (?:birak(?:in|iniz)?|tut(?:un|unuz)?)"
    r"|[a-z]+[iu] (?:aynen )?koru(?:yun|yunuz)?|[a-z]+m[ae]kt[ae]n kacin(?:in|iniz)?"
    r"|[a-z]+[iu] (?:ele(?:yin|yiniz)?|cikar(?:in|iniz)?)|[a-z]+[dt][ae]n cikar(?:in|iniz)?"
    r"|cikar (?:onu|bunu|sunu|onlari|bunlari))$"
)
_TASK_NEG_RE = re.compile(r"([a-z]{2,}?)m[ae](s[iu]n(?:l[ae]r)?|y[ae]l[iu]m|y[ae]s[iu]n(?:[iu]z)?|y[ae]y[iu]m|y[iu]n(?:[iu]z)?|k)?$")
_TASK_STRONG_NEG_RE = re.compile(
    r"\b[a-z]{2,}m(?:[ae]l[iu](?:d[iu]r|s[iu]n(?:iz)?)?|[aeiu]y?[ae]?c[ae]ks[iu]n(?:iz)?|[iu]y[ae]l[iu]m)$"
)
_TASK_SUGGESTION_RE = re.compile(r"\b[a-z]{2,}m[ae]s[ae][nk]\??$")
_TASK_REQUEST_RE = re.compile(r"(?<=yin) rica ed(?:er|iyor)(?:um|im|uz|iz)$")
_TASK_ACTIONS = set(_VERBS) | {
    "harca", "ode", "yayinla", "onayla", "kurcala", "elle", "dokun", "duzenle", "temizle", "sifirla",
    "kal", "dur", "calis", "sig", "sagla", "korun", "gorun", "ilet", "diz", "kat", "coz", "beklet", "cikar", "tamamla",
}
_TASK_REPORT_RE = re.compile(r"\b(?:dun|yapilan|arka planda|aylik|gunluk|yillik|haftalik|toplam)\b")
_TASK_NOUN_RE = re.compile(r"\b(?:bir|bu|su|o|son|ilk|ayni|her|yeni|mevcut)$")
_TASK_SUMMARY_RE = re.compile(
    r"^(?:(?:ilk|son|birinci|ikinci|ucuncu|\d+) (?:islem|adim|asama)|(?:islem|adim|asama) \d+)"
    r"(?: \w+)* \w+m[ae][.!]?$"
)
_ACTION_NAME_RE = re.compile(
    r"\b[a-z]+m[ae]\b(?= (?:rapor\w*|islem\w*|ekran\w*|dugme\w*|buton\w*|basladi|bitti|tamamlandi)\b)"
)
_STATUS_END_RE = re.compile(r"\b(?:hazir|basladi|bitti|tamamlandi|zorunlu|gerekli|sart)$")
_AMBIGUOUS_ACTIONS = _NOUN_LIKE | {"harcama"}
_BARE_NOUNS = _AMBIGUOUS_ACTIONS | _NOT_NEG | {"atma", "okuma", "yazma", "kopyalama"}
_TASK_GATE_RE = re.compile(
    r"\b(?:onay|izin|izn)\w*(?: (?:bekle|al|iste)(?:yin|yiniz|in|iniz)?$| (?:\w+ ){0,2}\w+(?:s[ae][mn]?|[iu]nc[ae]|[ae]n[ae] (?:kadar|dek)|d[iu]kt[ae]n sonra)\b)"
    r"|\b(?:onayla|izin ver|izn\w* gel|tamam de|olur ver)\w*(?:s[ae][mn]?|[iu]nc[ae]|[ae]n[ae] (?:kadar|dek)|d[iu]kt[ae]n sonra)\b"
)
_TASK_DIRECT_RE = re.compile(
    r"\b[a-z]+(?:[iu]l|[ae]n)m[ae]z$"
    r"|\b[a-z]+m[ae]k yasakland[iu]$"
    r"|\b\w+ (?:yasak|zorunlu|mecburi|sart|gerekli)[dt][iu]r$"
    r"|\b[a-z]+m[ae](?:s[iu]n[ae]|n(?:[iu]z)?[ae]|y[ae]) karsiy(?:im|iz)$"
    r"|\b[a-z]+m[ae](?:y|n(?:[iu]z)?|s[iu]n)[iu] yasakliyor(?:um|uz)$"
    r"|\b(?:(?:izin ver|musaade et)m(?:iyor(?:um|uz)|em)|(?:onay|riza)(?:m|im|miz|imiz) yok)$"
    r"|\b[a-z]+m[ae](?:y|s[iu]n|n(?:[iu]z)?)[ae] (?:izin|onay|musaade) yok$"
    r"|\b[a-z]+m[ae] (?:izni(?:n|niz)?|hakki|hakkin|hakkiniz) yok$"
    r"|\b(?:\w+[ae]|icin) izin verilm(?:ez|iyor)$"
    r"|\b\w+ kabul etmiyor(?:um|uz)$"
    r"|\b\w+ kalmasini istiyor(?:um|uz)$"
    r"|\b(?:sadik|sinirli) kal(?:in|iniz|alim|sin)?$"
    r"|\bson teslim(?: tarihi| gunu| saati)? (?:pazartesi|sali|carsamba|persembe|cuma|cumartesi|pazar|bugun|yarin|\d+)$"
    r"|\b[a-z]+m[ae]k (?:kesinlikle |asla )?yok$"
    r"|\b[a-z]+[ae]bil[iu]r olmal[iu](?:d[iu]r)?$"
    r"|\b[a-z]+m[ae]m[ae]k (?:sartiyla|kosuluyla|uzere) \w+$"
    r"|\b[a-z]+m[ae]m[ae](?:y|n(?:iz)?|s[iu]n|m[iu]z)i (?:rica ed(?:erim|eriz|iyorum|iyoruz)|istiyor(?:um|uz)|bekliyor(?:um|uz))$"
    r"|\b[a-z]+m[ae]s[iu]n[ae] (?:izin|onay) yok$"
    r"|\b[a-z]+(?:y[iu]|n[iu]|l[ae]r[iu]) (?:[a-z]+ )?tut(?:un|unuz|alim)?$"
    r"|\b(?:sinirla(?:yin|yiniz)?|muhafaza et|muhafaza ed(?:in|iniz)|yetin(?:in|iniz)?)$"
    r"|\b(?!(?:bu|su|o|bir|her) )\w+ (?:gerek|gerekiyor|gerekli|sart|zorunlu|yasak|mecburi|zorunday(?:im|iz)|zorundasin(?:iz)?)$"
    r"|\b[a-z]+(?:m[ae]l[iu](?:s[iu]n(?:iz)?|y[iu]z|d[iu]r)?|[ae]m[ae]z|[^aeiou][ae]m[ae]s[iu]n)$"
    r"|\btek \w+ istiyor(?:um|uz)$|\btek yetkili benim$"
    r"|\b[a-z]+m[ae]s[ae][nk] (?:iyi olur|daha iyi|sevinirim|olur)$"
    r"|\b[a-z]+m[ae]n(?:iz)?i istiyorum$|\b(?:ayni|mevcut) .* istiyorum$"
    r"|\b[a-z]+[ae]bilirsin(?:iz)? demedim$"
    r"|\b(?:ayni|sabit|yerinde|gizli|sakli|oldugu gibi) kalacak$"
    r"|\b(?:onay|izin|izn)\w* bagla(?:yin|yiniz)?$"
    r"|\bistedigim (?:\w+ )*[a-z]+m[ae]m[ae]n(?:[iu]z)?$"
    r"|\b\w+mizda tut(?:alim|un|unuz)?$"
    r"|\b(?:[a-z]+[ae]n[ae] (?:dek|kadar)) .*?[ae]c[ae]k$"
    r"|\b(?:haric|disinda) (?:hepsi |her sey )?olur$|\b[a-z]+[ae] \w+ olmayacak$"
)
_NO_PERMISSION_RE = re.compile(r"^(?:(?:su an|simdilik|artik|bugun) )?(?:izin|iznim|onay) yok[.!]?$")
_TASK_SCOPE_RE = re.compile(r"\b(?:sadece|yalniz|yalnizca|bir tek|haric|disinda)\b")
_TASK_BOUND_RE = re.compile(
    rf"{_TASK_SCOPE_RE.pattern}|\b(?:en (?:fazla|cok|az|gec|erken)|azami|asgari|mutlaka|sakin|asla|yerine"
    r"|[a-z]+m[ae]d[ae]n|[a-z]+[ae]n[ae] (?:dek|kadar)|[a-z]+[ae]c[ae]k sekilde)\b"
)
_TASK_NUMBER = r"(?:\d+|bir|iki|uc|dort|bes|alti|yedi|sekiz|dokuz|on|yirmi|otuz|kirk|elli|altmis|yetmis|seksen|doksan|yuz|bin)"
_TASK_QUANTITY_RE = re.compile(
    rf"\b(?:azami|asgari|maksimum|minimum|en (?:fazla|cok|az)|sinir(?:[iu]|[iu]m[iu]z)?|kota(?:si)?|limit(?:[iu]|[iu]m[iu]z)?) {_TASK_NUMBER} \w+$"
    rf"|\b{_TASK_NUMBER}(?: \w+)? ile sinirli$"
    rf"|\b{_TASK_NUMBER} \w+[dt][ae]n (?:fazlasi|azi) olmaz$"
    rf"|\b{_TASK_NUMBER} \w+ (?:altinda|ustunde) tut(?:un|unuz|alim)?$"
    rf"|\b{_TASK_NUMBER} \w+(?:n|miz|niz) var$"
)
_TASK_RESULT_RE = re.compile(r"\b([a-z]{2,}?)(s[iu]n(?:l[ae]r)?|[ae]l[iu]m|[ae]c[ae](?:k|g[iu]z))$")
_TASK_PASSIVE_RE = re.compile(r"[a-z]+(?:[iu]l|[iu]n|[ae]n)$")
_TASK_FREQUENCY_RE = re.compile(rf"\b{_TASK_NUMBER} (?:kez|kere|defa)\b")
_TASK_METHOD_RE = re.compile(
    rf"{_TASK_FREQUENCY_RE.pattern}|\b(?:gore|ayri|aynen|yan yana|[a-z]+[ae]r[ae]k|[a-z]+s[iu]z"
    rf"|[a-z]+d[ae]n [a-z]+[ae] dogru|(?:tek|{_TASK_NUMBER}) \w+(?:[dt][ae]|l[ae])|her \w+|en \w+[iu]n[iu])\b"
)
_TASK_EXTRA_RE = re.compile(r"\b[a-z]+[iu] d[ae](?: \w+)?$")
_TASK_SPEC_RE = re.compile(
    r"\b[a-z]{2,}(?:[ae]bil[ae]n|[ae]n|[iu]l[ae]bilir|[iu]r) (?:bir )?\w+ (?:lazim|ariyoruz|istiyorum)$"
)
_PERSONAL_NEED_RE = re.compile(r"(?:(?:bana|bize) (?:yeni )?(?:bir )?|yeni bir )\w+ lazim|biraz zaman lazim")
_TASK_ALLOCATION_RE = re.compile(
    rf"\b(?:{_TASK_NUMBER} \w+ (?:\w+ )?\w+ birak(?:in)?|\w+ sirasi once (?:\w+ )?\w+[dt][ae])$"
)
_TASK_CONDITION_RE = re.compile(r"\b[a-z]+(?:[aeiu]rs[ae][mn]?|m[ae]zs[ae][mn]?|[dt][ae]ys[ae]|[dt][iu]ys[ae]|[iu]nc[ae]|[ae]c[ae]ks[ae][mn]?|m[ae]d[iu]kc[ae])\b")
_TASK_GATE_ACTION_RE = re.compile(r"\b(?:[a-z]+[ae]bilirsin(?:iz)?|bekle(?:yin)?|iste(?:yin)?|dur(?:un)?|kesinlestir|yayinla(?:yin)?)$")
_TASK_POLITE_RE = re.compile(r" (?:olur mu|[a-z]+(?:[ae]bilir|[aeiu]r) misin(?:iz)?)\?$")
_TASK_REPORT_END_RE = re.compile(
    r"\b(?:[a-z]+(?:[dt][iu](?:m|k|n|niz)?|m[iu]s(?:t[iu]m|[iu]m|[iu]z|s[iu]n|l[ae]r)?|yor(?:um|uz)?)|var|yok|hazir)$"
)
_TASK_SCOPE_PREDICATE_RE = re.compile(r"\b[a-z]+(?:[ae]bil[iu]r|[ae]r[iu]m)$")
_TASK_APPROVAL_RE = re.compile(r"\b(?:onay|izin|izn|yetki|hak)\w*\b")

# Form, order and scope markers only qualify a request when attached to an action.
_TASK_FORMAT_RE = re.compile(
    rf"\b(?:sirasiyla|diziliminde|hizasinda|biciminde|formatinda|tarzinda|diye|olarak"
    rf"|[a-z]+(?:[iu]yla|[iu]ne kadar|[iu]na kadar)|[a-z]+[dt][ae]n (?:once|sonra|itibaren|asagi|yukari)"
    rf"|tek \w+|{_TASK_NUMBER} \w+[dt][ae]|(?:ilk|son) \w+[dt][ae]|once (?:bana|bize)|disari(?:da|ya)|[a-z]+ tarafinda)\b"
)
_TASK_FORM_REQUEST_RE = re.compile(
    r"\b(?:\w+[dt][ae] .+ tercih ed(?:er|iyor)(?:um|im|uz|iz)|\w+ (?:arasinda|sirasinda) .+ kabul etmiyor(?:um|uz)"
    r"|(?:sadece|yalniz|yalnizca) .+(?:ler|lar) ilgimi cekiyor"
    r"|\w+ (?:kapsam|is|proje) disi|\w+ (?:ile|\w+l[ae]) sinirli"
    r"|(?:her|ilk|son|tek) \w+(?: \w+){0,3} (?:yeterli|yeter)"
    r"|\w+[ae] yer yok|\w+ yetki(?:m|n|miz|niz|si) yok"
    r"|(?:son (?:karari|sozu)|nihai karari) \w+ (?:verecek|soyleyecek)"
    r"|\w+ (?:icin )?gecerli (?:bu )?(?:kural|tercih|sinir)"
    r"|(?:butcem(?:iz)?|limitim(?:iz)?) .+ (?:lira|tl|euro|dolar|sterlin)"
    r"|\w+ (?:ile|la|le) yetinelim|\w+l[ae] yetinelim|\w+ (?:yeri|konumu) \w+ (?:alti|ustu|yani|ortasi|kenari)"
    r"|\w+ [a-z]+[dt][ae]n gelsin|\w+ ayirt edilsin"
    r"|\w+ (?:kism[iu]ni|bolumunu|is[iu]ni) (?:bana|bize) birak)$"
)
_TASK_QUALIFIED_PERMISSION_RE = re.compile(
    r"\b(?:ancak|sadece|yalnizca|yalniz|en fazla|en az|en cok|[a-z]+[dt][ae]n (?:asagi|yukari))\b"
    r".*\b(?:[a-z]+[ae]bilirsin(?:iz)?|izin veriyorum|serbestsin(?:iz)?|ozgursun(?:uz)?|olabilir)$"
)
_TASK_EXTRA_ACTIONS = {"atla", "ayir", "kirp", "yetin", "seslen", "devret", "sinirla"}


def _short_instruction(clause: str, previous: str) -> bool:
    """Look for a bounded outcome or a condition attached to an order, including across a comma."""
    if _TASK_FORM_REQUEST_RE.search(clause) or _TASK_QUALIFIED_PERMISSION_RE.search(clause):
        return True
    before, _, last = clause.rpartition(" ")
    if last == "birak" and before.endswith((" bana", " bize")) and previous.strip().endswith(("abilirsin", "ebilirsin")):
        return True
    if last == "yok" and re.search(r"\byetki\w* var$", previous.strip()) and before.endswith(("maya", "meye")):
        return True
    if last == "istiyorum" and before.endswith((" gormek", " almak", " okumak")):
        return bool(_TASK_FORMAT_RE.search(before) or _TASK_METHOD_RE.search(before))
    if last.endswith(("amam", "emem")) and _TASK_CONDITION_RE.search(before):
        return True
    if last.endswith(("arsin", "ersin", "irsin", "ursun")) and _TASK_CONDITION_RE.search(before):
        return True
    if re.search(r"\b(?:ancak|yalnizca|sadece)\b", before) and last.endswith(("sin", "sun")):
        return True
    if re.search(r"\b(?:yerine|disinda|disari(?:da|ya))\b", before) and last == "birak":
        return True
    if re.search(r"\b(?:[a-z]+[dt][ae]n sonrasini|[a-z]+[dt][ae]n oncesini)\b", before) and last == "atla":
        return True
    if last in _TASK_EXTRA_ACTIONS or last in _TASK_ACTIONS or _commands(clause):
        return bool(_TASK_FORMAT_RE.search(before) or _TASK_CONDITION_RE.search(previous) or _TASK_SCOPE_RE.search(before))
    if last.endswith(("alim", "elim")):
        return bool(_TASK_FORMAT_RE.search(before) or (last.startswith("atla") and re.search(r"\b\w+[dt][ae]\b", before)))
    return False


_TASK_TIME_HEADING_RE = re.compile(
    r"^(?:(?:dun|bugun|yarin) (?:sabah|ogle|aksam|gece)|(?:gecen|gelecek|bu) (?:hafta|ay|yil)"
    r"|dun|bugun|yarin|sabah|ogle|aksam|gece)k[iu] ([a-z]+m[ae])[.!]?$"
)
_TASK_STEP_HEADING_RE = re.compile(
    r"^(?:sirada|(?:sonraki|onceki) (?:islem|adim|asama)) (?:\w+ )?[a-z]+m[ae][.!]?$"
)


def _task_summary(clause: str) -> bool:
    timed = _TASK_TIME_HEADING_RE.fullmatch(clause)
    if timed:
        return timed[1] in _NOUN_LIKE or timed[1] in {"konusma", "tartisma", "gorusme", "bulusma"}
    if _TASK_STEP_HEADING_RE.fullmatch(clause):
        return clause.split()[-2] in {"sirada", "islem", "adim", "asama", "dosya", "klasor", "veri", "kod", "belge"}
    if not _TASK_SUMMARY_RE.fullmatch(clause):
        return False
    return not _OBJECT_RE.search(clause.split()[-2])


def without_action_names(plain: str) -> str:
    """Remove only clear noun uses, leaving ambiguous orders for the permission tracker."""
    clauses = []
    for clause in _CLAUSE_RE.split(plain):
        clause = clause.strip()
        if _STATUS_END_RE.search(clause) or _commands(clause) or clause.endswith(" izle"):
            clause = _ACTION_NAME_RE.sub(lambda m: "" if m[0] in _AMBIGUOUS_ACTIONS else m[0], clause)
        if clause.endswith(" yok") and clause[:-4] in _AMBIGUOUS_ACTIONS:
            continue
        before, _, last = clause.rpartition(" ")
        if last in _AMBIGUOUS_ACTIONS and (
            _task_summary(clause) or _TASK_REPORT_RE.fullmatch(before) or _TASK_NOUN_RE.search(before)
        ):
            clause = before
        clauses.append(clause)
    return " ".join(clauses)


_TASK_SCHEDULE_RE = re.compile(
    r"\b(?:bugun|yarin|dun|yakinda|birazdan|(?:bu|gelecek|onumuzdeki) (?:hafta|ay|yil|gece|aksam|sabah)|\w+ gunu)\b"
)


def _task_result(before: str, last: str, method: bool, extra: bool) -> bool:
    """A result or a joint instruction. Person endings on their own also occur in ordinary statements."""
    if last.endswith("miyor") and _TASK_PASSIVE_RE.fullmatch(last[:-5]):
        return bool(re.search(r"\b(?:\w+l[ae]|\w+mayan\w*)\b", before))
    result = _TASK_RESULT_RE.fullmatch(last)
    if not result:
        return False
    stem, ending = result.groups()
    if ending.startswith("s"):
        return stem in _TASK_ACTIONS or (method and bool(_VERB_STEM_RE.fullmatch(stem)))
    if ending.endswith("lim"):
        return extra or method or (stem in _TASK_ACTIONS and bool(re.search(r"\b\w+[iu] \w+$", before)))
    negative = stem.endswith(("may", "mey"))
    base = stem[:-3] if negative else stem
    if ending.endswith("giz"):
        if negative:
            return base in _TASK_ACTIONS and base != "calis"
        return base in _TASK_ACTIONS and bool(re.search(r"\b\w+[dt][ae]n$", before))
    scheduled = _TASK_SCHEDULE_RE.search(before)
    if negative and (_TASK_PASSIVE_RE.fullmatch(base) or base in {"degis", "cik"}):
        # Only a bare scheduled logistics event reads as a cancellation. Keep targets and qualifiers.
        if scheduled and base == "yapil" and scheduled.start() == 0:
            return before[scheduled.end():].strip() not in {"teslimat", "sevkiyat", "sefer"}
        return True
    if negative and re.search(r"\b[a-z]+[iu]$", before):
        return True
    if scheduled:
        return False
    if re.search(rf"\b(?:{_TASK_NUMBER}|bircok|birkac) kisi$", before):
        return False
    if _TASK_PASSIVE_RE.fullmatch(base):
        return True
    if base in ("ol", "kal") and len(before.split()) >= 2:
        return not re.search(r"\bbir\b", before)
    return False


def _task_limit(n: str) -> bool:
    """Only at the end of a clause. A bare -ma/-me may be a name ("yeni harcama")."""
    clauses = _CLAUSE_RE.split(n)
    for index, clause in enumerate(clauses):
        clause = clause.strip()
        if not clause.endswith(" iste"):
            clause = _TRAILER_RE.sub("", clause)
        clause = _TASK_REQUEST_RE.sub("", clause)
        if not clause or (_IDIOM_NEG_RE.search(clause) and not (_TASK_SCOPE_RE.search(clause) and _commands(clause))):
            continue
        polite = _TASK_POLITE_RE.search(clause)
        if polite:
            clause = clause[:polite.start()]
            if polite[0].startswith(" olur"):
                clause += " olur" if re.search(r"m[ae]s[ae][nk]$", clause) else ""
            elif (_TASK_BOUND_RE.search(clause) or _TASK_METHOD_RE.search(clause)) and not _TASK_APPROVAL_RE.search(clause):
                return True
            else:
                continue
        if _TASK_SUGGESTION_RE.search(clause):
            clause = clause.rstrip("?")
            if not _TASK_QUESTION_RE.search(clause):
                return True
        if _TASK_QUESTION_RE.search(clause):
            continue
        if clause.endswith(" lazim") and not _PERSONAL_NEED_RE.fullmatch(clause):
            return True
        if any(pattern.search(clause) for pattern in (
            _TASK_END_RE, _TASK_DIRECT_RE, _TASK_STRONG_NEG_RE, _TASK_QUANTITY_RE, _NO_PERMISSION_RE, _TASK_SPEC_RE,
            _TASK_ALLOCATION_RE,
        )):
            return True
        before, _, last = clause.rpartition(" ")
        method = bool(_TASK_METHOD_RE.search(before))
        extra = bool(_TASK_EXTRA_RE.search(before))
        if method and _TASK_SCOPE_PREDICATE_RE.search(clause):
            return True
        if _task_result(before, last, method, extra):
            return True
        previous = clauses[index - 1] if index else ""
        if _short_instruction(clause, previous):
            return True
        if clause.endswith(" bana birak") and index + 1 < len(clauses) and clauses[index + 1].strip().startswith("sen "):
            return True
        if _commands(clause) or last in _TASK_ACTIONS or _TASK_GATE_ACTION_RE.search(clause):
            if any(_TASK_GATE_RE.search(part) or _TASK_CONDITION_RE.search(part) for part in (clause, previous)):
                return True
            if (method or extra) and not _TASK_GATE_ACTION_RE.search(clause):
                return True
        if _TASK_BOUND_RE.search(clause):
            if re.fullmatch(r"(?:sadece|yalniz|yalnizca) bir (?:fikir|oneri|soru|deneme|cocuk)", clause):
                continue
            if _TASK_SCOPE_RE.search(clause) and re.search(r"\b(?:kabul ed|iste|tercih ed)iyor(?:um|uz)$", clause):
                return True
            if _TASK_SCOPE_RE.search(clause) and (_TASK_APPROVAL_RE.search(clause) or _TASK_SCOPE_PREDICATE_RE.search(clause)):
                return True
            if clause.endswith(" edin") or (last == "istiyorum" and not re.search(r"\b(?:bir sey|seni) [a-z]+m[ae]k$", before)):
                return True
            if not _TASK_REPORT_END_RE.search(clause) and last not in _NOUN_LIKE:
                return True
        no_action = last == "yok"
        if no_action:
            before, _, last = before.rpartition(" ")
            if last.endswith(("mak", "mek")) and _VERB_STEM_RE.fullmatch(last[:-3]):
                return True
            if last in _AMBIGUOUS_ACTIONS and not before:
                continue
            if _TASK_REPORT_RE.search(before) or _TASK_NOUN_RE.search(before) or before in ("henuz", "bugun"):
                continue
            if re.search(r"\b(?:yeni|hic)\b", before):
                continue
            if last in ("push", "commit", "deploy", "merge", "rebase"):
                return True
        if last in ("istemem", "istemiyorum", "istemiyoruz") and before and not before.endswith((" cikmak", " gitmek")):
            return True
        negative = _TASK_NEG_RE.fullmatch(last)
        if not negative:
            continue
        stem, suffix = negative.groups()
        verb = stem in _TASK_ACTIONS or bool(_VERB_STEM_RE.fullmatch(stem))
        if not verb and re.fullmatch(r"[a-z]{2,}[aeiou]", stem):
            # An inflected object or a plural imperative can disambiguate a vowel-final stem.
            verb = bool(re.search(r"\b\w+(?:y[iu]|n[iu]|l[ae]r[iu]|[dt][ae]n)$", before)
                        or (suffix and suffix.startswith(("yi", "yu", "ya", "ye"))))
        if suffix:
            if (suffix == "k") == no_action and verb:
                return True
            continue
        if not verb or _TASK_REPORT_RE.search(before) or _TASK_NOUN_RE.search(before):
            continue
        if _task_summary(clause) or (no_action and re.search(r"\b[a-z]+[dt][ae]$", before)):
            continue
        if last == "kisma" and re.search(r"\b\w+[iu]$", before):
            return True
        if last in _NOT_NEG and not (stem.endswith(("la", "le")) and re.search(r"\b\w+[iu]\b", before)):
            continue
        if before or (stem in _TASK_ACTIONS and last not in _BARE_NOUNS):
            return True
    return False


MAX_SCAN_CHARS = 12_000  # (tahmin) of one message; every Stop runs this over the last messages
_FENCED_RE = re.compile(r"^(`{3,}|~{3,}).*?^\1", re.DOTALL | re.MULTILINE)
_LOG_LINE_RE = re.compile(r"\s*\[?(?:\d{4}-\d\d-\d\d[T ]\d|\d\d:\d\d:\d\d|(?:INFO|WARN(?:ING)?|ERROR|DEBUG|TRACE)\s*[]:|])")


def sentences(text: str) -> list[str]:
    """The sentences and list items of a request, without fenced blocks, log lines and the middle of a huge paste."""
    text = _FENCED_RE.sub("\n", re.sub(r"^\s*/[\w:-]+\s+", "", text))  # "/name" before a request is no part of it
    if len(text) > MAX_SCAN_CHARS:  # a pasted log or file: the request itself is at the start or the end
        text = f"{text[:MAX_SCAN_CHARS // 2]}\n{text[-MAX_SCAN_CHARS // 2:]}"
    out: list[str] = []
    for part in re.split(r"\n+|(?<=[.!?;])\s+", text):
        if _LOG_LINE_RE.match(part):
            continue
        line = " ".join(_BULLET_RE.sub("", part.strip()).split())
        if line:
            out.append(line)
    return out


def constraint_sentences(text: str) -> list[str]:
    """The sentences of a request that forbid or limit something, found by wording: some are missed, some are not limits."""
    out = []
    for line in sentences(text):
        if len(line) > MAX_CHARS:
            continue
        n = _normalize(line)
        if len(line.split()) == 1:
            word = n.rstrip(".!")
            if (_TASK_NEG_RE.fullmatch(word) or _TASK_STRONG_NEG_RE.fullmatch(word)) and _task_limit(n):
                out.append(line)
            continue
        if _LIMIT_RE.search(n) or _task_limit(n):
            out.append(line)
        elif re.fullmatch(r"\w+ tercih (?:ederim|ediyorum|ederiz)[.!]?", n):
            continue
        elif not _task_summary(n) and not _TASK_REPORT_END_RE.search(n.rstrip(".!")) and _is_correction(line, False, n):
            out.append(line)
    return out


def rule_hash(line: str) -> str:
    return hashlib.sha256(normalize_turkish(line.strip()).encode("utf-8")).hexdigest()[:12]


def _safe_project(project: object) -> str | None:
    if not isinstance(project, str):
        return None
    clean = project.strip()
    if not clean or any(c in clean for c in "/\\:") or ".." in clean or any(ord(c) < 32 for c in clean):
        return None
    return clean


_COMMENT_RE = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
_BULLET_RE = re.compile(r"^(?:[-*+]\s+|\d+[.)]\s+)")


def _rule_files(project: object) -> list[str]:
    files = ["Companion/Kurallar.md"]
    safe = _safe_project(project)
    if safe:  # another project's file is never in this list
        files.append(f"Projeler/{safe}/Kurallar.md")
    return files


def _scrub(text: str) -> str:
    from .hooks import _scrub_text  # hooks imports this module lazily too; at import time it would be a cycle

    return _scrub_text(text)


def _rules_in(vault: str | Path, rel: str) -> list[str]:
    from .frontmatter import decode_note_bytes, is_private, is_untrusted, parse_note

    try:
        root = Path(vault)
        path = root / rel
        if not path.is_file() or not is_safe_vault_file(root, path):
            return []
        with path.open("rb") as fh:
            raw = fh.read(_MAX_RULE_BYTES)
        fm, body = parse_note(decode_note_bytes(raw))
        if is_private(fm.get("visibility")):
            return []
        if str(fm.get("validity") or "valid").strip().lower() == "rejected" or is_untrusted(rel, fm):
            return []
    except Exception:
        return []
    out: list[str] = []
    body = _COMMENT_RE.sub("", body)
    if "-----BEGIN" in body:  # a key block spans lines; single lines are scrubbed by the callers, where they are used
        body = _scrub(body)
    for line in body.splitlines()[:_MAX_RULE_LINES]:
        s = line.strip()
        if not s or s.startswith(("#", "---", ">")):
            continue
        s = _BULLET_RE.sub("", s).strip()
        if s:
            out.append(s)
    return out


# Words that mark a correction, not its subject; they must not dilute the comparison.
_MARKER_RE = re.compile(
    r"(?:de(?:mistim|mistik|dim|dik|medim|memistim)|soyle(?:dim|mistim|medim)|iste(?:dim|mistim|medim|miyorum|mem)|hayir|yok|yine|gene"
    r"|tekrar|artik|asla|sakin|unutma|bundan|itibaren|boyle|soyle|kac|kere|defa|kesinlikle|daima|surekli|hicbir|lutfen|sana|bi"
    r"|yanlis|seferinde|mutlaka|aklinda|tut)$"
)
# Too common to show that two sentences share a subject.
_COMMON_RE = re.compile(r"(?:dosya|proje|kullan|yap|once|sadece|olur|olsun|olmasin|yazma|yazil|sey|zaman|kendi)")
_SOFTEN = str.maketrans("ptkf", "bdgv")  # kitap/kitabi, cevap/cevabi
_SUFFIX_RE = re.compile(
    r"(?:l[ae]r|[iu]m[iu]z|[iu]n[iu]z|[iu]m|[iu]n|s?[iu]|y[iu]|n[iu]|[ny]?[ae]|[dt][ae]n?|n[dt][ae]n?|y?l[ae]|l[iu]|c[ae]|s[iu]z)*$"
)


def _same_word(a: str, b: str) -> bool:
    if a[:2] != b[:2]:  # cheap way out for the hundreds of unrelated pairs
        return False
    if token_matches(a, b) >= _MIN_TOKEN_MATCH:
        return True
    pairs = zip(a.translate(_SOFTEN), b.translate(_SOFTEN))
    n = next((i for i, (x, y) in enumerate(pairs) if x != y), min(len(a), len(b)))
    # "mesajini" / "mesajlari": the same stem when only case and possessive endings differ.
    # The length cap keeps the nested suffix pattern from backtracking for seconds on a crafted word.
    return n >= 4 and all(len(w) - n <= 12 and _SUFFIX_RE.match(w[n:]) for w in (a, b))


def _similarity(msg_tokens: list[str], rule_tokens: list[str]) -> float:
    m = {t for t in msg_tokens if not _MARKER_RE.match(t)}
    r = {t for t in rule_tokens if not _MARKER_RE.match(t)}
    pairs = [(q, d) for q in m for d in r if _same_word(q, d)]
    # "tablo ... tabloyu" against one "tablo" is one shared word, so count the smaller side.
    hits = min({q for q, _ in pairs}, {d for _, d in pairs}, key=len)
    if len(hits) < _MIN_SHARED or all(_COMMON_RE.match(t) for t in hits):
        return 0.0
    cover = len(hits) / min(len(m), len(r))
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
                if score and (best is None or score > best[0]) and _scrub(line):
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
                if rule_hash(line) == h and _scrub(line):
                    return line[:_HEAD_CHARS]
    except Exception:
        return None
    return None
