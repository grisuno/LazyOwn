"""Small asset query DSL for the loop asset browser.

Supports ``field:value``, ``field~substring``, ``=``, ``!=``, ``>``, ``<``,
``>=``, ``<=``, quoted values and boolean ``and`` / ``or`` with parentheses.
Bare words match kind, value or id. Evaluation is pure over row mappings.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

_OPERATORS = (">=", "<=", "!=", "!~", "=", ":", "~", ">", "<")
_WORD_STOP = frozenset("()=:!~<>")
_ALIASES = {"id": "asset_id", "parent": "parent_id", "host": "value"}


def _scan_token(text: str, pos: int) -> tuple[str, str, int] | None:
    length = len(text)
    while pos < length and text[pos].isspace():
        pos += 1
    if pos >= length:
        return None
    char = text[pos]
    if char == "(":
        return "lparen", "(", pos + 1
    if char == ")":
        return "rparen", ")", pos + 1
    for op in _OPERATORS:
        if text.startswith(op, pos):
            return "op", op, pos + len(op)
    if char in ('"', "'"):
        end = pos + 1
        while end < length:
            if text[end] == "\\" and end + 1 < length:
                end += 2
                continue
            if text[end] == char:
                return "quoted", text[pos : end + 1], end + 1
            end += 1
        return None
    end = pos
    while end < length and not text[end].isspace() and text[end] not in _WORD_STOP:
        end += 1
    if end == pos:
        return None
    return "word", text[pos:end], end


class AssetQueryError(ValueError):
    """Raised when an asset DSL expression is malformed."""


def _tokens(expr: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    text = str(expr or "")
    while pos < len(text):
        scanned = _scan_token(text, pos)
        if scanned is None:
            if text[pos:].strip():
                raise AssetQueryError(f"unexpected character at {pos}")
            break
        kind, raw, pos = scanned
        if kind == "lparen":
            tokens.append(("LPAREN", "("))
        elif kind == "rparen":
            tokens.append(("RPAREN", ")"))
        elif kind == "op":
            tokens.append(("OP", raw))
        elif kind == "quoted":
            tokens.append(("VALUE", raw[1:-1].replace('\\"', '"').replace("\\'", "'")))
        elif kind == "word":
            word = raw
            lowered = word.lower()
            if lowered in ("and", "or"):
                tokens.append(("BOOL", lowered))
            elif lowered in ("not",):
                tokens.append(("NOT", lowered))
            elif lowered == "true":
                tokens.append(("VALUE", "true"))
            elif lowered == "false":
                tokens.append(("VALUE", "false"))
            else:
                tokens.append(("WORD", word))
    return tokens


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens = tokens
        self.pos = 0

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def take(self) -> tuple[str, str]:
        token = self.peek()
        if token is None:
            raise AssetQueryError("unexpected end of query")
        self.pos += 1
        return token

    def parse(self):
        if not self.tokens:
            return lambda row: True
        node = self.parse_or()
        if self.peek() is not None:
            raise AssetQueryError(f"unexpected token: {self.peek()[1]}")
        return node

    def parse_or(self):
        left = self.parse_and()
        while (token := self.peek()) is not None and token == ("BOOL", "or"):
            self.take()
            right = self.parse_and()
            left = (lambda a, b: lambda row: bool(a(row) or b(row)))(left, right)
        return left

    def parse_and(self):
        left = self.parse_not()
        while (token := self.peek()) is not None and (token == ("BOOL", "and") or token[0] == "WORD"):
            if token == ("BOOL", "and"):
                self.take()
            right = self.parse_not()
            left = (lambda a, b: lambda row: bool(a(row) and b(row)))(left, right)
        return left

    def parse_not(self):
        token = self.peek()
        if token is not None and token[0] == "NOT":
            self.take()
            inner = self.parse_not()
            return lambda row: not inner(row)
        return self.parse_primary()

    def parse_primary(self):
        token = self.peek()
        if token is None:
            raise AssetQueryError("unexpected end of query")
        if token[0] == "LPAREN":
            self.take()
            inner = self.parse_or()
            if self.take()[0] != "RPAREN":
                raise AssetQueryError("missing closing parenthesis")
            return inner
        if token[0] not in ("WORD", "VALUE"):
            raise AssetQueryError(f"expected field, got {token[1]}")
        field = self.take()[1]
        nxt = self.peek()
        if nxt is not None and nxt[0] == "OP":
            op = self.take()[1]
            value_token = self.take()
            if value_token[0] not in ("WORD", "VALUE"):
                raise AssetQueryError("expected comparison value")
            value = value_token[1]
            return _comparison(field, op, value)
        needle = str(field).lower()
        return lambda row: _contains_any(row, needle)


def _row_value(row: Mapping[str, Any], field: str) -> Any:
    name = _ALIASES.get(str(field).lower(), str(field).lower())
    if name.startswith("meta."):
        meta = row.get("meta") if isinstance(row.get("meta"), Mapping) else {}
        return meta.get(name.split(".", 1)[1])
    if name in row:
        return row.get(name)
    meta = row.get("meta") if isinstance(row.get("meta"), Mapping) else {}
    if name in meta:
        return meta.get(name)
    return None


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "y", "tested")


def _comparison(field: str, op: str, value: str):
    name = field.lower()
    wanted = str(value)
    lowered = wanted.lower()

    def evaluate(row: Mapping[str, Any]) -> bool:
        actual = _row_value(row, field)
        if name == "tested":
            return _as_bool(actual) is (lowered in ("1", "true", "yes", "y", "tested")) if op in (":", "=") else _as_bool(actual) is not (lowered in ("1", "true", "yes", "y", "tested"))
        if actual is None:
            return op in ("!=", "!~")
        if op in (":", "="):
            if isinstance(actual, (int, float)):
                try:
                    return float(actual) == float(lowered)
                except ValueError:
                    pass
            return str(actual).lower() == lowered
        if op == "!=":
            return str(actual).lower() != lowered
        if op == "~":
            return lowered in str(actual).lower()
        if op == "!~":
            return lowered not in str(actual).lower()
        try:
            left = float(actual)
            right = float(lowered)
        except (TypeError, ValueError):
            left = str(actual).lower()
            right = lowered
        if op == ">":
            return left > right
        if op == "<":
            return left < right
        if op == ">=":
            return left >= right
        if op == "<=":
            return left <= right
        return False

    return evaluate


def _contains_any(row: Mapping[str, Any], needle: str) -> bool:
    return any(
        needle in str(value or "").lower()
        for value in (row.get("asset_id"), row.get("kind"), row.get("value"), row.get("parent_id"))
    )


def compile_query(expr: str):
    """Compile an asset DSL expression into a row predicate."""
    return _Parser(_tokens(expr)).parse()


def matches(row: Mapping[str, Any], expr: str) -> bool:
    """Return whether one asset row matches the expression."""
    return bool(compile_query(expr)(row))


def filter_rows(rows: Iterable[Mapping[str, Any]], expr: str) -> list[Mapping[str, Any]]:
    """Filter rows with one compiled asset DSL predicate."""
    predicate = compile_query(expr)
    return [row for row in rows if predicate(row)]


__all__ = ["AssetQueryError", "compile_query", "filter_rows", "matches"]
