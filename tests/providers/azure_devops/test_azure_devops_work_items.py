"""Work items as Azure DevOps keeps them: what the agent writes is kept verbatim, and only what the service assigns
is generated (the id, `rev`, the dates, who created and changed it, the defaults, the links), stamped from the run's
clock."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import ValidationError

from minutehand.adapters.providers.azure_devops.seed import SeededWorkItem
from minutehand.domain.world import Actor, EntityKind, Operation
from tests.providers.azure_devops.ado_org import (
    AGENT,
    CORE,
    IRIS,
    IRIS_PAT,
    PREVIEW,
    START,
    TOMAS,
    Org,
    V,
    basic,
    ok,
    patch,
    refused,
)

NOTES, VENUE, CHAIRS, KITS, WIKI = range(5)


async def test_a_seeded_work_item_reads_back_as_seeded(org: Org) -> None:
    item = ok(await org.http.get(f"{CORE}/Launch/_apis/wit/workitems/{org.seeded(NOTES)}?{V}"))
    fields = item["fields"]
    assert fields["System.Title"] == "Write the release notes"
    assert fields["System.Description"] == "<div>Cover the new export.</div>"
    assert fields["System.WorkItemType"] == "User Story" and fields["System.State"] == "New"
    assert fields["System.Tags"] == "docs; beta"
    assert fields["Microsoft.VSTS.Common.Priority"] == 1
    assert fields["Microsoft.VSTS.Scheduling.StoryPoints"] == 5
    assert fields["Microsoft.VSTS.Scheduling.TargetDate"] == "2026-08-28T00:00:00Z"
    assert fields["System.IterationPath"] == "Launch\\Sprint 2" and fields["System.AreaPath"] == "Launch"
    assert fields["System.AssignedTo"]["id"] == TOMAS
    assert fields["System.AssignedTo"]["uniqueName"] == "tomas@example.com"
    assert fields["System.CommentCount"] == 2
    assert item["rev"] == 1


async def test_a_created_work_item_keeps_what_was_written_and_fills_what_azure_devops_assigns(org: Org) -> None:
    org.clock.jump(START + timedelta(minutes=5))
    made = ok(
        await org.http.post(
            f"{CORE}/Launch/_apis/wit/workitems/$Task?{V}",
            **patch(
                {"op": "add", "path": "/fields/System.Title", "value": "Print the badges  "},
                {"op": "add", "path": "/fields/System.Description", "value": "<b>Two</b> hundred"},
                {"op": "add", "path": "/fields/System.AssignedTo", "value": "iris@example.com"},
                {"op": "add", "path": "/fields/System.Tags", "value": "print; Badges"},
            ),
        )
    )
    fields = made["fields"]
    assert fields["System.Title"] == "Print the badges  "
    assert fields["System.Description"] == "<b>Two</b> hundred"
    assert fields["System.Tags"] == "print; Badges"
    assert fields["System.AssignedTo"]["id"] == IRIS
    assert fields["System.State"] == "New"
    assert fields["Microsoft.VSTS.Common.Priority"] == 2
    assert fields["System.AreaPath"] == fields["System.IterationPath"] == fields["System.TeamProject"] == "Launch"
    assert fields["System.CreatedDate"] == fields["System.ChangedDate"] == "2026-08-24T10:55:03Z"
    assert fields["System.CreatedBy"]["id"] == fields["System.ChangedBy"]["id"] == AGENT
    assert made["rev"] == 1 and made["id"] > 9000
    held = org.ado.item(made["id"])
    assert held is not None and held.fields["System.Title"] == "Print the badges  "


async def test_an_update_is_one_revision_stamped_by_the_clock_and_the_caller(org: Org) -> None:
    item = org.seeded(NOTES)
    org.clock.jump(START + timedelta(hours=2))
    async with org.client(basic(IRIS_PAT)) as iris:
        changed = ok(
            await iris.patch(
                f"{CORE}/Launch/_apis/wit/workitems/{item}?{V}",
                **patch(
                    {"op": "test", "path": "/rev", "value": 1},
                    {"op": "add", "path": "/fields/System.State", "value": "Active"},
                    {"op": "replace", "path": "/fields/Microsoft.VSTS.Scheduling.StoryPoints", "value": 8},
                ),
            )
        )
    assert changed["rev"] == 2
    assert changed["fields"]["System.State"] == "Active"
    assert changed["fields"]["Microsoft.VSTS.Scheduling.StoryPoints"] == 8
    assert changed["fields"]["System.ChangedBy"]["id"] == IRIS
    assert changed["fields"]["System.ChangedDate"] == "2026-08-24T12:50:03Z"
    assert changed["fields"]["Microsoft.VSTS.Common.StateChangeDate"] == "2026-08-24T12:50:03Z"
    events = [e for e in org.store.events() if e.entity.kind is EntityKind.TICKET and e.entity.external_id == str(item)]
    assert events[-1].operation is Operation.UPDATE and events[-1].actor is Actor.AGENT


async def test_a_move_the_agile_workflow_does_not_offer_is_refused_and_changes_nothing(org: Org) -> None:
    """The Agile Task's documented transitions offer Closed nothing but Active and New."""
    venue = org.seeded(VENUE)
    answer = await org.http.patch(
        f"{CORE}/Launch/_apis/wit/workitems/{venue}?{V}",
        **patch({"op": "add", "path": "/fields/System.State", "value": "Removed"}),
    )
    assert "workflow has no such transition" in refused(answer, 501)["message"]
    assert ok(await org.http.get(f"{CORE}/_apis/wit/workitems/{venue}?{V}"))["rev"] == 1


