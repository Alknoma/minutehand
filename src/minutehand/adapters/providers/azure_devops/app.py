"""Azure DevOps Services' REST API (api-version 7.1), as an ASGI app over the run's store and clock.

One app answers three hosts, told apart by the request's host, each serving its description's paths under
`/{organization}/`: `dev.azure.com` (Core, Operations, Work Item Tracking, Work), `vssps.dev.azure.com` (Graph)
and `vsaex.dev.azure.com` (Member Entitlement Management).

Minutehand does not enforce credentials or permissions: any credential, or none, is let in. A credential tells who
calls only: a personal access token the seed names, sent as Basic's password (or as a Bearer token), acts as its
user, and anything else acts as the agent's user.

Every operation of the six descriptions this fake loads is either served by a handler below or refused by name
(`surface.UNSERVED`, raised as `NotServed`, which the proxy answers 501 in Azure DevOps' error body); so is a
documented query parameter or body property a served operation does not act on, and every case no page or recording
answers.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time
from urllib.parse import quote

from pydantic import JsonValue
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from minutehand.adapters import answering
from minutehand.adapters.providers.azure_devops import search, seed, state, wiql, wire
from minutehand.adapters.providers.azure_devops.state import AdoWorld
from minutehand.adapters.providers.azure_devops.surface import UNSERVED
from minutehand.domain.errors import NotServed
from minutehand.domain.world import Actor, Operation
from minutehand.ports.clock import Clock
from minutehand.ports.store import Store

_JSON = "application/json; charset=utf-8"
CORE = "dev.azure.com"
GRAPH = "vssps.dev.azure.com"
ENTITLEMENTS = "vsaex.dev.azure.com"
_VERSION = re.compile(r"^(\d+)\.(\d+)(-preview(?:\.\d+)?)?$")
IDENTITY_FIELDS = frozenset({"System.AssignedTo", "System.CreatedBy", "System.ChangedBy"})
READ_ONLY = frozenset({"System.Id", "System.Rev", "System.CreatedDate", "System.CreatedBy", "System.ChangedDate",
                       "System.ChangedBy", "System.TeamProject", "System.WorkItemType", "System.CommentCount",
                       "System.Parent", "Microsoft.VSTS.Common.StateChangeDate"})  # fmt: skip
"""Fields Azure DevOps fills itself; a patch naming one is refused by name (its answer is not documented)."""
LINKS = state.LINKS
HISTORY = "System.History"
"""Writing it adds a comment: the Update reference's example writes "Johnnie is going to take this work over." to work
item 299's System.History (PATCH__wit_workitems__taskId_3.json), and Comments - Get Comments' example lists that text
as a comment of 299 (GET__wit_workitems__issueId__comments_3.json)."""
LINK_ATTRIBUTES = frozenset({"comment"})
"""The relation attributes a patch may set: Azure DevOps' own `comment` (the Update reference's "Add a link")."""
PARENT_OF = state.PARENT_OF


@dataclass(frozen=True)
class Call:
    """One call: who makes it, the organization it names, the project and team its path names, its body."""

    request: Request
    raw: bytes
    params: dict[str, str]
    user: str
    org: str
    project: wire.StoredProject | None
    team: wire.StoredTeam | None


Answer = tuple[int, object]
Handler = Callable[[Call], Answer]


@dataclass(frozen=True)
class Served:
    """One operation of a description this fake serves: its handler, the path shapes it answers (the description's
    own and, where the reference marks `project` or `team` optional, the same without them), whether its version is a
    preview, and the query parameters its description documents that it acts on or refuses by name."""

    method: str
    key: str
    """The description's host and path template, `dev.azure.com/{organization}/_apis/projects`."""
    handler: Handler
    shapes: tuple[str, ...] = ()
    preview: bool = False
    reads: frozenset[str] = frozenset()
    refuses: frozenset[str] = frozenset()


@dataclass(frozen=True)
class _Shape:
    host: str
    text: str
    pattern: re.Pattern[str]
    literals: float
    """Literal segments, a segment with literal text beside a parameter (`${type}`) counting half."""


def _shape(key: str) -> _Shape:
    host, _, path = key.partition("/")
    parts: list[str] = []
    literals = 0.0
    for segment in path.split("/"):
        if segment == "{path}":
            parts.append("(?P<path>(?:/.*)?)")
            continue
        parts.append("/" + re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>[^/]+)", re.escape(segment)))
        if "{" not in segment:
            literals += 1
        elif not segment.startswith("{"):
            literals += 0.5
    regex = "".join(parts)
    return _Shape(host, key, re.compile(f"^{regex}/?$", re.IGNORECASE), literals)


def _param(request: Request, name: str) -> str | None:
    return request.query_params[name] if name in request.query_params else None


def _flag(request: Request, name: str) -> bool:
    return (_param(request, name) or "false").lower() == "true"


def _count(request: Request, name: str) -> int | None:
    text = _param(request, name)
    if text is None or text == "":
        return None
    if not text.isdigit():
        raise NotServed(f"{name}={text!r}: what Azure DevOps answers a value that is no count is not documented")
    return int(text)


def _listed(found: list[JsonValue]) -> wire.Json:
    """A list answer as Azure DevOps wraps one: `count` and `value` (Projects_List's and Teams' examples)."""
    return {"count": len(found), "value": found}


def _paged(request: Request, found: list[JsonValue]) -> list[JsonValue]:
    skip = _count(request, "$skip") or 0
    top = _count(request, "$top")
    return found[skip:] if top is None else found[skip : skip + top]


