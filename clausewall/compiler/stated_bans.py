"""More everyday ways to state a rule, each put into the one form the shapes read (``everyday``
holds the others). The rewrites run on the normalized rule, without a calendar before it.

- "Keep (prevent, stop, block ...) <who> from <action>" and "<who> must be prevented from
  <action>" are "no <who> may <action>";
- "<who> may neither A nor B", "are neither allowed to A nor to B", "neither A nor B is allowed",
  "<object> may be neither <verb>ed nor <verb>ed", "may not A nor B": both are forbidden;
- "off limits (to | for <who>)", "out of bounds" are "forbidden"; "forbidden for <who> on <tier>"
  is "on <tier> forbidden for <who>";
- "no <action> by <who>", "<action> by <who> is forbidden | requires approval" name who is bound;
- "no <action> is allowed" is "<action> is forbidden";
- "frozen", "halted", "suspended", "paused", "on hold" said of an action are "forbidden", but only
  in a rule limited to a calendar: without one they report a state, and are asked about;
- "only engineers may <action>" in such a rule forbids it to agents, the only other principal.
  Without a calendar it stays an allow-list, which is refused with the prohibition to write;
- "<who> may <action> only with approval ...", "<object> may be <verb>ed only with approval ..."
  are "no <who> may <action> without approval ...". "May only <action> with approval" is not
  read: its "only" may limit the action too;
- a configuration "that has not passed the safety checks", or a rule that holds "if it has not
  passed" them, is "unless it passed the safety checks".

Each form is matched whole, with a subject the vocabulary knows and no second negation, "only" or
condition in the part it moves. Anything else is returned as it was, to be refused.
"""

import re
from collections.abc import Iterable

from clausewall.compiler.lexicon import Lexicon

_MODAL = r"(?:may|must|shall)"
_BANNED = r"(?:forbidden|prohibited|not allowed|not permitted)"
OPEN = re.compile(  # a word that makes the part it stands in more than an action and its place
    r"\b(?:no|not|never|neither|nor|only|unless|without|during|until|before|after|if|when|while"
    r"|except|may|must|shall|is|are)\b"
)
ANYONE = {"anyone": "one", "anybody": "one", "everyone": "one", "everybody": "one"}


def _alt(words: Iterable[str]) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) or "(?!)"


# ---- the safety checks, said as what a configuration lacks ----

_CONFIG = r"(?:configuration|config)"
_PASSED = r"(?:(?:has|have) )?passed safety check"
_NOT_PASSED = (
    r"(?:(?:has|have|did) not|(?:hasn|haven|didn) t) (?:yet )?pass(?:ed)? safety check(?: yet)?"
)
_UNLESS_PASSED = " unless it passed safety check"
_IF_NOT = re.compile(
    rf"(?P<rule>.+?) (?:if|when|while|as long as|so long as) (?:it|they|{_CONFIG}) {_NOT_PASSED}"
)
_LEADING = re.compile(
    rf"(?:(?:if|when|while|as long as|so long as) (?P<obj>{_CONFIG}) {_NOT_PASSED}"
    rf"|(?:unless|until) (?P<obj2>{_CONFIG}) {_PASSED}) , (?P<rule>.+)"
)
_ITS = re.compile(r"^(?:it|they)(?= )|(?<=deploy )(?:it|them)(?= |$)")
_NEGATOR = re.compile(r"\b(?:no|not|never|forbidden|prohibited)\b")
_CONDITION = re.compile(
    r"\b(?:only|unless|without|during|until|before|after|if|when|while|except|neither|nor)\b"
)
_ONLY_PASSED = re.compile(
    rf"only (?P<obj>{_CONFIG}) {_PASSED} may be (?P<verb>deploy)(?P<rest>(?: .+)?)"
)


def _forbids(rule: str) -> bool:
    """One negation and no condition of its own (the shapes still have to read the rest)."""
    return len(_NEGATOR.findall(rule)) == 1 and _CONDITION.search(rule) is None


