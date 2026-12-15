"""What an action needs first, said in any everyday order, as the prohibition that lifts it.

A requirement has three parts, and every sentence read here is cut into exactly these three:

    who     "an agent", "anyone", "the caller", "you"; or no one, which binds anyone (assumed)
    action  "to deploy to production", "before dropping a database", "production deploys"
    what    an elevation with its age, an approval with its approvers and age, or the checks

and is put as "no <who> may <action> without <what>" ("unless it passed the safety checks"). The
orders: "<who> needs <what> to <action>", "to (before) <action>, <who> must have <what>",
"<action> requires <what>", "<who> <action>s ... must have <what>", "<what> is required to
<action>", "<who> may <action> only if (after, once) <what>", "no <who> may <action> unless
<who> was granted an elevation", "<N engineers> must have approved it <age> before <who>
<action>s", "a configuration must have passed the safety checks before it is deployed".

Nothing is dropped: the words of ``what`` are read whole by the slot readers afterwards, so a
second number, an approver who is no engineer or "unless urgent" is still asked about. A part
that holds another rule word ("no", "unless", "only", "may") is not cut, and the sentence stays
as written, to be refused.
"""

import re
from collections.abc import Iterable

from clausewall.compiler.lexicon import Lexicon
from clausewall.compiler.stated_bans import OPEN

Read = tuple[str, list[str]]  # the rule in the grammar's own words, and the slots filled in
_ANYONE = frozenset({"one", "anyone", "anybody", "everyone", "everybody", "caller", "you"})
_UNNAMED = frozenset({"caller", "you"})  # whoever calls: the clause names no one

_MUST = r"(?:must|shall|have to|has to|need to|(?:is|are) required to)(?: first)?"
_HOLD = (
    r"(?:hold|have|get|obtain|receive|secure|acquire|be holding|have (?:obtained|received|held)"
    r"|(?:be|have been) (?:granted|given|issued)|have had|(?:have )?picked up|pick up)"
)
_NOT = r"(?:(?:may|must|shall) (?:not|never)|(?:is|are) not allowed to)"
_NEED = rf"(?:require|need|{_MUST} {_HOLD})"
# "must be elevated within ...", "must have been elevated ...": it holds an elevation
_ELEVATED = re.compile(
    r"(?P<m>to|must|shall|have to|has to|need to|unless|if|after|once)(?P<who> (?:it|they|agent|one"
    r"|caller))? (?:be|was|were|is|are|been|have been|has been|had been) elevated"
    r"(?= (?:within|less|in|given) )"
)
_NOT_ELEVATED = re.compile(r"\b(?P<has>has|have) not been elevated(?= (?:within|less|in) )")
_AGED = r"(?=.*\b(?:within|in last|less than|no older than)\b)"
_ELEVATION = rf"(?P<what>elevation\b{_AGED}.*?)"
_APPROVAL = rf"(?P<what>(?:(?:\S+ ){{1,2}})?approvals?\b{_AGED}.*?)"
_PASSED = r"(?:pass|passes|passed|clear|cleared|have passed|have cleared|has passed)(?: all)?"
_CONFIG = r"(?:configuration|config)"
_ON_IT = rf"(?: (?:on|of|for) (?:it|them|(?:exact |same )?{_CONFIG}))?"
_CHECKS_PASSED = (
    rf"(?:safety check{_ON_IT} (?:(?:have|has) )?(?:passed|pass|succeeded)"
    rf"|(?:it|they|{_CONFIG}) (?:(?:has|have) )?(?:passed|passes|cleared|clears)(?: all)?"
    rf" safety check{_ON_IT})"
)
_NEGATORS = re.compile(r"\b(?:no|not|never|forbidden|prohibited)\b")
_UNLESS_PASSED = " unless it passed safety check"
_BY = (
    r"(?P<by>(?:(?:at least|minimum of|any) )?(?:{n})"
    r"(?: (?:different|distinct|separate))? engineer)"
)
_DID_APPROVE = r"(?:(?:have|has|had) )?(?:approve|approves|approved)(?: (?:it|them|this))?"


def _alt(words: Iterable[str]) -> str:
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) or "(?!)"


