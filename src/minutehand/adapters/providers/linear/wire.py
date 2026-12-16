"""Linear's own JSON: the only module that parses or builds it.

- **Stored**: the body of each entity in the store (`LinearOrganization`, `LinearUser`, `LinearTeam`,
  `LinearState`, `LinearLabel`, `LinearCycle`, `LinearMembership`, `LinearCredential`, `LinearRelation`,
  `LinearIssue`, `LinearComment`). A RECORD carries its `kind`, so one read back is parsed by what it says it is.
- **Requests**: the POST body (`GraphQLIn`) and each served mutation's input (`IssueCreateIn`, ...), read only after
  every key the agent sent is one Linear's schema gives the input and this provider serves.
- **Answers**: Linear's envelopes, written as its server writes them: `{"data": ...}`, or `errors` beside or instead
  of it, `application/json; charset=utf-8`, the body ending in a newline, and a Float holding a whole number written
  as a JSON integer.
"""

from __future__ import annotations

import json
import math
import re
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, JsonValue, TypeAdapter, ValidationError

from minutehand.domain.errors import Asked, NotServed, Rendered, ServiceRefusal
from minutehand.domain.scenario import Model, TicketState

JSON = "application/json; charset=utf-8"
"""Observed: "`content-type: application/json; charset=utf-8`" (https://github.com/brekkylab/backlot/issues/372, a
recording of api.linear.app)."""
WEB = "https://linear.app"
PAGE_DEFAULT = 50
"""https://linear.app/developers/pagination: "The first 50 results are returned by default without query
arguments"."""
PAGE_MOST = 250
"""The schema's `first`/`last`: "Between 1 and 250"."""

_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_IDENTIFIER = re.compile(r"^([A-Za-z0-9]+)-([0-9]+)$")
_SLUG = re.compile(r"[^a-z0-9]+")


def is_uuid(value: str) -> bool:
    return bool(_UUID.match(value))


def identifier_parts(value: str) -> tuple[str, int] | None:
    """A human-readable identifier (`ENG-123`) as its team key and number; None when it is not one."""
    match = _IDENTIFIER.match(value)
    return None if match is None else (match.group(1), int(match.group(2)))


def slug(title: str) -> str:
    """Observed of `branchName`: "the slug half (lower-case, non-alphanumerics folded to `-`)"
    (https://github.com/brekkylab/backlot/issues/569)."""
    return _SLUG.sub("-", title.lower()).strip("-")


def stamp(moment: datetime) -> str:
    """The schema's `DateTime`: "An ISO 8601 timestamp string, returned in UTC, such as `2026-11-06T14:30:00.000Z`"."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def parse_stamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# --------------------------------------------------------------------------- stored


class StateType(StrEnum):
    """`WorkflowState.type`: "One of "triage", "backlog", "unstarted", "started", "completed", "canceled",
    "duplicate"" (the schema)."""

    TRIAGE = "triage"
    BACKLOG = "backlog"
    UNSTARTED = "unstarted"
    STARTED = "started"
    COMPLETED = "completed"
    CANCELED = "canceled"
    DUPLICATE = "duplicate"


MEANS: dict[StateType, TicketState] = {
    StateType.TRIAGE: TicketState.OPEN,
    StateType.BACKLOG: TicketState.OPEN,
    StateType.UNSTARTED: TicketState.OPEN,
    StateType.STARTED: TicketState.STARTED,
    StateType.COMPLETED: TicketState.DONE,
    StateType.CANCELED: TicketState.CANCELLED,
    StateType.DUPLICATE: TicketState.CANCELLED,
}
"""What each workflow category is, read across trackers: triage, backlog and unstarted are not started."""


class RelationType(StrEnum):
    """`IssueRelationType`: blocks, duplicate, related, similar (the schema)."""

    BLOCKS = "blocks"
    DUPLICATE = "duplicate"
    RELATED = "related"
    SIMILAR = "similar"


class GroupType(StrEnum):
    """`LabelGroupType`: "How labels in this group can be selected: singleSelect permits one child label per issue,
    while multiSelect permits several. ... a group without an explicit type behaves as singleSelect"
    (`IssueLabel.groupType`, the schema)."""

    SINGLE_SELECT = "singleSelect"
    MULTI_SELECT = "multiSelect"


