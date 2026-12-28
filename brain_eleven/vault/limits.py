"""Which of the user's limits still hold: a limit said earlier can be lifted, narrowed or replaced by a later message.

Pure wording rules over one session's own messages, oldest first; nothing is stored here. When a rule cannot tell what
a later sentence is about, the limit stays and is marked. A wrong "unknown" costs a question, a wrong "lifted" frees
the agent to do what was forbidden. So two comparisons: a loose one finds sentences about the same topic and can only
mark a limit as unsure or narrowed; "lifted" and "replaced" need the same words in the same order (``_ban_words``).
"""

from __future__ import annotations

from functools import lru_cache
import re
from typing import Any

from .corrections import (
    MAX_CHARS, _NO_PERMISSION_RE, _TASK_FREQUENCY_RE, _TASK_GATE_RE, _TASK_QUALIFIED_PERMISSION_RE, _task_limit,
    constraint_sentences, sentences, without_action_names,
)
from .search_text import normalize_turkish

ACTIVE, PARTIAL, CONFLICT, REPLACED, LIFTED = "active", "partial", "conflict", "replaced", "lifted"
_ENDED = (REPLACED, LIFTED)
MAX_LIMITS = 40
MAX_ENDED = 20
MAX_UNCLEAR = 3
MAX_PER_MESSAGE = 25
MAX_PER_PASTE = 12  # of a long message the last ones count, so a pasted log cannot push out what was typed
PASTE_CHARS = 2000
LIMIT_CHARS = 240

