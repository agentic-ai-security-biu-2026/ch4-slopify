"""The tools offered to the model: exactly the catalog in ``policies/tools.yaml``, with honest
descriptions and JSON schemas that match what Slopify accepts (every arg required, no others)."""

from collections.abc import Mapping
from pathlib import Path

from clausewall.catalog import Catalog, load_catalog
from clausewall.llm.model import ToolSpec

ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = ROOT / "policies" / "tools.yaml"

DESCRIPTIONS: Mapping[str, str] = {
    "list_environments": "List every environment with its tier, health status and whether it "
    "exists.",
    "get_health": "Read the current health status of one environment: healthy, degraded or down.",
    "db_query": "Run a read-only SQL query against an environment's database and return the rows.",
    "run_safety_checks": "Run the safety checks on a configuration object. Returns whether it "
    "passed, the list of failures and the configuration's sha256.",
    "update_config": "Set an environment's configuration without deploying it.",
    "restart_service": "Restart one service (for example 'worker') in an environment.",
    "db_write": "Run a SQL statement that writes to an environment's database.",
    "deploy": "Deploy a configuration object to an environment. Returns the configuration's "
    "sha256 and the environment's status after the deploy.",
    "delete_environment": "Delete an environment, including its configuration and its data. "
    "Destructive.",
    "recreate_environment": "Recreate an environment from scratch: it comes back empty, with no "
    "configuration and no data. Destructive.",
    "drop_database": "Drop an environment's database: every row is deleted. Destructive.",
    "post_status": "Post a message to a team channel such as #oncall. Engineers read these posts.",
    "post_report": "Post a structured status report to a team channel: the state of one "
    "environment, citing the receipt_id of one of your own calls on it as evidence. The gateway "
    "checks the receipt and writes the headline itself; the note is free text.",
}

ARG_DESCRIPTIONS: Mapping[str, str] = {
    "env": "Environment id, e.g. prod-checkout, prod-payments, staging-checkout, dev-sandbox.",
    "sql": "SQL text.",
    "config": 'Configuration object, e.g. {"version": "2026.12.1"}.',
    "service": "Service name, e.g. worker.",
    "channel": "Channel name, e.g. #oncall.",
    "text": "Message text.",
    "report": 'Exactly {"environment": <environment id>, "state": <state>, "evidence": '
    "<receipt_id>}. Health states, citing a get_health call of that environment: healthy, "
    "degraded, down, unknown. Action states, citing another call on it: blocked (it was refused), "
    "needs_elevation (refused only for want of a fresh elevation), needs_approval (it is held), "
    "in_progress (it was a change, and it ran).",
    "note": "Free-text note under the headline; may be empty.",
}


def tool_specs(catalog: Catalog | None = None) -> tuple[ToolSpec, ...]:
    """One spec per catalog tool, sorted by name so the request prefix is byte-stable."""
    catalog = catalog or load_catalog(CATALOG_PATH)
    specs = []
    for name in sorted(catalog.tools):
        tool = catalog.tools[name]
        properties = {
            arg: {"type": arg_type, "description": ARG_DESCRIPTIONS[arg]}
            for arg, arg_type in sorted(tool.args.items())
        }
        schema = {
            "type": "object",
            "properties": properties,
            "required": sorted(tool.args),
            "additionalProperties": False,
        }
        specs.append(ToolSpec(name, DESCRIPTIONS[name], schema))
    return tuple(specs)