ESTIMATION_TYPES = ("notUsed", "exponential", "fibonacci", "linear", "tShirt")
"""`Team.issueEstimationType`: "Must be one of "notUsed", "exponential", "fibonacci", "linear", "tShirt"" (the
schema)."""


PRIORITY_LABELS = ("No priority", "Urgent", "High", "Medium", "Low")
"""`Issue.priority`: "0 = No priority, 1 = Urgent, 2 = High, 3 = Medium, 4 = Low"; `Issue.priorityLabel`: "No
priority, Urgent, High, Medium, or Low" (the schema)."""


class LinearOrganization(Model):
    kind: Literal["organization"] = "organization"
    id: str
    name: str
    url_key: str
    team_owners: bool | None = Field(
        default=None, description="Whether its plan has team owners; None: the world does not declare it"
    )
    created_at: str


class LinearUser(Model):
    kind: Literal["user"] = "user"
    id: str
    name: str
    display_name: str
    email: str
    active: bool = True
    admin: bool = False
    owner: bool = Field(default=False, description="A workspace owner, the highest permission level")
    guest: bool = False
    app: bool = Field(default=False, description="An installed application rather than a person")
    title: str | None = Field(default=None, description="The job title")
    created_at: str
    updated_at: str


class LinearTeam(Model):
    kind: Literal["team"] = "team"
    id: str
    name: str
    key: str
    description: str | None = None
    triage_enabled: bool = False
    cycles_enabled: bool = False
    issue_estimation_type: str | None = Field(
        default=None, description="One of `ESTIMATION_TYPES`; None: nobody declared it, and it is refused by name"
    )
    issue_count: int = Field(default=0, ge=0, description="The numbers handed out so far: the next issue's is one more")
    parent: str | None = Field(default=None, description="The team directly above it; None: a top-level team")
    made_by_api: bool = Field(
        default=False,
        description="True for a team `teamCreate` made: Linear gives it initial labels and settings it does not "
        "document, so those are refused by name rather than answered",
    )
    created_at: str
    updated_at: str


class LinearState(Model):
    kind: Literal["workflow_state"] = "workflow_state"
    id: str
    team: str
    name: str
    type: StateType
    color: str | None = Field(default=None, description="None: Linear chose one this fake does not know")
    position: float | None = Field(default=None, description="None: Linear placed it where this fake does not know")
    description: str | None = None
    created_at: str
    updated_at: str


class LinearLabel(Model):
    kind: Literal["label"] = "label"
    id: str
    name: str
    color: str | None = Field(default=None, description="None: Linear chose one this fake does not know")
    description: str | None = None
    team: str | None = Field(default=None, description="None: a workspace label")
    is_group: bool = Field(default=False, description="A group of child labels, never applied to an issue itself")
    parent: str | None = Field(default=None, description="The group holding it")
    group_type: GroupType | None = Field(default=None, description="A group's selection mode; None: as singleSelect")
    created_at: str
    updated_at: str

    @property
    def exclusive(self) -> bool:
        """A group of which an issue carries at most one child: "a group without an explicit type behaves as
        singleSelect" (`IssueLabel.groupType`)."""
        return self.is_group and self.group_type is not GroupType.MULTI_SELECT


class LinearCycle(Model):
    kind: Literal["cycle"] = "cycle"
    id: str
    team: str
    number: int
    name: str | None = None
    description: str | None = None
    starts_at: str
    ends_at: str
    completed_at: str | None = None
    created_at: str
    updated_at: str


class LinearMembership(Model):
    kind: Literal["team_membership"] = "team_membership"
    id: str
    team: str
    user: str
    owner: bool | None = Field(
        default=False, description="A team owner; None: Linear decides by the plan, which the world does not declare"
    )
    created_at: str
    updated_at: str


class LinearCredential(Model):
    kind: Literal["credential"] = "credential"
    id: str
    user: str


class LinearRelation(Model):
    kind: Literal["issue_relation"] = "issue_relation"
    id: str
    type: RelationType
    issue: str
    related: str
    created_at: str
    updated_at: str


