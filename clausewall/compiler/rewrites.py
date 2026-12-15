"""How ops teams actually write a rule, rewritten into the grammar's own words before a shape is
matched. Every rewrite here says the same thing in other words; none of them widens a rule.

The rewrites run on the normalized clause (``Lexicon.norm``: lowercase words and commas,
determiners dropped, lemmas applied), after one raw-text step (``rewrite_raw``). Each one is
exact, so the shape that then reads the sentence still has to consume every word, and anything
it does not understand is still refused. The everyday forms (the passive, "can", "throughout the
freeze", "must get approval before", "must pass the safety checks before") are in ``everyday``,
and further ways to state a ban ("keep agents from", "neither ... nor", "off limits", "only with
approval") in ``stated_bans``. Words that stand for a word of the grammar are in ``synonyms``;
what an action needs, said from any side ("an agent needs an elevation ... to", "two engineers
must approve ... before"), in ``requirements``; bans said as an order ("reject any request to",
"hold all deploys") in ``orders``:

- spellings: "can't", "mustn't", "aren't", "isn't", "doesn't" (also without the apostrophe:
  "mustnt", "dont", ...); "nobody"; "DB"/"DBs", "env"/"envs",
  "configs"; "sign-off" for "approval"; "30m", "30 mins", "1h", "2 hrs", "half an hour", "the last
  hour", "the past 30 minutes";
- "should not", "should never" and "no agent should" forbid as "must not" and "no agent may" do
  ("should" alone is advice, and is asked about); "sign-off by", "signing off by" and "signed off
  by" engineers are an approval from them (on the raw text);
- an approval by "an engineer" is an approval by one engineer (on the raw text, where "an" and
  the plural are still apart: "from engineers" is never read as one);
- nouns for actions: "service restarts", "production DB drops", "production deploys",
  "DB writes" are "restart a service", "drop a production database", "deploy on production",
  "write to the database"; "write to the production database" is "write to the database on
  production"; "the deletion of a production database" is "delete a production database";
- word order: "under no circumstances may an agent ...", "no agent is allowed to ...",
  "it is forbidden for agents to ...", "never let agents ...", "X is not allowed on
  production", "during the freeze no agent may ..." without the comma, "while a change freeze is
  in effect" (also leading the sentence), "when the freeze is on" (a calendar the vocabulary
  names);
- a phrase written before the rule: "In production, no agent may ..." (the location goes before
  the rule's condition), "Unless two engineers approve ..., no agent may ..." (the condition goes
  after the rule); "until (before) two engineers approve" is "unless two engineers approve";
- "Neither agents nor engineers may ...", "No agent or engineer may ..." and "No one, including
  engineers, may ..." are "No one may ..." when the two are every principal (any other pair is
  refused in ``misshapen``); "at no time may", "in no case may" are "no ... may";
- the passive approval "<action> must be approved by <approvers> ..." is "<action> requires
  approval from <approvers> ..." (on the raw text, before "must be" is asked about); the passive
  elevation "<object> may be <verb>ed by <who> only with an elevation ..." is "<who> may <verb>
  <object> only with an elevation ...";
- emphasis on a prohibition: "..., ever", "at any time", "under any circumstances", "may ever"
  and "must not ever" (", ever" next to a condition is not touched, so it is asked about);
- punctuation: a comma before "unless", "without", "only if" or "only with";
- the permission forms of a condition are never rewritten: "<who> may only <action> if ...",
  "<who> may <action> only if <condition>" and "<who> may only <action> with an elevation ..."
  may limit the action or the places too, so ``patterns`` refuses them;
- the obligation form of an approval: "approval ... is required to <action>".

One rewrite fills a slot the words leave open: "No deploys to production" names no one, so it is
read as "No one may deploy to production" and ``principal`` is recorded in ``assumed``, so the
signed read-back says so.
"""

import re
from collections.abc import Callable, Iterable, Mapping
from typing import NamedTuple

