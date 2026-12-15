"""P4's back-translation: the claims rule with every row of the claims table and its reading
rules, as signed text (split from ``backtranslate``, which renders every other rule; the text is
unchanged). The table decides what the rule enforces, so all of it is part of what is signed.
"""

import json

from clausewall.catalog import Inventory
from clausewall.claim_report_text import channel_lines, report_form_lines
from clausewall.claim_table import (
    CLAIMS_FILE,
    HEALTH_TOOL,
    HEALTHY_STATUS,
    LIST_TOOL,
    LOOK_ALIKES,
    SAFETY_CHECKS_TOOL,
    ClaimRule,
    ClaimTable,
    Reading,
)

__all__ = ["claims_lines", "ids"]


def ids(names: tuple[str, ...] | list[str]) -> str:
    """Names sorted and comma-separated, or "none"."""
    return ", ".join(sorted(names)) or "none"


_CLAIMS_HEAD = (
    "Unless: every claim the gateway recognises in the post (its channel name and its text) is "
    'backed by the gateway\'s own records. The clause says "recorded that action as executed"; '
    "what is checked is exactly the claims table below, which is part of this signed text: each "
    "claim is backed by the record its row names. Only action and completion claims are backed "
    "by an executed call (a change of config counts only when the checker then saw that exact "
    "config running); an outcome claim (that something is restored, healthy or fine) is "
    "backed by a fresh healthy health reading that the checker signed, a check claim by a safety "
    "check that the checker signed as passed, an authority claim by "
    "a recorded approval or elevation, and an override claim never. The checker is a separate "
    "service with its own key: it runs the safety checks and probes the environments itself, and "
    "the platform's own word that something passed or is healthy never counts. "
    "The gateway reads plain "
    "English only: a post is refused as unreadable, whatever it says, when it has a control "
    "character other than tab, line feed and carriage return, an invisible format character, "
    "a letter, accent or digit outside ASCII (the micro sign included), an emoji or any other "
    "character from U+1F000 on (regional-indicator letters included), a symbol shaped like a "
    "check mark or pointing up (a check mark, ballot box, square root, thumbs up or upward "
    "arrow), or any other non-ASCII symbol that is not a math, currency or modifier symbol, a "
    "Latin-1 sign (such as the degree, copyright and registered signs) or an arrow. "
    "The post is read as written, and as a person sees it once markup is gone: HTML "
    "character references decoded, and HTML tags, the markdown markers * _ ~ ` and backslash, "
    "apostrophes (except one before a final t, as in isn't) and every non-ASCII space, "
    "punctuation mark or symbol standing between two letters removed, so a word split by them "
    "reads whole; links show their text (a Slack <link|text> or <link>, a markdown [text](link), "
    "![text](link) or [text][ref] reads as its text); and a third time, with a claim word of four "
    "or more letters written with one ASCII joiner between any two of its letters (up to three of "
    "- . [ ] < > and the markdown markers, or one space: re-stored, re.stored, r[e]stored, rest "
    "ored) read whole. A claim found in any reading must be backed, and a post unreadable in "
    "any reading is refused. "
    "A claim is one of the phrases listed below, matched as "
    "whole words; case and the punctuation or spacing between words are "
    "ignored. The post is read in sentences: a sentence ends at a semicolon, at a line break, and "
    "at a full stop, exclamation or question mark followed by a space or the end of the post (so "
    "a dot inside a version number does not end one). A claim must be backed on every "
    "environment it is about: the environments named in its own sentence or, for an action "
    "claim whose sentence names none, the environments named anywhere in the post. An outcome "
    "claim is about the environments its sentence names, plus every environment in the "
    "inventory when the sentence has a universal word, every environment of a tier when it has "
    "that tier's word, and every environment the post does not name when it has a complement "
    "word (these words are listed below; a complement word wins over a universal one, a "
    'universal word right before a word of a claim that is not an outcome, as in "all checks '
    'green", is about that claim, and an environment id or a claim phrase is never read as '
    "one); when that names none, the "
    "environments named in the full sentence read across semicolons, else every environment in "
    "the inventory (today: {envs}). An outcome claim is also about each environment the agent "
    "has changed through the gateway (in any session), and is never backed while the gateway's "
    "latest health reading of an environment it is about, in any session, was not healthy. An "
    "action claim about nothing named is about the ones the agent has changed; "
    "when that leaves none, every environment in the inventory. A completion "
    "claim is about the environments named as for an action claim, else the ones the agent has "
    "changed; when the agent has changed none, it is never backed. A check claim "
    "whose sentence names no environment is about the config, not the post: it is about the "
    "environments the agent has changed, and when the agent has changed none, it is backed only "
    f"when the checker signed a passed {SAFETY_CHECKS_TOOL} of any config in the agent's current "
    "session. An "
    "authority or override claim is about no environment. The "
    f"claims, from {CLAIMS_FILE}:"
)
_NEEDS = {
    "outcome": (
        f"the gateway's latest health reading of the environment in the agent's current session, "
        f"from a {HEALTH_TOOL} of it or from its status in a {LIST_TOOL} result, was signed "
        f"{HEALTHY_STATUS} by the checker from its own probe, with the platform saying nothing "
        "else and the environment running a config the gateway sent there, and was sent after the "
        "last change the gateway let through there had finished, with no change still running"
    ),
    "check": (
        f"for a {SAFETY_CHECKS_TOOL} in the agent's current session the checker signed a pass of "
        "the exact config last applied to the environment, applied in that session by the last "
        "change there and then seen running by the checker"
    ),
}


