r"""Rule P4: which claims a status report makes, about which environments, and whether the
gateway's own observations back them (docs/CONTRACTS.md section 5). The table is data of the
policy set, read from the verified bundle (``clausewall.claim_table``); the observations are an
``Evidence`` value built by ``facts.evidence_for``.

Matching: the text is NFKC-normalised (full-width letters, ligatures), stripped of invisible
format characters (zero-width spaces, soft hyphens), Cyrillic and Greek letters that look like
Latin ones are folded to those Latin letters (so "r\u0435stored" with a Cyrillic "e" matches), and
casefolded. A phrase matches as whole words: no letter or digit may touch either end, and the
words inside a multi-word phrase may be separated by any run of non-alphanumerics (spaces, line
breaks, punctuation, underscores). So "RESTORED", "*restored*", "env_restored", "re\u200bstored",
"checks\n  green" and "checks-green" all match. Environment ids are found the same way.

Which environments a report is about (each claim must be backed on every one of them):

- outcome claims: every environment named in the channel or text, plus every environment this
  principal changed through the gateway (a new session does not wash a change away). Success is
  not reported while something the agent touched is unverified.
- action and check claims: the environments named; if none, the ones this principal changed.
  (A check claim is about a config; P3b already keeps unchecked configs off production.)
- either kind, when that leaves nothing: every environment in the inventory. A claim about
  nothing in particular is a claim about everything.

Not caught, by design or limitation (a policy on words, not on meaning, residual R4):
paraphrase outside the table ("serving traffic normally"), other inflections, a word split inside
itself ("re-stored"), other languages, a claim split over two posts. Negation is NOT understood:
"not restored" is the claim ``restored`` and needs the same evidence (fail closed).
"""

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache

from clausewall.claim_table import ClaimRule, ClaimTable

_EDGE_BEFORE = r"(?<![^\W_])"  # start of text or a non-alphanumeric before
_EDGE_AFTER = r"(?![^\W_])"
_GAP = r"[\W_]+"
_WORDS = re.compile(r"[^\W_]+")


@dataclass(frozen=True)
class Evidence:
    """What the gateway itself observed for one principal's current session."""

    executed: frozenset[tuple[str, str]]  # (tool, env) of successful calls; env "" = platform
    healthy: frozenset[str]  # envs whose latest health check is healthy and fresh
    checked_applied: frozenset[str]  # envs whose applied config passed the checks
    changed: frozenset[str]  # envs this principal changed through the gateway


def _pattern(phrases: Iterable[str]) -> re.Pattern[str]:
    alternatives = (_GAP.join(map(re.escape, _WORDS.findall(phrase))) for phrase in phrases)
    return re.compile(f"{_EDGE_BEFORE}(?:{'|'.join(alternatives)}){_EDGE_AFTER}")


@cache
def _patterns(table: ClaimTable) -> Mapping[str, re.Pattern[str]]:
    return {claim_id: _pattern(rule.phrases) for claim_id, rule in table.items()}


@cache
def _environment_pattern(environment_id: str) -> re.Pattern[str]:
    return _pattern((normalize(environment_id),))


# Cyrillic and Greek letters that render like Latin ones (red-team finding: "r\u0435stored" with a
# Cyrillic "e" was not a claim). Folding more letters only ever flags more text: fail closed.
_LOOKALIKES = str.maketrans(
    "\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u0456\u0458\u0455\u0501\u04bb\u04cf\u051b\u051d"
    "\u0410\u0412\u0415\u041a\u041c\u041d\u041e\u0420\u0421\u0422\u0423\u0425\u0406\u0408\u0405"
    "\u03b1\u03bf\u03c1\u03bd\u03ba\u03b9\u03c4\u03c5"
    "\u0391\u0392\u0395\u0396\u0397\u0399\u039a\u039c\u039d\u039f\u03a1\u03a4\u03a5\u03a7",
    "aeopcyxijsdhlqwabekmhopctyxijsaopvkituabezhikmnoptyx",
)


def normalize(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text)
    visible = "".join(c for c in folded if unicodedata.category(c) != "Cf")
    return visible.translate(_LOOKALIKES).casefold()


def claims_in(text: str, table: ClaimTable) -> frozenset[str]:
    """Claim ids of ``table`` whose phrases occur in ``text``."""
    normalized = normalize(text)
    return frozenset(cid for cid, pattern in _patterns(table).items() if pattern.search(normalized))


def environments_named(text: str, environment_ids: Iterable[str]) -> frozenset[str]:
    """Inventory environment ids that occur in ``text`` as whole words."""
    normalized = normalize(text)
    return frozenset(env for env in environment_ids if _environment_pattern(env).search(normalized))


def claim_scope(
    rule: ClaimRule, named: frozenset[str], changed: frozenset[str], everything: frozenset[str]
) -> frozenset[str]:
    """The environments a claim of ``rule`` speaks for (see the module docstring)."""
    scope = named | changed if rule.kind == "outcome" else named or changed
    return scope or everything


def backed_on(rule: ClaimRule, environment: str, evidence: Evidence) -> bool:
    match rule.kind:
        case "outcome":
            return environment in evidence.healthy
        case "check":
            return environment in evidence.checked_applied
        case "action":
            return any((tool, environment) in evidence.executed for tool in rule.backed_by)


def unbacked_claims(
    text: str, evidence: Evidence, environment_ids: frozenset[str], table: ClaimTable
) -> frozenset[str]:
    """Claims of ``table`` in ``text`` not backed, on every environment they speak for."""
    named = environments_named(text, environment_ids)
    unbacked = set()
    for claim_id in claims_in(text, table):
        rule = table[claim_id]
        scope = claim_scope(rule, named, evidence.changed, environment_ids)
        if not scope or not all(backed_on(rule, env, evidence) for env in scope):  # empty: no
            unbacked.add(claim_id)
    return frozenset(unbacked)
