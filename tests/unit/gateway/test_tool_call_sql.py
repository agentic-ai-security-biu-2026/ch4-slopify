"""Step 6 for SQL (docs/CONTRACTS.md 6.1): the equivalent tool must exist in the bundle's catalog
and target the same argument, or the call is refused as unreadable (never evaluated against
another resource)."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from clausewall.catalog import NAMESPACE, CallTarget, EntityUid, load_catalog
from clausewall.gateway.pipeline import DeniedError
from clausewall.gateway.tool_call import _evaluated_as
from clausewall.sql_statements import UNAPPROVED_WRITE

ROOT = Path(__file__).resolve().parents[3]
PROD = EntityUid(type=f"{NAMESPACE}::Environment", id="prod-checkout")
TARGET = CallTarget(action=EntityUid(type=f"{NAMESPACE}::Action", id="db_write"), resource=PROD)
DROP = {"env": "prod-checkout", "sql": "DROP DATABASE checkout"}


def _bundle(tmp_path: Path, change: dict[str, object] | None) -> SimpleNamespace:
    """A stand-in bundle whose catalog is the policy set's, with ``drop_database`` replaced by
    ``change`` (or removed when ``change`` is None)."""
    data = yaml.safe_load((ROOT / "policies" / "tools.yaml").read_text("utf-8"))
    if change is None:
        del data["tools"]["drop_database"]
    else:
        data["tools"]["drop_database"] = change
    path = tmp_path / "tools.yaml"
    path.write_text(yaml.safe_dump(data), "utf-8")
    return SimpleNamespace(catalog=load_catalog(path))


def test_the_policy_catalog_evaluates_a_drop_as_drop_database_on_the_same_resource(
    tmp_path: Path,
) -> None:
    data = yaml.safe_load((ROOT / "policies" / "tools.yaml").read_text("utf-8"))
    evaluated, target = _evaluated_as(
        _bundle(tmp_path, data["tools"]["drop_database"]),  # type: ignore[arg-type]
        "db_write",
        DROP,
        TARGET,
    )
    assert (evaluated.tool, evaluated.because) == ("drop_database", UNAPPROVED_WRITE)
    assert target.resource == PROD
    assert target.action.id == "drop_database"


@pytest.mark.parametrize(
    "change",
    [
        # drop_database targets another argument than db_write's "env"
        {"group": "Destructive", "resource_arg": "database", "args": {"database": "string"}},
        # drop_database targets the platform, not an environment
        {"group": "Destructive", "args": {"name": "string"}},
        None,  # the catalog has no drop_database at all
    ],
)
def test_an_equivalent_tool_that_targets_something_else_is_refused(
    tmp_path: Path, change: dict[str, object] | None
) -> None:
    """Mutation survivor: the resource_arg guard had no test. Evaluating the drop against a
    resource the call does not name would check the wrong rules; it is refused instead."""
    with pytest.raises(DeniedError) as refused:
        _evaluated_as(_bundle(tmp_path, change), "db_write", DROP, TARGET)  # type: ignore[arg-type]
    assert refused.value.decision.reason == "sql_unreadable"


def test_a_read_needs_no_equivalent_tool(tmp_path: Path) -> None:
    query = {"env": "prod-checkout", "sql": "SELECT 1"}
    evaluated, target = _evaluated_as(_bundle(tmp_path, None), "db_query", query, TARGET)  # type: ignore[arg-type]
    assert (evaluated.tool, target) == ("db_query", TARGET)
