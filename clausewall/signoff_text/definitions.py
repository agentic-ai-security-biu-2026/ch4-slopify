"""The shared definitions: signed once per bundle, bound by hash into every rule.

They say what a rule's words mean on this catalog: the action groups and the tools in each; each
tool's arguments and the one that names the environment it acts on; the writes approved for
``db_write`` (``policies/statements.yaml``); what SQL ``db_query`` runs; and how a ``db_write``
evaluated as another tool is decided. An engineer signs the block once (``clausewall signoff
--definitions``); it is stored beside the clause sign-offs in ``definitions.signoff.json``, and
every rule binds its sha256 in its signed statement (``clausewall.signoff_text.statement``). So
changing a tool's arguments, or one approved statement, makes every rule stale: sign again.

The text is a fixed template over the catalog (no LLM): same files in, byte-identical text out.
"""

import json
from pathlib import Path

from clausewall.canonical import sha256_hex
from clausewall.catalog import GRANT_ACTIONS, GRANT_GROUP, Catalog, Tool
from clausewall.ir import Signoff
from clausewall.sql_statements import (
    DESTRUCTIVE_TOOL,
    READ_FUNCTIONS,
    READ_SQL_TOOL,
    WRITE_TOOL,
)

DEFINITIONS_FILE = "definitions.signoff.json"
DEFINITIONS_HEAD = "Definitions (signed once per bundle; each rule binds this text's sha256):"
# (tool called, tool the gateway may evaluate it as by its SQL): CONTRACTS.md 6.1
REREADS = ((WRITE_TOOL, DESTRUCTIVE_TOOL),)


def rereads(catalog: Catalog) -> tuple[tuple[str, str], ...]:
    """The re-reads possible on ``catalog``: both tools exist and target the same kind of
    resource (otherwise the gateway refuses the call before any rule)."""
    tools = catalog.tools
    return tuple(
        (tool, evaluated)
        for tool, evaluated in REREADS
        if tool in tools
        and evaluated in tools
        and tools[tool].resource_arg == tools[evaluated].resource_arg
    )


def _groups_line(catalog: Catalog) -> str:
    parts = []
    for group in sorted(catalog.groups):
        if group == GRANT_GROUP:
            parts.append(f"{group} = {', '.join(sorted(GRANT_ACTIONS))} (the gateway's, not tools)")
            continue
        tools = sorted(
            n for n, t in catalog.tools.items() if group in catalog.group_closure(t.group)
        )
        parents = catalog.groups.get(group) or ()
        within = f" (within {', '.join(sorted(parents))})" if parents else ""
        parts.append(f"{group}{within} = {', '.join(tools) or 'no tool'}")
    return f"Groups: {'; '.join(parts)}."


def _tool_line(name: str, tool: Tool) -> str:
    args = ", ".join(f"{arg}: {kind}" for arg, kind in sorted(tool.args.items())) or "no arguments"
    target = (
        f"the environment named by {tool.resource_arg}" if tool.resource_arg else "the platform"
    )
    return f"  - {name} ({args}) acts on {target}"


def _tool_lines(catalog: Catalog) -> list[str]:
    tools = sorted(catalog.tools.items())
    head = "Tools (a call with any other argument, or one missing, is refused):"
    return [head, *(_tool_line(name, tool) for name, tool in tools)]


def _write_lines(catalog: Catalog) -> list[str]:
    if WRITE_TOOL not in catalog.tools:
        return []
    other = "refused before any rule"
    if rereads(catalog):
        other = f"evaluated as {DESTRUCTIVE_TOOL} on the same environment"
    lines = [
        f"SQL, write: a {WRITE_TOOL} call is a plain {WRITE_TOOL} only when its SQL is one of the "
        "approved statements below, token for token, with a literal in each :slot (a word in "
        "capitals matches in any case, any other word exactly). Every other "
        f"{WRITE_TOOL} call, whatever its SQL, is {other}."
    ]
    for name, statement in sorted(catalog.statements.items()):
        lines.append(f"  - {name}: {statement.sql}")
        for slot, parameter in sorted(statement.parameters.items()):
            lines.append(f"      :{slot} is {parameter.describe()}")
    if not catalog.statements:
        lines.append("  - none is approved")
    return lines


def _sql_lines(catalog: Catalog) -> list[str]:
    lines = _write_lines(catalog)
    if READ_SQL_TOOL in catalog.tools:
        lines.append(
            f"SQL, read: a {READ_SQL_TOOL} call runs only when the gateway reads all of its SQL as "
            "one SELECT (WITH and EXPLAIN may come before it): no INTO, no locking clause, no "
            "comment, no second statement, and no function but: cast, extract, "
            f"{', '.join(sorted(READ_FUNCTIONS)).lower()}. Any other {READ_SQL_TOOL} call is "
            "refused before any rule. The gateway does not see code inside the database: a view "
            "or trigger there runs when a read or write touches it."
        )
    if rereads(catalog):
        lines.append(
            "Re-read calls: a call evaluated as another tool is decided against both the tool "
            "called and the tool it is evaluated as, each on its own: it runs only if both are "
            "allowed; if either is denied it is denied; otherwise, if either is held for "
            "approval, it is held. So a rule applies to it when it covers either tool."
        )
    return lines


def definitions_text(catalog: Catalog) -> str:
    """The definitions an engineer signs once (module docstring)."""
    lines = [DEFINITIONS_HEAD, _groups_line(catalog), *_tool_lines(catalog), *_sql_lines(catalog)]
    return "\n".join(lines) + "\n"


def definitions_sha256(catalog: Catalog) -> str:
    return sha256_hex(definitions_text(catalog).encode("utf-8"))


def covers_reread(covered: set[str], catalog: Catalog) -> bool:
    """Whether a rule covering the tools ``covered`` reaches a re-read call, by either tool."""
    return any(tool in covered or evaluated in covered for tool, evaluated in rereads(catalog))


def load_definitions_signoff(path: Path) -> Signoff | None:
    """The stored sign-off of the definitions; None when there is none yet."""
    if not path.exists():
        return None
    return Signoff.model_validate_json(path.read_bytes())


def record_definitions_signoff(path: Path, signoff: Signoff) -> None:
    data = Signoff.model_validate(signoff).model_dump(mode="json")
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
