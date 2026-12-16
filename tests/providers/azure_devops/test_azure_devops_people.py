"""What people do to work items (`ProvidesTransitions`, `CarriesWork`, `HoldsSeeded`), what an administrator does
to their access (`ChangesPeople`) and faults declared on an open world (`DeclaresFaults`), each through the same
code as the API's."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from minutehand.adapters.providers.azure_devops.state import item_ref
from minutehand.domain.provider import PersonChange
from minutehand.domain.scenario import Person
from minutehand.domain.transitions import COMMENT, DELETE, REASSIGN, Transition
from minutehand.domain.world import Actor, EntityKind
from minutehand.ports.provider import ChangesPeople, DeclaresFaults
from minutehand.ports.transitions import CarriesWork, HoldsSeeded, ProvidesTransitions
from tests.providers.azure_devops.ado_org import CORE, IRIS, SCENARIO, START, TOMAS, VSAEX, Org, V, ok, refused

NOTES, VENUE, CHAIRS, KITS, WIKI = range(5)


def person(key: str) -> Person:
    return next(p for p in SCENARIO.people if p.key == key)


def state_of(org: Org, position: int) -> object:
    held = org.ado.item(org.seeded(position))
    assert held is not None
    return held.fields["System.State"]


def test_the_provider_holds_every_port_its_manifest_and_tickets_need(org: Org) -> None:
    for port in (ProvidesTransitions, CarriesWork, HoldsSeeded, ChangesPeople, DeclaresFaults):
        assert isinstance(org.provider, port), port.__name__


def test_what_waits_on_a_person_is_their_unfinished_work_due_and_ranked_by_priority(org: Org) -> None:
    waiting = {w.item.external_id: w for w in org.provider.items_for(person("tomas"), org.store)}
    assert set(waiting) == {str(org.seeded(NOTES)), str(org.seeded(CHAIRS))}
    notes = waiting[str(org.seeded(NOTES))]
    assert notes.work and notes.state == "New" and notes.due == date(2026, 8, 28) and notes.rank == 0
    assert "Draft is in the shared folder." in notes.shown
    assert org.provider.items_for(person("noor"), org.store) == [], "a Closed item waits on nobody"


def test_a_person_is_offered_the_states_the_workflow_allows_and_the_ticket_acts(org: Org) -> None:
    offers = {
        o.name: o for o in org.provider.legal(item_ref(org.seeded(VENUE)), Actor.PERSON, person("noor"), org.store)
    }
    assert {"Active", "New"} <= set(offers) and "Removed" not in offers
    assert {COMMENT, REASSIGN, DELETE} <= set(offers)


async def test_a_persons_move_is_a_revision_by_them_with_its_comment(org: Org) -> None:
    org.clock.jump(START + timedelta(hours=1))
    item = item_ref(org.seeded(NOTES))
    moved = await org.provider.apply(item, "Active", Actor.PERSON, person("tomas"),
                                     json.dumps({COMMENT: "Starting now"}), org.store, org.clock)  # fmt: skip
    assert isinstance(moved, Transition) and (moved.from_state, moved.to_state) == ("New", "Active")
    read = ok(await org.http.get(f"{CORE}/_apis/wit/workitems/{org.seeded(NOTES)}?{V}"))
    assert read["fields"]["System.State"] == "Active" and read["fields"]["System.ChangedBy"]["id"] == TOMAS
    assert read["rev"] == 2
    comments = ok(
        await org.http.get(f"{CORE}/Launch/_apis/wit/workItems/{org.seeded(NOTES)}/comments?api-version=7.1-preview.4")
    )
    assert comments["comments"][0]["text"] == "Starting now" and comments["comments"][0]["createdBy"]["id"] == TOMAS


async def test_a_walk_to_an_outcome_takes_the_fewest_moves(org: Org) -> None:
    item = item_ref(org.seeded(CHAIRS))
    offers = {o.name for o in org.provider.legal(item, Actor.PERSON, person("tomas"), org.store)}
    assert "Closed" in offers
    await org.provider.apply(item, "Closed", Actor.PERSON, person("tomas"), "{}", org.store, org.clock)
    assert state_of(org, CHAIRS) == "Closed"


async def test_a_reassignment_and_a_deletion_go_through_the_api_code(org: Org) -> None:
    kits = org.seeded(KITS)
    item = item_ref(kits)
    await org.provider.apply(item, REASSIGN, Actor.PERSON, person("iris"),
                             json.dumps({"assignee": "iris@example.com"}), org.store, org.clock)  # fmt: skip
    held = org.ado.item(kits)
    assert held is not None and held.fields["System.AssignedTo"] == IRIS
    await org.provider.apply(item, DELETE, Actor.PERSON, person("iris"), "{}", org.store, org.clock)
    assert org.ado.item(kits) is None


async def test_the_scenario_sets_an_outcome_past_the_workflow(org: Org) -> None:
    item = item_ref(org.seeded(VENUE))
    offers = {o.name: o for o in org.provider.legal(item, Actor.SCENARIO, None, org.store)}
    assert offers["cancelled"].to_state == "Removed"
    await org.provider.apply(item, "cancelled", Actor.SCENARIO, None, "{}", org.store, org.clock)
    assert state_of(org, VENUE) == "Removed"


def test_work_is_held_by_its_unfinished_predecessors_and_its_remaining_work_is_left(org: Org) -> None:
    chairs = item_ref(org.seeded(CHAIRS))
    assert org.provider.holding(chairs, org.store) == [item_ref(org.seeded(NOTES))], "the Closed venue holds nothing"
    assert org.provider.estimate(chairs, org.store) == timedelta(hours=6)
    assert org.provider.estimate(item_ref(org.seeded(NOTES)), org.store) is None


def test_the_seeded_ticket_names_its_work_item_while_it_is_there(org: Org) -> None:
    found = org.provider.seeded(SCENARIO, SCENARIO.tickets[NOTES], org.store)
    assert found is not None and found.kind is EntityKind.TICKET and found.external_id == str(org.seeded(NOTES))


async def test_disabling_a_persons_access_reads_disabled_and_enabling_it_reads_active(org: Org) -> None:
    org.provider.change_person(PersonChange.DEACTIVATED, person("tomas"), org.store, org.clock)
    status = ok(await org.http.get(f"{VSAEX}/_apis/userentitlements/{TOMAS}?{V}"))["accessLevel"]["status"]
    assert status == "disabled"
    with pytest.raises(ValueError, match="already disabled"):
        org.provider.change_person(PersonChange.DEACTIVATED, person("tomas"), org.store, org.clock)
    org.provider.change_person(PersonChange.REACTIVATED, person("tomas"), org.store, org.clock)
    assert ok(await org.http.get(f"{VSAEX}/_apis/userentitlements/{TOMAS}?{V}"))["accessLevel"]["status"] == "active"


async def test_a_rate_limit_declared_on_an_open_world_answers_429(org: Org) -> None:
    fragment = {"rate_limits": [{"path": "/_apis/projects", "times": 1, "retry_after": 2,
                                 "resource": "Core", "namespace": "00000000-0000-0000-0000-000000000001"}]}  # fmt: skip
    org.provider.declare(json.dumps(fragment), org.store, org.clock)
    assert refused(await org.http.get(f"{CORE}/_apis/projects?{V}"), 429)["typeKey"] is None
    ok(await org.http.get(f"{CORE}/_apis/projects?{V}"))


def test_a_declaration_that_sets_anything_but_rate_limits_is_refused(org: Org) -> None:
    with pytest.raises(ValueError, match="rate_limits"):
        org.provider.declare(json.dumps({"organization": "elsewhere"}), org.store, org.clock)
