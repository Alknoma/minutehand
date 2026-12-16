"""What a WIQL query means against the organization's work items: the fields it may name, each clause's answer for one
work item, and the order of the answer.

Every operator is read as the WIQL and query-operator pages describe it
(https://learn.microsoft.com/en-us/azure/devops/boards/queries/wiql-syntax,
https://learn.microsoft.com/en-us/azure/devops/boards/queries/query-operators-variables). Where they leave the
answer unsaid for the work items at hand, the query is refused by name (`NotServed`) rather than answered with a
guess:

- whether a text comparison minds letter case: a clause whose answer for some work item changes with letter case;
- what an empty field answers `<>`, `NOT IN`, `NOT CONTAINS`, `>`, `<` and the like, and where it sorts;
- the order of an answer with more than one work item and no `ORDER BY`, and of two work items every `ORDER BY`
  field holds equal (the page says only that the data tier's sort preferences decide);
- a `DateTime` field in a clause (its literal is read in the caller's locale and time zone, which a call does not
  carry), a field compared by an operator its type does not take, and a `CONTAINS WORDS` phrase over 100 characters.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from functools import cmp_to_key

from pydantic import JsonValue

from minutehand.adapters.providers.azure_devops import wire
from minutehand.adapters.providers.azure_devops.wiql import And, Clause, Node, Op, Or, Query, Value, ValueKind
from minutehand.domain.errors import NotServed


class FieldType(StrEnum):
    """A field's data type, as the query-operator page names the types."""

    STRING = "String"
    INTEGER = "Integer"
    DOUBLE = "Double"
    DATE_TIME = "DateTime"
    IDENTITY = "Identity"
    HTML = "HTML"
    TREE_PATH = "TreePath"
    TAGS = "Tags"


@dataclass(frozen=True)
class FieldInfo:
    reference: str
    name: str
    type: FieldType


FIELDS: tuple[FieldInfo, ...] = (
    FieldInfo("System.Id", "ID", FieldType.INTEGER),
    FieldInfo("System.Rev", "Rev", FieldType.INTEGER),
    FieldInfo("System.Title", "Title", FieldType.STRING),
    FieldInfo("System.Description", "Description", FieldType.HTML),
    FieldInfo("System.State", "State", FieldType.STRING),
    FieldInfo("System.Reason", "Reason", FieldType.STRING),
    FieldInfo("System.WorkItemType", "Work Item Type", FieldType.STRING),
    FieldInfo("System.TeamProject", "Team Project", FieldType.STRING),
    FieldInfo("System.AreaPath", "Area Path", FieldType.TREE_PATH),
    FieldInfo("System.IterationPath", "Iteration Path", FieldType.TREE_PATH),
    FieldInfo("System.AssignedTo", "Assigned To", FieldType.IDENTITY),
    FieldInfo("System.CreatedBy", "Created By", FieldType.IDENTITY),
    FieldInfo("System.ChangedBy", "Changed By", FieldType.IDENTITY),
    FieldInfo("System.CreatedDate", "Created Date", FieldType.DATE_TIME),
    FieldInfo("System.ChangedDate", "Changed Date", FieldType.DATE_TIME),
    FieldInfo("System.Tags", "Tags", FieldType.TAGS),
    FieldInfo("System.History", "History", FieldType.HTML),
    FieldInfo("System.CommentCount", "Comment Count", FieldType.INTEGER),
    FieldInfo("System.Parent", "Parent", FieldType.INTEGER),
    FieldInfo("Microsoft.VSTS.Common.Priority", "Priority", FieldType.INTEGER),
    FieldInfo("Microsoft.VSTS.Common.StateChangeDate", "State Change Date", FieldType.DATE_TIME),
    FieldInfo("Microsoft.VSTS.Scheduling.StoryPoints", "Story Points", FieldType.DOUBLE),
    FieldInfo("Microsoft.VSTS.Scheduling.Effort", "Effort", FieldType.DOUBLE),
    FieldInfo("Microsoft.VSTS.Scheduling.RemainingWork", "Remaining Work", FieldType.DOUBLE),
    FieldInfo("Microsoft.VSTS.Scheduling.TargetDate", "Target Date", FieldType.DATE_TIME),
)
"""Every field this fake holds, with its reference name, friendly name and data type as the work item field index
(https://learn.microsoft.com/en-us/azure/devops/boards/work-items/guidance/work-item-field), the numeric fields page
(https://learn.microsoft.com/en-us/azure/devops/boards/queries/query-numeric) and the WIQL example's columns name
them. Tags are read as their own type: the operator page gives them `Contains` alone."""