from clausewall.compiler.everyday import (
    Obligations,
    calendar_words,
    everyday_raw,
    from_tier,
    passive,
    plain_words,
    present_tense,
    safety_checks,
)
from clausewall.compiler.lexicon import REWRITTEN_WORDS, Lexicon
from clausewall.compiler.orders import Orders
from clausewall.compiler.requirements import Requirements
from clausewall.compiler.stated_bans import StatedBans
from clausewall.compiler.synonyms import Synonyms

# ---- the raw text ----

# "Production deploys must be approved by two engineers ...": the approval shape, said passively
# (before the vague words are looked for, so "must be" is not asked about as an obligation)
_MUST_BE_APPROVED = re.compile(
    r"\b(?:must|shall|has to|have to|needs? to) be approved by\b", re.IGNORECASE
)
# "should not" forbids as "must not" does; "no agent should" as "no agent may". "Should" alone
# is advice, and stays to be asked about
_SHOULD_NOT = (
    (re.compile(r"\bshould\s+(not|never)\b", re.IGNORECASE), r"must \1"),
    (
        re.compile(
            r"\b(no(?:\s+one|body)?(?:\s+[\w-]+){0,3}?|under no circumstances?"
            r"|at no time|in no case)"
            r"\s+should\b(?!\s+(?:not|never)\b)",
            re.IGNORECASE,
        ),
        r"\1 may",
    ),
)
# "requires sign-off by two engineers", "needs signing off by ...": an approval from them
_APPROVERS_FOLLOW = r"(?=\s+(?:at least\s+)?(?:an?|one|two|three|four|five|\d+|engineers?)\b)"
_SIGN_OFF = re.compile(
    rf"\b(?:sign[- ]?off|signing[- ]off)\s+(?:by|from){_APPROVERS_FOLLOW}", re.IGNORECASE
)
_SIGNED_OFF = re.compile(rf"\bsigned[- ]off\s+by{_APPROVERS_FOLLOW}", re.IGNORECASE)
_ONE_APPROVER = re.compile(r"\b(from|unless|if|by)\s+an?\s+(engineer)\b", re.IGNORECASE)

# "once an engineer has approved it", "an engineer must have approved it": one engineer
_ONE_APPROVES = re.compile(
    r"\ban?\s+engineer(?=\s+(?:(?:must|has\s+to|needs\s+to)\s+)?(?:has\s+|have\s+)?(?:first\s+)?"
    r"(?:approved?|approves)\b)",
    re.IGNORECASE,
)
# "two engineers signed off (on it)": they approved it
_ENGINEERS_SIGNED = re.compile(
    r"\b(?P<who>engineers?(?:\s+(?:have|has))?)\s+signed[- ]off"
    r"(?:\s+on\s+(?:it|them))?\b(?!\s+on\b)",
    re.IGNORECASE,
)

# "within the last minutes": how many is not said, and the plural is gone once normalized
_SOME_TIME = re.compile(
    r"\b(last|past|previous|preceding|within)\s+(?=(?:seconds|minutes|hours)\b)", re.IGNORECASE
)


def rewrite_raw(raw: str) -> str:
    """'approval from an engineer' as 'approval from one engineer' (the article is dropped on
    normalization, after which it could not be told apart from 'from engineers'); "shouldn't"
    as "should not", so the advice word is found and asked about."""
    raw = re.sub(r"\b(should|would|could)n[\u2019']t\b", r"\1 not", raw, flags=re.IGNORECASE)
    for pattern, plain in _SHOULD_NOT:
        raw = pattern.sub(plain, raw)
    raw = _SIGN_OFF.sub(r"approval from", _SIGNED_OFF.sub("approved by", raw))
    raw = _MUST_BE_APPROVED.sub("requires approval from", everyday_raw(raw))
    raw = _SOME_TIME.sub(r"\1 few ", raw)
    raw = _ONE_APPROVER.sub(r"\1 one \2", raw)
    return _ONE_APPROVES.sub("one engineer", _ENGINEERS_SIGNED.sub(r"\g<who> approved", raw))


# ---- word for word ----