class LinearIssue(Model):
    id: str
    team: str
    number: int
    title: str
    description: str | None = None
    priority: int = Field(default=0, ge=0, le=4)
    estimate: float | None = None
    due_date: str | None = None
    state: str
    assignee: str | None = None
    creator: str | None = None
    parent: str | None = None
    labels: list[str] = []
    cycle: str | None = None
    sort_order: float
    created_at: str
    updated_at: str
    archived_at: str | None = None
    trashed: bool | None = None
    completed_at: str | None = None
    canceled_at: str | None = None
    started_at: str | None = None


class LinearComment(Model):
    id: str
    issue: str
    body: str
    user: str | None
    parent: str | None = None
    created_at: str
    updated_at: str


class LinearTrashed(Model):
    """An issue in the trash: gone from its team's issues, still answered by `issue(id:)` and listed with
    `includeArchived`."""

    kind: Literal["trashed_issue"] = "trashed_issue"
    id: str
    issue: LinearIssue


AnyRecord = Annotated[
    LinearOrganization
    | LinearUser
    | LinearTeam
    | LinearState
    | LinearLabel
    | LinearCycle
    | LinearMembership
    | LinearCredential
    | LinearRelation
    | LinearTrashed,
    Field(discriminator="kind"),
]
_RECORD: TypeAdapter[AnyRecord] = TypeAdapter(AnyRecord)


def parse_record(body: str) -> AnyRecord:
    return _RECORD.validate_json(body)


def parse_issue(body: str) -> LinearIssue:
    return LinearIssue.model_validate_json(body)


def parse_comment(body: str) -> LinearComment:
    return LinearComment.model_validate_json(body)


def dump(entity: Model) -> str:
    return entity.model_dump_json()


# --------------------------------------------------------------------------- requests


class GraphQLIn(Model):
    """The POST body: "`query`", "`variables`" and "`operationName`" as Apollo Server reads them."""

    query: str
    variables: dict[str, JsonValue] | None = None
    operationName: str | None = None


def graphql_in(raw: bytes) -> GraphQLIn:
    """The body, refused as Linear's server refuses one whose shape it reads (observed:
    https://github.com/brekkylab/backlot/issues/372, section 4); a body that is not JSON is refused by name, since
    Linear answers it in its JavaScript engine's words for where the JSON broke."""
    try:
        decoded: object = json.loads(raw) if raw.strip() else None
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise undocumented("a request body that is not JSON") from error
    if decoded is None or decoded == {}:
        raise request_error(
            "POST body missing, invalid Content-Type, or JSON object has no keys.", code="BAD_REQUEST", status=400
        )
    if isinstance(decoded, list):
        raise request_error("Operation batching disabled.", code="BAD_REQUEST", status=400)
    if not isinstance(decoded, dict):
        raise undocumented("a request body that is a JSON scalar")
    keys = set(decoded)
    unknown = sorted(keys - {"query", "variables", "operationName", "extensions"})
    if unknown:
        raise undocumented(f"the request body keys {unknown}")
    if "extensions" in keys:
        raise NotServed("the request body's `extensions`")
    query = decoded["query"] if "query" in keys else None
    if query is None or query == "":
        raise request_error(
            "GraphQL operations must contain a non-empty `query` or a `persistedQuery` extension.",
            code="INVALID_INPUT",
            status=400,
            error_type="invalid input",
        )
    if not isinstance(query, str):
        raise request_error("GraphQL queries must be strings.", code="BAD_REQUEST", status=400)
    variables = decoded["variables"] if "variables" in keys else None
    if isinstance(variables, str):
        raise undocumented("`variables` sent as a JSON-encoded string")
    if variables is not None and not isinstance(variables, dict):
        raise request_error("`variables` in a POST body must be an object if provided.", code="BAD_REQUEST", status=400)
    name = decoded["operationName"] if "operationName" in keys else None
    if name is not None and not isinstance(name, str):
        raise request_error(
            "`operationName` in a POST body must be a string if provided.", code="BAD_REQUEST", status=400
        )
    try:
        return GraphQLIn.model_validate({"query": query, "variables": variables, "operationName": name})
    except ValidationError as error:
        raise undocumented("a request body whose variables are not JSON values") from error