_TEXTUAL = (FieldType.STRING, FieldType.TREE_PATH)
_NUMERIC = (FieldType.INTEGER, FieldType.DOUBLE)
_TAKES: dict[FieldType, frozenset[Op]] = {
    FieldType.STRING: frozenset({Op.EQ, Op.NE, Op.IN, Op.NOT_IN, Op.CONTAINS, Op.NOT_CONTAINS}),
    FieldType.TREE_PATH: frozenset({Op.EQ, Op.NE, Op.IN, Op.NOT_IN, Op.UNDER, Op.NOT_UNDER}),
    FieldType.INTEGER: frozenset({Op.EQ, Op.NE, Op.GT, Op.LT, Op.GE, Op.LE, Op.IN, Op.NOT_IN}),
    FieldType.DOUBLE: frozenset({Op.EQ, Op.NE, Op.GT, Op.LT, Op.GE, Op.LE, Op.IN, Op.NOT_IN}),
    FieldType.IDENTITY: frozenset({Op.EQ, Op.NE, Op.IN, Op.NOT_IN, Op.CONTAINS, Op.NOT_CONTAINS}),
    FieldType.HTML: frozenset({Op.CONTAINS_WORDS, Op.NOT_CONTAINS_WORDS}),
    FieldType.TAGS: frozenset({Op.CONTAINS, Op.NOT_CONTAINS}),
    FieldType.DATE_TIME: frozenset(),
}
"""Which operator each type takes, from the operator page's table (Title also takes `Contains Words`, as a field
indexed for full-text search). `In Group`, `Was Ever` and field-to-field comparisons are refused when read."""
_WORDS_TOO = frozenset({"System.Title"})
_NEGATED = frozenset({Op.NE, Op.NOT_IN, Op.NOT_CONTAINS, Op.NOT_CONTAINS_WORDS, Op.NOT_UNDER})


class Ambiguous(Exception):
    """The query's answer here is one the pages leave unsaid."""


def field_info(name: str) -> FieldInfo:
    """A field by its reference name or its friendly name, in any case; refused by name when this fake holds none."""
    wanted = name.strip().lower()
    found = next((f for f in FIELDS if wanted in (f.reference.lower(), f.name.lower())), None)
    if found is None:
        raise NotServed(f"the field {name!r}: this fake holds no such field")
    return found


@dataclass(frozen=True)
class Context:
    """What a clause is read against: the project the URL names (for `@project`), and each user by id."""

    project: str | None
    users: dict[str, wire.StoredUser]


def check(node: Node | None) -> None:
    """Refuse, before reading any work item, what no work item could make answerable."""
    if node is None:
        return
    if isinstance(node, And | Or):
        for part in node.parts:
            check(part)
        return
    info = field_info(node.field)
    takes = _TAKES[info.type] | (
        frozenset({Op.CONTAINS_WORDS, Op.NOT_CONTAINS_WORDS}) if info.reference in _WORDS_TOO else frozenset()
    )
    if info.reference == "System.History":
        raise NotServed(
            "System.History in a WIQL clause: it is searched over every revision's text, which this fake keeps as "
            "comments"
        )
    if info.type is FieldType.DATE_TIME:
        raise NotServed(
            f"the DateTime field {info.reference} in a WIQL clause: its literal is read in the caller's locale and "
            "time zone, which a REST call does not carry"
        )
    if node.op not in takes:
        raise NotServed(f"the operator {node.op.value.upper()} on {info.reference} ({info.type.value})")
    for value in node.values:
        if value.kind is ValueKind.PROJECT and info.reference != "System.TeamProject":
            raise NotServed(f"@project compared with {info.reference}: this fake reads it with Team Project only")
        if node.op in (Op.CONTAINS_WORDS, Op.NOT_CONTAINS_WORDS) and len(value.text) > 100:
            raise NotServed("a CONTAINS WORDS phrase over 100 characters, the documented limit")


