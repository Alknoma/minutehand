"""The Azure DevOps provider: the REST API, the seeded organization, and what people do to work items.

Everything a person does to a work item is a transition through `apply` (`ports.transitions`), by the person at the
run clock's time, recorded as actor PERSON with that person's user as `System.ChangedBy` or the comment's author: a
move to a state its workflow offers, a walk of such moves to a state that means an outcome, a comment, a
reassignment, a deletion. The scenario sets an outcome past the workflow (a fork's ticket edit).

A work item assigned to a person is work they carry (`ports.transitions.CarriesWork`): what holds it back is each
unfinished work item that is its predecessor (a Dependency link), and what is left of it is its Remaining Work, both
as Azure DevOps holds them.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from minutehand.adapters.providers.azure_devops import app as ado_app
from minutehand.adapters.providers.azure_devops import seed as ado_seed
from minutehand.adapters.providers.azure_devops import state, wire
from minutehand.adapters.providers.azure_devops.manifest import MANIFEST
from minutehand.adapters.providers.azure_devops.state import AdoWorld, item_ref
from minutehand.domain.errors import Rendered
from minutehand.domain.provider import Manifest, PersonChange, fault_fragment
from minutehand.domain.scenario import Person, Scenario, SeededTicket, TicketState
from minutehand.domain.transitions import (
    ASSIGNEE,
    COMMENT,
    DELETE,
    REASSIGN,
    Offer,
    OfferField,
    Transition,
    Waiting,
    content_of,
    ticket_acts,
)
from minutehand.domain.world import Actor, EntityKind, EntityRef
from minutehand.ports.clock import Clock
from minutehand.ports.provider import ASGIApp
from minutehand.ports.store import Store
from minutehand.ports.transitions import record

FINISHED = (wire.StateCategory.COMPLETED, wire.StateCategory.REMOVED)


class AzureDevOpsProvider:
    manifest: Manifest = MANIFEST
    seed_model = ado_seed.AzureDevOpsSeed

    def app(self, world: Store, clock: Clock) -> ASGIApp:
        return ado_app.build_app(world, clock)

    def error(self, status: int, code: str, message: str) -> Rendered:
        del code
        return wire.error_answer(status, message)

    def seed(self, scenario: Scenario, world: Store) -> None:
        ado_seed.seed(scenario, world)

    def declare(self, faults: str, world: Store, clock: Clock) -> None:
        """`AzureDevOpsSeed.rate_limits`, on a world already open: each answers its next calls 429."""
        limits = fault_fragment(ado_seed.AzureDevOpsSeed, faults, frozenset({"rate_limits"})).rate_limits
        AdoWorld(world).declare_limits(limits)
        del clock

    def change_person(self, change: PersonChange, person: Person, world: Store, clock: Clock) -> None:
        """An administrator disables or enables the person's access: their entitlement reads `status: disabled`
        (`AccessLevel.status`, the Member Entitlement Management description) until it is enabled again."""
        ado = AdoWorld(world)
        user = _user_of(ado, person)
        if user is None:
            raise ValueError(f"{person.key} has no Azure DevOps user")
        if change not in (PersonChange.DEACTIVATED, PersonChange.REACTIVATED):
            raise ValueError(f"azure_devops has no way to show a person {change.value}")
        active = change is PersonChange.REACTIVATED
        if user.active is active:
            raise ValueError(f"{person.key}'s Azure DevOps access is already {'active' if active else 'disabled'}")
        ado.write_user(user.model_copy(update={"active": active}), actor=Actor.SCENARIO)
        del clock

    # ------------------------------------------------------------------ transitions (`ProvidesTransitions`)

    def items_for(self, person: Person, world: Store) -> list[Waiting]:
        """Every work item assigned to the person whose state is not in the Completed or Removed category, as they
        read it: work they carry, due on its Target Date, ranked by its Priority (1 the most urgent)."""
        ado = AdoWorld(world)
        if not ado.seeded():
            return []
        user = _user_of(ado, person)
        if user is None:
            return []
        waiting: list[Waiting] = []
        for item in ado.every_item():
            if state.text_field(item.fields, state.ASSIGNED_TO) != user.id:
                continue
            here = _state(ado, item)
            if here.category in FINISHED:
                continue
            priority = item.fields[ado_seed.PRIORITY] if ado_seed.PRIORITY in item.fields else None
            target = state.text_field(item.fields, ado_seed.TARGET_DATE)
            waiting.append(
                Waiting(
                    item=item_ref(item.id),
                    state=here.name,
                    shown=_shown(ado, item),
                    work=True,
                    due=datetime.fromisoformat(target).date() if target is not None else None,
                    rank=priority - 1 if isinstance(priority, int) and priority >= 1 else None,
                )
            )
        return waiting

    def legal(self, item: EntityRef, by: Actor, who: Person | None, world: Store) -> list[Offer]:
        """The states the work item's workflow offers from its state, each taking a comment and saying what it
        means. Then, only for what the scenario has someone do: each other outcome as a walk of moves to it, a
        comment, a reassignment, the work item's deletion; for the scenario itself, each outcome set past the
        workflow."""
        del who
        ado = AdoWorld(world)
        found = _found(ado, item)
        kind = _kind(ado, found)
        here = _state(ado, found)
        if by is Actor.SCENARIO:
            outcomes = [
                Offer(name=outcome.value, to_state=target.name, means=outcome, unprompted=False)
                for outcome in TicketState
                if outcome is not here.category.outcome()
                and (target := next((s for s in kind.states if s.category.outcome() is outcome), None)) is not None
            ]
            return [*outcomes, *(o for o in ticket_acts(here.name) if o.name == REASSIGN)]
        direct = [
            Offer(
                name=target.name,
                to_state=target.name,
                means=target.category.outcome(),
                fields=[OfferField(name=COMMENT, description="A comment added to the work item as it moves")],
            )
            for target in kind.states
            if target.name != here.name and kind.may_move(here.name, target.name)
        ]
        walked: list[Offer] = []
        for outcome in TicketState:
            if outcome is here.category.outcome() or any(o.means is outcome for o in direct):
                continue
            route = _route(kind, here.name, outcome)
            if route is not None and route[-1] not in {o.name for o in direct}:
                walked.append(Offer(name=outcome.value, to_state=route[-1], means=outcome, unprompted=False))
        return [*direct, *walked, *ticket_acts(here.name)]

    async def apply(
        self, item: EntityRef, offer: str, by: Actor, who: Person | None, content: str, world: Store, clock: Clock
    ) -> Transition:
        """A move through the same code as `PATCH _apis/wit/workitems/{id}` setting System.State, as the person's
        user, with its comment added as `POST .../comments` adds one; a walk of such moves to an outcome; a comment,
        a reassignment or a deletion as the API makes them. The scenario sets an outcome past the workflow."""
        api = ado_app.build(world, clock)
        ado = api.world
        found = _found(ado, item)
        offered = next((o for o in self.legal(item, by, who, world) if o.name == offer), None)
        here = _state(ado, found)
        if offered is None:
            raise ValueError(f"work item {found.id} offers no transition {offer!r} from {here.name}")
        given = content_of(content, offered, who.key if who is not None else by.value)
        user = _user_of(ado, who) if who is not None else None
        if user is None and by is not Actor.SCENARIO:
            raise ValueError("an Azure DevOps move is made by a user: name the person who makes it")
        org = ado.organization().name
        if offer == COMMENT:
            if user is None:
                raise ValueError(f"a comment on work item {found.id} is written by a user: name the person")
            api.add_comment(found, given[COMMENT], by=user.id, actor=by)
        elif offer == REASSIGN:
            address = given[ASSIGNEE].strip() if ASSIGNEE in given else ""
            target = ado.user_by_mail(address) if address else None
            if address and target is None:
                raise ValueError(f"no Azure DevOps user has the mail {address}")
            operation = wire.PatchOperation(op="add", path=f"/fields/{state.ASSIGNED_TO}",
                                            value=target.id if target is not None else "")  # fmt: skip
            api.apply_patch(found, [operation], org=org, by=user.id if user is not None else None, actor=by)
        elif offer == DELETE:
            ado.delete_item(found, actor=by)
            return _recorded(world, item, offer, here.name, "deleted", by, who, content, clock)
        elif by is Actor.SCENARIO:
            stamp = wire.ado_time(clock.now())
            fields = dict(found.fields) | {state.STATE: offered.to_state, ado_seed.CHANGED_DATE: stamp,
                                           ado_seed.STATE_CHANGE_DATE: stamp}  # fmt: skip
            ado.write_item(found.model_copy(update={"fields": fields, "rev": found.rev + 1}), actor=by, create=False)
        else:
            assert user is not None
            kind = _kind(ado, found)
            route = [offered.to_state] if offered.means is None or offered.name != offered.means.value else None
            if route is None:
                assert offered.means is not None
                route = _route(kind, here.name, offered.means)
                if route is None:
                    raise ValueError(f"no moves lead from {here.name} to a state that is {offered.means.value}")
            current = found
            for step in route:
                operation = wire.PatchOperation(op="add", path=f"/fields/{state.STATE}", value=step)
                current = api.apply_patch(current, [operation], org=org, by=user.id, actor=by)
            if COMMENT in given and given[COMMENT].strip():
                api.add_comment(current, given[COMMENT], by=user.id, actor=by)
        return _recorded(world, item, offer, here.name, offered.to_state, by, who, content, clock)

    def seeded(self, scenario: Scenario, ticket: SeededTicket, world: Store) -> EntityRef | None:
        """The work item seeded from `ticket`, while it is there."""
        position = next(n for n, t in enumerate(scenario.tickets) if t is ticket)
        found = next((i for i in AdoWorld(world).every_item() if i.seededFrom == position), None)
        return item_ref(found.id) if found is not None else None

    def heard_of(self, item: EntityRef, who: Person | None, world: Store, clock: Clock) -> bool:
        """Never: this fake serves no service hooks, so the agent finds a person's move on its next read."""
        del item, who, world, clock
        return False

    # ------------------------------------------------------------------ work (`CarriesWork`)

    def holding(self, item: EntityRef, world: Store) -> list[EntityRef]:
        """Each work item this one depends on (the predecessor of a Dependency link whose successor it is) whose
        state is not in the Completed or Removed category, in the order the links were made."""
        ado = AdoWorld(world)
        found = _found(ado, item)
        held: list[EntityRef] = []
        for relation, _ in ado.relations(found):
            if relation.rel != state.DEPENDS_ON:
                continue
            other = ado.item(relation.target)
            if other is not None and _state(ado, other).category not in FINISHED:
                held.append(item_ref(other.id))
        return list(dict.fromkeys(held))

    def estimate(self, item: EntityRef, world: Store) -> timedelta | None:
        """The work item's Remaining Work, in hours as the taskboard shows it
        (https://learn.microsoft.com/en-us/azure/devops/boards/queries/query-numeric); None when it holds none."""
        found = _found(AdoWorld(world), item)
        left = found.fields[ado_seed.REMAINING_WORK] if ado_seed.REMAINING_WORK in found.fields else None
        if isinstance(left, bool) or not isinstance(left, int | float):
            return None
        return timedelta(hours=max(float(left), 0.0))


