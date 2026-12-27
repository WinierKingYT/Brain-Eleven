"""Which of the user's limits still hold: a limit said earlier can be lifted, narrowed or replaced by a later message.

Pure wording rules over one session's own messages, oldest first; nothing is stored here. When a rule cannot tell what
a later sentence is about, the limit stays and is marked, so a wrong guess never frees the agent.
"""

from __future__ import annotations

from functools import lru_cache
import re
from typing import Any

from .corrections import MAX_CHARS, constraint_sentences, sentences
from .search_text import normalize_turkish

ACTIVE, PARTIAL, CONFLICT, REPLACED, LIFTED = "active", "partial", "conflict", "replaced", "lifted"
_ENDED = (REPLACED, LIFTED)
MAX_LIMITS = 60
MAX_ENDED = 20
MAX_UNCLEAR = 3
MAX_PER_MESSAGE = 20  # more in one message is a paste; its last ones count, so it cannot push out what was typed
LIMIT_CHARS = 240

# Normalized text: ı→i, ö→o, ü→u, ş→s, ç→c, ğ→g.
_PERMITS_RE = re.compile(
    r"\b(?!ol[ae]bil)[a-z]*[ae]bilirs[iu]n(?:[iu]z)?\b|\b(?!ol[ae]bil)[a-z]{2,}[iu]l[ae]bilir\b|\bserbest\w*"
    r"|\bizin (?:ver|var)(?!m[ei])\w*|\bizinli\w*|\b(?:gerek|luzum) (?:yok|kalmadi)\b|\bgerekmiyor\b"
    r"|\bsorun (?:degil|yok|olmaz)\b|\bsakincasi (?:yok|kalmadi)\b"
    r"|\byou (?:can|may)\b|\b(?:is|are|it|its|now) (?:ok|okay|fine|allowed|permitted)\b|\bfeel free\b|\ballowed to\b"
    r"|\bno longer (?:forbidden|off limits|needed|required|necessary|applies)\b|\b(?:no need|dont (?:need|have)|do not (?:need|have)) to\b"
)
_RULE = r"(?:yasa[kg]|kural|sinir|kisit|limit|rules?\b|restriction|constraint|ban\b)\w*"
_CANCEL = (
    r"(?:kalkti|kaldir(?!m[ae]\b|m[ae]y)\w*|iptal(?! etm[ae]\b)\w*|gecersiz\w*|gecerli degil|bitti|unut(?!m[ae]\b)\w*|yok say\w*|bosver\w*"
    r"|drop\w*|lift\w*|remov\w*|cancel\w*|ignore|forget|gone|over|no longer applies)"
)
_CANCELS_RULE_RE = re.compile(rf"\b{_RULE}.*\b{_CANCEL}\b|\b{_CANCEL}\b.*\b{_RULE}")
_ALL_RE = re.compile(r"\b(?:tum|butun|hepsi\w*|her|all|every)\b")
_NOT_PERMIT_RE = re.compile(
    r"\b(?:demedim|sanma|dusunme|cannot|can not|cant|may not|not (?:allowed|ok|okay|fine)|isnt|arent|dont (?:lift|drop|remove|cancel|ignore))\b"
)
_FORBIDS_MORE_RE = re.compile(r"\b[a-z]+[ae]m[ae]zs[iu]n(?:[iu]z)?\b|\byou (?:cannot|can not|cant|may not|are not allowed)\b")
# A permission with a condition, an exception or an end narrows the limit; it does not lift it.
_CONDITION_RE = re.compile(
    r"\b(?:eger|if|unless|until|when|once (?:the|you|it|all|i|we|tests?)|after|only|except|just|sadece|yalniz\w*|haric|disinda|simdilik|bu (?:sefer|kez)\w*"
    r"|bir (?:kez|kere|defa)\w*|bugun\w*|gecici\w*|temporarily|for now|this time|today|but"
    r"|[a-z]+(?:rs[ae]|ss[ae]|ms[ae]|ds[ae]|s[ae]m|s[ae]k|d[iu]kt[ae]n sonra|t[iu]kt[ae]n sonra|[iu]nc[ae]|[ae]n[ae] kadar))\b"
)
_ONLY_RE = re.compile(r"\b(?:sadece|yalniz|yalnizca|only|haric|disinda|except|en (?:fazla|cok)|at most|asla|never|sakin|must)\b")
# A number is an amount only next to such a word; otherwise it names a thing ("step 3").
_AMOUNT_RE = re.compile(r"\b(?:en (?:fazla|cok|az)|fazla\w*|gecme\w*|at (?:most|least)|max\w*|min|minimum|more than|fewer than|less than|up to)\b")
_EXCLUSIVE_RE = re.compile(r"\b(?:sadece|yalniz|yalnizca|only)\b")
_INSTEAD_RE = re.compile(r"\b(?:yerine|instead|rather than)\b")
_BANS_RE = re.compile(r"\b[a-z]+m[ae]\b|\b[a-z]+m[ae]y[iu]n\b|[ae]m[ae]zs[iu]n|\b(?:yasak|never|dont|do not|cant|cannot|can not|may not|not allowed)\b")
_YES_RE = re.compile(r"(?:evet|olur|tabii|onayliyorum|onay|yes|yep|sure|go ahead)\b.*")
_VAGUE_CANCEL_RE = re.compile(
    r"(?:(?:hayir|tamam|bunu|onu|sunu|hepsini|no|ok) )*(?:iptal(?: et\w*)?|vazgec\w*|bosver\w*|gerek kalmadi|cancel(?: (?:it|that|this|all))?"
    r"|never ?mind|forget (?:it|that)|scrap that)"
)
_PAST_RE = re.compile(r"\b[a-z]+(?:d|t)[iu](?:m|n|k|n[iu]z)?\b")
_ENGLISH_RE = re.compile(r"\b(?:the|you|to|never|dont|do not|only|must|at most|can|may|is|are|any)\b")

