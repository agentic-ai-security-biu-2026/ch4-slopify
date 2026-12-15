"""Everyday ways to write a rule, put into the one form the shapes read. Nothing here widens a rule.

Each step replaces words by words that mean exactly the same, so the shape that then reads the
sentence still consumes every word, and the read-back shows the rule that came out:

- "can", "cannot", "can never" are "may", "may not", "may never"; "are not to" is "may not";
- "barred", "blocked", "banned", "strictly forbidden" are "forbidden"; "never allowed" is "not
  allowed"; "have no permission to" is "are not allowed to"; "it is forbidden to X" is "X is
  forbidden"; "Nobody deploys ..." is "No one may deploy ...";
- "throughout", "for the duration of", "within", "in" a calendar, and "whenever", "as long as",
  "when there is" one, are "during" it. Only a calendar the vocabulary names is read so, and
  never with a word of its own before it ("the first hour of", "no", "every");
- "to either A or B" is "to A or B"; "drop ... from production" is "drop ... on production";
- the clear passive: "Production databases must not be dropped [by agents] [<condition>]" is
  "No one (no agent) may drop production databases [<condition>]". A passive that names no one
  binds anyone, and the read-back lists that as assumed. A passive that grants, negates twice or
  names an unknown principal is not touched;
- an approval from its other sides: "must get two approvals from engineers before <action>",
  "two engineers must approve <action> within ...", "needs an engineer to approve it within ...";
  and "needs an elevation ... to <action>";
- "must pass the safety checks before", "without passing the safety checks" and "until it passed
  the safety checks", said of a configuration, are "unless it passed the safety checks".
"""

import re
from collections.abc import Iterable, Mapping

from clausewall.compiler.lexicon import Lexicon, plural

# ---- the raw text (before articles are dropped and the vague words are looked for) ----

_COUNT_RAW = r"(?:an?|one|two|three|four|five|six|seven|eight|nine|ten|\d+)"
_MOD_RAW = r"(?:at least |a minimum of |no fewer than |any )?"
_APPROVERS_RAW = (
    rf"{_MOD_RAW}{_COUNT_RAW}\s+(?:(?:different|distinct|separate|other)\s+)?engineers?"
)
_RAW = (
    # "one engineer's approval", "two engineers' approval": approval from them
    (
        re.compile(rf"\b(?P<who>{_APPROVERS_RAW})['\u2019]s?\s+approvals?\b", re.IGNORECASE),
        r"approval from \g<who>",
    ),
    # "the approval of two engineers", "approval by two engineers"
    (
        re.compile(rf"\bapprovals?\s+(?:of|by)\s+(?={_APPROVERS_RAW}\b)", re.IGNORECASE),
        "approval from ",
    ),
    # "Two engineers must sign off on X": they approve it
    (re.compile(r"\b(must|shall|to)\s+sign\s+off\s+on\b", re.IGNORECASE), r"\1 approve"),
    # "needs an engineer to approve it": one engineer ("an" is dropped later, "one" is not)
    (
        re.compile(r"\b(needs?|requires?)\s+an?\s+(engineer)\s+(?=to\s+approve\b)", re.IGNORECASE),
        r"\1 one \2 ",
    ),
    (re.compile(r"\ban?\s+(engineer)\s+(?=(?:must|has\s+to)\s+approve\b)", re.I), r"one \1 "),
)


def everyday_raw(raw: str) -> str:
    for pattern, plain in _RAW:
        raw = pattern.sub(plain, raw)
    return raw


_REPEATED = re.compile(r"\b(?P<word>[a-z0-9]+)\s+(?P=word)\b", re.IGNORECASE)
_NEGATIONS = frozenset({"no", "not", "never"})  # asked about as a double negation


def repeated_word_question(raw: str) -> str | None:
    """'from two two engineers': a word written twice may stand for another one, so it is asked."""
    for match in _REPEATED.finditer(raw):
        if match["word"].lower() not in _NEGATIONS:
            return (
                f"'{match.group()}' repeats a word, and another word may have been meant (a "
                f"number, a tier), so it is never read as one. Write '{match['word']}' once, or "
                "the word that was meant."
            )
    return None


# ---- the normalized text ----


def _alt(words: Iterable[str]) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


_PLAIN = (
    (r"(?:can not|cannot)", "may not"),
    (r"can", "may"),
    (r"(is|are) not to(?= )", "may not"),
    (r"(is|are) never (allowed|permitted)", r"\1 not \2"),
    (r"(?:has|have) no permission to|(?:does|do) not have permission to", "are not allowed to"),
    (
        r"(is|are) (?:strictly (?:forbidden|prohibited)|barred|blocked|banned|disallowed)"
        r"(?= (?:from|for|during|on|in|unless|without) |$)",
        r"\1 forbidden",
    ),
)
_FORBIDDEN_TO = re.compile(
    r"it is (?P<ban>forbidden|prohibited|not allowed|not permitted) to (?P<act>.+?)"
    r"(?P<cond>(?: (?:during|unless|without) .+)?)"
)
_EITHER = re.compile(r"(?<=\S )either (?=(?:[a-z_-]+ ){1,3}or )")


