"""The tokenizer under ``clausewall.gateway.sql_reading`` (docs/CONTRACTS.md 6.1): words, symbols
and quoted strings or names, each with the number of parentheses open around it. It refuses what
it cannot read with certainty (``UnreadableSqlError``); the rules for that are in
``sql_reading``'s docstring."""

from dataclasses import dataclass
from typing import Literal

__all__ = ["Token", "UnreadableSqlError", "name_text", "one_statement", "tokens"]

_WORD = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_0123456789")
_SYMBOLS = frozenset(",.()*=<>!+-/%:;?@|&^~")  # no "[" or "]": T-SQL quotes names with them
_SPACE = frozenset(" \t\n\r")


class UnreadableSqlError(ValueError):
    """SQL the classifier cannot read with certainty; the call is refused."""

    reason = "sql_unreadable"


@dataclass(frozen=True)
class Token:
    kind: Literal["word", "symbol", "quoted"]
    text: str  # words upper-cased
    depth: int  # parentheses open around it


def name_text(token: Token) -> str | None:
    """The name a word or a ``"quoted name"`` spells, lower-cased (``None`` for a symbol or a
    ``'string'``, which is data)."""
    if token.kind == "word":
        return token.text.lower()
    if token.kind == "quoted" and token.text.startswith('"'):
        return token.text[1:-1].replace('""', '"').lower()
    return None


def _quoted_end(sql: str, start: int) -> int:
    """Index just past the string or quoted name opening at ``start``; a doubled quote is an
    escaped quote inside it."""
    quote, i = sql[start], start + 1
    while i < len(sql):
        if sql[i] == quote:
            if i + 1 < len(sql) and sql[i + 1] == quote:
                i += 2
                continue
            return i + 1
        i += 1
    raise UnreadableSqlError("an unterminated string or quoted name")


def _refuse_characters(sql: str) -> None:
    for character in sql:
        if not (character in _SPACE or " " <= character <= "~"):
            raise UnreadableSqlError("a character other than printable ASCII")
        if character in "\\$`#":
            raise UnreadableSqlError(f"the character {character!r}")
    if "--" in sql or "/*" in sql:  # also inside strings: refused rather than reasoned about
        raise UnreadableSqlError("a comment")


def tokens(sql: str) -> list[Token]:
    """The tokens of ``sql``, or ``UnreadableSqlError``."""
    _refuse_characters(sql)
    found: list[Token] = []
    depth, i = 0, 0
    while i < len(sql):
        character = sql[i]
        if character in _SPACE:
            i += 1
        elif character in "'\"":
            end = _quoted_end(sql, i)
            found.append(Token("quoted", sql[i:end], depth))
            i = end
        elif character in _WORD:
            end = i
            while end < len(sql) and sql[end] in _WORD:
                end += 1
            found.append(Token("word", sql[i:end].upper(), depth))
            i = end
        elif character in _SYMBOLS:
            if character == ")":
                depth -= 1
                if depth < 0:
                    raise UnreadableSqlError("unbalanced parentheses")
            found.append(Token("symbol", character, depth))
            if character == "(":
                depth += 1
            i += 1
        else:  # "[", "]", "{", ... outside a string
            raise UnreadableSqlError(f"the character {character!r}")
    if depth != 0:
        raise UnreadableSqlError("unbalanced parentheses")
    return found


def one_statement(found: list[Token]) -> list[Token]:
    """The tokens of the only statement; one trailing ``;`` is allowed."""
    if found and found[-1].text == ";":
        found = found[:-1]
    if any(t.kind == "symbol" and t.text == ";" for t in found):
        raise UnreadableSqlError("more than one statement")
    if not found:
        raise UnreadableSqlError("an empty statement")
    return found