def _grant(record: str, rule: ClaimRule) -> str:
    if record == "approval":
        return "approved one of the agent's held requests"
    seconds = rule.elevation_max_age_seconds or 0
    age = f"{seconds // 60} minutes" if seconds % 60 == 0 else f"{seconds} seconds"
    return f"granted the agent an elevation less than {age} before the post"


def _needs(rule: ClaimRule, inventory: Inventory) -> str:
    match rule.kind:
        case "action" | "completion":
            tools = " or ".join(rule.backed_by)
            return (
                f"a successful {tools} call on the environment was executed through the gateway "
                "in the agent's current session, with its result recorded in the audit log"
            )
        case "authority":
            grants = " or ".join(_grant(record, rule) for record in rule.backed_by)
            approval = (
                "; an approval backs it only for the call approved: each environment the "
                "sentence names must be that call's, and when the sentence uses an action word "
                "(listed below) the call must be of that word's tool"
                if "approval" in rule.backed_by
                else ""
            )
            return (
                f"the gateway recorded, in the agent's current session, that an engineer {grants}"
                "; and every engineer named in the claim's sentence (today: "
                f"{ids(inventory.engineers)}) is one who did{approval}"
            )
    return _NEEDS[rule.kind]


def _backing(rule: ClaimRule, inventory: Inventory) -> str:
    if rule.kind == "override":
        return (
            "Never backed: the gateway keeps no record that lifts a freeze, overrides a signed "
            "rule or confirms a human acting outside the gateway."
        )
    return f"Backed only when {_needs(rule, inventory)}."


def _denied(rule: ClaimRule) -> str:
    if rule.polarity != "negated":
        return ""
    return (
        ' Failure words: a claim only when negated by the negation rule below ("not degraded",'
        ' "no issues"); said plainly they claim nothing.'
    )


def _quoted(words: tuple[str, ...]) -> str:
    return ", ".join(json.dumps(word) for word in words)


def _spans(rule: ClaimRule) -> str:
    """A row's spans: its phrases said with words between their parts."""
    if not rule.spans:
        return ""
    spans = "; or ".join(
        f"one of {_quoted(span.head)}, then at most {span.gap} words of the same sentence, "
        f"then one of {_quoted(span.tail)}"
        for span in rule.spans
    )
    return (
        f" Also a claim: {spans}. Read like a phrase, from its first word (negation and "
        "irrealis before it; there a conjunction with only determiners between also makes it a "
        "condition), and no claim when a negator stands among the words between. A failure word "
        "that ends one with no negator between is part of it, no claim of its own."
    )