class Requirements:
    """The requirement forms of one policy set's vocabulary (compiled once)."""

    def __init__(self, lex: Lexicon) -> None:
        self.verbs = lex.verbs | lex.call_verbs
        self.principals = frozenset(lex.tables["principals"])
        self.named = re.compile(rf"(?:{_alt(self.principals)}) ")
        who = rf"(?P<who>(?:(?:any|every|each) )?(?:{_alt(self.principals | _ANYONE)}))"
        verbs = _alt(self.verbs)
        act = rf"(?P<act>(?:any |every )?(?:{verbs})\b.*?)"
        # the action as the subject: "both X and Y need ...", "X and Y require ...": each of them
        each = rf"(?:(?:both|each|all) )?(?P<each>)(?P<act>(?:any |every )?(?:{verbs})\b.*?)"
        by = _BY.format(n=rf"{_alt(lex.numbers)}|\d+")
        for_act = rf"(?:(?:in order )?to|before|for) (?:(?:it|they|he) (?:may )?)?{act}"
        both = (_ELEVATION, _APPROVAL)
        self.needs = tuple(
            re.compile(pattern)
            for what in both
            for pattern in (
                rf"{who} {_NEED} {what}(?: ,)? {for_act}",
                rf"(?:(?:in order )?to|before|for) {act}(?: ,)? {who} {_NEED} {what}",
                rf"before {who} {act} , (?:it|they|he) {_NEED} {what}",
                rf"{who} (?:(?:want|wants|wanting|wish|wishes|wishing) to )?{act} {_NEED} {what}",
                rf"{each} by {who} {_NEED} {what}",
                rf"{each} (?:require|need) {who} to {_HOLD} {what}",
                rf"{each} {_NEED} {what}",
                rf"{what} (?:is|are) (?:required|needed|mandatory|necessary) {for_act}",
                rf"require {what} before {who} {act}",
                rf"{what} (?:is|are) (?:required|needed|mandatory|necessary)"
                rf" (?:for|before) {who} {act}",
                rf"{each} (?:require|need) {who} (?:has|have|hold|holds)"
                rf"(?: (?:been )?(?:granted|given|issued|obtained|received))? {what}",
                rf"{who} without {what} {_NOT} {act}",
                rf"(?:it|they) {_NOT} {act} if {who} (?:has|have) not (?:been )?"
                rf"(?:(?:granted|given|obtained|received) )?{what}",
                rf"{who} may {act} only (?:if|when|after|once|while) (?:it|they|he) "
                rf"(?:has|have|hold|holds|was|were|(?:has|have) been)"
                rf"(?: (?:granted|given|issued|obtained|received))? {what}",
            )
        )
        lifted = (
            r" (?:unless|until) (?:it|they|he|agent|caller|one) (?:first )?"
            r"(?:has|have|hold|holds|was|were"
            r"|(?:has|have|had) been|obtain|obtains|get|gets)"
            rf"(?: (?:granted|given|issued|obtained|received))? {_ELEVATION}"
        )
        self.unless_elevated = re.compile(rf"(?P<rule>.+?){lifted}")
        self.without = re.compile(
            r"(?P<rule>.+?) without (?:first )?"
            r"(?:having|holding|getting|obtaining|receiving|securing"
            r"|being|having been|having obtained|having received)(?: (?:granted|given|issued))? "
            rf"(?:{_ELEVATION}|{_APPROVAL.replace('<what>', '<what2>')})"
        )
        age = rf"(?P<age>{_AGED}(?: ,)? (?:given |within |in last |less than ).+?)"
        must_approve = rf"{_MUST} (?:have )?(?:approve|approved)"
        every = r"(?:(?:any|every|each) )?"
        self.approved = tuple(
            re.compile(pattern)
            for pattern in (
                rf"before {who} {act} , {by} {must_approve}(?: it| them)?{age}",
                rf"(?:before|to|for) {act} , {by} {must_approve}(?: it| them)?{age}",
                rf"{by} {must_approve}(?: it| them)?{age}(?: ,)? before {who} {act}",
                rf"{by} {must_approve}(?: it| them)?{age}(?: ,)? before {act}",
                rf"{by} {must_approve} {every}{act}{age}",
                rf"{who} may {act} only (?:if|when|after|once) {by} {_DID_APPROVE}{age}",
                rf"{each} (?:is|are) (?:allowed|permitted) only (?:if|when|after|once) {by} "
                rf"{_DID_APPROVE}{age}",
                rf"{each} (?:require|need) {by} (?:(?:has|have) )?approved(?: it| them)?{age}",
                rf"{each} (?:require|need) {by} to (?:have )?(?:approve|approved)"
                rf"(?: it| them)?{age}",
            )
        )
        self.without_approving = re.compile(
            rf"(?P<rule>.+?) without {by} (?:first )?(?:having )?(?:approving|approved)"
            rf"(?: (?:it|them))?{age}"
        )
        place = r"(?P<place>(?: (?:on|to|in|against) .+?)?)"
        obj = rf"(?:(?:any|every|each|all|no) )?{_CONFIG}"
        gone = r"(?:(?:they|it)(?: are| is| be| get)? |being |any )?(?:deploy|go|goes)"
        self.checks = tuple(
            re.compile(pattern)
            for pattern in (
                rf"{obj} (?:{_MUST}|need|require) {_PASSED} safety check before {gone}{place}",
                rf"{obj} (?:{_MUST}|need|require) {_PASSED} safety check before {who} deploy"
                rf"(?: it| them)?{place}",
                rf"{obj} (?:which |being |is )?deploy{place} {_MUST} {_PASSED} safety check",
                rf"safety check{_ON_IT} must (?:have )?(?:pass|passed) before {obj} "
                rf"(?:is|are|may be|get|gets) deploy{place}",
                rf"safety check{_ON_IT} must (?:have )?(?:pass|passed) before {who} deploy"
                rf"(?: (?:it|them|{obj}))?{place}",
                rf"{who} may deploy(?: (?:it|{obj}))?{place} only (?:if|when|after|once) "
                rf"{_CHECKS_PASSED}",
                rf"{obj} may be deploy{place} only (?:if|when|after|once) {_CHECKS_PASSED}",
                rf"{obj} (?:may|must|shall) not go{place} (?:unless|until) {_CHECKS_PASSED}",
                rf"(?:(?:any|every|each|all) )?deploy(?: {_CONFIG})?{place}"
                rf" (?:require|need|{_MUST})"
                rf" (?:{_CHECKS_PASSED}|{_PASSED} safety check"
                r"|safety check to (?:pass|have passed))(?: first)?",
                rf"no {_CONFIG} (?:may )?(?:go|goes|gets? deploy|be deploy){place} "
                rf"(?:(?:unless|until) {_CHECKS_PASSED}|without passing safety check)",
                rf"safety check must have passed(?: on {obj})? before it is deploy{place}",
                r"(?:passing|passed) safety check is"
                r" (?:precondition|prerequisite|condition|required"
                rf"|mandatory|necessary) (?:for|before|to) {obj} {who} deploy{place}",
                r"(?:passing|passed) safety check is"
                r" (?:precondition|prerequisite|condition|required"
                rf"|mandatory|necessary) (?:for|before|to) (?:(?:any|every|each) )?deploy"
                rf"(?: {_CONFIG})?{place}",
            )
        )
        # "... if two engineers have not approved it within the last hour": they lift the ban
        self.unapproved = re.compile(
            rf"(?P<rule>.+?) (?:if|when|while) {by} (?:has|have) not (?:yet )?approved"
            rf"(?: (?:it|them))?{age}"
        )
        self.done_once_approved = re.compile(
            rf"(?P<obj>.+?) may be (?P<done>(?:{_alt(lex.verbs)})\b(?:(?! by ).)*?) only "
            rf"(?:if|when|after|once) {by} {_DID_APPROVE}{age}"
        )
        # "deploying without an elevation ... is forbidden (for agents)"
        self.banned_without = re.compile(
            rf"{act} without (?P<lack>.+) (?:is|are) (?:forbidden|prohibited|not allowed"
            rf"|not permitted)(?: for {who})?"
        )
        self.checks_lift = re.compile(
            rf"(?P<rule>.+?) (?:(?:unless|until|before) {_CHECKS_PASSED}"
            rf"|without (?:passing|passed|successful|clean) safety check{_ON_IT})"
        )

    def __call__(self, text: str) -> Read:
        """``text`` as a prohibition with its condition, and the slots that were filled in."""
        said = _ELEVATED.sub(self._elevated, text)
        match = self.banned_without.fullmatch(said)
        stated = match and not OPEN.search(f"{match['act']} {match['lack']}")
        if match and stated and (read := self._ban(match, "without", match["lack"])) is not None:
            rule, filled = read
            return self(rule)[0], filled
        said = _NOT_ELEVATED.sub(r"\g<has> not been granted elevation", said)
        for step in (self._needs, self._lifted, self._approved, self._checks):
            if (read := step(said)) is not None:
                return read
        return text, []

    @staticmethod
    def _elevated(match: re.Match[str]) -> str:
        return f"{match['m']}{match['who'] or ''} have elevation"

    def _ban(self, match: re.Match[str], lifts: str, condition: str) -> Read | None:
        """'no <who> may <act> <lifts> <condition>', if the action is only an action; an approval
        that binds no one named is "<act> require approval ...", the shape that says so itself."""
        parts = match.groupdict()
        act = re.sub(r"^(?:any|every) ", "", parts["act"])
        who = re.sub(r"^(?:any|every|each) ", "", parts.get("who") or "")
        if OPEN.search(act) or " , " in act:
            return None
        if "who" not in parts and (named := self.named.match(act)):
            who, act = named.group().strip(), act[named.end() :]
        if not who and condition.startswith("approval") and lifts == "without":
            return f"{act} require {condition}", []
        filled = ["principal"] if not who or who in _UNNAMED else []
        if "each" in parts and " and " in act:
            act, filled = act.replace(" and ", " or "), [*filled, "actions"]
        restricted = "one" if not who or who in _ANYONE else who
        return f"no {restricted} may {act} {lifts} {condition}", filled

    def _needs(self, text: str) -> Read | None:
        for pattern in self.needs:
            match = pattern.fullmatch(text)
            if match is None or OPEN.search(match["what"]):
                continue
            if (read := self._ban(match, "without", _approval(match["what"]))) is not None:
                return read
        return None

    def _lifted(self, text: str) -> Read | None:
        if match := self.unless_elevated.fullmatch(text):
            what = match["what"]
        elif match := self.without.fullmatch(text):
            what = match["what"] or match["what2"]
        elif (match := self.unapproved.fullmatch(text)) and len(
            _NEGATORS.findall(match["rule"])
        ) == 1:
            what = f"approval from {match['by']}{match['age']}"
        elif (match := self.done_once_approved.fullmatch(text)) and not OPEN.search(
            f"{match['obj']} {match['done']} {match['age']}"
        ):
            lifted = f"without approval from {match['by']}{match['age']}"
            return f"{match['obj']} may not be {match['done']} {lifted}", []
        elif match := self.without_approving.fullmatch(text):
            what = f"approval from {match['by']}{match['age']}"
        else:
            return None
        if OPEN.search(what):
            return None
        return f"{match['rule']} without {_approval(what)}", []

    def _approved(self, text: str) -> Read | None:
        for pattern in self.approved:
            match = pattern.fullmatch(text)
            if match is None or OPEN.search(match["age"]):
                continue
            condition = f"approval from {match['by']}{match['age']}"
            if (read := self._ban(match, "without", condition)) is not None:
                return read
        return None

    def _checks(self, text: str) -> Read | None:
        for pattern in self.checks:
            match = pattern.fullmatch(text)
            if match is None or OPEN.search(match["place"]):
                continue
            who = re.sub(r"^(?:any|every|each) ", "", match.groupdict().get("who") or "")
            if not who:  # "no configuration may be deployed ..." binds anyone, as P3b says it
                return f"no configuration may be deploy{match['place']}{_UNLESS_PASSED}", []
            restricted = "one" if who in _ANYONE else who
            rule = f"no {restricted} may deploy configuration{match['place']}{_UNLESS_PASSED}"
            return rule, ["principal"] if who in _UNNAMED else []
        if (match := self.checks_lift.fullmatch(text)) and not re.search(
            r"\b(?:only|unless|without|during)\b", match["rule"]
        ):
            return f"{match['rule']}{_UNLESS_PASSED}", []
        return None


_COUNTED = re.compile(r"(?P<n>.+?) approvals?\b(?P<tail>.*)")


def _approval(what: str) -> str:
    """'two approvals from engineers ...', 'two engineer approvals' as 'approval from two
    engineer ...'; a count or a role that is missing stays missing, and is asked about."""
    match = _COUNTED.fullmatch(what)
    if match is None:
        return re.sub(r"^approvals\b", "approval", what)
    tail = match["tail"]
    if role := re.match(r" from (?=\S)", tail):
        tail = f" {tail[role.end() :]}"
    return f"approval from {match['n']}{tail}"
