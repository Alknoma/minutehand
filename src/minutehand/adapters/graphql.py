"""The GraphQL language, read for every provider whose vendor's API is GraphQL (GitHub's `/graphql`, Linear's).

A document is read into its operations: each one's kind, name, declared variables (with defaults) and selections
(fields with aliases and arguments, inline fragments). What a provider's vendor does with the document (its schema,
its validation, its words for each refusal) is the provider's: this module only reads, and says why it could not
(`ParseError.kind`), never in any vendor's words.

A named fragment (`fragment F on T { ... }`, spread as `...F`) is the inline fragment `... on T { ... }` it stands
for (https://spec.graphql.org/October2021/#sec-Fragments): where a `Grammar` admits named fragments, each spread is
read as that inline fragment, so a provider's executor sees fields and inline fragments only. Directives are read by
no grammar: an `@` after an operation's variables or a field's arguments is refused as one (`Unparsed.DIRECTIVE`).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import StrEnum


class Unparsed(StrEnum):
    """Why a document could not be read."""

    SYNTAX = "syntax"
    DIRECTIVE = "directive"
    NAMED_FRAGMENT = "named_fragment"
    MANY_OPERATIONS = "many_operations"
    UNKNOWN_FRAGMENT = "unknown_fragment"
    FRAGMENT_CYCLE = "fragment_cycle"


class ParseError(Exception):
    """The document could not be read: why (`kind`), the text found where it stopped (`found`, empty at the end of
    the document), what the grammar expected there when it expected one kind of token (`expected`: "Name"), and
    where."""

    def __init__(self, kind: Unparsed, found: str, line: int, column: int, *, expected: str | None = None) -> None:
        super().__init__(f"{kind.value} at [{line}, {column}]: {found!r}")
        self.kind = kind
        self.found = found
        self.expected = expected
        self.line = line
        self.column = column


@dataclass(frozen=True)
class Grammar:
    """What a vendor's reader admits beyond one operation of fields and inline fragments."""

    named_fragments: bool = False
    many_operations: bool = False


class Lexeme(StrEnum):
    """The kinds of token, named as the lexer's groups are."""

    IGNORED = "ignored"
    SPREAD = "spread"
    PUNCT = "punct"
    NAME = "name"
    FLOAT = "float"
    INT = "int"
    STRING = "string"
    END = "end"


@dataclass(frozen=True)
class Token:
    kind: Lexeme
    text: str
    line: int
    column: int


_LEXEME = re.compile(
    r"(?P<ignored>[\s,﻿]+|#[^\n\r]*)"
    r"|(?P<spread>\.\.\.)"
    r"|(?P<punct>[!$()\:=@\[\]{|}])"
    r"|(?P<name>[_A-Za-z][_0-9A-Za-z]*)"
    r"|(?P<float>-?(?:0|[1-9][0-9]*)(?:\.[0-9]+(?:[eE][+-]?[0-9]+)?|[eE][+-]?[0-9]+))"
    r"|(?P<int>-?(?:0|[1-9][0-9]*))"
    r'|(?P<string>"(?:[^"\\\n\r]|\\.)*")'
)


def _lex(source: str) -> list[Token]:
    found: list[Token] = []
    position, line, line_start = 0, 1, 0
    while position < len(source):
        match = _LEXEME.match(source, position)
        if match is None:
            raise ParseError(Unparsed.SYNTAX, source[position], line, position - line_start + 1)
        assert match.lastgroup is not None
        kind = Lexeme(match.lastgroup)
        text = match.group(0)
        if kind is not Lexeme.IGNORED:
            found.append(Token(kind, text, line, position - line_start + 1))
        for offset, char in enumerate(text):
            if char == "\n":
                line, line_start = line + 1, position + offset + 1
        position = match.end()
    found.append(Token(Lexeme.END, "", line, position - line_start + 1))
    return found


@dataclass(frozen=True)
class Variable:
    name: str


@dataclass(frozen=True)
class Enum:
    name: str


Value = Variable | Enum | str | int | float | bool | None | list["Value"] | dict[str, "Value"]


