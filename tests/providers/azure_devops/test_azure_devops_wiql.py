"""WIQL (`POST _apis/wit/wiql`), read as the WIQL syntax and query-operator pages describe it, and refused by name
wherever those pages leave the answer unsaid (`search.py`)."""

from __future__ import annotations

import pytest

from tests.providers.azure_devops.ado_org import CORE, Org, V, ok, refused, wiql

NOTES, VENUE, CHAIRS, KITS, WIKI = range(5)


def ids(answer: dict[str, object]) -> list[int]:
    found = answer["workItems"]
    assert isinstance(found, list)
    return [w["id"] for w in found]


async def test_a_flat_query_answers_its_ids_columns_and_sort_as_the_example_shows(org: Org) -> None:
    answer = ok(await wiql(org, "Select [System.Id], [System.Title], [State] From WorkItems "
                                "Where [System.TeamProject] = @project AND [State] <> 'Closed' order by [System.Id] desc"))  # fmt: skip
    assert answer["queryType"] == "flat" and answer["queryResultType"] == "workItem"
    assert answer["asOf"] == "2026-08-24T10:50:03Z"
    assert answer["columns"] == [
        {"referenceName": "System.Id", "name": "ID", "url": f"{CORE}/_apis/wit/fields/System.Id"},
        {"referenceName": "System.Title", "name": "Title", "url": f"{CORE}/_apis/wit/fields/System.Title"},
        {"referenceName": "System.State", "name": "State", "url": f"{CORE}/_apis/wit/fields/System.State"},
    ]
    assert answer["sortColumns"] == [{"field": answer["columns"][0], "descending": True}]
    expected = sorted([org.seeded(NOTES), org.seeded(CHAIRS)], reverse=True)
    assert ids(answer) == expected
    assert answer["workItems"][0]["url"] == f"{CORE}/_apis/wit/workItems/{expected[0]}"


async def test_keywords_and_field_names_are_read_in_any_case(org: Org) -> None:
    answer = ok(await wiql(org, "select [system.id] from workitems where [team project] = @PROJECT "
                                "and [work item type] = 'Task' ORDER BY id ASC"))  # fmt: skip
    assert ids(answer) == sorted([org.seeded(VENUE), org.seeded(CHAIRS)])


async def test_in_takes_a_list_of_values(org: Org) -> None:
    answer = ok(await wiql(org, "SELECT [System.Id] FROM WorkItems WHERE [System.WorkItemType] IN ('User Story', "
                                "'Product Backlog Item') ORDER BY [System.Id]", project=None))  # fmt: skip
    assert ids(answer) == sorted([org.seeded(NOTES), org.seeded(KITS)])


async def test_contains_matches_part_of_a_title(org: Org) -> None:
    answer = ok(await wiql(org, "SELECT [System.Id] FROM WorkItems WHERE [System.Title] CONTAINS 'release'"))
    assert ids(answer) == [org.seeded(NOTES)]


async def test_contains_words_matches_a_phrase_and_a_trailing_wildcard(org: Org) -> None:
    for phrase in ("new export", "expo*"):
        query = f"SELECT [System.Id] FROM WorkItems WHERE [System.Description] CONTAINS WORDS '{phrase}'"
        assert ids(ok(await wiql(org, query))) == [org.seeded(NOTES)], phrase


async def test_an_identity_is_named_as_name_and_mail(org: Org) -> None:
    query = ("SELECT [System.Id] FROM WorkItems WHERE [System.AssignedTo] = 'Tomas Brandt <tomas@example.com>' "
             "ORDER BY [System.Id]")  # fmt: skip
    assert ids(ok(await wiql(org, query))) == sorted([org.seeded(NOTES), org.seeded(CHAIRS)])


async def test_a_blank_value_finds_the_empty_field(org: Org) -> None:
    query = "SELECT [System.Id] FROM WorkItems WHERE [System.AssignedTo] = '' ORDER BY [System.Id]"
    assert ids(ok(await wiql(org, query))) == sorted([org.seeded(KITS), org.seeded(WIKI)])


async def test_tags_contain_a_tag(org: Org) -> None:
    assert ids(ok(await wiql(org, "SELECT [System.Id] FROM WorkItems WHERE [System.Tags] CONTAINS 'doc'"))) == [
        org.seeded(NOTES)
    ]


async def test_under_finds_an_iteration_subtree_and_numbers_compare(org: Org) -> None:
    query = ("SELECT [System.Id] FROM WorkItems WHERE [System.IterationPath] UNDER 'Launch' "
             "AND [Microsoft.VSTS.Common.Priority] >= 2 ORDER BY [System.Id]")  # fmt: skip
    assert ids(ok(await wiql(org, query))) == sorted([org.seeded(VENUE), org.seeded(CHAIRS)])


async def test_top_keeps_the_first_of_the_ordered_answer(org: Org) -> None:
    answer = ok(await wiql(org, "SELECT [System.Id] FROM WorkItems ORDER BY [System.Id]", top=2))
    assert len(ids(answer)) == 2


async def test_a_single_work_item_needs_no_order_by(org: Org) -> None:
    query = "SELECT [System.Id] FROM WorkItems WHERE [System.Title] = 'Book the venue'"
    assert ids(ok(await wiql(org, query))) == [org.seeded(VENUE)]