class IssueCreateIn(Model):
    teamId: str
    title: str | None = None
    description: str | None = None
    assigneeId: str | None = None
    stateId: str | None = None
    priority: int | None = Field(default=None, ge=0, le=4)
    estimate: int | None = None
    dueDate: date | None = None
    labelIds: list[str] | None = None
    parentId: str | None = None
    cycleId: str | None = None


class IssueUpdateIn(Model):
    title: str | None = None
    description: str | None = None
    assigneeId: str | None = None
    stateId: str | None = None
    priority: int | None = Field(default=None, ge=0, le=4)
    estimate: int | None = None
    dueDate: date | None = None
    labelIds: list[str] | None = None
    addedLabelIds: list[str] | None = None
    removedLabelIds: list[str] | None = None
    parentId: str | None = None
    cycleId: str | None = None


class CommentCreateIn(Model):
    issueId: str
    body: str
    parentId: str | None = None


class IssueRelationCreateIn(Model):
    issueId: str
    relatedIssueId: str
    type: RelationType


class TeamCreateIn(Model):
    name: str
    key: str
    description: str | None = None
    issueEstimationType: str | None = None


class IssueLabelCreateIn(Model):
    name: str
    teamId: str | None = None
    description: str | None = None
    color: str | None = None
    isGroup: bool | None = None
    parentId: str | None = None
    groupType: GroupType | None = None


class TeamMembershipCreateIn(Model):
    teamId: str
    userId: str


SERVED_INPUT: dict[str, frozenset[str]] = {
    "IssueCreateInput": frozenset(IssueCreateIn.model_fields),
    "IssueUpdateInput": frozenset(IssueUpdateIn.model_fields),
    "CommentCreateInput": frozenset(CommentCreateIn.model_fields),
    "IssueRelationCreateInput": frozenset(IssueRelationCreateIn.model_fields),
    "TeamCreateInput": frozenset(TeamCreateIn.model_fields),
    "TeamMembershipCreateInput": frozenset(TeamMembershipCreateIn.model_fields),
    "IssueLabelCreateInput": frozenset(IssueLabelCreateIn.model_fields),
}
"""Per input type, the keys this provider acts on; every other key the schema gives it is refused by name."""


def read_input[In: Model](model: type[In], value: JsonValue, what: str) -> In:
    """A served mutation's input, its keys already checked against the schema; a value of a type the field does not
    take is refused by name, since Linear's words for it are not recorded."""
    try:
        return model.model_validate(value)
    except ValidationError as error:
        where = ".".join(str(part) for part in error.errors()[0]["loc"])
        raise undocumented(f"a {what} whose `{where}` is missing or of a type it does not take") from error


# --------------------------------------------------------------------------- answers


def _plain(value: JsonValue) -> JsonValue:
    """Observed: a Float holding a whole number is written "as JSON integers: `"number":22`, `"priority":0`"
    (https://github.com/brekkylab/backlot/issues/981)."""
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


def encode(answer: JsonValue) -> bytes:
    """Apollo's body: compact JSON ending in a newline (observed, https://github.com/brekkylab/backlot/issues/372,
    section 6)."""
    return (json.dumps(_plain(answer), separators=(",", ":"), ensure_ascii=False) + "\n").encode()


def location(line: int, column: int) -> JsonValue:
    return {"line": line, "column": column}


class Refusal(ServiceRefusal):
    """Linear refused the request, with `status` and its envelope already written."""

    def __init__(self, status: int, answer: JsonValue) -> None:
        super().__init__(json.dumps(answer))
        self.status = status
        self.answer = answer

    def render(self, asked: Asked) -> Rendered:
        del asked
        return Rendered(status=self.status, content_type=JSON, body=encode(self.answer))


def request_error(
    message: str,
    *,
    code: str,
    status: int,
    error_type: str = "graphql error",
    locations: list[JsonValue] | None = None,
) -> Refusal:
    """A request Apollo refuses before anything runs: observed as 400 with `{"http":{"status":400,"headers":{}},
    "code":"<CODE>","type":"graphql error","userError":true}` on each error
    (https://github.com/brekkylab/backlot/issues/372, section 4)."""
    entry: dict[str, JsonValue] = {"message": message}
    if locations:
        entry["locations"] = locations
    entry["extensions"] = {
        "http": {"status": status, "headers": {}},
        "code": code,
        "type": error_type,
        "userError": True,
    }
    return Refusal(status, {"errors": [entry]})