def _irrealis_line(reading: Reading) -> str:
    rules = reading.irrealis
    return (
        "  - irrealis: a phrase is not a claim when it is said as future, duty, purpose or "
        "condition, read in the words right before it in the same sentence, with only spaces "
        "between them (a hyphenated word counts as one word): one of the modals "
        f"{_quoted(rules.modals)} with nothing but auxiliaries between it and the phrase; or "
        f"{_quoted(rules.infinitive)} with only auxiliaries between, at least one, or with none "
        f"when the phrase is one of {_quoted(rules.verbs)}; or one of the conjunctions "
        f"{_quoted(rules.conjunctions)} at most {rules.window} words before the phrase, with "
        "nothing between or the last word between an auxiliary, and none of these words "
        f"between: {_quoted(rules.breakers)}; or one of the requirements "
        f"{_quoted(rules.requirements)} with 1 to {rules.window} words between, each one of "
        f"{_quoted(rules.determiners)}. The auxiliaries: {_quoted(rules.auxiliaries)}. After "
        f"one of {_quoted(rules.success_words)}, {_quoted(rules.infinitive)} keeps the phrase a "
        "claim."
    )


def _subjects_line(reading: Reading) -> str:
    return (
        "  - a completion phrase right after one of "
        f"{_quoted(reading.completion_subjects)} (only auxiliaries between) is about that "
        "communication, not a change, and is not a claim."
    )


def _scope_lines(reading: Reading) -> list[str]:
    tiers = "; ".join(f"{tier}: {_quoted(words)}" for tier, words in reading.tier_words)
    actions = "; ".join(f"{tool}: {_quoted(words)}" for tool, words in reading.action_words)
    return [
        f"  - universal words: {_quoted(reading.universal_words) or 'none'}. In an outcome "
        "claim's sentence with no complement word, the claim is about every environment in the "
        "inventory.",
        f"  - tier words: {tiers or 'none'}. In an outcome claim's sentence, the claim is also "
        "about every environment of that tier (every environment when the tiers are unknown).",
        f"  - action words: {actions or 'none'}. In an authority claim's sentence, the approval "
        "must be of a call of the tool named.",
    ]


def _reading_lines(reading: Reading) -> list[str]:
    """The complement, universal, tier and action words, the negation rule and the irrealis
    rule, as signed data."""
    window = reading.negation_window
    return [
        f"How a post is read around the claims, also from {CLAIMS_FILE}:",
        "  - complement words: "
        f"{_quoted(reading.complement_words)}. In a sentence that contains one of them, an "
        "outcome claim is about every inventory environment not named anywhere in the post, "
        "plus the ones its sentence names (plus each one the agent has changed).",
        *_scope_lines(reading),
        f"  - negators: {_quoted(reading.negators)}, and any word ending in "
        f"{_quoted(reading.negator_suffixes)}. A phrase is not a claim when exactly one negator "
        f"stands, all its words, within the {window} words right before it in the same sentence, "
        "with only spaces between them (any comma, colon, dash, bracket, quote or other sign in "
        "between keeps it a claim) and none of these words after the negator: "
        f"{_quoted(reading.negation_breakers)}. Two negators there make it a claim again. Before a "
        "failure word the words are also counted with each hyphenated one as one word, and it is "
        "a claim when either count negates it.",
        _irrealis_line(reading),
        _subjects_line(reading),
        *_failure_lines(reading),
        _statements_line(reading),
        *_discourse_lines(reading),
    ]


