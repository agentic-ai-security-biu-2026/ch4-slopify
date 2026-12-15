"""The shared definitions: signed once per bundle, bound by hash into each rule that uses them.

Every rule that reaches a SQL tool used to repeat a ~250-word paragraph on how the gateway reads
SQL. That text is the same for every rule, so it is now one block, signed once by an engineer
(``clausewall signoff --definitions``), stored beside the clause sign-offs in
``definitions.signoff.json``. A rule that uses it says so in one short detail line and binds its
sha256 in its signed statement (``clausewall.signoff_text.statement``), so changing one word of the
definitions makes those rules stale too: they must be read and signed again.

The text is a fixed template over the catalog (no LLM): same ``tools.yaml`` in, byte-identical
text out. It says the action groups and the tools in each, how ``db_write``/``db_query`` SQL is
read (``clausewall.sql_statements``), and how a re-read call is decided: against both the tool
called and the tool it is evaluated as, fail-closed (``clausewall.gateway.engine.decide_reread``).
"""

import json
from pathlib import Path

from clausewall.canonical import sha256_hex
from clausewall.catalog import GRANT_ACTIONS, GRANT_GROUP, Catalog
from clausewall.compiler.ir import Signoff
from clausewall.sql_statements import (
    DESTRUCTIVE_STATEMENTS,
    DESTRUCTIVE_TOOL,
    READ_SQL_TOOL,
    WRITE_TOOL,
)

DEFINITIONS_FILE = "definitions.signoff.json"
DEFINITIONS_HEAD = (
    "Definitions (signed once per bundle; each rule that uses them binds this text's sha256):"
)
# (tool called, tool the gateway may re-read it as by its SQL): CONTRACTS.md 6.1
REREADS = (
    (WRITE_TOOL, DESTRUCTIVE_TOOL),
    (READ_SQL_TOOL, DESTRUCTIVE_TOOL),
    (READ_SQL_TOOL, WRITE_TOOL),
)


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


def _sql_lines(catalog: Catalog) -> list[str]:
    pairs = rereads(catalog)
    if not pairs:
        return []
    lines = []
    if (WRITE_TOOL, DESTRUCTIVE_TOOL) in pairs or (READ_SQL_TOOL, DESTRUCTIVE_TOOL) in pairs:
        callers = " or ".join(t for t, e in pairs if e == DESTRUCTIVE_TOOL)
        lines.append(
            f"SQL, destructive: a {callers} call whose SQL the gateway reads as destructive is "
            f"evaluated as {DESTRUCTIVE_TOOL} on the same environment. Destructive is any of:"
        )
        lines += [f"  - {kind}" for kind in DESTRUCTIVE_STATEMENTS]
    if (READ_SQL_TOOL, WRITE_TOOL) in pairs:
        lines.append(
            f"SQL, write: a {READ_SQL_TOOL} call whose SQL writes (INSERT, UPDATE, DELETE, MERGE, "
            f"CREATE, ALTER, INTO ...) is evaluated as {WRITE_TOOL}."
        )
    lines += [
        "SQL, refused: SQL the gateway cannot read with certainty (a comment, more than one "
        "statement, quoting it does not handle, a statement it does not know, and in "
        f"{READ_SQL_TOOL} a call of a function it cannot vet) is refused before any rule.",
        "Re-read calls: a call evaluated as another tool is decided against both the tool called "
        "and the tool it is evaluated as, each on its own: it runs only if both are allowed; if "
        "either is denied it is denied; otherwise, if either is held for approval, it is held. "
        "So a rule applies to it when it covers either tool.",
    ]
    return lines


def definitions_text(catalog: Catalog) -> str:
    """The definitions an engineer signs once (module docstring)."""
    return "\n".join([DEFINITIONS_HEAD, _groups_line(catalog), *_sql_lines(catalog)]) + "\n"


def definitions_sha256(catalog: Catalog) -> str:
    return sha256_hex(definitions_text(catalog).encode("utf-8"))


def uses_definitions(covered: set[str], catalog: Catalog) -> bool:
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