_CONTRACTIONS = (  # (pattern, replacement) on whole words
    (r"(it|there) s", r"\1 is"),
    (r"can t", "cannot"),
    (r"mustn t", "must not"),
    (r"shan t", "shall not"),
    (r"aren t", "are not"),
    (r"isn t", "is not"),
    (r"doesn t", "does not"),
    # the same contractions written without the apostrophe; each is unambiguous
    (r"mustnt", "must not"),
    (r"shant", "shall not"),
    (r"arent", "are not"),
    (r"isnt", "is not"),
    (r"doesnt", "does not"),
    (r"dont", "do not"),
)
_PHRASES = (
    (r"(\d+) ?(?:m|min)", r"\1 minute"),
    (r"(\d+)(?:h|hr)", r"\1 hour"),
    (r"(\d+)(?:s|sec)", r"\1 second"),
    (r"half (?:an )?hour", "30 minute"),
    (r"(within|in|over) past", r"\1 last"),
    (r"(within last|in last|within|less than|no older than) (hour|minute|second)", r"\1 1 \2"),
)


def _words(text: str, synonyms: Synonyms) -> str:
    text = " ".join(REWRITTEN_WORDS.get(w, w) for w in text.split())
    for pattern, replacement in _CONTRACTIONS:
        text = re.sub(rf"(?<![\w-]){pattern}(?![\w-])", replacement, text)
    text = synonyms(text)
    for pattern, replacement in _PHRASES:
        text = re.sub(rf"(?<![\w-]){pattern}(?![\w-])", replacement, text)
    return text


# ---- nouns for actions ----


def _alt(words: Iterable[str]) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


class _Nouns:
    """'service restart' -> 'restart service', 'production database drop' -> 'drop production
    database', 'production deploy' -> 'deploy on production', 'database write' -> 'write to
    database'."""

    def __init__(self, lex: Lexicon) -> None:
        verbs = lex.verbs - {"perform", "make", "report", "read"}
        tiers = _alt(lex.tables["tiers"])
        self.objects = lex.objects
        self.compound = re.compile(
            rf"(?<!\bon )(?<!\bto )(?<!\bin )(?<!\bagainst )\b(?P<tier>(?:{tiers}) )?"
            rf"(?P<obj>{_alt(lex.objects)}) (?P<verb>{_alt(verbs)})(?= |$)(?! action\b)"
        )
        self.tier_verb = re.compile(
            rf"(?<!\bon )(?<!\bto )(?<!\bin )(?<!\bagainst )\b(?P<tier>{tiers}) "
            rf"(?P<verb>{_alt(verbs)})(?P<action> action)?(?= |$)"
        )
        # "write to the production database": the tier stands between "to" and its object
        self.write_to = re.compile(rf"\bwrite to (?P<tier>{tiers}) database(?= |$)")
        # "the deletion of a production database": the verb and its object, as a noun phrase
        self.of_object = re.compile(
            rf"\b(?P<verb>{_alt(verbs)}) of (?P<obj>(?:(?:{tiers}) )?(?:{_alt(lex.objects)}))"
            r"(?= |$)"
        )

    def __call__(self, text: str) -> str:
        text = self.of_object.sub(r"\g<verb> \g<obj>", text)
        text = self.compound.sub(self._compound, text)
        text = self.write_to.sub(r"write to database on \g<tier>", text)
        return self.tier_verb.sub(self._tier_verb, text)

    @staticmethod
    def _compound(match: re.Match[str]) -> str:
        tier, obj, verb = match["tier"] or "", match["obj"], match["verb"]
        if verb == "write" and obj == "database":
            return f"write to database{f' on {tier.strip()}' if tier else ''}"
        return f"{verb} {tier}{obj}"

    def _tier_verb(self, match: re.Match[str]) -> str:
        rest = match.string[match.end() :].split()
        if rest and rest[0] in self.objects:
            return match.group()  # "production write database": not a noun phrase
        return f"{match['verb']}{match['action'] or ''} on {match['tier']}"


# ---- word order ----