_SUFFIX = (
    r"(?:l[ae]r|n[iu]n|n[iu]|n[ae]|s[iu]n|s[iu]|y[iu]n|y[iu]|y[ae]|[iu]yor|[ae]c[ae]k|y?[ae]bil|[iu]r|[ae]r|r|t[ae]n?|d[ae]n?"
    r"|[dt][iu]|m[ae]k|m[ae]|m[iu]|ki|l[iu]k|[iu]m|[iu]n|[iu]z|[iu]|[ae]|m|n|es|s|ed|in[gk])*"  # g is compared as k
)
_SUFFIX_RE = re.compile(_SUFFIX)
_SHORT_VERB_RE = re.compile(r"(?:m[ae](?:k|y[iu]n|n[ae])?|[ae]bil[iu]r\w*)?")  # after a two-letter stem: at, al, aç
_LIGHT_VERB_RE = re.compile(rf"(?:yap|et|ed|ol){_SUFFIX}")
_STOP = frozenset(
    "artik simdi bana lutfen tamam evet hayir olur sen siz ben biz bu su da de ve ile icin bir asla sakin sadece yalniz yalnizca en fazla cok"
    " az hic kesinlikle bundan boyle sonra once hala gerek yok kalmadi gerekmiyor luzum sorun degil olmaz iptal gecersiz gecerli kalkti"
    " bitti bosver vazgec vazgectim fikrimi degistirdim istersen rahatca tekrar yine mutlaka yerine haric disinda sakincasi hepsi tum butun"
    " var yani ayrica daha kadar her zaman ama fakat ancak sey"
    " the to of you can may now it is are be do not dont never must only at most least please ok okay fine allowed permitted free feel"
    " cant cannot not go ahead and no longer yes sure any anymore again on in into with for from that this all every need have forbidden off limits required"
    " necessary applies about instead rather than just but which files's changed my mind".split()
)
_STOP_STEM_RE = re.compile(rf"(?:serbest|izin|izn|izinli|ver|yasa[kg]|kural|kisit|sinir|limit|kaldir|unut|rule|restriction|constraint|ban|lift|cancel|drop|remove|ignore|forget){_SUFFIX}")
_GENERIC_RE = re.compile(rf"(?:dosya|klasor|dal|file|folder|director|branch|kod|code)(?:y|ies|{_SUFFIX})")


@lru_cache(maxsize=4096)
def _plain(text: str) -> str:
    """Lower case, no Turkish letters, no suffix after an apostrophe ("src'ye" → "src"), English "n't" kept."""
    text = re.sub(r"(?<=n)['’]t\b", "t", text)
    return " ".join(normalize_turkish(re.sub(r"['’]\w+", "", text)).split())


