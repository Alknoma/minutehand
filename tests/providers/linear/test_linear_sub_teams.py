"""Linear's sub-teams, each fact pinned over the provider's ASGI app: a team under a parent
(https://linear.app/docs/sub-teams, and `Team.parent`, `TeamFilter.parent` and `.ancestors` in the pinned schema), and
the labels an issue in a sub-team may carry: "Issues in a sub-team can use labels scoped to the sub-team, its parent
team, or the workspace"."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from pydantic import JsonValue

from minutehand.adapters.providers.linear import state
from minutehand.adapters.providers.linear.provider import build
from minutehand.adapters.store.sqlite import SqliteStore
from minutehand.application.run_clock import RunClock
from minutehand.domain.scenario import Account, Person, ProviderSeed, Scenario, SeededTicket
from tests.providers.linear.linear_workspace import START, Workspace, at, client_for, data, listed, post, unserved

SEED: dict[str, JsonValue] = {
    "teams": [
        {"name": "Mobile", "key": "MOB", "members": ["iris", "tomas"]},
        {"name": "iOS", "key": "IOS", "parent": "Mobile", "members": ["iris", "gus"]},
        {"name": "Swift", "key": "SWF", "parent": "iOS", "members": ["iris"]},
        {"name": "Finance", "key": "FIN"},
    ],
    "labels": [
        {"name": "Type", "team": "Mobile", "group": True},
        {"name": "Bug", "team": "Mobile", "parent": "Type"},
        {"name": "Feature", "team": "Mobile", "parent": "Type"},
        {"name": "Platform", "team": "iOS"},
        {"name": "Ledger", "team": "Finance"},
        {"name": "Urgent"},
    ],
}
PEOPLE = [
    Person(key="iris", name="Iris Calder", email="iris@example.com"),
    Person(key="tomas", name="Tomas Brandt", email="tomas@example.com"),
    Person(key="gus", name="Gus Guest", email="gus@example.com", account=Account.GUEST),
]
TICKETS = [
    SeededTicket(provider="linear", project="iOS", title="Fix the login", labels=["Bug"]),
    SeededTicket(provider="linear", project="Swift", title="Port the views"),
]

MOBILE, IOS, FINANCE = state.team_id("Mobile"), state.team_id("iOS"), state.team_id("Finance")
BUG, FEATURE, LEDGER, URGENT = (state.label_id(n) for n in ("Bug", "Feature", "Ledger", "Urgent"))


def _scenario(seed: dict[str, JsonValue], tickets: list[SeededTicket] = TICKETS) -> Scenario:
    return Scenario(
        name="sub_teams",
        goal="Every mobile issue carries its type.",
        owner="iris",
        starts_at=START,
        people=PEOPLE,
        tickets=tickets,
        provider_seeds=[ProviderSeed(provider="linear", body=json.dumps(seed))],
    )


@pytest.fixture
def mobile(tmp_path: Path) -> Iterator[Workspace]:
    clock = RunClock(START)
    store = SqliteStore(tmp_path / "mobile.db", "mobile", clock)
    provider = build()
    provider.seed(_scenario(SEED), store)
    yield Workspace(provider=provider, store=store, clock=clock)
    store.close()


@pytest.fixture
async def agent(mobile: Workspace) -> AsyncIterator[httpx.AsyncClient]:
    async with client_for(mobile) as c:
        yield c


def _keys(found: JsonValue, *path: str) -> list[str]:
    return sorted(str(at(n, "key")) for n in listed(found, *path))


async def test_a_team_names_its_parent_and_filters_reach_its_ancestors(agent: httpx.AsyncClient) -> None:
    """DOCUMENTED: `Team.parent` "The team directly above this one in the hierarchy ... Null for a top-level team";
    `TeamFilter.parent` "Conditions on the immediate parent team. Use { null: true } to find top-level teams";
    `TeamFilter.ancestors` "Conditions on the parent team and all teams above it in the hierarchy. The team itself is
    excluded" (the schema)."""
    found = data(
        await post(
            agent, f'{{ team(id: "{IOS}") {{ parent {{ key }} }} top: team(id: "{MOBILE}") {{ parent {{ key }} }} }}'
        )
    )
    assert (at(found, "team", "parent"), at(found, "top", "parent")) == ({"key": "MOB"}, None)
    top = data(await post(agent, "{ teams(filter: { parent: { null: true } }) { nodes { key } } }"))
    assert _keys(top, "teams", "nodes") == ["FIN", "MOB"]
    under = data(
        await post(agent, '{ teams(filter: { ancestors: { some: { key: { eq: "MOB" } } } }) { nodes { key } } }')
    )
    assert _keys(under, "teams", "nodes") == ["IOS", "SWF"]


