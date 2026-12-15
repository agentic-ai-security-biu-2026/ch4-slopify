"""Why an action phrase is not an action, when the words can tell: never a guess at what it is.

Three cases, tried in order by ``SlotReader._unknown`` (``phrases.py``):

- a qualifier on a known action ("reset a password for executives", "delete an inactive
  account", "refunds over 500 dollars"): the extra words pick out some calls of a tool by their
  arguments, and rules cover whole tools, not argument values;
- a word form the policy set's vocabulary does not declare ("truncating" for "truncate",
  "pipelines" for an object "pipeline" written irregularly): the form is named, and how to
  declare it (``forms:`` in vocabulary.yaml) or write it;
- a misspelling, offered only when the corrected words are an action the vocabulary has
  ("delte a database"). A word that is merely close to a vocabulary word ("restore" and
  "restart", "lost" and "post") is not offered: it is a word the vocabulary does not have, and
  the refusal says so.
"""

import re
from collections.abc import Callable, Iterable, Sequence

Resolve = Callable[[str], list[str] | None]  # an action phrase -> its actions, or None

# words that join a qualifier to an action ("for executives", "of a VIP", "over the phone")
FUNCTION_WORDS = frozenset(
    {"to", "from", "on", "in", "of", "for", "with", "by", "over", "at", "into", "onto", "via",
     "belonging", "under", "above", "below", "s"}
)  # fmt: skip
# a limit on a value: "over 500 dollars", "more than 100 rows", "above 10000"
_VALUE_LIMIT = re.compile(
    r"\b(?:over|under|above|below|more than|less than|at least|at most|up to|exceeding|"
    r"greater than|bigger than|larger than|smaller than)\s+\$?\d"
)
# words that turn the action round ("prevented from deploying", "non production"): leaving one
# out would compile the opposite of what was written
REVERSING = frozenset(
    {"non", "not", "no", "never", "nor", "neither", "un", "anti", "without", "except", "but",
     "unless", "only", "false", "rather", "instead", "prevent", "prevents", "prevented",
     "preventing", "deny", "denied", "denies", "denying", "stop", "stops", "stopped", "stopping",
     "block", "blocks", "blocked", "blocking", "avoid", "avoids", "avoiding", "refuse", "refuses",
     "refused", "refusing", "reject", "rejected", "fail", "fails", "failed", "failing", "skip",
     "skips", "skipped", "skipping", "disable", "disabled", "disabling", "cancel", "cancelled",
     "undo", "undoing", "omit", "forbid", "forbidden", "prohibit", "prohibited", "barred",
     "refrain", "abstain", "cease", "neglect", "forget", "ignore", "ignored", "unable", "exempt",
     "excused", "free", "other", "than", "opposite", "outside", "excluding"}
)  # fmt: skip
_SUFFIXES = ("s", "es", "ed", "d", "ing")


def value_limit(said: str) -> str | None:
    """'refund over 500 dollar': a limit on an argument's value, which no rule can state."""
    limit = _VALUE_LIMIT.search(said)
    if limit is None:
        return None
    return (
        f"'{said[limit.start() :]}' limits the value of an argument of the call, and rules cover "
        "whole tools, not argument values: no rule shape can say 'over <N>'. Drop the limit (the "
        "rule then covers every such call, whatever its value), or enforce the limit in the "
        "tool or the service behind it."
    )


def qualifier(words: Sequence[str], known: frozenset[str], resolve: Resolve) -> str | None:
    """A known action with extra words that narrow it to some of its calls; ``None`` if no
    action is left once the words the vocabulary does not have are taken out."""
    keep_function = [i for i, w in enumerate(words) if w in known or w in FUNCTION_WORDS]
    keep_known = [i for i, w in enumerate(words) if w in known]
    prefixes = [list(range(n)) for n in range(len(words) - 1, 0, -1)]
    for kept in (keep_function, keep_known, *prefixes):
        if not kept or len(kept) == len(words):
            continue
        phrase = " ".join(words[i] for i in kept)
        actions = resolve(phrase)
        if not actions:
            continue
        left_out = [w for i, w in enumerate(words) if i not in kept]
        extra = " ".join(left_out)
        if REVERSING & set(left_out):
            return (
                f"'{' '.join(words)}' reads as '{phrase}' with '{extra}' added, which changes or "
                "reverses what the rule says, so it is never skipped. Name exactly the actions "
                "and tiers that are forbidden: 'No <who> may <action> on <tiers>.'"
            )
        names = ", ".join(actions)
        return (
            f"'{' '.join(words)}' reads as '{phrase}' ({names}) with '{extra}' added, which "
            "narrows it to some of its calls: who or what the call acts on, or how. Rules cover "
            "whole tools, not argument values, so which calls those words pick out is never "
            f"guessed. Leave '{extra}' out only if the rule is meant to cover every {names} "
            "call; otherwise enforce the narrower limit in the tool itself."
        )
    return None


def _stems(word: str) -> Iterable[str]:
    """The words ``word`` may be a regular form of: 'truncating' -> 'truncat', 'truncate' ..."""
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) > len(suffix) + 2:
            base = word[: -len(suffix)]
            yield base
            yield f"{base}e"  # truncating -> truncate, voided -> voide (harmless)
            if len(base) > 2 and base[-1] == base[-2]:
                yield base[:-1]  # dropping -> drop
    if word.endswith("ies"):
        yield f"{word[:-3]}y"
    if word.endswith("ied"):
        yield f"{word[:-3]}y"


def form_of(words: Sequence[str], vocabulary: frozenset[str], resolve: Resolve) -> str | None:
    """A word that is a regular form of a verb or object of the vocabulary, which the
    vocabulary does not declare, and with which the phrase would be an action."""
    for index, word in enumerate(words):
        if word in vocabulary:
            continue
        for stem in dict.fromkeys(_stems(word)):
            if stem not in vocabulary or stem == word:
                continue
            fixed = [*words[:index], stem, *words[index + 1 :]]
            if resolve(" ".join(fixed)):
                return (
                    f"'{word}' looks like a form of '{stem}', which this policy set's "
                    f"vocabulary does not declare, so it is not read as '{stem}'. Write "
                    f"'{stem}', or declare the form in vocabulary.yaml beside tools.yaml "
                    f"(forms: {{{stem}: [{word}]}})."
                )
    return None


def spelling_fix(
    words: Sequence[str], pairs: Sequence[tuple[str, str]], resolve: Resolve
) -> list[tuple[str, str]]:
    """The typo pairs to offer: all of them if the corrected phrase is an action, else none."""
    if not pairs:
        return []
    meant = dict(pairs)
    fixed = " ".join(meant.get(w, w) for w in words)
    return list(pairs) if resolve(fixed) else []


def outside_vocabulary(words: Sequence[str], known: frozenset[str], skip: Iterable[str]) -> str:
    """'The words 'restore', 'snapshot' are not in this policy set's vocabulary ...'; '' if none."""
    left = set(skip)
    outside = [w for w in dict.fromkeys(words) if w not in known and w not in left]
    if not outside:
        return ""
    quoted = ", ".join(f"'{w}'" for w in outside)
    one = len(outside) == 1
    return (
        f"{'The word' if one else 'The words'} {quoted} {'is' if one else 'are'} not in this "
        "policy set's vocabulary (vocabulary.yaml beside tools.yaml), and no spelling of a "
        "vocabulary word is guessed. Name an action group or tool the catalog has, or add the "
        "phrase to the vocabulary with the action it means."
    )
