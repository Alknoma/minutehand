"""The Linear provider: the GraphQL API, the seeded workspace, and issues people move through their team's workflow.

An issue assigned to a person is work they carry (`ports.transitions.CarriesWork`), ranked by its priority ("0 = No
priority, 1 = Urgent, 2 = High, 3 = Medium, 4 = Low", `Issue.priority`), due on its `dueDate`; what holds it back is
each issue that blocks it ("For a blocks relation, the source issue blocks this issue", `Issue.inverseRelations`)
that is not finished. An estimate is points in the team's scale, not time, so no issue holds work left that this fake
can say. Linear pushes nothing here: no webhook is served, so a person's move is found on the agent's next read.
"""

from __future__ import annotations

from datetime import date, timedelta

from minutehand.adapters.providers.linear import wire
from minutehand.adapters.providers.linear.app import build_app
from minutehand.adapters.providers.linear.manifest import MANIFEST
from minutehand.adapters.providers.linear.seed import LinearSeed, issue_id, seed
from minutehand.adapters.providers.linear.state import LinearWorld, issue_ref, user_id
from minutehand.domain.errors import Rendered
from minutehand.domain.provider import Manifest
from minutehand.domain.scenario import FINISHED, Person, Scenario, SeededTicket
from minutehand.domain.transitions import (
    ASSIGNEE,
    COMMENT,
    DELETE,
    DELETED,
    REASSIGN,
    Offer,
    OfferField,
    Transition,
    Waiting,
    content_of,
    item_parent,
    ticket_acts,
)
from minutehand.domain.world import Actor, EntityKind, EntityRef, Operation, TransitionSnapshot
from minutehand.ports.clock import Clock
from minutehand.ports.provider import ASGIApp
from minutehand.ports.store import Store
from minutehand.ports.transitions import record


