"""`--provider fake`: an offline, deterministic stand-in for the model, to try `suggest` keyless.

It is not a translator. It looks for a few keywords (English and Hebrew) in the sentence: who
(agent, engineer), what (drop a database, delete an environment, deploy, restart a service, a
write) and where (the tiers), and proposes "No <who> may <action> on <tiers>." when it finds all
three, else declines. The proposal then goes through the same grammar check, labels and WARNING
cross-check as a real model's. It never calls a network and costs nothing.
"""

import re
from collections.abc import Mapping, Sequence

from clausewall.llm.model import END_TURN, Entry, JsonObject, ToolSpec, Turn, Usage, UserText
from clausewall.suggest.crosscheck import sentence_tiers
from clausewall.suggest.prompt import DECLINED

MODEL = "fake-offline"
_SENTENCE = re.compile(r"<sentence>(.*?)</sentence>", re.DOTALL)
_WHO = (  # (keywords, the principal as the grammar writes it)
    (("engineer", "מהנדס"), "engineer"),
    (("agent", "סוכן"), "agent"),
)
_WHAT = (  # (all of one group of keywords must appear, the vocabulary's phrase)
    ((("database", "מסד נתונים", "בסיס נתונים", "מסד"),), "drop a database"),
    ((("delete", "למחוק", "מחיקת", "מחק"), ("environment", "סביבה", "סביבת")),
     "delete an environment"),
    ((("deploy", "פריסה", "לפרוס", "פריסת"),), "deploy"),
    ((("restart", "הפעלה מחדש", "לאתחל", "אתחול"),), "restart a service"),
    ((("write", "כתיבה", "לכתוב"),), "perform a write action"),
)  # fmt: skip
_ORDER = ("production", "staging", "development")


def _has(text: str, words: Sequence[str]) -> bool:
    return any(w in text for w in words)


def _first(text: str, table: Sequence[tuple[Sequence[str], str]]) -> str | None:
    """The entry whose keyword is written first in ``text``."""
    found = [(i, name) for words, name in table for w in words if (i := text.find(w)) >= 0]
    return min(found)[1] if found else None


def propose(sentence: str) -> str:
    """The reply the offline proposer gives for ``sentence``: a ``<rule>`` element."""
    text = sentence.lower()
    who = _first(text, _WHO)
    what = next((p for groups, p in _WHAT if all(_has(text, g) for g in groups)), None)
    tiers = [t for t in _ORDER if t in sentence_tiers(sentence)]
    missing = [n for n, v in (("who", who), ("action", what), ("tier", tiers)) if not v]
    if missing:
        return f"<rule>{DECLINED}</rule>\nthe offline fake proposer found no {', '.join(missing)}"
    return f"<rule>No {who} may {what} on {' or '.join(tiers)}.</rule>"


class OfflineModel:
    """The ``clausewall.llm.model.Model`` interface; the first user text holds the sentence."""

    @property
    def provider(self) -> str:
        return "fake"

    @property
    def requested_model(self) -> str:
        return MODEL

    @property
    def settings(self) -> JsonObject:
        return {"max_tokens": 0, "offline": True}

    def turn(self, system: str, tools: Sequence[ToolSpec], conversation: Sequence[Entry]) -> Turn:
        texts = [e.text for e in conversation if isinstance(e, UserText)]
        found = _SENTENCE.search(texts[0]) if texts else None
        if found is None:  # the translation request: never the user's sentence
            reply = "(the offline fake provider does not translate)"
        elif len(texts) > 1:  # a retry after a refusal: it has no second idea
            reply = f"<rule>{DECLINED}</rule>\nthe offline fake proposer has no other proposal"
        else:
            reply = propose(found.group(1))
        return Turn(reply, (), END_TURN, Usage(), MODEL, native=_native(reply))


def _native(reply: str) -> Mapping[str, object]:
    return {"text": reply}
