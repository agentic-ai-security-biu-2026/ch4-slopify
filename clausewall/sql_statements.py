"""The SQL a tool call may carry: the approved writes, and the tokens both readers work on
(docs/CONTRACTS.md 6.1).

``policies/statements.yaml`` names the writes an engineer approved, each with typed slots. The
list is part of the signed definitions (``clausewall.signoff_text.definitions``) and a file of the
hash-pinned bundle. ``approved_statement`` says which of them a SQL text is: the same tokens, with
one literal of the declared type in each slot. Nothing here judges what SQL does.

``tokens`` accepts only text that every common database cuts into the same tokens, and refuses
the rest (``UnreadableSqlError``): no comment, backslash, dollar quote, backtick or bracket outside
a string, no three quotes in a row, no line break inside a string, no string or number touching a
word, no ``1.``. It is one pass over the text. No gateway code here, so the compiler and the
audit checker can read the same file.
"""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal, cast

import yaml
from pydantic import BaseModel, ConfigDict, model_validator

STATEMENTS_FILE = "statements.yaml"
READ_SQL_TOOL = "db_query"
WRITE_TOOL = "db_write"
DESTRUCTIVE_TOOL = "drop_database"  # what a write that is no approved statement is evaluated as
# Shown to the approver. Fixed text: the SQL, and any name in it, is the agent's own words.
UNAPPROVED_WRITE = "the SQL is not one of the approved statements"

# The functions a read may call: built-ins that only compute a value.
READ_FUNCTIONS = frozenset(
    {
        "ABS", "ARRAY_AGG", "AVG", "CEIL", "CEILING", "CHAR_LENGTH", "COALESCE", "CONCAT",
        "COUNT", "CURRENT_DATABASE", "CURRENT_SCHEMA", "DATABASE", "DATE", "DATE_PART",
        "DATE_TRUNC", "DENSE_RANK", "FLOOR", "GREATEST", "GROUP_CONCAT", "IFNULL", "JSONB_AGG",
        "JSON_AGG", "LAG", "LEAD", "LEAST", "LEFT", "LENGTH", "LOWER", "MAX", "MIN", "NOW",
        "NULLIF", "RANK", "RIGHT", "ROUND", "ROW_NUMBER", "STRING_AGG", "SUBSTR", "SUBSTRING",
        "SUM", "TO_CHAR", "TRIM", "UPPER", "VERSION",
    }
)  # fmt: skip

MAX_INTEGER_DIGITS = 18
MAX_STRING_LENGTH = 1000
SAFE_PUNCTUATION = "_.,:@/+()-"
_SAFE_STRING = re.compile(r"[A-Za-z0-9 _.,:@/+()\-]+")
_INTEGER = re.compile(rf"[1-9][0-9]{{0,{MAX_INTEGER_DIGITS - 1}}}")
_STATEMENT_NAME = re.compile(r"[a-z][a-z0-9-]{0,59}")
_WRITES = frozenset({"INSERT", "UPDATE", "DELETE"})

# Two operator characters may touch only as one of these, so "--", "/*" and "%-" are no tokens.
_OPERATORS = frozenset(
    {"+", "-", "*", "/", "%", "=", "<", ">", "<=", ">=", "<>", "!=", "||", "->", "->>"}
)
_SYMBOLS = _OPERATORS | {"(", ")", ",", ".", ";", "::"}
_TOKEN = re.compile(
    r"(?P<space>[ \t\r\n]+)"
    r"|(?P<string>'(?:[^'\\\r\n]|'')*+')"
    r'|(?P<name>"[A-Za-z_][A-Za-z0-9_ ]*")'
    r"|(?P<number>[0-9]+(?:\.[0-9]+)?)"
    r"|(?P<word>[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<slot>:[a-z][a-z0-9_]*)"
    r"|(?P<symbol>::|[(),.;]|[-+*/%=<>!|]+)"
)
_VALUES = frozenset({"string", "name", "number", "word", "slot"})  # two of these never touch
# Letters of any alphabet may stand in a string; modifier letters (look-alike quotes) may not.
_LETTERS = frozenset({"Lu", "Ll", "Lo"})

Kind = Literal["string", "name", "number", "word", "slot", "symbol"]


class UnreadableSqlError(ValueError):
    """SQL the gateway does not read; a ``db_query`` with it is refused."""

    reason = "sql_unreadable"


@dataclass(frozen=True)
class Token:
    kind: Kind
    text: str  # as written, quotes included


def _check_string(text: str) -> None:
    for character in text:
        if not (" " <= character <= "~" or unicodedata.category(character) in _LETTERS):
            raise UnreadableSqlError("a character a string may not hold")


def _touch(before: Token, after: Token) -> bool:
    """Whether two tokens with nothing between them could be read as one by some database."""
    if before.kind in _VALUES and after.kind in _VALUES:
        return True
    numbers = "number" in (before.kind, after.kind)
    return numbers and "." in (before.text, after.text)


