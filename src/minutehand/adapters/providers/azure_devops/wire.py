"""Azure DevOps' own JSON: the only module that parses or builds it.

Four families live here:

- **Stored** — `StoredOrganization`, `StoredUser`, `StoredCredential`, `StoredProject`, `StoredTeam`,
  `StoredWorkItem`, `StoredComment`, `StoredOperation`, `StoredFaultUse`: the body of each entity in the store.
  A process's work item types, their states and the project's iterations live on the project, as Azure DevOps
  shows them per project (`GET {project}/_apis/wit/workitemtypes`).
- **Requests** — one model per body the API takes, with the properties its description documents that this fake
  does not act on (`UNSERVED`), refused by name.
- **Answers** — the resources as the REST API returns them, built as JSON trees by the `*_out` functions.
- **Errors** — `Refusal`, Azure DevOps' error body `{"$id", "innerException", "message", "typeName", "typeKey",
  "errorCode", "eventId"}`, as recorded (`tests/data/azure_devops/observed/workitem_unknown.http`).

Every timestamp is written as Azure DevOps writes one: `2026-12-11T11:46:36.85Z`, UTC, the fraction without
trailing zeros (`tests/data/azure_devops/observed/workitem_shape.http`).
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import ClassVar, TypeVar

from pydantic import ConfigDict, Field, JsonValue, ValidationError

from minutehand.domain.errors import Asked, NotServed, Rendered, ServiceRefusal
from minutehand.domain.scenario import Model, TicketState

Json = dict[str, JsonValue]


class Wire(Model):
    """An Azure DevOps body, named in its own camelCase where it names the thing."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)


# --------------------------------------------------------------------------- errors


ERROR_TYPE = "application/json; charset=utf-8"
"""The content type Azure DevOps answers an error with (recorded)."""


