"""Facts about how Linear answers, each pinned over the provider's ASGI app as the proxy serves it. A docstring says
where the claim comes from: DOCUMENTED, with the page or the schema's own description (`surface.SCHEMA_URL`), or
OBSERVED, with the public recording of api.linear.app that holds the real answer. `CLAIMS.md` beside the provider maps
each claim to the test that holds it."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import httpx
from pydantic import JsonValue

from minutehand.adapters.providers.linear import state, wire
from minutehand.adapters.providers.linear.provider import build
from minutehand.adapters.store.sqlite import SqliteStore
from minutehand.application.run_clock import RunClock
from minutehand.domain.scenario import ProviderSeed
from tests.providers.linear.linear_workspace import (
    AGENT,
    BUG,
    DOCS,
    FEATURE,
    INTAKE,
    IRIS,
    KEY,
    NOOR,
    OPS,
    SCENARIO,
    SEED,
    SILT,
    START,
    SURVEY,
    TIDE,
    TOMAS,
    TYPE,
    Workspace,
    answer,
    at,
    client_for,
    create,
    data,
    errors,
    listed,
    post,
    unserved,
)

ISSUE = "{ id identifier title }"


async def _issue_id(client: httpx.AsyncClient, identifier: str) -> str:
    found = at(data(await post(client, f'{{ issue(id: "{identifier}") {{ id }} }}')), "issue", "id")
    assert isinstance(found, str)
    return found


# --------------------------------------------------------------------------- credentials and the envelope


async def test_a_key_nobody_seeded_and_no_key_at_all_act_as_the_agent(workspace: Workspace) -> None:
    """Minutehand's own: authentication is out of scope. What Linear answers instead is recorded in CLAIMS.md."""
    for authorization in ("lin_api_nobody_seeded", None, "Bearer nope"):
        async with client_for(workspace, authorization) as c:
            assert at(data(await post(c, "{ viewer { id isMe } }")), "viewer") == {"id": AGENT, "isMe": True}


async def test_a_seeded_key_acts_as_its_user_sent_bare_or_after_bearer(workspace: Workspace) -> None:
    """DOCUMENTED: a personal API key is sent as "Authorization: <API_KEY>", an OAuth token as "Authorization: Bearer
    <ACCESS_TOKEN>" (https://linear.app/developers/graphql)."""
    for authorization in (KEY, f"Bearer {KEY}"):
        async with client_for(workspace, authorization) as c:
            assert at(data(await post(c, "{ viewer { id email } }")), "viewer") == {
                "id": IRIS,
                "email": "iris@example.com",
            }


async def test_every_answer_is_json_in_utf8_ending_in_a_newline(client: httpx.AsyncClient) -> None:
    """OBSERVED: `content-type: application/json; charset=utf-8` and a body ending in `\\n`
    (https://github.com/brekkylab/backlot/issues/372, section 6)."""
    answered = await post(client, "{ viewer { id } }")
    assert answered.headers["content-type"] == "application/json; charset=utf-8"
    assert answered.text.endswith("}\n")
    assert answered.text == f'{{"data":{{"viewer":{{"id":"{AGENT}"}}}}}}\n'


async def test_a_float_holding_a_whole_number_is_written_as_an_integer(client: httpx.AsyncClient) -> None:
    """OBSERVED: "`"number":22`, `"priority":0` and `"position":0`" as JSON integers
    (https://github.com/brekkylab/backlot/issues/981)."""
    answered = await post(client, '{ issue(id: "SUR-3") { number priority } }')
    assert answered.text == '{"data":{"issue":{"number":3,"priority":0}}}\n'


async def test_an_empty_body_a_batch_and_a_missing_query_are_refused_in_apollos_words(
    client: httpx.AsyncClient,
) -> None:
    """OBSERVED (https://github.com/brekkylab/backlot/issues/372, section 4)."""
    empty = errors(await client.post("/graphql", json={}), 400)
    assert at(empty, 0, "message") == "POST body missing, invalid Content-Type, or JSON object has no keys."
    assert at(empty, 0, "extensions", "code") == "BAD_REQUEST"
    batch = errors(await client.post("/graphql", json=[{"query": "{ viewer { id } }"}]), 400)
    assert at(batch, 0, "message") == "Operation batching disabled."
    blank = errors(await client.post("/graphql", json={"query": ""}), 400)
    assert at(blank, 0, "message") == (
        "GraphQL operations must contain a non-empty `query` or a `persistedQuery` extension."
    )
    assert at(blank, 0, "extensions") == {
        "http": {"status": 400, "headers": {}},
        "code": "INVALID_INPUT",
        "type": "invalid input",
        "userError": True,
    }
    number = errors(await client.post("/graphql", json={"query": 5}), 400)
    assert at(number, 0, "message") == "GraphQL queries must be strings."


async def test_a_document_ending_where_a_name_is_expected_is_the_parse_error(client: httpx.AsyncClient) -> None:
    """OBSERVED: `{` is 400 "Syntax Error: Expected Name, found <EOF>." with GRAPHQL_PARSE_FAILED
    (https://github.com/brekkylab/backlot/issues/372, section 4)."""
    found = errors(await post(client, "{"), 400)
    assert found == [
        {
            "message": "Syntax Error: Expected Name, found <EOF>.",
            "locations": [{"line": 1, "column": 2}],
            "extensions": {
                "http": {"status": 400, "headers": {}},
                "code": "GRAPHQL_PARSE_FAILED",
                "type": "graphql error",
                "userError": True,
            },
        }
    ]