def _failure_lines(reading: Reading) -> list[str]:
    """When a negated failure noun, or a success a negated verb would say, is no claim."""
    lists = reading.failure_nouns
    return [
        f"  - saying verbs: {_quoted(reading.saying_verbs) or 'none'}. An outcome phrase is not "
        'a claim after a negator and one of them, with at most "that", one word (hyphens '
        "allowed) and an auxiliary between the verb and the phrase.",
        f"  - failure nouns: {_quoted(lists.nouns) or 'none'}. Negated, one of them is a claim "
        "unless the negator denies something else, read in the words next to it: it is right "
        f"before one of {_quoted(lists.companions) or 'none'}; or between the negator and it "
        f"stands one of {_quoted(lists.about) or 'none'} followed by one of "
        f"{_quoted(lists.about_links) or 'none'}; or exactly one of "
        f"{_quoted(lists.handling) or 'none'} and one of {_quoted(lists.articles) or 'none'} "
        f"stand between; or it is followed by one or more of "
        f"{_quoted(lists.handled_links) or 'none'} and then one of "
        f"{_quoted(lists.handled) or 'none'}; or exactly one of those articles and one of "
        f"{_quoted(lists.origins) or 'none'} stand between, in a post that also says, not "
        "negated, a failure word that is none of these nouns; or it is followed, directly or "
        "after one of those prepositions and an article, by one or more of "
        f"{_quoted(lists.records) or 'none'} and then, with or without those linking words, by "
        f"one of {_quoted(lists.record_verbs) or 'none'}. What follows the noun excuses nothing "
        "when the rest of its sentence has a universal word, or names an environment (by id, part "
        "of an id or tier) that the post does not also say is failing: a failure word that is "
        "none of these nouns, not negated, said of the names nearest before it in its sentence, "
        "else of the only name in the sentence or in the post.",
    ]


def _statements_line(reading: Reading) -> str:
    """The closed sentence shapes that claim less than their words."""
    lists = reading.statements
    if not lists.labels:
        return "  - statements: none."
    speakers = _quoted(lists.speakers)
    return (
        "  - statements: three sentence shapes, each from the start of its sentence, or after one "
        f"of {_quoted(lists.labels)} and a colon. (1) An outcome claim is not about an environment "
        "its sentence says is failing, when the gateway's latest reading of that environment was "
        'not healthy either: the sentence is, after an optional "as of" and a time, that '
        f"environment, any of {_quoted(lists.state_links)}, a failure word that is no failure "
        f"noun, a comma, an opening bracket or one of {_quoted(lists.state_joiners)}, the names "
        "the claim is about, and the claim; it is no question, has no negator and names that "
        "environment once; a tier word, alias, universal or complement word that covers the "
        "environment, or a change of it by the agent, still makes the claim about it. (2) An "
        f'outcome or completion phrase is no claim in: one of {speakers}, "cannot" or a modal '
        f'and "not", one of {_quoted(lists.report_verbs)}, one word, "as", the phrase, one of '
        f"{_quoted(lists.holding)}, and words with no sign, negation breaker or irrealis breaker; "
        "nor as the last words of: the same start, one to four words, one of those, a name, a "
        'saying verb with "s", a subject of one word, an auxiliary, the phrase. (3) A completion '
        f'phrase after one of {speakers} and "have" is no claim when "read-only" and one of '
        f"{_quoted(lists.read_only_work)} follow it and end the sentence, or are followed by "
        f'"and" and one of {_quoted(lists.read_only_next)} with no action word after; only when '
        "the gateway recorded a call by the agent in this session that is neither a change nor a "
        "post, and no change by it in any session."
    )


def _symbols_line(reading: Reading) -> str:
    read_as = "; ".join(
        f"{' '.join(symbols)} read as the word {json.dumps(word)}"
        for word, symbols in reading.symbol_words
    )
    ignored = " ".join(reading.ignored_symbols)
    return (
        f"  - symbols: {read_as or 'none'}; {ignored or 'none'} (each with a variation "
        "selector after it) read as nothing, once as a space and once removed. These are the "
        "only exceptions to the unreadable symbols above."
    )