class Refusal(ServiceRefusal):
    """Azure DevOps answered with an error status, in its error body. `type_name` and `type_key` are the .NET
    exception's, `event_id` the body's `eventId`; each refusal names the recording or page it was read from."""

    def __init__(
        self,
        status: int,
        message: str,
        *,
        type_name: str | None,
        type_key: str | None,
        event_id: int,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.type_name = type_name
        self.type_key = type_key
        self.event_id = event_id
        self.retry_after = retry_after

    def body(self) -> bytes:
        return json.dumps(
            {
                "$id": "1",
                "innerException": None,
                "message": self.message,
                "typeName": self.type_name,
                "typeKey": self.type_key,
                "errorCode": 0,
                "eventId": self.event_id,
            },
            separators=(",", ":"),
        ).encode()

    def headers(self) -> list[tuple[str, str]]:
        return [("retry-after", str(self.retry_after))] if self.retry_after is not None else []

    def render(self, asked: Asked) -> Rendered:
        return Rendered(status=self.status, content_type=ERROR_TYPE, body=self.body(), headers=self.headers())


class Unrouted(ServiceRefusal):
    """A path under a claimed host that no route of the service answers: Azure DevOps' HTML 404 page, cut to its
    title and message (`tests/data/azure_devops/observed/unknown_route.http`, `organization_unknown.http`)."""

    PAGE = (
        "<!DOCTYPE html><html><head><title>404 - Page not found</title></head><body>"
        "<div class=\"details\">Looks like this page doesn't exist or can't be found. Make sure the URL is correct."
        "</div></body></html>"
    )

    def __init__(self, path: str) -> None:
        super().__init__(f"no route answers {path}")

    def render(self, asked: Asked) -> Rendered:
        return Rendered(status=404, content_type="text/html", body=self.PAGE.encode())


class MethodRefused(ServiceRefusal):
    """A method a route has not got: `{"count":1,"value":{"Message":"The requested resource does not support http
    method 'GET'."}}`, 405 (`tests/data/azure_devops/observed/wiql_get.http`)."""

    def __init__(self, method: str) -> None:
        super().__init__(f"The requested resource does not support http method '{method}'.")
        self.method = method

    def render(self, asked: Asked) -> Rendered:
        body = {
            "count": 1,
            "value": {"Message": f"The requested resource does not support http method '{self.method}'."},
        }
        return Rendered(status=405, content_type=ERROR_TYPE, body=json.dumps(body, separators=(",", ":")).encode())


def error_answer(status: int, message: str) -> Rendered:
    """What Minutehand answers in Azure DevOps' place (501, 500), in its error body so a client raises its own
    error with `message` intact. `typeName` and `typeKey` name Minutehand, not an Azure DevOps exception."""
    body = {
        "$id": "1",
        "innerException": None,
        "message": message,
        "typeName": "Minutehand.NotServed",
        "typeKey": "MinutehandNotServed",
        "errorCode": 0,
        "eventId": 0,
    }
    return Rendered(status=status, content_type=ERROR_TYPE, body=json.dumps(body, separators=(",", ":")).encode())


def no_work_item(item: int | str) -> Refusal:
    """Recorded (`tests/data/azure_devops/observed/workitem_unknown.http`, `batch_unknown_item.http`)."""
    return Refusal(
        404,
        f"TF401232: Work item {item} does not exist, or you do not have permissions to read it.",
        type_name="Microsoft.TeamFoundation.WorkItemTracking.Server.WorkItemUnauthorizedAccessException, "
        "Microsoft.TeamFoundation.WorkItemTracking.Server",
        type_key="WorkItemUnauthorizedAccessException",
        event_id=3200,
    )


def comments_no_work_item(item: int | str) -> Refusal:
    """Recorded (`tests/data/azure_devops/observed/comments_unknown_item.http`)."""
    return Refusal(
        404,
        f"TF401231: Work item {item} does not exist.",
        type_name="Microsoft.TeamFoundation.WorkItemTracking.Server.WorkItemNotFoundException, "
        "Microsoft.TeamFoundation.WorkItemTracking.Server",
        type_key="WorkItemNotFoundException",
        event_id=3200,
    )


def version_out_of_range(asked: str) -> Refusal:
    """Recorded (`tests/data/azure_devops/observed/api_version_out_of_range.http`): the latest version the service named was 7.2."""
    return Refusal(
        400,
        f"The requested REST API version of {asked} is out of range for this server. The latest REST API version "
        "this server supports is 7.2.",
        type_name="Microsoft.VisualStudio.Services.WebApi.VssVersionOutOfRangeException, "
        "Microsoft.VisualStudio.Services.WebApi",
        type_key="VssVersionOutOfRangeException",
        event_id=3000,
    )


def preview_required(asked: str) -> Refusal:
    """Recorded (`tests/data/azure_devops/observed/comments_without_preview.http`)."""
    return Refusal(
        400,
        f'The requested version "{asked}" of the resource is under preview. The -preview flag must be supplied in '
        f'the api-version for such requests. For example: "{asked}-preview"',
        type_name="Microsoft.VisualStudio.Services.WebApi.VssInvalidPreviewVersionException, "
        "Microsoft.VisualStudio.Services.WebApi",
        type_key="VssInvalidPreviewVersionException",
        event_id=3000,
    )


def expand_with_fields() -> Refusal:
    """Recorded (`tests/data/azure_devops/observed/fields_and_expand.http`)."""
    return Refusal(
        400,
        "The expand parameter can not be used with the fields parameter.",
        type_name="Microsoft.Azure.Boards.WebApi.Common.ConflictingParametersException, "
        "Microsoft.Azure.Boards.WebApi.Common",
        type_key="ConflictingParametersException",
        event_id=3000,
    )


def rate_limited(resource: str, namespace: str, retry_after: int) -> Refusal:
    """429 with `Retry-After`, and the message the rate-limits page quotes
    (https://learn.microsoft.com/en-us/azure/devops/integrate/concepts/rate-limits). The page gives no exception
    type, so `typeName` and `typeKey` are null."""
    return Refusal(
        429,
        f"TF400733: The request has been canceled: Request was blocked due to exceeding usage of resource "
        f"{resource} in namespace {namespace}.",
        type_name=None,
        type_key=None,
        event_id=3000,
        retry_after=retry_after,
    )


# --------------------------------------------------------------------------- time


def ado_time(at: datetime) -> str:
    """`2026-12-11T11:46:36.85Z`: UTC, the fraction cut to milliseconds and without trailing zeros, as recorded."""
    at = at.astimezone(UTC)
    millis = at.microsecond // 1000
    text = at.strftime("%Y-%m-%dT%H:%M:%S")
    if millis:
        text += f".{millis:03d}".rstrip("0")
    return text + "Z"


# --------------------------------------------------------------------------- stored


class StateCategory(StrEnum):
    """A workflow state's category (https://learn.microsoft.com/en-us/azure/devops/boards/work-items/
    workflow-and-state-categories), spelled as `GET workitemtypes/{type}/states` answers it."""

    PROPOSED = "Proposed"
    IN_PROGRESS = "InProgress"
    RESOLVED = "Resolved"
    COMPLETED = "Completed"
    REMOVED = "Removed"

    def outcome(self) -> TicketState:
        """What a work item in a state of this category is across providers: Proposed not begun, In Progress and
        Resolved being worked on, Completed finished, Removed taken out of scope."""
        match self:
            case StateCategory.PROPOSED:
                return TicketState.OPEN
            case StateCategory.IN_PROGRESS | StateCategory.RESOLVED:
                return TicketState.STARTED
            case StateCategory.COMPLETED:
                return TicketState.DONE
            case StateCategory.REMOVED:
                return TicketState.CANCELLED


class Process(StrEnum):
    """The default processes a project is created from (https://learn.microsoft.com/en-us/azure/devops/boards/
    work-items/guidance/choose-process)."""

    AGILE = "Agile"
    SCRUM = "Scrum"
    BASIC = "Basic"


class StoredState(Wire):
    name: str
    category: StateCategory
    color: str | None = Field(default=None, description="None where no page or recording gives the state's color")


class StoredType(Wire):
    name: str
    referenceName: str
    color: str | None = Field(default=None, description="None where no page or recording gives the type's color")
    states: list[StoredState]
    estimate: str | None = Field(default=None, description="The reference name of the field that sizes it, if any")
    transitions: dict[str, list[str]] | None = Field(
        default=None,
        description="Each state and the states it may move to, '' naming a new item's; None: any state to any",
    )

    def may_move(self, source: str | None, target: str) -> bool:
        """Whether an item may move from `source` (None for a new item) to `target`."""
        if self.transitions is None:
            return source is not None or target == self.states[0].name
        allowed = self.transitions[source or ""] if (source or "") in self.transitions else []
        return target == source or target in allowed

    def state(self, name: str) -> StoredState | None:
        return next((s for s in self.states if s.name.lower() == name.lower()), None)


class StoredIteration(Wire):
    identifier: str = Field(description="The node's GUID")
    nodeId: int
    name: str
    startDate: datetime | None = None
    finishDate: datetime | None = None


class StoredProject(Wire):
    id: str
    name: str
    description: str = ""
    process: Process
    processId: str
    visibility: str = "private"
    capabilities: dict[str, dict[str, str]] = Field(
        default={}, description="As the creating call sent them, kept verbatim; none for a seeded project"
    )
    rootIterationId: int
    rootIteration: str = Field(description="The root iteration node's GUID")
    iterations: list[StoredIteration] = []
    types: list[StoredType]
    defaultTeam: str
    lastUpdateTime: datetime
    revision: int

    def work_item_type(self, name: str) -> StoredType | None:
        return next((t for t in self.types if t.name.lower() == name.lower()), None)

    def iteration_path(self, iteration: StoredIteration) -> str:
        return f"{self.name}\\{iteration.name}"


class StoredOrganization(Wire):
    name: str
    instanceId: str
    agent: str = Field(description="The agent's own user id")
    processes: dict[Process, str] = Field(description="Each process's id, its `templateTypeId`")
    defaultProcess: Process = Field(default=Process.AGILE, description="The process `isDefault` names: the seed's")
    rateLimits: list[StoredRateLimit] = []


class AccessLevel(StrEnum):
    """`AccessLevel.accountLicenseType` values a seed may give (the Member Entitlement Management description)."""

    STAKEHOLDER = "stakeholder"
    EXPRESS = "express"
    ADVANCED = "advanced"


LICENSE_NAMES = {AccessLevel.STAKEHOLDER: "Stakeholder", AccessLevel.EXPRESS: "Basic",
                 AccessLevel.ADVANCED: "Basic + Test Plans"}  # fmt: skip
"""Each license's display name, as the access levels page names them
(https://learn.microsoft.com/en-us/azure/devops/organizations/security/access-levels)."""


class StoredUser(Wire):
    id: str = Field(description="The user's id, a GUID: an IdentityRef's `id` and the user entitlement's `id`")
    descriptor: str
    displayName: str
    mail: str
    guest: bool = False
    license: AccessLevel = AccessLevel.EXPRESS
    active: bool = True
    tenant: str = Field(description="The directory's GUID: a Graph user's `domain`")


class StoredCredential(Wire):
    id: str
    account: str
    secret: str


class StoredTeam(Wire):
    id: str
    name: str
    project: str
    description: str = ""
    members: list[str] = []
    admins: list[str] = []
    iterations: list[str] = Field(default=[], description="The iteration node GUIDs the team has selected")


class StoredRelation(Wire):
    """A link to another work item of the organization: its relation type and the other item's id."""

    rel: str
    target: int
    attributes: Json = {}


class StoredWorkItem(Wire):
    id: int
    rev: int
    project: str
    fields: Json = Field(description="Every field Azure DevOps holds, by reference name; identities by user id")
    relations: list[StoredRelation] = []
    seededFrom: int | None = None


class StoredComment(Wire):
    id: int
    workItemId: int
    text: str
    createdBy: str
    createdDate: datetime
    modifiedBy: str
    modifiedDate: datetime
    version: int = 1
    seededFrom: int | None = None


class OperationStatus(StrEnum):
    QUEUED = "queued"
    SUCCEEDED = "succeeded"


class StoredOperation(Wire):
    id: str
    project: str
    status: OperationStatus


class StoredRateLimit(Wire):
    """A seeded or declared throttle: the next `times` calls whose path after the organization starts with `path`
    (`/Launch/_apis/wit/workItems/`; and whose method is `method`, when given) answered 429 with `Retry-After`."""

    path: str
    method: str | None = None
    times: int = Field(default=1, ge=1)
    retry_after: int = Field(default=30, ge=0)
    resource: str = Field(min_length=1, description="The resource the message names")
    namespace: str = Field(min_length=1, description="The namespace id the message names")


class StoredFaultUse(Wire):
    used: int


class StoredDeclaredLimits(Wire):
    limits: list[StoredRateLimit] = []


StoredOrganization.model_rebuild()

StoredModel = TypeVar(
    "StoredModel",
    StoredOrganization,
    StoredUser,
    StoredCredential,
    StoredProject,
    StoredTeam,
    StoredWorkItem,
    StoredComment,
    StoredOperation,
    StoredFaultUse,
    StoredDeclaredLimits,
)


def parse(model: type[StoredModel], body: str) -> StoredModel:
    return model.model_validate_json(body)


def dump(entity: Wire) -> str:
    return entity.model_dump_json(by_alias=True)


# --------------------------------------------------------------------------- requests


INVALID_BODY = "a request body that is not the JSON the operation's description takes"


class Request(Wire):
    """A request body as the description documents it: the properties this fake acts on are its fields; `UNSERVED`
    names the documented properties it does not act on, refused by name when sent with a value."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    UNSERVED: ClassVar[frozenset[str]] = frozenset()


class ProjectIn(Request):
    """`POST _apis/projects` (`TeamProject`)."""

    UNSERVED = frozenset({"_links", "abbreviation", "defaultTeam", "defaultTeamImageUrl", "id", "lastUpdateTime",
                          "revision", "state", "url"})  # fmt: skip

    name: str | None = None
    description: str | None = None
    visibility: str | None = None
    capabilities: dict[str, dict[str, str]] | None = None


class WiqlIn(Request):
    """`POST _apis/wit/wiql` (`Wiql`)."""

    query: str | None = None


class BatchIn(Request):
    """`POST _apis/wit/workitemsbatch` (`WorkItemBatchGetRequest`)."""

    UNSERVED = frozenset({"asOf"})

    ids: list[int] | None = None
    errorPolicy: str | None = None
    fields: list[str] | None = None
    expand: str | None = Field(default=None, alias="$expand")


class CommentIn(Request):
    """`POST _apis/wit/workItems/{id}/comments` (`CommentCreate`)."""

    text: str | None = None


class PatchOperation(Wire):
    """One JSON Patch operation (`JsonPatchOperation`): `op`, `path`, `from`, `value`."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    op: str
    path: str
    from_: str | None = Field(default=None, alias="from")
    value: JsonValue = None


Body = TypeVar("Body", ProjectIn, WiqlIn, BatchIn, CommentIn)


def read_body(model: type[Body], raw: bytes) -> Body:
    """A request body as the model; a property its description documents that this fake does not act on is refused
    by name. A body that is no JSON object is refused by name too: what Azure DevOps answers it is not recorded."""
    try:
        decoded = json.loads(raw) if raw.strip() else None
    except json.JSONDecodeError as error:
        raise NotServed(f"{INVALID_BODY} ({model.__name__})") from error
    if not isinstance(decoded, dict):
        raise NotServed(f"{INVALID_BODY} ({model.__name__})")
    for name, value in decoded.items():
        if name in model.UNSERVED and value not in (None, "", [], {}):
            raise NotServed(f"the '{name}' property of a {model.__name__} body")
    try:
        return model.model_validate(decoded)
    except ValidationError as error:
        raise NotServed(f"{INVALID_BODY} ({model.__name__})") from error


def read_patch(raw: bytes) -> list[PatchOperation]:
    """A JSON Patch document: a list of operations. Anything else is refused by name."""
    try:
        decoded = json.loads(raw) if raw.strip() else None
    except json.JSONDecodeError as error:
        raise NotServed("a JSON Patch body that is not JSON") from error
    if not isinstance(decoded, list):
        raise NotServed("a JSON Patch body that is not a list of operations")
    try:
        return [PatchOperation.model_validate(item) for item in decoded]
    except ValidationError as error:
        raise NotServed("a JSON Patch operation without `op` and `path`") from error


# --------------------------------------------------------------------------- answers


def render(tree: object) -> bytes:
    return json.dumps(tree, ensure_ascii=False, separators=(",", ":")).encode()


def descriptor(user_id: str) -> str:
    """A Graph user descriptor: `aad.` and the user's id in unpadded URL-safe base64, the shape of the Graph examples'
    descriptors (`aad.YWZkMzM2ZGQtZTgwYy03MWViLThlYmQtODMzNjMxYmEwNWM2` is `afd336dd-e80c-…` encoded,
    Users_List's example in the pinned description)."""
    return "aad." + base64.urlsafe_b64encode(user_id.encode()).decode("ascii").rstrip("=")


def identity_ref(org: str, user: StoredUser) -> Json:
    """An `IdentityRef`, with the keys the recorded and documented work items carry
    (`tests/data/azure_devops/observed/workitem_shape.http`; the Work Items - Get example)."""
    return {
        "displayName": user.displayName,
        "url": f"https://vssps.dev.azure.com/{org}/_apis/Identities/{user.id}",
        "_links": {
            "avatar": {"href": f"https://dev.azure.com/{org}/_apis/GraphProfile/MemberAvatars/{user.descriptor}"}
        },
        "id": user.id,
        "uniqueName": user.mail,
        "imageUrl": f"https://dev.azure.com/{org}/_api/_common/identityImage?id={user.id}",
        "descriptor": user.descriptor,
    }


def graph_user(org: str, user: StoredUser) -> Json:
    """A `GraphUser`, with the keys Users_List's example carries."""
    base = f"https://vssps.dev.azure.com/{org}/_apis/Graph"
    return {
        "subjectKind": "user",
        "metaType": "guest" if user.guest else "member",
        "domain": user.tenant,
        "principalName": user.mail,
        "mailAddress": user.mail,
        "origin": "aad",
        "originId": user.id,
        "displayName": user.displayName,
        "_links": {
            "self": {"href": f"{base}/Users/{user.descriptor}"},
            "memberships": {"href": f"{base}/Memberships/{user.descriptor}"},
            "membershipState": {"href": f"{base}/MembershipStates/{user.descriptor}"},
            "storageKey": {"href": f"{base}/StorageKeys/{user.descriptor}"},
            "avatar": {"href": f"https://dev.azure.com/{org}/_apis/GraphProfile/MemberAvatars/{user.descriptor}"},
        },
        "url": f"{base}/Users/{user.descriptor}",
        "descriptor": user.descriptor,
    }


def user_entitlement(org: str, user: StoredUser) -> Json:
    """A `UserEntitlement`, with the keys User Entitlements_Get's example carries."""
    return {
        "id": user.id,
        "user": graph_user(org, user),
        "accessLevel": {
            "licensingSource": "account",
            "accountLicenseType": user.license.value,
            "msdnLicenseType": "none",
            "licenseDisplayName": LICENSE_NAMES[user.license],
            "status": "active" if user.active else "disabled",
            "statusMessage": "",
            "assignmentSource": "unknown",
        },
        "projectEntitlements": [],
        "extensions": [],
        "groupAssignments": [],
    }


def project_ref(org: str, project: StoredProject) -> Json:
    """A `TeamProjectReference`, as Projects_List's example lists one."""
    found: Json = {
        "id": project.id,
        "name": project.name,
        "url": f"https://dev.azure.com/{org}/_apis/projects/{project.id}",
        "state": "wellFormed",
        "revision": project.revision,
        "visibility": project.visibility,
        "lastUpdateTime": ado_time(project.lastUpdateTime),
    }
    if project.description:
        found["description"] = project.description
    return found


def state_out(state: StoredState) -> Json:
    """A `WorkItemStateColor`: `name`, `color`, `category`, as the states example lists them; no color where none
    is documented."""
    found: Json = {"name": state.name}
    if state.color is not None:
        found["color"] = state.color
    found["category"] = state.category.value
    return found