async def test_any_state_moves_to_any_other_in_the_scrum_process(org: Org) -> None:
    kits = org.seeded(KITS)
    for target in ("Done", "Approved", "Removed"):
        answer = await org.http.patch(f"{CORE}/Field Ops/_apis/wit/workitems/{kits}?{V}",
                                      **patch({"op": "add", "path": "/fields/System.State", "value": target}))  # fmt: skip
        assert ok(answer)["fields"]["System.State"] == target


async def test_a_link_reads_from_both_ends_and_names_the_parent(org: Org) -> None:
    notes, chairs = org.seeded(NOTES), org.seeded(CHAIRS)
    child = ok(await org.http.get(f"{CORE}/_apis/wit/workitems/{chairs}?{V}&$expand=relations"))
    assert child["fields"]["System.Parent"] == notes
    rels = {(r["rel"], r["url"].rsplit("/", 1)[1]) for r in child["relations"]}
    assert ("System.LinkTypes.Hierarchy-Reverse", str(notes)) in rels
    assert ("System.LinkTypes.Dependency-Reverse", str(notes)) in rels
    parent = ok(await org.http.get(f"{CORE}/_apis/wit/workitems/{notes}?{V}&$expand=all"))
    back = {(r["rel"], r["url"].rsplit("/", 1)[1]) for r in parent["relations"]}
    assert back == {
        ("System.LinkTypes.Hierarchy-Forward", str(chairs)),
        ("System.LinkTypes.Dependency-Forward", str(chairs)),
    }


async def test_a_relation_added_by_patch_is_kept_with_its_comment(org: Org) -> None:
    kits, wiki = org.seeded(KITS), org.seeded(WIKI)
    added = ok(
        await org.http.patch(
            f"{CORE}/_apis/wit/workitems/{kits}?{V}&$expand=relations",
            **patch({"op": "add", "path": "/relations/-", "value": {
                "rel": "System.LinkTypes.Related", "url": f"{CORE}/_apis/wit/workItems/{wiki}",
                "attributes": {"comment": "same week"}}}),
        )
    )  # fmt: skip
    assert added["relations"] == [
        {"rel": "System.LinkTypes.Related", "url": f"{CORE}/_apis/wit/workItems/{wiki}",
         "attributes": {"isLocked": False, "comment": "same week"}}
    ]  # fmt: skip
    removed = ok(await org.http.patch(f"{CORE}/_apis/wit/workitems/{kits}?{V}&$expand=relations",
                                      **patch({"op": "remove", "path": "/relations/0"})))  # fmt: skip
    assert "relations" not in removed


async def test_a_field_the_type_does_not_hold_is_refused_by_name(org: Org) -> None:
    answer = await org.http.patch(
        f"{CORE}/_apis/wit/workitems/{org.seeded(KITS)}?{V}",
        **patch({"op": "add", "path": "/fields/Microsoft.VSTS.Scheduling.StoryPoints", "value": 3}),
    )
    assert "on a Product Backlog Item" in refused(answer, 501)["message"]


async def test_a_field_azure_devops_fills_itself_is_refused_by_name(org: Org) -> None:
    answer = await org.http.patch(f"{CORE}/_apis/wit/workitems/{org.seeded(KITS)}?{V}",
                                  **patch({"op": "add", "path": "/fields/System.CreatedDate", "value": "2020-01-01"}))  # fmt: skip
    assert "System.CreatedDate" in refused(answer, 501)["message"]


async def test_a_failing_rev_test_is_refused_and_writes_nothing(org: Org) -> None:
    kits = org.seeded(KITS)
    answer = await org.http.patch(f"{CORE}/_apis/wit/workitems/{kits}?{V}", **patch(
        {"op": "test", "path": "/rev", "value": 9}, {"op": "add", "path": "/fields/System.Title", "value": "x"}))  # fmt: skip
    refused(answer, 501)
    assert (
        ok(await org.http.get(f"{CORE}/_apis/wit/workitems/{kits}?{V}"))["fields"]["System.Title"]
        == "Ship the demo kits"
    )


