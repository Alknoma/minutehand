"""What the fake answers is what Linear answers: what the agent writes comes back as it was sent, every id and
timestamp is one Linear's form allows and the run assigns, and a case Linear's pages and recordings give no answer to
is refused by name and changes nothing. Each case pins one behaviour against `CLAIMS.md` beside the provider."""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import httpx

from minutehand.adapters.providers.linear import state, wire
from minutehand.adapters.providers.linear.provider import build
from minutehand.adapters.store.sqlite import SqliteStore
from minutehand.application.run_clock import RunClock
from tests.providers.linear.linear_workspace import (
    SCENARIO,
    START,
    SURVEY,
    Workspace,
    at,
    create,
    data,
    errors,
    listed,
    post,
    unserved,
)

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


async def test_what_the_agent_writes_comes_back_as_it_was_sent(client: httpx.AsyncClient) -> None:
    """The title, the description and a comment's body are the agent's words, kept byte for byte."""
    title = "  Re-survey\tthe  \u2018north\u2019 channel  "
    description = "Line one\n\n  <b>not markup</b> & **bold**\n- [ ] check the 🛟 buoys\n"
    made = await create(client, title=title, description=description)
    assert (made["title"], made["description"]) == (title, description)
    body = "  spaced   *and* `code`\n"
    query = "mutation($i: CommentCreateInput!) { commentCreate(input: $i) { comment { id body } } }"
    written = data(await post(client, query, {"i": {"issueId": made["identifier"], "body": body}}))
    assert at(written, "commentCreate", "comment", "body") == body
    query = f'{{ issue(id: "{made["id"]}") {{ title description comments {{ nodes {{ body }} }} }} }}'
    read = data(await post(client, query))
    assert at(read, "issue") == {"title": title, "description": description, "comments": {"nodes": [{"body": body}]}}


async def test_every_id_is_a_lower_case_uuid_and_a_seeded_one_is_the_same_in_every_world(
    workspace: Workspace, client: httpx.AsyncClient, tmp_path: Path
) -> None:
    """DOCUMENTED: `id` is "The resource's unique UUID" (the schema's `Issue.id`). A seeded id derives from the
    scenario's names, so a second world seeded from the same scenario holds the same ids."""
    made = await create(client, title="Mint one")
    seeded = await post(client, "{ issues { nodes { id } } teams { nodes { id } } users { nodes { id } } }")
    ids = [str(at(n, "id")) for root in ("issues", "teams", "users") for n in listed(data(seeded), root, "nodes")]
    assert all(_UUID.match(i) for i in [*ids, str(made["id"])])
    other = SqliteStore(tmp_path / "other.db", "other", RunClock(START))
    build().seed(SCENARIO, other)
    assert {t.id for t in state.LinearWorld(other).teams()} == {t.id for t in workspace.linear.teams()}
    seeded_issues = {i.id for i in workspace.linear.issues() if i.title != "Mint one"}
    assert {i.id for i in state.LinearWorld(other).issues()} == seeded_issues
    other.close()


async def test_every_timestamp_is_the_runs_clock_in_linears_form(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    """DOCUMENTED: `DateTime` is "An ISO 8601 timestamp string, returned in UTC, such as `2026-11-06T14:30:00.000Z`"
    (the schema)."""
    later = START + timedelta(days=3, minutes=7)
    workspace.clock.jump(later)
    made = await create(client, title="Stamp me")
    assert made["createdAt"] == wire.stamp(later) == "2026-08-27T10:57:03.250Z"
    assert _STAMP.match(str(made["updatedAt"]))


async def test_a_mutation_naming_an_issue_the_world_does_not_hold_is_refused(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    """Linear's answer to an update of an issue it does not hold is not recorded, so it is refused by name."""
    before = workspace.store.head()
    answered = await post(client, 'mutation { issueUpdate(id: "SUR-999", input: { title: "x" }) { success } }')
    assert "an issue the world does not hold" in unserved(answered)
    assert workspace.store.head() == before


async def test_an_input_key_linear_has_and_this_fake_does_not_act_on_is_refused(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    before = workspace.store.head()
    answered = await post(
        client,
        "mutation($i: IssueCreateInput!) { issueCreate(input: $i) { success } }",
        {"i": {"teamId": SURVEY, "title": "x", "projectId": "00000000-0000-0000-0000-000000000000"}},
    )
    assert unserved(answered) == "`projectId` in a IssueCreateInput"
    assert workspace.store.head() == before


async def test_introspection_and_directives_are_refused(client: httpx.AsyncClient) -> None:
    assert unserved(await post(client, "{ __schema { queryType { name } } }")) == "introspection (`__schema`)"
    assert "directive" in unserved(await post(client, "{ viewer @include(if: true) { id } }"))


async def test_a_body_that_is_not_json_is_refused(client: httpx.AsyncClient) -> None:
    """OBSERVED: Linear answers it `{"error": ...}` in its JavaScript engine's words for where the JSON broke
    (https://github.com/brekkylab/backlot/issues/372), which this fake does not reproduce."""
    answered = await client.post("/graphql", content=b"{", headers={"content-type": "application/json"})
    assert "a request body that is not JSON" in unserved(answered)


async def test_a_color_the_world_does_not_declare_is_refused(client: httpx.AsyncClient) -> None:
    """A status's color is Linear's choice when nobody gave one; this fake does not know it."""
    answered = await post(client, f'{{ workflowState(id: "{state.state_id(SURVEY, "Todo")}") {{ name color }} }}')
    assert unserved(answered) == "`WorkflowState.color` of a state whose color the world does not declare"
    label = data(await post(client, f'{{ issueLabel(id: "{state.label_id("silt")}") {{ color }} }}'))
    assert at(label, "issueLabel", "color") == "#4ea7fc"


async def test_deleting_an_issue_for_good_and_a_duplicate_relation_are_refused(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    before = workspace.store.head()
    gone = await post(client, 'mutation { issueDelete(id: "SUR-3", permanentlyDelete: true) { success } }')
    assert unserved(gone) == "`issueDelete` with `permanentlyDelete`"
    first = workspace.linear.issue_by_identifier("SUR-1")
    second = workspace.linear.issue_by_identifier("SUR-2")
    assert first is not None and second is not None
    query = (
        f'mutation {{ issueRelationCreate(input: {{ issueId: "{first.id}", relatedIssueId: "{second.id}", '
        "type: duplicate }) { success } }"
    )
    assert unserved(await post(client, query)) == "`issueRelationCreate` of type `duplicate`"
    assert workspace.store.head() == before


async def test_another_path_or_method_is_refused(client: httpx.AsyncClient) -> None:
    """Linear answers these in Express's and Apollo's own pages (https://github.com/brekkylab/backlot/issues/372,
    section 5), which this fake does not reproduce."""
    assert "Linear answers only POST /graphql" in unserved(await client.get("/graphql"))
    assert "Linear answers only POST /graphql" in unserved(await client.post("/nosuch", json={}))


async def test_several_validation_errors_at_once_are_refused(client: httpx.AsyncClient) -> None:
    """One validation error is answered in Linear's words; Linear's order for several is not recorded."""
    assert errors(await post(client, "{ qqqqzzzz }"), 400)
    assert "fails validation more than once" in unserved(await post(client, "{ qqqqzzzz xxxxkkkk }"))