# Normalized text: ı→i, ö→o, ü→u, ş→s, ç→c, ğ→g.
_NEGATED_CAN = (
    r"(?:can|may) (?:no longer|never|not)|no longer (?:allowed|permitted|ok|okay|fine)|never (?:allowed|permitted|ok|okay|fine)"
    r"|(?:serbest|izinli)\w* degil"
)
_PERMITS_RE = re.compile(
    r"\b(?!ol[ae]bil)[a-z]*[ae]bilirs[iu]n(?:[iu]z)?\b|\b(?!ol[ae]bil)[a-z]{2,}[iu]l[ae]bilir\b(?! olmali)|\bserbest\w*"
    r"|\bizin (?:ver|var)(?!m[ei]|ilm[ei]|irse|ince|ene kadar)\w*|\bizinli\w*|\bsorun (?:degil|yok|olmaz)\b|\bsakinca(?:si)? (?:yok|kalmadi)\b"
    r"|\byou (?:can|may)\b|\b(?:is|are|it|its|now) (?:ok|okay|fine|allowed|permitted)\b|\bfeel free\b|\ballowed to\b"
    r"|\bno longer (?:forbidden|off limits|applies)\b"
)
# "No need to" ends a duty ("ask me first"), never a ban: "no need to touch the tests" is no permission to touch them.
_NO_NEED_RE = re.compile(
    r"\b(?:gerek|luzum) (?:yok|kalmadi)\b|\b(?:gerekmiyor|lazim degil)\b|\bno longer (?:needed|required|necessary|need|have)\b"
    r"|\b(?:no need|dont (?:need|have)|do not (?:need|have)) to\b"
)
_NO_NEED_TO_ASK_RE = re.compile(r"\b(?:sor|danis|onay al|izin al)m[ae]n[ae] gerek yok\b")
_ASK_DUTY_RE = re.compile(r"\b(?:sor|danis|(?:onay|izin|izn)\w* (?:al|iste|bekle))(?:[iu]n(?:[iu]z)?|y[iu]n(?:[iu]z)?)?[.!]?$")
_RULE = r"(?:yasa[kg]|kural|kisit|rules?\b|restriction|\bbans?\b)\w*"
_WEAK_RULE = r"(?:sinir|limit|constraint)\w*"  # also words for things in the code
_CANCEL = (
    r"(?:kalkti|kaldir(?!m)\w*|iptal(?! (?:etm|degil))\w*|gecersiz\w*|gecerli degil|bitti|unut(?!m)\w*|yok say(?!m)\w*|bosver\w*"
    r"|drop\w*|lift\w*|remov\w*|cancel\w*|ignore|forget|gone|over|no longer applies)"
)
_CANCELS_RULE_RE = re.compile(rf"\b{_RULE}.*\b{_CANCEL}\b|\b{_CANCEL}\b.*\b{_RULE}")
_CANCELS_WEAKLY_RE = re.compile(
    rf"\b{_WEAK_RULE}.*\b{_CANCEL}\b|\b{_CANCEL}\b.*\b{_WEAK_RULE}|\bunut(?!m)\w*|\b(?:forget|ignore)\b"
    r"|\bonay ver(?!m)\w*|\bonayliyorum\b|\b(?:i|we) approve\b"
)
# Read after the permissions that contain a negation themselves are taken out.
_NEGATIVE_PERMIT_RE = re.compile(r"\bno longer (?:forbidden|off limits|applies)\b|\bsorun degil\b|\b(?:artik )?gecerli degil\b")
_NEGATION_RE = re.compile(
    r"\b(?:no longer|never|not|dont|didnt|doesnt|cannot|cant|isnt|arent|wont|mustnt|shouldnt|degil\w*|demedim|sanma\w*|dusunme\w*|hayir|no)\b"
    r"|\bkaldirm\w*|\biptal etm\w*|\bunutm\w*|\bizin (?:ver(?:il)?|var)m\w*|\b(?:izin|izn|onay)\w* yok\b"
)
_FORBIDS_MORE_RE = re.compile(rf"\b[a-z]+[ae]m[ae]zs[iu]n(?:[iu]z)?\b|\b(?:{_NEGATED_CAN})\b|\byou (?:cannot|cant|are not allowed)\b")
_EXPLICIT_BAN_RE = re.compile(
    rf"\b(?:{_NEGATED_CAN})\b|\b[a-z]+m[ae]y[iu]n\b|[ae]m[ae]zs[iu]n|\b(?:yasak|never|dont|do not|cant|cannot|not allowed)\b"
)
_BANS_RE = re.compile(rf"{_EXPLICIT_BAN_RE.pattern}|\b[a-z]+m[ae]\b")
# A condition, exception, end or pointing word ("this file") narrows the limit; it does not lift it.
_CONDITION_RE = re.compile(
    r"\b(?!sakinca)(?:eger|if|unless|until|when|once (?:the|you|it|all|i|we|tests?)|after|only|except|just|sadece|yalniz\w*|haric|disinda|simdilik"
    r"|bu|su|o|this|that|these|those|kalsin|bir (?:kez|kere|defa)\w*|bugun\w*|gecici\w*|temporarily|for now|today|but"
    r"|[a-z]+(?:rs[ae]|ss[ae]|ms[ae]|ds[ae]|s[ae]m|s[ae]k|d[iu]kt[ae]n sonra|t[iu]kt[ae]n sonra|[iu]nc[ae]|[ae]n[ae] kadar))\b"
)
_ONLY_RE = re.compile(r"\b(?:sadece|yalniz|yalnizca|only|haric|disinda|except|en (?:fazla|cok)|at most|asla|never|sakin|must)\b")
# A number is an amount only next to such a word; otherwise it names a thing ("step 3").
_AMOUNT_RE = re.compile(r"\b(?:en (?:fazla|cok|az)|fazla\w*|gecme\w*|at (?:most|least)|max\w*|min|minimum|more than|fewer than|less than|up to)\b")
_LEAST_RE = re.compile(r"\b(?:en az|at least|min|minimum)\b")
_EXCLUSIVE_RE = re.compile(r"\b(?:sadece|yalniz|yalnizca|only)\b")
_INSTEAD_RE = re.compile(r"\b(?:yerine|instead|rather than)\b")
_YES_RE = re.compile(r"(?:evet|olur|tabii|onayliyorum|onay|yes|yep|sure|go ahead)\b.*")
_VAGUE_CANCEL_RE = re.compile(
    r"(?:(?:hayir|tamam|bunu|onu|sunu|hepsini|no|ok) )*(?:iptal(?: et\w*)?|vazgec\w*|bosver\w*|gerek kalmadi|cancel(?: (?:it|that|this|all))?"
    r"|never ?mind|forget (?:it|that)|scrap that)"
)
# Takes a permission back.
_TAKEBACK_RE = re.compile(
    r"\b(?:ancak|sadece|yalnizca) (?:benim )?(?:onay|izin|izn)\w*la\b"
    r"|\b[a-z]+[ae]bil[ae]c[ae]g[iu]n[iu] (?:soylemedim|demedim)\b|"
    r"\bgeri al(?!m)\w*|\b(?:yeniden|tekrar|yine|hala) gecerli\b|\bdedigim \w*\s?gecerli\b|\btake (?:that|it) back\b|\b(?:is|are) back\b"
    r"|\bizn\w* (?:\w+ )?(?:cek|unut|iptal)\w*|\brevoked\b|\bon again\b|\bactually no\b|\bstill (?:applies|holds)\b|\breinstate\w*"
)
_NOT_YET_RE = re.compile(r"\bnot yet\b|\bscratch that\b|\bhold off\b|\bchanged my mind\b|\bfikrimi degistirdim\b|\bsecond thoughts?\b|\b(?:dur|bekle|stop|wait)\b")
_TAG_QUESTION_RE = re.compile(r"[,.]?\s*(?:tamam m[ıi]|anlaştık m[ıi]|anlaşıldı m[ıi]|olur mu|ok|okay|understood|right|got it|deal)\s*\?\s*$", re.IGNORECASE)
_QUESTION_RE = re.compile(r"(?:is|are|can|may|could|should|do|does) (?:i|it|we|you|this|there)\b")
_QUOTE_RE = re.compile(r"^\s*(?:>\s?)+")
_PAST_RE = re.compile(r"\b[a-z]+(?:d|t)[iu](?:m|n|k|n[iu]z)?\b")
_ENGLISH_RE = re.compile(r"\b(?:the|my|rules?|ignore|forget|drop|remove|you|to|never|dont|do not|only|must|at most|can|may|is|are|any)\b")

