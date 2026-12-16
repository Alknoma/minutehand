"""Azure DevOps Services through its REST API (api-version 7.1) at `dev.azure.com`, `vssps.dev.azure.com` and
`vsaex.dev.azure.com`, signed in with a personal access token sent as Basic with an empty user name, as a client
written from Microsoft's REST reference would call it.

No Azure DevOps client library is among the dev dependencies, so every call, fault triggers included, is made with
httpx through `Api.http`."""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime

import httpx

from minutehand.adapters.control.wire import CreateWorld, WorldView
from tests.conformance.contract import (
    STAMP_PROJECT,
    Api,
    CommentSeen,
    Driver,
    FaultCase,
    IdKind,
    PersonSeen,
    Progress,
    Session,
    Tickets,
    TicketSeen,
    VendorRefused,
    ok,
)

PROVIDER = "azure_devops"
AGENT = "agent"
AGENT_EMAIL = "agent@minutehand.invalid"
V = {"api-version": "7.1"}
PREVIEW = {"api-version": "7.1-preview.4"}
GRAPH_PREVIEW = {"api-version": "7.1-preview.1"}
TASK = "Task"

# Azure DevOps' timestamp: "2026-12-11T11:46:36.85Z" (recorded, tests/data/azure_devops/observed/workitem_shape.http).
_ADO_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,7})?Z$")
_ITEM_URL = re.compile(r"/_apis/wit/workItems/(\d+)$", re.IGNORECASE)


def ado_time(text: object) -> datetime:
    """An Azure DevOps timestamp, parsed strictly in its own format, as an aware UTC datetime."""
    if not isinstance(text, str) or not _ADO_TIME.match(text):
        raise AssertionError(f"not an Azure DevOps timestamp: {text!r}")
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)


