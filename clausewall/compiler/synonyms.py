"""Other words for a word of the grammar, each read once here and never again in a shape.

The words are in ``synonyms.yaml``; this module says where each group may
stand, so a word is replaced only where it can mean nothing else: "past" before a number and a
unit, "change" before a configuration (never in "change freeze"), "takes" before an approval.

``spoken_raw`` takes off, from the text as written, words that only ask or stress: a leading
"Please" or "Make sure", a trailing "full stop", "ever" or "no exceptions". "As a general rule",
"where possible" and "even" are not such words: they stay, and are asked about.
"""

import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import yaml

from clausewall.compiler.lexicon import Lexicon

SYNONYMS_PATH = Path(__file__).with_name("synonyms.yaml")
_SAID_AS: Mapping[str, Any] = yaml.safe_load(SYNONYMS_PATH.read_text(encoding="utf-8"))

_POLITE = re.compile(
    r"^\s*(?:please\s*,?\s+|(?:we\s+must\s+)?(?:make\s+sure|ensure)\s+(?:that\s+)?"
    r"|as\s+a\s+(?:hard|strict|firm)\s+rule\s*,\s*)",
    re.IGNORECASE,
)
_STRESS = re.compile(
    r"\s*[.,]\s+(?:ever|full\s+stop|period|no\s+exceptions?|without\s+exceptions?"
    r"|no\s+matter\s+who\s+asks|regardless\s+of\s+who\s+asks|whoever\s+(?:asks|it\s+comes\s+from))"
    r"\s*(?P<stop>\.?)\s*$",
    re.IGNORECASE,
)
_CONDITION = re.compile(
    r"\b(?:unless|without|only|during|while|when|if|until|requires?|needs?|approv\w+)\b",
    re.IGNORECASE,
)
_WHOLE = re.compile(r"(?:ever|without\s+exceptions?)\b", re.IGNORECASE)


def spoken_raw(raw: str) -> str:
    """``raw`` without the words that only ask or stress. ", ever" and ", without exception"
    beside a condition may belong to the condition, so there they stay and are asked about."""
    while (cut := _POLITE.sub("", raw, count=1)) != raw:
        raw = f"{cut[:1].upper()}{cut[1:]}"
    while (stress := _STRESS.search(raw)) is not None:
        said = stress.group().lstrip(" ,.\n")
        if _WHOLE.match(said) and _CONDITION.search(raw[: stress.start()]):
            break
        raw = f"{raw[: stress.start()]}."
    return raw


def _alt(words: Iterable[str]) -> str:
    ordered = sorted(words, key=len, reverse=True)
    return "|".join(re.escape(w) for w in ordered) or "(?!)"


_OWNER = r"(?:it|them|him|her|you|agent|caller|requester|one)"
_WAS = r"(?:which )?(?:was|were|is|are|has been|have been|had been)"


