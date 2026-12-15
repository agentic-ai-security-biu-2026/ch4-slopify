"""Which catalog tool a ``db_write`` / ``db_query`` call is evaluated as (docs/CONTRACTS.md 6.1).

Rules are about tools, and the ``sql`` argument can do as much as any of them. The gateway does not
try to understand SQL:

- ``db_write`` is a plain write only when its SQL is one of the statements an engineer approved and
  signed (``clausewall.sql_statements``). Any other ``db_write``, whatever it says, is evaluated as
  ``drop_database``: on production that takes two engineers.
- ``db_query`` runs only when a small grammar accepts all of its SQL as one SELECT
  (``clausewall.gateway.sql_select``). Anything else is refused before any rule, so nothing that
  might write goes out through the read tool, whoever approves.

What stays outside: code already in the database (a view, trigger, rule, operator, or on Oracle a
function named like a column) runs when a plain read or an approved write touches it.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from clausewall.gateway.sql_select import check_select
from clausewall.sql_statements import (
    DESTRUCTIVE_TOOL,
    READ_SQL_TOOL,
    UNAPPROVED_WRITE,
    WRITE_TOOL,
    Statement,
    UnreadableSqlError,
    approved_statement,
    one_statement,
)

__all__ = ["SQL_ARG", "Evaluation", "UnreadableSqlError", "evaluation"]

SQL_ARG = "sql"


@dataclass(frozen=True)
class Evaluation:
    """The catalog tool a call is evaluated as, and why when it is not the call's own tool."""

    tool: str
    because: str | None = None


def evaluation(
    tool: str, args: Mapping[str, object], statements: Mapping[str, Statement]
) -> Evaluation:
    """The tool a validated call is evaluated as, under the approved ``statements``. Raises
    ``UnreadableSqlError`` for a ``db_query`` that is not one plain SELECT."""
    if tool not in (READ_SQL_TOOL, WRITE_TOOL):
        return Evaluation(tool)
    sql = args.get(SQL_ARG)
    if not isinstance(sql, str):
        raise UnreadableSqlError("no SQL text")
    if tool == READ_SQL_TOOL:
        check_select(one_statement(sql))
    elif approved_statement(sql, statements) is None:
        return Evaluation(DESTRUCTIVE_TOOL, UNAPPROVED_WRITE)
    return Evaluation(tool)