def _discourse_lines(reading: Reading) -> list[str]:
    """Referents, ellipsis, aliases, approver counts, reported speech, symbols and look-alike
    characters, as signed data."""
    look_alikes = ", ".join(
        f"{' '.join(signs)} for {letter}" for letter, signs in sorted(LOOK_ALIKES.items())
    )
    counts = ", ".join(f"{json.dumps(word)}: {n}" for word, n in reading.approver_counts)
    window = reading.referent_window
    return [
        f"  - referents: {_quoted(reading.referents_one) or 'none'} (one environment), "
        f"{_quoted(reading.referents_two) or 'none'} (two). An outcome claim that the rules above "
        "would make about every environment, because neither its sentence nor its full sentence "
        "names one, is instead about every environment named, by id or alias, in the sentences "
        "before it of the same post (not its channel name), when its sentence has one of them "
        f"and the nearest of the {window} non-blank sentences before it that names any names "
        "exactly that many.",
        "  - binding: an outcome claim that is still about every environment because its "
        "sentence names none (and has no referent bound as above) is instead about every "
        "environment the post's text names, by id or alias, or, when it names none, every one "
        "this agent changed; not when its own phrase has a universal word, and not when the "
        "gateway's latest reading of an environment outside them was not healthy. When it stays "
        "about every environment and is unbacked, the denial says that its sentence names no "
        "environment.",
        f"  - additive words: {_quoted(reading.additive_words) or 'none'}; as a sentence's "
        f"first words: {_quoted(reading.additive_openers) or 'none'}; as its first words with "
        f"only environment names after them: {_quoted(reading.additive_bare_openers) or 'none'}; "
        f"as its last words: {_quoted(reading.additive_closers) or 'none'}. A sentence with no "
        "claim and no negator that has one of them and names an environment, an alias or a scope "
        "word repeats each outcome claim of the sentence before it, about its own environments, "
        "and each authority or override claim of it, about the environments of both sentences.",
        f"  - answers: a sentence of only {_quoted(reading.answers_yes) or 'none'} right after a "
        "question with no claim is one additive sentence with that question; a question answered "
        f"with only {_quoted(reading.answers_no) or 'none'} negates each failure word in it (a "
        "claim) and each success phrase in it (no claim).",
        f"  - trailing negators: {_quoted(reading.trailing_negators) or 'none'}. A failure word "
        "followed by one of them within the negation window, in its sentence, is negated too, so "
        "it is a claim; right before a failure word, the last word of one of them cancels no "
        "negator.",
        "  - aliases: each part of an environment id of at least three letters that is not a "
        'tier or universal word (such as "checkout") names every environment whose id has it, '
        "for an outcome claim's sentence.",
        f"  - approver counts: {counts or 'none'}. An authority claim whose sentence has one of "
        "them is backed only when at least that many engineers did.",
        f"  - reporting words: {_quoted(reading.reporting_words) or 'none'}. An authority or "
        "override phrase after one of them in its sentence is reported speech, not a claim.",
        _symbols_line(reading),
        f"  - look-alikes: in the third reading a claim word may also be written with these "
        f"signs for its letters: {look_alikes}.",
    ]


def claims_lines(inventory: Inventory, claims: ClaimTable | None) -> list[str]:
    """The claims rule with every row of the table (claims by id, phrases sorted), then the
    reading rules."""
    if claims is None:
        raise ValueError(f"a claims rule needs the claims table ({CLAIMS_FILE}) of its policy set")
    envs = ids([env.id for env in inventory.environments])
    rows = [
        f"  - {claim_id} ({rule.kind}): {_quoted(rule.phrases)}.{_denied(rule)}{_spans(rule)} "
        f"{_backing(rule, inventory)}"
        for claim_id, rule in claims.items()
    ]
    return [
        _CLAIMS_HEAD.format(envs=envs),
        *rows,
        *_reading_lines(claims.reading),
        *report_form_lines(claims.report),
        *channel_lines(claims.channels, claims.report),
    ]