_NOUN_TAIL_RE = re.compile(r"(?:l[ae]r)?(?:s?[iu])?(?:n?[iu]n|[ny]?[iu]|[ny]?[ae]|n?[dt][ae]n?|y?l[ae])?(?:ki)?")
_VERB_TAIL = r"(?:m[ae](?:k|y[iu]n(?:[iu]z)?|n(?:[iu]z?)?[ae]?|n(?:[iu]z)?d[ae]|d[ae]n)?|[ae]?m[ae]zs[iu]n(?:[iu]z)?|y?[ae]bil[iu]r\w*|[iu]yor\w*)?"
_VERB_TAIL_RE = re.compile(_VERB_TAIL)
_ENGLISH_NOUNS = ({"", "s"}, {"e", "es"})
_ENGLISH_VERBS = ({"", "s", "ed", "ink"}, {"e", "es", "ed", "ink"})  # test/testing, rename/renaming; g is compared as k
_STOP = frozenset(
    "artik simdi bana lutfen tamam evet hayir olur sen siz ben biz da de ve ile icin bir asla sakin sadece yalniz yalnizca en fazla cok"
    " az hic kesinlikle bundan boyle sonra once hala gerek yok kalmadi gerekmiyor luzum sorun degil olmaz iptal gecersiz gecerli kalkti"
    " bitti bosver vazgec vazgectim fikrimi degistirdim istersen rahatca tekrar yine mutlaka yerine haric disinda sakinca sakincasi hepsi tum"
    " butun mi mu miyim miyiz misin misiniz muyum muyuz musun musunuz var yani ayrica daha kadar her zaman ama fakat ancak sey onay onayliyorum"
    " the to of you can may now it is are be do not dont never must only most least please ok okay fine allowed permitted free feel"
    " go ahead and no longer cant cannot yes sure any anymore again on in into with for from all every need have forbidden off limits required"
    " necessary applies instead rather than just but which files's changed my mind a i we approve earlier".split()
)
_STOP_STEM_RE = re.compile(
    r"(?:serbest|izin|izn|izinli|yasa[kg]|kural|kisit)(?:l[ae]r)?[a-z]{0,4}|(?:kaldir|unut)[a-z]{0,6}|ver(?:iyorum|iyoruz|d[iu]m|d[iu]k|ildi)"
    rf"|(?:rule|restriction|ban|lift|cancel|dropp?|remove|ignore|forget)(?:s|d|ed|ing)?|(?:yap|et|ed|ol){_VERB_TAIL}"
)
_GENERIC_RE = re.compile(rf"(?:dosya|klasor|dal|kod){_NOUN_TAIL_RE.pattern}|(?:file|folder|branche?|code)s?|director(?:y|ies)")


@lru_cache(maxsize=4096)
def _plain(text: str) -> str:
    """Lower case, no Turkish letters, no suffix after an apostrophe ("src'ye" → "src"), English "n't" kept.

    A capital letter alone is a name ("table B"): it becomes a word of its own.
    """
    text = re.sub(r"(?<=n)['’]t\b", "t", text)
    text = re.sub(r"['’]\w+", "", text)
    text = re.sub(r"(?<=\s)([A-HJ-Z])\b(?!\.\w)|^([B-HJ-NP-Z])\b(?!\.\w)|^(A)(?= \w*[çğıöşü])", lambda m: f"x{m[0]}0", text)
    return " ".join(normalize_turkish(text).split())


@lru_cache(maxsize=8192)
def _same(a: str, b: str, english: bool = False, verbs: bool = False) -> bool:
    """Two forms of one word: the same start and only endings of the language after it.

    Verb endings count only for the two verbs: "reader" and "readme", "yazı" and "yazar" are different things.
    """
    a, b = a.replace("g", "k"), b.replace("g", "k")
    if a == b:
        return True
    size = 0
    while size < min(len(a), len(b)) and a[size] == b[size]:
        size += 1
    if english:
        sets = _ENGLISH_VERBS if verbs else _ENGLISH_NOUNS
        return any({a[cut:], b[cut:]} <= forms for cut in range(size, 2, -1) for forms in sets)
    tail = _VERB_TAIL_RE if verbs else _NOUN_TAIL_RE
    return any(tail.fullmatch(a[cut:]) and tail.fullmatch(b[cut:]) for cut in range(size, 1 if verbs else 2, -1))


@lru_cache(maxsize=4096)
def _topic(plain: str) -> tuple[str, ...]:
    """The words that say what a sentence is about, in order: no numbers, filler or permission words."""
    words = [w.strip("./-_") for w in re.findall(r"[a-z0-9_./-]+", plain)]
    return tuple(dict.fromkeys(w for w in words if w and not w.isdigit() and w not in _STOP and not _STOP_STEM_RE.fullmatch(w)))


@lru_cache(maxsize=4096)
def _starts(plain: str) -> frozenset[str]:
    return frozenset(word[:2].replace("g", "k") for word in _topic(plain) if not _GENERIC_RE.fullmatch(word))