class AdoApi:
    def __init__(self, store: Store, clock: Clock) -> None:
        self._world = AdoWorld(store)
        self._clock = clock
        self._shapes: list[tuple[_Shape, Served]] = []
        self._unserved: list[tuple[_Shape, str]] = []

    @property
    def world(self) -> AdoWorld:
        return self._world

    # ------------------------------------------------------------------ routing

    def serve(self, served: Served) -> None:
        for shape in (served.key, *served.shapes):
            self._shapes.append((_shape(shape), served))

    def refuse(self, key: str, methods: tuple[str, ...]) -> None:
        shape = _shape(key)
        self._unserved += [(shape, method) for method in methods]

    def served(self) -> list[Served]:
        return list({id(s): s for _, s in self._shapes}.values())

    def resolve(self, method: str, host: str, path: str) -> tuple[Served, dict[str, str]]:
        """The operation `path` names on `host`, the most literal shape winning (`workitems/$Task` over
        `workitems/{id}`)."""
        matched = [(s, served, m) for s, served in self._shapes if s.host == host and (m := s.pattern.match(path))]
        refused = [(s, m) for s, verb in self._unserved if s.host == host and (m := s.pattern.match(path))]
        best = max([s.literals for s, _, _ in matched] + [s.literals for s, _ in refused], default=-1.0)
        for shape, served, found in matched:
            if shape.literals == best and served.method == method:
                return served, {k: v for k, v in found.groupdict().items() if v is not None}
        for shape, verb in self._unserved:
            if shape.host == host and shape.literals == best and verb == method and shape.pattern.match(path):
                raise NotServed(
                    f"{method} {shape.text} is in Azure DevOps' REST reference; this fake does not serve it"
                )
        if best >= 0:
            raise wire.MethodRefused(method)
        raise wire.Unrouted(path)

    async def answer(self, request: Request) -> Response:
        host = (request.url.hostname or "").lower()
        path = request.url.path
        try:
            served, params = self.resolve(request.method, host, path)
            org = self._world.organization()
            if params["organization"].lower() != org.name.lower():
                raise wire.Unrouted(path)
            self._version(request, served)
            refused = sorted(served.refuses & set(request.query_params))
            if refused:
                raise NotServed(f"the '{refused[0]}' parameter of {served.method} {served.key}")
            self._throttle(request.method, path)
            project = self._project(params["project"]) if "project" in params else None
            if "projectId" in params:
                project = self._project(params["projectId"])
            team = None
            if "team" in params:
                assert project is not None
                team = self._world.find_team(project, params["team"])
                if team is None:
                    raise NotServed(f"a team {params['team']!r} the project has not got: its answer is not recorded")
            call = Call(request, await request.body(), params, self._caller(request), org.name, project, team)
            status, tree = served.handler(call)
            if status == 204 or tree is None:
                return Response(status_code=status)
            return Response(wire.render(tree), status_code=status, media_type=_JSON)
        except wire.Refusal as refusal:
            return Response(
                refusal.body(), status_code=refusal.status, media_type=_JSON, headers=dict(refusal.headers())
            )
        except wire.Unrouted:
            return Response(wire.Unrouted.PAGE, status_code=404, media_type="text/html")
        except wire.MethodRefused as refused_method:
            body = {"count": 1, "value": {"Message": str(refused_method)}}
            return Response(wire.render(body), status_code=405, media_type=_JSON)

    def _version(self, request: Request, served: Served) -> None:
        """`api-version` as Azure DevOps reads it: a version above the latest is a 400, a preview resource asked for
        without `-preview` is a 400 (both recorded); a GET without one is answered (recorded); anything but 7.1 is
        refused by name, since this fake answers 7.1 only."""
        asked = _param(request, "api-version")
        if asked is None:
            if request.method == "GET" and not served.preview:
                return
            raise NotServed(f"{request.method} without api-version: what Azure DevOps answers is recorded for GET only")
        found = _VERSION.match(asked.strip())
        if found is None:
            raise NotServed(f"api-version={asked!r}: what Azure DevOps answers is not recorded")
        major, minor, preview = int(found.group(1)), int(found.group(2)), found.group(3)
        if (major, minor) > (7, 2):
            raise wire.version_out_of_range(f"{major}.{minor}")
        if (major, minor) != (7, 1):
            raise NotServed(f"api-version={asked}: this fake answers 7.1 only")
        if served.preview and preview is None:
            raise wire.preview_required(f"{major}.{minor}")
        if preview is not None and not served.preview:
            raise NotServed(f"api-version={asked} on {served.key}, which is not a preview: its answer is not recorded")

    def _throttle(self, method: str, path: str) -> None:
        """A declared rate limit's `path` is matched against the request's path after its organization segment."""
        within = "/" + path.lstrip("/").partition("/")[2]
        for index, limit in self._world.rate_limits():
            if limit.method is not None and limit.method.upper() != method:
                continue
            if not within.startswith(limit.path):
                continue
            used = self._world.fault_use(index)
            if used < limit.times:
                self._world.spend_fault(index, used + 1)
                answering.injected()
                raise wire.rate_limited(limit.resource, limit.namespace, limit.retry_after)

    def _caller(self, request: Request) -> str:
        """Who makes the call; never a refusal. A seeded token is its user's, whether sent as Basic's password
        (with any user name, as a personal access token is sent) or as a Bearer token; anything else, or no
        Authorization at all, is the agent's."""
        agent = self._world.organization().agent
        authorization = request.headers["authorization"] if "authorization" in request.headers else ""
        scheme, _, value = authorization.strip().partition(" ")
        value = value.strip()
        secret = value
        if scheme.lower() == "basic":
            try:
                secret = base64.b64decode(value).decode("utf-8").partition(":")[2]
            except (binascii.Error, UnicodeDecodeError):
                return agent
        elif scheme.lower() != "bearer":
            return agent
        found = next((c for c in self._world.credentials() if c.secret == secret), None)
        return found.account if found is not None else agent

    def _project(self, reference: str) -> wire.StoredProject:
        project = self._world.find_project(reference)
        if project is None:
            raise NotServed(
                f"a project {reference!r} the organization has not got: what Azure DevOps answers a signed-in caller "
                "is not recorded"
            )
        return project

    def _now(self) -> datetime:
        return self._clock.now()

    def _user(self, user: str) -> wire.StoredUser:
        found = self._world.user(user)
        if found is None:
            raise LookupError(f"no Azure DevOps user {user} in this world")
        return found

    # ------------------------------------------------------------------ presenting

    def project_out(self, call: Call, project: wire.StoredProject, *, capabilities: bool) -> wire.Json:
        """A `TeamProject`, with the keys the recorded one carries (`tests/data/azure_devops/observed/project_get.http`)."""
        base = f"https://dev.azure.com/{call.org}"
        team = self._world.team(project.defaultTeam)
        found = wire.project_ref(call.org, project)
        found["_links"] = {
            "self": {"href": f"{base}/_apis/projects/{project.id}"},
            "collection": {"href": f"{base}/_apis/projectCollections/{self._world.organization().instanceId}"},
            "web": {"href": f"{base}/{quote(project.name)}"},
        }
        if team is not None:
            found["defaultTeam"] = {
                "id": team.id,
                "name": team.name,
                "url": f"{base}/_apis/projects/{project.id}/teams/{team.id}",
            }
        if capabilities:
            held: dict[str, JsonValue] = {}
            for name, value in project.capabilities.items():
                inner: dict[str, JsonValue] = dict(value)
                held[name] = inner
            held["processTemplate"] = {"templateName": project.process.value, "templateTypeId": project.processId}
            found["capabilities"] = held
        return found

    def team_out(self, call: Call, team: wire.StoredTeam, project: wire.StoredProject) -> wire.Json:
        """A `WebApiTeam`, with the keys Teams' example carries."""
        return {
            "id": team.id,
            "name": team.name,
            "url": f"https://dev.azure.com/{call.org}/_apis/projects/{project.id}/teams/{team.id}",
            "description": team.description,
            "identityUrl": f"https://vssps.dev.azure.com/{call.org}/_apis/Identities/{team.id}",
            "projectName": project.name,
            "projectId": project.id,
        }

    def relations(self, item: wire.StoredWorkItem) -> list[tuple[wire.StoredRelation, wire.StoredWorkItem | None]]:
        return self._world.relations(item)

    def fields_out(self, call: Call, item: wire.StoredWorkItem, wanted: list[str] | None) -> wire.Json:
        held: dict[str, JsonValue] = dict(item.fields)
        held["System.CommentCount"] = len(self._world.comments(item.id))
        parent = next((r.target for r, _ in self.relations(item) if r.rel == PARENT_OF), None)
        if parent is not None:
            held["System.Parent"] = parent
        out: wire.Json = {}
        if wanted is not None:
            for name in wanted:
                info = search.field_info(name)
                if info.reference == "System.Id":
                    out["System.Id"] = item.id
                elif info.reference == "System.Rev":
                    out["System.Rev"] = item.rev
                elif info.reference in held:
                    out[info.reference] = self.value_out(call, info.reference, held[info.reference])
            return out
        for name, value in held.items():
            out[name] = self.value_out(call, name, value)
        return out

    def value_out(self, call: Call, name: str, value: JsonValue) -> JsonValue:
        if name in IDENTITY_FIELDS and isinstance(value, str):
            return wire.identity_ref(call.org, self._user(value))
        return value

    def item_out(
        self, call: Call, item: wire.StoredWorkItem, *, wanted: list[str] | None, expand: str, batch: bool = False
    ) -> wire.Json:
        """A `WorkItem` with the keys the recorded one carries (`tests/data/azure_devops/observed/workitem_shape.http`); in a batch, as
        the recorded batch carries them: no `_links`, and a `url` without the project
        (`tests/data/azure_devops/observed/batch_shape.http`)."""
        fields = self.fields_out(call, item, wanted)
        found: wire.Json = {"id": item.id, "rev": item.rev, "fields": fields}
        found["multilineFieldsFormat"] = {"System.Description": "html"} if "System.Description" in fields else {}
        if expand in ("relations", "all"):
            relations = self.relations(item)
            if relations:
                found["relations"] = [
                    {
                        "rel": r.rel,
                        "url": f"https://dev.azure.com/{call.org}/_apis/wit/workItems/{r.target}",
                        "attributes": {"isLocked": False, **r.attributes},
                    }
                    for r, _ in relations
                ]
        base = f"https://dev.azure.com/{call.org}/{item.project}/_apis/wit/workItems/{item.id}"
        if batch:
            found["url"] = f"https://dev.azure.com/{call.org}/_apis/wit/workItems/{item.id}"
            return found
        kind = state.text_field(item.fields, state.WORK_ITEM_TYPE) or ""
        found["_links"] = {
            "self": {"href": base},
            "workItemUpdates": {"href": f"{base}/updates"},
            "workItemRevisions": {"href": f"{base}/revisions"},
            "workItemComments": {"href": f"{base}/comments"},
            "html": {"href": f"https://dev.azure.com/{call.org}/{item.project}/_workitems/edit/{item.id}"},
            "workItemType": {
                "href": f"https://dev.azure.com/{call.org}/{item.project}/_apis/wit/workItemTypes/{quote(kind)}"
            },
            "fields": {"href": f"https://dev.azure.com/{call.org}/{item.project}/_apis/wit/fields"},
        }
        found["url"] = base
        return found

    def comment_out(self, call: Call, comment: wire.StoredComment, project: str) -> wire.Json:
        """A `Comment`, with the keys Comments - Get Comments' example carries, its id under `id` as the `Comment`
        definition names it (the example's `commentId` is not in the definition)."""
        return {
            "workItemId": comment.workItemId,
            "id": comment.id,
            "version": comment.version,
            "text": comment.text,
            "createdBy": wire.identity_ref(call.org, self._user(comment.createdBy)),
            "createdDate": wire.ado_time(comment.createdDate),
            "modifiedBy": wire.identity_ref(call.org, self._user(comment.modifiedBy)),
            "modifiedDate": wire.ado_time(comment.modifiedDate),
            "isDeleted": False,
            "url": f"https://dev.azure.com/{call.org}/{project}/_apis/wit/workItems/{comment.workItemId}/comments/{comment.id}",
        }

    def type_out(self, call: Call, project: wire.StoredProject, kind: wire.StoredType) -> wire.Json:
        """A `WorkItemType`, with the keys Work Item Types - List's example carries that this fake holds: its
        transitions as the example gives them for the Agile types, else every state to every state, as the default
        workflows allow (https://learn.microsoft.com/en-us/azure/devops/boards/work-items/guidance/choose-process)."""
        names = [s.name for s in kind.states]
        transitions = kind.transitions or {"": [names[0]], **{n: names for n in names}}
        found: wire.Json = {"name": kind.name, "referenceName": kind.referenceName}
        if kind.color is not None:
            found["color"] = kind.color
        found["isDisabled"] = False
        found["transitions"] = {
            source: [
                {"to": target, "actions": None}
                for target in ([source] if source else []) + [t for t in targets if t != source]
            ]
            for source, targets in transitions.items()
        }
        found["states"] = [wire.state_out(s) for s in kind.states]
        found["fields"] = [self.type_field_out(call, kind, f) for f in self.type_fields(kind)]
        found["url"] = f"https://dev.azure.com/{call.org}/{project.id}/_apis/wit/workItemTypes/{quote(kind.name)}"
        return found

    def type_fields(self, kind: wire.StoredType) -> list[search.FieldInfo]:
        """The fields this fake holds for `kind`: the system fields every type has, Priority, its sizing field and,
        for a Task, Remaining Work (https://learn.microsoft.com/en-us/azure/devops/boards/queries/query-numeric)."""
        wanted = {f.reference for f in search.FIELDS if f.reference.startswith("System.")}
        wanted |= {seed.PRIORITY, seed.STATE_CHANGE_DATE, seed.TARGET_DATE}
        if kind.estimate is not None:
            wanted.add(kind.estimate)
        if kind.name == "Task":
            wanted.add(seed.REMAINING_WORK)
        return [f for f in search.FIELDS if f.reference in wanted]

    def type_field_out(self, call: Call, kind: wire.StoredType, info: search.FieldInfo) -> wire.Json:
        """A `WorkItemTypeFieldWithReferences` as the type fields example lists one; Title is the one field every
        type requires ("Title is the only universally required field", the Agile workflow page)."""
        del kind
        return {
            "alwaysRequired": info.reference == "System.Title",
            "defaultValue": None,
            "referenceName": info.reference,
            "name": info.name,
            "url": f"https://dev.azure.com/{call.org}/_apis/wit/fields/{info.reference}",
        }

    # ------------------------------------------------------------------ Core

    def connection_data(self, call: Call) -> Answer:
        """Who calls, as `_apis/connectionData` answers it (`tests/data/azure_devops/observed/connection_data.http`, the keys of its
        `authenticatedUser`, for this world's user)."""
        user = self._user(call.user)
        org = self._world.organization()
        identity: wire.Json = {
            "id": user.id,
            "descriptor": f"Microsoft.IdentityModel.Claims.ClaimsIdentity;{user.tenant}\\{user.mail}",
            "providerDisplayName": user.displayName,
            "isActive": user.active,
            "properties": {"Account": {"$type": "System.String", "$value": user.mail}},
            "resourceVersion": 2,
        }
        return 200, {
            "authenticatedUser": identity,
            "authorizedUser": identity,
            "instanceId": org.instanceId,
            "deploymentType": "hosted",
        }

    def projects_list(self, call: Call) -> Answer:
        """https://learn.microsoft.com/en-us/rest/api/azure/devops/core/projects/list — `continuationToken` is
        "Pointer that shows how many projects already been fetched": that many are passed over, as `$skip` passes
        over its count."""
        found = [wire.project_ref(call.org, p) for p in self._projects_made()]
        fetched = _count(call.request, "continuationToken") or 0
        return 200, _listed(_paged(call.request, list(found[fetched:])))

    def processes_list(self, call: Call) -> Answer:
        """https://learn.microsoft.com/en-us/rest/api/azure/devops/core/processes/list — each process the
        organization holds: `id`, `name`, `url`, `type` (`system`: the default processes) and `isDefault`."""
        org = self._world.organization()
        return 200, _listed([self.process_out(call, p, pid, org) for p, pid in org.processes.items()])

    def process_get(self, call: Call) -> Answer:
        org = self._world.organization()
        wanted = call.params["processId"].lower()
        found = next(((p, pid) for p, pid in org.processes.items() if pid.lower() == wanted), None)
        if found is None:
            raise NotServed(f"a process {wanted!r} the organization has not got: its answer is not recorded")
        return 200, self.process_out(call, found[0], found[1], org)

    def process_out(self, call: Call, process: wire.Process, pid: str, org: wire.StoredOrganization) -> wire.Json:
        url = f"https://dev.azure.com/{call.org}/_apis/process/processes/{pid}"
        return {
            "id": pid,
            "name": process.value,
            "url": url,
            "type": "system",
            "isDefault": process is org.defaultProcess,
            "_links": {"self": {"href": url}},
        }

    def _projects_made(self) -> list[wire.StoredProject]:
        return sorted(self._world.projects(), key=lambda p: (p.lastUpdateTime, p.name.lower()))

    def project_get(self, call: Call) -> Answer:
        assert call.project is not None
        self._world.saw(state.project_ref(call.project.id), Operation.READ)
        return 200, self.project_out(call, call.project, capabilities=_flag(call.request, "includeCapabilities"))

    def project_create(self, call: Call) -> Answer:
        """https://learn.microsoft.com/en-us/rest/api/azure/devops/core/projects/create — 202 and the operation's
        reference; the project is made at once, so the operation reads `succeeded` from its first read."""
        body = wire.read_body(wire.ProjectIn, call.raw)
        if not body.name:
            raise NotServed("a project created without a name: what Azure DevOps answers is not documented")
        if self._world.find_project(body.name) is not None:
            raise NotServed("a project created with a name the organization holds: its answer is not documented")
        capabilities = body.capabilities or {}
        template = capabilities["processTemplate"] if "processTemplate" in capabilities else {}
        type_id = template["templateTypeId"] if "templateTypeId" in template else None
        processes = self._world.organization().processes
        process = next((p for p, pid in processes.items() if pid.lower() == (type_id or "").lower()), None)
        if process is None:
            raise NotServed(f"a project of process template {type_id!r}, which the organization has not got")
        if body.visibility not in (None, "private"):
            raise NotServed(f"visibility={body.visibility!r}: this fake makes private projects only")
        now = self._now()
        project = seed.new_project(
            call.org,
            processes,
            name=body.name,
            description=body.description or "",
            process=process,
            types=[],
            iterations=[],
            starts_at=now,
            at=now,
        )
        project = project.model_copy(update={"capabilities": capabilities})
        self._world.write_project(project, actor=Actor.AGENT)
        self._world.write_team(
            wire.StoredTeam(id=project.defaultTeam, name=f"{project.name} Team", project=project.id,
                            description="The default project team."),
            actor=Actor.AGENT,
        )  # fmt: skip
        operation = wire.StoredOperation(
            id=seed.node_guid(project.id, "operation"), project=project.id, status=wire.OperationStatus.QUEUED
        )
        self._world.write_operation(operation, actor=Actor.AGENT)
        return 202, {
            "id": operation.id,
            "status": operation.status.value,
            "url": f"https://dev.azure.com/{call.org}/_apis/operations/{operation.id}",
        }

    def operation_get(self, call: Call) -> Answer:
        found = self._world.operation(call.params["operationId"].lower())
        if found is None:
            raise NotServed("an operation the organization never started: its answer is not recorded")
        url = f"https://dev.azure.com/{call.org}/_apis/operations/{found.id}"
        return 200, {
            "id": found.id,
            "status": wire.OperationStatus.SUCCEEDED.value,
            "url": url,
            "_links": {"self": {"href": url}},
        }

    def teams_list(self, call: Call) -> Answer:
        assert call.project is not None
        teams = [self.team_out(call, t, call.project) for t in self._world.teams(call.project.id)]
        return 200, _listed(_paged(call.request, list(teams)))

    def team_members(self, call: Call) -> Answer:
        assert call.project is not None
        team = self._world.find_team(call.project, call.params["teamId"])
        if team is None:
            raise NotServed(f"a team {call.params['teamId']!r} the project has not got: its answer is not recorded")
        members: list[JsonValue] = []
        for member in team.members:
            user = self._user(member)
            ref = wire.identity_ref(call.org, user)
            members.append(
                {
                    "isTeamAdmin": member in team.admins,
                    "identity": {k: ref[k] for k in ("id", "displayName", "uniqueName", "url", "imageUrl")},
                }
            )
        return 200, _listed(_paged(call.request, members))

    # ------------------------------------------------------------------ work item types

    def _kind(self, call: Call) -> wire.StoredType:
        assert call.project is not None
        kind = call.project.work_item_type(call.params["type"])
        if kind is None:
            raise NotServed(
                f"a work item type {call.params['type']!r} the project has not got: its answer is not recorded"
            )
        return kind

    def type_categories(self, call: Call) -> Answer:
        """https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-item-type-categories/list — each category
        holding a type the project has, its `defaultWorkItemType` the first of them; the type `url` names the type
        by its reference name, as recorded (`tests/data/azure_devops/observed/type_categories.http`)."""
        assert call.project is not None
        project = call.project
        base = f"https://dev.azure.com/{call.org}/{project.id}/_apis/wit"
        found: list[JsonValue] = []
        for name, reference, members in CATEGORIES[project.process]:
            held = [k for m in members if (k := project.work_item_type(m)) is not None]
            if not held:
                continue
            refs: list[JsonValue] = [{"name": k.name, "url": f"{base}/workItemTypes/{k.referenceName}"} for k in held]
            found.append(
                {
                    "name": name,
                    "referenceName": reference,
                    "defaultWorkItemType": refs[0],
                    "workItemTypes": refs,
                    "url": f"{base}/workItemTypeCategories/{reference}",
                }
            )
        return 200, _listed(found)

    def types_list(self, call: Call) -> Answer:
        assert call.project is not None
        project = call.project
        return 200, _listed([self.type_out(call, project, k) for k in project.types])

    def type_get(self, call: Call) -> Answer:
        assert call.project is not None
        return 200, self.type_out(call, call.project, self._kind(call))

    def type_states(self, call: Call) -> Answer:
        return 200, _listed([wire.state_out(s) for s in self._kind(call).states])

    def type_fields_list(self, call: Call) -> Answer:
        kind = self._kind(call)
        return 200, _listed([self.type_field_out(call, kind, f) for f in self.type_fields(kind)])

    # ------------------------------------------------------------------ work items

    def _item(self, call: Call, reference: str) -> wire.StoredWorkItem:
        if not reference.isdigit():
            raise wire.Unrouted(call.request.url.path)
        item = self._world.item(int(reference))
        if item is None:
            raise wire.no_work_item(reference)
        if call.project is not None and item.project != call.project.id:
            raise NotServed("a work item read through another project's path: its answer is not recorded")
        return item

    def _expand(self, call: Call) -> str:
        text: str = (_param(call.request, "$expand") or "none").lower()
        if text not in ("none", "relations", "fields", "links", "all"):
            raise NotServed(f"$expand={text}: the description names none, relations, fields, links and all")
        return text

    def item_get(self, call: Call) -> Answer:
        """https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/get-work-item"""
        item = self._item(call, call.params["id"])
        wanted = _param(call.request, "fields")
        expand = self._expand(call)
        if wanted is not None and "$expand" in call.request.query_params:
            raise wire.expand_with_fields()
        self._world.saw(state.item_ref(item.id), Operation.READ)
        names = [n.strip() for n in wanted.split(",") if n.strip()] if wanted is not None else None
        return 200, self.item_out(call, item, wanted=names, expand=expand)

    def items_batch(self, call: Call) -> Answer:
        """https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/get-work-items-batch — at most
        200 ids; an id the organization does not hold is the recorded 404 under `errorPolicy` fail (the default), and
        under omit is left out of the answer, as recorded (`tests/data/azure_devops/observed/batch_omit.http`)."""
        body = wire.read_body(wire.BatchIn, call.raw)
        policy: str = (body.errorPolicy or "fail").lower()
        if policy not in ("fail", "omit"):
            raise NotServed(f"errorPolicy={body.errorPolicy!r}: the description names fail and omit")
        if not body.ids:
            raise NotServed("a batch read with no ids: what Azure DevOps answers is not documented")
        if len(body.ids) > 200:
            raise NotServed("a batch read of more than 200 ids, the documented maximum: its answer is not documented")
        expand: str = (body.expand or "none").lower()
        if body.fields is not None and body.expand is not None:
            raise NotServed("a batch read with both fields and $expand: its answer is not recorded")
        if expand not in ("none", "relations", "fields", "links", "all"):
            raise NotServed(f"$expand={expand}: the description names none, relations, fields, links and all")
        found: list[JsonValue] = []
        for reference in body.ids:
            item = self._world.item(reference)
            if item is None or (call.project is not None and item.project != call.project.id):
                if policy == "omit":
                    continue
                raise wire.no_work_item(reference)
            found.append(self.item_out(call, item, wanted=body.fields, expand=expand, batch=True))
        self._world.saw(state.organization_ref(), Operation.SEARCH)
        return 200, _listed(found)

    def item_create(self, call: Call) -> Answer:
        """https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/create — a JSON Patch of `add`
        operations; Azure DevOps fills the id, the revision, the dates, who created it, the project, area and
        iteration (the project's root) and Priority 2 (the create example's answer)."""
        assert call.project is not None
        project = call.project
        type_name = call.params["type"]
        kind = project.work_item_type(type_name)
        if kind is None:
            raise NotServed(
                f"a work item of type {type_name!r}, which the project has not got: its answer is not recorded"
            )
        operations = wire.read_patch(call.raw)
        expand = self._expand(call)
        now = self._now()
        stamp = wire.ado_time(now)
        item = wire.StoredWorkItem(
            id=self._world.next_id(),
            rev=1,
            project=project.id,
            fields={
                seed.AREA_PATH: project.name,
                seed.TEAM_PROJECT: project.name,
                seed.ITERATION_PATH: project.name,
                state.WORK_ITEM_TYPE: kind.name,
                state.STATE: kind.states[0].name,
                seed.CREATED_DATE: stamp,
                seed.CREATED_BY: call.user,
                seed.CHANGED_DATE: stamp,
                seed.CHANGED_BY: call.user,
                seed.STATE_CHANGE_DATE: stamp,
                seed.PRIORITY: 2,
            },
        )
        item, holders, histories = self._patched(call.org, project, kind, item, operations, creating=True)
        if not state.text_field(item.fields, state.TITLE):
            raise NotServed(
                "a work item created without System.Title: the rule error Azure DevOps answers is not recorded"
            )
        for holder in holders:
            self._world.write_item(holder, actor=Actor.AGENT, create=False)
        self._world.write_item(item, actor=Actor.AGENT, create=True)
        for text in histories:
            self.add_comment(item, text, by=call.user, actor=Actor.AGENT)
        return 200, self.item_out(call, _with_history(item, histories), wanted=None, expand=expand)

    def item_update(self, call: Call) -> Answer:
        """https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/update — a JSON Patch; each
        save is one revision."""
        item = self._item(call, call.params["id"])
        expand = self._expand(call)
        changed = self.apply_patch(item, wire.read_patch(call.raw), org=call.org, by=call.user, actor=Actor.AGENT)
        return 200, self.item_out(call, changed, wanted=None, expand=expand)

    def apply_patch(
        self,
        item: wire.StoredWorkItem,
        operations: list[wire.PatchOperation],
        *,
        org: str,
        by: str | None,
        actor: Actor,
    ) -> wire.StoredWorkItem:
        """A JSON Patch saved as one revision by user `by`: the agent's call, or a person's move through the same
        code; None for the scenario's own change, which leaves `System.ChangedBy` as it was."""
        project = self._world.project(item.project)
        assert project is not None
        kind = project.work_item_type(state.text_field(item.fields, state.WORK_ITEM_TYPE) or "")
        assert kind is not None
        changed, holders, histories = self._patched(org, project, kind, item, operations, creating=False)
        for holder in holders:
            self._world.write_item(holder, actor=actor, create=False)
        stamp = wire.ado_time(self._now())
        fields = dict(changed.fields) | {seed.CHANGED_DATE: stamp}
        if by is not None:
            fields[seed.CHANGED_BY] = by
        if state.text_field(changed.fields, state.STATE) != state.text_field(item.fields, state.STATE):
            fields[seed.STATE_CHANGE_DATE] = stamp
        changed = changed.model_copy(update={"fields": fields, "rev": item.rev + 1})
        self._world.write_item(changed, actor=actor, create=False)
        author = by or state.text_field(changed.fields, seed.CHANGED_BY)
        for text in histories:
            if author is None:
                raise ValueError(f"work item {changed.id} names no one who changed it to write its History as")
            self.add_comment(changed, text, by=author, actor=actor)
        return _with_history(changed, histories)

    def _patched(
        self,
        org: str,
        project: wire.StoredProject,
        kind: wire.StoredType,
        item: wire.StoredWorkItem,
        operations: list[wire.PatchOperation],
        *,
        creating: bool,
    ) -> tuple[wire.StoredWorkItem, list[wire.StoredWorkItem], list[str]]:
        """The item as the patch leaves it, each other item whose link to it the patch removed, and each text written
        to System.History, which becomes a comment; nothing is written, so a patch refused part way writes nothing."""
        fields: dict[str, JsonValue] = dict(item.fields)
        fields.pop(HISTORY, None)
        histories: list[str] = []
        relations = list(item.relations)
        holders: list[wire.StoredWorkItem] = []
        before = None if creating else state.text_field(item.fields, state.STATE)
        held = {f.reference for f in self.type_fields(kind)}
        for operation in operations:
            op: str = operation.op.lower()
            path = operation.path
            if op == "test":
                if path.lower() == "/rev" and operation.value == item.rev:
                    continue
                raise NotServed(
                    f"a JSON Patch test of {path} that fails, or of a path other than /rev: its answer is not recorded"
                )
            if path.lower().startswith("/fields/"):
                reference = search.field_info(path[len("/fields/") :]).reference
                if reference in READ_ONLY:
                    raise NotServed(
                        f"a patch of {reference}, a field Azure DevOps fills itself: its answer is not documented"
                    )
                if reference not in held:
                    raise NotServed(f"{reference} on a {kind.name}: this fake holds no such field for the type")
                if reference == HISTORY:
                    if op not in ("add", "replace") or not isinstance(operation.value, str) or not operation.value:
                        raise NotServed(f"the JSON Patch operation {op!r} on System.History with {operation.value!r}")
                    histories.append(operation.value)
                    continue
                if op == "remove":
                    if reference in (state.TITLE, state.STATE):
                        raise NotServed(f"removing {reference}: the rule error Azure DevOps answers is not recorded")
                    fields.pop(reference, None)
                elif op in ("add", "replace"):
                    value = self._field_value(project, reference, operation.value)
                    if value is None or value == "":
                        if reference in (state.TITLE, state.STATE):
                            raise NotServed(
                                f"{reference} left empty: the rule error Azure DevOps answers is not recorded"
                            )
                        fields.pop(reference, None)
                    else:
                        fields[reference] = value
                else:
                    raise NotServed(f"the JSON Patch operation {op!r} on {reference}")
            elif path == "/relations/-" and op == "add":
                relations.append(self._relation(org, item, operation.value))
            elif path.startswith("/relations/") and op == "remove":
                holders += self._unlink(item, relations, path[len("/relations/") :])
            else:
                raise NotServed(f"the JSON Patch operation {op!r} on {path}")
        named = state.text_field(fields, state.STATE) or ""
        after = kind.state(named)
        if after is None:
            raise NotServed(f"{kind.name} has no state {named!r}: the rule error Azure DevOps answers is not recorded")
        if not kind.may_move(before, after.name):
            raise NotServed(
                f"moving a {kind.name} from {before or 'nothing'} to {after.name}: its workflow has no such transition"
            )
        fields[state.STATE] = after.name
        return item.model_copy(update={"fields": fields, "relations": relations}), holders, histories

    def _unlink(
        self, item: wire.StoredWorkItem, relations: list[wire.StoredRelation], index: str
    ) -> list[wire.StoredWorkItem]:
        """Remove the relation at `index` of the item's relations as read: its own, from `relations`; or another
        item's link to it, answered as that item without it, to be written once the whole patch holds."""
        every = self.relations(item.model_copy(update={"relations": relations}))
        if not index.isdigit() or int(index) >= len(every):
            raise NotServed(f"removing /relations/{index}, which names no relation: its answer is not recorded")
        gone, holder = every[int(index)]
        if holder is None:
            relations.remove(gone)
            return []
        kept = [r for r in holder.relations if not (r.target == item.id and LINKS[r.rel] == gone.rel)]
        return [holder.model_copy(update={"relations": kept})]

    def _field_value(self, project: wire.StoredProject, reference: str, value: JsonValue) -> JsonValue:
        """A value as the field holds it: an identity by its user, a path that must name the project or one of its
        iterations, a number for a number; text is kept as sent."""
        info = search.field_info(reference)
        if info.type is search.FieldType.IDENTITY:
            return None if value in (None, "") else self._identity(str(value))
        if reference == seed.AREA_PATH:
            if value != project.name:
                raise NotServed(f"System.AreaPath {value!r}: this fake holds the project's root area only")
            return value
        if reference == seed.ITERATION_PATH:
            if value not in [project.name, *(project.iteration_path(i) for i in project.iterations)]:
                raise NotServed(f"System.IterationPath {value!r}, which names no iteration of {project.name}")
            return value
        if info.type in (search.FieldType.INTEGER, search.FieldType.DOUBLE):
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise NotServed(
                    f"{reference} set to {value!r}: what Azure DevOps answers a value that is no number is not documented"
                )
            if reference == seed.PRIORITY and value not in (1, 2, 3, 4):
                raise NotServed(f"Priority {value!r}: the documented values are 1 to 4")
            return value
        if not isinstance(value, str):
            raise NotServed(f"{reference} set to {value!r}: this fake keeps text for this field")
        return value

    def _identity(self, text: str) -> str:
        """The user a value names: their id, mail, `Name <mail>` or display name."""
        wanted = text.strip()
        mail = wanted[wanted.find("<") + 1 : wanted.rfind(">")] if wanted.endswith(">") and "<" in wanted else wanted
        for user in self._world.users():
            if wanted == user.id or mail.lower() == user.mail.lower() or wanted == user.displayName:
                return user.id
        raise NotServed(
            f"an identity {text!r} the organization has not got: the rule error Azure DevOps answers is not recorded"
        )

    def _relation(self, org: str, item: wire.StoredWorkItem, value: JsonValue) -> wire.StoredRelation:
        if not isinstance(value, dict) or "rel" not in value or "url" not in value:
            raise NotServed("a relation without `rel` and `url`")
        rel, url = value["rel"], value["url"]
        if not isinstance(rel, str) or not isinstance(url, str):
            raise NotServed("a relation whose `rel` and `url` are not text")
        named = next((k for k in LINKS if k.lower() == rel.lower()), None)
        if named is None:
            raise NotServed(f"the relation type {rel!r}: this fake links work items only, by {', '.join(LINKS)}")
        pattern = rf"^https://dev\.azure\.com/{re.escape(org)}/(?:[^/]+/)?_apis/wit/workItems/(\d+)$"
        found = re.match(pattern, url, re.IGNORECASE)
        if found is None:
            raise NotServed(f"a relation to {url!r}, which is no work item of this organization")
        target = int(found.group(1))
        if self._world.item(target) is None or target == item.id:
            raise NotServed(
                f"a relation to work item {target}, which is not another live work item: its answer is not recorded"
            )
        attributes = value["attributes"] if "attributes" in value else {}
        if not isinstance(attributes, dict) or set(attributes) - LINK_ATTRIBUTES:
            raise NotServed("relation attributes other than `comment`")
        return wire.StoredRelation(rel=named, target=target, attributes=dict(attributes))

    def item_delete(self, call: Call) -> Answer:
        """https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/delete — to the recycle bin,
        answered 204 as the example answers."""
        if _flag(call.request, "destroy"):
            raise NotServed("destroy=true: this fake keeps the recycle bin's work items, and serves no way to destroy")
        item = self._item(call, call.params["id"])
        self._world.delete_item(item, actor=Actor.AGENT)
        return 204, None

    # ------------------------------------------------------------------ WIQL

    def wiql(self, call: Call) -> Answer:
        """https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/wiql/query-by-wiql"""
        body = wire.read_body(wire.WiqlIn, call.raw)
        if not body.query:
            raise NotServed("a WIQL body with no query: what Azure DevOps answers is not documented")
        if len(body.query) > 32 * 1024:
            raise NotServed("a WIQL query over 32K characters, the documented limit: its answer is not recorded")
        query = wiql.parse(body.query)
        search.check(query.where)
        columns = [search.field_info(f) for f in query.fields]
        context = search.Context(
            project=call.project.name if call.project is not None else None,
            users={u.id: u for u in self._world.users()},
        )
        try:
            found = [i for i in self._world.every_item() if search.matches(query.where, i, context)]
            found = search.ordered(found, query)
        except search.Ambiguous as e:
            raise NotServed(f"a WIQL query whose answer here no page documents: {e}") from e
        top = _count(call.request, "$top")
        if top is not None:
            found = found[:top]
        self._world.saw(state.organization_ref(), Operation.SEARCH)
        field_url = f"https://dev.azure.com/{call.org}/_apis/wit/fields"
        return 200, {
            "queryType": "flat",
            "queryResultType": "workItem",
            "asOf": wire.ado_time(self._now()),
            "columns": [
                {"referenceName": c.reference, "name": c.name, "url": f"{field_url}/{c.reference}"} for c in columns
            ],
            "sortColumns": [
                {
                    "field": {
                        "referenceName": (info := search.field_info(s.field)).reference,
                        "name": info.name,
                        "url": f"{field_url}/{info.reference}",
                    },
                    "descending": s.descending,
                }
                for s in query.order
            ],
            "workItems": [
                {"id": i.id, "url": f"https://dev.azure.com/{call.org}/_apis/wit/workItems/{i.id}"} for i in found
            ],
        }

    # ------------------------------------------------------------------ comments

    def _commented(self, call: Call) -> wire.StoredWorkItem:
        reference = call.params["workItemId"]
        if not reference.isdigit():
            raise wire.Unrouted(call.request.url.path)
        item = self._world.item(int(reference))
        if item is None:
            raise wire.comments_no_work_item(reference)
        assert call.project is not None
        if item.project != call.project.id:
            raise NotServed("a work item's comments read through another project's path: its answer is not recorded")
        return item

    def comment_add(self, call: Call) -> Answer:
        """https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/comments/add-comment — answered 200, as the
        example answers."""
        item = self._commented(call)
        body = wire.read_body(wire.CommentIn, call.raw)
        if not body.text:
            raise NotServed("a comment with no text: what Azure DevOps answers is not documented")
        now = self._now()
        comment = wire.StoredComment(
            id=self._world.next_id(), workItemId=item.id, text=body.text, createdBy=call.user, createdDate=now,
            modifiedBy=call.user, modifiedDate=now,
        )  # fmt: skip
        self._world.write_comment(comment, actor=Actor.AGENT, create=True)
        return 200, self.comment_out(call, comment, item.project)

    def add_comment(self, item: wire.StoredWorkItem, text: str, *, by: str, actor: Actor) -> wire.StoredComment:
        """A comment written outside a call (a person's), through the same record as a call's."""
        now = self._now()
        comment = wire.StoredComment(
            id=self._world.next_id(), workItemId=item.id, text=text, createdBy=by, createdDate=now, modifiedBy=by,
            modifiedDate=now,
        )  # fmt: skip
        self._world.write_comment(comment, actor=actor, create=True)
        return comment

    def comments_list(self, call: Call) -> Answer:
        """https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/comments/get-comments — newest first, as the
        example lists them, or oldest first with `order=asc`; `$top` pages with a continuation token; `ids` keeps
        those comments only (https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/comments/get-comments-batch)."""
        item = self._commented(call)
        comments = list(reversed(self._world.comments(item.id)))
        order: str = (_param(call.request, "order") or "desc").lower()
        if order not in ("asc", "desc"):
            raise NotServed(f"order={order}: the description names asc and desc")
        if order == "asc":
            comments.reverse()
        ids = _param(call.request, "ids")
        if ids is not None:
            wanted = [int(x) for x in ids.split(",") if x.strip().isdigit()]
            unknown = [x for x in wanted if all(c.id != x for c in comments)]
            if unknown:
                raise NotServed(f"comment id {unknown[0]}, which the work item has not got: its answer is not recorded")
            comments = [c for c in comments if c.id in wanted]
        token = _param(call.request, "continuationToken")
        start = _start(token)
        top = _count(call.request, "$top")
        page = comments[start:] if top is None else comments[start : start + top]
        found: wire.Json = {
            "totalCount": len(comments),
            "count": len(page),
            "comments": [self.comment_out(call, c, item.project) for c in page],
        }
        if top is not None and start + top < len(comments):
            next_token = base64.urlsafe_b64encode(str(start + top).encode()).decode().rstrip("=")
            found["nextPage"] = (
                f"https://dev.azure.com/{call.org}/{item.project}/_apis/wit/workItems/{item.id}/comments"
                f"?continuationToken={next_token}&api-version=7.1-preview.4"
            )
            found["continuationToken"] = next_token
        self._world.saw(state.item_ref(item.id), Operation.READ)
        return 200, found

    # ------------------------------------------------------------------ iterations

    def _node(
        self, call: Call, project: wire.StoredProject, iteration: wire.StoredIteration | None, depth: int
    ) -> wire.Json:
        """A `WorkItemClassificationNode` with the keys the recorded iteration nodes carry
        (`tests/data/azure_devops/observed/iteration_nodes.http`): the root named for the project at `\\<project>\\Iteration`."""
        base = f"https://dev.azure.com/{call.org}/{project.id}/_apis/wit/classificationNodes/Iterations"
        if iteration is None:
            found: wire.Json = {
                "id": project.rootIterationId,
                "identifier": project.rootIteration,
                "name": project.name,
                "structureType": "iteration",
                "hasChildren": bool(project.iterations),
            }
            if depth > 0 and project.iterations:
                found["children"] = [self._node(call, project, i, depth - 1) for i in project.iterations]
            found["path"] = f"\\{project.name}\\Iteration"
            found["_links"] = {"self": {"href": base}}
            found["url"] = base
            return found
        found = {
            "id": iteration.nodeId,
            "identifier": iteration.identifier,
            "name": iteration.name,
            "structureType": "iteration",
            "hasChildren": False,
        }
        if iteration.startDate is not None and iteration.finishDate is not None:
            found["attributes"] = {
                "startDate": _midnight(iteration.startDate),
                "finishDate": _midnight(iteration.finishDate),
            }
        found["path"] = f"\\{project.name}\\Iteration\\{iteration.name}"
        found["url"] = f"{base}/{quote(iteration.name)}"
        return found

    def node_get(self, call: Call) -> Answer:
        """https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/classification-nodes/get"""
        assert call.project is not None
        group: str = call.params["structureGroup"].lower()
        if group != "iterations":
            raise NotServed(f"the {group} classification nodes: this fake holds iterations only")
        depth = _count(call.request, "$depth") or 0
        path = call.params["path"].strip("/") if "path" in call.params else ""
        if not path:
            return 200, self._node(call, call.project, None, depth)
        iteration = next((i for i in call.project.iterations if i.name.lower() == path.lower()), None)
        if iteration is None:
            raise NotServed(f"an iteration {path!r} the project has not got: its answer is not recorded")
        return 200, self._node(call, call.project, iteration, depth)

    def team_iterations(self, call: Call) -> Answer:
        """https://learn.microsoft.com/en-us/rest/api/azure/devops/work/iterations/list — the team's selected
        iterations; `$timeframe=current` keeps the one the world's clock is in."""
        assert call.project is not None and call.team is not None
        project, team = call.project, call.team
        frame: str | None = _param(call.request, "$timeframe")
        if frame is not None and frame.lower() != "current":
            raise NotServed(f"$timeframe={frame}: the description documents current only")
        now = self._now()
        found: list[JsonValue] = []
        for iteration in project.iterations:
            if iteration.identifier not in team.iterations:
                continue
            when: str | None = _frame(iteration, now)
            if frame is not None and when != "current":
                continue
            attributes: wire.Json = {"startDate": None, "finishDate": None}
            if iteration.startDate is not None and iteration.finishDate is not None:
                attributes = {
                    "startDate": _midnight(iteration.startDate),
                    "finishDate": _midnight(iteration.finishDate),
                }
            if when is not None:
                attributes["timeFrame"] = when
            found.append(
                {
                    "id": iteration.identifier,
                    "name": iteration.name,
                    "path": project.iteration_path(iteration),
                    "attributes": attributes,
                    "url": f"https://dev.azure.com/{call.org}/{project.id}/{team.id}/_apis/work/teamsettings/iterations/{iteration.identifier}",
                }
            )
        return 200, _listed(found)

    # ------------------------------------------------------------------ Graph and entitlements

    def graph_users(self, call: Call) -> Answer:
        return 200, _listed([wire.graph_user(call.org, u) for u in self._world.users()])

    def graph_user(self, call: Call) -> Answer:
        user = self._world.user_by_descriptor(call.params["userDescriptor"])
        if user is None:
            raise NotServed("a user descriptor the organization has not got: its answer is not recorded")
        return 200, wire.graph_user(call.org, user)

    def descriptor_get(self, call: Call) -> Answer:
        """https://learn.microsoft.com/en-us/rest/api/azure/devops/graph/descriptors/get — a storage key (here a
        user's id) resolved to its descriptor, with the `_links` the example carries (GetDescriptorById.json)."""
        user = self._world.user(call.params["storageKey"].lower())
        if user is None:
            raise NotServed("a storage key the organization has not got: its answer is not recorded")
        base = f"https://vssps.dev.azure.com/{call.org}/_apis/Graph"
        return 200, {
            "value": user.descriptor,
            "_links": {
                "self": {"href": f"{base}/Descriptors/{user.id}"},
                "storageKey": {"href": f"{base}/StorageKeys/{user.descriptor}"},
                "subject": {"href": f"{base}/Users/{user.descriptor}"},
            },
        }

    def entitlements(self, call: Call) -> Answer:
        """https://learn.microsoft.com/en-us/rest/api/azure/devops/memberentitlementmanagement/user-entitlements/search-user-entitlements
        — `$filter` clauses joined by `and`: `name eq '<text>'` keeps users whose display name or mail contains the
        text, `userType eq 'member'|'guest'`, `licenseId eq 'Account-<Stakeholder|Express|Advanced>'`,
        `licenseStatus eq 'Disabled'`. One page: a `continuationToken` this fake never gave is refused by name."""
        token = _param(call.request, "continuationToken")
        if token:
            raise NotServed("a continuationToken this fake never gave: it answers every user in one page")
        users = self._world.users()
        text = _param(call.request, "$filter")
        if text is not None and text.strip():
            users = _filtered(users, text)
        return 200, {"items": [wire.user_entitlement(call.org, u) for u in users], "totalCount": len(users)}

    def entitlement(self, call: Call) -> Answer:
        user = self._world.user(call.params["userId"].lower())
        if user is None:
            raise NotServed("a user id the organization has not got: its answer is not recorded")
        return 200, wire.user_entitlement(call.org, user)


