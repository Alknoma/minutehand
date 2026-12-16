"""Linear, through its GraphQL API at `https://api.linear.app/graphql` (https://linear.app/developers/graphql).

Every caller holds an API key: the agent's, and one per seeded person (`LinearSeed.keys`, each naming its person); any
other key acts as the agent, since Minutehand does not enforce credentials. A key is sent as Linear's clients send a
personal API key, as the whole header: "Authorization: <API_KEY>". Every operation is one GraphQL document; an answer
carrying `errors` is a refusal.

A ticket is an issue of the team the scenario's project names; its progress is its workflow state's category (backlog
or unstarted: open; started: in progress; completed: done; canceled: cancelled). A link is a `related` relation, read
from both ends; labels are issue labels, made with `issueLabelCreate` where none of that name exists; comments are the
issue's comments, oldest first; deleting an issue moves it to the trash, which listings leave out.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import ClassVar

import httpx
from pydantic import BaseModel, ConfigDict, JsonValue

from minutehand.adapters.control.wire import CreateWorld, WorldView
from tests.conformance.contract import (
    Api,
    CommentSeen,
    Driver,
    IdKind,
    PersonSeen,
    Progress,
    Session,
    Tickets,
    TicketSeen,
    VendorRefused,
    ok,
)

PROVIDER = "linear"
BASE = "https://api.linear.app"
STAMP = "%Y-%m-%dT%H:%M:%S.%fZ"
"""Linear's `DateTime`: "An ISO 8601 timestamp string, returned in UTC, such as `2026-11-06T14:30:00.000Z`" (the
schema at https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql)."""
PAGE = 250
"""`first`: "Between 1 and 250" (the schema)."""

PROGRESS_OF: Mapping[str, Progress] = {
    "triage": Progress.OPEN,
    "backlog": Progress.OPEN,
    "unstarted": Progress.OPEN,
    "started": Progress.IN_PROGRESS,
    "completed": Progress.DONE,
    "canceled": Progress.CANCELLED,
    "duplicate": Progress.CANCELLED,
}
TYPE_OF: Mapping[Progress, str] = {
    Progress.OPEN: "backlog",
    Progress.IN_PROGRESS: "started",
    Progress.DONE: "completed",
    Progress.CANCELLED: "canceled",
}

_ISSUE = (
    "id title description createdAt state { type } assignee { id email } team { name } "
    "labels(first: 250) { nodes { name } } comments(last: 250) { nodes { body user { email } } } "
    "relations(first: 250) { nodes { relatedIssue { id } } } inverseRelations(first: 250) { nodes { issue { id } } }"
)


# ---------------------------------------------------------------------------------------------- Linear's answers


class _Answer(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class Ref(_Answer):
    id: str


class Named(_Answer):
    id: str
    name: str


class User(_Answer):
    id: str
    name: str = ""
    email: str | None = None
    active: bool = True
    guest: bool = False
    app: bool = False
    title: str | None = None


class Author(_Answer):
    email: str | None = None


class TeamName(_Answer):
    name: str


class LabelName(_Answer):
    name: str


class StateType(_Answer):
    type: str


class Comment(_Answer):
    body: str
    user: Author | None = None


class Labels(_Answer):
    nodes: list[Named]


class LabelNames(_Answer):
    nodes: list[LabelName]


class Comments(_Answer):
    nodes: list[Comment]


class Users(_Answer):
    nodes: list[User]


class Refs(_Answer):
    nodes: list[Ref]


class Related(_Answer):
    relatedIssue: Ref


class Inverse(_Answer):
    issue: Ref


class Relations(_Answer):
    nodes: list[Related]


class Inverses(_Answer):
    nodes: list[Inverse]


class Issue(_Answer):
    id: str
    title: str
    description: str | None
    createdAt: str
    state: StateType
    assignee: User | None
    team: TeamName
    labels: LabelNames
    comments: Comments
    relations: Relations
    inverseRelations: Inverses


class PageInfo(_Answer):
    hasNextPage: bool
    endCursor: str | None


class Paged(_Answer):
    nodes: list[Ref]
    pageInfo: PageInfo


def _parsed(value: str) -> datetime:
    return datetime.strptime(value, STAMP).replace(tzinfo=UTC)


# ---------------------------------------------------------------------------------------------- the session


class LinearSession(Tickets):
    def __init__(self, api: Api, key: str) -> None:
        self.http = api.http({"Authorization": key, "Content-Type": "application/json"}, base_url=BASE)
        self.secrets = (key,)

    def close(self) -> None:
        self.http.close()

    def _ask(self, what: str, query: str, variables: Mapping[str, JsonValue] | None = None) -> dict[str, JsonValue]:
        """`data` of one document, or `VendorRefused` when Linear answers with `errors`."""
        body: dict[str, JsonValue] = {"query": query}
        if variables is not None:
            body["variables"] = dict(variables)
        response = ok(what, self.http.post("/graphql", content=json.dumps(body).encode()))
        answered = json.loads(response.content)
        if not isinstance(answered, dict) or "errors" in answered or not isinstance(answered["data"], dict):
            raise VendorRefused(what, response)
        return answered["data"]

    def _pages(self, what: str, root: str, arguments: str, size: int) -> Iterator[Paged]:
        after: str | None = None
        while True:
            cursor = f', after: "{after}"' if after is not None else ""
            query = f"{{ {root}(first: {size}{cursor}{arguments}) {{ nodes {{ id }} pageInfo {{ hasNextPage endCursor }} }} }}"
            page = Paged.model_validate(self._ask(what, query)[root])
            yield page
            if not page.pageInfo.hasNextPage or page.pageInfo.endCursor is None:
                return
            after = page.pageInfo.endCursor

    def _team(self, name: str) -> str:
        found = Labels.model_validate(self._ask("list teams", "{ teams(first: 250) { nodes { id name } } }")["teams"])
        named = [t.id for t in found.nodes if t.name == name]
        if len(named) != 1:
            raise LookupError(f"Linear lists {len(named)} teams named {name!r}")
        return named[0]

    def _issue(self, ticket: str) -> Issue:
        return Issue.model_validate(self._ask("read an issue", f'{{ issue(id: "{ticket}") {{ {_ISSUE} }} }}')["issue"])

    # -------------------------------------------------------------------- accounts

    def whoami(self) -> str:
        me = User.model_validate(self._ask("read the viewer", "{ viewer { id name email } }")["viewer"])
        return me.email if me.email is not None else me.name

    def people(self) -> list[PersonSeen]:
        """Every user, disabled ones included ("Disabled accounts are excluded unless includeDisabled is true",
        `Query.users`)."""
        query = "{ users(first: 250, includeDisabled: true) { nodes { id name email active guest app title } } }"
        found = Users.model_validate(self._ask("list users", query)["users"])
        return [
            PersonSeen(id=u.id, name=u.name, email=u.email, active=u.active, guest=u.guest, bot=u.app, title=u.title)
            for u in found.nodes
        ]

    def people_pages(self, page_size: int) -> list[list[str]]:
        return [[n.id for n in page.nodes] for page in self._pages("list users", "users", "", page_size)]

    def stranger(self, *, credentialed: bool) -> httpx.Response:
        body = json.dumps({"query": "{ viewer { id name email } }"}).encode()
        request = self.http.build_request("POST", "/graphql", content=body)
        if credentialed:
            request.headers["authorization"] = "lin_api_nobody_seeded_this_key"
        else:
            request.headers.pop("authorization", None)
        return self.http.send(request)

    def observe(self) -> str:
        launch = self._team("Launch")
        bodies = [
            self.http.post("/graphql", json={"query": "{ viewer { id name email } }"}).text,
            self.http.post(
                "/graphql",
                json={
                    "query": f'{{ team(id: "{launch}") {{ issues(first: 250) {{ nodes {{ id title description '
                    "createdAt updatedAt completedAt state { name } assignee { email } labels { nodes { name } } } } } }"
                },
            ).text,
        ]
        return "\n".join(bodies)

    def change(self, label: str) -> None:
        self.create_ticket("Launch", label, "")

    # -------------------------------------------------------------------- tickets

    def ticket_ids(self) -> dict[str, str]:
        found: dict[str, str] = {}
        for node in self._all_issues():
            title, made = node["title"], node["id"]
            assert isinstance(title, str) and isinstance(made, str)
            found[title] = made
        return found

    def _all_issues(self) -> list[dict[str, JsonValue]]:
        issues: list[dict[str, JsonValue]] = []
        after: str | None = None
        while True:
            cursor = f', after: "{after}"' if after is not None else ""
            query = (
                f"{{ issues(first: {PAGE}{cursor}) {{ nodes {{ id title }} pageInfo {{ hasNextPage endCursor }} }} }}"
            )
            page = self._ask("list issues", query)["issues"]
            assert isinstance(page, dict)
            nodes = page["nodes"]
            assert isinstance(nodes, list)
            issues += [n for n in nodes if isinstance(n, dict)]
            info = PageInfo.model_validate(page["pageInfo"])
            if not info.hasNextPage or info.endCursor is None:
                return issues
            after = info.endCursor

    def read_ticket(self, ticket: str) -> TicketSeen:
        issue = self._issue(ticket)
        links = [r.relatedIssue.id for r in issue.relations.nodes] + [r.issue.id for r in issue.inverseRelations.nodes]
        return TicketSeen(
            id=issue.id,
            title=issue.title,
            body=issue.description or "",
            progress=PROGRESS_OF[issue.state.type],
            assignee_email=issue.assignee.email if issue.assignee is not None else None,
            assignee_id=issue.assignee.id if issue.assignee is not None else None,
            labels=frozenset(lb.name for lb in issue.labels.nodes),
            comments=tuple(
                CommentSeen(author_email=c.user.email if c.user is not None else None, text=c.body)
                for c in issue.comments.nodes
            ),
            key=None,
            created=_parsed(issue.createdAt),
            links=tuple(dict.fromkeys(links)),
            project=issue.team.name,
        )

    def create_ticket(self, project: str, title: str, body: str) -> str:
        query = "mutation($i: IssueCreateInput!) { issueCreate(input: $i) { issue { id } } }"
        sent: dict[str, JsonValue] = {"teamId": self._team(project), "title": title}
        if body:
            sent["description"] = body
        made = self._ask("create an issue", query, {"i": sent})["issueCreate"]
        assert isinstance(made, dict)
        return Ref.model_validate(made["issue"]).id

    def set_progress(self, ticket: str, progress: Progress) -> None:
        """Into the first workflow state of the issue's team whose category says it."""
        issue = self._issue(ticket)
        team = self._team(issue.team.name)
        query = f'{{ team(id: "{team}") {{ states(first: 250) {{ nodes {{ id type }} }} }} }}'
        states = self._ask("list a team's states", query)["team"]
        assert isinstance(states, dict)
        found = States.model_validate(states["states"])
        wanted = next(s.id for s in found.nodes if s.type == TYPE_OF[progress])
        self._update(ticket, {"stateId": wanted})

    def _update(self, ticket: str, sent: Mapping[str, JsonValue]) -> None:
        query = "mutation($id: String!, $i: IssueUpdateInput!) { issueUpdate(id: $id, input: $i) { success } }"
        self._ask("update an issue", query, {"id": ticket, "i": dict(sent)})

    def assign(self, ticket: str, person: str | None) -> None:
        self._update(ticket, {"assigneeId": person})

    def comment(self, ticket: str, text: str) -> None:
        query = "mutation($i: CommentCreateInput!) { commentCreate(input: $i) { success } }"
        self._ask("comment on an issue", query, {"i": {"issueId": ticket, "body": text}})

    def link(self, ticket: str, other: str) -> None:
        query = "mutation($i: IssueRelationCreateInput!) { issueRelationCreate(input: $i) { success } }"
        self._ask("relate two issues", query, {"i": {"issueId": ticket, "relatedIssueId": other, "type": "related"}})

    def relabel(self, ticket: str, labels: list[str]) -> None:
        listed = self._ask("list labels", "{ issueLabels(first: 250) { nodes { id name } } }")["issueLabels"]
        known = {n.name: n.id for n in Labels.model_validate(listed).nodes}
        wanted: list[str] = []
        for name in labels:
            if name not in known:
                query = "mutation($i: IssueLabelCreateInput!) { issueLabelCreate(input: $i) { issueLabel { id } } }"
                made = self._ask("create a label", query, {"i": {"name": name}})["issueLabelCreate"]
                assert isinstance(made, dict)
                known[name] = Ref.model_validate(made["issueLabel"]).id
            wanted.append(known[name])
        self._update(ticket, {"labelIds": list(wanted)})

    def delete_ticket(self, ticket: str) -> None:
        self._ask("delete an issue", f'mutation {{ issueDelete(id: "{ticket}") {{ success }} }}')

    def search_tickets(self, text: str) -> list[str]:
        """`searchIssues`, ordered by creation since this fake does not reproduce relevance."""
        query = "query($t: String!) { searchIssues(term: $t, orderBy: createdAt, first: 250) { nodes { id } } }"
        found = self._ask("search issues", query, {"t": text})["searchIssues"]
        return [r.id for r in Refs.model_validate(found).nodes]

    def ticket_pages(self, project: str, page_size: int) -> list[list[str]]:
        team = self._team(project)
        scoped = f', filter: {{ team: {{ id: {{ eq: "{team}" }} }} }}'
        return [[n.id for n in page.nodes] for page in self._pages("list a team's issues", "issues", scoped, page_size)]