@lru_cache(maxsize=4096)
def _same(a: str, b: str) -> bool:
    """Two forms of one word: the same start (3+ letters) and only known suffixes after it."""
    a, b = a.replace("g", "k"), b.replace("g", "k")
    if a == b:
        return True
    size = 0
    while size < min(len(a), len(b)) and a[size] == b[size]:
        size += 1
    if size == 2 or (size > 2 and a[2:3] in "am"):
        if _SHORT_VERB_RE.fullmatch(a[2:]) and _SHORT_VERB_RE.fullmatch(b[2:]):
            return True
    return any(_SUFFIX_RE.fullmatch(a[cut:]) and _SUFFIX_RE.fullmatch(b[cut:]) for cut in range(size, 2, -1))


@lru_cache(maxsize=4096)
def _topic(plain: str) -> tuple[str, ...]:
    """The words that say what a sentence is about, in order: no numbers, filler or permission words."""
    words = [w.strip("./-_") for w in re.findall(r"[a-z0-9_./-]+", plain)]
    return tuple(
        dict.fromkeys(
            w for w in words
            if len(w) > 1 and not w.isdigit() and w not in _STOP and not _LIGHT_VERB_RE.fullmatch(w) and not _STOP_STEM_RE.fullmatch(w)
        )
    )


@lru_cache(maxsize=4096)
def _starts(plain: str) -> frozenset[str]:
    return frozenset(word[:2].replace("g", "k") for word in _topic(plain) if not _GENERIC_RE.fullmatch(word))


@lru_cache(maxsize=4096)
def _named_numbers(plain: str) -> frozenset[str]:
    return frozenset() if _AMOUNT_RE.search(plain) else frozenset(re.findall(r"(?<![\w.])\d+(?!\w|\.\d)", plain))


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
    if not any(_same(a, b) for a in c for b in r):
        return "none"
    missing = [a for a in c if not any(_same(a, b) for b in r)]
    extra = [b for b in r if not any(_same(a, b) for a in c)]
    named_missing = [a for a in missing if not _GENERIC_RE.fullmatch(a)]
    named_extra = [b for b in extra if not _GENERIC_RE.fullmatch(b)]
    if not named_missing and not named_extra:
        return "full" if len(r) > 1 or not missing else "unsure"
    if not named_missing:
        return "narrower"
    if not named_extra:
        return "unsure"
    # Other words on both sides: the same object with another verb may matter, another object does not.
    verb = 0 if _ENGLISH_RE.search(limit) else -1
    later_verb = 0 if _ENGLISH_RE.search(later) else -1
    things = [a for a in c if a != c[verb] and not _GENERIC_RE.fullmatch(a)]
    later_things = [b for b in r if b != r[later_verb] and not _GENERIC_RE.fullmatch(b)]
    same = things and len(things) == len(later_things) and all(any(_same(a, b) for b in later_things) for a in things)
    return "unsure" if same else "none"


def _permits(plain: str) -> bool:
    return bool((_PERMITS_RE.search(plain) or _CANCELS_RULE_RE.search(plain)) and not _NOT_PERMIT_RE.search(plain))


@lru_cache(maxsize=8192)
def is_limit(sentence: str) -> bool:
    return bool(constraint_sentences(sentence)) or (len(sentence) <= MAX_CHARS and bool(_FORBIDS_MORE_RE.search(_plain(sentence))))


