"""A seeded Azure DevOps organization behind the real proxy, over TLS: a client reaches `dev.azure.com`,
`vssps.dev.azure.com` and `vsaex.dev.azure.com` exactly as it would in production, with no base URL changed."""

from __future__ import annotations

import base64
import json
import ssl
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from minutehand.adapters.providers.azure_devops.manifest import MANIFEST
from minutehand.adapters.providers.azure_devops.provider import AzureDevOpsProvider, build
from minutehand.adapters.providers.azure_devops.seed import user_id
from minutehand.adapters.providers.azure_devops.state import AdoWorld
from minutehand.adapters.proxy.policy import Routing
from minutehand.adapters.proxy.registry import Registry
from minutehand.adapters.proxy.server import Proxy
from minutehand.adapters.store.sqlite import SqliteStore
from minutehand.application.run_clock import RunClock
from minutehand.domain.scenario import Scenario

START = datetime(2026, 8, 24, 10, 50, 3, tzinfo=UTC)
ORG = "lanternworks"
CORE = f"https://dev.azure.com/{ORG}"
GRAPH = f"https://vssps.dev.azure.com/{ORG}"
VSAEX = f"https://vsaex.dev.azure.com/{ORG}"
V = "api-version=7.1"
PREVIEW = "api-version=7.1-preview.4"
AGENT_EMAIL = "agent@lanternworks.example"
AGENT_PAT = "agent-pat-7f3a"
IRIS_PAT = "iris-pat-1c2d"

AGENT = user_id(ORG, AGENT_EMAIL)
IRIS = user_id(ORG, "iris@example.com")
TOMAS = user_id(ORG, "tomas@example.com")
NOOR = user_id(ORG, "noor@example.com")

ADO_SEED: dict[str, Any] = {
    "organization": ORG,
    "agent_name": "Lantern Agent",
    "agent_email": AGENT_EMAIL,
    "users": [
        {"key": "noor", "guest": True, "access_level": "stakeholder"},
        {"key": "contractor", "name": "Casey Contractor", "email": "casey@outside.example", "guest": True},
    ],
    "credentials": [{"account": "agent", "pat": AGENT_PAT}, {"account": "iris", "pat": IRIS_PAT}],
    "projects": [
        {
            "name": "Launch",
            "description": "Everything for the launch",
            "process": "Agile",
            "iterations": [
                {"name": "Sprint 1", "starts": "-P14D", "lasts": "P13D"},
                {"name": "Sprint 2", "starts": "-P1D", "lasts": "P13D"},
            ],
            "teams": [{"name": "Launch Crew", "members": ["iris", "tomas"], "admins": ["iris"],
                       "iterations": ["Sprint 2"]}],
        },
        {"name": "Field Ops", "process": "Scrum", "members": ["iris"]},
        {"name": "Basics", "process": "Basic"},
    ],
    "work_items": [
        {"ticket": "notes", "type": "User Story", "priority": 1, "estimate": 5, "target_date": "2026-08-28",
         "iteration": "Sprint 2", "comments": [{"by": "agent", "text": "I will draft the outline.", "at": "PT1H"}]},
        {"ticket": "venue", "type": "Task"},
        {"ticket": "chairs", "type": "Task", "remaining_work": 6, "target_after": "P3D", "parent": "notes", "predecessors": ["venue", "notes"]},
        {"ticket": "kits", "priority": 3, "estimate": 8, "tags": ["Demo kit", "hardware"]},
    ],
    "rate_limits": [{"method": "POST", "path": "/Basics/_apis/wit/workItems/", "times": 1, "retry_after": 7,
                     "resource": "WorkItemTracking", "namespace": "00000000-0000-0000-0000-000000000000"}],
}  # fmt: skip

