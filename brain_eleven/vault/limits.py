"""Which of the user's limits still hold: a limit said earlier can be lifted, narrowed or replaced by a later message.

Pure wording rules over one session's own messages, oldest first; nothing is stored here. When a rule cannot tell what
a later sentence is about, the limit stays and is marked. A wrong "unknown" costs a question, a wrong "lifted" frees
the agent to do what was forbidden: only a permission for exactly the same thing, without a negation, condition or
pointing word, lifts a limit.
"""

from __future__ import annotations

from functools import lru_cache
import re
from typing import Any

from .corrections import MAX_CHARS, constraint_sentences, sentences
from .search_text import normalize_turkish

ACTIVE, PARTIAL, CONFLICT, REPLACED, LIFTED = "active", "partial", "conflict", "replaced", "lifted"
_ENDED = (REPLACED, LIFTED)
MAX_LIMITS = 40
MAX_ENDED = 20
MAX_UNCLEAR = 3
MAX_PER_MESSAGE = 12  # more in one message is a paste; its last ones count, so it cannot push out what was typed
LIMIT_CHARS = 240

# Normalized text: ı→i, ö→o, ü→u, ş→s, ç→c, ğ→g.
_NEGATED_CAN = (
    r"(?:can|may) (?:no longer|never|not)|no longer (?:allowed|permitted|ok|okay|fine)|never (?:allowed|permitted|ok|okay|fine)"
    r"|(?:serbest|izinli)\w* degil"
)
_PERMITS_RE = re.compile(
    r"\b(?!ol[ae]bil)[a-z]*[ae]bilirs[iu]n(?:[iu]z)?\b|\b(?!ol[ae]bil)[a-z]{2,}[iu]l[ae]bilir\b|\bserbest\w*"
    r"|\bizin (?:ver|var)(?!m[ei])\w*|\bizinli\w*|\bsorun (?:degil|yok|olmaz)\b|\bsakinca(?:si)? (?:yok|kalmadi)\b"
    r"|\byou (?:can|may)\b|\b(?:is|are|it|its|now) (?:ok|okay|fine|allowed|permitted)\b|\bfeel free\b|\ballowed to\b"
    r"|\bno longer (?:forbidden|off limits|applies)\b"
)
# "No need to" ends a duty ("ask me first"), never a ban: "no need to touch the tests" is no permission to touch them.
_NO_NEED_RE = re.compile(
    r"\b(?:gerek|luzum) (?:yok|kalmadi)\b|\bgerekmiyor\b|\bno longer (?:needed|required|necessary|need|have)\b"
    r"|\b(?:no need|dont (?:need|have)|do not (?:need|have)) to\b"
)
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
_ALL_RE = re.compile(r"\b(?:tum|butun|hepsi\w*|her|all|every)\b")
# Read after the permissions that contain a negation themselves are taken out.
_NEGATIVE_PERMIT_RE = re.compile(r"\bno longer (?:forbidden|off limits|applies)\b|\bsorun degil\b|\b(?:artik )?gecerli degil\b")
_NEGATION_RE = re.compile(
    r"\b(?:no longer|never|not|dont|didnt|doesnt|cannot|cant|isnt|arent|wont|mustnt|shouldnt|degil\w*|demedim|sanma\w*|dusunme\w*|hayir|no)\b"
    r"|\bkaldirm\w*|\biptal etm\w*|\bunutm\w*|\bizin (?:ver|var)m\w*"
)
_FORBIDS_MORE_RE = re.compile(rf"\b[a-z]+[ae]m[ae]zs[iu]n(?:[iu]z)?\b|\b(?:{_NEGATED_CAN})\b|\byou (?:cannot|cant|are not allowed)\b")
_BANS_RE = re.compile(
    rf"\b(?:{_NEGATED_CAN})\b|\b[a-z]+m[ae]\b|\b[a-z]+m[ae]y[iu]n\b|[ae]m[ae]zs[iu]n|\b(?:yasak|never|dont|do not|cant|cannot|not allowed)\b"
)
# A condition, exception, end or pointing word ("this file") narrows the limit; it does not lift it.
_CONDITION_RE = re.compile(
    r"\b(?!sakinca)(?:eger|if|unless|until|when|once (?:the|you|it|all|i|we|tests?)|after|only|except|just|sadece|yalniz\w*|haric|disinda|simdilik"
    r"|bu|su|o|this|that|these|those|kalsin|bir (?:kez|kere|defa)\w*|bugun\w*|gecici\w*|temporarily|for now|today|but"
    r"|[a-z]+(?:rs[ae]|ss[ae]|ms[ae]|ds[ae]|s[ae]m|s[ae]k|d[iu]kt[ae]n sonra|t[iu]kt[ae]n sonra|[iu]nc[ae]|[ae]n[ae] kadar))\b"
)
_ONLY_RE = re.compile(r"\b(?:sadece|yalniz|yalnizca|only|haric|disinda|except|en (?:fazla|cok)|at most|asla|never|sakin|must)\b")
# A number is an amount only next to such a word; otherwise it names a thing ("step 3").
_AMOUNT_RE = re.compile(r"\b(?:en (?:fazla|cok|az)|fazla\w*|gecme\w*|at (?:most|least)|max\w*|min|minimum|more than|fewer than|less than|up to)\b")
_LEAST_RE = re.compile(r"\b(?:en az|at least|min|minimum|fewer than|less than)\b")
_EXCLUSIVE_RE = re.compile(r"\b(?:sadece|yalniz|yalnizca|only)\b")
_INSTEAD_RE = re.compile(r"\b(?:yerine|instead|rather than)\b")
_YES_RE = re.compile(r"(?:evet|olur|tabii|onayliyorum|onay|yes|yep|sure|go ahead)\b.*")
_VAGUE_CANCEL_RE = re.compile(
    r"(?:(?:hayir|tamam|bunu|onu|sunu|hepsini|no|ok) )*(?:iptal(?: et\w*)?|vazgec\w*|bosver\w*|gerek kalmadi|cancel(?: (?:it|that|this|all))?"
    r"|never ?mind|forget (?:it|that)|scrap that)"
)
# Takes a permission back.
_TAKEBACK_RE = re.compile(
    r"\bgeri al(?!m)\w*|\b(?:yeniden|tekrar|yine|hala) gecerli\b|\bdedigim \w*\s?gecerli\b|\btake (?:that|it) back\b|\b(?:is|are) back\b"
    r"|\bactually no\b|\bstill (?:applies|holds)\b|\breinstate\w*"
)
_QUESTION_RE = re.compile(r"(?:is|are|can|may|could|should|do|does) (?:i|it|we|you|this|there)\b")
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
    """How *later* covers the topic of *limit* (both plain): ``full``, ``object`` (all but the verb), ``narrower``, ``unsure`` or ``none``."""
    if _starts(limit) and _starts(later) and _starts(limit).isdisjoint(_starts(later)):
        return "none"
    named = (_named_numbers(limit), _named_numbers(later))
    if named[0] and named[1] and not named[0] & named[1]:
        return "none"
    how = _compare_words(limit, later)
    if how in ("full", "object") and named[0] != named[1]:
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
        return "object" if named_missing == [c_verb] and not extra else "unsure"
    # Other words on both sides: the same object with another verb may matter, another object does not.
    things = [a for a in c if a != c_verb and not _GENERIC_RE.fullmatch(a)]
    later_things = [b for b in r if b != r_verb and not _GENERIC_RE.fullmatch(b)]
    same_things = things and len(things) == len(later_things) and all(any(_same(a, b, english) for b in later_things) for a in things)
    return "unsure" if same_things else "none"