def tokens(sql: str, *, template: bool = False) -> tuple[Token, ...]:
    """The tokens of ``sql``; ``:name`` slots only in a ``template``."""
    if "'''" in sql:
        raise UnreadableSqlError("three quotes in a row")
    found: list[Token] = []
    position, spaced = 0, True
    while position < len(sql):
        match = _TOKEN.match(sql, position)
        if match is None:
            raise UnreadableSqlError("a character or quoting the gateway does not read")
        position = match.end()
        if match.lastgroup == "space":
            spaced = True
            continue
        token = Token(cast(Kind, match.lastgroup), match.group())
        if token.kind == "string":
            _check_string(token.text)
        if token.kind == "slot" and not template:
            raise UnreadableSqlError("a parameter")
        if token.kind == "symbol" and token.text not in _SYMBOLS:
            raise UnreadableSqlError("an operator or comment the gateway does not read")
        if not spaced and _touch(found[-1], token):
            raise UnreadableSqlError("a string, number or word touching another")
        found.append(token)
        spaced = False
    return tuple(found)


def one_statement(sql: str) -> tuple[Token, ...]:
    """The tokens of ``sql`` without its one optional closing ``;``."""
    found = tokens(sql)
    return found[:-1] if found and found[-1].text == ";" else found


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Parameter(_Frozen):
    """What one slot accepts: a positive whole number, a short plain string, or one of a list."""

    type: Literal["integer", "string", "enum"]
    max_length: int | None = None
    values: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _fits_its_type(self) -> "Parameter":
        if (self.max_length is not None) != (self.type == "string"):
            raise ValueError("max_length is for a string parameter, which needs one")
        if self.max_length is not None and not 0 < self.max_length <= MAX_STRING_LENGTH:
            raise ValueError(f"max_length must be 1 to {MAX_STRING_LENGTH}")
        if bool(self.values) != (self.type == "enum"):
            raise ValueError("values are for an enum parameter, which needs some")
        if not all(_SAFE_STRING.fullmatch(value) for value in self.values):
            raise ValueError("an enum value has a character outside the safe set")
        return self

    def accepts(self, token: Token) -> bool:
        if self.type == "integer":
            return token.kind == "number" and _INTEGER.fullmatch(token.text) is not None
        if token.kind != "string":
            return False
        value = token.text[1:-1]
        if self.type == "enum":
            return value in self.values
        assert self.max_length is not None
        return len(value) <= self.max_length and _SAFE_STRING.fullmatch(value) is not None

    def describe(self) -> str:
        if self.type == "integer":
            return f"a whole number above 0, at most {MAX_INTEGER_DIGITS} digits"
        if self.type == "enum":
            return "one of " + ", ".join(f"'{value}'" for value in self.values)
        return (
            f"a string of 1 to {self.max_length} characters: letters A-Z, digits, space and "
            f"{SAFE_PUNCTUATION}"
        )


@lru_cache(maxsize=256)
def _template(sql: str) -> tuple[Token, ...]:
    return tokens(sql, template=True)


class Statement(_Frozen):
    """One approved write: its SQL with a ``:name`` slot for each parameter."""

    sql: str
    parameters: dict[str, Parameter] = {}

    @model_validator(mode="after")
    def _is_one_write(self) -> "Statement":
        found = _template(self.sql)
        words = [t.text for t in found if t.kind == "word"]
        slots = [t.text[1:] for t in found if t.kind == "slot"]
        if not words or found[0].text not in _WRITES or any(t.text == ";" for t in found):
            raise ValueError("a statement must be one INSERT, UPDATE or DELETE, in capitals")
        if found[0].text != "INSERT" and "WHERE" not in words:
            raise ValueError("an UPDATE or DELETE needs a WHERE")
        if sorted(slots) != sorted(self.parameters):
            raise ValueError("each parameter needs exactly one :name slot, and each slot one")
        if "\n" in self.sql or "\r" in self.sql:
            raise ValueError("a statement must be on one line")
        return self

    def matches(self, found: tuple[Token, ...]) -> bool:
        template = _template(self.sql)
        return len(template) == len(found) and all(map(self._same, template, found))

    def _same(self, mine: Token, token: Token) -> bool:
        if mine.kind == "slot":
            return self.parameters[mine.text[1:]].accepts(token)
        if mine.kind != token.kind:
            return False
        # a word in capitals is a keyword, any case; a name must match exactly, since some
        # databases hold "orders" and "Orders" apart
        keyword = mine.kind == "word" and mine.text.isupper()
        return mine.text == (token.text.upper() if keyword else token.text)


class StatementsFile(_Frozen):
    version: Literal[1]
    statements: dict[str, Statement]

    @model_validator(mode="after")
    def _names_are_plain(self) -> "StatementsFile":
        if not all(_STATEMENT_NAME.fullmatch(name) for name in self.statements):
            raise ValueError("a statement name is lower-case letters, digits and '-'")
        return self


def load_statements(data: bytes) -> dict[str, Statement]:
    """The approved writes of a ``statements.yaml``; ValueError if it is not a valid one."""
    try:
        raw = yaml.safe_load(data)
    except yaml.YAMLError as exc:
        raise ValueError(f"{STATEMENTS_FILE}: {exc}") from exc
    return StatementsFile.model_validate(raw).statements


def approved_statement(sql: str, statements: Mapping[str, Statement]) -> str | None:
    """The name of the approved statement ``sql`` is, or None."""
    try:
        found = one_statement(sql)
    except UnreadableSqlError:
        return None
    return next((name for name, s in sorted(statements.items()) if s.matches(found)), None)