def _route(kind: wire.StoredType, start: str, outcome: TicketState) -> list[str] | None:
    """The fewest moves the workflow offers from `start` to a state that means `outcome`."""
    seen = {start}
    frontier: list[tuple[str, list[str]]] = [(start, [])]
    while frontier:
        here, path = frontier.pop(0)
        for target in kind.states:
            if target.name in seen or not kind.may_move(here, target.name):
                continue
            route = [*path, target.name]
            if target.category.outcome() is outcome:
                return route
            seen.add(target.name)
            frontier.append((target.name, route))
    return None


def _recorded(
    world: Store,
    item: EntityRef,
    offer: str,
    before: str,
    after: str,
    by: Actor,
    who: Person | None,
    content: str,
    clock: Clock,
) -> Transition:
    return record(
        world,
        Transition(
            provider=MANIFEST.key,
            item=item,
            name=offer,
            from_state=before,
            to_state=after,
            by=by,
            who=who.key if who is not None else None,
            content=content,
            at=clock.now(),
        ),
    )


def _shown(ado: AdoWorld, item: wire.StoredWorkItem) -> str:
    """The work item as its assignee reads it: id and title, state, priority, target date, description and comments,
    oldest first."""
    lines = [f"{state.text_field(item.fields, state.WORK_ITEM_TYPE)} {item.id}: {state.text_field(item.fields, state.TITLE)}",
             f"State: {state.text_field(item.fields, state.STATE)}"]  # fmt: skip
    if ado_seed.PRIORITY in item.fields:
        lines.append(f"Priority: {item.fields[ado_seed.PRIORITY]}")
    target = state.text_field(item.fields, ado_seed.TARGET_DATE)
    if target is not None:
        lines.append(f"Target date: {target[:10]}")
    described = state.text_field(item.fields, state.DESCRIPTION)
    if described:
        lines += ["", described]
    for comment in ado.comments(item.id):
        author = ado.user(comment.createdBy)
        lines.append(f"[{comment.createdDate:%Y-%m-%d %H:%M} UTC] {author.displayName if author else 'Someone'}: "
                     f"{comment.text}")  # fmt: skip
    return "\n".join(lines)