def _negated(plain: str) -> bool:
    return bool(_NEGATION_RE.search(_NEGATIVE_PERMIT_RE.sub(" ", _NO_NEED_RE.sub(" ", plain))))


def _permits(plain: str) -> bool:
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

    def bare_ban(self, sentence: str, at: str) -> None:
        """ "Dokunma!" after "dokunabilirsin": one verb, without its object."""
        plain = _plain(sentence).strip(" .!")
        for rec in self.limits:
            topic = _topic(_plain(rec["text"]))
            if rec["state"] in (*_ENDED, PARTIAL) and topic and _same(_verb(topic, _plain(rec["text"])), plain, verbs=True):
                self._mark(rec, CONFLICT, sentence, at)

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
                bans = (bool(_BANS_RE.search(older)), bool(_BANS_RE.search(plain)))
                if same and numbers and bans[0] == bans[1]:
                    continue  # the same limit in other words
                if same and not numbers:
                    if bool(_LEAST_RE.search(older)) == bool(_LEAST_RE.search(plain)):  # at least 1 does not replace at most 3
                        self._mark(rec, REPLACED, sentence, at)
                elif same:
                    self._mark(rec, CONFLICT, sentence, at)
                elif _INSTEAD_RE.search(plain) and not bans[1] and _compare(older, plain) in ("full", "narrower"):
                    self._mark(rec, REPLACED, sentence, at)
                elif _EXCLUSIVE_RE.search(older) and _EXCLUSIVE_RE.search(plain):
                    a, b = _topic(older), _topic(plain)
                    if a and b and _same(_verb(a, older), _verb(b, plain), verbs=True):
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
        """*clause* carries the permission, *sentence* its conditions and exceptions."""
        plain, whole = _plain(clause), _plain(sentence)
        plain = re.sub(rf"\b({_RULE}) (?:about|on|for|against)\b", r"\1", plain)
        conditional = bool(_CONDITION_RE.search(whole)) or _negated(whole)
        cancels = bool(_CANCELS_RULE_RE.search(plain))
        duty = bool(_NO_NEED_RE.search(plain)) and not _PERMITS_RE.search(plain) and not cancels
        if cancels and _ALL_RE.search(plain) and not _topic(plain):
            for rec in self._open():
                self._mark(rec, PARTIAL if conditional else LIFTED, sentence, at)
            return
        if not _topic(plain):
            if cancels or len(whole.split()) <= 4:
                self.vague(sentence, at)
            return
        found = [(rec, _compare(_plain(rec["text"]), plain)) for rec in self._open()]
        found = [(rec, how) for rec, how in found if how != "none"]
        for rec, how in found:
            older = _plain(rec["text"])
            bounded = bool(_EXCLUSIVE_RE.search(older) or _AMOUNT_RE.search(older))
            ban = bool(_BANS_RE.search(older)) and not bounded
            if duty and ban:
                continue
            exact = how == "full" or (how == "object" and cancels and len(found) == 1)
            if exact and (cancels or duty or ban):
                state = PARTIAL if conditional else LIFTED
            else:
                # "Only work in src" is not lifted by "you can work in src".
                if how == "full" and bounded and _EXCLUSIVE_RE.search(older):
                    continue
                state = PARTIAL if how == "narrower" else CONFLICT
            self._mark(rec, state, sentence, at)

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
        at, parts = str(message.get("at") or ""), sentences(message["text"])
        # A quoted permission is somebody else's or an old one; a quoted ban still counts, to be safe.
        quoted = set(sentences("\n".join(line.lstrip("> ") for line in message["text"].splitlines() if line.lstrip().startswith(">"))))
        parts = [part.lstrip("> ") for part in parts]
        relevant = [i for i, s in enumerate(parts) if is_limit(s) or _permits(_plain(s))]
        skipped = set(relevant[:-MAX_PER_MESSAGE])
        tracker.dropped += sum(is_limit(parts[i]) for i in skipped)
        for number, sentence in enumerate(parts):
            if number in skipped or not sentence:
                continue
            plain = _plain(sentence).strip(" .!")
            if sentence.rstrip().endswith("?"):
                continue
            if _VAGUE_CANCEL_RE.fullmatch(plain):
                tracker.take_back(sentence, at, only_recent=True)
                tracker.vague(sentence, at)
            elif _TAKEBACK_RE.search(plain):
                tracker.take_back(sentence, at)
            elif " " not in plain and _BANS_RE.search(plain):
                tracker.bare_ban(sentence, at)
            elif len(parts) == 1 and len(plain.split()) <= 3 and _YES_RE.fullmatch(plain):
                tracker.answer(sentence, at, message.get("asked"))
            else:
                clauses = [c.strip() for c in re.split(r"[,;]\s+|\b(?:ama|fakat|ancak|but|however)\b", sentence) if c.strip()]
                permits = [] if sentence in quoted else [c for c in clauses if _permits(_plain(c))]
                if not permits:
                    if is_limit(sentence):
                        tracker.add(sentence, at)
                    elif sentence not in quoted:
                        tracker.against(sentence, at)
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