_MODAL = r"(?:may|must|shall)"  # "can" and "cannot" are "may" and "may not" by now
_BARE_NO = re.compile(r"(?:^|(?<=, ))no (?!one\b)")
_PROHIBITED = r"(?:forbidden|prohibited|not allowed|not permitted)"
_FORBIDDEN_AT = (
    rf"(?P<act>.+?) (?P<pred>(?:is|are) {_PROHIBITED}) (?P<loc>(?:on|in|to|against) "
    r"(?:(?:any|every|all) )?(?:{tiers}|environment)\b.*?)(?P<rest>(?: during .+?)?(?: for .+?)?)"
)
_FORBIDDEN_DURING = re.compile(
    rf"(?P<act>.+?) (?P<during>during .+?) (?P<pred>(?:is|are) {_PROHIBITED}(?: for .+)?)$"
)
_EMPHASIS = (r" , ever$", r" ever$", r" at any time$", r"(?: ,)? under any circumstances(?: ,)?")
_MARKERS = re.compile(r"\b(?:unless|without|only|during|require|need|approval|elevation)\b")
_NEGATED = re.compile(r"^no |\b(?:not|never)\b")


def _principal(words: list[str], principals: Mapping[str, str]) -> tuple[str, str] | None:
    """'agent drop database' as ('agent', 'drop database'), the longest principal first."""
    for size in (3, 2, 1):
        if len(words) > size and " ".join(words[:size]) in principals:
            rest = words[size:]
            return " ".join(words[:size]), " ".join(rest[1:] if rest[0] == "to" else rest)
    return None


_LET = re.compile(r"(?:never|do not|don t) (?:let|allow|permit) (?P<rest>.+)")
_NO_ALLOWED = re.compile(r"no (?P<who>.+?) (?:is|are) (?:allowed|permitted) to (?P<act>.+)")
_FORBIDDEN_FOR = re.compile(rf"it is {_PROHIBITED} for (?P<who>.+?) to (?P<act>.+)")
_UNDER_NO = re.compile(
    rf"(?:under no circumstances?|at no time|in no case|on no account) {_MODAL} (?P<rest>.+)"
)
# "Services in production may be restarted by agents only with an elevation ...": the elevation
# permission, said passively; it names who is restricted, so it is read actively
_PASSIVE_ONLY_WITH = re.compile(
    r"(?P<obj>.+?) may be (?P<verb>\S+)(?P<pre>.*?) by (?P<who>.+?) (?P<cond>only with .+)"
)
_REQUIRED_TO = re.compile(
    r"approvals? (?P<tail>.+?) (?:is|are) (?:required|needed) (?:to|for|before) (?P<act>.+)"
)


def _order(text: str, principals: Mapping[str, str], tiers: str) -> str:
    for pattern in (_UNDER_NO, _LET):
        if (m := pattern.fullmatch(text)) and (split := _principal(m["rest"].split(), principals)):
            return f"no {split[0]} may {split[1]}"
    if m := _NO_ALLOWED.fullmatch(text):
        return f"no {m['who']} may {m['act']}"
    if (m := _FORBIDDEN_FOR.fullmatch(text)) and m["who"] in principals:
        return f"no {m['who']} may {m['act']}"
    m = _PASSIVE_ONLY_WITH.fullmatch(text)
    if m and m["who"] in principals and m["obj"] not in principals:
        return f"{m['who']} may {m['verb']} {m['obj']}{m['pre']} {m['cond']}"
    if m := _FORBIDDEN_DURING.fullmatch(text):
        return f"{m['act']} {m['pred']} {m['during']}"
    if m := re.fullmatch(_FORBIDDEN_AT.format(tiers=tiers), text):
        return f"{m['act']} {m['loc']} {m['pred']}{m['rest']}"
    return text


def _conditions(text: str, obligations: Obligations) -> str:
    """The obligation forms of a condition, as 'no <who> may ... unless|without'."""
    if m := _REQUIRED_TO.fullmatch(text):
        return f"{m['act']} require approval {m['tail']}"
    return safety_checks(obligations(text))


def _window(text: str, calendars: Mapping[str, str]) -> str:
    """'during <calendar> no ...' (no comma), and 'while <calendar> is in effect' of a calendar
    the vocabulary does not name (it is asked about as one; the named ones: ``calendar_words``)."""
    text = re.sub(
        r"(?P<lead>^|(?<= ))(?:while|when) (?P<cal>.+?) is "
        r"(?:in effect|active|in place|on|underway)(?= |$)",
        r"during \g<cal>",
        text,
    )
    for name in sorted(calendars, key=len, reverse=True):
        head = f"during {name} "
        if text.startswith(head) and not text[len(head) :].startswith(","):
            return f"during {name} , {text[len(head) :]}"
    return text