async def test_fields_keeps_exactly_the_fields_asked_for(org: Org) -> None:
    item = ok(await org.http.get(f"{CORE}/_apis/wit/workitems/{org.seeded(NOTES)}?{V}&fields=System.Id,System.Title"))
    assert item["fields"] == {"System.Id": org.seeded(NOTES), "System.Title": "Write the release notes"}
    assert item["multilineFieldsFormat"] == {}


async def test_a_deleted_work_item_answers_the_recorded_404(org: Org) -> None:
    venue = org.seeded(VENUE)
    answer = await org.http.delete(f"{CORE}/Launch/_apis/wit/workitems/{venue}?{V}")
    assert answer.status_code == 204 and answer.content == b""
    assert refused(await org.http.get(f"{CORE}/_apis/wit/workitems/{venue}?{V}"), 404)["typeKey"] == (
        "WorkItemUnauthorizedAccessException"
    )


async def test_destroy_is_refused_by_name(org: Org) -> None:
    answer = await org.http.delete(f"{CORE}/_apis/wit/workitems/{org.seeded(VENUE)}?{V}&destroy=true")
    assert "destroy=true" in refused(answer, 501)["message"]


async def test_a_batch_answers_in_the_order_asked(org: Org) -> None:
    wanted = [org.seeded(KITS), org.seeded(NOTES)]
    found = ok(await org.http.post(f"{CORE}/_apis/wit/workitemsbatch?{V}", json={"ids": wanted}))
    assert [i["id"] for i in found["value"]] == wanted and found["count"] == 2


async def test_comments_list_newest_first_and_a_new_one_is_stamped_and_kept_verbatim(org: Org) -> None:
    notes = org.seeded(NOTES)
    url = f"{CORE}/Launch/_apis/wit/workItems/{notes}/comments?{PREVIEW}"
    listed = ok(await org.http.get(url))
    assert [c["text"] for c in listed["comments"]] == ["I will draft the outline.", "Draft is in the shared folder."]
    assert listed["totalCount"] == 2
    org.clock.jump(START + timedelta(minutes=30))
    async with org.client(basic(IRIS_PAT)) as iris:
        made = ok(await iris.post(url, json={"text": "  *Done* by Friday  "}))
    assert made["text"] == "  *Done* by Friday  " and made["createdBy"]["id"] == IRIS
    assert made["createdDate"] == made["modifiedDate"] == "2026-08-24T11:20:03Z"
    assert ok(await org.http.get(f"{url}&order=asc"))["comments"][-1]["id"] == made["id"]


async def test_comments_page_with_top_and_a_continuation_token(org: Org) -> None:
    url = f"{CORE}/Launch/_apis/wit/workItems/{org.seeded(NOTES)}/comments?{PREVIEW}"
    first = ok(await org.http.get(f"{url}&$top=1"))
    assert first["count"] == 1 and first["totalCount"] == 2
    second = ok(await org.http.get(f"{url}&$top=1&continuationToken={first['continuationToken']}"))
    assert [c["text"] for c in second["comments"]] == ["Draft is in the shared folder."]
    assert "continuationToken" not in second


async def test_a_rate_limit_answers_429_with_retry_after_once(org: Org) -> None:
    url = f"{CORE}/Basics/_apis/wit/workItems/{org.seeded(WIKI)}/comments?{PREVIEW}"
    throttled = await org.http.post(url, json={"text": "first"})
    body = refused(throttled, 429)
    assert throttled.headers["retry-after"] == "7"
    assert body["message"].startswith("TF400733: The request has been canceled")
    assert ok(await org.http.post(url, json={"text": "second"}))["text"] == "second"


async def test_a_batch_of_more_than_200_ids_is_refused_by_name(org: Org) -> None:
    answer = await org.http.post(f"{CORE}/_apis/wit/workitemsbatch?{V}", json={"ids": list(range(1, 202))})
    assert "more than 200 ids" in refused(answer, 501)["message"]


async def test_a_seeded_work_items_tags_are_one_field_separated_as_azure_devops_writes_them(org: Org) -> None:
    """System.Tags is one text, `; `-separated (the Update reference's "Add a tag" example): the ticket's labels
    first, then the seed's own tags, each as written."""
    kits = ok(await org.http.get(f"{CORE}/_apis/wit/workitems/{org.seeded(KITS)}?{V}"))
    assert kits["fields"]["System.Tags"] == "Demo kit; hardware"
    notes = ok(await org.http.get(f"{CORE}/_apis/wit/workitems/{org.seeded(NOTES)}?{V}"))
    assert notes["fields"]["System.Tags"] == "docs; beta"