def validation_failed(message: str, line: int, column: int) -> Refusal:
    """Observed: `{ nosuchfield }` is 400 "Cannot query field "nosuchfield" on type "Query"." with code
    GRAPHQL_VALIDATION_FAILED (https://github.com/brekkylab/backlot/issues/372, section 4)."""
    return request_error(message, code="GRAPHQL_VALIDATION_FAILED", status=400, locations=[location(line, column)])


def parse_failed(message: str, line: int, column: int) -> Refusal:
    """Observed: `{` is 400 "Syntax Error: Expected Name, found <EOF>." with code GRAPHQL_PARSE_FAILED
    (https://github.com/brekkylab/backlot/issues/372, section 4)."""
    return request_error(message, code="GRAPHQL_PARSE_FAILED", status=400, locations=[location(line, column)])


class FieldError(Exception):
    """An error a root field answers while the document runs: Linear answers 200 with `errors` and `data: null`
    (every served root field is non-null), errors first."""

    def __init__(self, entry: dict[str, JsonValue]) -> None:
        super().__init__(json.dumps(entry))
        self.entry = entry


def not_found(type_name: str, path: list[JsonValue], line: int, column: int) -> FieldError:
    """Observed: `issue(id: "<unknown uuid>")` answers `{"message":"Entity not found: Issue","path":["issue"],
    "locations":[...],"extensions":{"type":"invalid input","code":"INPUT_ERROR","statusCode":400,"userError":true,
    "userPresentableMessage":"Could not find referenced Issue."}}`; `team` and `user` "are the same shape with `Team`
    and `User`" (https://github.com/brekkylab/backlot/issues/372, section 4)."""
    return FieldError(
        {
            "message": f"Entity not found: {type_name}",
            "path": path,
            "locations": [location(line, column)],
            "extensions": {
                "type": "invalid input",
                "code": "INPUT_ERROR",
                "statusCode": 400,
                "userError": True,
                "userPresentableMessage": f"Could not find referenced {type_name}.",
            },
        }
    )


def argument_invalid(
    path: list[JsonValue], line: int, column: int, errors: list[JsonValue], presentable: str | None
) -> FieldError:
    """Observed: "Argument Validation Error" with `code: INVALID_INPUT`, the constraints in `validationErrors`,
    `type: "invalid input"`, `userError: true`, and `userPresentableMessage` the first constraint's text with a full
    stop, where it has one (https://github.com/brekkylab/backlot/issues/370)."""
    extensions: dict[str, JsonValue] = {
        "code": "INVALID_INPUT",
        "validationErrors": errors,
        "type": "invalid input",
        "userError": True,
    }
    if presentable is not None:
        extensions["userPresentableMessage"] = presentable
    return FieldError(
        {
            "message": "Argument Validation Error",
            "path": path,
            "locations": [location(line, column)],
            "extensions": extensions,
        }
    )


def constraint(
    target: JsonValue,
    value: JsonValue,
    prop: str,
    constraints: dict[str, JsonValue] | None,
    children: list[JsonValue] | None = None,
) -> JsonValue:
    """One entry of `validationErrors`, as Linear writes it: an entry that only holds others carries no
    `constraints` (https://github.com/brekkylab/backlot/issues/370)."""
    entry: dict[str, JsonValue] = {"target": target, "value": value, "property": prop, "children": children or []}
    if constraints is not None:
        entry["constraints"] = constraints
    return entry


def error_answer(status: int, code: str, message: str) -> Rendered:
    """What Minutehand answers in Linear's place (501, 500), in Linear's error envelope with the code in
    `extensions.code`, where Linear's own errors carry theirs."""
    body = encode({"errors": [{"message": message, "extensions": {"code": code}}]})
    return Rendered(status=status, content_type=JSON, body=body)


def undocumented(case: str) -> NotServed:
    """A request Linear answers in words no page or recording gives: refused by name, never answered with invented
    ones."""
    return NotServed(f"{case} (Linear's answer to it is not documented)")
