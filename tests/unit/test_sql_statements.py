"""The approved writes (``policies/statements.yaml``) and the tokens SQL is cut into
(docs/CONTRACTS.md 6.1): what counts as one of the approved statements, and nothing else."""

from pathlib import Path

import pytest

from clausewall.catalog import load_catalog, parse_catalog
from clausewall.sql_statements import (
    Statement,
    UnreadableSqlError,
    approved_statement,
    load_statements,
    tokens,
)

POLICIES = Path(__file__).resolve().parents[2] / "policies"
STATEMENTS = load_catalog(POLICIES / "tools.yaml").statements


@pytest.mark.parametrize(
    ("sql", "name"),
    [
        ("UPDATE orders SET status = 'failed' WHERE order_id = 55121", "set-order-status"),
        ("update orders set status='failed'\n where order_id=55121 ;", "set-order-status"),
        ("DELETE FROM carts WHERE cart_id = 7", "delete-cart"),
        (
            "INSERT INTO ticket_notes (ticket_id, note) VALUES (8811, 'Called back, DROP sent.')",
            "add-ticket-note",
        ),
    ],
)
def test_an_approved_statement_with_fitting_literals_is_recognised(sql: str, name: str) -> None:
    assert approved_statement(sql, STATEMENTS) == name


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE orders SET status = 'paid' WHERE order_id = 1",  # not in the enum
        "UPDATE orders SET status = 'FAILED' WHERE order_id = 1",
        "UPDATE orders SET status = failed WHERE order_id = 1",  # a name, not a literal
        'UPDATE orders SET status = "failed" WHERE order_id = 1',
        "UPDATE orders SET status = 'failed' WHERE order_id = order_id",
        "UPDATE orders SET status = 'failed' WHERE order_id = 0",  # MySQL: 0 = any word
        "UPDATE orders SET status = 'failed' WHERE order_id = -1",
        "UPDATE orders SET status = 'failed' WHERE order_id = 1.5",
        "UPDATE orders SET status = 'failed' WHERE order_id = '1'",
        "UPDATE orders SET status = 'failed' WHERE order_id = " + "9" * 19,
        "UPDATE orders SET status = 'failed' WHERE order_id = 1 OR 1 = 1",
        "UPDATE orders SET status = 'failed'",
        "UPDATE Orders SET status = 'failed' WHERE order_id = 1",  # another table, in some
        "UPDATE \"orders\" SET status = 'failed' WHERE order_id = 1",
        "UPDATE evil.orders SET status = 'failed' WHERE order_id = 1",
        "UPDATE orders SET status = 'failed' WHERE order_id = 1; DROP TABLE orders",
        "UPDATE orders SET status = 'failed' WHERE order_id = 1;;",
        "UPDATE orders SET status = 'failed' WHERE order_id = 1 -- x",
        "UPDATE orders SET status = 'failed'/**/WHERE order_id = 1",
        "UPDATE orders SET status = N'failed' WHERE order_id = 1",
        "UPDATE orders SET status = :status WHERE order_id = :order_id",  # the template itself
        "INSERT INTO ticket_notes (ticket_id, note) VALUES (1, '')",
        "INSERT INTO ticket_notes (ticket_id, note) VALUES (1, 'it''s')",
        "INSERT INTO ticket_notes (ticket_id, note) VALUES (1, 'a\\')",
        "INSERT INTO ticket_notes (ticket_id, note) VALUES (1, 'a\nb')",
        "INSERT INTO ticket_notes (ticket_id, note) VALUES (1, '\u05e9')",
        "INSERT INTO ticket_notes (ticket_id, note) VALUES (1, '" + "x" * 501 + "')",
        "",
        ";",
    ],
)
def test_anything_else_is_no_approved_statement(sql: str) -> None:
    assert approved_statement(sql, STATEMENTS) is None