def plain_words(text: str) -> str:
    """The word-for-word steps: modals, synonyms of "forbidden", "either" before a list."""
    for pattern, replacement in _PLAIN:
        text = re.sub(rf"(?<![\w-])(?:{pattern})(?![\w-])", replacement, text)
    if (match := _FORBIDDEN_TO.fullmatch(text)) and " for " not in match["act"]:
        text = f"{match['act']} is {match['ban']}{match['cond']}"
    return _EITHER.sub("", text)


def calendar_words(text: str, calendars: Mapping[str, str], active: str) -> str:
    """'throughout <calendar>', 'whenever <calendar> is active', ... as 'during <calendar>'."""
    if not calendars:
        return text
    many = {f"{' '.join(n.split()[:-1])} {plural(n.split()[-1])}".strip(): n for n in calendars}
    names = _alt([*calendars, *many])
    end = r"(?= ,| no |$)"
    text = re.sub(
        rf"(?:^|(?<= ))(?:throughout|for (?:(?:whole|entire|full) )?(?:duration|length|whole) of"
        rf"|in (?:event|case) of|within|in|during) "
        rf"(?:any )?(?P<cal>{names}){end}",
        lambda m: f"during {many.get(m['cal'], m['cal'])}",
        text,
    )
    whenever = r"(?:whenever|when|while|if|as long as|so long as|for as long as)"
    for said in (
        rf"{whenever} (?P<cal>{names}) (?:is|are|(?:has|have) been) (?:{active})",
        rf"{whenever} (?:there is|we are in|we are during|we (?:have |ve )?(?:declare|declared)) "
        rf"(?:active )?(?P<cal>{names})",
    ):
        text = re.sub(
            rf"(?:^|(?<= ))(?<!only ){said}(?= |$)",
            lambda m: f"during {many.get(m['cal'], m['cal'])}",
            text,
        )
    # "a change freeze means no deploys to production": the rule of its windows
    return re.sub(
        rf"^(?:any )?(?P<cal>{_alt(calendars)}) (?:means|mean) (?=no )", r"during \g<cal> , ", text
    )


def from_tier(text: str, lex: Lexicon) -> str:
    """'drop a database from production' as 'on production': only after drop, delete and read,
    where "from" says where the thing is. "Deploy from staging to production" is not touched."""
    tiers, objects = _alt(lex.tables["tiers"]), _alt(lex.objects) or "(?!)"
    match = re.search(
        rf"\b(?P<act>(?:drop|delete)(?: or (?:drop|delete))? (?:any )?(?:{objects})"
        rf"(?: or (?:{objects}))?|read) from (?=(?:{tiers})\b)",
        text,
    )
    if match is None:
        return text
    before = text[: match.start()].split()
    if before and before[-1] in ("or", "and", ","):
        return text  # one of several actions: whose place "from" names is not said
    return f"{text[: match.start()]}{match['act']} on {text[match.end() :]}"


_PRESENT = re.compile(r"no (?P<who>one|(?:ai )?agent) (?P<act>.+)")
_NOT_PRESENT = re.compile(r"\b(?:may|must|shall|is|are|require|need|has|have)\b")


def present_tense(text: str, verbs: str) -> str:
    """'Nobody deploys to production' as 'no one may deploy to production'."""
    match = _PRESENT.fullmatch(text)
    if match is None or not verbs or not re.match(rf"(?:{verbs}) ", match["act"]):
        return text
    if _NOT_PRESENT.search(re.split(r" (?:unless|without|during) ", match["act"])[0]):
        return text
    return f"no {match['who']} may {match['act']}"


# ---- the passive ----

_CONDITION = re.compile(r" (?:unless|without|during|until|before|after|if|when|only|except) ")
_CONFIGURATION = re.compile(r"\bconfig(?:uration)?\b")
_THEY_PASSED = re.compile(r"\b(?:they|it) (?:(?:has|have) )?passed safety check$")