@pytest.mark.parametrize(
    ("query", "named"),
    [
        ("SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project", "no ORDER BY"),
        ("SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project ORDER BY [System.TeamProject]",
         "every ORDER BY field holds equal"),
        ("SELECT [System.Id] FROM WorkItems WHERE [System.Title] CONTAINS 'RELEASE'", "letter case"),
        ("SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = 'Basics' AND [System.AssignedTo] <> "
         "'Iris Calder <iris@example.com>'", "empty System.AssignedTo"),
    ],
)  # fmt: skip
async def test_a_query_whose_answer_no_page_documents_is_refused(org: Org, query: str, named: str) -> None:
    assert named in refused(await wiql(org, query), 501)["message"]


@pytest.mark.parametrize(
    ("query", "named"),
    [
        ("SELECT [System.Id] FROM WorkItemLinks WHERE [System.Links.LinkType] = 'x'", "FROM WorkItemLinks"),
        ("SELECT [System.Id] FROM WorkItems WHERE [System.Title] = 'x' ASOF '2026-08-01'", "ASOF"),
        ("SELECT [System.Id] FROM WorkItems WHERE EVER [System.AssignedTo] = 'x'", "EVER"),
        ("SELECT [System.Id] FROM WorkItems WHERE [System.AssignedTo] = @Me", "@Me"),
        ("SELECT [System.Id] FROM WorkItems WHERE [System.AssignedTo] IN GROUP 'x'", "IN GROUP"),
        ("SELECT [System.Id] FROM WorkItems WHERE [System.AssignedTo] = [System.CreatedBy]", "another field"),
        ("SELECT [System.Id] FROM WorkItems WHERE [System.ChangedDate] >= '2026-08-01'", "DateTime"),
        ("SELECT [System.Id] FROM WorkItems WHERE [System.Description] = 'x'", "operator ="),
        ("SELECT [System.Id] FROM WorkItems WHERE [Custom.Colour] = 'red'", "Custom.Colour"),
        ("SELECT [System.Id] FROM WorkItems WHERE", "cannot read"),
        ("SELECT [System.Id] FROM WorkItems WHERE [System.Title] = 'unclosed", "never closed"),
    ],
)  # fmt: skip
async def test_wiql_the_fake_does_not_serve_is_refused_by_name(org: Org, query: str, named: str) -> None:
    assert named in refused(await wiql(org, query), 501)["message"]


async def test_project_needs_a_project_in_the_url_is_refused_otherwise(org: Org) -> None:
    query = "SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project"
    assert "@project" in refused(await wiql(org, query, project=None), 501)["message"]


async def test_time_precision_is_refused_by_name(org: Org) -> None:
    answer = await org.http.post(f"{CORE}/Launch/_apis/wit/wiql?{V}&timePrecision=true", json={"query": "x"})
    assert "'timePrecision' parameter" in refused(answer, 501)["message"]


async def test_a_deleted_work_item_is_found_by_no_query(org: Org) -> None:
    ok(await org.http.delete(f"{CORE}/Launch/_apis/wit/workitems/{org.seeded(VENUE)}?{V}"), 204)
    query = "SELECT [System.Id] FROM WorkItems WHERE [System.Title] = 'Book the venue'"
    assert ids(ok(await wiql(org, query))) == []


@pytest.mark.parametrize(
    ("query", "named"),
    [
        ("SELECT [System.Id] FROM WorkItems WHERE [System.Title] = '" + "x" * 33000 + "'", "32K"),
        (
            "SELECT [System.Id] FROM WorkItems WHERE [System.Title] CONTAINS WORDS '" + "word " * 21 + "'",
            "100 characters",
        ),
    ],
)
async def test_a_query_past_a_documented_limit_is_refused_by_name(org: Org, query: str, named: str) -> None:
    assert named in refused(await wiql(org, query), 501)["message"]


async def test_the_adapters_queries_are_answered(org: Org) -> None:
    """The clauses a tracker client writes: project, assignee by mail or none, states in and not in, type, priority,
    tags, ordered by Changed Date then Id."""
    query = ("SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project "
             "AND [System.AssignedTo] = 'tomas@example.com' AND [System.State] NOT IN ('Closed', 'Removed') "
             "AND [System.WorkItemType] = 'User Story' AND [Microsoft.VSTS.Common.Priority] = 1 "
             "AND [System.Tags] CONTAINS 'docs' ORDER BY [System.ChangedDate] DESC, [System.Id] DESC")  # fmt: skip
    assert ids(ok(await wiql(org, query, top=50))) == [org.seeded(NOTES)]
    unassigned = ("SELECT [System.Id] FROM WorkItems WHERE [System.AssignedTo] = '' AND [System.State] IN "
                  "('New', 'To Do') ORDER BY [System.ChangedDate] DESC, [System.Id] DESC")  # fmt: skip
    assert ids(ok(await wiql(org, unassigned, project=None, top=50))) == sorted(
        [org.seeded(KITS), org.seeded(WIKI)], reverse=True
    )


async def test_history_in_a_clause_is_refused_by_name(org: Org) -> None:
    query = "SELECT [System.Id] FROM WorkItems WHERE [System.History] CONTAINS WORDS 'over'"
    assert "System.History" in refused(await wiql(org, query), 501)["message"]
