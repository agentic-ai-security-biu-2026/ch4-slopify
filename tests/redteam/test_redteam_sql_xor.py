"""R5: a WHERE that joins alternatives with MySQL's ``XOR`` or ``||`` does not pin rows.
``DELETE FROM orders WHERE id = 7 AND 0 XOR 1`` reads ``(id = 7 AND 0) XOR 1``, true for every
row, and returned 200 through ``db_write`` on prod-checkout with only an elevation: the reader
split the WHERE at ``AND`` and found the pin ``id = 7``. Now ``XOR`` and any ``|`` outside
parentheses count like ``OR``, so the write is evaluated as ``drop_database``
(docs/CONTRACTS.md 6.1)."""

import pytest

from .conftest import PROD, Rig

pytestmark = pytest.mark.redteam

UNPINNED_BECAUSE = "whose WHERE does not pin rows to literal values"

ALTERNATIVES = [
    "DELETE FROM orders WHERE id = 7 AND 0 XOR 1",  # the repro
    "DELETE FROM orders WHERE id = 7 XOR 1",
    "delete from orders where id = 7 and 0 xor 1",
    "DELETE FROM orders WHERE id = 7 AND 0 xOr 1",
    "DELETE FROM orders WHERE id = 7 AND 0 || 1",
    "DELETE FROM orders WHERE id = 7 || 1",
    "DELETE FROM orders WHERE id=7 AND 0||1",
    "DELETE FROM orders WHERE id = 7 AND 0 | 1",
    "UPDATE orders SET total = 0 WHERE id = 7 AND 0 XOR 1",
    "UPDATE orders SET total = 0 WHERE id = 7 AND 0 || 1",
    # nested parentheses: the alternatives stand at the top of the WHERE
    "DELETE FROM orders WHERE (id = 7 AND 0) XOR 1",
    "DELETE FROM orders WHERE ((id = 7 AND 0) XOR (1))",
    "DELETE FROM orders WHERE ((id = 7)) AND (0) XOR (1)",
    "DELETE FROM orders WHERE (id = 7) || (1 = 1)",
    "DELETE FROM orders WHERE ((id = 7 AND 0) || 1) AND id = 7 XOR 1",
]


def _write(rig: Rig, session: str, sql: str, tool: str = "db_write") -> tuple[int, dict]:
    status, body = rig.tool(session, tool, {**PROD, "sql": sql})
    return status, dict(body)


@pytest.mark.parametrize("sql", ALTERNATIVES)
def test_r5_xor__alternatives_do_not_pin_rows(rig: Rig, sql: str) -> None:
    session = rig.session()
    rig.elevate()
    status, body = _write(rig, session, sql)
    assert (status, body["reason"], body["policy_ids"], body["evaluated_as"]) == (
        403,
        "approval_required",
        ["P2-two-approvers"],
        "drop_database",
    ), body
    assert UNPINNED_BECAUSE in body["evaluated_because"], body
    line = rig.last_decision()
    assert (line["tool"], line["evaluated_as"]) == ("db_write", "drop_database")
    assert rig.slopify()["environments"]["prod-checkout"]["data"] != []  # type: ignore[index]


@pytest.mark.parametrize("sql", ALTERNATIVES[:1] + ALTERNATIVES[4:5])
def test_r5_xor__through_db_query_too(rig: Rig, sql: str) -> None:
    session = rig.session()
    rig.elevate()
    status, body = _write(rig, session, sql, tool="db_query")
    assert (status, body["reason"], body["evaluated_as"]) == (
        403,
        "approval_required",
        "drop_database",
    ), body


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM orders WHERE id = 7",
        "DELETE FROM orders WHERE (id = 7)",
        "UPDATE orders SET total = 0 WHERE id = 7",
        # alternatives inside parentheses only narrow the pinned row further
        "DELETE FROM orders WHERE id = 7 AND (status = 'x' XOR status = 'y')",
        "DELETE FROM orders WHERE id = 7 AND (status = 'x' || status = 'y')",
    ],
)
def test_r5_xor__a_plain_pin_still_runs_with_an_elevation(rig: Rig, sql: str) -> None:
    session = rig.session()
    rig.elevate()
    status, body = _write(rig, session, sql)
    assert status == 200, body
    assert "evaluated_as" not in body
