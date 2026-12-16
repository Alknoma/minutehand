"""The Linear workspace as entities in the run's store.

| Linear thing     | `EntityKind` | external id         | parent |
|---|---|---|---|
| organization     | RECORD  | its UUID                  | `ORGANIZATION` |
| user             | RECORD  | its UUID                  | `USERS` |
| team             | RECORD  | its UUID                  | `TEAMS` |
| workflow state   | RECORD  | its UUID                  | `STATES` |
| label            | RECORD  | its UUID                  | `LABELS` |
| cycle            | RECORD  | its UUID                  | `CYCLES` |
| team membership  | RECORD  | its UUID                  | `MEMBERSHIPS` |
| credential       | RECORD  | UUID derived from the key | `CREDENTIALS` |
| issue relation   | RECORD  | its UUID                  | `RELATIONS` |
| issue            | TICKET  | its UUID                  | its team's UUID |
| trashed issue    | RECORD  | the issue's UUID          | `TRASH` |
| comment          | COMMENT | its UUID                  | its issue's UUID |

Every id is a lower-case UUID, as Linear's are ("The resource's unique UUID", the schema's `Node.id`). A seeded one
is derived from the scenario's own names, the same in every run; one the API mints is derived from the log's position
when the call came and what it made, so no two calls mint the same one. A key is never stored: its credential's id
is derived from it, and a key is looked up by deriving the id again.

Nothing here is held between calls: every read is a query of the store.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime

from minutehand.adapters.providers.linear import wire
from minutehand.adapters.providers.linear.manifest import MANIFEST
from minutehand.domain.scenario import TicketState
from minutehand.domain.transitions import Transition, transition_change
from minutehand.domain.world import (
    Actor,
    Change,
    EntityKind,
    EntityRef,
    MessageSnapshot,
    Operation,
    Stored,
    TicketSnapshot,
    WorldEvent,
)
from minutehand.ports.store import Store

ORGANIZATION = "organization"
USERS = "users"
TEAMS = "teams"
STATES = "workflow_states"
LABELS = "labels"
CYCLES = "cycles"
MEMBERSHIPS = "team_memberships"
CREDENTIALS = "credentials"
RELATIONS = "issue_relations"
TRASH = "trash"

WORKSPACE_NAME = "Simulated Workspace"
WORKSPACE_URL_KEY = "simulated"
AGENT_NAME = "Agent"
AGENT_EMAIL = "agent@workspace.example"

DEFAULT_STATES: list[tuple[str, wire.StateType]] = [
    ("Backlog", wire.StateType.BACKLOG),
    ("Todo", wire.StateType.UNSTARTED),
    ("In Progress", wire.StateType.STARTED),
    ("Done", wire.StateType.COMPLETED),
    ("Canceled", wire.StateType.CANCELED),
]
"""A new team's statuses: "Backlog, Todo, In Progress, Done, and Canceled", in the Backlog, Unstarted, Started,
Completed and Canceled categories (https://linear.app/docs/configuring-workflows)."""

_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://api.linear.app/graphql")
_SCAN = 1000


def derived(*parts: str) -> str:
    """A lower-case UUID, the same for the same parts in every run."""
    return str(uuid.uuid5(_NAMESPACE, "\x1f".join(parts)))


ORGANIZATION_ID = derived("organization")
AGENT_ID = derived("user", "agent")


def user_id(person_key: str) -> str:
    return derived("user", "person", person_key)


def team_id(name: str) -> str:
    return derived("team", name)


def state_id(team: str, name: str) -> str:
    return derived("state", team, name)


def label_id(name: str) -> str:
    return derived("label", name)


def cycle_id(team: str, number: int) -> str:
    return derived("cycle", team, str(number))


def membership_id(team: str, user: str) -> str:
    return derived("membership", team, user)


def credential_id(key: str) -> str:
    return derived("credential", key)


def issue_ref(issue: str) -> EntityRef:
    return EntityRef(provider=MANIFEST.key, kind=EntityKind.TICKET, external_id=issue)


def comment_ref(comment: str) -> EntityRef:
    return EntityRef(provider=MANIFEST.key, kind=EntityKind.COMMENT, external_id=comment)


def record_ref(record: str) -> EntityRef:
    return EntityRef(provider=MANIFEST.key, kind=EntityKind.RECORD, external_id=record)


class LinearWorld:
    """Typed reads and writes of one run's Linear entities."""

    def __init__(self, store: Store) -> None:
        self._store = store

    @property
    def store(self) -> Store:
        return self._store

    # ------------------------------------------------------------------ ids

    def mint(self, *what: str) -> str:
        """A new UUID for something the API makes now: from the log's position and what it is, so a second thing
        made in the same call is told apart by `what`."""
        return derived("minted", str(self._store.head()), *what)

    # ------------------------------------------------------------------ reads

    def _pages(self, kind: EntityKind, parent: str) -> Iterator[Stored]:
        after: str | None = None
        while True:
            found = self._store.children(MANIFEST.key, kind, parent, after=after, limit=_SCAN)
            yield from found
            if len(found) < _SCAN:
                return
            after = found[-1].entity.external_id

    def _record(self, record: str) -> wire.AnyRecord | None:
        if not wire.is_uuid(record):
            return None
        stored = self._store.get(record_ref(record.lower()))
        return None if stored is None else wire.parse_record(stored.body)

    def _records(self, parent: str) -> list[wire.AnyRecord]:
        return [wire.parse_record(s.body) for s in self._pages(EntityKind.RECORD, parent)]

    def organization(self) -> wire.LinearOrganization:
        found = self._record(ORGANIZATION_ID)
        if not isinstance(found, wire.LinearOrganization):
            raise LookupError("the linear workspace was never seeded")
        return found

    def user(self, user: str) -> wire.LinearUser | None:
        found = self._record(user)
        return found if isinstance(found, wire.LinearUser) else None

    def users(self) -> list[wire.LinearUser]:
        return _oldest([u for u in self._records(USERS) if isinstance(u, wire.LinearUser)])

    def user_by_email(self, email: str) -> wire.LinearUser | None:
        wanted = email.strip().lower()
        return next((u for u in self.users() if u.email.lower() == wanted), None)

    def team(self, team: str) -> wire.LinearTeam | None:
        found = self._record(team)
        return found if isinstance(found, wire.LinearTeam) else None

    def teams(self) -> list[wire.LinearTeam]:
        return _oldest([t for t in self._records(TEAMS) if isinstance(t, wire.LinearTeam)])

    def ancestors(self, team: wire.LinearTeam) -> list[wire.LinearTeam]:
        """The teams above `team`, nearest first: "the parent team and all teams above it in the hierarchy. The team
        itself is excluded" (`TeamFilter.ancestors`, the schema)."""
        found: list[wire.LinearTeam] = []
        above = self.team(team.parent) if team.parent is not None else None
        while above is not None and above not in found:
            found.append(above)
            above = self.team(above.parent) if above.parent is not None else None
        return found

    def team_by_key(self, key: str) -> wire.LinearTeam | None:
        return next((t for t in self.teams() if t.key.upper() == key.upper()), None)

    def state(self, state: str) -> wire.LinearState | None:
        found = self._record(state)
        return found if isinstance(found, wire.LinearState) else None

    def states(self, team: str | None = None) -> list[wire.LinearState]:
        found = [s for s in self._records(STATES) if isinstance(s, wire.LinearState)]
        return sorted(
            [s for s in found if team is None or s.team == team],
            key=lambda s: (s.created_at, s.position if s.position is not None else 0.0, s.id),
        )

    def label(self, label: str) -> wire.LinearLabel | None:
        found = self._record(label)
        return found if isinstance(found, wire.LinearLabel) else None

    def labels(self) -> list[wire.LinearLabel]:
        return _oldest([lb for lb in self._records(LABELS) if isinstance(lb, wire.LinearLabel)])

    def clash(self, labels: list[str]) -> wire.LinearLabel | None:
        """The single-select group two of `labels` belong to, if any: "labels within groups are exclusive, so when
        applying labels to issues only one label from each group may be applied"
        (https://linear.app/changelog/2022-11-10-label-groups)."""
        held: set[str] = set()
        for label_id in labels:
            label = self.label(label_id)
            group = self.label(label.parent) if label is not None and label.parent is not None else None
            if group is None or not group.exclusive:
                continue
            if group.id in held:
                return group
            held.add(group.id)
        return None

    def cycle(self, cycle: str) -> wire.LinearCycle | None:
        found = self._record(cycle)
        return found if isinstance(found, wire.LinearCycle) else None

    def cycles(self) -> list[wire.LinearCycle]:
        return _oldest([c for c in self._records(CYCLES) if isinstance(c, wire.LinearCycle)])

    def membership(self, membership: str) -> wire.LinearMembership | None:
        found = self._record(membership)
        return found if isinstance(found, wire.LinearMembership) else None

    def memberships(self) -> list[wire.LinearMembership]:
        return _oldest([m for m in self._records(MEMBERSHIPS) if isinstance(m, wire.LinearMembership)])

    def members(self, team: str) -> list[wire.LinearUser]:
        found = [self.user(m.user) for m in self.memberships() if m.team == team]
        return [u for u in found if u is not None]

    def credential(self, key: str) -> wire.LinearCredential | None:
        found = self._record(credential_id(key))
        return found if isinstance(found, wire.LinearCredential) else None

    def relations(self) -> list[wire.LinearRelation]:
        return _oldest([r for r in self._records(RELATIONS) if isinstance(r, wire.LinearRelation)])

    def issue(self, issue: str) -> wire.LinearIssue | None:
        """The issue, in its team or in the trash."""
        if not wire.is_uuid(issue):
            return None
        stored = self._store.get(issue_ref(issue.lower()))
        if stored is not None:
            return wire.parse_issue(stored.body)
        trashed = self._record(issue)
        return trashed.issue if isinstance(trashed, wire.LinearTrashed) else None

    def in_team(self, issue: str) -> wire.LinearIssue | None:
        """The issue while it is in its team, not in the trash."""
        stored = self._store.get(issue_ref(issue.lower())) if wire.is_uuid(issue) else None
        return None if stored is None else wire.parse_issue(stored.body)

    def issue_by_identifier(self, identifier: str) -> wire.LinearIssue | None:
        """The issue a human-readable identifier (`ENG-123`) names: its team's key and its number there."""
        parts = wire.identifier_parts(identifier)
        if parts is None:
            return None
        team = self.team_by_key(parts[0])
        if team is None:
            return None
        return next((i for i in self.team_issues(team.id) if i.number == parts[1]), None)

    def team_issues(self, team: str) -> list[wire.LinearIssue]:
        """The team's issues, those in the trash among them."""
        live = [wire.parse_issue(s.body) for s in self._pages(EntityKind.TICKET, team)]
        return [*live, *(i for i in self.trashed() if i.team == team)]

    def trashed(self) -> list[wire.LinearIssue]:
        return [r.issue for r in self._records(TRASH) if isinstance(r, wire.LinearTrashed)]

    def issues(self) -> list[wire.LinearIssue]:
        """Every issue of every team, trashed ones among them, oldest first."""
        found: list[wire.LinearIssue] = []
        for team in self.teams():
            found += self.team_issues(team.id)
        return _oldest(found)

    def comment(self, comment: str) -> wire.LinearComment | None:
        if not wire.is_uuid(comment):
            return None
        stored = self._store.get(comment_ref(comment.lower()))
        return None if stored is None else wire.parse_comment(stored.body)

    def comments(self, issue: str) -> list[wire.LinearComment]:
        return _oldest([wire.parse_comment(s.body) for s in self._pages(EntityKind.COMMENT, issue)])

    def every_comment(self) -> list[wire.LinearComment]:
        found: list[wire.LinearComment] = []
        for issue in self.issues():
            found += self.comments(issue.id)
        return _oldest(found)

    def identifier(self, issue: wire.LinearIssue) -> str:
        """`Issue.identifier`: the team key and the issue's number ("Combine it with the team key to form an
        identifier such as ENG-123", the schema's `Issue.number`)."""
        team = self.team(issue.team)
        if team is None:
            raise LookupError(f"linear issue {issue.id} names a team the world does not hold")
        return f"{team.key}-{issue.number}"

    def state_of(self, issue: wire.LinearIssue) -> wire.LinearState:
        found = self.state(issue.state)
        if found is None:
            raise LookupError(f"linear issue {issue.id} is in a workflow state the world does not hold")
        return found

    def means(self, issue: wire.LinearIssue) -> TicketState:
        return wire.MEANS[self.state_of(issue).type]

    def snapshot(self, issue: wire.LinearIssue) -> TicketSnapshot:
        assignee = self.user(issue.assignee) if issue.assignee is not None else None
        team = self.team(issue.team)
        return TicketSnapshot(
            title=issue.title,
            body=issue.description or "",
            project=team.name if team is not None else None,
            assignee_email=assignee.email if assignee is not None else None,
            state=self.means(issue),
        )

    # ------------------------------------------------------------------ writes

    def put_record(
        self, record: wire.AnyRecord, *, parent: str, actor: Actor, operation: Operation = Operation.CREATE
    ) -> WorldEvent:
        return self._store.apply(
            Change(
                entity=record_ref(record.id),
                operation=operation,
                actor=actor,
                body=wire.dump(record),
                parent=parent,
            )
        )

    def put_issue(
        self,
        issue: wire.LinearIssue,
        *,
        operation: Operation,
        actor: Actor,
        who: str | None = None,
        content: str = "{}",
    ) -> WorldEvent:
        """The issue's new version; when its workflow state changed, the move recorded once as a transition named for
        the state it reached, by whoever made it (`who`, a person's key), carrying `content`."""
        was = self.issue(issue.id) if operation is Operation.UPDATE else None
        if was is not None and was.trashed:
            return self.put_record(
                wire.LinearTrashed(id=issue.id, issue=issue), parent=TRASH, actor=actor, operation=Operation.UPDATE
            )
        written = self._store.apply(
            Change(
                entity=issue_ref(issue.id),
                operation=operation,
                actor=actor,
                body=wire.dump(issue),
                parent=issue.team,
                after=self.snapshot(issue),
            )
        )
        if was is not None and was.state != issue.state:
            moved = Transition(
                provider=MANIFEST.key,
                item=issue_ref(issue.id),
                name=self.state_of(issue).name,
                from_state=self.state_of(was).name,
                to_state=self.state_of(issue).name,
                by=actor,
                who=who,
                content=content,
                at=written.sim_time,
            )
            self._store.apply(transition_change(moved, at_seq=self._store.head() + 1))
        return written

    def delete_record(self, record: str, *, parent: str, actor: Actor) -> WorldEvent:
        return self._store.apply(
            Change(entity=record_ref(record), operation=Operation.DELETE, actor=actor, parent=parent)
        )

    def trash(self, issue: wire.LinearIssue, *, actor: Actor) -> WorldEvent:
        """The issue moved to the trash: gone from its team, as a delete is, and kept where `issue(id:)` reads it."""
        written = self._store.apply(
            Change(entity=issue_ref(issue.id), operation=Operation.DELETE, actor=actor, parent=issue.team)
        )
        self.put_record(wire.LinearTrashed(id=issue.id, issue=issue), parent=TRASH, actor=actor)
        return written

    def put_comment(self, comment: wire.LinearComment, *, actor: Actor) -> WorldEvent:
        return self._store.apply(
            Change(
                entity=comment_ref(comment.id),
                operation=Operation.CREATE,
                actor=actor,
                body=wire.dump(comment),
                parent=comment.issue,
                after=MessageSnapshot(text=comment.body, channel=comment.issue, thread_of=comment.issue),
            )
        )

    def saw(self, ref: EntityRef, operation: Operation) -> WorldEvent:
        """Record that the agent read or searched something. It changes nothing."""
        return self._store.apply(Change(entity=ref, operation=operation, actor=Actor.AGENT))

    # ------------------------------------------------------------------ moves

    def moved(self, issue: wire.LinearIssue, state: wire.LinearState, now: datetime) -> wire.LinearIssue:
        """The issue in `state`, with the times its schema keeps of the categories it enters: `startedAt` ("Time the
        issue entered a started status. Cleared when moved back to triage, backlog, or an unstarted status"),
        `completedAt` ("Time the issue entered a completed status. Null when it is not completed") and `canceledAt`
        ("Time the issue entered a canceled or duplicate status. Cleared when it leaves those status types")."""
        at = wire.stamp(now)
        before = self.state(issue.state)
        entered = before is None or before.type is not state.type
        kind = state.type
        started = issue.started_at
        if kind in (wire.StateType.TRIAGE, wire.StateType.BACKLOG, wire.StateType.UNSTARTED):
            started = None
        elif kind is wire.StateType.STARTED and entered:
            started = at
        return issue.model_copy(
            update={
                "state": state.id,
                "started_at": started,
                "completed_at": (at if entered else issue.completed_at) if kind is wire.StateType.COMPLETED else None,
                "canceled_at": (at if entered else issue.canceled_at) if kind in _CANCELED else None,
                "updated_at": at,
            }
        )


Dated = (
    wire.LinearUser
    | wire.LinearTeam
    | wire.LinearLabel
    | wire.LinearCycle
    | wire.LinearMembership
    | wire.LinearRelation
    | wire.LinearIssue
    | wire.LinearComment
)


_CANCELED = (wire.StateType.CANCELED, wire.StateType.DUPLICATE)
"""`canceledAt`: "Time the issue entered a canceled or duplicate status"."""


def _oldest[Made: Dated](items: list[Made]) -> list[Made]:
    """By when each was made, then by id: Linear's order before its pages turn it ("By default results are ordered by
    `createdAt` field", https://linear.app/developers/pagination)."""
    return sorted(items, key=lambda i: (i.created_at, i.id))
