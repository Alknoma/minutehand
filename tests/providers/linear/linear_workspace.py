"""A seeded Linear workspace over a real `SqliteStore` and `RunClock`, driven through the ASGI app as the proxy serves
it (the shared converter answering what the provider does not serve)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import JsonValue

from minutehand.adapters.answering import Guarded
from minutehand.adapters.providers.linear import state
from minutehand.adapters.providers.linear.manifest import MANIFEST
from minutehand.adapters.providers.linear.provider import LinearProvider, build
from minutehand.adapters.providers.linear.state import LinearWorld
from minutehand.adapters.store.sqlite import SqliteStore
from minutehand.application.run_clock import RunClock
from minutehand.domain.scenario import (
    Account,
    Person,
    ProviderSeed,
    Scenario,
    SeededComment,
    SeededTicket,
    TicketState,
)

START = datetime(2026, 8, 24, 10, 50, 3, 250000, tzinfo=UTC)
KEY = "lin_api_surveyor"
"""A key the seed gives Iris."""

SEED = {
    "organization": {"name": "Estuary Works", "url_key": "estuary"},
    "users": [{"person": "iris", "admin": True, "owner": True}],
    "teams": [
        {"name": "Survey", "key": "SUR", "cycles": [{"number": 1, "starts_after": -259200, "lasts": 1209600}],
         "issue_estimation_type": "fibonacci", "owners": ["iris"]},
        {"name": "Intake", "key": "INT", "members": ["noor"], "agent": False, "triage": True,
         "states": [{"name": "Triage", "type": "triage"}, {"name": "Backlog", "type": "backlog"},
                    {"name": "Done", "type": "completed"}]},
    ],
    "labels": [
        {"name": "silt", "color": "#4ea7fc"},
        {"name": "tide", "team": "Survey"},
        {"name": "Type", "group": True},
        {"name": "Bug", "parent": "Type"},
        {"name": "Feature", "parent": "Type"},
        {"name": "Area", "group": True, "group_type": "multiSelect"},
        {"name": "Docs", "parent": "Area"},
        {"name": "Ops", "parent": "Area"},
    ],
    "issues": [
        {"ticket": "Sound the north channel", "priority": 2, "estimate": 3, "due_after": 172800, "cycle": 1},
        {"ticket": "Chart the sandbar", "parent": "Sound the north channel"},
    ],
    "keys": [{"key": KEY, "person": "iris"}],
}  # fmt: skip

SCENARIO = Scenario(
    name="harbour_survey",
    goal="Every survey issue is charted before the dredger arrives.",
    owner="iris",
    starts_at=START,
    people=[
        Person(key="iris", name="Iris Calder", email="iris@example.com", title="Hydrographer"),
        Person(key="tomas", name="Tomas Brandt", email="tomas@example.com"),
        Person(key="noor", name="Noor Halvorsen", email="noor@example.com"),
        Person(key="tidebot", name="Tide Bot", email="tidebot@example.com", account=Account.BOT),
    ],
    tickets=[
        SeededTicket(
            provider="linear",
            project="Survey",
            title="Sound the north channel",
            body="Depths at **low** tide.",
            assignee="tomas",
            labels=["silt"],
            comments=[SeededComment(by="iris", text="Start at the buoy.")],
        ),
        SeededTicket(provider="linear", project="Survey", title="Chart the sandbar", assignee="tomas", labels=["Bug"]),
        SeededTicket(
            provider="linear", project="Survey", title="File the old soundings", state=TicketState.DONE, assignee="noor"
        ),
        SeededTicket(provider="linear", project="Intake", title="Read the harbour report", assignee="noor"),
        SeededTicket(provider="asana", project="Elsewhere", title="Not a linear ticket"),
    ],
    provider_seeds=[ProviderSeed(provider="linear", body=json.dumps(SEED))],
)

SURVEY = state.team_id("Survey")
INTAKE = state.team_id("Intake")
SILT = state.label_id("silt")
TIDE = state.label_id("tide")
TYPE = state.label_id("Type")
BUG = state.label_id("Bug")
FEATURE = state.label_id("Feature")
DOCS = state.label_id("Docs")
OPS = state.label_id("Ops")
IRIS = state.user_id("iris")
TOMAS = state.user_id("tomas")
NOOR = state.user_id("noor")
AGENT = state.AGENT_ID


@dataclass
class Workspace:
    provider: LinearProvider
    store: SqliteStore
    clock: RunClock

    @property
    def linear(self) -> LinearWorld:
        return LinearWorld(self.store)


@pytest.fixture
def workspace(tmp_path: Path) -> Iterator[Workspace]:
    clock = RunClock(START)
    store = SqliteStore(tmp_path / "world.db", "root", clock)
    provider = build()
    provider.seed(SCENARIO, store)
    yield Workspace(provider=provider, store=store, clock=clock)
    store.close()


def client_for(workspace: Workspace, authorization: str | None = None) -> httpx.AsyncClient:
    app = Guarded(workspace.provider.app(workspace.store, workspace.clock), workspace.provider, provider=MANIFEST.key,
                  clock=workspace.clock)  # fmt: skip
    headers = {} if authorization is None else {"Authorization": authorization}
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://api.linear.app", headers=headers)


@pytest.fixture
async def client(workspace: Workspace) -> AsyncIterator[httpx.AsyncClient]:
    """The agent: a key nobody seeded."""
    async with client_for(workspace, "lin_api_nobody_seeded") as c:
        yield c


async def post(client: httpx.AsyncClient, query: str, variables: dict[str, JsonValue] | None = None) -> httpx.Response:
    body: dict[str, JsonValue] = {"query": query}
    if variables is not None:
        body["variables"] = variables
    return await client.post("/graphql", json=body)


def answer(response: httpx.Response, status: int = 200) -> dict[str, JsonValue]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    found = json.loads(response.text)
    assert isinstance(found, dict)
    return found


def data(response: httpx.Response) -> dict[str, JsonValue]:
    found = answer(response)
    assert "errors" not in found, found
    result = found["data"]
    assert isinstance(result, dict)
    return result


def errors(response: httpx.Response, status: int = 200) -> list[JsonValue]:
    found = answer(response, status)["errors"]
    assert isinstance(found, list)
    assert all(isinstance(e, dict) for e in found)
    return found


def unserved(response: httpx.Response) -> str:
    """What a 501 says is not served, after checking it is the shared not-served refusal in Linear's envelope."""
    found = errors(response, 501)
    assert len(found) == 1
    message = at(found, 0, "message")
    assert isinstance(message, str)
    prefix = "minutehand's linear fake does not implement "
    assert message.startswith(prefix), message
    return message[len(prefix) :].split(": ", 1)[1]


def at(value: JsonValue, *path: str | int) -> JsonValue:
    """`value` followed along `path`, each step checked."""
    for step in path:
        if isinstance(step, int):
            assert isinstance(value, list), value
            value = value[step]
        else:
            assert isinstance(value, dict), value
            value = value[step]
    return value


def listed(value: JsonValue, *path: str | int) -> list[JsonValue]:
    """The list at `path`, checked to be one."""
    found = at(value, *path)
    assert isinstance(found, list), found
    return found


async def create(client: httpx.AsyncClient, **fields: JsonValue) -> dict[str, JsonValue]:
    """An issue made with `issueCreate`, answered with what a tracker client reads back."""
    query = (
        "mutation($input: IssueCreateInput!) { issueCreate(input: $input) { success issue { id identifier number "
        "title description priority priorityLabel url createdAt updatedAt state { name type } team { key } } } }"
    )
    made = data(await post(client, query, {"input": {"teamId": SURVEY, **fields}}))
    issue = at(made, "issueCreate", "issue")
    assert at(made, "issueCreate", "success") is True
    assert isinstance(issue, dict)
    return issue
