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
- *origin*: "not", an article and one of ``origins`` ("not an internal fault"), in a post that
  also says plainly that something is failing: where the fault lies is denied.

Every list is closed: next to a word in none of them the failure word stays a claim (fail
closed: "no error whatsoever", "no outage situation"). So does any failure word that is not a
noun ("not degraded", "nothing wrong").
"""

import re
from itertools import pairwise

from clausewall.claim_failure_nouns import FailureNouns
from clausewall.claim_table import Reading
from clausewall.gateway.report_reading import live_negators

_NEXT_WORD = re.compile(r"(?:-|[^\S\n]+)([^\W_]+)")  # "error rate", "error-rate"; no other sign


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


def only_mentioned(
    text: str,
    start: int,
    end: int,
    sentence_end: int,
    before: list[str],
    reading: Reading,
    states_failure: bool,
) -> bool:
    """Whether the failure word ``text[start:end]``, negated by the words ``before`` it
    (``words_before``), is only mentioned (module docstring). ``states_failure``: the post says
    plainly that something is failing."""
    lists = reading.failure_nouns
    if text[start:end] not in lists.nouns:
        return False
    after = _words_after(text, end, sentence_end, len(lists.handled_links) + 1)
    if after and after[0] in lists.companions:
        return True
    if _handled(after, lists):
        return True
    between = before[live_negators(before, reading, failure=True)[0] + 1 :]
    if any(word in lists.about and link in lists.about_links for word, link in pairwise(between)):
        return True
    if len(between) != 2:
        return False
    if between[0] in lists.handling and between[1] in lists.articles:
        return True
    return states_failure and between[0] in lists.articles and between[1] in lists.origins