async def test_an_issue_in_a_sub_team_carries_its_parent_teams_labels(agent: httpx.AsyncClient) -> None:
    """DOCUMENTED: "Issues in a sub-team can use labels scoped to the sub-team, its parent team, or the workspace"
    (https://linear.app/docs/sub-teams)."""
    seeded = data(
        await post(agent, '{ issue(id: "IOS-1") { labels { nodes { name parent { name team { key } } } } } }')
    )
    assert at(seeded, "issue", "labels", "nodes") == [
        {"name": "Bug", "parent": {"name": "Type", "team": {"key": "MOB"}}}
    ]
    query = "mutation($i: IssueCreateInput!) { issueCreate(input: $i) { issue { labelIds } } }"
    made = data(
        await post(agent, query, {"i": {"teamId": IOS, "title": "Add the widget", "labelIds": [FEATURE, URGENT]}})
    )
    assert at(made, "issueCreate", "issue", "labelIds") == [FEATURE, URGENT]


async def test_the_labels_a_sub_team_may_use_are_listed_by_team_or_workspace(agent: httpx.AsyncClient) -> None:
    """DOCUMENTED: `IssueLabelFilter.team` "Use null: true for workspace labels, or a team ID to find labels scoped to
    that team"; `IDComparator.in` "Matches any value in the list" (the schema): a sub-team's labels, its parent's and
    the workspace's, in one listing."""
    query = (
        f'{{ issueLabels(filter: {{ or: [{{ team: {{ null: true }} }}, {{ team: {{ id: {{ in: ["{IOS}", "{MOBILE}"] }} }} }}] }}) '
        "{ nodes { name } } }"
    )
    found = data(await post(agent, query))
    names = sorted(str(at(n, "name")) for n in listed(found, "issueLabels", "nodes"))
    assert names == ["Bug", "Feature", "Platform", "Type", "Urgent"]


async def test_a_label_of_an_unrelated_team_on_a_sub_teams_issue_is_refused(
    mobile: Workspace, agent: httpx.AsyncClient
) -> None:
    """A label no source makes available to the issue's team: Linear's words for it are not documented, so it is
    refused by name and nothing is written."""
    before = mobile.store.head()
    answered = await post(agent, f'mutation {{ issueAddLabel(id: "IOS-1", labelId: "{LEDGER}") {{ success }} }}')
    assert "a label that is not available to the issue's team" in unserved(answered)
    assert mobile.store.head() == before


async def test_a_label_of_a_team_above_the_parent_is_refused(mobile: Workspace, agent: httpx.AsyncClient) -> None:
    """The page names the sub-team's parent, not the teams above it, so a grandparent's label is refused by name."""
    before = mobile.store.head()
    answered = await post(agent, f'mutation {{ issueAddLabel(id: "SWF-1", labelId: "{BUG}") {{ success }} }}')
    assert "a label of a team above the issue's team's parent" in unserved(answered)
    assert mobile.store.head() == before


async def test_no_label_here_is_inherited_from_another(agent: httpx.AsyncClient) -> None:
    """DOCUMENTED: `IssueLabel.inheritedFrom` "The original workspace or parent-team label that this label was
    inherited from. Null if the label is not inherited" (the schema). A sub-team uses its parent's label itself;
    copies are made only when a sub-team is un-nested ("anything actively used will be converted into independent
    copies", https://linear.app/docs/sub-teams), which this fake does not serve, so every label here is an original."""
    found = data(await post(agent, f'{{ issueLabel(id: "{BUG}") {{ inheritedFrom {{ id }} }} }}'))
    assert at(found, "issueLabel", "inheritedFrom") is None


def _refused(seed: dict[str, JsonValue], tmp_path: Path, tickets: list[SeededTicket] = TICKETS) -> str:
    store = SqliteStore(tmp_path / "refused.db", "refused", RunClock(START))
    try:
        with pytest.raises(ValueError) as refused:
            build().seed(_scenario(seed, tickets), store)
    finally:
        store.close()
    return str(refused.value)


def test_a_sub_team_member_missing_from_the_parent_is_refused_unless_a_guest(tmp_path: Path) -> None:
    """DOCUMENTED: "Members in a sub-team must also be members of the parent team. Guests are the exception to this
    and may belong to a sub-team but not its parent" (https://linear.app/docs/sub-teams). Gus, a guest, sits in iOS
    and not Mobile in the shared seed."""
    teams: list[JsonValue] = [{"name": "Mobile", "key": "MOB", "members": ["iris"]}, {"name": "iOS", "key": "IOS", "parent": "Mobile",
             "members": ["tomas"]}]  # fmt: skip
    assert "tomas is in the linear sub-team 'iOS' and not in its parent 'Mobile'" in _refused(
        {"teams": teams}, tmp_path, []
    )


def test_a_team_nested_past_five_levels_or_under_itself_is_refused(tmp_path: Path) -> None:
    """DOCUMENTED: "multi level sub-teams with up to 5 levels of nesting" (https://linear.app/docs/sub-teams)."""
    chain: list[JsonValue] = [{"name": "T0", "key": "TZ"}]
    for i in range(1, 6):
        chain.append({"name": f"T{i}", "key": f"T{i}", "parent": f"T{i - 1}"})
    assert "more than five levels deep" in _refused({"teams": chain}, tmp_path, [])
    loop: list[JsonValue] = [{"name": "A", "key": "AA", "parent": "B"}, {"name": "B", "key": "BB", "parent": "A"}]
    assert "sits under itself" in _refused({"teams": loop}, tmp_path, [])