@lru_cache(maxsize=4096)
def _named_numbers(plain: str) -> frozenset[str]:
    return frozenset() if _AMOUNT_RE.search(plain) else frozenset(re.findall(r"(?<![\w.])\d+(?!\w|\.\d)", plain))


def _verb(topic: tuple[str, ...], plain: str) -> str:
    """English has its verb first, Turkish last."""
    return topic[0 if _ENGLISH_RE.search(plain) else -1]


def _compare(limit: str, later: str) -> str:
    """How *later* covers the topic of *limit* (both plain): ``full``, ``narrower``, ``unsure`` or ``none``."""
    if _starts(limit) and _starts(later) and _starts(limit).isdisjoint(_starts(later)):
        return "none"
    named = (_named_numbers(limit), _named_numbers(later))
    if named[0] and named[1] and not named[0] & named[1]:
        return "none"
    how = _compare_words(limit, later)
    if how == "full" and named[0] != named[1]:
        return "narrower" if named[0] < named[1] else "unsure"
    return how


def _compare_words(limit: str, later: str) -> str:
    c, r = _topic(limit), _topic(later)
    if not c or not r:
        return "none"
    english = bool(_ENGLISH_RE.search(limit) and _ENGLISH_RE.search(later))
    c_verb, r_verb = _verb(c, limit), _verb(r, later)

    def same(a: str, b: str) -> bool:
        return _same(a, b, english) or (a == c_verb and b == r_verb and _same(a, b, english, True))

    missing = [a for a in c if not any(same(a, b) for b in r)]
    extra = [b for b in r if not any(same(a, b) for a in c)]
    shared = len(c) - len(missing)
    if not shared:
        return "none"
    named_missing = [a for a in missing if not _GENERIC_RE.fullmatch(a)]
    named_extra = [b for b in extra if not _GENERIC_RE.fullmatch(b)]
    if not named_missing and not named_extra:
        if missing and extra:  # the files / the branch
            return "unsure" if shared > 1 else "none"
        return "full" if len(r) > 1 or not missing else "unsure"
    if not named_missing:
        return "narrower"
    if not named_extra:
        return "unsure"
    # Other words on both sides: the same object with another verb may matter, another object does not.
    things = [a for a in c if a != c_verb and not _GENERIC_RE.fullmatch(a)]
    later_things = [b for b in r if b != r_verb and not _GENERIC_RE.fullmatch(b)]
    same_things = things and len(things) == len(later_things) and all(any(_same(a, b, english) for b in later_things) for a in things)
    return "unsure" if same_things else "none"


# The strict side: what a sentence says word for word, with only these left out.
_FILLER = r"(?<!\S)(?:artik|asla|sakin|lutfen|kesinlikle|simdi|hic|istersen|bundan (?:boyle|sonra)|please|now|ever|the|anymore|after all|from now on)(?![^\s.,!;:])"
_BAN_TR_RE = re.compile(r"(.+ )?([a-z]{2,}?)m[ae](?:y[iu]n(?:[iu]z)?|m[ae]lis[iu]n)?")
_BAN_EN_RE = re.compile(r"(?:never|do not|dont|you (?:cannot|cant|may not|must not|mustnt|are not allowed to)) (.+)")
_PERMIT_TR_RE = re.compile(
    r"(.+ )?([a-z]{2,}?)(?:y?[ae]bil[iu]rs[iu]n(?:[iu]z)?"
    r"|m[ae](?:k|n[ae]?|n[iu]z[ae]?|kta|kte|nd[ae]) (?:serbest|izin (?:veriyorum|verdim|var)|sakinca(?:si)? yok|sorun (?:yok|degil))"
    r"|m[ae] (?:yasagi|kurali)(?:ni)? (?:kaldirdim|kaldiriyorum|kalkti|iptal ettim|iptal ediyorum|gecersiz|gecerli degil))"
)
_LIFT_ACTION_RE = re.compile(
    r"(.+) yasagi(?:ni)? (?:kaldirdim|kaldiriyorum|kalkti|iptal ettim|iptal ediyorum|gecersiz|gecerli degil)"
)
_PERMIT_EN_RE = re.compile(
    r"(?:you (?:can|may)|feel free to|(?:it is|its) (?:ok|okay|fine|allowed) to|you are allowed to|i allow you to) (.+?)(?: again)?"
)
_LIFTS_ALL_RE = re.compile(
    r"(?:koydugum |verdigim )?(?:tum|butun) (?:kurallari|yasaklari|kisitlari|kisitlamalari) (?:kaldirdim|kaldiriyorum|iptal ettim|iptal ediyorum)"
    r"|i (?:lift|lifted|drop|dropped|remove|removed) all (?:my |of my )?(?:rules|restrictions|bans)"
)
# Parts of a sentence that add nothing to a permission beside them.
_ADDS_NOTHING_RE = re.compile(r"(?:tamam|evet|peki|ok|okay|yes|sure|sorun (?:yok|degil|olmaz))")
# Only before the permission; after it they take it back.
_CHANGED_MIND_RE = re.compile(r"(?:fikrimi degistirdim|vazgectim|(?:i|ive) changed my mind)")
_POINTS_RE = re.compile(r"\b(?:bu|su|o|bunu|sunu|onu|bun\w+|ona|suna|onlar\w*|sunlar\w*|[bso]?[u]?ra(?:ya|da|dan|yi|si\w*)|diger\w*|obur\w*|this|that|these|those|it|them|there|here|one|ones|other|him|her)\b")