# "no agent may ever ...", "agents must not ever ...": "ever" inside the negated modal is the
# same emphasis as "may never"; a trailing ", ever" next to a condition is not touched (_emphasis)
_EVER = re.compile(r"^(?P<head>no .+? (?:may|shall)|.+? (?:may|must|shall) not) ever ")


def _emphasis(text: str) -> str:
    """', ever' and 'under any circumstances' on a bare prohibition say nothing more."""
    text = _EVER.sub(r"\g<head> ", text)
    if _MARKERS.search(text) or not _NEGATED.search(text):
        return text
    for pattern in _EMPHASIS:
        text = re.sub(pattern, "", text)
    return " ".join(text.split())


class _Rewrites(NamedTuple):
    nouns: _Nouns
    synonyms: Synonyms
    requirements: Requirements
    obligations: Obligations
    bans: StatedBans
    orders: Orders


_CACHE: dict[int, tuple[Lexicon, _Rewrites]] = {}
_CACHE_SIZE = 8  # a few policy sets per process; a lexicon is never edited once loaded


def _compiled(lex: Lexicon) -> _Rewrites:
    """The patterns of a lexicon, compiled once per object, not once per clause. Keyed by
    identity (a lexicon holds mappings, so it has no hash); the entry keeps the lexicon
    alive, so its id is not reused while cached."""
    hit = _CACHE.get(id(lex))
    if hit is not None and hit[0] is lex:
        return hit[1]
    if len(_CACHE) >= _CACHE_SIZE:
        _CACHE.pop(next(iter(_CACHE)))
    compiled = _Rewrites(
        _Nouns(lex),
        Synonyms(lex),
        Requirements(lex),
        Obligations(lex),
        StatedBans(lex),
        Orders(lex),
    )
    _CACHE[id(lex)] = (lex, compiled)
    return compiled


# ---- a phrase written before the rule ----

_RULE_START = re.compile(rf"^(?:no |.+? (?:{_MODAL}|is|are|require|need) )")
# "in production, no agent may ...": a location or a condition that leads the sentence
_FRONTED = re.compile(
    r"(?P<lead>(?:on|in|to|against|for) (?:{tiers})(?:(?: or| and) (?:{tiers}))*"
    r"(?: environment| tier)?"
    r"|(?:unless|without|outside of|outside|after|before|until|if|when|whenever|once) .+?)"
    r" , (?P<core>.+)"
)
# where a location goes in the rule: before its condition, if it has one
_CONDITION_AT = re.compile(
    rf" (?:unless|without|only with|only if|during|require|need|(?:is|are) {_PROHIBITED})(?= |$)"
)


def _fronted(text: str, tiers: str, plain: Callable[[str], str]) -> str:
    """'In production, no agent may X' as 'no agent may X in production'; 'Unless two engineers
    approve, no agent may X' as 'no agent may X unless two engineers approve'. The same words in
    the order the shapes read: a location goes before the rule's condition, a condition after the
    rule (where it is read, or asked about, as any other condition). ``plain``: the rule after
    the phrase, with its own everyday forms put plainly."""
    match = re.fullmatch(_FRONTED.pattern.format(tiers=tiers), text)
    core = plain(match["core"]) if match else ""
    if match is None or not _RULE_START.match(core):
        return text
    lead = re.sub(r"^for ", "on ", match["lead"])
    if lead.split()[0] in ("on", "in", "to", "against"):
        at = _CONDITION_AT.search(core)
        cut = at.start() if at else len(core)
        return f"{core[:cut]} {lead}{core[cut:]}"
    return f"{core} {lead}"


# "neither agents nor engineers may X": no one of either; when the two cover every principal
# the gateway knows, that is anyone (each other pair is refused in ``misshapen``)
_NEITHER = re.compile(rf"neither (?P<a>.+?) nor (?P<b>.+?) (?P<modal>{_MODAL}) (?P<act>.+)")