_FILTER = re.compile(r"^\s*(name|userType|licenseId|licenseStatus)\s+eq\s+'((?:[^']|'')*)'\s*$", re.IGNORECASE)
_LICENSES = {"account-stakeholder": wire.AccessLevel.STAKEHOLDER, "account-express": wire.AccessLevel.EXPRESS,
             "account-advanced": wire.AccessLevel.ADVANCED}  # fmt: skip


def _filtered(users: list[wire.StoredUser], text: str) -> list[wire.StoredUser]:
    """Users the `$filter` keeps; an `or`, a parenthesis or a clause outside the four documented is refused."""
    clauses = re.split(r"\s+and\s+", text.strip(), flags=re.IGNORECASE)
    for clause in clauses:
        found = _FILTER.match(clause)
        if found is None:
            raise NotServed(
                f"the $filter clause {clause!r}: this fake reads `<name|userType|licenseId|licenseStatus> eq '<value>'` joined by and"
            )
        field: str = found.group(1).lower()
        value = found.group(2).replace("''", "'")
        if field == "name":
            exact = [u for u in users if value in u.displayName or value in u.mail]
            folded = [
                u
                for u in users
                if value.casefold() in u.displayName.casefold() or value.casefold() in u.mail.casefold()
            ]
            if exact != folded:
                raise NotServed(f"name eq {value!r}: whether the match minds letter case is not documented")
            users = exact
        elif field == "usertype":
            if value.lower() not in ("member", "guest"):
                raise NotServed(f"userType eq {value!r}: the description names member and guest")
            users = [u for u in users if u.guest is (value.lower() == "guest")]
        elif field == "licenseid":
            if value.lower() not in _LICENSES:
                raise NotServed(f"licenseId eq {value!r}: this fake holds Account-Stakeholder, -Express and -Advanced")
            users = [u for u in users if u.license is _LICENSES[value.lower()]]
        else:
            if value.lower() != "disabled":
                raise NotServed(f"licenseStatus eq {value!r}: the description says only Disabled is supported")
            users = [u for u in users if not u.active]
    return users