@dataclass
class Field:
    name: str
    alias: str | None
    arguments: dict[str, Value]
    selections: list[Selection] | None
    line: int
    column: int

    @property
    def key(self) -> str:
        return self.alias or self.name


@dataclass
class Fragment:
    """An inline fragment, or a named fragment's spread read as the inline fragment it stands for."""

    on: str
    selections: list[Selection]
    line: int
    column: int


Selection = Field | Fragment


@dataclass(frozen=True)
class Declared:
    name: str
    required: bool
    default: Value
    has_default: bool
    line: int = 0
    column: int = 0


@dataclass
class Operation:
    kind: str
    declared: list[Declared]
    selections: list[Selection]
    name: str | None = None
    line: int = 1
    column: int = 1


@dataclass
class Document:
    operations: list[Operation]


@dataclass
class _Spread:
    """A named fragment's spread before the document's fragments are known."""

    name: str
    line: int
    column: int
    into: list[Selection]
    at: int


@dataclass
class _Definition:
    on: str
    selections: list[Selection]


class _Parser:
    def __init__(self, source: str, grammar: Grammar) -> None:
        self._tokens = _lex(source)
        self._at = 0
        self._grammar = grammar
        self._spreads: list[_Spread] = []
        self._fragments: dict[str, _Definition] = {}

    @property
    def _peek(self) -> Token:
        return self._tokens[self._at]

    def _next(self) -> Token:
        token = self._tokens[self._at]
        self._at += 1
        return token

    def _fail(self, token: Token, expected: str | None = None) -> ParseError:
        return ParseError(Unparsed.SYNTAX, token.text, token.line, token.column, expected=expected)

    def _expect(self, text: str) -> Token:
        token = self._next()
        if token.text != text or token.kind is Lexeme.STRING:
            raise self._fail(token, expected=text)
        return token

    def _is(self, text: str) -> bool:
        return self._peek.text == text and self._peek.kind in (Lexeme.PUNCT, Lexeme.SPREAD, Lexeme.NAME)

    def _name(self) -> Token:
        token = self._next()
        if token.kind is not Lexeme.NAME:
            raise self._fail(token, expected="Name")
        return token

    def _no_directive(self) -> None:
        if self._is("@"):
            raise ParseError(Unparsed.DIRECTIVE, "@", self._peek.line, self._peek.column)

    def document(self) -> Document:
        operations: list[Operation] = []
        while True:
            start = self._peek
            fragment = start.kind is Lexeme.NAME and start.text == "fragment"
            if fragment and self._grammar.named_fragments:
                self._definition()
            elif operations and not self._grammar.many_operations:
                raise ParseError(Unparsed.MANY_OPERATIONS, start.text, start.line, start.column)
            elif fragment:
                raise ParseError(Unparsed.NAMED_FRAGMENT, start.text, start.line, start.column)
            else:
                operations.append(self._operation())
            if self._peek.kind is Lexeme.END:
                break
        if not operations:
            end = self._peek
            raise self._fail(end)
        self._resolve()
        return Document(operations)

    def _operation(self) -> Operation:
        start = self._peek
        if self._is("{"):
            return Operation("query", [], self._selections(), None, start.line, start.column)
        if start.kind is Lexeme.NAME and start.text in ("query", "mutation", "subscription"):
            self._next()
            name = self._next().text if self._peek.kind is Lexeme.NAME else None
            declared = self._declarations() if self._is("(") else []
            self._no_directive()
            return Operation(start.text, declared, self._selections(), name, start.line, start.column)
        raise self._fail(start)

    def _definition(self) -> None:
        self._next()
        name = self._name()
        on = self._name()
        if on.text != "on":
            raise self._fail(on, expected="on")
        condition = self._name().text
        self._fragments[name.text] = _Definition(condition, self._selections())

    def _resolve(self) -> None:
        """Each spread replaced, in place, by the inline fragment its definition stands for; a spread of a name the
        document does not define, or a fragment that spreads itself, cannot be read."""
        for spread in self._spreads:
            if spread.name not in self._fragments:
                raise ParseError(Unparsed.UNKNOWN_FRAGMENT, spread.name, spread.line, spread.column)
        for name in self._fragments:
            self._acyclic(name, [])
        for spread in self._spreads:
            definition = self._fragments[spread.name]
            placeholder = spread.into[spread.at]
            assert isinstance(placeholder, Fragment)
            placeholder.on = definition.on
            placeholder.selections = definition.selections

    def _acyclic(self, name: str, path: list[str]) -> None:
        if name in path:
            first = next(s for s in self._spreads if s.name == name)
            raise ParseError(Unparsed.FRAGMENT_CYCLE, name, first.line, first.column)
        for spread in self._spreads:
            if any(spread.into is s for s in _lists(self._fragments[name].selections)):
                self._acyclic(spread.name, [*path, name])

    def _declarations(self) -> list[Declared]:
        self._expect("(")
        found: list[Declared] = []
        while not self._is(")"):
            dollar = self._expect("$")
            name = self._name().text
            self._expect(":")
            required = self._type()
            has_default = self._is("=")
            default: Value = None
            if has_default:
                self._next()
                default = self._value(constant=True)
            found.append(Declared(name, required, default, has_default, dollar.line, dollar.column))
        self._expect(")")
        return found

    def _type(self) -> bool:
        if self._is("["):
            self._next()
            self._type()
            self._expect("]")
        else:
            self._name()
        if self._is("!"):
            self._next()
            return True
        return False

    def _selections(self) -> list[Selection]:
        self._expect("{")
        found: list[Selection] = []
        while not self._is("}"):
            found.append(self._selection(found))
        self._expect("}")
        if not found:
            raise self._fail(self._tokens[self._at - 1], expected="Name")
        return found

    def _selection(self, into: list[Selection]) -> Selection:
        start = self._peek
        if start.kind is Lexeme.SPREAD:
            self._next()
            if self._peek.kind is Lexeme.NAME and self._peek.text == "on":
                self._next()
                on = self._name().text
                return Fragment(on, self._selections(), start.line, start.column)
            if not self._grammar.named_fragments:
                raise ParseError(Unparsed.NAMED_FRAGMENT, start.text, start.line, start.column)
            name = self._name()
            self._spreads.append(_Spread(name.text, start.line, start.column, into, len(into)))
            return Fragment("", [], start.line, start.column)
        first = self._name()
        alias, name = None, first
        if self._is(":"):
            self._next()
            alias, name = first.text, self._name()
        arguments: dict[str, Value] = {}
        if self._is("("):
            self._next()
            while not self._is(")"):
                argument = self._name().text
                self._expect(":")
                arguments[argument] = self._value(constant=False)
            self._expect(")")
        self._no_directive()
        selections = self._selections() if self._is("{") else None
        return Field(name.text, alias, arguments, selections, name.line, name.column)

    def _value(self, *, constant: bool) -> Value:
        token = self._next()
        if token.kind is Lexeme.PUNCT and token.text == "$" and not constant:
            return Variable(self._name().text)
        if token.kind is Lexeme.INT:
            return int(token.text)
        if token.kind is Lexeme.FLOAT:
            return float(token.text)
        if token.kind is Lexeme.STRING:
            decoded: object = json.loads(token.text)
            assert isinstance(decoded, str)
            return decoded
        if token.kind is Lexeme.NAME:
            return {"true": True, "false": False, "null": None}.get(token.text, Enum(token.text))
        if token.text == "[":
            items: list[Value] = []
            while not self._is("]"):
                items.append(self._value(constant=constant))
            self._next()
            return items
        if token.text == "{":
            fields: dict[str, Value] = {}
            while not self._is("}"):
                key = self._name().text
                self._expect(":")
                fields[key] = self._value(constant=constant)
            self._next()
            return fields
        raise self._fail(token)


def _lists(selections: list[Selection]) -> list[list[Selection]]:
    """Every selection list at or under `selections`, itself first."""
    found = [selections]
    for selection in selections:
        if selection.selections is not None:
            found += _lists(selection.selections)
    return found


def read(source: str, grammar: Grammar) -> Document:
    """The document `source`, as far as `grammar` admits; `ParseError` where it cannot be read."""
    return _Parser(source, grammar).document()
