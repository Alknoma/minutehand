"""The fake's surface held to Azure DevOps' own machine-readable reference.

`tests/data/vendor_surface/azure_devops.json` is every operation of seven api-version 7.1 descriptions of
MicrosoftDocs/vsts-rest-api-specs (commit adb28786a3e9349d5b3deb43eb2134b682c33bb2): Core, Operations, Work Item
Tracking, Work, Graph, Member Entitlement Management and Security. Every operation in it is either served by a handler or
refused by name with a 501; every query parameter and body property a served operation's description documents is
either acted on or refused by name.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from minutehand.adapters.providers.azure_devops import app, wire
from minutehand.adapters.providers.azure_devops.surface import UNSERVED
from tests.providers.azure_devops.ado_org import CORE, ORG, PREVIEW, Org, V, ok, refused

SUBSET: dict[str, Any] = json.loads(
    (Path(__file__).parents[2] / "data" / "vendor_surface" / "azure_devops.json").read_text(encoding="utf-8")
)
OPERATIONS = {(method, path) for path, methods in SUBSET["paths"].items() for method in methods}
REFUSED = sorted((method, path) for path, methods in UNSERVED.items() for method in methods)
BODIES: dict[tuple[str, str], type[wire.Request]] = {
    ("POST", "dev.azure.com/{organization}/_apis/projects"): wire.ProjectIn,
    ("POST", "dev.azure.com/{organization}/{project}/_apis/wit/workitemsbatch"): wire.BatchIn,
    ("POST", "dev.azure.com/{organization}/{project}/{team}/_apis/wit/wiql"): wire.WiqlIn,
    ("POST", "dev.azure.com/{organization}/{project}/_apis/wit/workItems/{workItemId}/comments"): wire.CommentIn,
}
"""Each served operation whose description documents an object body, and the model it is read into. The work item
create and update take a JSON Patch list, which has no properties."""


def _served(org: Org) -> list[app.Served]:
    return app.build(org.store, org.clock).served()


def test_the_subset_names_the_commit_it_was_cut_from() -> None:
    assert SUBSET["commit"] == "adb28786a3e9349d5b3deb43eb2134b682c33bb2"
    assert [s["host"] for s in SUBSET["sources"]] == [
        "dev.azure.com", "dev.azure.com", "dev.azure.com", "dev.azure.com", "vssps.dev.azure.com",
        "vsaex.dev.azure.com", "dev.azure.com",
    ]  # fmt: skip
    assert {s["version"] for s in SUBSET["sources"]} == {"7.1"}


def test_every_operation_of_the_subset_is_served_or_refused_by_name_and_none_is_both(org: Org) -> None:
    served = {(s.method, s.key) for s in _served(org)} - app.OBSERVED_ONLY
    refused_here = set(REFUSED)
    assert served & refused_here == set()
    assert served | refused_here == OPERATIONS, {
        "neither": sorted(OPERATIONS - served - refused_here),
        "not in the reference": sorted((served | refused_here) - OPERATIONS),
    }
    assert (len(served), len(refused_here), len(OPERATIONS)) == (28, 186, 214)


def test_every_documented_query_parameter_of_a_served_operation_is_read_or_refused(org: Org) -> None:
    for served in _served(org):
        if (served.method, served.key) in app.OBSERVED_ONLY:
            continue
        documented = set(SUBSET["paths"][served.key][served.method].get("query", []))
        assert served.reads & served.refuses == set(), served.key
        assert served.reads | served.refuses == documented, (served.method, served.key)


def test_every_documented_body_property_of_a_served_operation_is_read_or_refused(org: Org) -> None:
    for served in _served(org):
        if (served.method, served.key) in app.OBSERVED_ONLY:
            continue
        documented = set(SUBSET["paths"][served.key][served.method].get("body", []))
        model = BODIES.get((served.method, served.key))
        if model is None:
            assert not documented, (served.method, served.key)
            continue
        read = {f.alias or n for n, f in model.model_fields.items()}
        assert read & model.UNSERVED == set(), served.key
        assert read | model.UNSERVED == documented, (served.method, served.key)


def _url(key: str) -> str:
    host, _, path = key.partition("/")
    filled = path.replace("{organization}", ORG).replace("{project}", "Launch").replace("{team}", "Launch Crew")
    return f"https://{host}/" + re.sub(r"\{[^}]+\}", "7", filled)


@pytest.mark.parametrize(("method", "key"), REFUSED, ids=[f"{m} {k}" for m, k in REFUSED])
async def test_an_operation_the_fake_does_not_serve_is_refused_501_naming_it(org: Org, method: str, key: str) -> None:
    body = refused(await org.http.request(method, f"{_url(key)}?{PREVIEW}"), 501)
    assert f"{method} {key}" in body["message"]


async def test_a_documented_parameter_the_fake_does_not_act_on_is_refused_501_naming_it(org: Org) -> None:
    item = org.seeded(0)
    body = refused(await org.http.get(f"{CORE}/Launch/_apis/wit/workitems/{item}?{V}&asOf=2026-08-01"), 501)
    assert "'asOf' parameter" in body["message"]


async def test_a_documented_body_property_the_fake_does_not_keep_is_refused_501_naming_it(org: Org) -> None:
    answer = await org.http.post(
        f"{CORE}/Launch/_apis/wit/workitemsbatch?{V}", json={"ids": [org.seeded(0)], "asOf": "2026-08-01T00:00:00Z"}
    )
    assert "'asOf' property" in refused(answer, 501)["message"]


async def test_a_path_no_route_answers_is_the_recorded_404_page(org: Org) -> None:
    """As recorded (`tests/data/azure_devops/observed/unknown_route.http`): the HTML page, 404."""
    answer = await org.http.get(f"{CORE}/Launch/_apis/wit/nosuchthing?{V}")
    assert answer.status_code == 404 and answer.headers["content-type"].startswith("text/html")
    assert "<title>404 - Page not found</title>" in answer.text


async def test_an_organization_the_world_does_not_hold_is_the_recorded_404_page(org: Org) -> None:
    """As recorded (`tests/data/azure_devops/observed/organization_unknown.http`)."""
    answer = await org.http.get(f"https://dev.azure.com/zzqq-no-such-org/_apis/projects?{V}")
    assert answer.status_code == 404 and "<title>404 - Page not found</title>" in answer.text


async def test_a_method_a_route_has_not_got_is_the_recorded_405(org: Org) -> None:
    """As recorded (`tests/data/azure_devops/observed/wiql_get.http`)."""
    answer = await org.http.get(f"{CORE}/Launch/_apis/wit/wiql?{V}")
    assert (answer.status_code, answer.json()) == (
        405,
        {"count": 1, "value": {"Message": "The requested resource does not support http method 'GET'."}},
    )


async def test_a_literal_segment_wins_over_a_template_that_would_read_it_as_an_id(org: Org) -> None:
    """`workitems/$Task` is the work item template's operation, not a work item whose id is `$Task`."""
    body = refused(await org.http.get(f"{CORE}/Launch/_apis/wit/workitems/$Task?{V}"), 501)
    assert "GET dev.azure.com/{organization}/{project}/_apis/wit/workitems/${type}" in body["message"]


async def test_connection_data_is_served_though_no_description_holds_it(org: Org) -> None:
    assert ok(await org.http.get(f"{CORE}/_apis/connectionData"))["deploymentType"] == "hosted"