def passive(text: str, lex: Lexicon) -> tuple[str, bool] | None:
    """'<object> may|must not be <verb>ed [by <who>] [<condition>]' as 'no <who> may <verb>
    <object> [<condition>]', and whether it names no one; ``None`` if it is not a clear one."""
    principals = lex.tables["principals"]
    cut = _CONDITION.search(text)
    head, condition = (text[: cut.start()], text[cut.start() :]) if cut else (text, "")
    verb = _alt(lex.verbs) or "(?!)"
    match = re.fullmatch(
        rf"(?P<no>no )?(?P<obj>.+?) (?:may|must|shall)(?P<neg> not| never)? be "
        rf"(?P<verb>(?:{verb})(?:(?: ,| or| , or) (?:{verb}))*)(?P<rest>(?: .+)?)",
        head,
    )
    if match is None or bool(match["no"]) == bool(match["neg"]) or match["obj"] in principals:
        return None
    if " , " in match["obj"] or re.search(r"\b(?:no|not|never|neither|only)\b", match["obj"]):
        return None
    rest, who = match["rest"], "one"
    by = re.search(r" by (?P<who>.+?)(?= on | to | in | against |$)", rest)
    if by is not None:
        who = {"anyone": "one", "anybody": "one"}.get(by["who"], by["who"])
        if who not in principals:
            return None
        rest = rest[: by.start()] + rest[by.end() :]
    elif match["no"]:
        return None  # "No configuration may be deployed ...": a shape of its own
    if _CONFIGURATION.search(match["obj"]):
        condition = _THEY_PASSED.sub("it passed safety check", condition)
    return f"no {who} may {match['verb']} {match['obj']}{rest}{condition}", by is None


# ---- what must be done first ----

_GET = (
    r"(?:(?:must|need to|have to|has to|shall) (?:first )?(?:get|obtain|have|receive|secure)|need)"
)
_APPROVERS = r"(?:(?:at least|minimum of|any) )?(?:{n})(?: different| distinct| separate)? engineer"


class Obligations:
    """'<who> must get <approval | elevation> before <action>' and '<approvers> must approve
    <action>', as the prohibition or the requirement that says the same."""

    def __init__(self, lex: Lexicon) -> None:
        self.principals = lex.tables["principals"]
        verbs, n = _alt(lex.verbs | lex.call_verbs), rf"{_alt(lex.numbers)}|\d+"
        approvers = _APPROVERS.format(n=n)
        act = rf"(?:(?:it|they) )?(?P<act>(?:{verbs}) .+|(?:{verbs}))"
        what = rf"(?P<n> (?:{n}))?(?P<role> engineer)? (?P<what>approvals?|elevation)(?P<tail>.*?)"
        self.forms = (
            re.compile(rf"(?P<who>.+?) {_GET}{what} (?:before|to) {act}"),
            re.compile(rf"(?:before|to) {act} , (?P<who>.+?) {_GET}{what}"),
        )
        age = r"(?P<age>(?: ,)?(?: given)? (?:within|in last|less than) .+)"
        self.must_approve = re.compile(
            rf"(?P<by>{approvers}) (?:must|shall|have to|has to|need to) (?:first )?approve "
            rf"(?:(?:any|every|each|all) )?(?P<act>.+?){age}"
        )
        self.to_approve = re.compile(
            rf"(?P<act>.+?) (?:require|need) (?P<by>{approvers}) to approve(?: it| them)?{age}"
        )

    def __call__(self, text: str) -> str:
        for form in self.forms:
            match = form.fullmatch(text)
            if match is None or match["who"] not in self.principals:
                continue
            number, role, tail = match["n"] or "", match["role"] or "", match["tail"]
            if match["what"] == "elevation":
                if number or role:
                    return text
                return f"{match['who']} may {match['act']} only with elevation{tail}"
            if number or role:
                tail = f" from{number}{role}{re.sub('^ from ', ' ', tail)}"
            return f"no {match['who']} may {match['act']} without approval{tail}"
        for pattern in (self.must_approve, self.to_approve):
            if match := pattern.fullmatch(text):
                return f"{match['act']} require approval from {match['by']}{match['age']}"
        return text


# "Configurations must pass the safety checks before they are deployed to production": the
# evidence shape, as P3b says it ('No configuration may be deployed ... unless it passed ...')
_PASS_BEFORE = re.compile(
    r"(?:(?:any|every|each|all) )?(?P<obj>configuration|config) must (?:first )?"
    r"(?:pass|have passed) safety check (?:first )?before "
    r"(?:they are |it is |being )?deploy(?P<rest>(?: (?:on|to|in|against) .+)?)"
)
_WITHOUT_PASSING = re.compile(
    r" (?:without (?:first )?passing safety check"
    r"|until (?:it|they) (?:(?:has|have) )?passed safety check)$"
)


def safety_checks(text: str) -> str:
    """The safety checks as a condition on a configuration: 'unless it passed the safety checks'.
    Said of no configuration ("restart a service without passing the checks"), it is left."""
    if match := _PASS_BEFORE.fullmatch(text):
        return f"no {match['obj']} may be deploy{match['rest']} unless it passed safety check"
    if _CONFIGURATION.search(text):
        return _WITHOUT_PASSING.sub(" unless it passed safety check", text)
    return text
