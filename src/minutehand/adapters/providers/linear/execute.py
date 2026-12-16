"""One request to Linear's GraphQL endpoint, read, checked and answered as Linear answers it.

1. **Read.** The document is read (`adapters.graphql`, named fragments and several operations admitted); one that
   does not parse is Linear's 400 `GRAPHQL_PARSE_FAILED` where its words are recorded, else refused by name.
2. **Validated** against Linear's schema (`surface`): a field the type does not have is Linear's 400
   `GRAPHQL_VALIDATION_FAILED`, "Cannot query field "x" on type "T".", and a declared variable no field uses is
   "Variable "$x" is never used.". Nothing runs.
3. **Served?** Every root field, field and argument the document asks for must be one this provider answers; the
   first that is not is refused by name (501). Nothing runs.
4. **Arguments** each root field refuses as it starts ("Argument Validation Error", `INVALID_INPUT`), before any
   lookup (observed: https://github.com/brekkylab/backlot/issues/1067).
5. **Run.** Root fields in order; a root that names nothing (`Entity not found`) is an error beside the others,
   and `data` is null, every served root field being non-null.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from pydantic import JsonValue

from minutehand.adapters.graphql import (
    Enum,
    Field,
    Fragment,
    Grammar,
    Operation,
    ParseError,
    Selection,
    Unparsed,
    Value,
    Variable,
    read,
)
from minutehand.adapters.providers.linear import surface, wire
from minutehand.adapters.providers.linear.filters import Filtering, Subject
from minutehand.adapters.providers.linear.mutations import Mutations
from minutehand.adapters.providers.linear.state import ORGANIZATION_ID, LinearWorld, issue_ref, record_ref
from minutehand.domain import world as recorded
from minutehand.domain.errors import NotServed

GRAMMAR = Grammar(named_fragments=True, many_operations=True)
_PAGE = frozenset({"first", "last", "after", "before", "includeArchived", "orderBy"})
ROOT_ARGUMENTS: dict[str, frozenset[str]] = {
    "viewer": frozenset(),
    "organization": frozenset(),
    "issuePriorityValues": frozenset(),
    "user": frozenset({"id"}),
    "team": frozenset({"id"}),
    "teamMembership": frozenset({"id"}),
    "workflowState": frozenset({"id"}),
    "issue": frozenset({"id"}),
    "issueLabel": frozenset({"id"}),
    "comment": frozenset({"id"}),
    "cycle": frozenset({"id"}),
    "users": _PAGE | {"filter", "includeDisabled"},
    "teams": _PAGE | {"filter"},
    "teamMemberships": _PAGE,
    "workflowStates": _PAGE | {"filter"},
    "issues": _PAGE | {"filter", "sort"},
    "searchIssues": _PAGE | {"filter", "term", "teamId", "includeComments"},
    "issueLabels": _PAGE | {"filter"},
    "comments": _PAGE | {"filter"},
    "cycles": _PAGE | {"filter"},
    "issueCreate": frozenset({"input"}),
    "issueUpdate": frozenset({"id", "input"}),
    "issueDelete": frozenset({"id", "permanentlyDelete"}),
    "issueAddLabel": frozenset({"id", "labelId"}),
    "issueRemoveLabel": frozenset({"id", "labelId"}),
    "commentCreate": frozenset({"input"}),
    "issueRelationCreate": frozenset({"input"}),
    "teamCreate": frozenset({"input"}),
    "teamMembershipCreate": frozenset({"input"}),
    "issueLabelCreate": frozenset({"input"}),
}
"""Per served root field, the arguments it acts on; every other argument the schema gives it is refused by name."""
NESTED_ARGUMENTS = _PAGE | {"filter", "includeDisabled"}
"""What a served connection inside a type acts on, as far as the schema gives that connection each one."""
_FILTERS = {
    "users": "UserFilter",
    "teams": "TeamFilter",
    "workflowStates": "WorkflowStateFilter",
    "issues": "IssueFilter",
    "searchIssues": "IssueFilter",
    "issueLabels": "IssueLabelFilter",
    "comments": "CommentFilter",
    "cycles": "CycleFilter",
}
_OBSERVED_CONSTRAINTS = frozenset(
    {
        "first must not be less than 1",
        "first must not be greater than 250",
        "last must not be less than 1",
        "after cannot be used without at least one of first.",
        "before cannot be used without at least one of last.",
        "after is not a valid pagination cursor identifier",
        "before is not a valid pagination cursor identifier",
        "before cannot be used with after, first.",
        "first cannot be used with before, last.",
        "last cannot be used with after, first.",
    }
)
"""Every constraint text recorded of Linear (https://github.com/brekkylab/backlot/issues/370); a refusal that would
carry any other is refused by name instead."""


@dataclass(frozen=True)
class Context:
    linear: LinearWorld
    caller: wire.LinearUser
    now: datetime


@dataclass(frozen=True)
class Answer:
    status: int
    body: JsonValue


# --------------------------------------------------------------------------- reading and checking


def _operation(request: wire.GraphQLIn) -> Operation:
    try:
        document = read(request.query, GRAMMAR)
    except ParseError as error:
        if error.kind is Unparsed.SYNTAX and error.expected == "Name" and error.found == "":
            raise wire.parse_failed("Syntax Error: Expected Name, found <EOF>.", error.line, error.column) from error
        raise wire.undocumented(
            f"a document that does not read ({error.kind.value} at line {error.line}, column {error.column})"
        ) from error
    named = request.operationName
    if named is not None:
        found = [o for o in document.operations if o.name == named]
        if len(found) != 1:
            raise wire.undocumented(f"an operationName {named!r} that names no one operation of the document")
        chosen = found[0]
    elif len(document.operations) == 1:
        chosen = document.operations[0]
    else:
        raise wire.undocumented("a document of several operations sent without an operationName")
    if chosen.kind == "subscription":
        raise NotServed("subscriptions")
    return chosen


def _distance(a: str, b: str) -> int:
    """The optimal string alignment distance graphql-js measures suggestions by."""
    rows = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        rows[i][0] = i
    for j in range(len(b) + 1):
        rows[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            rows[i][j] = min(rows[i - 1][j] + 1, rows[i][j - 1] + 1, rows[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                rows[i][j] = min(rows[i][j], rows[i - 2][j - 2] + 1)
    return rows[len(a)][len(b)]


def _suggested(name: str, options: Sequence[str]) -> bool:
    """Whether graphql-js would suggest a field for `name`: the recorded refusal carries no suggestion, so one that
    would is not answered in Linear's words."""
    threshold = len(name) * 4 // 10 + 1
    for option in options:
        if option.lower() == name.lower():
            return True
        if abs(len(option) - len(name)) <= threshold and _distance(option.lower(), name.lower()) <= threshold:
            return True
    return False


def _fields_of(on: str) -> dict[str, surface.Typed] | None:
    if on == "Query":
        return surface.QUERY
    if on == "Mutation":
        return surface.MUTATION
    return surface.OBJECTS[on] if on in surface.OBJECTS else None


def _validate(selections: list[Selection], on: str, errors: list[wire.Refusal]) -> None:
    fields = _fields_of(on)
    if fields is None:
        return
    for selection in selections:
        if isinstance(selection, Fragment):
            if selection.on != on:
                raise wire.undocumented(f"a fragment on {selection.on} inside {on}")
            _validate(selection.selections, on, errors)
            continue
        if selection.name == "__typename":
            if selection.arguments or selection.selections is not None:
                raise wire.undocumented("`__typename` with arguments or selections")
            continue
        if selection.name.startswith("__"):
            raise NotServed(f"introspection (`{selection.name}`)")
        if selection.name not in fields:
            if _suggested(selection.name, list(fields)):
                raise wire.undocumented(f"`{on}.{selection.name}`, a field Linear would suggest another for")
            message = f'Cannot query field "{selection.name}" on type "{on}".'
            errors.append(wire.validation_failed(message, selection.line, selection.column))
            continue
        typed = fields[selection.name]
        for argument in selection.arguments:
            if argument not in typed.arguments:
                raise wire.undocumented(f"the argument `{argument}`, which `{on}.{selection.name}` does not take")
        missing = [a for a in typed.required if a not in selection.arguments]
        if missing:
            raise wire.undocumented(f"`{on}.{selection.name}` without its required {missing}")
        if typed.leaf and selection.selections is not None:
            raise wire.undocumented(f"selections on `{on}.{selection.name}`, which is a scalar")
        if not typed.leaf and selection.selections is None:
            raise wire.undocumented(f"`{on}.{selection.name}` with no selections")
        if selection.selections is not None:
            _validate(selection.selections, typed.returns, errors)


def _served(selections: list[Selection], on: str, variables: dict[str, JsonValue]) -> None:
    """Every field and argument the document asks for is one this provider serves. An argument bound to a variable the
    request does not supply has no value and is not asked for ("if hasValue is false ... no entry in coercedValues",
    https://spec.graphql.org/October2021/#sec-Coercing-Field-Arguments)."""
    fields = _fields_of(on)
    assert fields is not None
    for selection in selections:
        if isinstance(selection, Fragment):
            _served(selection.selections, on, variables)
            continue
        if selection.name == "__typename":
            continue
        typed = fields[selection.name]
        if on in ("Query", "Mutation"):
            served = surface.SERVED_QUERY if on == "Query" else surface.SERVED_MUTATION
            if selection.name not in served:
                raise NotServed(f"the {on.lower()} field `{selection.name}`")
            allowed = ROOT_ARGUMENTS[selection.name]
        else:
            if on not in surface.SERVED_FIELDS or selection.name not in surface.SERVED_FIELDS[on]:
                raise NotServed(f"`{on}.{selection.name}`")
            allowed = NESTED_ARGUMENTS & frozenset(typed.arguments)
        for argument, value in selection.arguments.items():
            if argument not in allowed and not _absent(value, variables):
                raise NotServed(f"the argument `{argument}` of `{on}.{selection.name}`")
        if selection.selections is not None:
            _served(selection.selections, typed.returns, variables)


def _variables_used(selections: list[Selection], into: set[str]) -> None:
    def used(value: Value) -> None:
        if isinstance(value, Variable):
            into.add(value.name)
        elif isinstance(value, list):
            for item in value:
                used(item)
        elif isinstance(value, dict):
            for item in value.values():
                used(item)

    for selection in selections:
        if isinstance(selection, Field):
            for value in selection.arguments.values():
                used(value)
        if selection.selections is not None:
            _variables_used(selection.selections, into)


def _variables(operation: Operation, given: dict[str, JsonValue]) -> tuple[dict[str, JsonValue], list[wire.Refusal]]:
    used: set[str] = set()
    _variables_used(operation.selections, used)
    declared = {d.name: d for d in operation.declared}
    undeclared = sorted(used - set(declared))
    if undeclared:
        raise wire.undocumented(f"the variables {undeclared}, used and never declared")
    errors: list[wire.Refusal] = []
    for declaration in operation.declared:
        if declaration.name in used:
            continue
        if operation.name is not None:
            raise wire.undocumented(f"the variable ${declaration.name}, never used in the named operation")
        message = f'Variable "${declaration.name}" is never used.'
        errors.append(wire.validation_failed(message, declaration.line, declaration.column))
    values: dict[str, JsonValue] = {}
    for name, declaration in declared.items():
        if name in given:
            values[name] = given[name]
        elif declaration.has_default:
            values[name] = _constant(declaration.default)
        elif declaration.required:
            raise wire.undocumented(f"the required variable ${name}, not given")
    return values, errors


def _constant(value: Value) -> JsonValue:
    if isinstance(value, Variable):
        raise wire.undocumented("a variable's default that names a variable")
    if isinstance(value, Enum):
        return value.name
    if isinstance(value, list):
        return [_constant(v) for v in value]
    if isinstance(value, dict):
        return {k: _constant(v) for k, v in value.items()}
    return value


def execute(request: wire.GraphQLIn, context: Context) -> Answer:
    """Linear's answer to one request; a request Linear refuses before running it is raised (`wire.Refusal`), and
    anything it does that this provider does not serve is refused by name (`NotServed`)."""
    operation = _operation(request)
    root = "Mutation" if operation.kind == "mutation" else "Query"
    errors: list[wire.Refusal] = []
    _validate(operation.selections, root, errors)
    variables, unused = _variables(operation, request.variables or {})
    errors += unused
    if len(errors) > 1:
        raise wire.undocumented("a document that fails validation more than once (Linear's order for them)")
    if errors:
        raise errors[0]
    _served(operation.selections, root, variables)
    run = _Run(context, variables)
    return run.operation(operation.selections, root)


# --------------------------------------------------------------------------- running


Node = Subject | wire.LinearMembership | wire.LinearRelation


@dataclass(frozen=True)
class Page:
    nodes: list[Node]
    has_next: bool
    has_previous: bool


@dataclass
class _Run:
    context: Context
    variables: dict[str, JsonValue]
    errors: list[JsonValue] = field(default_factory=list)

    @property
    def linear(self) -> LinearWorld:
        return self.context.linear

    @property
    def filtering(self) -> Filtering:
        return Filtering(self.linear, self.context.caller.id, self.context.now)

    # ------------------------------------------------------------------ values

    def _value(self, value: Value) -> JsonValue:
        if isinstance(value, Variable):
            return self.variables[value.name] if value.name in self.variables else None
        if isinstance(value, Enum):
            return value.name
        if isinstance(value, list):
            return [self._value(v) for v in value]
        if isinstance(value, dict):
            return {k: self._value(v) for k, v in value.items() if not _absent(v, self.variables)}
        return value

    def arguments(self, at: Field) -> dict[str, JsonValue]:
        """The arguments given: one whose variable was not sent is not given."""
        return {k: self._value(v) for k, v in at.arguments.items() if not _absent(v, self.variables)}

    def select(self, selections: list[Selection], on: str, resolve: Callable[[Field], JsonValue]) -> JsonValue:
        answer: dict[str, JsonValue] = {}
        for selection in selections:
            if isinstance(selection, Fragment):
                nested = self.select(selection.selections, on, resolve)
                assert isinstance(nested, dict)
                answer.update(nested)
                continue
            answer[selection.key] = on if selection.name == "__typename" else resolve(selection)
        return answer

    # ------------------------------------------------------------------ the operation

    def operation(self, selections: list[Selection], root: str) -> Answer:
        fields = _flat(selections)
        refused: list[JsonValue] = []
        for at in fields:
            if root == "Query" and at.name in _CONNECTIONS:
                found = self._refused(at)
                if found is not None:
                    refused.append(found.entry)
        if refused:
            return Answer(200, {"errors": refused, "data": None})
        data: dict[str, JsonValue] = {}
        mutations = Mutations(self.linear, self.context.caller, self.context.now)
        for at in fields:
            try:
                if at.name == "__typename":
                    data[at.key] = root
                elif root == "Mutation":
                    data[at.key] = self._mutation(mutations, at)
                else:
                    data[at.key] = self._query(at)
            except wire.FieldError as error:
                self.errors.append(error.entry)
        if self.errors:
            return Answer(200, {"errors": self.errors, "data": None})
        return Answer(200, {"data": data})

    def _refused(self, at: Field) -> wire.FieldError | None:
        """The root field's arguments, refused as it starts, before any lookup."""
        given = self.arguments(at)
        paging = _page_refusals({k: given[k] for k in ("first", "last", "after", "before") if k in given}, given)
        ids: list[JsonValue] = []
        if at.name in _FILTERS and "filter" in given:
            ids = self.filtering.uuid_refusals(_FILTERS[at.name], given["filter"])
        if paging and ids:
            raise wire.undocumented("a page and a filter refused at once (Linear's order for them)")
        if ids:
            return wire.argument_invalid([at.key], at.line, at.column, ids, None)
        if not paging:
            return None
        first = paging[0]
        assert isinstance(first, dict)
        constraints = first["constraints"]
        assert isinstance(constraints, dict)
        text = next(iter(constraints.values()))
        assert isinstance(text, str)
        presentable = text if text.endswith(".") else f"{text}."
        return wire.argument_invalid([at.key], at.line, at.column, paging, presentable)

    # ------------------------------------------------------------------ queries

    def _query(self, at: Field) -> JsonValue:
        nested = at.selections or []
        given = self.arguments(at)
        linear = self.linear
        name = at.name
        if name == "viewer":
            return self.select(nested, "User", lambda f: self.user(f, self.context.caller))
        if name == "organization":
            return self.select(nested, "Organization", self.organization)
        if name == "issuePriorityValues":
            return [self.select(nested, "IssuePriorityValue", lambda f, p=p: _priority(f, p)) for p in range(5)]
        if name == "user":
            wanted = _text(given, "id")
            user = self.context.caller if wanted == "me" else linear.user(wanted)
            if user is None:
                raise wire.not_found("User", [at.key], at.line, at.column)
            return self.select(nested, "User", lambda f: self.user(f, user))
        if name == "team":
            wanted = _text(given, "id")
            team = linear.team(wanted)
            if team is None:
                if linear.team_by_key(wanted) is not None:
                    raise wire.undocumented("`team(id:)` given a team's key")
                raise wire.not_found("Team", [at.key], at.line, at.column)
            return self.select(nested, "Team", lambda f: self.team(f, team))
        if name == "issue":
            wanted = _text(given, "id")
            issue = linear.issue(wanted) or linear.issue_by_identifier(wanted)
            if issue is None:
                raise wire.not_found("Issue", [at.key], at.line, at.column)
            linear.saw(issue_ref(issue.id), recorded.Operation.READ)
            return self.select(nested, "Issue", lambda f: self.issue(f, issue))
        if name in _BY_ID:
            return self._by_id(at, given)
        return self._list(at, given)

    def _by_id(self, at: Field, given: dict[str, JsonValue]) -> JsonValue:
        nested = at.selections or []
        wanted = _text(given, "id")
        linear = self.linear
        if at.name == "workflowState":
            found_state = linear.state(wanted)
            if found_state is not None:
                return self.select(nested, "WorkflowState", lambda f: self.workflow_state(f, found_state))
        elif at.name == "issueLabel":
            label = linear.label(wanted)
            if label is not None:
                return self.select(nested, "IssueLabel", lambda f: self.label(f, label))
        elif at.name == "comment":  # enum-lint: exempt a field of Linear's GraphQL schema
            comment = linear.comment(wanted)
            if comment is not None:
                return self.select(nested, "Comment", lambda f: self.comment(f, comment))
        elif at.name == "cycle":
            cycle = linear.cycle(wanted)
            if cycle is not None:
                return self.select(nested, "Cycle", lambda f: self.cycle(f, cycle))
        else:
            membership = linear.membership(wanted)
            if membership is not None:
                return self.select(nested, "TeamMembership", lambda f: self.membership(f, membership))
        raise wire.undocumented(f"`{at.name}(id:)` naming nothing")

    def _list(self, at: Field, given: dict[str, JsonValue]) -> JsonValue:
        linear = self.linear
        name = at.name
        items: Sequence[Node]
        if name == "users":
            items = self._users(linear.users(), given)
        elif name == "teams":
            items = linear.teams()
        elif name == "teamMemberships":
            items = linear.memberships()
        elif name == "workflowStates":
            items = linear.states()
        elif name == "issueLabels":
            items = linear.labels()
        elif name == "comments":  # enum-lint: exempt a field of Linear's GraphQL schema
            items = linear.every_comment()
        elif name == "cycles":
            items = linear.cycles()
        elif name == "issues":
            linear.saw(record_ref(ORGANIZATION_ID), recorded.Operation.SEARCH)
            items = self._live(linear.issues(), given)
        else:
            linear.saw(record_ref(ORGANIZATION_ID), recorded.Operation.SEARCH)
            items = self._search(given)
        connection = surface.QUERY[name].returns
        return self.connection(at, connection, list(items), given, _FILTERS[name] if name in _FILTERS else None)

    def _users(self, users: list[wire.LinearUser], given: dict[str, JsonValue]) -> list[wire.LinearUser]:
        """ "Disabled accounts are excluded unless includeDisabled is true" (`Query.users`)."""
        disabled = given["includeDisabled"] if "includeDisabled" in given else False
        return [u for u in users if u.active or disabled is True]

    def _live(self, issues: list[wire.LinearIssue], given: dict[str, JsonValue]) -> list[wire.LinearIssue]:
        """ "Archived issues are excluded unless includeArchived is true" (`Query.issues`)."""
        archived = given["includeArchived"] if "includeArchived" in given else False
        return [i for i in issues if i.archived_at is None or archived is True]

    def _search(self, given: dict[str, JsonValue]) -> list[wire.LinearIssue]:
        """Text matching: each word of the term (punctuation separates words, observed:
        https://github.com/brekkylab/backlot/issues/1275) found as a whole word, case aside, in the title or
        description, or a comment with `includeComments`; a term that is an issue's identifier finds that issue
        (observed: https://github.com/brekkylab/backlot/issues/1013). Relevance by meaning is not reproduced, so a
        search without `orderBy` (ordered "by relevance") is refused by name."""
        if "orderBy" not in given:
            raise NotServed("`searchIssues` without `orderBy`: results ordered by relevance by meaning")
        term = _text(given, "term")
        if not 1 <= len(term) <= 1024:
            raise wire.undocumented("a search term outside 1 to 1024 characters")
        team = given["teamId"] if "teamId" in given else None
        comments = given["includeComments"] if "includeComments" in given else False
        words = _words(term)
        found: list[wire.LinearIssue] = []
        for issue in self._live(self.linear.issues(), given):
            if isinstance(team, str) and issue.team != team.lower():
                continue
            if self.linear.identifier(issue).lower() == term.strip().lower():
                found.append(issue)
                continue
            held = _words(f"{issue.title} {issue.description or ''}")
            if comments is True:
                for comment in self.linear.comments(issue.id):
                    held |= _words(comment.body)
            if words and words <= held:
                found.append(issue)
        return found

    # ------------------------------------------------------------------ connections

    def connection(
        self, at: Field, on: str, items: list[Node], given: dict[str, JsonValue], filtered_by: str | None
    ) -> JsonValue:
        if filtered_by is not None and "filter" in given:
            wanted = given["filter"]
            filtering = self.filtering
            kept: list[Node] = [
                i for i in items if isinstance(i, Subject) and filtering.matches(filtered_by, wanted, i)
            ]
            items = kept
        page = _page(items, given)
        node_type = surface.OBJECTS[on]["nodes"].returns
        edge_type = surface.OBJECTS[on]["edges"].returns

        def resolve_page(f: Field) -> JsonValue:
            nested = f.selections or []
            if f.name == "nodes":
                return [self.node(nested, node_type, n) for n in page.nodes]
            if f.name == "edges":
                return [self.select(nested, edge_type, lambda e, n=n: self.edge(e, node_type, n)) for n in page.nodes]
            return self.select(nested, "PageInfo", lambda p: _page_info(p.name, page))

        return self.select(at.selections or [], on, resolve_page)

    def edge(self, at: Field, node_type: str, item: Node) -> JsonValue:
        """An edge: its `cursor`, the node's id (observed: "real's `endCursor` is the last node's id",
        https://github.com/brekkylab/backlot/issues/370), and its `node`."""
        return item.id if at.name == "cursor" else self.node(at.selections or [], node_type, item)

    def node(self, selections: list[Selection], on: str, item: Node) -> JsonValue:
        match item:
            case wire.LinearIssue():
                return self.select(selections, on, lambda f: self.issue(f, item))
            case wire.LinearUser():
                return self.select(selections, on, lambda f: self.user(f, item))
            case wire.LinearTeam():
                return self.select(selections, on, lambda f: self.team(f, item))
            case wire.LinearState():
                return self.select(selections, on, lambda f: self.workflow_state(f, item))
            case wire.LinearLabel():
                return self.select(selections, on, lambda f: self.label(f, item))
            case wire.LinearCycle():
                return self.select(selections, on, lambda f: self.cycle(f, item))
            case wire.LinearComment():
                return self.select(selections, on, lambda f: self.comment(f, item))
            case wire.LinearMembership():
                return self.select(selections, on, lambda f: self.membership(f, item))
            case wire.LinearRelation():
                return self.select(selections, on, lambda f: self.relation(f, item))

    def _nested(self, at: Field, on: str, items: Sequence[Node], filtered_by: str | None = None) -> JsonValue:
        given = self.arguments(at)
        if _page_refusals({k: given[k] for k in ("first", "last", "after", "before") if k in given}, given):
            raise wire.undocumented(f"pagination arguments `{at.name}` refuses inside a type")
        if filtered_by is not None and "filter" in given and self.filtering.uuid_refusals(filtered_by, given["filter"]):
            raise wire.undocumented(f"an id that is not a UUID in the filter of `{at.name}` inside a type")
        return self.connection(at, on, list(items), given, filtered_by)

    # ------------------------------------------------------------------ types

    def user(self, at: Field, user: wire.LinearUser) -> JsonValue:
        name = at.name
        linear = self.linear
        if name in _RECORD_FIELDS:
            return _record_field(name, user.id, user.created_at, user.updated_at)
        if name == "name":  # enum-lint: exempt a field of Linear's GraphQL schema
            return user.name
        if name == "displayName":
            return user.display_name
        if name == "email":  # enum-lint: exempt a field of Linear's GraphQL schema
            return user.email
        if name == "active":  # enum-lint: exempt a field of Linear's GraphQL schema
            return user.active
        if name == "admin":  # enum-lint: exempt a field of Linear's GraphQL schema
            return user.admin
        if name == "owner":
            return user.owner
        if name == "guest":  # enum-lint: exempt a field of Linear's GraphQL schema
            return user.guest
        if name == "app":  # enum-lint: exempt a field of Linear's GraphQL schema
            return user.app
        if name == "title":  # enum-lint: exempt a field of Linear's GraphQL schema
            return user.title
        if name == "isMe":
            return user.id == self.context.caller.id
        if name == "organization":
            return self.select(at.selections or [], "Organization", self.organization)
        if name == "teams":
            joined = {m.team for m in linear.memberships() if m.user == user.id}
            teams = [t for t in linear.teams() if t.id in joined]
            return self._nested(at, "TeamConnection", teams, "TeamFilter")
        if name == "teamMemberships":
            return self._nested(at, "TeamMembershipConnection", [m for m in linear.memberships() if m.user == user.id])
        live = self._live(linear.issues(), self.arguments(at))
        if name == "assignedIssues":
            return self._nested(at, "IssueConnection", [i for i in live if i.assignee == user.id], "IssueFilter")
        return self._nested(at, "IssueConnection", [i for i in live if i.creator == user.id], "IssueFilter")

    def organization(self, at: Field) -> JsonValue:
        linear = self.linear
        org = linear.organization()
        name = at.name
        if name in _RECORD_FIELDS:
            return _record_field(name, org.id, org.created_at, org.created_at)
        if name == "name":  # enum-lint: exempt a field of Linear's GraphQL schema
            return org.name
        if name == "urlKey":
            return org.url_key
        if name == "users":
            return self._nested(at, "UserConnection", self._users(linear.users(), self.arguments(at)), "UserFilter")
        if name == "teams":
            return self._nested(at, "TeamConnection", linear.teams(), "TeamFilter")
        workspace = [lb for lb in linear.labels() if lb.team is None]
        return self._nested(at, "IssueLabelConnection", workspace, "IssueLabelFilter")

    def team(self, at: Field, team: wire.LinearTeam) -> JsonValue:
        linear = self.linear
        name = at.name
        if name in _RECORD_FIELDS:
            return _record_field(name, team.id, team.created_at, team.updated_at)
        if name == "name":  # enum-lint: exempt a field of Linear's GraphQL schema
            return team.name
        if name == "key":  # enum-lint: exempt a field of Linear's GraphQL schema
            return team.key
        if name == "parent":
            above = linear.team(team.parent) if team.parent is not None else None
            return None if above is None else self.select(at.selections or [], "Team", lambda f: self.team(f, above))
        if name == "description":  # enum-lint: exempt a field of Linear's GraphQL schema
            return team.description
        if name == "organization":
            return self.select(at.selections or [], "Organization", self.organization)
        if name == "triageEnabled":
            return team.triage_enabled
        if name == "cyclesEnabled":
            if team.made_by_api:
                raise NotServed("`Team.cyclesEnabled` of a team `teamCreate` made: Linear's default is not documented")
            return team.cycles_enabled
        if name == "issueEstimationType":
            if team.issue_estimation_type is None:
                raise NotServed("`Team.issueEstimationType` of a team whose estimation type the world does not declare")
            return team.issue_estimation_type
        if name == "viewerMembership":
            viewer = self.context.caller.id
            mine = next((m for m in linear.memberships() if m.team == team.id and m.user == viewer), None)
            if mine is None:
                return None
            return self.select(at.selections or [], "TeamMembership", lambda f: self.membership(f, mine))
        if name == "issueCount":
            given = self.arguments(at)
            return len(self._live(linear.team_issues(team.id), given))
        if name == "members":
            members = self._users(linear.members(team.id), self.arguments(at))
            return self._nested(at, "UserConnection", members, "UserFilter")
        if name == "memberships":
            return self._nested(at, "TeamMembershipConnection", [m for m in linear.memberships() if m.team == team.id])
        if name == "states":
            return self._nested(at, "WorkflowStateConnection", linear.states(team.id), "WorkflowStateFilter")
        if name == "labels":  # enum-lint: exempt a field of Linear's GraphQL schema
            if team.made_by_api:
                raise NotServed("`Team.labels` of a team `teamCreate` made: its first labels are not documented")
            own = [lb for lb in linear.labels() if lb.team == team.id]
            return self._nested(at, "IssueLabelConnection", own, "IssueLabelFilter")
        if name == "issues":
            issues = self._live(linear.team_issues(team.id), self.arguments(at))
            return self._nested(at, "IssueConnection", issues, "IssueFilter")
        if name == "cycles":
            return self._nested(at, "CycleConnection", [c for c in linear.cycles() if c.team == team.id], "CycleFilter")
        now = self.context.now
        active = next((c for c in linear.cycles() if c.team == team.id and _cycle_now(c, now) == "active"), None)
        return None if active is None else self.select(at.selections or [], "Cycle", lambda f: self.cycle(f, active))

    def workflow_state(self, at: Field, found: wire.LinearState) -> JsonValue:
        name = at.name
        if name in _RECORD_FIELDS:
            return _record_field(name, found.id, found.created_at, found.updated_at)
        if name == "name":  # enum-lint: exempt a field of Linear's GraphQL schema
            return found.name
        if name == "type":
            return found.type.value
        if name == "color":
            if found.color is None:
                raise NotServed("`WorkflowState.color` of a state whose color the world does not declare")
            return found.color
        if name == "position":
            if found.position is None:
                raise NotServed("`WorkflowState.position` of a state Linear placed where this fake does not know")
            return found.position
        if name == "description":  # enum-lint: exempt a field of Linear's GraphQL schema
            return found.description
        if name == "team":
            team = self.linear.team(found.team)
            assert team is not None
            return self.select(at.selections or [], "Team", lambda f: self.team(f, team))
        issues = [i for i in self._live(self.linear.team_issues(found.team), self.arguments(at)) if i.state == found.id]
        return self._nested(at, "IssueConnection", issues, "IssueFilter")

    def label(self, at: Field, label: wire.LinearLabel) -> JsonValue:
        name = at.name
        if name in _RECORD_FIELDS:
            return _record_field(name, label.id, label.created_at, label.updated_at)
        if name == "name":  # enum-lint: exempt a field of Linear's GraphQL schema
            return label.name
        if name == "color":
            if label.color is None:
                raise NotServed("`IssueLabel.color` of a label whose color the world does not declare")
            return label.color
        if name == "description":  # enum-lint: exempt a field of Linear's GraphQL schema
            return label.description
        if name == "isGroup":
            return label.is_group
        if name == "inheritedFrom":
            return None
        if name == "groupType":
            return label.group_type.value if label.group_type is not None else None
        if name == "parent":
            group = self.linear.label(label.parent) if label.parent is not None else None
            if group is None:
                return None
            return self.select(at.selections or [], "IssueLabel", lambda f: self.label(f, group))
        if name == "children":
            children = [lb for lb in self.linear.labels() if lb.parent == label.id]
            return self._nested(at, "IssueLabelConnection", children, "IssueLabelFilter")
        if name == "team":
            team = self.linear.team(label.team) if label.team is not None else None
            return None if team is None else self.select(at.selections or [], "Team", lambda f: self.team(f, team))
        issues = [i for i in self._live(self.linear.issues(), self.arguments(at)) if label.id in i.labels]
        return self._nested(at, "IssueConnection", issues, "IssueFilter")

    def issue(self, at: Field, issue: wire.LinearIssue) -> JsonValue:
        linear = self.linear
        nested = at.selections or []
        name = at.name
        if name in ("id", "createdAt", "updatedAt"):
            return _record_field(name, issue.id, issue.created_at, issue.updated_at)
        if name == "archivedAt":
            return issue.archived_at
        if name == "identifier":
            return linear.identifier(issue)
        if name == "number":  # enum-lint: exempt a field of Linear's GraphQL schema
            return float(issue.number)
        if name == "title":  # enum-lint: exempt a field of Linear's GraphQL schema
            return issue.title
        if name == "description":  # enum-lint: exempt a field of Linear's GraphQL schema
            return issue.description
        if name == "priority":
            return float(issue.priority)
        if name == "priorityLabel":
            return wire.PRIORITY_LABELS[issue.priority]
        if name == "estimate":  # enum-lint: exempt a field of Linear's GraphQL schema
            return issue.estimate
        if name == "dueDate":
            return issue.due_date
        if name == "sortOrder":
            return issue.sort_order
        if name == "url":  # enum-lint: exempt a field of Linear's GraphQL schema
            org = linear.organization()
            return f"{wire.WEB}/{org.url_key}/issue/{linear.identifier(issue)}/{wire.slug(issue.title)}"
        if name == "trashed":  # enum-lint: exempt a field of Linear's GraphQL schema
            return True if issue.trashed else None
        if name == "completedAt":
            return issue.completed_at
        if name == "canceledAt":
            return issue.canceled_at
        if name == "startedAt":
            return issue.started_at
        if name == "labelIds":
            return list(issue.labels)
        if name == "state":  # enum-lint: exempt a field of Linear's GraphQL schema
            found = linear.state_of(issue)
            return self.select(nested, "WorkflowState", lambda f: self.workflow_state(f, found))
        if name == "team":
            team = linear.team(issue.team)
            assert team is not None
            return self.select(nested, "Team", lambda f: self.team(f, team))
        if name in ("assignee", "creator"):
            user = _maybe(linear.user, issue.assignee if name == "assignee" else issue.creator)
            return None if user is None else self.select(nested, "User", lambda f: self.user(f, user))
        if name == "parent":
            parent = _maybe(linear.issue, issue.parent)
            return None if parent is None else self.select(nested, "Issue", lambda f: self.issue(f, parent))
        if name == "cycle":
            cycle = _maybe(linear.cycle, issue.cycle)
            return None if cycle is None else self.select(nested, "Cycle", lambda f: self.cycle(f, cycle))
        if name == "children":
            children = [i for i in self._live(linear.issues(), self.arguments(at)) if i.parent == issue.id]
            return self._nested(at, "IssueConnection", children, "IssueFilter")
        if name == "labels":  # enum-lint: exempt a field of Linear's GraphQL schema
            labels = [lb for lb in (linear.label(i) for i in issue.labels) if lb is not None]
            return self._nested(at, "IssueLabelConnection", labels, "IssueLabelFilter")
        if name == "comments":  # enum-lint: exempt a field of Linear's GraphQL schema
            return self._nested(at, "CommentConnection", linear.comments(issue.id), "CommentFilter")
        if name == "relations":
            return self._nested(at, "IssueRelationConnection", [r for r in linear.relations() if r.issue == issue.id])
        return self._nested(at, "IssueRelationConnection", [r for r in linear.relations() if r.related == issue.id])

    def comment(self, at: Field, comment: wire.LinearComment) -> JsonValue:
        linear = self.linear
        nested = at.selections or []
        name = at.name
        if name in _RECORD_FIELDS:
            return _record_field(name, comment.id, comment.created_at, comment.updated_at)
        if name == "body":
            return comment.body
        if name == "editedAt":
            return None
        if name == "issueId":
            return comment.issue
        if name == "parentId":
            return comment.parent
        if name == "issue":
            issue = linear.issue(comment.issue)
            return None if issue is None else self.select(nested, "Issue", lambda f: self.issue(f, issue))
        if name == "user":
            user = _maybe(linear.user, comment.user)
            return None if user is None else self.select(nested, "User", lambda f: self.user(f, user))
        parent = _maybe(linear.comment, comment.parent)
        return None if parent is None else self.select(nested, "Comment", lambda f: self.comment(f, parent))

    def cycle(self, at: Field, cycle: wire.LinearCycle) -> JsonValue:
        name = at.name
        if name in _RECORD_FIELDS:
            return _record_field(name, cycle.id, cycle.created_at, cycle.updated_at)
        if name == "number":  # enum-lint: exempt a field of Linear's GraphQL schema
            return float(cycle.number)
        if name == "name":  # enum-lint: exempt a field of Linear's GraphQL schema
            return cycle.name
        if name == "description":  # enum-lint: exempt a field of Linear's GraphQL schema
            return cycle.description
        if name == "startsAt":
            return cycle.starts_at
        if name == "endsAt":
            return cycle.ends_at
        if name == "completedAt":
            return cycle.completed_at
        if name in ("isActive", "isFuture", "isPast"):
            when = {"isActive": "active", "isFuture": "future", "isPast": "past"}[name]
            return _cycle_now(cycle, self.context.now) == when
        if name == "team":
            team = self.linear.team(cycle.team)
            assert team is not None
            return self.select(at.selections or [], "Team", lambda f: self.team(f, team))
        issues = [i for i in self._live(self.linear.team_issues(cycle.team), self.arguments(at)) if i.cycle == cycle.id]
        return self._nested(at, "IssueConnection", issues, "IssueFilter")

    def membership(self, at: Field, membership: wire.LinearMembership) -> JsonValue:
        name = at.name
        if name in _RECORD_FIELDS:
            return _record_field(name, membership.id, membership.created_at, membership.updated_at)
        if name == "owner":
            if membership.owner is None:
                raise NotServed(
                    "`TeamMembership.owner` of a `teamCreate` maker: an owner only on plans with team owners, which "
                    "the world does not declare"
                )
            return membership.owner
        if name == "team":
            team = self.linear.team(membership.team)
            assert team is not None
            return self.select(at.selections or [], "Team", lambda f: self.team(f, team))
        user = self.linear.user(membership.user)
        assert user is not None
        return self.select(at.selections or [], "User", lambda f: self.user(f, user))

    def relation(self, at: Field, relation: wire.LinearRelation) -> JsonValue:
        name = at.name
        if name in _RECORD_FIELDS:
            return _record_field(name, relation.id, relation.created_at, relation.updated_at)
        if name == "type":
            return relation.type.value
        issue = self.linear.issue(relation.issue if name == "issue" else relation.related)
        assert issue is not None
        return self.select(at.selections or [], "Issue", lambda f: self.issue(f, issue))

    # ------------------------------------------------------------------ mutations

    def _mutation(self, mutations: Mutations, at: Field) -> JsonValue:
        given = self.arguments(at)
        nested = at.selections or []
        payload = surface.MUTATION[at.name].returns
        made = mutations.run(at.name, given)

        def resolve(f: Field) -> JsonValue:
            if f.name == "success":
                return True
            if f.name == "lastSyncId":
                return float(self.linear.store.head())
            inner = f.selections or []
            match made:
                case wire.LinearIssue() as issue:
                    return self.select(inner, "Issue", lambda g: self.issue(g, issue))
                case wire.LinearComment() as comment:
                    return self.select(inner, "Comment", lambda g: self.comment(g, comment))
                case wire.LinearRelation() as relation:
                    return self.select(inner, "IssueRelation", lambda g: self.relation(g, relation))
                case wire.LinearTeam() as team:
                    return self.select(inner, "Team", lambda g: self.team(g, team))
                case wire.LinearMembership() as membership:
                    return self.select(inner, "TeamMembership", lambda g: self.membership(g, membership))
                case wire.LinearLabel() as label:
                    return self.select(inner, "IssueLabel", lambda g: self.label(g, label))

        return self.select(nested, payload, resolve)


_RECORD_FIELDS = frozenset({"id", "createdAt", "updatedAt", "archivedAt"})
_BY_ID = frozenset({"workflowState", "issueLabel", "comment", "cycle", "teamMembership"})
"""The root fields that read one record by its UUID and answer no recorded words when it names nothing."""
_CONNECTIONS = frozenset(
    {
        "users",
        "teams",
        "teamMemberships",
        "workflowStates",
        "issues",
        "searchIssues",
        "issueLabels",
        "comments",
        "cycles",
    }
)


def _priority(at: Field, priority: int) -> JsonValue:
    """`IssuePriorityValue`: each priority and its label, "0 = No priority, 1 = Urgent, 2 = High, 3 = Medium, 4 =
    Low" (the schema's `Issue.priority`)."""
    return priority if at.name == "priority" else wire.PRIORITY_LABELS[priority]


def _record_field(name: str, record: str, created: str, updated: str) -> JsonValue:
    """`archivedAt`: "Null while active" (the schema); nothing this provider holds but an issue is ever archived."""
    return {"id": record, "createdAt": created, "updatedAt": updated, "archivedAt": None}[name]


def _flat(selections: list[Selection]) -> list[Field]:
    found: list[Field] = []
    for selection in selections:
        if isinstance(selection, Fragment):
            found += _flat(selection.selections)
        else:
            found.append(selection)
    return found


def _absent(value: Value, variables: dict[str, JsonValue]) -> bool:
    return isinstance(value, Variable) and value.name not in variables


def _text(given: dict[str, JsonValue], name: str) -> str:
    value = given[name] if name in given else None
    if not isinstance(value, str):
        raise wire.undocumented(f"`{name}` given something that is not a string")
    return value


def _maybe[Found](find: Callable[[str], Found | None], key: str | None) -> Found | None:
    return None if key is None else find(key)


def _words(text: str) -> set[str]:
    return {w for w in "".join(c if c.isalnum() else " " for c in text.casefold()).split() if w}


def _cycle_now(cycle: wire.LinearCycle, now: datetime) -> str:
    """`isActive`: "the current time is between its start and end dates and it has not been completed"; `isFuture`:
    "the cycle's start date is in the future"; `isPast`: "the cycle's end date has passed" (the schema)."""
    if wire.parse_stamp(cycle.starts_at) > now:
        return "future"
    if wire.parse_stamp(cycle.ends_at) <= now:
        return "past"
    return "active" if cycle.completed_at is None else "completed"


def _page_refusals(page: dict[str, JsonValue], given: dict[str, JsonValue]) -> list[JsonValue]:
    """Each pagination argument Linear refuses, with the constraints it names (observed:
    https://github.com/brekkylab/backlot/issues/370): a size outside 1 to 250, a cursor that is not one, a cursor with
    no size to page by, and `first` beside `before` or `last`."""
    entries: list[JsonValue] = []
    for key in ("after", "before", "first", "last"):
        if key not in page:
            continue
        value = page[key]
        constraints: dict[str, JsonValue] = {}
        if key in ("after", "before"):
            if value is None:
                raise wire.undocumented(f"an explicit null `{key}` cursor")
            if not isinstance(value, str) or not wire.is_uuid(value):
                constraints["customValidation"] = f"{key} is not a valid pagination cursor identifier"
            clash = [k for k in (("after", "first") if key == "before" else ("before", "last")) if k in page]
            if clash:
                constraints["CannotUseWith"] = f"{key} cannot be used with {', '.join(sorted(_PAIRS[key]))}."
            needs = "first" if key == "after" else "last"
            if needs not in page:
                constraints["CannotUseWithoutAny"] = f"{key} cannot be used without at least one of {needs}."
        else:
            if isinstance(value, int) and not isinstance(value, bool):
                if value < 1:
                    constraints["min"] = f"{key} must not be less than 1"
                elif value > wire.PAGE_MOST:
                    constraints["max"] = f"{key} must not be greater than {wire.PAGE_MOST}"
            else:
                raise wire.undocumented(f"`{key}` given something that is not an integer")
            clash = [k for k in (("before", "last") if key == "first" else ("after", "first")) if k in page]
            if clash:
                constraints["CannotUseWith"] = f"{key} cannot be used with {', '.join(sorted(_PAIRS[key]))}."
        if constraints:
            unrecorded = [t for t in constraints.values() if t not in _OBSERVED_CONSTRAINTS]
            if unrecorded:
                raise wire.undocumented(f"the pagination refusal {unrecorded}")
            entries.append(wire.constraint(dict(given), value, key, constraints))
    return entries


_PAIRS = {
    "after": ("before", "last"),
    "before": ("after", "first"),
    "first": ("before", "last"),
    "last": ("after", "first"),
}


def _page(items: list[Node], given: dict[str, JsonValue]) -> Page:
    """Relay pages over the items newest first (`orderBy`: "Defaults to `createdAt`. Results are newest first with
    `first` and oldest first with `last`", the schema): `first` (50 when neither is given, "The first 50 results are
    returned by default", https://linear.app/developers/pagination) after the cursor, which is the node's id; `last`
    before it, served last one first (observed: https://github.com/brekkylab/backlot/issues/471). The flag for the
    other direction is false (observed: https://github.com/brekkylab/backlot/issues/914)."""
    order = given["orderBy"] if "orderBy" in given else "createdAt"
    if order not in ("createdAt", "updatedAt"):
        raise wire.undocumented(f"an orderBy of {order!r}")
    ordered = sorted(items, key=lambda i: (_stamp_of(i, order == "updatedAt"), i.id), reverse=True)
    if "sort" in given:
        if "orderBy" in given:
            raise wire.undocumented("`sort` beside `orderBy`")
        ordered = _sorted(ordered, given["sort"])
    ids = [i.id for i in ordered]
    if "last" in given:
        last = given["last"]
        assert isinstance(last, int)
        end = len(ordered)
        if "before" in given:
            cursor = str(given["before"]).lower()
            if cursor not in ids:
                raise wire.undocumented("a `before` cursor naming no node of the connection")
            end = ids.index(cursor)
        start = max(0, end - last)
        return Page(list(reversed(ordered[start:end])), has_next=False, has_previous=start > 0)
    first = given["first"] if "first" in given else wire.PAGE_DEFAULT
    assert isinstance(first, int)
    start = 0
    if "after" in given:
        cursor = str(given["after"]).lower()
        if cursor not in ids:
            raise wire.undocumented("an `after` cursor naming no node of the connection")
        start = ids.index(cursor) + 1
    return Page(ordered[start : start + first], has_next=start + first < len(ordered), has_previous=False)


def _sorted(ordered: list[Node], sort: JsonValue) -> list[Node]:
    """`sort: [{ dueDate: { order, nulls } }]`: "Sort by issue due date" (`IssueSortInput.dueDate`), "The order for the
    individual sort" and "Whether nulls should be sorted first or last" (`DueDateSort`, the schema). Issues of one due
    date keep the order they had before it, newest first, which is this fake's own: Linear documents no tie order. Any
    other sort key, more than one, or a `DueDateSort` without both members is refused by name."""
    if not isinstance(sort, list) or len(sort) != 1 or not isinstance(sort[0], dict):
        raise wire.undocumented("a `sort` other than one `IssueSortInput`")
    entry = sort[0]
    for key in entry:
        if key not in surface.INPUTS["IssueSortInput"]:
            raise wire.undocumented(f"`{key}` in an IssueSortInput, which Linear's schema does not give it")
        if key != "dueDate":
            raise NotServed(f"sorting issues by `{key}`")
    if "dueDate" not in entry:
        raise wire.undocumented("an empty IssueSortInput")
    rule = entry["dueDate"]
    if not isinstance(rule, dict) or set(rule) != {"order", "nulls"}:
        raise NotServed("a `dueDate` sort without both `order` and `nulls`, whose defaults are not documented")
    order, nulls = rule["order"], rule["nulls"]
    if order not in ("Ascending", "Descending") or nulls not in ("first", "last"):
        raise wire.undocumented(f"a `dueDate` sort of order {order!r} and nulls {nulls!r}")
    issues = [i for i in ordered if isinstance(i, wire.LinearIssue)]
    if len(issues) != len(ordered):
        raise NotServed("`sort` on a connection that is not of issues")
    descending = order == "Descending"
    dated = sorted((i for i in issues if i.due_date is not None), key=lambda i: str(i.due_date), reverse=descending)
    undated = [i for i in issues if i.due_date is None]
    together: list[Node] = [*undated, *dated] if nulls == "first" else [*dated, *undated]
    return together


def _stamp_of(item: Node, updated: bool) -> str:
    return item.updated_at if updated else item.created_at


def _page_info(name: str, page: Page) -> JsonValue:
    if name == "hasNextPage":
        return page.has_next
    if name == "hasPreviousPage":
        return page.has_previous
    if not page.nodes:
        return None
    return page.nodes[0].id if name == "startCursor" else page.nodes[-1].id
