"""The fake held to what Azure DevOps Services answered (`tests/data/azure_devops/observed/`, recorded 2026-12-16 with no credentials
against a public organization, see its `README.md`): each recorded refusal answered with the same status and body,
and each recorded resource answered with the same keys."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.providers.azure_devops.ado_org import CORE, PREVIEW, Org, V, ok

OBSERVED = Path(__file__).parents[2] / "data" / "azure_devops" / "observed"
UNKNOWN = 999999999


def recorded(name: str) -> tuple[int, str]:
    head, _, body = (OBSERVED / f"{name}.http").read_text(encoding="utf-8").partition("\n\n")
    return int(head.split()[1]), body.strip()


def recorded_json(name: str) -> tuple[int, Any]:
    status, body = recorded(name)
    return status, json.loads(body)


Case = tuple[str, str, str, object | None]
CASES: list[Case] = [
    ("workitem_unknown", "GET", f"/Launch/_apis/wit/workitems/{UNKNOWN}?{V}", None),
    ("workitem_unknown_no_api_version", "GET", f"/Launch/_apis/wit/workitems/{UNKNOWN}", None),
    ("api_version_out_of_range", "GET", f"/Launch/_apis/wit/workitems/{UNKNOWN}?api-version=9.9", None),
    ("comments_without_preview", "GET", f"/Launch/_apis/wit/workItems/{UNKNOWN}/comments?{V}", None),
    ("comments_unknown_item", "GET", f"/Launch/_apis/wit/workItems/{UNKNOWN}/comments?{PREVIEW}", None),
    ("batch_unknown_item", "POST", f"/Launch/_apis/wit/workitemsbatch?{V}", {"ids": [UNKNOWN]}),
    ("wiql_get", "GET", f"/Launch/_apis/wit/wiql?{V}", None),
]


@pytest.mark.parametrize(("name", "method", "path", "body"), CASES, ids=[c[0] for c in CASES])
async def test_a_recorded_refusal_is_answered_with_its_status_and_body(
    org: Org, name: str, method: str, path: str, body: object | None
) -> None:
    status, expected = recorded_json(name)
    answer = await org.http.request(method, f"{CORE}{path}", json=body)
    assert (answer.status_code, answer.json()) == (status, expected)


async def test_fields_beside_expand_is_the_recorded_400(org: Org) -> None:
    status, expected = recorded_json("fields_and_expand")
    answer = await org.http.get(
        f"{CORE}/Launch/_apis/wit/workitems/{org.seeded(0)}?{V}&$expand=relations&fields=System.Title"
    )
    assert (answer.status_code, answer.json()) == (status, expected)


@pytest.mark.parametrize("name", ["unknown_route", "organization_unknown"])
async def test_a_path_no_route_answers_carries_the_recorded_title_and_message(org: Org, name: str) -> None:
    status, page = recorded(name)
    answer = await org.http.get(f"{CORE}/Launch/_apis/wit/nosuchthing?{V}")
    assert answer.status_code == status
    for line in page.splitlines()[1:]:
        assert line in answer.text


async def test_a_work_item_carries_the_recorded_keys(org: Org) -> None:
    _, shape = recorded_json("workitem_shape")
    item = ok(await org.http.get(f"{CORE}/Launch/_apis/wit/workitems/{org.seeded(0)}?{V}&$expand=relations"))
    assert set(item) - {"relations"} == set(shape)
    assert set(item["_links"]) == set(shape["_links"])
    assert item["multilineFieldsFormat"] == shape["multilineFieldsFormat"]
    assert set(item["fields"]["System.CreatedBy"]) == set(shape["fields"]["System.CreatedBy"])
    assert item["url"] == item["_links"]["self"]["href"]


async def test_a_work_item_with_no_relations_has_no_relations_key(org: Org) -> None:
    """As recorded: `$expand=relations` on an item with none leaves the key out."""
    item = ok(await org.http.get(f"{CORE}/Basics/_apis/wit/workitems/{org.seeded(4)}?{V}&$expand=relations"))
    assert "relations" not in item


async def test_a_batch_carries_the_recorded_keys(org: Org) -> None:
    _, shape = recorded_json("batch_shape")
    found = ok(await org.http.post(f"{CORE}/Launch/_apis/wit/workitemsbatch?{V}",
                                   json={"ids": [org.seeded(0), org.seeded(1)], "fields": ["System.Id", "System.Title"]}))  # fmt: skip
    assert set(found) == set(shape)
    assert [set(i) for i in found["value"]] == [set(i) for i in shape["value"]]
    assert found["value"][0]["url"] == f"{CORE}/_apis/wit/workItems/{org.seeded(0)}"
    assert found["value"][0]["multilineFieldsFormat"] == {}


async def test_a_project_carries_the_recorded_keys(org: Org) -> None:
    _, shape = recorded_json("project_get")
    project = ok(await org.http.get(f"{CORE}/_apis/projects/Launch?{V}"))
    assert set(project) == set(shape)
    assert set(project["_links"]) == set(shape["_links"])
    assert set(project["defaultTeam"]) == set(shape["defaultTeam"])


async def test_iteration_nodes_carry_the_recorded_keys_and_paths(org: Org) -> None:
    _, shape = recorded_json("iteration_nodes")
    root = ok(await org.http.get(f"{CORE}/Launch/_apis/wit/classificationnodes/iterations?{V}&$depth=1"))
    assert set(root) == set(shape)
    assert root["path"] == "\\Launch\\Iteration"
    child = root["children"][0]
    assert set(child) - {"attributes"} == set(shape["children"][0])
    assert child["path"] == "\\Launch\\Iteration\\Sprint 1"


async def test_connection_data_carries_the_recorded_keys_of_who_calls(org: Org) -> None:
    _, shape = recorded_json("connection_data")
    found = ok(await org.http.get(f"{CORE}/_apis/connectionData"))
    assert set(found) <= set(shape)
    assert set(found["authenticatedUser"]) <= set(shape["authenticatedUser"])
    assert found["authenticatedUser"]["properties"]["Account"]["$value"] == "agent@lanternworks.example"