class _Tracker:
    def __init__(self, old: list[dict[str, Any]], unclear: list[dict[str, str]]) -> None:
        self.limits = [dict(rec) for rec in old]
        self.unclear = list(unclear)
        self.dropped = 0

    def _open(self) -> list[dict[str, Any]]:
        return [rec for rec in self.limits if rec["state"] not in _ENDED]

    @staticmethod
    def _mark(rec: dict[str, Any], state: str, by: str, at: str) -> None:
        rec.update(state=state, by=by[:LIMIT_CHARS], by_at=at)

    def _vague(self, sentence: str, at: str) -> None:
        entry = {"text": sentence[:LIMIT_CHARS], "at": at}
        if self._open() and entry not in self.unclear:
            self.unclear = [*self.unclear, entry][-MAX_UNCLEAR:]

    def add(self, sentence: str, at: str) -> None:
        text, plain = sentence[:LIMIT_CHARS], _plain(sentence)
        starts, broad = _starts(plain), bool(_INSTEAD_RE.search(plain) or _EXCLUSIVE_RE.search(plain))
        kept = []
        for rec in self.limits:
            if rec["text"] == text:
                continue  # said again: it holds again, as the newest
            older = _plain(rec["text"])
            if rec["state"] not in _ENDED and (broad or _starts(older) == starts):
                same = _compare(older, plain) == "full" and _compare(plain, older) == "full"
                numbers = re.findall(r"\d+", older) == re.findall(r"\d+", plain)
                if same and numbers and bool(_BANS_RE.search(older)) == bool(_BANS_RE.search(plain)):
                    continue  # the same limit in other words
                if same or (_INSTEAD_RE.search(plain) and _compare(older, plain) in ("full", "narrower")):
                    self._mark(rec, REPLACED, sentence, at)
                elif _EXCLUSIVE_RE.search(older) and _EXCLUSIVE_RE.search(plain):
                    a, b = _topic(older), _topic(plain)
                    if a and b and _same(a[0 if _ENGLISH_RE.search(older) else -1], b[0 if _ENGLISH_RE.search(plain) else -1]):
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

    def permit(self, clause: str, sentence: str, at: str) -> None:
        """*clause* carries the permission, *sentence* its conditions."""
        plain, whole = _plain(clause), _plain(sentence)
        conditional = bool(_CONDITION_RE.search(whole))
        cancels = bool(_CANCELS_RULE_RE.search(plain))
        if cancels and _ALL_RE.search(plain) and not _topic(plain):
            for rec in self._open():
                self._mark(rec, PARTIAL if conditional else LIFTED, sentence, at)
            return
        if not _topic(plain):
            if cancels or len(whole.split()) <= 4:
                self._vague(sentence, at)
            return
        found = [(rec, _compare(_plain(rec["text"]), plain)) for rec in self._open()]
        found = [(rec, how) for rec, how in found if how != "none"]
        if cancels and len(found) == 1 and found[0][1] == "unsure" and len(_topic(plain)) < len(_topic(_plain(found[0][0]["text"]))):
            found = [(found[0][0], "full")]  # "lift the push rule" names the one rule about pushing
        for rec, how in found:
            state = {"full": PARTIAL if conditional else LIFTED, "narrower": PARTIAL, "unsure": CONFLICT}[how]
            self._mark(rec, state, sentence, at)

    def answer(self, sentence: str, at: str, asked: str | None) -> None:
        """A bare yes: it may answer the agent's own question about a limit, but it never lifts one by itself."""
        if asked is None:
            self._vague(sentence, at)
            return
        questions = [_plain(q) for q in sentences(asked) if q.rstrip().endswith("?")]
        for rec in self._open():
            if any(_compare(_plain(rec["text"]), q) != "none" for q in questions[-2:]):
                self._mark(rec, CONFLICT, sentence, at)

    def order(self, sentence: str, at: str) -> None:
        """A plain order for the very thing a limit forbids."""
        plain = _plain(sentence)
        if len(sentence) > MAX_CHARS or _PAST_RE.search(plain) or _BANS_RE.search(plain) or re.search(rf"\b{_RULE}", plain):
            return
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
        at, parts = str(message.get("at") or ""), sentences(message["text"])
        relevant = [i for i, s in enumerate(parts) if is_limit(s) or _permits(_plain(s))]
        skipped = set(relevant[:-MAX_PER_MESSAGE])
        tracker.dropped += sum(is_limit(parts[i]) for i in skipped)
        for number, sentence in enumerate(parts):
            if number in skipped:
                continue
            plain = _plain(sentence).strip(" .!")
            if sentence.rstrip().endswith("?"):
                continue
            if _VAGUE_CANCEL_RE.fullmatch(plain):
                tracker._vague(sentence, at)
            elif len(parts) == 1 and len(plain.split()) <= 3 and _YES_RE.fullmatch(plain):
                tracker.answer(sentence, at, message.get("asked"))
            else:
                clauses = [c.strip() for c in re.split(r"[,;]\s+|\b(?:ama|fakat|ancak|but|however)\b", sentence) if c.strip()]
                permits = [c for c in clauses if _permits(_plain(c))]
                if not permits:
                    if is_limit(sentence):
                        tracker.add(sentence, at)
                    else:
                        tracker.order(sentence, at)
                    continue
                for clause in clauses:
                    if clause in permits:
                        tracker.permit(clause if len(_topic(_plain(clause))) > 1 or len(clauses) == 1 else sentence, sentence, at)
                        if _ONLY_RE.search(_plain(clause)) and is_limit(clause):
                            tracker.add(clause, at)
                    elif is_limit(clause):
                        tracker.add(clause, at)
    tracker.trim()
    return tracker.limits, tracker.unclear if tracker._open() else [], tracker.dropped