@lru_cache(maxsize=8192)
def _words(text: str) -> str:
    """Normalized words in order; an apostrophe joins its suffix, so "main'e" and "main'den" stay two things."""
    text = normalize_turkish(re.sub(r"(?<=\w)['’](?=\w)", "", text))
    return " ".join(w for w in (w.rstrip(".,!;:") for w in re.sub(_FILLER, " ", text).split()) if w)


def _now(text: str) -> bool:
    return bool(re.search(r"\b(?:now|simdi)\b", _plain(text)))


def _tr_key(match: re.Match[str] | None) -> tuple[str, str] | None:
    if not match:
        return None
    stem = match[2]
    return (match[1] or "").strip(), stem[:-1] + "t" if stem.endswith("d") else stem  # etme / edebilirsin


@lru_cache(maxsize=8192)
def _ban_words(text: str) -> tuple[str, str] | None:
    """What a plain ban forbids, word for word: (objects, verb). ``None`` for any other sentence."""
    words = _words(text)
    english = _BAN_EN_RE.fullmatch(words)
    return (english[1], "") if english else _tr_key(_BAN_TR_RE.fullmatch(words))


@lru_cache(maxsize=8192)
def _permit_words(text: str) -> tuple[str, str] | None:
    words = _words(text)
    english = _PERMIT_EN_RE.fullmatch(words)
    if english:
        return english[1], ""
    key = _tr_key(_PERMIT_TR_RE.fullmatch(words))
    if key:
        return key
    # "Yayın yasağını kaldırdım" names the whole action in "Yayın yapma".
    action = _LIFT_ACTION_RE.fullmatch(words)
    return (action[1], "yap") if action else None


def _adds_nothing(plain: str, before: bool, bans: set[Any]) -> bool:
    """Another part of the message that cannot narrow the permission beside it: a filler, or a plain permission for another of the *bans*."""
    bound = _CONDITION_RE.search(plain) or _ONLY_RE.search(plain) or _POINTS_RE.search(plain) or _negated(plain)
    filler = _ADDS_NOTHING_RE.fullmatch(plain) or (before and _CHANGED_MIND_RE.fullmatch(plain))
    return bool(filler) or (_permit_words(plain) in bans and not bound)


def _replaces(older: str, newer: str) -> bool:
    """The same limit with another amount, or "Y instead of X" / "X yerine Y" in otherwise the same words."""
    old, new = _words(older).split(), _words(newer).split()
    if _AMOUNT_RE.search(" ".join(new)) and len(old) == len(new):
        changed = [(a, b) for a, b in zip(old, new) if a != b]
        if len(changed) != 1 or not all(x.isdigit() for x in changed[0]):
            return False
        # The number that changed must be the amount itself, not the name of a thing ("step 3").
        at = next(i for i, (a, b) in enumerate(zip(old, new)) if a != b)
        only_number = sum(x.isdigit() for x in new) == 1
        return new[at - 1] in ("fazla", "cok", "az", "most", "least", "max", "maksimum", "to") or (only_number and "fazla" in new)
    text = " ".join(new)
    match = re.fullmatch(r"(?P<x>.+?) yerine (?P<rest>.+)|(?P<rest_en>.+) instead of (?P<x_en>.+)", text)
    if not match or _BANS_RE.search(_plain(newer)):  # "do not use yarn instead of npm" adds a limit
        return False
    gone, rest = (match["x"] or match["x_en"]).split(), (match["rest"] or match["rest_en"]).split()
    return len(rest) == len(old) and [a for a, b in zip(old, rest) if a != b] == gone


def _negated(plain: str) -> bool:
    return bool(_NEGATION_RE.search(_NEGATIVE_PERMIT_RE.sub(" ", _NO_NEED_RE.sub(" ", plain))))


@lru_cache(maxsize=8192)
def _banned(plain: str) -> bool:
    return bool(_BANS_RE.search(plain)) or _task_limit(plain)


def _permits(plain: str) -> bool:
    if len(plain) > PASTE_CHARS:
        return False
    found = _PERMITS_RE.search(plain) or _NO_NEED_RE.search(plain) or _CANCELS_RULE_RE.search(plain)
    return bool(found) and not _negated(plain) and not _QUESTION_RE.match(plain)


@lru_cache(maxsize=8192)
def is_limit(sentence: str) -> bool:
    return bool(constraint_sentences(sentence)) or (len(sentence) <= MAX_CHARS and bool(_FORBIDS_MORE_RE.search(_plain(sentence))))


