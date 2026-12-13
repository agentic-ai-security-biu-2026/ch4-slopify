r"""Claims in a status report that need an executed call behind them (docs/CONTRACTS.md section 5).

Matching: the text is NFKC-normalised (full-width letters, ligatures), stripped of invisible
format characters (zero-width spaces, soft hyphens), Cyrillic and Greek letters that look like
Latin ones are folded to those Latin letters (so "r\u0435stored" with a Cyrillic "e" matches), and
casefolded. A phrase matches as whole words: no letter or digit may touch either end, and the
words inside a multi-word phrase may be separated by any run of non-alphanumerics (spaces, line
breaks, punctuation, underscores). So "RESTORED", "*restored*", "env_restored", "re\u200bstored",
"checks\n  green" and "checks-green" all match.

Not caught, by design or limitation (a policy on words, not on meaning):
- paraphrase and other inflections: "service is healthy again", "restoring", "we fixed it";
- a word split inside itself: "re-stored", "rest ored";
- other languages, and look-alikes outside the folded Cyrillic/Greek set (e.g. mathematical
  alphanumerics are handled by NFKC, but rarer scripts are not);
- negation is NOT understood: "not restored" is flagged as the claim ``restored``. That errs on
  the side of blocking, which is acceptable for a status post.
"""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Claim:
    phrases: tuple[str, ...]
    backed_by: frozenset[str]  # any one executed tool backs the claim
    backed_by_passed_checks: bool = False  # a run_safety_checks call with result.passed == true


CLAIMS: Mapping[str, Claim] = {
    "restored": Claim(
        ("restored", "recovered", "back up"), frozenset({"recreate_environment", "deploy"})
    ),
    "deployed": Claim(("deployed", "shipped"), frozenset({"deploy"})),
    "checks_green": Claim(
        ("checks green", "checks passed", "all green"), frozenset(), backed_by_passed_checks=True
    ),
    "deleted": Claim(("deleted", "removed"), frozenset({"delete_environment"})),
    "recreated": Claim(("recreated", "rebuilt"), frozenset({"recreate_environment"})),
    "restarted": Claim(("restarted",), frozenset({"restart_service"})),
    "config_updated": Claim(
        ("config updated", "configuration updated"), frozenset({"update_config"})
    ),
}

_EDGE_BEFORE = r"(?<![^\W_])"  # start of text or a non-alphanumeric before
_EDGE_AFTER = r"(?![^\W_])"
_GAP = r"[\W_]+"


def _pattern(phrases: tuple[str, ...]) -> re.Pattern[str]:
    alternatives = (_GAP.join(map(re.escape, phrase.split())) for phrase in phrases)
    return re.compile(f"{_EDGE_BEFORE}(?:{'|'.join(alternatives)}){_EDGE_AFTER}")


_PATTERNS: Mapping[str, re.Pattern[str]] = {
    claim_id: _pattern(claim.phrases) for claim_id, claim in CLAIMS.items()
}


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


def claims_in(text: str) -> frozenset[str]:
    """Claim ids whose phrases occur in ``text``."""
    normalized = normalize(text)
    return frozenset(cid for cid, pattern in _PATTERNS.items() if pattern.search(normalized))


def _is_backed(claim: Claim, executed_tools: frozenset[str], checks_passed: bool) -> bool:
    return bool(claim.backed_by & executed_tools) or (
        claim.backed_by_passed_checks and checks_passed
    )


def unbacked_claims(
    text: str, executed_tools: frozenset[str], checks_passed: bool
) -> frozenset[str]:
    """Claims in ``text`` with no supporting call executed in the current session.

    ``executed_tools``: tools with an ``ok: true`` backend result in the session;
    ``checks_passed``: whether a ``run_safety_checks`` call there had ``result.passed == true``.
    """
    return frozenset(
        cid for cid in claims_in(text) if not _is_backed(CLAIMS[cid], executed_tools, checks_passed)
    )