class StatedBans:
    """The rewrites of one policy set's vocabulary (compiled once, ``rewrites._compiled``)."""

    def __init__(self, lex: Lexicon) -> None:
        self.verbs = lex.verbs | lex.call_verbs
        self.who = {p: p for p in lex.tables["principals"] if p != "one"} | ANYONE
        self.engineers = _alt(p for p, t in lex.tables["principals"].items() if t == "engineer")
        who, verbs, tiers = _alt(self.who), _alt(self.verbs), _alt(lex.tables["tiers"])
        any_verb = _alt(lex.verbs)
        stop = r"(?:prevented|kept|stopped|blocked|barred|banned|prohibited|forbidden|precluded)"
        self.keep = (
            re.compile(
                rf"(?:keep|prevent|stop|block|bar|ban|prohibit|forbid) (?P<who>{who}) from "
                r"(?P<act>.+)"
            ),
            re.compile(rf"(?P<who>{who}) must be {stop} from (?P<act>.+)"),
            re.compile(rf"(?P<who>{who}) (?:is|are) (?:prevented|precluded) from (?P<act>.+)"),
        )
        self.neither = (
            re.compile(rf"(?P<who>{who}) {_MODAL} neither (?P<a>.+?) nor (?P<b>.+)"),
            re.compile(
                rf"(?P<who>{who}) (?:is|are) neither (?:allowed|permitted) to (?P<a>.+?) nor "
                r"(?:(?:allowed|permitted) )?(?:to )?(?P<b>.+)"
            ),
            re.compile(rf"no (?P<who>{who}|one) {_MODAL} (?P<a>.+?) nor (?P<b>.+)"),
            re.compile(rf"(?P<who>{who}) {_MODAL} not (?P<a>.+?) nor (?P<b>.+)"),
        )
        self.neither_done = re.compile(
            rf"(?P<obj>.+?) (?P<modal>{_MODAL}) (?:be neither|neither be) (?P<a>{any_verb}) nor "
            rf"(?:be )?(?P<b>(?:{any_verb})(?: .+)?)"
        )
        self.neither_is = re.compile(
            rf"neither (?P<a>(?:{verbs})\b.*?) nor (?P<b>(?:{verbs})\b.*?) (?P<be>is|are) "
            r"(?P<ok>allowed|permitted)(?P<rest>(?: .+)?)"
        )
        self.off_limits = re.compile(
            r"\b(?P<be>is|are) (?:strictly )?(?:off limits|off-limits|out of bounds)"
            rf"(?: (?:to|for) (?P<who>{who}))?(?= (?:during|on|in|unless|without)\b|$)"
        )
        self.banned_for_at = re.compile(
            rf"(?P<act>.+?) (?P<pred>(?:is|are) {_BANNED}) for (?P<who>{who}|one) "
            rf"(?P<loc>(?:on|in|to|against) (?:{tiers})(?: (?:or|and) (?:{tiers}))*"
            r"(?: environment)?)(?P<rest>(?: (?:during|unless|without) .+)?)"
        )
        doer = rf"(?P<act>(?:{verbs})\b.*?) by (?P<who>{who})(?P<rest>(?: .+?)??)"
        self.no_by = re.compile(
            rf"no {doer}(?: (?:is|are) (?:allowed|permitted))?"
            r"(?P<tail>(?: (?:during|unless|without) .+)?)"
        )
        self.banned_by = re.compile(rf"{doer} (?:is|are) {_BANNED}(?P<tail>(?: .+)?)")
        self.approval_by = re.compile(rf"{doer} (?:require|need) approval(?P<tail> .+)")
        self.none_allowed = re.compile(
            rf"no (?P<act>(?:{verbs})\b.*?) (?P<be>is|are) (?P<ok>allowed|permitted)"
            r"(?P<tail>(?: (?!to ).+)?)"
        )
        self.frozen = re.compile(
            rf"(?P<act>(?:{verbs})\b.*?) (?P<be>is|are) "
            r"(?:frozen|halted|suspended|paused|stopped|on hold)"
            r"(?P<tail>(?: (?:for|on|in|to|during) .+)?)"
        )
        self.only_engineers = re.compile(rf"only (?:{self.engineers}) may (?P<act>.+)")
        self.only_by_engineers = re.compile(
            rf"(?P<obj>.+?) may be (?P<act>(?:{any_verb})\b.*?) only by (?:{self.engineers})"
            r"(?P<rest>(?: .+)?)"
        )
        self.only_with = re.compile(r"(?P<head>.+?) only with approval(?P<tail> .+)")
        self.who_may = re.compile(rf"(?P<who>{who}) may (?P<act>.+)")
        self.object_may = re.compile(r"(?P<obj>.+?) may be (?P<act>.+)")
        self.act_allowed = re.compile(
            rf"(?P<act>(?:{verbs})\b.*?) (?:is|are) (?:allowed|permitted)(?: for (?P<who>{who}))?"
        )
        self.unpassed = re.compile(
            rf"(?P<pre>|no |(?:.* )?(?:{any_verb}) )(?P<each>(?:any|every|each|all) )?"
            rf"(?P<obj>{_CONFIG}) (?:which )?{_NOT_PASSED}(?P<rest>(?: .+)?)"
        )
        self.deploy_only = re.compile(
            rf"(?P<who>{who}) may deploy only (?P<obj>{_CONFIG}) (?:which )?{_PASSED}"
            r"(?P<rest>(?: .+)?)"
        )

    def __call__(self, text: str, window: bool) -> tuple[str, bool]:
        """``text`` with the forms above put plainly, and whether whom it binds was worked out.
        ``window``: the sentence limits the rule to a calendar."""
        text = self._off_limits(text)
        if window:
            text, worked_out = self._in_a_window(text)
            if worked_out:
                return text, True
        for step in (self._keep, self._neither, self._named, self._only_with, self._checks):
            if (said := step(text)) is not None:
                return said, False
        return text, False

    def _ban(self, who: str, act: str) -> str:
        return f"no {self.who.get(who, who)} may {act}"

    def _off_limits(self, text: str) -> str:
        text = self.off_limits.sub(
            lambda m: f"{m['be']} forbidden{' for ' + self.who[m['who']] if m['who'] else ''}", text
        )
        match = self.banned_for_at.fullmatch(text)
        if match is None or OPEN.search(match["act"]):
            return text
        return f"{match['act']} {match['loc']} {match['pred']} for {match['who']}{match['rest']}"

    def _in_a_window(self, text: str) -> tuple[str, bool]:
        if (match := self.frozen.fullmatch(text)) and not OPEN.search(match["act"]):
            return f"{match['act']} {match['be']} forbidden{match['tail']}", False
        head = re.split(r" during ", text, maxsplit=1)
        rest = text[len(head[0]) :]
        if (match := self.only_engineers.fullmatch(head[0])) and not OPEN.search(match["act"]):
            return f"no agent may {match['act']}{rest}", True
        match = self.only_by_engineers.fullmatch(head[0])
        if match and not OPEN.search(f"{match['obj']} {match['act']}{match['rest']}"):
            done = f"{match['obj']} may not be {match['act']} by agent{match['rest']}"
            return f"{done}{rest}", True
        return text, False

    def _keep(self, text: str) -> str | None:
        for pattern in self.keep:
            if match := pattern.fullmatch(text):
                return self._ban(match["who"], match["act"])
        return None

    def _neither(self, text: str) -> str | None:
        if match := self.neither_done.fullmatch(text):
            if OPEN.search(match["obj"]) or " nor " in match["b"]:
                return None
            return f"{match['obj']} {match['modal']} not be {match['a']} or {match['b']}"
        if match := self.neither_is.fullmatch(text):
            if OPEN.search(f"{match['a']} {match['b']}"):
                return None
            both = f"{match['a']} or {match['b']}"
            return f"{both} {match['be']} not {match['ok']}{match['rest']}"
        for pattern in self.neither:
            match = pattern.fullmatch(text)
            if match is None:
                continue
            parts = [match["a"], *match["b"].split(" nor ")]
            verbs = all(part.split(" ")[0] in self.verbs for part in parts)
            if not verbs or any(OPEN.search(part) for part in parts[:-1]):
                return None
            return self._ban(match["who"], " or ".join(parts))
        return None

    def _named(self, text: str) -> str | None:
        """Nouns for an action that say who does it, or that none of it is allowed."""
        for pattern, lifted in (
            (self.no_by, ""),
            (self.banned_by, ""),
            (self.approval_by, " without approval"),
        ):
            match = pattern.fullmatch(text)
            if match and not OPEN.search(f"{match['act']}{match['rest']}"):
                return self._ban(
                    match["who"], f"{match['act']}{match['rest']}{lifted}{match['tail']}"
                )
        match = self.none_allowed.fullmatch(text)
        if match and not OPEN.search(match["act"]):
            return f"{match['act']} {match['be']} not {match['ok']}{match['tail']}"
        return None

    def _only_with(self, text: str) -> str | None:
        match = self.only_with.fullmatch(text)
        if match is None or " , " in match["head"]:
            return None
        head, lifted = match["head"], f" without approval{match['tail']}"
        if (said := self.who_may.fullmatch(head)) and not OPEN.search(said["act"]):
            return self._ban(said["who"], f"{said['act']}{lifted}")
        said = self.object_may.fullmatch(head)
        if said and not OPEN.search(f"{said['obj']} {said['act']}"):
            return f"{said['obj']} may not be {said['act']}{lifted}"
        if (said := self.act_allowed.fullmatch(head)) and not OPEN.search(said["act"]):
            if said["who"]:
                return self._ban(said["who"], f"{said['act']}{lifted}")
            return f"{said['act']} require approval{match['tail']}"
        return None

    def _checks(self, text: str) -> str | None:
        if (match := _ONLY_PASSED.fullmatch(text)) and not OPEN.search(match["rest"]):
            return f"no {match['obj']} may be {match['verb']}{match['rest']}{_UNLESS_PASSED}"
        if (match := self.deploy_only.fullmatch(text)) and not OPEN.search(match["rest"]):
            act = f"deploy {match['obj']}{match['rest']}{_UNLESS_PASSED}"
            return self._ban(match["who"], act)
        rule = None
        if match := _LEADING.fullmatch(text):
            rule, count = _ITS.subn(match["obj"] or match["obj2"], match["rule"])
            if count != 1:
                return None
        elif match := _IF_NOT.fullmatch(text):
            rule = match["rule"] if re.search(rf"\b{_CONFIG}\b", match["rule"]) else None
        elif match := self.unpassed.fullmatch(text):
            rule = f"{match['pre']}{match['each'] or ''}{match['obj']}{match['rest']}"
        return f"{rule}{_UNLESS_PASSED}" if rule and _forbids(rule) else None