class LinearProvider:
    manifest: Manifest = MANIFEST
    seed_model = LinearSeed

    def app(self, world: Store, clock: Clock) -> ASGIApp:
        return build_app(world, clock)

    def error(self, status: int, code: str, message: str) -> Rendered:
        return wire.error_answer(status, code, message)

    def seed(self, scenario: Scenario, world: Store) -> None:
        seed(scenario, world)

    # -- transitions (`ProvidesTransitions`) ---------------------------------------------------------------------

    def items_for(self, person: Person, world: Store) -> list[Waiting]:
        """Every issue assigned to the person that is neither finished nor in the trash, as they read it in Linear:
        work they carry, due on its `dueDate`, ranked by its priority."""
        linear = LinearWorld(world)
        user = linear.user_by_email(person.held_email(MANIFEST.key, "every Linear account signs in with an email"))
        if user is None:
            return []
        waiting: list[Waiting] = []
        for issue in linear.issues():
            if issue.assignee != user.id or issue.archived_at is not None or linear.means(issue) in FINISHED:
                continue
            waiting.append(
                Waiting(
                    item=issue_ref(issue.id),
                    state=linear.state_of(issue).name,
                    shown=_shown(linear, issue),
                    work=True,
                    due=date.fromisoformat(issue.due_date) if issue.due_date is not None else None,
                    rank=issue.priority - 1 if issue.priority > 0 else None,
                )
            )
        return waiting

    def legal(self, item: EntityRef, by: Actor, who: Person | None, world: Store) -> list[Offer]:
        """Every other workflow state of the issue's team, by its name, meaning what its category means, each with a
        comment; then, only for what the scenario has someone do, a comment, a reassignment, the issue's deletion."""
        del by, who
        linear = LinearWorld(world)
        issue = _issue(linear, item)
        now = linear.state_of(issue)
        moves = [
            Offer(
                name=s.name,
                to_state=s.name,
                means=wire.MEANS[s.type],
                fields=[OfferField(name=COMMENT, description="A comment added to the issue as it moves")],
            )
            for s in linear.states(issue.team)
            if s.id != now.id
        ]
        return [*moves, *ticket_acts(now.name)]

    async def apply(
        self, item: EntityRef, offer: str, by: Actor, who: Person | None, content: str, world: Store, clock: Clock
    ) -> Transition:
        """The person moves the issue to the workflow state named, comments, reassigns it, or deletes it (to the
        trash, as `issueDelete` does), as themselves; the scenario does it as no one."""
        linear = LinearWorld(world)
        issue = _issue(linear, item)
        found = next((o for o in self.legal(item, by, who, world) if o.name == offer), None)
        if found is None:
            raise ValueError(f"linear issue {issue.id} offers no move to {offer!r}")
        if who is None and by is not Actor.SCENARIO:
            raise ValueError("a linear issue is changed by a person: name them")
        given = content_of(content, found, who.key if who is not None else by.value)
        before = linear.state_of(issue).name
        now = clock.now()
        at = wire.stamp(now)
        if offer == COMMENT:
            if who is None:
                raise ValueError(f"a comment on linear issue {issue.id} is written by a person: name them")
            _comment(linear, issue, given[COMMENT], who, by, at)
            return _recorded(world, item, offer, before, before, by, who, content, clock)
        if offer == REASSIGN:
            address = given[ASSIGNEE].strip() if ASSIGNEE in given else ""
            user = linear.user_by_email(address) if address else None
            if address and user is None:
                raise ValueError(f"no linear user has the email {address}")
            changed = issue.model_copy(update={"assignee": user.id if user is not None else None, "updated_at": at})
            linear.put_issue(changed, operation=Operation.UPDATE, actor=by)
            return _recorded(world, item, offer, before, before, by, who, content, clock)
        if offer == DELETE:
            linear.trash(issue.model_copy(update={"archived_at": at, "trashed": True}), actor=by)
            return _recorded(world, item, offer, before, DELETED, by, who, content, clock)
        target = next(s for s in linear.states(issue.team) if s.name == offer)
        moved = linear.moved(issue, target, now)
        person = who.key if who is not None else None
        linear.put_issue(moved, operation=Operation.UPDATE, actor=by, who=person, content=content)
        if COMMENT in given and given[COMMENT].strip() and who is not None:
            _comment(linear, issue, given[COMMENT], who, by, at)
        moves = world.children(MANIFEST.key, EntityKind.TRANSITION, item_parent(item), limit=1000)
        last = max(moves, key=lambda s: s.seq)
        event = next(e for e in world.events(since=last.seq - 1) if e.seq == last.seq)
        assert isinstance(event.after, TransitionSnapshot)
        return Transition.of(event)

    def seeded(self, scenario: Scenario, ticket: SeededTicket, world: Store) -> EntityRef | None:
        """The issue seeded from `ticket`, while it is there."""
        issue = LinearWorld(world).in_team(issue_id(scenario, ticket))
        return issue_ref(issue.id) if issue is not None else None

    def heard_of(self, item: EntityRef, who: Person | None, world: Store, clock: Clock) -> bool:
        """Never: this fake serves no webhook, so the agent finds a person's move on its next read."""
        del who, clock
        _issue(LinearWorld(world), item)
        return False

    # -- work (`CarriesWork`) ------------------------------------------------------------------------------------

    def holding(self, item: EntityRef, world: Store) -> list[EntityRef]:
        """Each issue that blocks this one and is not finished, and not in the trash."""
        linear = LinearWorld(world)
        issue = _issue(linear, item)
        held: list[EntityRef] = []
        for relation in linear.relations():
            if relation.type is not wire.RelationType.BLOCKS or relation.related != issue.id:
                continue
            blocker = linear.issue(relation.issue)
            if blocker is not None and blocker.archived_at is None and linear.means(blocker) not in FINISHED:
                held.append(issue_ref(blocker.id))
        return held

    def estimate(self, item: EntityRef, world: Store) -> timedelta | None:
        """None: `Issue.estimate` is "The numeric estimate in the team's configured scale" (points, or T-shirt sizes
        stored as numbers), not time, and Linear logs no time against an issue."""
        _issue(LinearWorld(world), item)
        return None


def _comment(linear: LinearWorld, issue: wire.LinearIssue, text: str, who: Person, by: Actor, at: str) -> None:
    linear.put_comment(
        wire.LinearComment(
            id=linear.mint("comment", who.key),
            issue=issue.id,
            body=text,
            user=user_id(who.key),
            created_at=at,
            updated_at=at,
        ),
        actor=by,
    )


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
    """A comment, a reassignment or a deletion, recorded once as the move it is."""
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


def _shown(linear: LinearWorld, issue: wire.LinearIssue) -> str:
    """The issue as its assignee reads it: its identifier and title, status, description and comments, oldest first."""
    lines = [f"{linear.identifier(issue)} {issue.title}", f"Status: {linear.state_of(issue).name}"]
    if issue.description:
        lines += ["", issue.description]
    for comment in linear.comments(issue.id):
        author = linear.user(comment.user) if comment.user is not None else None
        lines.append(f"{author.name if author else 'Someone'}: {comment.body}")
    return "\n".join(lines)


def _issue(linear: LinearWorld, ticket: EntityRef) -> wire.LinearIssue:
    if ticket.provider != MANIFEST.key or ticket.kind is not EntityKind.TICKET:
        raise ValueError(f"{ticket} is not a linear issue")
    issue = linear.issue(ticket.external_id)
    if issue is None:
        raise LookupError(f"no linear issue {ticket.external_id} in the world: it was deleted or never created")
    return issue


def build() -> LinearProvider:
    """A `Provider` that also `ProvidesTransitions`, `CarriesWork` and `HoldsSeeded`."""
    return LinearProvider()