CATEGORIES: dict[wire.Process, list[tuple[str, str, list[str]]]] = {
    wire.Process.AGILE: [("Bug Category", "Microsoft.BugCategory", ["Bug"]),
                         ("Epic Category", "Microsoft.EpicCategory", ["Epic"]),
                         ("Feature Category", "Microsoft.FeatureCategory", ["Feature"]),
                         ("Requirement Category", "Microsoft.RequirementCategory", ["User Story"]),
                         ("Task Category", "Microsoft.TaskCategory", ["Task"])],
    wire.Process.SCRUM: [("Bug Category", "Microsoft.BugCategory", ["Bug"]),
                         ("Epic Category", "Microsoft.EpicCategory", ["Epic"]),
                         ("Feature Category", "Microsoft.FeatureCategory", ["Feature"]),
                         ("Requirement Category", "Microsoft.RequirementCategory", ["Product Backlog Item"]),
                         ("Task Category", "Microsoft.TaskCategory", ["Task"])],
    wire.Process.BASIC: [("Bug Category", "Microsoft.BugCategory", ["Issue"]),
                         ("Epic Category", "Microsoft.EpicCategory", ["Epic"]),
                         ("Requirement Category", "Microsoft.RequirementCategory", ["Issue"]),
                         ("Task Category", "Microsoft.TaskCategory", ["Task"])],
}  # fmt: skip
"""The categories a process's types sit in, in the order the recorded and documented lists give them: Basic's as
recorded (`tests/data/azure_devops/observed/type_categories.http`); Scrum's Bug, Feature, Requirement (Product
Backlog Item) and Task as the List example gives them (GET__wit_workItemTypeCategories.json); Agile's with User Story
as its requirement level (https://learn.microsoft.com/en-us/azure/devops/boards/work-items/guidance/choose-process).
A category none of whose types the project holds is left out; the test, code review and feedback categories hold
types this fake has not got. Agile's Issue sits in none of these, and is in no category here."""