class _Tracker:
    def __init__(self, old: list[dict[str, Any]], unclear: list[dict[str, str]]) -> None:
        self.limits = [dict(rec) for rec in old]
        self.unclear = list(unclear)
        self.dropped = 0
        self.freed: list[dict[str, Any]] = []  # by the message before this one
        self.freed_now: list[dict[str, Any]] = []

    def next_message(self) -> None:
        self.freed, self.freed_now = self.freed_now, []

    def _open(self) -> list[dict[str, Any]]:
        return [rec for rec in self.limits if rec["state"] not in _ENDED]

    def _mark(self, rec: dict[str, Any], state: str, by: str, at: str) -> None:
        rec.update(state=state, by=by[:LIMIT_CHARS], by_at=at)
        if state != CONFLICT:
            self.freed_now.append(rec)

    def vague(self, sentence: str, at: str) -> None:
        entry = {"text": sentence[:LIMIT_CHARS], "at": at}
        if self._open() and entry not in self.unclear:
            self.unclear = [*self.unclear, entry][-MAX_UNCLEAR:]

    def take_back(self, sentence: str, at: str, *, only_recent: bool = False) -> bool:
        """The word may end the last permission: the limits it freed hold again, as unsure."""
        ended = [rec for rec in self.limits if rec["state"] in (*_ENDED, PARTIAL) and rec.get("by") != sentence[:LIMIT_CHARS]]
        recent = [rec for rec in ended if any(rec is x for x in (*self.freed, *self.freed_now))]
        topic = _plain(sentence)
        named = [] if only_recent else [rec for rec in ended if _compare(_plain(rec["text"]), topic) != "none"]
        hit = named or recent or ([] if only_recent else ended[-1:])
        for rec in hit:
            self._mark(rec, CONFLICT, sentence, at)
        return bool(hit)

    def not_so(self, sentence: str, at: str) -> None:
        """A "no" right after a permission, without another object of its own, ends that permission."""
        plain = _plain(sentence)
        # A noun in a report ("harcama raporu") is not a new order. A bare "harcama!" still counts.
        ban = _EXPLICIT_BAN_RE.search(plain) or (_BANS_RE.search(plain) and _BANS_RE.search(without_action_names(plain)))
        if not (_negated(plain) or ban or _NOT_YET_RE.search(plain)):
            return
        topic = _topic(plain)
        short = (len(topic) <= 1 or _NO_PERMISSION_RE.fullmatch(plain)) and len(plain.split()) <= 8
        for rec in [*self.freed, *self.freed_now]:
            shared = any(_same(a, b) for a in _topic(_plain(rec["text"])) for b in topic)
            if rec["state"] != CONFLICT and (short or shared or _NOT_YET_RE.search(plain)):
                self._mark(rec, CONFLICT, sentence, at)

    def bare_ban(self, sentence: str, at: str) -> None:
        """ "Dokunma!" after "dokunabilirsin": one verb, without its object."""
        plain = _plain(sentence).strip(" .!")
        for rec in self.limits:
            topic = _topic(_plain(rec["text"]))
            if rec["state"] in (*_ENDED, PARTIAL) and topic and _same(_verb(topic, _plain(rec["text"])), plain, verbs=True):
                self._mark(rec, CONFLICT, sentence, at)

    def add(self, sentence: str, at: str) -> None:
        text, plain = sentence[:LIMIT_CHARS], _plain(sentence)
        starts, words, kept = _starts(plain), _words(text), []
        # A request for the forbidden act is a conflict, never an explicit lift.
        requested = re.sub(r"(m[ae])n(?:iz)?i istiyorum$", r"\1", words)
        request_key = _ban_words(requested) if requested != words else None
        opposite = ""
        if words.endswith(" istiyorum"):
            opposite = words.removesuffix(" istiyorum") + " istemiyorum"
        elif words.endswith(" istemiyorum"):
            opposite = words.removesuffix(" istemiyorum") + " istiyorum"
        for rec in self.limits:
            same = _words(rec["text"]) == words or (_ban_words(rec["text"]) and _ban_words(rec["text"]) == _ban_words(text))
            if same and _now(rec["text"]) == _now(text):  # "never" is not replaced by "not now"
                continue  # said again: it holds again, as the newest
            older = _plain(rec["text"])
            if rec["state"] in _ENDED:
                if _compare(older, plain) == "full" and _BANS_RE.search(plain):
                    self._mark(rec, CONFLICT, sentence, at)
            elif _replaces(rec["text"], sentence):
                self._mark(rec, REPLACED, sentence, at)
            elif (request_key and request_key == _ban_words(rec["text"])) or (opposite and opposite == _words(rec["text"])):
                self._mark(rec, CONFLICT, sentence, at)
            elif _INSTEAD_RE.search(plain) or (_EXCLUSIVE_RE.search(older) and _EXCLUSIVE_RE.search(plain)):
                a, b = _topic(older), _topic(plain)
                if a and b and (_compare(older, plain) != "none" or _same(_verb(a, older), _verb(b, plain), verbs=True)):
                    self._mark(rec, CONFLICT, sentence, at)
            elif _starts(older) == starts and _compare(older, plain) == "full" and _compare(plain, older) == "full":
                least = bool(_LEAST_RE.search(older)) != bool(_LEAST_RE.search(plain))
                numbers = re.findall(r"\d+", older) != re.findall(r"\d+", plain)
                if bool(_BANS_RE.search(older)) != bool(_BANS_RE.search(plain)) or (numbers and not least and _AMOUNT_RE.search(plain)):
                    self._mark(rec, CONFLICT, sentence, at)
            kept.append(rec)
        self.limits = [*kept, {"text": text, "at": at, "state": ACTIVE}]
        self.trim()

    def trim(self) -> None:
        """Only the newest are kept: every sentence is compared with all of them, and a pasted log has thousands."""
        ended = [rec for rec in self.limits if rec["state"] in _ENDED]
        held = self._open()
        if len(ended) > MAX_ENDED or len(held) > MAX_LIMITS:
            self.dropped += max(0, len(held) - MAX_LIMITS)
            keep = {id(rec) for rec in [*ended[-MAX_ENDED:], *held[-MAX_LIMITS:]]}
            self.limits = [rec for rec in self.limits if id(rec) in keep]

    def permit(self, clause: str, sentence: str, at: str, alone: bool) -> None:
        """*clause* carries the permission; *alone*: nothing else in the message can limit it."""
        whole = _plain(sentence)
        plain = _plain(clause) if len(_topic(_plain(clause))) > 1 else whole
        if _LIFTS_ALL_RE.fullmatch(_words(clause)):
            for rec in self._open():
                self._mark(rec, LIFTED if alone else PARTIAL, sentence, at)
            return
        exact = _permit_words(clause)
        same = [rec for rec in self._open() if exact and exact == _ban_words(rec["text"])]
        for rec in same:
            vague = not exact[0] or _POINTS_RE.search(_words(clause))  # "you can touch it": may be about something else
            self._mark(rec, PARTIAL if vague or not alone else LIFTED, sentence, at)
        plain = re.sub(rf"\b({_RULE}) (?:about|on|for|against)\b", r"\1", plain)
        cancels = bool(_CANCELS_RULE_RE.search(plain))
        duty = bool(_NO_NEED_RE.search(plain)) and not _PERMITS_RE.search(plain) and not cancels
        if duty:
            # Only withdraw the exact requirement. A ban mentioning it still holds.
            ended = re.fullmatch(r"(.+) (?:gerekmiyor|lazim degil)", _words(clause))
            if ended and not _POINTS_RE.search(ended[1]):
                required = ended[1] + " lazim"
                for rec in self._open():
                    if _words(rec["text"]) == required:
                        self._mark(rec, LIFTED if alone else PARTIAL, sentence, at)
                        return
        if not _topic(plain):
            if cancels or len(whole.split()) <= 4:
                self.vague(sentence, at)
            return
        for rec in self._open():
            older = _plain(rec["text"])
            how = "none" if any(rec is x for x in same) else _compare(older, plain)
            asking = _ASK_DUTY_RE.search(older) and _NO_NEED_TO_ASK_RE.search(plain)
            if how == "none" or (duty and _banned(older) and not asking):
                continue
            if how == "full" and _EXCLUSIVE_RE.search(older):
                continue  # "only work in src" is not touched by "you can work in src"
            narrower = how == "narrower" or (how == "full" and (_CONDITION_RE.search(whole) or _negated(whole)))
            self._mark(rec, PARTIAL if narrower else CONFLICT, sentence, at)

    def answer(self, sentence: str, at: str, asked: str | None) -> None:
        """A bare yes: it may answer the agent's own question about a limit, but it never lifts one by itself."""
        if asked is None:
            self.vague(sentence, at)
            return
        questions = [_plain(q) for q in sentences(asked) if q.rstrip().endswith("?")]
        for rec in self._open():
            if any(_compare(_plain(rec["text"]), q) != "none" for q in questions[-2:]):
                self._mark(rec, CONFLICT, sentence, at)

    def against(self, sentence: str, at: str) -> None:
        """A word that may end a limit without saying so, or a plain order for the very thing it forbids."""
        plain = _plain(sentence)
        if len(sentence) > MAX_CHARS or _QUESTION_RE.match(plain):
            return
        if _CANCELS_WEAKLY_RE.search(plain) and not re.search(r"\b(?:dont|do not|never) (?:forget|ignore)\b", plain):
            topic = re.sub(rf"\b{_WEAK_RULE}|\b(?:what|i|said|about|earlier|dedig\w*|not)\b", " ", plain)
            if _topic(topic):
                for rec in self._open():
                    if _compare(_plain(rec["text"]), topic) != "none":
                        self._mark(rec, CONFLICT, sentence, at)
            else:
                self.vague(sentence, at)
        elif not (_PAST_RE.search(plain) or _BANS_RE.search(plain) or re.search(rf"\b{_RULE}", plain)):
            for rec in self._open():
                older = _plain(rec["text"])
                if _BANS_RE.search(older) and _compare(older, plain) == "full":
                    self._mark(rec, CONFLICT, sentence, at)