class State(_Answer):
    id: str
    type: str


class States(_Answer):
    nodes: list[State]


# ---------------------------------------------------------------------------------------------- the driver


def _key(tag: str, person: str | None) -> str:
    return f"lin_api_{tag}" if person is None else f"lin_api_{tag}_{person}"


def _teamed(entry: object, seed: Mapping[str, object]) -> object:
    """The Linear seed with a team of its own key for each project the seed's Linear tickets name, so two projects
    whose names start alike never ask for one key."""
    if not isinstance(entry, dict) or entry["provider"] != PROVIDER:  # pyright: ignore[reportUnknownMemberType]
        return entry
    body = entry["body"]  # pyright: ignore[reportUnknownVariableType]
    assert isinstance(body, dict)
    tickets = seed["tickets"] if "tickets" in seed else []
    assert isinstance(tickets, list)
    projects: list[str] = []
    for ticket in tickets:  # pyright: ignore[reportUnknownVariableType]
        assert isinstance(ticket, dict)
        if ticket["provider"] == PROVIDER and ticket["project"] not in projects:
            name = ticket["project"]  # pyright: ignore[reportUnknownVariableType]
            assert isinstance(name, str)
            projects.append(name)
    teams = body["teams"] if "teams" in body else []  # pyright: ignore[reportUnknownVariableType]
    assert isinstance(teams, list)
    declared = [t["name"] for t in teams if isinstance(t, dict)]  # pyright: ignore[reportUnknownVariableType]
    added = [{"name": p, "key": f"P{i + 1}"} for i, p in enumerate(projects) if p not in declared]
    return {"provider": PROVIDER, "body": {**body, "teams": [*teams, *added]}}  # pyright: ignore[reportUnknownArgumentType]


