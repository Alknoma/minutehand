"""Linear's filters (`IssueFilter`, `UserFilter`, ...), read against the world as Linear's filtering page describes
them (https://linear.app/developers/filtering) and the schema words each input.

A filter is an object of conditions, every one of which must hold ("Multiple conditions in one filter are combined
with AND by default"); `and` lists more of them, `or` alternatives of which one must hold ("Alternative conditions;
the issue must match at least one. Other fields at this level must still match. An empty list adds no condition",
`IssueFilter.or`). A condition on a field of the subject is a comparator (`eq`, `neq`, `in`, `nin`; `lt`, `lte`,
`gt`, `gte` on numbers and dates; `null` on optional fields; the string operators); one on a related object is that
object's filter; one on labels matches when some label does, or with `every` when all do.

A condition this fake does not serve, on a filter or comparator Linear's schema gives it, is refused by name; one
the schema does not give the input at all is refused by name too, since Linear's words for it are not recorded.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from pydantic import JsonValue

from minutehand.adapters.providers.linear import surface, wire
from minutehand.adapters.providers.linear.state import LinearWorld
from minutehand.domain.errors import NotServed

Subject = (
    wire.LinearIssue
    | wire.LinearUser
    | wire.LinearTeam
    | wire.LinearState
    | wire.LinearLabel
    | wire.LinearCycle
    | wire.LinearComment
)
Scalar = str | float | int | bool | date | datetime | None
Got = Scalar | Subject | list[Subject]

_DURATION = re.compile(r"^(-)?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")

_STRING = frozenset(
    {
        "eq",
        "neq",
        "in",
        "nin",
        "eqIgnoreCase",
        "neqIgnoreCase",
        "startsWith",
        "startsWithIgnoreCase",
        "notStartsWith",
        "endsWith",
        "notEndsWith",
        "contains",
        "containsIgnoreCase",
        "notContains",
        "notContainsIgnoreCase",
        "null",
    }
)
_ORDERED = frozenset({"eq", "neq", "in", "nin", "lt", "lte", "gt", "gte", "null"})
_ID = frozenset({"eq", "neq", "in", "nin"})
_BOOLEAN = frozenset({"eq", "neq"})
_EXCLUDING = frozenset(
    {"neq", "nin", "neqIgnoreCase", "notStartsWith", "notEndsWith", "notContains", "notContainsIgnoreCase"}
)
_ID_COMPARATORS = frozenset({"IDComparator", "IssueIDComparator"})


def _named(spelled: str) -> str:
    """`[IssueFilter!]` as `IssueFilter`."""
    return spelled.strip("[]!").rstrip("!")


def _input(type_name: str, key: str) -> str:
    fields = surface.INPUTS[type_name]
    if key not in fields:
        raise wire.undocumented(f"`{key}` in a {type_name}, which Linear's schema does not give it")
    return fields[key]


def _object(value: JsonValue, what: str) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        raise wire.undocumented(f"a {what} that is not an input object")
    return value


@dataclass(frozen=True)
class Filtering:
    """Filters read against one world, for one caller, at one moment."""

    linear: LinearWorld
    caller: str
    now: datetime

    # ------------------------------------------------------------------ what each filter reads

    def _fields(self, type_name: str) -> dict[str, Callable[[Subject], Got]]:
        world = self.linear
        if type_name in ("IssueFilter", "NullableIssueFilter"):
            return {
                "id": lambda s: _as(s, wire.LinearIssue).id,
                "title": lambda s: _as(s, wire.LinearIssue).title,
                "description": lambda s: _as(s, wire.LinearIssue).description,
                "priority": lambda s: float(_as(s, wire.LinearIssue).priority),
                "estimate": lambda s: _as(s, wire.LinearIssue).estimate,
                "number": lambda s: float(_as(s, wire.LinearIssue).number),
                "dueDate": lambda s: _day(_as(s, wire.LinearIssue).due_date),
                "createdAt": lambda s: _moment(_as(s, wire.LinearIssue).created_at),
                "updatedAt": lambda s: _moment(_as(s, wire.LinearIssue).updated_at),
                "completedAt": lambda s: _moment(_as(s, wire.LinearIssue).completed_at),
                "startedAt": lambda s: _moment(_as(s, wire.LinearIssue).started_at),
                "canceledAt": lambda s: _moment(_as(s, wire.LinearIssue).canceled_at),
                "state": lambda s: world.state_of(_as(s, wire.LinearIssue)),
                "team": lambda s: world.team(_as(s, wire.LinearIssue).team),
                "assignee": lambda s: _maybe(world.user, _as(s, wire.LinearIssue).assignee),
                "creator": lambda s: _maybe(world.user, _as(s, wire.LinearIssue).creator),
                "cycle": lambda s: _maybe(world.cycle, _as(s, wire.LinearIssue).cycle),
                "parent": lambda s: _maybe(world.issue, _as(s, wire.LinearIssue).parent),
                "labels": lambda s: _labels(world, _as(s, wire.LinearIssue)),
            }
        if type_name in ("UserFilter", "NullableUserFilter"):
            return {
                "id": lambda s: _as(s, wire.LinearUser).id,
                "name": lambda s: _as(s, wire.LinearUser).name,
                "displayName": lambda s: _as(s, wire.LinearUser).display_name,
                "email": lambda s: _as(s, wire.LinearUser).email,
                "active": lambda s: _as(s, wire.LinearUser).active,
                "admin": lambda s: _as(s, wire.LinearUser).admin,
                "app": lambda s: _as(s, wire.LinearUser).app,
                "isMe": lambda s: _as(s, wire.LinearUser).id == self.caller,
            }
        if type_name in ("TeamFilter", "NullableTeamFilter"):
            return {
                "id": lambda s: _as(s, wire.LinearTeam).id,
                "key": lambda s: _as(s, wire.LinearTeam).key,
                "name": lambda s: _as(s, wire.LinearTeam).name,
                "description": lambda s: _as(s, wire.LinearTeam).description,
                "parent": lambda s: _maybe(world.team, _as(s, wire.LinearTeam).parent),
                "ancestors": lambda s: _above(world, _as(s, wire.LinearTeam)),
            }
        if type_name == "WorkflowStateFilter":
            return {
                "id": lambda s: _as(s, wire.LinearState).id,
                "name": lambda s: _as(s, wire.LinearState).name,
                "type": lambda s: _as(s, wire.LinearState).type.value,
                "team": lambda s: world.team(_as(s, wire.LinearState).team),
            }
        if type_name in ("IssueLabelFilter", "IssueLabelCollectionFilter"):
            return {
                "id": lambda s: _as(s, wire.LinearLabel).id,
                "name": lambda s: _as(s, wire.LinearLabel).name,
                "team": lambda s: _maybe(world.team, _as(s, wire.LinearLabel).team),
                "isGroup": lambda s: _as(s, wire.LinearLabel).is_group,
                "parent": lambda s: _maybe(world.label, _as(s, wire.LinearLabel).parent),
            }
        if type_name in ("CycleFilter", "NullableCycleFilter"):
            return {
                "id": lambda s: _as(s, wire.LinearCycle).id,
                "number": lambda s: float(_as(s, wire.LinearCycle).number),
                "name": lambda s: _as(s, wire.LinearCycle).name,
                "team": lambda s: world.team(_as(s, wire.LinearCycle).team),
            }
        if type_name == "CommentFilter":
            return {
                "id": lambda s: _as(s, wire.LinearComment).id,
                "body": lambda s: _as(s, wire.LinearComment).body,
                "createdAt": lambda s: _moment(_as(s, wire.LinearComment).created_at),
                "user": lambda s: _maybe(world.user, _as(s, wire.LinearComment).user),
                "issue": lambda s: world.issue(_as(s, wire.LinearComment).issue),
            }
        raise NotServed(f"filtering by a {type_name}")

    # ------------------------------------------------------------------ matching

    def matches(self, type_name: str, given: JsonValue, subject: Subject | None) -> bool:
        """Whether `subject` passes the filter `given` of type `type_name`; a nullable filter's `null` asks whether
        there is a subject at all."""
        conditions = _object(given, type_name)
        if "null" in conditions:
            _input(type_name, "null")
            wanted = conditions["null"]
            if not isinstance(wanted, bool):
                raise wire.undocumented(f"`null` in a {type_name} that is not a boolean")
            rest = {k: v for k, v in conditions.items() if k != "null"}
            if (subject is None) != wanted:
                return False
            if subject is None:
                return True
            conditions = rest
        if subject is None:
            return False
        fields = self._fields(type_name)
        for key, value in conditions.items():
            spelled = _input(type_name, key)
            if key in ("and", "or"):
                branches = value if isinstance(value, list) else None
                if branches is None:
                    raise wire.undocumented(f"`{key}` in a {type_name} that is not a list")
                passed = [self.matches(_named(spelled), b, subject) for b in branches]
                if key == "and" and not all(passed):
                    return False
                if key == "or" and branches and not any(passed):
                    return False
                continue
            if key not in fields:
                raise NotServed(f"filtering a {type_name} by `{key}`")
            got = fields[key](subject)
            kind = _named(spelled)
            if not self._holds(kind, value, got):
                return False
        return True

    def _holds(self, kind: str, value: JsonValue, got: Got) -> bool:
        if kind.endswith("CollectionFilter"):
            if not isinstance(got, list):
                raise NotServed(f"a {kind} on a field that is not a list")
            return self._collection(kind, value, got)
        if kind.endswith("Filter"):
            if isinstance(got, list):
                raise NotServed(f"a {kind} on a list")
            if got is not None and not isinstance(got, Subject):
                raise NotServed(f"a {kind} on a value")
            return self.matches(kind, value, got)
        if got is None or isinstance(got, (str, float, int, bool, date, datetime)):
            return self._compare(kind, _object(value, kind), got)
        raise NotServed(f"a {kind} on an object")

    def _collection(self, kind: str, given: JsonValue, items: list[Subject]) -> bool:
        """`some` (and a condition given directly: "the default matches items with at least one matching label"),
        `every`; an empty list passes a filter made only of exclusions ("A filter made only of exclusions, such as
        id.nin, also matches an empty label list", `IssueLabelCollectionFilter.some` and `.every`)."""
        conditions = _object(given, kind)
        each = _EACH[kind] if kind in _EACH else None
        if each is None:
            raise NotServed(f"filtering by a {kind}")
        direct = {k: v for k, v in conditions.items() if k not in ("some", "every", "and", "or")}
        for key in conditions:
            _input(kind, key)
        for key, value in conditions.items():
            if key in ("and", "or"):
                branches = value if isinstance(value, list) else []
                passed = [self._collection(kind, b, items) for b in branches]
                if (key == "and" and not all(passed)) or (key == "or" and branches and not any(passed)):
                    return False
        checks: list[tuple[str, JsonValue]] = [("some", direct)] if direct else []
        checks += [(k, conditions[k]) for k in ("some", "every") if k in conditions]
        for how, wanted in checks:
            if not items:
                if not _only_exclusions(_object(wanted, each)):
                    return False
                continue
            passed = [self.matches(each, wanted, item) for item in items]
            if (how == "some" and not any(passed)) or (how == "every" and not all(passed)):
                return False
        return True

    def _compare(self, kind: str, comparator: dict[str, JsonValue], got: Scalar) -> bool:
        if kind in _ID_COMPARATORS:
            allowed = _ID
        elif kind in ("StringComparator", "NullableStringComparator"):
            allowed = _STRING
        elif kind in ("BooleanComparator",):
            allowed = _BOOLEAN
        elif kind in (
            "NumberComparator",
            "NullableNumberComparator",
            "EstimateComparator",
            "DateComparator",
            "NullableDateComparator",
            "NullableTimelessDateComparator",
        ):
            allowed = _ORDERED
        else:
            raise NotServed(f"comparing by a {kind}")
        for operator, operand in comparator.items():
            _input(kind, operator)
            if operator not in allowed:
                raise NotServed(f"`{operator}` in a {kind}")
            if not self._operator(kind, operator, operand, got):
                return False
        return True

    def _operator(self, kind: str, operator: str, operand: JsonValue, got: Scalar) -> bool:
        if operator == "null":
            if not isinstance(operand, bool):
                raise wire.undocumented(f"`null` in a {kind} that is not a boolean")
            return (got is None) == operand
        if operator in ("in", "nin"):  # enum-lint: exempt an operator of Linear's filter inputs
            if not isinstance(operand, list):
                raise wire.undocumented(f"`{operator}` in a {kind} that is not a list")
            found = any(self._equal(kind, got, item) for item in operand)
            return found if operator == "in" else not found  # enum-lint: exempt an operator of Linear's filter inputs
        if operator in ("eq", "neq"):
            same = self._equal(kind, got, operand)
            return same if operator == "eq" else not same
        if got is None and operator in _EXCLUDING:
            raise wire.undocumented(f"`{operator}` in a {kind} on a field that holds nothing")
        if got is None:
            return False
        if isinstance(got, str) and not isinstance(got, bool):
            return _text(operator, got, operand, kind)
        if operator in ("lt", "lte", "gt", "gte"):
            limit = self._operand(kind, operand)
            if isinstance(got, bool) or limit is None or isinstance(limit, bool):
                raise wire.undocumented(f"`{operator}` in a {kind} on this value")
            left, right = _comparable(got, limit)
            return {"lt": left < right, "lte": left <= right, "gt": left > right, "gte": left >= right}[operator]
        raise NotServed(f"`{operator}` in a {kind}")

    def _equal(self, kind: str, got: Scalar, operand: JsonValue) -> bool:
        if kind in _ID_COMPARATORS:
            return isinstance(got, str) and isinstance(operand, str) and got.lower() == operand.lower()
        wanted = self._operand(kind, operand)
        if got is None or wanted is None:
            return got is None and wanted is None
        if isinstance(got, (date, datetime)) or isinstance(wanted, (date, datetime)):
            left, right = _comparable(got, wanted)
            return left == right
        return got == wanted

    def _operand(self, kind: str, operand: JsonValue) -> Scalar:
        """An operand as the comparator reads it: a date or a moment, or a duration from now ("Inputs also accept
        ISO 8601 durations relative to the request time", the schema's `DateTimeOrDuration`); else as sent."""
        if kind in ("DateComparator", "NullableDateComparator"):
            return self._when(operand, kind)
        if kind == "NullableTimelessDateComparator":
            moment = self._when(operand, kind)
            return moment.date() if isinstance(moment, datetime) else moment
        if isinstance(operand, (dict, list)):
            raise wire.undocumented(f"an operand of a {kind} that is not a scalar")
        return operand

    def _when(self, operand: JsonValue, kind: str) -> datetime | date | None:
        if operand is None:
            return None
        if not isinstance(operand, str):
            raise wire.undocumented(f"an operand of a {kind} that is not a string")
        duration = _DURATION.match(operand)
        if duration is not None and operand not in ("P", "-P"):
            sign, weeks, days, hours, minutes, seconds = duration.groups()
            step = timedelta(
                weeks=int(weeks or 0),
                days=int(days or 0),
                hours=int(hours or 0),
                minutes=int(minutes or 0),
                seconds=int(seconds or 0),
            )
            return self.now - step if sign else self.now + step
        if len(operand) == 10:
            try:
                return datetime.combine(date.fromisoformat(operand), datetime.min.time(), tzinfo=UTC)
            except ValueError as error:
                raise wire.undocumented(f"an operand of a {kind} that is not a date") from error
        try:
            return wire.parse_stamp(operand)
        except ValueError as error:
            raise NotServed(f"the operand {operand!r} of a {kind}, which this fake does not read") from error

    # ------------------------------------------------------------------ refusals before anything runs

    def uuid_refusals(self, type_name: str, given: JsonValue) -> list[JsonValue]:
        """Each `eq` on an id that is not a UUID, nested as Linear nests it (observed: `filter: { assignee: { id: {
        eq: "nope" } } }` is "Argument Validation Error" with `"constraints":{"isUuid":"eq must be a UUID"}` under
        each level it sits at, https://github.com/brekkylab/backlot/issues/370)."""
        if not isinstance(given, dict):
            return []
        found: list[JsonValue] = []
        for key, value in given.items():
            spelled = surface.INPUTS[type_name][key] if key in surface.INPUTS[type_name] else None
            if spelled is None:
                continue
            kind = _named(spelled)
            if kind in _ID_COMPARATORS and isinstance(value, dict):
                children: list[JsonValue] = []
                for operator, operand in value.items():
                    if isinstance(operand, str) and not wire.is_uuid(operand):
                        if operator != "eq":
                            raise wire.undocumented(f"`{operator}` in a {kind} given something that is not a UUID")
                        children.append(
                            wire.constraint(value, operand, operator, {"isUuid": f"{operator} must be a UUID"})
                        )
                if children:
                    found.append(wire.constraint(given, value, key, None, children))
            elif kind in surface.INPUTS and kind.endswith("Filter") and spelled.startswith("["):
                if any(self.uuid_refusals(kind, b) for b in (value if isinstance(value, list) else [])):
                    raise wire.undocumented(f"an id that is not a UUID inside `{key}`")
            elif kind in surface.INPUTS and kind.endswith("Filter"):
                children = self.uuid_refusals(kind, value)
                if children:
                    found.append(wire.constraint(given, value, key, None, children))
        return found


def _as[Wanted: Subject](subject: Subject, wanted: type[Wanted]) -> Wanted:
    if not isinstance(subject, wanted):
        raise TypeError(f"a {type(subject).__name__} read as a {wanted.__name__}")
    return subject


def _maybe[Found: Subject](find: Callable[[str], Found | None], key: str | None) -> Found | None:
    return None if key is None else find(key)


def _above(world: LinearWorld, team: wire.LinearTeam) -> list[Subject]:
    found: list[Subject] = [*world.ancestors(team)]
    return found


def _labels(world: LinearWorld, issue: wire.LinearIssue) -> list[Subject]:
    found = [world.label(i) for i in issue.labels]
    return [label for label in found if label is not None]


def _moment(value: str | None) -> datetime | None:
    return None if value is None else wire.parse_stamp(value)


def _day(value: str | None) -> date | None:
    return None if value is None else date.fromisoformat(value)


def _comparable(left: Scalar, right: Scalar) -> tuple[float, float]:
    """Two numbers, dates or moments as numbers that order as they do."""

    def number(value: Scalar) -> float:
        if isinstance(value, datetime):
            return value.timestamp()
        if isinstance(value, date):
            return datetime.combine(value, datetime.min.time(), tzinfo=UTC).timestamp()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
        raise wire.undocumented("a comparison of values of different kinds")

    if isinstance(left, date) and not isinstance(left, datetime) and isinstance(right, datetime):
        right = right.date()
    return number(left), number(right)


def _text(operator: str, got: str, operand: JsonValue, kind: str) -> bool:
    """The string operators, matching the operand as written unless the operator says to ignore case (observed:
    "no issue for an operand whose case differs from the stored text: `contains: "BACKLOT"` ... `containsIgnoreCase`
    returned them for both cases", https://github.com/brekkylab/backlot/issues/1529)."""
    if not isinstance(operand, str):
        raise wire.undocumented(f"`{operator}` in a {kind} given something that is not a string")
    folded, wanted = got.casefold(), operand.casefold()
    match operator:
        case "eqIgnoreCase":
            return folded == wanted
        case "neqIgnoreCase":
            return folded != wanted
        case "startsWith":
            return got.startswith(operand)
        case "startsWithIgnoreCase":
            return folded.startswith(wanted)
        case "notStartsWith":
            return not got.startswith(operand)
        case "endsWith":
            return got.endswith(operand)
        case "notEndsWith":
            return not got.endswith(operand)
        case "contains":  # enum-lint: exempt an operator of Linear's filter inputs
            return operand in got
        case "containsIgnoreCase":
            return wanted in folded
        case "notContains":
            return operand not in got
        case "notContainsIgnoreCase":
            return wanted not in folded
        case _:
            raise NotServed(f"`{operator}` in a {kind}")


_EACH = {"IssueLabelCollectionFilter": "IssueLabelFilter", "TeamCollectionFilter": "TeamFilter"}
"""The filter each served collection filter reads its items with."""


def _only_exclusions(conditions: dict[str, JsonValue]) -> bool:
    """Whether every comparator of the filter only excludes."""
    if not conditions:
        return False
    for value in conditions.values():
        if not isinstance(value, dict) or not value or not set(value) <= _EXCLUDING:
            return False
    return True