async def test_a_declared_variable_no_field_uses_is_refused_never_used(client: httpx.AsyncClient) -> None:
    """OBSERVED: `query($n: Int!) { __typename }` is 400 `Variable "$n" is never used.`, GRAPHQL_VALIDATION_FAILED
    (https://github.com/brekkylab/backlot/issues/372, section 4)."""
    found = errors(await post(client, "query($n: Int!) { viewer { id } }", {"n": 1}), 400)
    assert at(found, 0, "message") == 'Variable "$n" is never used.'
    assert at(found, 0, "extensions", "code") == "GRAPHQL_VALIDATION_FAILED"


async def test_named_fragments_and_a_chosen_operation_are_answered(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: a named fragment spread is the inline fragment it names (https://spec.graphql.org/October2021/
    #sec-Fragments); `operationName` picks the operation to run."""
    query = (
        'query Other { viewer { id } } query Mine { issue(id: "SUR-1") { ...Bits } } '
        "fragment Bits on Issue { identifier title }"
    )
    answered = data(await client.post("/graphql", json={"query": query, "operationName": "Mine"}))
    assert answered == {"issue": {"identifier": "SUR-1", "title": "Sound the north channel"}}


# --------------------------------------------------------------------------- reads


async def test_an_issue_is_found_by_its_uuid_its_identifier_and_its_uuid_upper_cased(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: `issue(id:)` takes an "Issue UUID or identifier, such as ENG-123" (the schema). OBSERVED: an
    upper-case UUID resolves as the UUID does (https://github.com/brekkylab/backlot/issues/1530)."""
    made = await _issue_id(client, "SUR-1")
    for named in (made, "SUR-1", made.upper()):
        assert at(data(await post(client, f'{{ issue(id: "{named}") {ISSUE} }}')), "issue") == {
            "id": made,
            "identifier": "SUR-1",
            "title": "Sound the north channel",
        }


async def test_an_issue_a_team_and_a_user_naming_nothing_are_entity_not_found_with_data_null(
    client: httpx.AsyncClient,
) -> None:
    """OBSERVED: 200, `data: null`, "Entity not found: Issue" with `type: "invalid input"`, `code: INPUT_ERROR`,
    `statusCode: 400`, `userError: true`, "Could not find referenced Issue."; `team(id: "ZZZ")` and `user(id:
    "nope")` the same with Team and User (https://github.com/brekkylab/backlot/issues/372, section 4)."""
    for root, kind in (("issue", "Issue"), ("team", "Team"), ("user", "User")):
        answered = answer(await post(client, f'{{ {root}(id: "00000000-0000-0000-0000-000000000000") {{ id }} }}'))
        assert list(answered) == ["errors", "data"] and answered["data"] is None
        assert answered["errors"] == [
            {
                "message": f"Entity not found: {kind}",
                "path": [root],
                "locations": [{"line": 1, "column": 3}],
                "extensions": {
                    "type": "invalid input",
                    "code": "INPUT_ERROR",
                    "statusCode": 400,
                    "userError": True,
                    "userPresentableMessage": f"Could not find referenced {kind}.",
                },
            }
        ]


async def test_user_me_is_the_caller(workspace: Workspace) -> None:
    """DOCUMENTED: `query WhoAmI { user(id: "me") { name } }` (https://linear.app/developers/rate-limiting)."""
    async with client_for(workspace, KEY) as c:
        assert at(data(await post(c, '{ user(id: "me") { id name } }')), "user") == {"id": IRIS, "name": "Iris Calder"}


async def test_a_users_title_and_whether_it_is_an_app_are_as_seeded(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: `User.title` "The user's job title."; `User.app` "Whether this account represents an installed
    application rather than a person." (the schema)."""
    found = data(await post(client, "{ users { nodes { name title app } } }"))
    held = {str(at(u, "name")): (at(u, "title"), at(u, "app")) for u in listed(found, "users", "nodes")}
    assert held["Iris Calder"] == ("Hydrographer", False)
    assert held["Tide Bot"] == (None, True)
    assert held["Tomas Brandt"] == (None, False)


async def test_a_display_name_is_the_email_local_part_unless_the_seed_gives_one(client: httpx.AsyncClient) -> None:
    """OBSERVED: "`viewer.displayName` equals the caller's email local part"
    (https://github.com/brekkylab/backlot/issues/569)."""
    named = at(data(await post(client, f'{{ user(id: "{TOMAS}") {{ displayName }} }}')), "user", "displayName")
    assert named == "tomas"


async def test_a_page_is_newest_first_and_a_last_page_is_served_last_one_first(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: "Results are newest first with `first` and oldest first with `last`" (`Query.issues.orderBy`, the
    schema). OBSERVED: a `last:` page is the last nodes "the last one first", its `startCursor` the id of the node
    served first and `endCursor` of the one served last (https://github.com/brekkylab/backlot/issues/471); the flag
    for the other direction is false (https://github.com/brekkylab/backlot/issues/914)."""
    shape = "{ nodes { identifier } pageInfo { hasNextPage hasPreviousPage startCursor endCursor } }"
    first = at(data(await post(client, f"{{ issues(first: 2) {shape} }}")), "issues")
    assert at(first, "nodes") == [{"identifier": "INT-1"}, {"identifier": "SUR-3"}]
    assert at(first, "pageInfo", "hasNextPage") is True and at(first, "pageInfo", "hasPreviousPage") is False
    cursor = at(first, "pageInfo", "endCursor")
    assert cursor == await _issue_id(client, "SUR-3")
    after = at(data(await post(client, f'{{ issues(first: 2, after: "{cursor}") {shape} }}')), "issues")
    assert at(after, "nodes") == [{"identifier": "SUR-2"}, {"identifier": "SUR-1"}]
    assert at(after, "pageInfo", "hasNextPage") is False and at(after, "pageInfo", "hasPreviousPage") is False
    last = at(data(await post(client, f"{{ issues(last: 2) {shape} }}")), "issues")
    assert at(last, "nodes") == [{"identifier": "SUR-1"}, {"identifier": "SUR-2"}]
    assert at(last, "pageInfo", "startCursor") == await _issue_id(client, "SUR-1")
    assert at(last, "pageInfo", "hasPreviousPage") is True and at(last, "pageInfo", "hasNextPage") is False


async def test_a_page_size_outside_1_to_250_is_refused_as_an_argument_validation_error(
    client: httpx.AsyncClient,
) -> None:
    """OBSERVED (https://github.com/brekkylab/backlot/issues/370, section 1)."""
    answered = answer(await post(client, "{ issues(first: 0) { nodes { id } } }"))
    assert answered == {
        "errors": [
            {
                "message": "Argument Validation Error",
                "path": ["issues"],
                "locations": [{"line": 1, "column": 3}],
                "extensions": {
                    "code": "INVALID_INPUT",
                    "validationErrors": [
                        {
                            "target": {"first": 0},
                            "value": 0,
                            "property": "first",
                            "children": [],
                            "constraints": {"min": "first must not be less than 1"},
                        }
                    ],
                    "type": "invalid input",
                    "userError": True,
                    "userPresentableMessage": "first must not be less than 1.",
                },
            }
        ],
        "data": None,
    }
    big = at(answer(await post(client, "{ users(first: 251) { nodes { id } } }")), "errors", 0)
    assert at(big, "extensions", "validationErrors", 0, "constraints") == {"max": "first must not be greater than 250"}


async def test_a_cursor_alone_or_first_with_last_is_refused_naming_each_constraint(client: httpx.AsyncClient) -> None:
    """OBSERVED (https://github.com/brekkylab/backlot/issues/370, section 2)."""
    alone = at(answer(await post(client, '{ issues(after: "bogus") { nodes { id } } }')), "errors", 0)
    assert at(alone, "extensions", "validationErrors", 0, "constraints") == {
        "customValidation": "after is not a valid pagination cursor identifier",
        "CannotUseWithoutAny": "after cannot be used without at least one of first.",
    }
    both = at(answer(await post(client, "{ issues(first: 1, last: 1) { nodes { id } } }")), "errors", 0)
    assert [at(e, "constraints") for e in listed(both, "extensions", "validationErrors")] == [
        {"CannotUseWith": "first cannot be used with before, last."},
        {"CannotUseWith": "last cannot be used with after, first."},
    ]


async def test_an_id_filter_that_is_no_uuid_is_refused_at_each_level_it_sits_at(client: httpx.AsyncClient) -> None:
    """OBSERVED (https://github.com/brekkylab/backlot/issues/370, section 3)."""
    found = at(answer(await post(client, '{ issues(filter: { assignee: { id: { eq: "nope" } } }) { nodes { id } } }')),
               "errors", 0)  # fmt: skip
    assert at(found, "extensions") == {
        "code": "INVALID_INPUT",
        "validationErrors": [
            {
                "target": {"assignee": {"id": {"eq": "nope"}}},
                "value": {"id": {"eq": "nope"}},
                "property": "assignee",
                "children": [
                    {
                        "target": {"id": {"eq": "nope"}},
                        "value": {"eq": "nope"},
                        "property": "id",
                        "children": [
                            {
                                "target": {"eq": "nope"},
                                "value": "nope",
                                "property": "eq",
                                "children": [],
                                "constraints": {"isUuid": "eq must be a UUID"},
                            }
                        ],
                    }
                ],
            }
        ],
        "type": "invalid input",
        "userError": True,
    }


async def test_a_refused_argument_answers_ahead_of_any_lookup(client: httpx.AsyncClient) -> None:
    """OBSERVED: "`data: null` and the argument refusal alone, at the later field"
    (https://github.com/brekkylab/backlot/issues/1067)."""
    query = '{ issue(id: "00000000-0000-0000-0000-000000000000") { id } issues(first: 0) { nodes { id } } }'
    found = errors(await post(client, query))
    assert [at(e, "message") for e in found] == ["Argument Validation Error"]


async def test_a_string_operator_matches_the_case_as_written_unless_it_ignores_case(client: httpx.AsyncClient) -> None:
    """OBSERVED: `contains: "BACKLOT"` finds nothing where the stored text is lower-case, `containsIgnoreCase` finds
    both (https://github.com/brekkylab/backlot/issues/1529)."""

    async def titles(condition: str) -> JsonValue:
        found = data(await post(client, f"{{ issues(filter: {{ title: {condition} }}) {{ nodes {{ identifier }} }} }}"))
        return at(found, "issues", "nodes")

    assert await titles('{ contains: "NORTH" }') == []
    assert await titles('{ containsIgnoreCase: "NORTH" }') == [{"identifier": "SUR-1"}]
    assert await titles('{ startsWith: "Sound" }') == [{"identifier": "SUR-1"}]


async def test_or_takes_alternatives_while_the_other_conditions_still_hold(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: "Alternative conditions; the issue must match at least one. Other fields at this level must still
    match. An empty list adds no condition" (`IssueFilter.or`, the schema)."""
    query = (
        '{ issues(filter: { team: { key: { eq: "SUR" } }, or: [{ priority: { eq: 2 } }, { title: { contains: "sandbar" } }] })'
        " { nodes { identifier } } }"
    )
    assert at(data(await post(client, query)), "issues", "nodes") == [{"identifier": "SUR-2"}, {"identifier": "SUR-1"}]
    empty = '{ issues(filter: { team: { key: { eq: "INT" } }, or: [] }) { nodes { identifier } } }'
    assert at(data(await post(client, empty)), "issues", "nodes") == [{"identifier": "INT-1"}]


async def test_a_label_filter_matches_when_some_label_does_or_every_label_does(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: "For many-to-many fields like labels, the default matches items with at least one matching label";
    `every` "Requires all assigned labels to match" (https://linear.app/developers/filtering, the schema)."""
    some = '{ issues(filter: { labels: { name: { eq: "silt" } } }) { nodes { identifier } } }'
    assert at(data(await post(client, some)), "issues", "nodes") == [{"identifier": "SUR-1"}]
    every = '{ issues(filter: { labels: { every: { name: { eq: "tide" } } } }) { nodes { identifier } } }'
    assert at(data(await post(client, every)), "issues", "nodes") == []


async def test_a_date_condition_may_be_a_duration_from_now(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: "Inputs also accept ISO 8601 durations relative to the request time" (`DateTime`, the schema);
    "`P2W` ... for within the next two weeks" (https://linear.app/developers/filtering)."""
    due = '{ issues(filter: { dueDate: { lt: "P1W", gt: "-P1D" } }) { nodes { identifier } } }'
    assert at(data(await post(client, due)), "issues", "nodes") == [{"identifier": "SUR-1"}]


async def test_is_me_filters_by_the_caller(workspace: Workspace) -> None:
    """DOCUMENTED: `isMe`: "Use { eq: true } for the authenticated user" (`NullableUserFilter.isMe`, the schema)."""
    async with client_for(workspace, KEY) as c:
        mine = "{ issues(filter: { creator: { isMe: { eq: true } } }) { nodes { identifier } } }"
        assert len(listed(data(await post(c, mine)), "issues", "nodes")) == 4


# --------------------------------------------------------------------------- writes


async def test_a_created_issue_is_numbered_in_its_team_and_starts_in_its_first_backlog_state(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    """DOCUMENTED: "If an issue is created without a specified stateId ... the issue will be assigned to the team's
    first state in the Backlog workflow state category" (https://linear.app/developers/graphql); `identifier` is the
    team key and the number (`Issue.number`, the schema); `priorityLabel` "No priority" for 0 (`Issue.priority`)."""
    workspace.clock.jump(START + timedelta(hours=1))
    made = await create(client, title="Survey the east jetty")
    assert (made["identifier"], made["number"], made["priority"], made["priorityLabel"]) == (
        "SUR-4",
        4,
        0,
        "No priority",
    )
    assert made["state"] == {"name": "Backlog", "type": "backlog"}
    assert made["createdAt"] == made["updatedAt"] == wire.stamp(START + timedelta(hours=1))
    assert made["url"] == "https://linear.app/estuary/issue/SUR-4/survey-the-east-jetty"


async def test_an_issue_a_non_member_makes_in_a_triage_team_starts_in_triage(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: "When enabled, issues created by non-members or integrations are routed to a triage state"
    (`Team.triageEnabled`, the schema). The agent is no member of Intake."""
    made = await create(client, teamId=INTAKE, title="Log the buoy damage")
    assert made["state"] == {"name": "Triage", "type": "triage"}


async def test_an_update_keeps_what_it_omits_and_clears_what_it_sends_as_null(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: "Omitted fields keep their values" (`Mutation.issueUpdate`, the schema)."""
    query = (
        'mutation($input: IssueUpdateInput!) { issueUpdate(id: "SUR-1", input: $input) { success issue { '
        "title description assignee { id } priority } } }"
    )
    changed = data(await post(client, query, {"input": {"title": "Sound the north channel again"}}))
    assert at(changed, "issueUpdate", "issue") == {
        "title": "Sound the north channel again",
        "description": "Depths at **low** tide.",
        "assignee": {"id": TOMAS},
        "priority": 2,
    }
    cleared = data(await post(client, query, {"input": {"assigneeId": None, "description": None}}))
    assert at(cleared, "issueUpdate", "issue", "assignee") is None
    assert at(cleared, "issueUpdate", "issue", "description") is None


async def test_moving_an_issue_keeps_the_times_of_the_categories_it_enters(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    """DOCUMENTED: `startedAt` "Time the issue entered a started status. Cleared when moved back to triage, backlog,
    or an unstarted status"; `completedAt` "Time the issue entered a completed status" (the schema)."""
    started = state.state_id(SURVEY, "In Progress")
    todo = state.state_id(SURVEY, "Todo")
    query = (
        'mutation($s: String!) { issueUpdate(id: "SUR-2", input: { stateId: $s }) { issue { startedAt completedAt '
        "state { name } } } }"
    )
    workspace.clock.jump(START + timedelta(hours=2))
    moved = at(data(await post(client, query, {"s": started})), "issueUpdate", "issue")
    assert moved == {
        "startedAt": wire.stamp(START + timedelta(hours=2)),
        "completedAt": None,
        "state": {"name": "In Progress"},
    }
    back = at(data(await post(client, query, {"s": todo})), "issueUpdate", "issue")
    assert at(back, "startedAt") is None


async def test_a_label_is_added_and_removed_keeping_the_others(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: `issueAddLabel` "Add a label without replacing the issue's existing labels"; `issueRemoveLabel`
    "Remove one label while keeping the issue's other labels" (the schema)."""
    added = data(
        await post(client, f'mutation {{ issueAddLabel(id: "SUR-1", labelId: "{TIDE}") {{ issue {{ labelIds }} }} }}')
    )
    assert at(added, "issueAddLabel", "issue", "labelIds") == [SILT, TIDE]
    removed = data(
        await post(
            client, f'mutation {{ issueRemoveLabel(id: "SUR-1", labelId: "{SILT}") {{ issue {{ labelIds }} }} }}'
        )
    )
    assert at(removed, "issueRemoveLabel", "issue", "labelIds") == [TIDE]


async def test_a_deleted_issue_goes_to_the_trash_with_its_sub_issues_and_is_still_read_by_id(
    client: httpx.AsyncClient,
) -> None:
    """DOCUMENTED: `issueDelete` "Moves an issue to the trash and trashes its unarchived sub-issues"; "Trashed issues
    are also archived" (`Issue.trashed`); `issues` excludes archived ones "unless includeArchived is true";
    `issue(id:)` "Archived issues can also be returned" (the schema)."""
    deleted = data(
        await post(client, 'mutation { issueDelete(id: "SUR-1") { success entity { trashed archivedAt } } }')
    )
    assert at(deleted, "issueDelete", "entity", "trashed") is True
    live = data(await post(client, "{ issues { nodes { identifier } } }"))
    assert at(live, "issues", "nodes") == [{"identifier": "INT-1"}, {"identifier": "SUR-3"}]
    child = data(await post(client, '{ issue(id: "SUR-2") { trashed archivedAt } }'))
    assert at(child, "issue", "trashed") is True
    everything = data(await post(client, "{ issues(includeArchived: true) { nodes { identifier } } }"))
    assert len(listed(everything, "issues", "nodes")) == 4


async def test_a_comment_is_written_by_the_caller_as_sent(workspace: Workspace) -> None:
    """DOCUMENTED: "Creates a comment on one resource" (`Mutation.commentCreate`), "The Linear user who wrote the
    comment" (`Comment.user`), its body "as Markdown" (`Comment.body`, the schema)."""
    body = "Soundings  attached:\n\n- 4.2 m\n- *3.9* m"
    async with client_for(workspace, KEY) as c:
        query = "mutation($i: CommentCreateInput!) { commentCreate(input: $i) { comment { body user { id } issue { identifier } } } }"
        made = data(await post(c, query, {"i": {"issueId": "SUR-1", "body": body}}))
    assert at(made, "commentCreate", "comment") == {
        "body": body,
        "user": {"id": IRIS},
        "issue": {"identifier": "SUR-1"},
    }


async def test_a_relation_reuses_an_identical_one_and_replaces_a_conflicting_one(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: "replacing any conflicting relation between the pair and reusing an identical one"
    (`Mutation.issueRelationCreate`, the schema)."""
    first, second = await _issue_id(client, "SUR-1"), await _issue_id(client, "SUR-2")
    query = (
        'mutation($t: IssueRelationType!) { issueRelationCreate(input: { issueId: "'
        + first
        + '", relatedIssueId: "'
        + second
        + '", type: $t }) { issueRelation { id type } } }'
    )
    one = at(data(await post(client, query, {"t": "blocks"})), "issueRelationCreate", "issueRelation")
    again = at(data(await post(client, query, {"t": "blocks"})), "issueRelationCreate", "issueRelation")
    assert one == again
    related = at(data(await post(client, query, {"t": "related"})), "issueRelationCreate", "issueRelation", "type")
    assert related == "related"
    held = data(await post(client, '{ issue(id: "SUR-1") { relations { nodes { type } } } }'))
    assert at(held, "issue", "relations", "nodes") == [{"type": "related"}]


async def test_a_created_team_has_the_default_statuses_and_its_maker_as_a_member(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: "Creates a team with workflow states ... You become a member" (`Mutation.teamCreate`, the schema);
    the statuses are "Backlog, Todo, In Progress, Done, and Canceled" (https://linear.app/docs/configuring-workflows)."""
    query = (
        'mutation { teamCreate(input: { name: "Dredging", key: "DRG" }) { team { key states { nodes { name type } } '
        "members { nodes { id } } } } }"
    )
    team = at(data(await post(client, query)), "teamCreate", "team")
    assert at(team, "key") == "DRG"
    held = {(str(at(s, "name")), str(at(s, "type"))) for s in listed(team, "states", "nodes")}
    assert held == {
        ("Backlog", "backlog"),
        ("Todo", "unstarted"),
        ("In Progress", "started"),
        ("Done", "completed"),
        ("Canceled", "canceled"),
    }
    assert at(team, "members", "nodes") == [{"id": AGENT}]


async def test_a_membership_adds_a_user_to_a_team(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: "Adds a user to an active team" (`Mutation.teamMembershipCreate`, the schema)."""
    query = (
        f'mutation {{ teamMembershipCreate(input: {{ teamId: "{INTAKE}", userId: "{IRIS}" }}) '
        "{ teamMembership { user { id } team { key } } } }"
    )
    made = at(data(await post(client, query)), "teamMembershipCreate", "teamMembership")
    assert made == {"user": {"id": IRIS}, "team": {"key": "INT"}}
    members = data(await post(client, f'{{ team(id: "{INTAKE}") {{ members {{ nodes {{ id }} }} }} }}'))
    assert {str(at(m, "id")) for m in listed(members, "team", "members", "nodes")} == {NOOR, IRIS}


async def test_a_term_search_without_an_order_is_refused_by_name(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: "Results are ordered by relevance unless orderBy is supplied" and the search "combines text
    matching with relevance by meaning" (`Query.searchIssues`, the schema): relevance is not reproduced."""
    assert "relevance" in unserved(await post(client, '{ searchIssues(term: "sandbar") { nodes { id } } }'))
    found = data(
        await post(client, '{ searchIssues(term: "the SANDBAR", orderBy: createdAt) { nodes { identifier } } }')
    )
    assert at(found, "searchIssues", "nodes") == [{"identifier": "SUR-2"}]
    named = data(await post(client, '{ searchIssues(term: "INT-1", orderBy: createdAt) { nodes { identifier } } }'))
    assert at(named, "searchIssues", "nodes") == [{"identifier": "INT-1"}]


async def test_a_label_is_made_for_a_team_or_the_workspace(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: `issueLabelCreate` takes an `IssueLabelCreateInput`; "Workspace labels are identified by their team
    being null" (the schema)."""
    query = "mutation($i: IssueLabelCreateInput!) { issueLabelCreate(input: $i) { issueLabel { name team { key } } } }"
    team = data(await post(client, query, {"i": {"name": "Shoal", "teamId": SURVEY}}))
    assert at(team, "issueLabelCreate", "issueLabel") == {"name": "Shoal", "team": {"key": "SUR"}}
    workspace = data(await post(client, query, {"i": {"name": "Wreck"}}))
    assert at(workspace, "issueLabelCreate", "issueLabel") == {"name": "Wreck", "team": None}


# --------------------------------------------------------------------------- label groups


async def test_a_label_group_holds_its_child_labels(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: `isGroup` "Whether this is a group of child labels"; `children` "Child labels within this label
    group"; `parent` "The group containing this label. Null if the label is not in a group"; `groupType` "Null for
    regular labels; a group without an explicit type behaves as singleSelect" (`IssueLabel`, the schema)."""
    group = data(
        await post(client, f'{{ issueLabel(id: "{TYPE}") {{ isGroup groupType children {{ nodes {{ name }} }} }} }}')
    )
    assert at(group, "issueLabel", "isGroup") is True and at(group, "issueLabel", "groupType") is None
    assert sorted(str(at(n, "name")) for n in listed(group, "issueLabel", "children", "nodes")) == ["Bug", "Feature"]
    child = data(await post(client, f'{{ issueLabel(id: "{BUG}") {{ isGroup groupType parent {{ name }} }} }}'))
    assert at(child, "issueLabel") == {"isGroup": False, "groupType": None, "parent": {"name": "Type"}}
    area = data(await post(client, f'{{ issueLabel(id: "{state.label_id("Area")}") {{ groupType }} }}'))
    assert at(area, "issueLabel", "groupType") == "multiSelect"


async def test_issues_are_filtered_by_a_labels_group_and_labels_by_theirs(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: `IssueLabelFilter.parent`: "Conditions on the label group that contains this label. For example,
    parent: { id: { eq: "group-uuid" } } selects the group's child labels"; `isGroup` "Whether the label is a group"
    (the schema)."""
    typed = '{ issues(filter: { labels: { parent: { name: { eq: "Type" } } } }) { nodes { identifier } } }'
    assert at(data(await post(client, typed)), "issues", "nodes") == [{"identifier": "SUR-2"}]
    children = f'{{ issueLabels(filter: {{ parent: {{ id: {{ eq: "{TYPE}" }} }} }}) {{ nodes {{ name }} }} }}'
    found = data(await post(client, children))
    assert sorted(str(at(n, "name")) for n in listed(found, "issueLabels", "nodes")) == ["Bug", "Feature"]
    groups = "{ issueLabels(filter: { isGroup: { eq: true } }) { nodes { name } } }"
    found = data(await post(client, groups))
    assert sorted(str(at(n, "name")) for n in listed(found, "issueLabels", "nodes")) == ["Area", "Type"]


async def test_a_second_label_of_a_single_select_group_is_refused(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    """DOCUMENTED: "labels within groups are exclusive, so when applying labels to issues only one label from each
    group may be applied" (https://linear.app/changelog/2022-11-10-label-groups); "singleSelect permits one child
    label per issue" (`IssueLabel.groupType`). What the API answers to a second is not documented, so it is refused by
    name and nothing is written."""
    before = workspace.store.head()
    added = await post(client, f'mutation {{ issueAddLabel(id: "SUR-2", labelId: "{FEATURE}") {{ success }} }}')
    assert "a second label of the single-select label group 'Type'" in unserved(added)
    query = "mutation($i: IssueCreateInput!) { issueCreate(input: $i) { success } }"
    made = await post(client, query, {"i": {"teamId": SURVEY, "title": "Both", "labelIds": [BUG, FEATURE]}})
    assert "single-select label group 'Type'" in unserved(made)
    assert workspace.store.head() == before


async def test_a_multi_select_group_takes_several_labels_on_one_issue(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: "multiSelect permits several" (`IssueLabel.groupType`, the schema)."""
    made = await create(client, title="Dredge the berth", labelIds=[DOCS, OPS])
    read = data(await post(client, f'{{ issue(id: "{made["id"]}") {{ labelIds }} }}'))
    assert at(read, "issue", "labelIds") == [DOCS, OPS]


async def test_a_label_group_applied_to_an_issue_is_refused(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: "Groups cannot be applied directly to issues" (`IssueLabel.isGroup`, the schema); the API's words
    for it are not documented."""
    answered = await post(client, f'mutation {{ issueAddLabel(id: "SUR-1", labelId: "{TYPE}") {{ success }} }}')
    assert "a label group applied to an issue" in unserved(answered)


async def test_a_label_is_made_in_a_group_and_a_group_inside_a_group_is_refused(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: `IssueLabelCreateInput.parentId` "UUID of an existing label group. Groups cannot be nested inside
    other groups"; `isGroup` "Create a group to hold child labels" (the schema)."""
    query = (
        "mutation($i: IssueLabelCreateInput!) { issueLabelCreate(input: $i) { issueLabel { name isGroup "
        "parent { name } } } }"
    )
    child = data(await post(client, query, {"i": {"name": "Chore", "parentId": TYPE}}))
    assert at(child, "issueLabelCreate", "issueLabel") == {
        "name": "Chore",
        "isGroup": False,
        "parent": {"name": "Type"},
    }
    nested = await post(client, query, {"i": {"name": "Sub", "isGroup": True, "parentId": TYPE}})
    assert "a label group made inside another group" in unserved(nested)
    under_plain = await post(client, query, {"i": {"name": "Under", "parentId": state.label_id("silt")}})
    assert "a `parentId` naming no label group" in unserved(under_plain)


# --------------------------------------------------------------------------- owners, estimation, the viewer's membership


async def test_a_users_owner_says_whether_they_own_the_workspace(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: `User.owner`: "Whether the user is a workspace owner, which is the highest permission level" (the
    schema)."""
    found = data(await post(client, "{ users { nodes { name owner } } viewer { owner } }"))
    owners = {str(at(u, "name")): at(u, "owner") for u in listed(found, "users", "nodes")}
    assert (owners["Iris Calder"], owners["Tomas Brandt"], at(found, "viewer", "owner")) == (True, False, False)


async def test_a_teams_estimation_type_is_the_one_declared_and_refused_where_none_is(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: `Team.issueEstimationType`: "Must be one of "notUsed", "exponential", "fibonacci", "linear",
    "tShirt"" (the schema). Which a team has when nobody chose one is not documented, so a team the world gives none
    refuses the field by name."""
    declared = data(await post(client, f'{{ team(id: "{SURVEY}") {{ issueEstimationType }} }}'))
    assert at(declared, "team", "issueEstimationType") == "fibonacci"
    undeclared = await post(client, f'{{ team(id: "{INTAKE}") {{ issueEstimationType }} }}')
    assert "`Team.issueEstimationType`" in unserved(undeclared)
    made = data(
        await post(
            client,
            'mutation { teamCreate(input: { name: "Dredging", key: "DRG", issueEstimationType: "tShirt" }) '
            "{ team { issueEstimationType } } }",
        )
    )
    assert at(made, "teamCreate", "team", "issueEstimationType") == "tShirt"


async def test_the_viewers_membership_is_its_own_and_null_where_it_is_no_member(workspace: Workspace) -> None:
    """DOCUMENTED: `Team.viewerMembership`: "The viewer's membership in the team. Null when the viewer is not a
    member"; `TeamMembership.owner`: "Whether the user is an owner of the team" (the schema)."""
    query = "{ teams { nodes { key viewerMembership { owner user { id } } } } }"
    async with client_for(workspace, KEY) as iris:
        mine = {
            str(at(t, "key")): at(t, "viewerMembership")
            for t in listed(data(await post(iris, query)), "teams", "nodes")
        }
    assert mine["SUR"] == {"owner": True, "user": {"id": IRIS}}
    assert mine["INT"] is None
    async with client_for(workspace) as agent:
        theirs = {
            str(at(t, "key")): at(t, "viewerMembership")
            for t in listed(data(await post(agent, query)), "teams", "nodes")
        }
    assert theirs["SUR"] == {"owner": False, "user": {"id": AGENT}}
    assert theirs["INT"] is None


async def test_the_maker_of_a_team_owns_it_only_where_the_plan_has_team_owners(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    """DOCUMENTED: teamCreate: "The current user becomes a member and, for private teams or plans with team owners, an
    owner" (`TeamCreateInput`, the schema). A world that does not declare whether its plan has team owners refuses
    the maker's `owner` by name."""
    query = 'mutation { teamCreate(input: { name: "Dredging", key: "DRG" }) { team { viewerMembership { owner } } } }'
    assert "`TeamMembership.owner` of a `teamCreate` maker" in unserved(await post(client, query))
    seeded = {**SEED, "organization": {"name": "Estuary Works", "url_key": "estuary", "team_owners": True}}
    scenario = SCENARIO.model_copy(
        update={"provider_seeds": [ProviderSeed(provider="linear", body=json.dumps(seeded))]}
    )
    clock = RunClock(START)
    store = SqliteStore(tmp_path / "owners.db", "owners", clock)
    provider = build()
    provider.seed(scenario, store)
    try:
        async with client_for(Workspace(provider=provider, store=store, clock=clock)) as c:
            made = data(await post(c, query))
        assert at(made, "teamCreate", "team", "viewerMembership", "owner") is True
    finally:
        store.close()


# --------------------------------------------------------------------------- variables, sorting, null cursors


async def test_an_argument_bound_to_a_variable_not_supplied_has_no_value(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: "if hasValue is false ... no entry in coercedValues" for an argument whose variable the request
    does not supply (https://spec.graphql.org/October2021/#sec-Coercing-Field-Arguments): such an argument is absent,
    so one this fake does not serve is not asked for until its variable carries a value."""
    query = (
        "query($first: Int, $after: String, $filter: IssueFilter, $usort: [UserSortInput!]) { "
        "issues(first: $first, after: $after, filter: $filter) { nodes { identifier } } "
        "users(sort: $usort) { nodes { id } } }"
    )
    sent: dict[str, JsonValue] = {"first": 2, "filter": {"team": {"key": {"eq": "SUR"}}}}
    answered = data(await post(client, query, sent))
    assert at(answered, "issues", "nodes") == [{"identifier": "SUR-3"}, {"identifier": "SUR-2"}]
    assert unserved(await post(client, query, {**sent, "usort": []})) == "the argument `sort` of `Query.users`"


async def test_issues_sort_by_due_date_with_undated_ones_where_nulls_says(client: httpx.AsyncClient) -> None:
    """DOCUMENTED: `IssueSortInput.dueDate` "Sort by issue due date"; `DueDateSort.order` "The order for the
    individual sort" and `.nulls` "Whether nulls should be sorted first or last" (the schema). Issues of one due date
    keep this fake's own order, newest first: Linear documents none."""
    early = await create(client, title="Dredge the berth", dueDate="2026-08-25")
    late = await create(client, title="Paint the buoys", dueDate="2026-09-01")
    query = (
        'query($s: [IssueSortInput!]) { issues(filter: { team: { key: { eq: "SUR" } } }, sort: $s) '
        "{ nodes { identifier } } }"
    )

    async def order(rule: dict[str, JsonValue]) -> list[str]:
        found = data(await post(client, query, {"s": [{"dueDate": rule}]}))
        return [str(at(n, "identifier")) for n in listed(found, "issues", "nodes")]

    soonest = await order({"order": "Ascending", "nulls": "last"})
    assert soonest == [early["identifier"], "SUR-1", late["identifier"], "SUR-3", "SUR-2"]
    latest = await order({"order": "Descending", "nulls": "first"})
    assert latest == ["SUR-3", "SUR-2", late["identifier"], "SUR-1", early["identifier"]]
    by_priority = await post(client, query, {"s": [{"priority": {"order": "Ascending"}}]})
    assert unserved(by_priority) == "sorting issues by `priority`"


async def test_an_explicit_null_cursor_is_refused(workspace: Workspace, client: httpx.AsyncClient) -> None:
    """The recording of Linear's cursor refusal is of a string that is no cursor
    (https://github.com/brekkylab/backlot/issues/370); no source gives Linear's answer to `after: null`, so it is
    refused by name and nothing is read."""
    before = workspace.store.head()
    answered = await post(client, "{ issues(first: 1, after: null) { nodes { id } } }")
    assert "an explicit null `after` cursor" in unserved(answered)
    assert workspace.store.head() == before