def _obj(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise AssertionError(f"Azure DevOps answered {value!r} where an object belongs")
    return {str(k): v for k, v in value.items()}


def _list(value: object) -> list[object]:
    if not isinstance(value, list):
        raise AssertionError(f"Azure DevOps answered {value!r} where a list belongs")
    return list(value)


def _str(value: object) -> str:
    if not isinstance(value, str):
        raise AssertionError(f"Azure DevOps answered {value!r} where a string belongs")
    return value


def _wiql_text(text: str) -> str:
    """A WIQL string literal: single-quoted, a quote doubled."""
    return "'" + text.replace("'", "''") + "'"


def _basic(pat: str) -> str:
    return "Basic " + base64.b64encode(f":{pat}".encode()).decode()


class AzureDevOpsSession(Tickets):
    def __init__(self, api: Api, organization: str, pat: str) -> None:
        self.organization = organization
        self.pat = pat
        self.secrets = (pat,)
        self._api = api
        headers = {"Authorization": _basic(pat), "Accept": "application/json"}
        self.http = api.http(headers, base_url=f"https://dev.azure.com/{organization}")
        self.graph = api.http(headers, base_url=f"https://vssps.dev.azure.com/{organization}")
        self.entitlements = api.http(headers, base_url=f"https://vsaex.dev.azure.com/{organization}")

    def close(self) -> None:
        self.http.close()
        self.graph.close()
        self.entitlements.close()

    # -------------------------------------------------------------- accounts

    def whoami(self) -> str:
        found = _obj(ok("connectionData", self.http.get("/_apis/connectionData")).json())
        account = _obj(_obj(_obj(found["authenticatedUser"])["properties"])["Account"])
        return _str(account["$value"])

    def _active(self) -> dict[str, bool]:
        listed = _obj(ok("userentitlements", self.entitlements.get("/_apis/userentitlements", params=V)).json())
        found: dict[str, bool] = {}
        for entry in _list(listed["items"]):
            entitlement = _obj(entry)
            found[_str(entitlement["id"])] = _obj(entitlement["accessLevel"])["status"] == "active"
        return found

    def people(self) -> list[PersonSeen]:
        active = self._active()
        listed = _obj(ok("graph/users", self.graph.get("/_apis/graph/users", params=GRAPH_PREVIEW)).json())
        found: list[PersonSeen] = []
        for entry in _list(listed["value"]):
            user = _obj(entry)
            uid = _str(user["originId"])
            found.append(
                PersonSeen(
                    id=uid,
                    name=_str(user["displayName"]),
                    email=_str(user["mailAddress"]) or None,
                    active=active[uid] if uid in active else True,
                    guest=user["metaType"] == "guest",
                )
            )
        return found

    def people_pages(self, page_size: int) -> list[list[str]]:
        del page_size
        return [[p.id for p in self.people()]]

    def stranger(self, *, credentialed: bool) -> httpx.Response:
        headers = {"Accept": "application/json"}
        if credentialed:
            headers["Authorization"] = _basic("nobody-seeded-this-token")
        with self._api.http(headers, base_url=f"https://dev.azure.com/{self.organization}") as stranger:
            return stranger.get("/_apis/connectionData")

    # -------------------------------------------------------------- queries

    def _wiql(self, query: str) -> list[str]:
        answered = self.http.post("/_apis/wit/wiql", params=V, json={"query": query})
        return [str(_obj(w)["id"]) for w in _list(_obj(ok("wiql", answered).json())["workItems"])]

    def _batch(self, ids: list[str], fields: list[str]) -> list[dict[str, object]]:
        found: list[dict[str, object]] = []
        for start in range(0, len(ids), 200):
            body = {"ids": [int(i) for i in ids[start : start + 200]], "fields": fields}
            answered = self.http.post("/_apis/wit/workitemsbatch", params=V, json=body)
            found += [_obj(i) for i in _list(_obj(ok("workitemsbatch", answered).json())["value"])]
        return found

    def ticket_ids(self) -> dict[str, str]:
        ids = self._wiql("SELECT [System.Id] FROM WorkItems ORDER BY [System.Id]")
        return {_str(_obj(i["fields"])["System.Title"]): str(i["id"]) for i in self._batch(ids, ["System.Title"])}

    def search_tickets(self, text: str) -> list[str]:
        return self._wiql(f"SELECT [System.Id] FROM WorkItems WHERE [System.Title] CONTAINS {_wiql_text(text)} "
                          "ORDER BY [System.Id]")  # fmt: skip

    def ticket_pages(self, project: str, page_size: int) -> list[list[str]]:
        ids = self._wiql(f"SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = {_wiql_text(project)} "
                         "ORDER BY [System.Id]")  # fmt: skip
        pages: list[list[str]] = []
        for start in range(0, len(ids), page_size):
            pages.append([str(i["id"]) for i in self._batch(ids[start : start + page_size], ["System.Id"])])
        return pages

    # -------------------------------------------------------------- one ticket

    def _type(self, project: str, kind: str) -> dict[str, object]:
        answered = self.http.get(f"/{project}/_apis/wit/workitemtypes/{kind}", params=V)
        return _obj(ok("workitemtype", answered).json())

    def _comments(self, project: str, ticket: str) -> list[dict[str, object]]:
        params = PREVIEW | {"order": "asc"}
        answered = self.http.get(f"/{project}/_apis/wit/workItems/{ticket}/comments", params=params)
        return [_obj(c) for c in _list(_obj(ok("comments", answered).json())["comments"])]

    def _item(self, ticket: str) -> dict[str, object]:
        answered = self.http.get(f"/_apis/wit/workitems/{ticket}", params=V | {"$expand": "all"})
        return _obj(ok("workitem", answered).json())

    def read_ticket(self, ticket: str) -> TicketSeen:
        item = self._item(ticket)
        fields = _obj(item["fields"])
        project = _str(fields["System.TeamProject"])
        kind = self._type(project, _str(fields["System.WorkItemType"]))
        categories = {_str(_obj(s)["name"]): _str(_obj(s)["category"]) for s in _list(kind["states"])}
        category = categories[_str(fields["System.State"])]
        progress = {"Proposed": Progress.OPEN, "InProgress": Progress.IN_PROGRESS, "Resolved": Progress.IN_PROGRESS,
                    "Completed": Progress.DONE, "Removed": Progress.CANCELLED}[category]  # fmt: skip
        assignee = _obj(fields["System.AssignedTo"]) if "System.AssignedTo" in fields else None
        tags = _str(fields["System.Tags"]) if "System.Tags" in fields else ""
        comments = self._comments(project, ticket)
        links = [
            match.group(1)
            for relation in (_list(item["relations"]) if "relations" in item else [])
            if (match := _ITEM_URL.search(_str(_obj(relation)["url"]))) is not None
        ]
        # A comment is no revision, so the latest change is the latest of the item's own change and its comments'.
        changes = [(ado_time(fields["System.ChangedDate"]), _obj(fields["System.ChangedBy"]))]
        changes += [(ado_time(c["modifiedDate"]), _obj(c["modifiedBy"])) for c in comments]
        latest = max(enumerate(changes), key=lambda n: (n[1][0], n[0]))[1][1]
        return TicketSeen(
            id=str(item["id"]),
            title=_str(fields["System.Title"]),
            body=_str(fields["System.Description"]) if "System.Description" in fields else "",
            progress=progress,
            assignee_email=_str(assignee["uniqueName"]) if assignee is not None else None,
            assignee_id=_str(assignee["id"]) if assignee is not None else None,
            labels=frozenset(t.strip() for t in tags.split(";") if t.strip()),
            comments=tuple(
                CommentSeen(author_email=_str(_obj(c["createdBy"])["uniqueName"]), text=_str(c["text"]))
                for c in comments
            ),
            created=ado_time(fields["System.CreatedDate"]),
            links=tuple(links),
            project=project,
            changed_by_email=_str(latest["uniqueName"]),
        )

    def _patch(self, ticket: str, operations: list[dict[str, object]], what: str) -> None:
        answered = self.http.patch(
            f"/_apis/wit/workitems/{ticket}",
            params=V,
            content=json.dumps(operations).encode(),
            headers={"Content-Type": "application/json-patch+json"},
        )
        ok(what, answered)

    def create_ticket(self, project: str, title: str, body: str) -> str:
        operations: list[dict[str, object]] = [{"op": "add", "path": "/fields/System.Title", "value": title}]
        if body:
            operations.append({"op": "add", "path": "/fields/System.Description", "value": body})
        answered = self.http.post(
            f"/{project}/_apis/wit/workitems/${TASK}",
            params=V,
            content=json.dumps(operations).encode(),
            headers={"Content-Type": "application/json-patch+json"},
        )
        return str(_obj(ok("create work item", answered).json())["id"])

    def set_progress(self, ticket: str, progress: Progress) -> None:
        """Walk the type's transitions, as `GET workitemtypes/{type}` lists them, to a state of the category the
        progress names: the fewest moves, one revision each."""
        fields = _obj(self._item(ticket)["fields"])
        kind = self._type(_str(fields["System.TeamProject"]), _str(fields["System.WorkItemType"]))
        wanted = {Progress.OPEN: {"Proposed"}, Progress.IN_PROGRESS: {"InProgress"},
                  Progress.DONE: {"Completed"}, Progress.CANCELLED: {"Removed"}}[progress]  # fmt: skip
        categories = {_str(_obj(s)["name"]): _str(_obj(s)["category"]) for s in _list(kind["states"])}
        moves = {k: [_str(_obj(t)["to"]) for t in _list(v)] for k, v in _obj(kind["transitions"]).items()}
        start = _str(fields["System.State"])
        if categories[start] in wanted:
            return
        frontier: list[tuple[str, list[str]]] = [(start, [])]
        seen = {start}
        while frontier:
            here, path = frontier.pop(0)
            for target in moves[here] if here in moves else []:
                if target in seen:
                    continue
                route = [*path, target]
                if categories[target] in wanted:
                    for step in route:
                        self._patch(ticket, [{"op": "add", "path": "/fields/System.State", "value": step}], "move")
                    return
                seen.add(target)
                frontier.append((target, route))
        raise LookupError(f"no transitions of work item {ticket} reach {progress.value}")

    def assign(self, ticket: str, person: str | None) -> None:
        if person is None:
            self._patch(ticket, [{"op": "remove", "path": "/fields/System.AssignedTo"}], "unassign")
            return
        self._patch(ticket, [{"op": "add", "path": "/fields/System.AssignedTo", "value": person}], "assign")

    def comment(self, ticket: str, text: str) -> None:
        project = _str(_obj(self._item(ticket)["fields"])["System.TeamProject"])
        answered = self.http.post(
            f"/{project}/_apis/wit/workItems/{ticket}/comments", params=PREVIEW, json={"text": text}
        )
        ok("comment", answered)

    def link(self, ticket: str, other: str) -> None:
        url = f"https://dev.azure.com/{self.organization}/_apis/wit/workItems/{other}"
        self._patch(ticket, [{"op": "add", "path": "/relations/-",
                              "value": {"rel": "System.LinkTypes.Related", "url": url}}], "link")  # fmt: skip

    def relabel(self, ticket: str, labels: list[str]) -> None:
        self._patch(ticket, [{"op": "add", "path": "/fields/System.Tags", "value": "; ".join(labels)}], "relabel")

    def delete_ticket(self, ticket: str) -> None:
        ok("delete", self.http.delete(f"/_apis/wit/workitems/{ticket}", params=V))

    # -------------------------------------------------------------- what properties 7 and 8 read

    def observe(self) -> str:
        projects = ok("projects", self.http.get("/_apis/projects", params=V))
        ids = self._wiql(f"SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = {_wiql_text(STAMP_PROJECT)} "
                         "ORDER BY [System.Id]")  # fmt: skip
        fields = ["System.Title", "System.State", "System.AssignedTo", "System.Tags", "System.CreatedDate",
                  "System.ChangedDate"]  # fmt: skip
        items = json.dumps(self._batch(ids, fields)) if ids else "[]"
        return "\n".join([projects.text, items])

    def change(self, label: str) -> None:
        self.create_ticket(STAMP_PROJECT, label, "")


# ---------------------------------------------------------------------------------------------- the driver


def _token(tag: str, account: str) -> str:
    return f"ado-{tag}-{account}"


def _organization(world: WorldView) -> str:
    if len(world.claims.keys) != 1:
        raise AssertionError(f"an Azure DevOps world claims one organization, not {world.claims.keys}")
    return world.claims.keys[0]


def _body(entry: object) -> tuple[bool, dict[str, object]]:
    found = _obj(entry)
    if found["provider"] != PROVIDER:
        return False, {}
    body = found["body"] if "body" in found else {}
    return True, _obj(json.loads(body) if isinstance(body, str) else body)


class AzureDevOpsDriver(Driver):
    provider = PROVIDER
    session = AzureDevOpsSession
    absent = {
        "accounts.no_email": "Every Azure DevOps user is a directory or Microsoft account signed in by its mail "
        "address: a GraphUser's principalName and mailAddress are that address.",
        "accounts.title": "A GraphUser carries a subject kind, meta type, domain, principal name, mail address, origin "
        "and display name, and no job title (https://learn.microsoft.com/en-us/rest/api/azure/devops/graph/users/get).",
        "accounts.bot": "An app reaches Azure DevOps as a service principal, a Graph resource of its own "
        "(`_apis/graph/serviceprincipals`), never as a user the users listing answers.",
        "accounts.vendor_login": "An Azure DevOps user has no login of its own: its principal name is its mail address.",
        "listing.people": "Graph Users - List pages by continuation token alone, at a page size the service chooses: a "
        "caller cannot ask for a page size (https://learn.microsoft.com/en-us/rest/api/azure/devops/graph/users/list).",
    }
    id_formats = {
        # A user's id is a GUID ("d291b0c4-a05c-4ea6-8df1-4b41d5f39eff", the IdentityRef of the Work Items - Get
        # example).
        IdKind.PERSON: re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"),
        # A work item's id is an int32 ("id": 131489 in the Work Items - Create example).
        IdKind.TICKET: re.compile(r"^[1-9]\d*$"),
    }
    # WIQL answers every id at once; a page here is one Get Work Items Batch call, which takes any number of ids up to
    # 200 (https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/get-work-items-batch).
    page_floor = {"tickets": 1}
    vendor_login = "Lena.Ortiz-QA"

    def __init__(self) -> None:
        self._accounts: dict[str, set[str]] = {}

    def world(self, seed: dict[str, object], tag: str, *, logins: Mapping[str, str] | None = None) -> CreateWorld:
        if logins:
            raise NotImplementedError("Azure DevOps users have no login of their own")
        people = [_obj(p) for p in _list(seed["people"])] if "people" in seed else []
        others: list[object] = []
        given: dict[str, object] = {}
        for entry in _list(seed["provider_seeds"]) if "provider_seeds" in seed else []:
            mine, body = _body(entry)
            if mine:
                given = body
            else:
                others.append(entry)
        accounts = [AGENT, *(_str(p["key"]) for p in people if "email" in p)]
        credentials = [{"account": a, "pat": _token(tag, a)} for a in accounts]
        given_credentials = _list(given["credentials"]) if "credentials" in given else []
        body = (
            {"organization": tag, "agent_email": AGENT_EMAIL}
            | given
            | {"credentials": [*credentials, *given_credentials]}
        )
        organization = _str(body["organization"])
        self._accounts[organization] = set(accounts)
        whole = seed | {"provider_seeds": [*others, {"provider": PROVIDER, "body": body}]}
        return CreateWorld.model_validate(
            {"seed": whole, "claims": {"keys": [organization], "tokens": [_token(tag, a) for a in accounts]}}
        )

    def signed_in(self, api: Api, world: WorldView, credential: str) -> Session:
        """A personal access token sent as Basic with an empty user name."""
        return AzureDevOpsSession(api, _organization(world), credential)

    def sign_in_credential(self, unique: str) -> str:
        """A personal access token: an opaque secret the user copies from the token's page
        (https://learn.microsoft.com/en-us/azure/devops/organizations/accounts/use-personal-access-tokens-to-authenticate)."""
        return f"pat{unique}"

    def credential_of(self, world: WorldView, person: str | None) -> str | None:
        organization = _organization(world)
        account = person or AGENT
        held = organization in self._accounts and account in self._accounts[organization]
        return _token(organization, account) if held else None

    def connect(self, api: Api, world: WorldView, *, person: str | None = None) -> Session:
        organization = _organization(world)
        if organization not in self._accounts:
            raise LookupError(f"no Azure DevOps world for organization {organization!r} was made by this driver")
        account = person or AGENT
        if account not in self._accounts[organization]:
            raise NotImplementedError(f"the world {organization!r} gives {account!r} no personal access token")
        return AzureDevOpsSession(api, organization, _token(organization, account))

    def faults(self) -> list[FaultCase]:
        # One fault kind, `rate_limits`: a method and path (after the organization) answered 429 with Retry-After
        # and the rate-limits page's TF400733 message. No Azure DevOps client library is installed (`typed=None`).
        fragment = {"rate_limits": [{"method": "GET", "path": "/_apis/connectionData", "times": 1, "retry_after": 1,
                                     "resource": "Core", "namespace": "00000000-0000-0000-0000-000000000000"}]}  # fmt: skip

        def call(api: Api, world: WorldView) -> httpx.Response:
            with self.connect(api, world) as session:
                assert isinstance(session, AzureDevOpsSession)
                return session.http.get("/_apis/connectionData")

        def trigger(api: Api, world: WorldView) -> BaseException | None:
            try:
                ok("connectionData", call(api, world))
            except VendorRefused as refused:
                return refused
            return None

        def then(api: Api, world: WorldView) -> None:
            ok("connectionData", call(api, world))

        return [
            FaultCase(
                name="rate_limits",
                fragment=fragment,
                trigger=trigger,
                typed=None,
                status=429,
                holds="TF400733",
                uses=1,
                then=then,
            )
        ]


DRIVER = AzureDevOpsDriver()