def matches(node: Node | None, item: wire.StoredWorkItem, context: Context) -> bool:
    if node is None:
        return True
    if isinstance(node, And):
        return all(matches(p, item, context) for p in node.parts)
    if isinstance(node, Or):
        return any(matches(p, item, context) for p in node.parts)
    return _clause(node, item, context)


def _clause(clause: Clause, item: wire.StoredWorkItem, context: Context) -> bool:
    info = field_info(clause.field)
    held = _held(info, item)
    blank = [v for v in clause.values if v.kind is ValueKind.TEXT and v.text == ""]
    if held is None and clause.op in _NEGATED and len(blank) < len(clause.values):
        raise Ambiguous(f"what an empty {info.reference} answers {clause.op.value.upper()}")
    if held is None and clause.op in (Op.GT, Op.LT, Op.GE, Op.LE):
        raise Ambiguous(f"what an empty {info.reference} answers {clause.op.value}")
    folded = _answer(clause, info, held, item, context, fold=True)
    exact = _answer(clause, info, held, item, context, fold=False)
    if folded is not exact:
        raise Ambiguous(f"whether {info.reference} {clause.op.value.upper()} minds letter case")
    return exact


def _held(info: FieldInfo, item: wire.StoredWorkItem) -> JsonValue:
    if info.reference == "System.Id":
        return item.id
    if info.reference == "System.Rev":
        return item.rev
    value = item.fields[info.reference] if info.reference in item.fields else None
    return None if value == "" else value


def _answer(
    clause: Clause, info: FieldInfo, held: JsonValue, item: wire.StoredWorkItem, context: Context, *, fold: bool
) -> bool:
    op = clause.op
    positive = {Op.NE: Op.EQ, Op.NOT_IN: Op.IN, Op.NOT_CONTAINS: Op.CONTAINS,
                Op.NOT_CONTAINS_WORDS: Op.CONTAINS_WORDS, Op.NOT_UNDER: Op.UNDER}  # fmt: skip
    if op in positive:
        return not _positive(positive[op], clause.values, info, held, context, fold)
    return _positive(op, clause.values, info, held, context, fold)


def _norm(text: str, fold: bool) -> str:
    return text.casefold() if fold else text


def _positive(op: Op, values: list[Value], info: FieldInfo, held: JsonValue, context: Context, fold: bool) -> bool:
    if op in (Op.EQ, Op.IN):
        return any(_equal(v, info, held, context, fold) for v in values)
    value = values[0]
    if op in (Op.GT, Op.LT, Op.GE, Op.LE):
        number = _as_number(value, info)
        if not isinstance(held, int | float):
            return False
        compare: dict[Op, Callable[[float, float], bool]] = {
            Op.GT: lambda a, b: a > b, Op.LT: lambda a, b: a < b, Op.GE: lambda a, b: a >= b, Op.LE: lambda a, b: a <= b
        }  # fmt: skip
        return compare[op](float(held), number)
    if held is None:
        return False
    if op is Op.UNDER:
        path, node = _norm(str(held), fold), _norm(value.text, fold)
        return path == node or path.startswith(node + "\\")
    if op is Op.CONTAINS:
        if info.type is FieldType.TAGS:
            return any(_norm(value.text, fold) in _norm(tag, fold) for tag in _tags(str(held)))
        texts = _identity_texts(held, context) if info.type is FieldType.IDENTITY else [str(held)]
        return any(_norm(value.text, fold) in _norm(t, fold) for t in texts)
    if op is Op.CONTAINS_WORDS:
        return _has_words(str(held), value.text, fold)
    raise NotServed(f"the operator {op.value.upper()} on {info.reference}")


def _equal(value: Value, info: FieldInfo, held: JsonValue, context: Context, fold: bool) -> bool:
    if value.kind is ValueKind.PROJECT:
        if context.project is None:
            raise NotServed("@project in a query whose URL names no project")
        return isinstance(held, str) and _norm(held, fold) == _norm(context.project, fold)
    if value.kind is ValueKind.TEXT and value.text == "":
        return held is None
    if info.type in _NUMERIC:
        return isinstance(held, int | float) and float(held) == _as_number(value, info)
    if held is None:
        return False
    if info.type is FieldType.IDENTITY:
        return any(_norm(value.text, fold) == _norm(t, fold) for t in _identity_texts(held, context))
    if info.type in _TEXTUAL:
        return _norm(value.text, fold) == _norm(str(held), fold)
    raise NotServed(f"= on {info.reference}")


