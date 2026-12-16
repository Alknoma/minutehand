"""WIQL, read into a tree. What the tree means is `search.py`'s; this module only says what was written.

    query   := SELECT field ("," field)* FROM WorkItems [WHERE or] [ORDER BY sort ("," sort)*]
    or      := and (OR and)*
    and     := unary (AND unary)*
    unary   := "(" or ")" | clause
    clause  := field op operand
    op      := = | <> | IN | NOT IN | CONTAINS | NOT CONTAINS | CONTAINS WORDS | NOT CONTAINS WORDS
             | UNDER | NOT UNDER | > | < | >= | <=
    operand := value | "(" value ("," value)* ")"
    value   := 'text' | "text" | number | @project
    sort    := field [ASC | DESC]

A field is a bracketed name (`[System.Title]`, `[Assigned To]`) or a bare word (`Title`). Keywords are read in any
case: "WIQL syntax isn't case-sensitive" (https://learn.microsoft.com/en-us/azure/devops/boards/queries/wiql-syntax).
Everything else that page documents (`FROM WorkItemLinks`, `ASOF`, `MODE`, `EVER`, `IN GROUP`, a field compared to
another field, a macro other than `@project`) is refused by name (`NotServed`), and so is anything this reader
cannot read: what Azure DevOps answers a query it cannot parse is neither documented nor recorded.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field

from minutehand.domain.errors import NotServed
from minutehand.domain.scenario import Model


class Op(StrEnum):
    EQ = "="
    NE = "<>"
    GT = ">"
    LT = "<"
    GE = ">="
    LE = "<="
    IN = "in"
    NOT_IN = "not in"
    CONTAINS = "contains"
    NOT_CONTAINS = "not contains"
    CONTAINS_WORDS = "contains words"
    NOT_CONTAINS_WORDS = "not contains words"
    UNDER = "under"
    NOT_UNDER = "not under"


class ValueKind(StrEnum):
    """What a WIQL operand is, in this reader's own words (prefixed so no vendor's wire word is spelled the same)."""

    TEXT = "wiql-text"
    NUMBER = "wiql-number"
    PROJECT = "wiql-project-macro"


class Value(Model):
    kind: ValueKind
    text: str = ""


class Clause(Model):
    kind: Literal["clause"] = "clause"
    field: str
    op: Op
    values: list[Value]


class And(Model):
    kind: Literal["and"] = "and"
    parts: list[Node]


class Or(Model):
    kind: Literal["or"] = "or"
    parts: list[Node]


Node = Annotated[Clause | And | Or, Field(discriminator="kind")]


class Sort(Model):
    field: str
    descending: bool


class Query(Model):
    fields: list[str]
    where: Node | None = None
    order: list[Sort] = []


And.model_rebuild()
Or.model_rebuild()
Query.model_rebuild()


class TokenKind(StrEnum):
    WORD = "word"
    FIELD = "field"
    STRING = "string"
    NUMBER = "number"
    MACRO = "macro"
    OP = "operator"
    OPEN = "open"
    CLOSE = "close"
    COMMA = "comma"
    END = "end"


class Token(Model):
    kind: TokenKind
    text: str
    at: int


_OPERATORS = ("<>", ">=", "<=", "=", ">", "<")
_WORD_END = set(" \t\r\n(),'\"[]=<>")
UNSERVED_WORDS = {"asof", "mode", "ever", "group", "was", "workitemlinks"}
"""Words of WIQL the syntax page documents that this fake does not read."""


def unreadable(text: str, at: int, why: str) -> NotServed:
    return NotServed(f"WIQL this fake cannot read at character {at + 1} of {text!r}: {why}")


def tokens(text: str) -> list[Token]:
    found: list[Token] = []
    at = 0
    while at < len(text):
        char = text[at]
        if char.isspace():
            at += 1
        elif char in "(),":
            kind = {"(": TokenKind.OPEN, ")": TokenKind.CLOSE, ",": TokenKind.COMMA}[char]
            found.append(Token(kind=kind, text=char, at=at))
            at += 1
        elif char == "[":
            end = text.find("]", at)
            if end < 0:
                raise unreadable(text, at, "a '[' that is never closed")
            found.append(Token(kind=TokenKind.FIELD, text=text[at + 1 : end].strip(), at=at))
            at = end + 1
        elif char in "'\"":
            end = text.find(char, at + 1)
            if end < 0:
                raise unreadable(text, at, "a quoted value that is never closed")
            found.append(Token(kind=TokenKind.STRING, text=text[at + 1 : end], at=at))
            at = end + 1
        elif (operator := next((o for o in _OPERATORS if text.startswith(o, at)), None)) is not None:
            found.append(Token(kind=TokenKind.OP, text=operator, at=at))
            at += len(operator)
        else:
            start = at
            while at < len(text) and text[at] not in _WORD_END:
                at += 1
            word = text[start:at]
            if not word:
                raise unreadable(text, start, f"the character {text[start]!r}")
            if word.startswith("@"):
                kind = TokenKind.MACRO
            elif _number(word):
                kind = TokenKind.NUMBER
            else:
                kind = TokenKind.WORD
            found.append(Token(kind=kind, text=word, at=start))
    found.append(Token(kind=TokenKind.END, text="", at=len(text)))
    return found


def _number(word: str) -> bool:
    try:
        float(word)
    except ValueError:
        return False
    return True


class _Reader:
    def __init__(self, text: str) -> None:
        self.text = text
        self._tokens = tokens(text)
        self._at = 0

    def peek(self, ahead: int = 0) -> Token:
        return self._tokens[min(self._at + ahead, len(self._tokens) - 1)]

    def take(self) -> Token:
        token = self._tokens[self._at]
        if token.kind is not TokenKind.END:
            self._at += 1
        return token

    def word(self, offset: int = 0) -> str | None:
        token = self.peek(offset)
        return token.text.lower() if token.kind is TokenKind.WORD else None

    def keyword(self, *words: str) -> bool:
        if all(self.word(n) == w for n, w in enumerate(words)):
            self._at += len(words)
            return True
        return False

    def expect(self, *words: str) -> None:
        if not self.keyword(*words):
            token = self.peek()
            raise unreadable(self.text, token.at, f"expected {' '.join(words).upper()}, found {token.text!r}")

    def refuse_unserved(self) -> None:
        word = self.word()
        if word is not None and word in UNSERVED_WORDS:
            raise NotServed(f"the WIQL keyword {word.upper()}: this fake does not serve it")


def parse(text: str) -> Query:
    reader = _Reader(text)
    reader.expect("select")
    fields = [_field(reader)]
    while reader.peek().kind is TokenKind.COMMA:
        reader.take()
        fields.append(_field(reader))
    reader.expect("from")
    source = reader.take()
    if source.kind is not TokenKind.WORD or source.text.lower() != "workitems":
        if source.text.lower() == "workitemlinks":
            raise NotServed("FROM WorkItemLinks: this fake answers flat queries only")
        raise unreadable(text, source.at, f"FROM {source.text!r}")
    where: Node | None = None
    if reader.keyword("where"):
        where = _or(reader)
    order: list[Sort] = []
    if reader.keyword("order", "by"):
        while True:
            field = _field(reader)
            descending = False
            if reader.keyword("desc"):
                descending = True
            else:
                reader.keyword("asc")
            order.append(Sort(field=field, descending=descending))
            if reader.peek().kind is not TokenKind.COMMA:
                break
            reader.take()
    reader.refuse_unserved()
    end = reader.take()
    if end.kind is not TokenKind.END:
        raise unreadable(text, end.at, f"{end.text!r} after the query")
    return Query(fields=fields, where=where, order=order)


def _field(reader: _Reader) -> str:
    token = reader.take()
    if token.kind is TokenKind.FIELD and token.text:
        return token.text
    if token.kind is TokenKind.WORD:
        return token.text
    raise unreadable(reader.text, token.at, f"a field name, found {token.text!r}")


def _or(reader: _Reader) -> Node:
    parts = [_and(reader)]
    while reader.keyword("or"):
        reader.refuse_unserved()
        parts.append(_and(reader))
    return parts[0] if len(parts) == 1 else Or(parts=parts)


def _and(reader: _Reader) -> Node:
    parts = [_unary(reader)]
    while reader.keyword("and"):
        reader.refuse_unserved()
        parts.append(_unary(reader))
    return parts[0] if len(parts) == 1 else And(parts=parts)


def _unary(reader: _Reader) -> Node:
    reader.refuse_unserved()
    if reader.word() == "not":
        raise NotServed("NOT before a clause: this fake reads NOT only as part of an operator")
    if reader.peek().kind is TokenKind.OPEN:
        reader.take()
        inner = _or(reader)
        closing = reader.take()
        if closing.kind is not TokenKind.CLOSE:
            raise unreadable(reader.text, closing.at, "a '(' that is never closed")
        return inner
    return _clause(reader)


def _operator(reader: _Reader) -> Op:
    token = reader.peek()
    if token.kind is TokenKind.OP:
        reader.take()
        if reader.peek().kind is TokenKind.FIELD:
            raise NotServed(f"a field compared to another field ({token.text}[Field]): this fake does not serve it")
        return Op(token.text)
    for words, op in (
        (("not", "contains", "words"), Op.NOT_CONTAINS_WORDS),
        (("contains", "words"), Op.CONTAINS_WORDS),
        (("not", "contains"), Op.NOT_CONTAINS),
        (("contains",), Op.CONTAINS),
        (("not", "in", "group"), None),
        (("in", "group"), None),
        (("not", "in"), Op.NOT_IN),
        (("in",), Op.IN),
        (("not", "under"), Op.NOT_UNDER),
        (("under",), Op.UNDER),
    ):
        if all(reader.word(n) == w for n, w in enumerate(words)):
            if op is None:
                raise NotServed("the WIQL operator IN GROUP: this fake holds no groups")
            reader.keyword(*words)
            return op
    reader.refuse_unserved()
    raise unreadable(reader.text, token.at, f"an operator, found {token.text!r}")


def _value(reader: _Reader) -> Value:
    token = reader.take()
    match token.kind:
        case TokenKind.STRING:
            return Value(kind=ValueKind.TEXT, text=token.text)
        case TokenKind.NUMBER:
            return Value(kind=ValueKind.NUMBER, text=token.text)
        case TokenKind.MACRO if token.text.lower() == "@project":
            return Value(kind=ValueKind.PROJECT)
        case TokenKind.MACRO:
            raise NotServed(f"the WIQL macro {token.text}: this fake serves @project only")
        case _:
            raise unreadable(reader.text, token.at, f"a value, found {token.text!r}")


def _clause(reader: _Reader) -> Clause:
    field = _field(reader)
    op = _operator(reader)
    if op in (Op.IN, Op.NOT_IN):
        opened = reader.take()
        if opened.kind is not TokenKind.OPEN:
            raise unreadable(reader.text, opened.at, "a '(' to start the list")
        values = [_value(reader)]
        while reader.peek().kind is TokenKind.COMMA:
            reader.take()
            values.append(_value(reader))
        closing = reader.take()
        if closing.kind is not TokenKind.CLOSE:
            raise unreadable(reader.text, closing.at, "a ')' to end the list")
        return Clause(field=field, op=op, values=values)
    return Clause(field=field, op=op, values=[_value(reader)])