class Synonyms:
    """The ``said_as`` replacements of one policy set's lexicon, compiled once."""

    def __init__(self, lex: Lexicon) -> None:
        said = _SAID_AS
        self.active = _alt(said["active"])  # "<calendar> is in force" (``calendar_words``)
        units = _alt([*lex.tables["units"], "min", "m", "h", "hr", "s"])
        number = rf"(?:\d+|{_alt(lex.numbers)}|half)"
        span = rf"(?:{number} ?)?(?:{units})\b"
        tiers = _alt(lex.tables["tiers"])
        place = rf"(?:on|in|to|against) (?:(?:any|every|all) )?(?:{tiers}|environment|tier)"
        places = rf"{place}(?: (?:or|and) (?:on |in |to )?(?:{tiers}))*(?: environment| tier)?"
        objects = _alt(lex.objects)
        forbidden, strictly = _alt(said["forbidden"]), _alt(said["strictly"])
        granted = _alt(said["granted"])
        steps: list[tuple[str, str]] = [
            # ages
            (rf"(?!in last )(?:{_alt(said['within'])}) (?:last|{_alt(said['last'])}) (?={span})",
             "within last "),
            (rf"(?:{_alt(said['less_than_old'])}) (?P<n>{number}) (?P<u>{units}) (?:old|ago)\b",
             r"less than \g<n> \g<u> ago"),
            (rf"(?:{_alt(said['younger_than'])}) (?={number} )", "less than "),
            (rf"(?: ,)?(?: and)?(?: which| it| they)? (?:is|are|stay|stays|remain|remains) "
             rf"(?:valid|good) for (?={span})", " within last "),
            (rf" valid for (?={span})", " within last "),
            (r"\belevation(?: , | (?:which )?(?:is|was) | , (?:which )?(?:is|was) )"
             rf"(?=(?:within last|less than|{granted}) )", "elevation "),
            (r"\b(?:fresh|valid|current) (?=(?:approvals?|elevation)\b.*\b(?:within|less than)\b)",
             ""),
            # who approves, what is needed
            (rf"\b(?:{_alt(said['elevation'])})\b", "elevation"),
            (rf"\b(?:{_alt(said['approval'])})\b(?= from\b)", "approval"),
            (rf"\b(?:{_alt(said['require'])}) (?=(?:\S+ ){{0,3}}?(?:approvals?|elevation)\b)",
             "require "),
            # "an elevation granted to the agent ... before it deploys": "it" is the agent
            (r"(?P<one>\belevation (?:\S+ )?to agent\b.*? before )(?:it|they) ",
             r"\g<one>agent "),
            (rf"\belevation {_WAS} (?=(?:{granted})\b)", "elevation "),
            (rf"\belevation (?:{granted})(?: to {_OWNER})?(?= )", "elevation granted to it"),
            (rf"\belevation (?:obtained|received|acquired) by {_OWNER}\b",
             "elevation granted to it"),
            (r"\belevation granted to it by (?:it|caller|agent|requester)\b",
             "elevation granted to it"),
            (r"\b(?:have|has) (?:been )?granted elevation\b(?! (?:to|granted)\b)",
             "have been granted elevation"),
            (r"(?: ,)? (?:and )?(?:all|each)(?: of (?:them|which))? (?:(?:given|granted) )?"
             r"(?=within last |less than )", " given "),
            (r"(?<= two engineer)(?: ,)? both (?:(?:given|granted) )?(?=within last |less than )",
             " given "),
            (r"(?<= two different engineer)(?: ,)? both (?:(?:given|granted) )?"
             r"(?=within last |less than )", " given "),
            # bans
            (rf"\b(?P<be>is|are) (?:(?:{strictly}) )?(?:{forbidden})"
             r"(?= (?:from|for|during|on|in|to|against|unless|until|without|anywhere|,) ?|$)",
             r"\g<be> forbidden"),
            (r"\b(?P<no>may|must|shall) (?P<not>not|never) (?:ever )?be (?:able|allowed|permitted)"
             r" to\b", r"\g<no> \g<not>"),
            (r"\b(?P<w>has|have) no (?:right|authority) to\b", "are not allowed to"),
            (r"^we (?=(?:do not|don t|never) (?:let|allow|permit) )", ""),
            (r"^we (?=require )", ""),
            (r"\babsolutely (?=no )", ""),
            (r"^there (?:must|shall|is to|are to) be no ", "no "),
            (r"\b(?P<who>no (?:one|agent)) (?:whatsoever|at all)\b", r"\g<who>"),
            (r"\b(?P<by>for|by|let|allow|permit) (?:any|every) "
             rf"(?=(?:{_alt(lex.tables['principals'])})\b)",
             r"\g<by> "),
            (r"\belevated , (?=(?:within last|less than) )", "elevated "),
            (rf"^whoever (?:is )?(?:{_alt(lex.verbs)}) , ", ""),
            (rf"\b(?:(?:do|does|may|must|shall) not get|never gets?) (?=(?:{_alt(lex.verbs)})\b)",
             "may not be "),
            (r" , (?=(?:by|for) (?:one|anyone|anybody|everyone|everybody|agent|any agent)\b)", " "),
            (r"\bfor (?:anyone|anybody|everyone|everybody)(?: at all)?\b", "for one"),
            (r"\b(?P<by>for|by) (?:agent and engineer|engineer and agent) alike\b",
             r"\g<by> anyone"),
            (r"\bfor anyone$", "for one"),
            # places
            (rf"(?: ,)? (?:{_alt(said['any_environment'])})(?: it is)?"
             r"(?: ,(?= (?:require|need|must|is|are)\b)|(?= |$))",
             " on any environment"),
            (rf"(?<= )(?P<a>{tiers}) as well as (?:(?:on|in|to) )?(?P<b>{tiers})\b",
             r"\g<a> or \g<b>"),
            (rf"(?P<p>\b(?:on|in|to) (?:{tiers}) (?:and|or) (?:(?:on|in|to) )?(?:{tiers})) alike\b",
             r"\g<p>"),
            (rf"\bboth (?=(?:(?:on|in|to) )?(?:{tiers}) and (?:(?:on|in|to) )?(?:{tiers})\b)", ""),
            (rf" , (?P<p>{places})(?: ,)?"
             r"(?=$| (?:during|unless|without|while|when|whenever|for)\b)",
             r" \g<p>"),
        ]  # fmt: skip
        what = rf"(?=(?:any |every |all )?(?:(?:{tiers}) )?(?:{objects})\b)"
        for verb, words in said["verbs"].items():
            if verb in lex.verbs:
                mine = [w for w in words if w not in lex.verbs | lex.objects]
                steps.append((rf"(?<![\w-])(?:{_alt(mine)}) {what}", f"{verb} "))
                steps.append((rf"(?<= be )(?:{_alt(mine)})\b", verb))
        if "update" in lex.verbs:
            steps.append((r"\b(?P<c>config|configuration) changes?\b", r"\g<c> update"))
            steps.append(
                (rf"\b(?:(?:make|making) )?(?:any )?changes? to (?P<o>(?:(?:{tiers}) )?"
                 r"(?:config|configuration)\b)", r"update \g<o>")
            )  # fmt: skip
        if "deploy" in lex.verbs:  # "push deployments to production": the deploys themselves
            steps.append((r"\b(?:push|roll out) (?=deploy\b)", ""))
            steps.append((rf"\b(?:{_alt(said['verbs']['deploy'])}) (?=(?:to|on) (?:{tiers})\b)",
                          "deploy "))  # fmt: skip
        if "write" in lex.verbs and "database" in lex.objects:
            change = r"(?:update|change|modify|insert|delete|alter|add|remove)"
            into = r"(?:in|into|from|to|on) (?:any )?"
            steps.append(
                (rf"\b(?:{change}) (?:record|records|rows|row|data) {into}"
                 rf"(?=(?:(?:{tiers}) )?database\b)", "write to ")
            )  # fmt: skip
        if "read" in lex.verbs and "database" in lex.objects:
            ask = (
                r"(?:query|querying|queries|read(?: data)? from|reading from"
                r"|(?:run|execute) (?:any )?(?:query|queries) (?:against|on))"
            )
            steps.append(
                (rf"\b(?:query|read(?: from)?) (?P<j>or|and|nor) (?:to )?write to "
                 rf"(?=(?:any )?(?:(?:{tiers}) )?database\b)", r"call db_query \g<j> write to ")
            )  # fmt: skip
            db = rf"(?:any |every )?(?:(?P<t>{tiers}) )?database\b"
            steps.append((rf"\b{ask} {db}", r"call db_query@\g<t>"))
        self.steps = [(re.compile(pattern), plain) for pattern, plain in steps]

    def __call__(self, text: str) -> str:
        for pattern, plain in self.steps:
            text = pattern.sub(plain, text)
        text = re.sub(r"db_query@(?= |$)", "db_query", text)
        return " ".join(re.sub(r"db_query@(\S+)", r"db_query on \1", text).split())
