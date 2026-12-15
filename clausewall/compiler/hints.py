"""What a refusal offers as answers: the acceptable values of each slot, and the rule shapes.

``answer_hints`` is the one source of the per-slot answer lists a ``Refusal`` carries; ``clausewall
suggest`` shows the same lists to the model, so the grammar it is told about is the compiler's.
"""

from clausewall.catalog import GRANT_GROUP, Catalog, Inventory
from clausewall.compiler.ambiguity import SHAPES
from clausewall.compiler.lexicon import Lexicon

# One line, appended to the refusals that cannot point at a fix in the grammar itself.
SUGGEST_LINE = (
    'Not in English, or in other words? `clausewall suggest "<rule>"` proposes the '
    "controlled-English form, which this grammar still checks."
)


def answer_hints(
    lex: Lexicon, catalog: Catalog, inventory: Inventory
) -> dict[str, tuple[str, ...]]:
    """The acceptable answers per slot, from the core lexicon and the policy set's files."""
    raw = lex.raw
    actions = (*sorted(g for g in catalog.groups if g != GRANT_GROUP), *sorted(catalog.tools))
    tiers = (*sorted({env.tier for env in inventory.environments}), "any environment")
    return {
        "principal": ("agent", "engineer", "no one"),
        "actions": actions,
        "resource": tiers,
        "resource.tiers": tiers,
        "calendar": tuple(p for ps in raw.get("calendars", {}).values() for p in ps),
        "approvers": ("from <N> different engineers, neither of whom is the requester",),
        "approvers.role": tuple(role for role in raw["roles"] if role != "agent"),  # never approves
        "approvers.distinct": ("different engineers",),
        "approvers.exclude_requester": tuple(raw["requester_exclusion"]),
        "max_age": ("seconds", "minutes", "hours"),
        "session_bound": ("in its current session",),
        "evidence": tuple(p for ps in raw["evidence"].values() for p in ps),
        "sentence": SHAPES,
    }