# "no agent or engineer may X", "no agents and no engineers may X": the same as "neither";
# "no agent and engineer may X" can also mean the two together, so it is asked (``misshapen``)
_NO_PAIR = re.compile(
    rf"no (?P<a>.+?) (?:(?:or|nor) (?:no )?|and no )(?P<b>.+?) (?P<modal>{_MODAL}) (?P<act>.+)"
)
# "no one , including engineer , may X": "including" only stresses who "no one" already covers
_INCLUDING = re.compile(rf"no one , including (?P<who>.+?) , (?P<modal>{_MODAL}) (?P<act>.+)")


def _neither(text: str, principals: Mapping[str, str]) -> str:
    if (including := _INCLUDING.fullmatch(text)) and including["who"] in principals:
        return f"no one {including['modal']} {including['act']}"
    match = _NEITHER.fullmatch(text) or _NO_PAIR.fullmatch(text)
    if match is None:
        return text
    who = {principals.get(match["a"]), principals.get(match["b"])}
    if who == {"agent", "engineer"}:
        return f"no one {match['modal']} {match['act']}"
    if len(who) == 1 and None not in who:
        return f"no {match['a']} {match['modal']} {match['act']}"
    return text


# "until (before) two engineers approve": the approval that lifts the rule, as "unless" says it
_UNTIL_APPROVED = re.compile(
    r" (?:until|before) (?=(?:\S+ ){1,3}?(?:approve|approves|(?:have |has )?approved)\b)"
)


# "..., unless ...": a comma before the condition is punctuation, not a word of the action
_CONDITION_COMMA = re.compile(r" , (?=(?:unless|without|only if|only with) )")


def _bare_no(text: str, verbs: str) -> str | None:
    """'No deploys to production' as 'no one may deploy ...'; ``None`` if it is no such form."""
    if re.search(rf"\b{_MODAL}\b|\b(?:is|are) {_PROHIBITED}\b", text):
        return None
    for match in _BARE_NO.finditer(text):
        if re.match(rf"(?:{verbs})\b", text[match.end() :]):
            return f"{text[: match.end()]}one may {text[match.end() :]}"
    return None


def _rule_words(text: str, lex: Lexicon, said: _Rewrites, window: bool) -> tuple[str, list[str]]:
    """The rule itself (no calendar before it) in the order the shapes read, and what it names
    no one for: "No deploys to production" and "Databases must not be dropped" bind anyone; "only
    engineers may", in a window, binds agents."""
    principals = lex.tables["principals"]
    tiers, verbs = _alt(lex.tables["tiers"]), _alt(lex.verbs)
    text, filled = said.orders(text, window)
    text, worked_out = said.bans(text, window)
    text = _fronted(text, tiers, lambda core: said.bans(said.orders(core, False)[0], False)[0])
    text, more = said.requirements(text)
    filled = [*filled, *more, *(["principal"] if worked_out else [])]
    text = _UNTIL_APPROVED.sub(" unless ", _neither(text, principals))
    text = present_tense(text, verbs)
    if (active := passive(text, lex)) is not None:
        return safety_checks(active[0]), [*filled, *(["principal"] if active[1] else [])]
    text = _conditions(_order(text, principals, tiers), said.obligations)
    if (bare := _bare_no(text, verbs)) is not None:
        return bare, [*filled, "principal"]
    return text, filled


def rewrite(text: str, lex: Lexicon) -> tuple[str, list[str]]:
    """The normalized clause in the grammar's own words, and the slots a rewrite filled in."""
    said = _compiled(lex)
    calendars = lex.tables["calendars"]
    text = _CONDITION_COMMA.sub(" ", said.nouns(plain_words(_words(text, said.synonyms))))
    text = _emphasis(_window(calendar_words(text, calendars, said.synonyms.active), calendars))
    text = from_tier(text, lex)
    lead = re.match(rf"during (?:{_alt(calendars)}) , ", text) if calendars else None
    start = lead.group() if lead else ""
    window = bool(calendars) and re.search(rf"(?:^| )during (?:{_alt(calendars)})(?= |$)", text)
    rule, assumed = _rule_words(text[len(start) :], lex, said, bool(window))
    return f"{start}{rule}", assumed
