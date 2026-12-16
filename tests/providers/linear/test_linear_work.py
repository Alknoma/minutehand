"""People act on Linear issues through the transitions port: an issue assigned to someone is work they carry, ranked
by its priority and due on its due date, moved through its team's workflow states by name, held back by each issue
that blocks it until that one is finished."""

from __future__ import annotations

from datetime import date

import httpx

from minutehand.adapters.providers.linear.state import issue_ref
from minutehand.domain.scenario import TicketState
from minutehand.domain.transitions import COMMENT
from minutehand.domain.world import Actor
from tests.providers.linear.linear_workspace import SCENARIO, TOMAS, Workspace, at, data, post

TOMAS_PERSON = next(p for p in SCENARIO.people if p.key == "tomas")


async def test_an_assigned_unfinished_issue_is_work_ranked_by_priority_and_due_on_its_due_date(
    workspace: Workspace,
) -> None:
    """DOCUMENTED: `Issue.priority`: "0 = No priority, 1 = Urgent, 2 = High, 3 = Medium, 4 = Low"; `Issue.dueDate`:
    "Due date in YYYY-MM-DD format" (the schema). A finished issue is no work."""
    items = workspace.provider.items_for(TOMAS_PERSON, workspace.store)
    waiting = {w.state + ":" + w.shown.split("\n", 1)[0]: w for w in items}
    assert set(waiting) == {"Backlog:SUR-1 Sound the north channel", "Backlog:SUR-2 Chart the sandbar"}
    first = waiting["Backlog:SUR-1 Sound the north channel"]
    assert (first.work, first.rank, first.due) == (True, 1, date(2026, 8, 26))
    assert waiting["Backlog:SUR-2 Chart the sandbar"].rank is None


async def test_a_person_moves_an_issue_to_a_workflow_state_by_name_with_a_comment(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    """DOCUMENTED: `Issue.state`: "The issue's current status in its team's workflow. The status name is customizable;
    its type identifies the workflow category" (the schema)."""
    item = workspace.linear.issue_by_identifier("SUR-2")
    assert item is not None
    ref = issue_ref(item.id)
    offers = {o.name: o for o in workspace.provider.legal(ref, Actor.PERSON, TOMAS_PERSON, workspace.store)}
    assert {"Todo", "In Progress", "Done", "Canceled"} <= set(offers) and "Backlog" not in offers
    assert offers["In Progress"].means is TicketState.STARTED
    moved = await workspace.provider.apply(
        ref, "In Progress", Actor.PERSON, TOMAS_PERSON, '{"comment": "On it"}', workspace.store, workspace.clock
    )
    assert (moved.from_state, moved.to_state, moved.who) == ("Backlog", "In Progress", "tomas")
    read = data(await post(client, '{ issue(id: "SUR-2") { state { name } comments { nodes { body user { id } } } } }'))
    assert at(read, "issue", "state", "name") == "In Progress"
    assert at(read, "issue", "comments", "nodes") == [{"body": "On it", "user": {"id": TOMAS}}]
    assert COMMENT in {o.name for o in workspace.provider.legal(ref, Actor.PERSON, TOMAS_PERSON, workspace.store)}


async def test_an_issue_is_held_back_by_each_unfinished_issue_that_blocks_it(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    """DOCUMENTED: "For a blocks relation, the source issue blocks this issue" (`Issue.inverseRelations`, the
    schema)."""
    blocker = workspace.linear.issue_by_identifier("SUR-1")
    blocked = workspace.linear.issue_by_identifier("SUR-2")
    assert blocker is not None and blocked is not None
    query = (
        f'mutation {{ issueRelationCreate(input: {{ issueId: "{blocker.id}", relatedIssueId: "{blocked.id}", '
        "type: blocks }) { success } }"
    )
    data(await post(client, query))
    assert workspace.provider.holding(issue_ref(blocked.id), workspace.store) == [issue_ref(blocker.id)]
    await workspace.provider.apply(
        issue_ref(blocker.id), "Done", Actor.PERSON, TOMAS_PERSON, "{}", workspace.store, workspace.clock
    )
    assert workspace.provider.holding(issue_ref(blocked.id), workspace.store) == []


async def test_a_seeded_ticket_is_found_as_its_issue(workspace: Workspace) -> None:
    ticket = next(t for t in SCENARIO.tickets if t.title == "Chart the sandbar")
    found = workspace.linear.issue_by_identifier("SUR-2")
    assert found is not None
    assert workspace.provider.seeded(SCENARIO, ticket, workspace.store) == issue_ref(found.id)