def _with_history(item: wire.StoredWorkItem, histories: list[str]) -> wire.StoredWorkItem:
    """The revision as its answer shows it: System.History holding what the patch wrote to it, as the Update
    example's answer does; it is not kept on the item, whose comments hold it."""
    if not histories:
        return item
    return item.model_copy(update={"fields": item.fields | {HISTORY: histories[-1]}})


def _start(token: str | None) -> int:
    if token is None:
        return 0
    try:
        text = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode()
    except (binascii.Error, UnicodeDecodeError) as error:
        raise NotServed("a continuation token this fake never gave: its answer is not recorded") from error
    if not text.isdigit():
        raise NotServed("a continuation token this fake never gave: its answer is not recorded")
    return int(text)


def _midnight(at: datetime) -> str:
    """An iteration date: "Date-only, correct unadjusted at midnight in UTC" (`TeamIterationAttributes`)."""
    day = at.astimezone(UTC).date()
    return datetime.combine(day, time(0), tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _frame(iteration: wire.StoredIteration, now: datetime) -> str | None:
    """past, current or future (`TeamIterationAttributes.timeFrame`), by the iteration's dates; None without them."""
    if iteration.startDate is None or iteration.finishDate is None:
        return None
    if now < iteration.startDate:
        return "future"
    if now > iteration.finishDate:
        return "past"
    return "current"


def _served(api: AdoApi) -> list[Served]:
    """Every operation served, by its description's host and template, with the shapes it answers and the query
    parameters its description documents: those acted on and those refused by name."""
    s = Served
    f = frozenset
    org = f"{CORE}/{{organization}}"
    project = f"{org}/{{project}}"
    item = f"{project}/_apis/wit/workitems/{{id}}"
    batch = f"{project}/_apis/wit/workitemsbatch"
    query = f"{project}/{{team}}/_apis/wit/wiql"
    types = f"{project}/_apis/wit/workitemtypes"
    comments = f"{project}/_apis/wit/workItems/{{workItemId}}/comments"
    no_project = lambda key: key.replace("/{project}", "", 1)  # noqa: E731
    return [
        s("GET", f"{org}/_apis/connectionData", api.connection_data),
        s("GET", f"{org}/_apis/projects", api.projects_list, reads=f({"$top", "$skip", "continuationToken"}),
          refuses=f({"stateFilter", "getDefaultTeamImageUrl"})),
        s("GET", f"{org}/_apis/process/processes", api.processes_list),
        s("GET", f"{org}/_apis/process/processes/{{processId}}", api.process_get),
        s("GET", f"{project}/_apis/wit/workitemtypecategories", api.type_categories),
        s("POST", f"{org}/_apis/projects", api.project_create),
        s("GET", f"{org}/_apis/projects/{{projectId}}", api.project_get, reads=f({"includeCapabilities"}),
          refuses=f({"includeHistory"})),
        s("GET", f"{org}/_apis/operations/{{operationId}}", api.operation_get, refuses=f({"pluginId"})),
        s("GET", f"{org}/_apis/projects/{{projectId}}/teams", api.teams_list, reads=f({"$top", "$skip"}),
          refuses=f({"$mine", "$expandIdentity"})),
        s("GET", f"{org}/_apis/projects/{{projectId}}/teams/{{teamId}}/members", api.team_members,
          reads=f({"$top", "$skip"})),
        s("GET", types, api.types_list),
        s("GET", f"{types}/{{type}}", api.type_get),
        s("GET", f"{types}/{{type}}/states", api.type_states),
        s("GET", f"{types}/{{type}}/fields", api.type_fields_list, refuses=f({"$expand"})),
        s("POST", f"{project}/_apis/wit/workitems/${{type}}", api.item_create, reads=f({"$expand", "suppressNotifications"}),
          refuses=f({"validateOnly", "bypassRules"})),
        s("GET", item, api.item_get, shapes=(no_project(item),), reads=f({"fields", "$expand"}), refuses=f({"asOf"})),
        s("PATCH", item, api.item_update, shapes=(no_project(item),), reads=f({"$expand", "suppressNotifications"}),
          refuses=f({"validateOnly", "bypassRules"})),
        s("DELETE", item, api.item_delete, shapes=(no_project(item),), reads=f({"destroy"})),
        s("POST", batch, api.items_batch, shapes=(no_project(batch),)),
        s("POST", query, api.wiql, shapes=(query.replace("/{team}", "", 1), no_project(query.replace("/{team}", "", 1))),
          reads=f({"$top"}), refuses=f({"timePrecision"})),
        s("POST", comments, api.comment_add, preview=True),
        s("GET", comments, api.comments_list, preview=True, reads=f({"ids"}), refuses=f({"includeDeleted", "$expand"})),
        s("GET", f"{project}/_apis/wit/classificationnodes/{{structureGroup}}/{{path}}", api.node_get,
          reads=f({"$depth"})),
        s("GET", f"{project}/{{team}}/_apis/work/teamsettings/iterations", api.team_iterations,
          reads=f({"$timeframe"})),
        s("GET", f"{GRAPH}/{{organization}}/_apis/graph/users", api.graph_users, preview=True,
          refuses=f({"subjectTypes", "continuationToken", "scopeDescriptor"})),
        s("GET", f"{GRAPH}/{{organization}}/_apis/graph/users/{{userDescriptor}}", api.graph_user, preview=True),
        s("GET", f"{GRAPH}/{{organization}}/_apis/graph/descriptors/{{storageKey}}", api.descriptor_get),
        s("GET", f"{ENTITLEMENTS}/{{organization}}/_apis/userentitlements", api.entitlements,
          reads=f({"continuationToken", "$filter"}), refuses=f({"select", "$orderBy"})),
        s("GET", f"{ENTITLEMENTS}/{{organization}}/_apis/userentitlements/{{userId}}", api.entitlement),
    ]  # fmt: skip


OBSERVED_ONLY = frozenset({("GET", f"{CORE}/{{organization}}/_apis/connectionData")})
"""Served operations no description holds: `connectionData`, answered as recorded."""


def build(store: Store, clock: Clock) -> AdoApi:
    """The API with every operation it serves, and every other operation of its descriptions refused by name."""
    api = AdoApi(store, clock)
    for served in _served(api):
        api.serve(served)
    for key, methods in UNSERVED.items():
        api.refuse(key, methods)
    return api


class AdoApp:
    """The ASGI app."""

    def __init__(self, api: AdoApi, routes: Starlette) -> None:
        self._api = api
        self._routes = routes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self._routes(scope, receive, send)


def build_app(store: Store, clock: Clock) -> AdoApp:
    api = build(store, clock)

    async def every(request: Request) -> Response:
        return await api.answer(request)

    methods = ["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"]
    return AdoApp(api, Starlette(routes=[Route("/{path:path}", every, methods=methods)]))