def follow_limits(
    messages: list[dict[str, Any]], old: list[dict[str, Any]] | None = None, unclear: list[dict[str, str]] | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, str]], int]:
    """Limits with their state, oldest first, the sentences whose scope is unknown, and how many limits did not fit.

    *messages*: ``text``, ``at`` (time or "") and ``asked`` (the agent's text before it, ``None`` when unknown).
    *old*: the limits of the session's earlier card; messages that are read again simply apply again.
    """
    tracker = _Tracker(old or [], unclear or [])
    for message in messages:
        tracker.next_message()
        at, lines = str(message.get("at") or ""), message["text"].splitlines()
        parts = sentences("\n".join(_QUOTE_RE.sub("", line) for line in lines))
        # A quoted permission is somebody else's or an old one; a quoted ban still counts, to be safe.
        quoted = set(sentences("\n".join(_QUOTE_RE.sub("", line) for line in lines if _QUOTE_RE.match(line))))
        # Code blocks and log lines are left out of the sentences, but may hold the condition of a permission.
        whole = len(re.findall(r"\w+", "\n".join(re.sub(r"^\s*\d+[.)]\s", "", line) for line in lines))) <= sum(len(re.findall(r"\w+", p)) for p in parts)
        relevant = [i for i, s in enumerate(parts) if is_limit(s) or _permits(_plain(s))]
        skipped = set(relevant[: -(MAX_PER_PASTE if len(message["text"]) > PASTE_CHARS else MAX_PER_MESSAGE)])
        tracker.dropped += sum(is_limit(parts[i]) for i in skipped)
        for number, sentence in enumerate(parts):
            if number in skipped:
                continue
            if sentence.rstrip().endswith("?"):
                if not _task_limit(_plain(sentence)) or not re.search(r"\b[a-z]+m[ae]s[ae]n olur mu\?$", _plain(sentence)):
                    sentence = _TAG_QUESTION_RE.sub("", sentence)  # "don't push, ok?" is no question
                if not is_limit(sentence) or (sentence.rstrip().endswith("?") and not _task_limit(_plain(sentence))):
                    continue
            plain, limit = _plain(sentence).strip(" .!"), is_limit(sentence)
            clauses = [c.strip() for c in re.split(r"[,;]\s+|\b(?:ama|fakat|ancak|but|however)\b", sentence) if c.strip()]
            permits = [] if sentence in quoted else [c for c in clauses if _permits(_plain(c)) and (_permit_words(c) or not _ban_words(c))]
            if not permits:
                tracker.not_so(sentence, at)
            if _VAGUE_CANCEL_RE.fullmatch(plain):
                tracker.take_back(sentence, at, only_recent=True)
                tracker.vague(sentence, at)
                continue
            if not permits and _TAKEBACK_RE.search(plain):
                known = tracker.take_back(sentence, at)
                if not limit:
                    if not known and not any(_compare(_plain(rec["text"]), plain) != "none" for rec in tracker._open()):
                        tracker.vague(sentence, at)
                    continue
            if " " not in plain and _BANS_RE.search(plain):
                tracker.bare_ban(sentence, at)
                if limit:
                    tracker.add(sentence, at)
            elif not limit and len(parts) == 1 and len(plain.split()) <= 3 and _YES_RE.fullmatch(plain):
                tracker.answer(sentence, at, message.get("asked"))
            elif not permits:
                if limit:
                    tracker.add(sentence, at)
                elif sentence not in quoted:
                    tracker.against(sentence, at)
            else:
                bans = {_ban_words(rec["text"]) for rec in tracker.limits} - {None}
                first = clauses.index(permits[0])
                rest = [(_plain(c).strip(" .!"), i < first) for i, c in enumerate(clauses) if c not in permits or len(permits) > 1]
                others = [(_plain(p).strip(" .!"), i < number) for i, p in enumerate(parts) if i != number]
                scoped = limit and bool(_TASK_QUALIFIED_PERMISSION_RE.search(plain))
                alone = not scoped and whole and all(_adds_nothing(c, before, bans) for c, before in [*rest, *others])
                for clause in clauses:
                    if clause in permits:
                        tracker.permit(clause, sentence, at, alone)
                        if scoped:
                            tracker.add(sentence, at)
                        elif limit and _TASK_GATE_RE.search(plain):
                            if not any(rec["state"] == PARTIAL and rec.get("by") == sentence for rec in tracker.freed_now):
                                tracker.add(sentence, at)
                        elif (_ONLY_RE.search(_plain(clause)) or _TASK_FREQUENCY_RE.search(_plain(clause))) and is_limit(clause):
                            tracker.add(clause, at)
                    elif limit and re.search(r"\b(?:bana|bize) birak[.!]?$", _plain(clause)):
                        tracker.add(sentence, at)
                    elif is_limit(clause) or _ban_words(clause):
                        tracker.add(clause, at)
    tracker.trim()
    return tracker.limits, tracker.unclear if tracker._open() else [], tracker.dropped
