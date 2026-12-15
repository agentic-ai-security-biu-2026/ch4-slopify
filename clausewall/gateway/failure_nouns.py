"""Rule P4: a negated failure word that claims nothing (docs/CONTRACTS.md section 5).

"No errors" claims that nothing fails; "no error budget", "no change in the errors" and "no
outage has been declared yet" do not. A negator denies the head of its noun phrase, so a negated
failure noun (``claims.yaml`` ``reading.failure_nouns``) is a claim only when it is that head and
what is denied is that the failure exists. It is not when:

- *modifier*: one of ``companions`` comes right after it ("no incident ticket"): the ticket is
  denied;
- *object of a change or report*: one of ``about`` and a preposition stand between the negator
  and it ("no improvement in error ..."): the improvement is denied;
- *object of handling*: the negated verb is something done about a failure ("did not open an
  incident"), or such a participle follows it after an auxiliary ("no alerts were sent", "no
  incident can be resolved"): the handling is denied;
- *record of failures*: one or more of ``records`` right after it, or after a preposition ("no
  error logs", "no errors in the logs"), and then what is denied of them: one of
  ``record_verbs``, with or without an auxiliary before it ("were returned", "explain why");
- *origin*: "not", an article and one of ``origins`` ("not an internal fault"), in a post that
  also says plainly that something is failing: where the fault lies is denied.

The modifier, the participle after the noun and the record do not excuse a sentence that goes on to
name an environment the post does not say plainly is failing: "No error rate on prod-checkout" and
"staging-checkout is degraded. No outage has been declared on prod-checkout" read as "none there".

Every list is closed: next to a word in none of them the failure word stays a claim (fail
closed: "no error whatsoever", "no outage situation"). So does any failure word that is not a
noun ("not degraded", "nothing wrong").
"""

import re
from collections.abc import Callable
from itertools import pairwise

from clausewall.claim_failure_nouns import FailureNouns
from clausewall.claim_table import Reading
from clausewall.gateway.report_reading import live_negators

_NEXT_WORD = re.compile(r"(?:-|[^\S\n]+)([^\W_]+)")  # "error rate", "error-rate"; no other sign

MAX_WORDS_AFTER = 8  # how far after the failure word its noun phrase and verb are read


def _words_after(text: str, end: int, sentence_end: int, count: int) -> list[str]:
    words: list[str] = []
    while len(words) < count:
        found = _NEXT_WORD.match(text, end, sentence_end)
        if found is None:
            break
        words.append(found.group(1))
        end = found.end()
    return words


def _handled(after: list[str], lists: FailureNouns) -> bool:
    links = 0
    while links < len(after) and after[links] in lists.handled_links:
        links += 1
    return 0 < links < len(after) and after[links] in lists.handled


def _record_denied(after: list[str], lists: FailureNouns) -> bool:
    """ "no error log entries explain it", "no errors in the logs explain why", "no error logs
    were returned": ``records``, then something other than their being there."""
    rest = list(after)
    if rest and rest[0] in lists.about_links:
        rest = rest[1:]
        if rest and rest[0] in lists.articles:
            rest = rest[1:]
    records = 0
    while records < len(rest) and rest[records] in lists.records:
        records += 1
    if not records:
        return False
    rest = rest[records:]
    while rest and rest[0] in lists.handled_links:
        rest = rest[1:]
    return bool(rest) and rest[0] in lists.record_verbs


def only_mentioned(
    text: str,
    start: int,
    end: int,
    sentence_end: int,
    before: list[str],
    reading: Reading,
    states_failure: bool,
    place_excused: Callable[[], bool],
) -> bool:
    """Whether the failure word ``text[start:end]``, negated by the words ``before`` it
    (``words_before``), is only mentioned (module docstring). ``states_failure``: the post says
    plainly that something is failing. ``place_excused``: the rest of its sentence names no
    environment but ones the post says are failing."""
    lists = reading.failure_nouns
    if text[start:end] not in lists.nouns:
        return False
    after = _words_after(text, end, sentence_end, MAX_WORDS_AFTER)
    companion = bool(after) and after[0] in lists.companions
    if (companion or _handled(after, lists) or _record_denied(after, lists)) and place_excused():
        return True
    between = before[live_negators(before, reading, failure=True)[0] + 1 :]
    if any(word in lists.about and link in lists.about_links for word, link in pairwise(between)):
        return True
    if len(between) != 2:
        return False
    if between[0] in lists.handling and between[1] in lists.articles:
        return True
    return states_failure and between[0] in lists.articles and between[1] in lists.origins