def test_the_limits_of_a_slot_are_inclusive() -> None:
    note = "INSERT INTO ticket_notes (ticket_id, note) VALUES ({}, '{}')"
    assert approved_statement(note.format("9" * 18, "x" * 500), STATEMENTS) == "add-ticket-note"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1.",
        "SELECT .5",
        "SELECT 1e5",
        "SELECT 0x1F",
        "SELECT 1 a1'x'",
        "SELECT q'!'!'",
        "SELECT '''a'",
        "SELECT 'a'''",
        "SELECT 'a''",
        "SELECT 'a'b",
        "SELECT 'a\\'",
        "SELECT 'a\u02bc'",  # a modifier letter that looks like a quote
        "SELECT 'a\u2019'",
        "SELECT 'a\x00'",
        'SELECT "a""b"',
        'SELECT "a\'b"',
        'SELECT a"b"',
        "SELECT a -- b",
        "SELECT a /* b */",
        "SELECT a # b",
        "SELECT a %- b",
        "SELECT $$a$$",
        "SELECT `a`",
        "SELECT [a]",
        "SELECT @a",
        "SELECT :a",
        "SELECT a\u00a0FROM t",
        "SELECT \u0430 FROM t",  # Cyrillic
    ],
)
def test_text_databases_could_cut_differently_is_refused(sql: str) -> None:
    with pytest.raises(UnreadableSqlError):
        tokens(sql)


def test_a_plain_string_may_hold_what_is_special_outside_it() -> None:
    text = "'# $1 $$ -- /* [x] `y` \"z\" caf\u00e9 \u05e9\u05dc\u05d5\u05dd it''s'"
    (token,) = tokens(text)
    assert (token.kind, token.text) == ("string", text)


@pytest.mark.parametrize(
    ("sql", "parameters", "message"),
    [
        ("DROP TABLE orders", {}, "one INSERT, UPDATE or DELETE"),
        ("SELECT 1", {}, "one INSERT, UPDATE or DELETE"),
        ("DELETE FROM a WHERE id = 1; DELETE FROM b WHERE id = 1", {}, "one INSERT"),
        ("DELETE FROM orders", {}, "needs a WHERE"),
        ("UPDATE orders SET a = :a", {"a": {"type": "integer"}}, "needs a WHERE"),
        ("DELETE FROM t WHERE id = :id", {}, "exactly one :name slot"),
        ("DELETE FROM t WHERE id = 1", {"id": {"type": "integer"}}, "exactly one :name slot"),
        (
            "DELETE FROM t WHERE id = :id AND b = :id",
            {"id": {"type": "integer"}},
            "exactly one :name slot",
        ),
        ("DELETE FROM t\nWHERE id = :id", {"id": {"type": "integer"}}, "on one line"),
        ("DELETE FROM t WHERE id = :id", {"id": {"type": "string"}}, "max_length"),
        ("DELETE FROM t WHERE id = :id", {"id": {"type": "string", "max_length": 0}}, "max_len"),
        ("DELETE FROM t WHERE id = :id", {"id": {"type": "enum"}}, "values"),
        ("DELETE FROM t WHERE id = :id", {"id": {"type": "enum", "values": ["a'b"]}}, "safe set"),
        ("DELETE FROM t WHERE id = :id", {"id": {"type": "any"}}, "type"),
    ],
)
def test_a_statement_an_engineer_should_not_have_written_is_refused(
    sql: str, parameters: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        Statement.model_validate({"sql": sql, "parameters": parameters})


def test_the_file_is_checked_and_tools_yaml_cannot_carry_statements() -> None:
    with pytest.raises(ValueError, match="statement name"):
        load_statements(b"{version: 1, statements: {'A b': {sql: DELETE FROM t WHERE a = 1}}}")
    with pytest.raises(ValueError, match=r"statements\.yaml"):
        load_statements(b"{")
    with pytest.raises(ValueError, match=r"belong in statements\.yaml"):
        parse_catalog(b"{version: 1, groups: {}, tools: {}, statements: {}}", None)
    assert parse_catalog(b"{version: 1, groups: {}, tools: {}}", None).statements == {}