SCENARIO = Scenario.model_validate(
    {
        "name": "launch_checklist",
        "goal": "Every launch task has an owner and is closed out.",
        "owner": "iris",
        "starts_at": START,
        "people": [
            {"key": "iris", "name": "Iris Calder", "email": "iris@example.com"},
            {"key": "tomas", "name": "Tomas Brandt", "email": "tomas@example.com"},
            {"key": "noor", "name": "Noor Halvorsen", "email": "noor@example.com"},
        ],
        "tickets": [
            {"key": "notes", "provider": "azure_devops", "project": "Launch", "title": "Write the release notes",
             "assignee": "tomas", "labels": ["docs", "beta"], "body": "<div>Cover the new export.</div>",
             "comments": [{"by": "iris", "text": "Draft is in the shared folder."}]},
            {"key": "venue", "provider": "azure_devops", "project": "Launch", "title": "Book the venue",
             "assignee": "noor", "state": "done"},
            {"key": "chairs", "provider": "azure_devops", "project": "Launch", "title": "Order the chairs",
             "assignee": "tomas", "state": "started"},
            {"key": "kits", "provider": "azure_devops", "project": "Field Ops", "title": "Ship the demo kits"},
            {"provider": "azure_devops", "project": "Basics", "title": "Tidy the wiki"},
            {"provider": "jira", "project": "Launch", "title": "Not an Azure DevOps work item"},
        ],
        "provider_seeds": [{"provider": "azure_devops", "body": ADO_SEED}],
    }
)  # fmt: skip


def basic(pat: str) -> str:
    """A personal access token as Azure DevOps takes it: Basic, an empty user name and the token."""
    return "Basic " + base64.b64encode(f":{pat}".encode()).decode()


@dataclass
class Org:
    provider: AzureDevOpsProvider
    store: SqliteStore
    clock: RunClock
    http: httpx.AsyncClient
    """Signed in as the agent, with its personal access token."""
    proxy: Proxy

    @property
    def ado(self) -> AdoWorld:
        return AdoWorld(self.store)

    def seeded(self, position: int) -> int:
        """The id of the work item seeded from the scenario's `position`-th ticket."""
        return next(i.id for i in self.ado.every_item() if i.seededFrom == position)

    def client(self, authorization: str | None) -> httpx.AsyncClient:
        """Another client through the same proxy, with its own Authorization (or none)."""
        headers = {"Accept": "application/json"}
        if authorization is not None:
            headers["Authorization"] = authorization
        return httpx.AsyncClient(
            proxy=self.proxy.url,
            verify=ssl.create_default_context(cafile=str(self.proxy.ca_cert)),
            trust_env=False,
            headers=headers,
            timeout=30,
        )


@pytest.fixture
async def org(tmp_path: Path) -> AsyncIterator[Org]:
    clock = RunClock(START)
    store = SqliteStore(tmp_path / "world.db", "root", clock)
    provider = build()
    provider.seed(SCENARIO, store)
    registry = Registry()
    registry.register(MANIFEST, lambda: provider)
    try:
        async with Proxy(Routing(registry), store, clock, confdir=tmp_path / "ca") as proxy:
            found = Org(provider=provider, store=store, clock=clock, http=httpx.AsyncClient(), proxy=proxy)
            async with found.client(basic(AGENT_PAT)) as http:
                found.http = http
                yield found
    finally:
        store.close()


def ok(response: httpx.Response, status: int = 200) -> Any:
    assert response.status_code == status, f"{response.request.method} {response.request.url}: {response.text}"
    return response.json() if response.content else None


def refused(response: httpx.Response, status: int) -> dict[str, Any]:
    """Azure DevOps' error body, its keys exactly those recorded."""
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"$id", "innerException", "message", "typeName", "typeKey", "errorCode", "eventId"}, body
    return body


def patch(*operations: dict[str, Any]) -> dict[str, Any]:
    """Keyword arguments for a JSON Patch body, with its media type."""
    return {
        "content": json.dumps(list(operations)).encode(),
        "headers": {"Content-Type": "application/json-patch+json"},
    }


async def wiql(org: Org, query: str, *, project: str | None = "Launch", top: int | None = None) -> httpx.Response:
    where = f"{CORE}/{project}" if project is not None else CORE
    suffix = f"&$top={top}" if top is not None else ""
    return await org.http.post(f"{where}/_apis/wit/wiql?{V}{suffix}", json={"query": query})