def _as_number(value: Value, info: FieldInfo) -> float:
    if value.kind is ValueKind.NUMBER or (value.kind is ValueKind.TEXT and _is_number(value.text)):
        return float(value.text)
    raise NotServed(
        f"a value that is not a number compared with {info.reference}: what Azure DevOps answers is not documented"
    )


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


def _identity_texts(held: JsonValue, context: Context) -> list[str]:
    """How a query may name a user: `Name <mail>` (the WIQL page's examples), the mail, or the display name."""
    user = context.users[str(held)] if str(held) in context.users else None
    if user is None:
        return []
    return [f"{user.displayName} <{user.mail}>", user.mail, user.displayName]


def _tags(text: str) -> list[str]:
    return [t.strip() for t in text.split(";") if t.strip()]


_TAG = re.compile(r"<[^>]*>")
_WORD = re.compile(r"\w+")


def _has_words(text: str, phrase: str, fold: bool) -> bool:
    """The phrase's words, in order and next to each other, among the field's (its markup taken out); a trailing `*`
    on the last word matches any word it begins (the operator page: "supports trailing wildcard")."""
    if "*" in phrase.rstrip("*") or phrase.count("*") > 1:
        raise NotServed("a CONTAINS WORDS wildcard other than one at the end of the phrase")
    words = [_norm(w, fold) for w in _WORD.findall(_TAG.sub(" ", text))]
    wanted = [_norm(w, fold) for w in _WORD.findall(phrase)]
    prefix = phrase.rstrip().endswith("*")
    if not wanted:
        raise NotServed("a CONTAINS WORDS phrase holding no word")
    for start in range(len(words) - len(wanted) + 1):
        window = words[start : start + len(wanted)]
        if window[:-1] == wanted[:-1] and (window[-1].startswith(wanted[-1]) if prefix else window[-1] == wanted[-1]):
            return True
    return False


def ordered(found: list[wire.StoredWorkItem], query: Query) -> list[wire.StoredWorkItem]:
    """`found` in the order the query asks for; refused where that order is not documented."""
    if not query.order:
        if len(found) > 1:
            raise Ambiguous("the order of more than one work item with no ORDER BY")
        return found
    keys = [(field_info(s.field), s.descending) for s in query.order]
    for info, _ in keys:
        if info.type in (FieldType.IDENTITY, FieldType.HTML, FieldType.TAGS):
            raise NotServed(f"ORDER BY {info.reference} ({info.type.value})")

    def key(item: wire.StoredWorkItem, info: FieldInfo) -> str | float | datetime:
        held = _held(info, item)
        if held is None:
            raise Ambiguous(f"where a work item with no {info.reference} sorts")
        if info.type is FieldType.DATE_TIME:
            return datetime.fromisoformat(str(held))
        if isinstance(held, bool) or not isinstance(held, int | float | str):
            raise NotServed(f"ORDER BY {info.reference} holding {held!r}")
        return held

    def compare(a: wire.StoredWorkItem, b: wire.StoredWorkItem) -> int:
        for info, descending in keys:
            left, right = key(a, info), key(b, info)
            if isinstance(left, str) and isinstance(right, str):
                exact, folded = _sign(left, right), _sign(left.casefold(), right.casefold())
                if exact != folded:
                    raise Ambiguous(f"whether ORDER BY {info.reference} minds letter case")
                found = exact
            elif isinstance(left, datetime) and isinstance(right, datetime):
                found = _sign_time(left, right)
            elif isinstance(left, int | float) and isinstance(right, int | float):
                found = _sign_number(float(left), float(right))
            else:
                raise Ambiguous(f"how ORDER BY {info.reference} orders values of different kinds")
            if found:
                return -found if descending else found
        raise Ambiguous("the order of two work items every ORDER BY field holds equal")

    return sorted(found, key=cmp_to_key(compare))


def _sign(left: str, right: str) -> int:
    return 0 if left == right else (1 if left > right else -1)


def _sign_time(left: datetime, right: datetime) -> int:
    return 0 if left == right else (1 if left > right else -1)


def _sign_number(left: float, right: float) -> int:
    return 0 if left == right else (1 if left > right else -1)