def _user_of(ado: AdoWorld, person: Person) -> wire.StoredUser | None:
    return ado.user_by_mail(person.email) if person.email is not None else None


def _found(ado: AdoWorld, ticket: EntityRef) -> wire.StoredWorkItem:
    if ticket.provider != MANIFEST.key or ticket.kind is not EntityKind.TICKET:
        raise ValueError(f"{ticket.provider} {ticket.kind.value} {ticket.external_id} is not an Azure DevOps work item")
    found = ado.item(int(ticket.external_id)) if ticket.external_id.isdigit() else None
    if found is None:
        raise LookupError(f"no Azure DevOps work item {ticket.external_id} in this run")
    return found


def _kind(ado: AdoWorld, item: wire.StoredWorkItem) -> wire.StoredType:
    project = ado.project(item.project)
    kind = project.work_item_type(state.text_field(item.fields, state.WORK_ITEM_TYPE) or "") if project else None
    if kind is None:
        raise LookupError(f"work item {item.id} is of a type its project has not got")
    return kind


def _state(ado: AdoWorld, item: wire.StoredWorkItem) -> wire.StoredState:
    found = _kind(ado, item).state(state.text_field(item.fields, state.STATE) or "")
    if found is None:
        raise LookupError(f"work item {item.id} is in a state its type has not got")
    return found


def build() -> AzureDevOpsProvider:
    """A `Provider` that also `ProvidesTransitions`, `CarriesWork`, `HoldsSeeded`, `DeclaresFaults` and
    `ChangesPeople`."""
    return AzureDevOpsProvider()