async def test_a_duplicate_link_reads_duplicate_of_from_its_other_end(org: Org) -> None:
    """Duplicate (`System.LinkTypes.Duplicate-Forward`) and Duplicate Of (`-Reverse`) are one link's two ends
    (https://learn.microsoft.com/en-us/azure/devops/boards/queries/link-type-reference)."""
    wiki, notes = org.seeded(WIKI), org.seeded(NOTES)
    ok(await org.http.patch(f"{CORE}/_apis/wit/workitems/{wiki}?{V}", **patch({"op": "add", "path": "/relations/-",
        "value": {"rel": "System.LinkTypes.Duplicate-Reverse", "url": f"{CORE}/_apis/wit/workItems/{notes}"}})))  # fmt: skip
    read = ok(await org.http.get(f"{CORE}/_apis/wit/workitems/{notes}?{V}&$expand=relations"))
    assert ("System.LinkTypes.Duplicate-Forward", f"{CORE}/_apis/wit/workItems/{wiki}") in {
        (r["rel"], r["url"]) for r in read["relations"]
    }


async def test_a_target_date_seeded_as_a_delay_is_midnight_utc_of_that_day(org: Org) -> None:
    chairs = ok(await org.http.get(f"{CORE}/_apis/wit/workitems/{org.seeded(CHAIRS)}?{V}"))
    assert chairs["fields"]["Microsoft.VSTS.Scheduling.TargetDate"] == "2026-08-27T00:00:00Z"


def test_a_seeded_work_item_with_both_target_date_and_target_after_is_refused() -> None:
    with pytest.raises(ValidationError, match="target_after"):
        SeededWorkItem.model_validate({"ticket": "x", "target_date": "2026-09-01", "target_after": "P1D"})


async def test_a_batch_under_omit_leaves_out_an_id_the_organization_does_not_hold(org: Org) -> None:
    """As recorded (`tests/data/azure_devops/observed/batch_omit.http`): the missing id is left out, not answered null."""
    body = {"ids": [org.seeded(NOTES), 999999999], "$expand": "relations", "errorPolicy": "omit"}
    found = ok(await org.http.post(f"{CORE}/_apis/wit/workitemsbatch?{V}", json=body))
    assert found["count"] == 1 and [i["id"] for i in found["value"]] == [org.seeded(NOTES)]
    failed = await org.http.post(f"{CORE}/_apis/wit/workitemsbatch?{V}", json=body | {"errorPolicy": "fail"})
    assert refused(failed, 404)["typeKey"] == "WorkItemUnauthorizedAccessException"


async def test_a_history_written_in_a_patch_is_a_comment_the_comments_list(org: Org) -> None:
    """The Update example writes "Johnnie is going to take this work over." to item 299's System.History, and the
    Get Comments example lists it as a comment of 299."""
    notes = org.seeded(NOTES)
    org.clock.jump(START + timedelta(minutes=10))
    changed = ok(await org.http.patch(f"{CORE}/_apis/wit/workitems/{notes}?{V}&$expand=relations",
                                      **patch({"op": "add", "path": "/fields/System.History", "value": "Taking this over."})))  # fmt: skip
    assert changed["fields"]["System.History"] == "Taking this over." and changed["rev"] == 2
    listed = ok(await org.http.get(f"{CORE}/Launch/_apis/wit/workItems/{notes}/comments?{PREVIEW}"))
    assert listed["comments"][0]["text"] == "Taking this over."
    assert listed["comments"][0]["createdBy"]["id"] == AGENT
    assert listed["comments"][0]["createdDate"] == "2026-08-24T11:00:03Z"
    again = ok(await org.http.get(f"{CORE}/_apis/wit/workitems/{notes}?{V}"))
    assert again["fields"]["System.CommentCount"] == 3


async def test_a_work_item_created_with_a_relation_reads_it_back(org: Org) -> None:
    notes = org.seeded(NOTES)
    made = ok(await org.http.post(f"{CORE}/Launch/_apis/wit/workitems/$Task?{V}&$expand=relations", **patch(
        {"op": "add", "path": "/fields/System.Title", "value": "Proof the notes"},
        {"op": "add", "path": "/relations/-", "value": {"rel": "System.LinkTypes.Hierarchy-Reverse",
                                                         "url": f"{CORE}/_apis/wit/workItems/{notes}"}})))  # fmt: skip
    assert [(r["rel"], r["url"]) for r in made["relations"]] == [
        ("System.LinkTypes.Hierarchy-Reverse", f"{CORE}/_apis/wit/workItems/{notes}")
    ]
    assert made["fields"]["System.Parent"] == notes