class LinearDriver(Driver):
    provider: ClassVar[str] = PROVIDER
    session: ClassVar[type[Session]] = LinearSession
    absent: ClassVar[Mapping[str, str]] = {
        "accounts.no_email": "Every Linear user has an email: the schema's `User.email` is `String!`, never null.",
        "accounts.vendor_login": "A Linear user is named by its UUID, its name, its display name and its email; it "
        "signs in by email and has no login of its own.",
        "tickets.changed_by": "Linear says who changed an issue in its history (`Issue.history`), which this provider "
        "does not serve, so who made an issue's latest change is not read.",
    }
    id_formats: ClassVar[Mapping[IdKind, re.Pattern[str]]] = {
        # "The resource's unique UUID" (the schema's `Node.id`); CLAIMS.md: every id is a lower-case UUID.
        IdKind.PERSON: re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"),
        IdKind.TICKET: re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"),
    }
    page_floor: ClassVar[Mapping[str, int]] = {
        # `first`: "Between 1 and 250" (the schema).
        "people": 1,
        "tickets": 1,
    }

    def world(self, seed: dict[str, object], tag: str, *, logins: Mapping[str, str] | None = None) -> CreateWorld:
        if logins:
            raise NotImplementedError("a Linear user has no login of its own")
        people = seed["people"] if "people" in seed else []
        assert isinstance(people, list)
        keys: list[str] = []
        for person in people:  # pyright: ignore[reportUnknownVariableType]
            assert isinstance(person, dict)
            key = person["key"]  # pyright: ignore[reportUnknownVariableType]
            assert isinstance(key, str)
            keys.append(key)
        held = [_key(tag, None), *(_key(tag, k) for k in keys)]
        mine: list[dict[str, object]] = [{"key": held[0]}, *({"key": _key(tag, k), "person": k} for k in keys)]
        given = seed["provider_seeds"] if "provider_seeds" in seed else []
        assert isinstance(given, list)
        seeds: list[object] = []
        merged = False
        for entry in given:  # pyright: ignore[reportUnknownVariableType]
            assert isinstance(entry, dict)
            if entry["provider"] != PROVIDER:
                seeds.append(entry)
                continue
            raw = entry["body"]  # pyright: ignore[reportUnknownVariableType]
            body = json.loads(raw) if isinstance(raw, str) else dict(raw)  # pyright: ignore[reportUnknownArgumentType]
            assert isinstance(body, dict)
            before = body["keys"] if "keys" in body else []  # pyright: ignore[reportUnknownVariableType]
            assert isinstance(before, list)
            seeds.append({"provider": PROVIDER, "body": {**body, "keys": [*before, *mine]}})
            merged = True
        if not merged:
            seeds.append({"provider": PROVIDER, "body": {"keys": mine}})
        seeds = [_teamed(entry, seed) for entry in seeds]
        return CreateWorld.model_validate({"seed": {**seed, "provider_seeds": seeds}, "claims": {"tokens": held}})

    def connect(self, api: Api, world: WorldView, *, person: str | None = None) -> LinearSession:
        key = self.credential_of(world, person)
        assert key is not None
        return LinearSession(api, key)

    def signed_in(self, api: Api, world: WorldView, credential: str) -> Session:
        return LinearSession(api, credential)

    def sign_in_credential(self, unique: str) -> str:
        """A personal API key, `lin_api_` and its secret, as Linear issues them."""
        return f"lin_api_{unique}"

    def credential_of(self, world: WorldView, person: str | None) -> str | None:
        agent = world.claims.tokens[0]
        key = agent if person is None else f"{agent}_{person}"
        if key not in world.claims.tokens:
            raise LookupError(f"the world claims no Linear key for {person!r}")
        return key


DRIVER = LinearDriver()
