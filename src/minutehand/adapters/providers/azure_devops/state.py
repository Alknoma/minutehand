"""The Azure DevOps organization as entities in the run's store.

| Azure DevOps thing | `EntityKind` | external id | parent |
|---|---|---|---|
| the organization (its name, the agent's user, its rate limits) | RECORD | `organization` | `organization` |
| user (a Graph user and its entitlement) | RECORD | `user:<id>` | `users` |
| credential (a personal access token) | RECORD | `credential:<n>` | `credentials` |
| project (its process, work item types and iterations) | RECORD | `project:<id>` | `projects` |
| team | RECORD | `team:<id>` | `team:<project id>` |
| project-creation operation | RECORD | `operation:<id>` | `operations` |
| a rate limit's spent calls | RECORD | `fault:<n>` | `faults` |
| work item | TICKET | its id | the project's id |
| comment | COMMENT | its id | the work item's id |

A work item's id is an integer unique in the organization. One the seed writes is `1` plus a digest of what it is (its
ticket's key, or its project, title and place among tickets of that title) modulo 9000, so seeding more into an open
world moves nothing already there; one minted while the world runs is `10000` plus the sequence of the event that
writes it, above every seeded one. A comment is numbered the same way: seeded `1000000 + work item id * 1000 + its
place`, minted `10000` plus the event's sequence. A deleted work item's entity is deleted: it is in the recycle bin,
which this fake does not serve.

Nothing here is held between calls: every read is a query of the store.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator

from minutehand.adapters.providers.azure_devops import wire
from minutehand.adapters.providers.azure_devops.manifest import MANIFEST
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
CREDENTIALS = "credentials"
PROJECTS = "projects"
OPERATIONS = "operations"
FAULTS = "faults"

_SCAN = 1000
SEEDED_ITEM_ROOM = 9000
MINTED = 10000
"""Every id minted while the world runs is this plus the sequence of the event that writes it."""
SEEDED_COMMENTS = 1_000_000


def seeded_item_ids(identities: list[str]) -> dict[str, int]:
    """Each seeded work item's id, by what it is, never by where it sits among the scenario's tickets. Two that land
    on one number are told apart in the order of what they are."""
    if len(identities) > SEEDED_ITEM_ROOM:
        raise ValueError(f"an Azure DevOps seed holds at most {SEEDED_ITEM_ROOM} work items")
    taken: set[int] = set()
    found: dict[str, int] = {}
    for identity in sorted(identities, key=lambda i: (_digest(i), i)):
        n = _digest(identity)
        while n in taken:
            n = (n + 1) % SEEDED_ITEM_ROOM
        taken.add(n)
        found[identity] = 1 + n
    return found


def _digest(identity: str) -> int:
    return int(hashlib.sha256(f"azure devops work item\x1f{identity}".encode()).hexdigest(), 16) % SEEDED_ITEM_ROOM


def seeded_comment_id(item: int, n: int) -> int:
    if not 0 <= n < 1000:
        raise ValueError("a seeded Azure DevOps work item holds at most 1000 comments")
    return SEEDED_COMMENTS + item * 1000 + n


def _ref(kind: EntityKind, external_id: str) -> EntityRef:
    return EntityRef(provider=MANIFEST.key, kind=kind, external_id=external_id)


def organization_ref() -> EntityRef:
    return _ref(EntityKind.RECORD, ORGANIZATION)


def user_ref(user: str) -> EntityRef:
    return _ref(EntityKind.RECORD, f"user:{user}")


def credential_ref(credential: str) -> EntityRef:
    return _ref(EntityKind.RECORD, f"credential:{credential}")


def project_ref(project: str) -> EntityRef:
    return _ref(EntityKind.RECORD, f"project:{project}")


def team_ref(team: str) -> EntityRef:
    return _ref(EntityKind.RECORD, f"team:{team}")


def operation_ref(operation: str) -> EntityRef:
    return _ref(EntityKind.RECORD, f"operation:{operation}")


def fault_ref(index: str) -> EntityRef:
    return _ref(EntityKind.RECORD, f"fault:{index}")


DECLARED_LIMITS = _ref(EntityKind.RECORD, "declared-limits")


def item_ref(item: int) -> EntityRef:
    return _ref(EntityKind.TICKET, str(item))


def comment_ref(comment: int) -> EntityRef:
    return _ref(EntityKind.COMMENT, str(comment))


LINKS = {
    "System.LinkTypes.Hierarchy-Reverse": "System.LinkTypes.Hierarchy-Forward",
    "System.LinkTypes.Hierarchy-Forward": "System.LinkTypes.Hierarchy-Reverse",
    "System.LinkTypes.Dependency-Reverse": "System.LinkTypes.Dependency-Forward",
    "System.LinkTypes.Dependency-Forward": "System.LinkTypes.Dependency-Reverse",
    "System.LinkTypes.Related": "System.LinkTypes.Related",
    "System.LinkTypes.Duplicate-Forward": "System.LinkTypes.Duplicate-Reverse",
    "System.LinkTypes.Duplicate-Reverse": "System.LinkTypes.Duplicate-Forward",
}
"""The work item link types served, each with the type its other end reads
(https://learn.microsoft.com/en-us/azure/devops/boards/queries/link-type-reference)."""
DEPENDS_ON = "System.LinkTypes.Dependency-Reverse"
"""The reverse end of a dependency: the item holding it is the successor, the item it names its predecessor."""
PARENT_OF = "System.LinkTypes.Hierarchy-Reverse"
"""The reverse end of a hierarchy link: the item it names is the holder's parent."""

TITLE = "System.Title"
DESCRIPTION = "System.Description"
STATE = "System.State"
ASSIGNED_TO = "System.AssignedTo"
WORK_ITEM_TYPE = "System.WorkItemType"
TAGS = "System.Tags"


class AdoWorld:
    """Typed reads and writes of one run's Azure DevOps organization."""

    def __init__(self, store: Store) -> None:
        self._store = store

    @property
    def store(self) -> Store:
        return self._store

    # ------------------------------------------------------------------ reads

    def _all(self, kind: EntityKind, parent: str) -> Iterator[Stored]:
        after: str | None = None
        while True:
            page = self._store.children(MANIFEST.key, kind, parent, after=after, limit=_SCAN)
            yield from page
            if len(page) < _SCAN:
                return
            after = page[-1].entity.external_id

    def seeded(self) -> bool:
        return self._store.get(organization_ref()) is not None

    def organization(self) -> wire.StoredOrganization:
        stored = self._store.get(organization_ref())
        if stored is None:
            raise LookupError("the Azure DevOps organization was never seeded")
        return wire.parse(wire.StoredOrganization, stored.body)

    def users(self) -> list[wire.StoredUser]:
        found = [wire.parse(wire.StoredUser, s.body) for s in self._all(EntityKind.RECORD, USERS)]
        return sorted(found, key=lambda u: (u.displayName.lower(), u.id))

    def user(self, user: str) -> wire.StoredUser | None:
        stored = self._store.get(user_ref(user))
        return None if stored is None else wire.parse(wire.StoredUser, stored.body)

    def user_by_mail(self, mail: str) -> wire.StoredUser | None:
        wanted = mail.strip().lower()
        return next((u for u in self.users() if u.mail.lower() == wanted), None)

    def user_by_descriptor(self, descriptor: str) -> wire.StoredUser | None:
        return next((u for u in self.users() if u.descriptor == descriptor), None)

    def credentials(self) -> list[wire.StoredCredential]:
        return [wire.parse(wire.StoredCredential, s.body) for s in self._all(EntityKind.RECORD, CREDENTIALS)]

    def projects(self) -> list[wire.StoredProject]:
        found = [wire.parse(wire.StoredProject, s.body) for s in self._all(EntityKind.RECORD, PROJECTS)]
        return sorted(found, key=lambda p: p.name.lower())

    def project(self, project: str) -> wire.StoredProject | None:
        stored = self._store.get(project_ref(project))
        return None if stored is None else wire.parse(wire.StoredProject, stored.body)

    def find_project(self, reference: str) -> wire.StoredProject | None:
        """A project by its id or its name (any case), as a path names one."""
        by_id = self.project(reference.lower())
        if by_id is not None:
            return by_id
        wanted = reference.strip().lower()
        return next((p for p in self.projects() if p.name.lower() == wanted), None)

    def teams(self, project: str) -> list[wire.StoredTeam]:
        found = [wire.parse(wire.StoredTeam, s.body) for s in self._all(EntityKind.RECORD, f"team:{project}")]
        return sorted(found, key=lambda t: t.name.lower())

    def team(self, team: str) -> wire.StoredTeam | None:
        stored = self._store.get(team_ref(team))
        return None if stored is None else wire.parse(wire.StoredTeam, stored.body)

    def find_team(self, project: wire.StoredProject, reference: str) -> wire.StoredTeam | None:
        wanted = reference.strip().lower()
        return next((t for t in self.teams(project.id) if wanted in (t.id, t.name.lower())), None)

    def operation(self, operation: str) -> wire.StoredOperation | None:
        stored = self._store.get(operation_ref(operation))
        return None if stored is None else wire.parse(wire.StoredOperation, stored.body)

    def item(self, item: int) -> wire.StoredWorkItem | None:
        stored = self._store.get(item_ref(item))
        return None if stored is None else wire.parse(wire.StoredWorkItem, stored.body)

    def items(self, project: str) -> list[wire.StoredWorkItem]:
        found = [wire.parse(wire.StoredWorkItem, s.body) for s in self._all(EntityKind.TICKET, project)]
        return sorted(found, key=lambda i: i.id)

    def every_item(self) -> list[wire.StoredWorkItem]:
        return [item for project in self.projects() for item in self.items(project.id)]

    def relations(self, item: wire.StoredWorkItem) -> list[tuple[wire.StoredRelation, wire.StoredWorkItem | None]]:
        """The item's own links, then each other item's link to it read from this end, as Azure DevOps shows a link
        from both of its ends; each with the item whose link it is held on (None: its own)."""
        found: list[tuple[wire.StoredRelation, wire.StoredWorkItem | None]] = [(r, None) for r in item.relations]
        for other in self.every_item():
            for relation in other.relations:
                if relation.target == item.id:
                    reverse = wire.StoredRelation(
                        rel=LINKS[relation.rel], target=other.id, attributes=relation.attributes
                    )
                    found.append((reverse, other))
        return found

    def comments(self, item: int) -> list[wire.StoredComment]:
        """In the order they were written: seeded ones in the seed's order, then every later one."""
        found = [wire.parse(wire.StoredComment, s.body) for s in self._all(EntityKind.COMMENT, str(item))]
        return sorted(found, key=lambda c: (c.seededFrom is None, c.seededFrom or 0, c.id))

    def rate_limits(self) -> list[tuple[str, wire.StoredRateLimit]]:
        """Every rate limit with the key its uses are counted under: the seed's in order, then the declared ones."""
        stored = self._store.get(DECLARED_LIMITS)
        declared = [] if stored is None else wire.parse(wire.StoredDeclaredLimits, stored.body).limits
        return [(str(n), x) for n, x in enumerate(self.organization().rateLimits)] + [
            (f"declared-{n}", x) for n, x in enumerate(declared)
        ]

    def fault_use(self, index: str) -> int:
        stored = self._store.get(fault_ref(index))
        return 0 if stored is None else wire.parse(wire.StoredFaultUse, stored.body).used

    def next_id(self) -> int:
        """An id from the sequence of the event about to be written."""
        return MINTED + self._store.head() + 1

    def snapshot(self, item: wire.StoredWorkItem) -> TicketSnapshot:
        """The work item read across every provider: its title, its description, its project's name, its
        assignee's mail, and what its state's category means."""
        project = self.project(item.project)
        if project is None:
            raise LookupError(f"work item {item.id} names project {item.project}, which does not exist")
        assignee = _text(item.fields, ASSIGNED_TO)
        user = self.user(assignee) if assignee is not None else None
        kind = project.work_item_type(_text(item.fields, WORK_ITEM_TYPE) or "")
        state = kind.state(_text(item.fields, STATE) or "") if kind is not None else None
        if state is None:
            raise LookupError(f"work item {item.id} is in a state its type has not got")
        return TicketSnapshot(
            title=_text(item.fields, TITLE) or "",
            body=_text(item.fields, DESCRIPTION) or "",
            project=project.name,
            assignee_email=user.mail if user is not None else None,
            state=state.category.outcome(),
        )

    # ------------------------------------------------------------------ writes

    def _write(self, ref: EntityRef, body: wire.Wire, parent: str, *, actor: Actor, create: bool) -> WorldEvent:
        return self._store.apply(
            Change(
                entity=ref,
                operation=Operation.CREATE if create else Operation.UPDATE,
                actor=actor,
                body=wire.dump(body),
                parent=parent,
            )
        )

    def write_organization(self, organization: wire.StoredOrganization, *, actor: Actor) -> WorldEvent:
        return self._write(organization_ref(), organization, ORGANIZATION, actor=actor, create=not self.seeded())

    def write_user(self, user: wire.StoredUser, *, actor: Actor) -> WorldEvent:
        return self._write(user_ref(user.id), user, USERS, actor=actor, create=self.user(user.id) is None)

    def write_credential(self, credential: wire.StoredCredential, *, actor: Actor) -> WorldEvent:
        return self._write(credential_ref(credential.id), credential, CREDENTIALS, actor=actor, create=True)

    def write_project(self, project: wire.StoredProject, *, actor: Actor) -> WorldEvent:
        create = self.project(project.id) is None
        return self._write(project_ref(project.id), project, PROJECTS, actor=actor, create=create)

    def write_team(self, team: wire.StoredTeam, *, actor: Actor) -> WorldEvent:
        create = self.team(team.id) is None
        return self._write(team_ref(team.id), team, f"team:{team.project}", actor=actor, create=create)

    def write_operation(self, operation: wire.StoredOperation, *, actor: Actor) -> WorldEvent:
        create = self.operation(operation.id) is None
        return self._write(operation_ref(operation.id), operation, OPERATIONS, actor=actor, create=create)

    def declare_limits(self, limits: list[wire.StoredRateLimit]) -> WorldEvent:
        stored = self._store.get(DECLARED_LIMITS)
        held = [] if stored is None else wire.parse(wire.StoredDeclaredLimits, stored.body).limits
        return self._write(
            DECLARED_LIMITS,
            wire.StoredDeclaredLimits(limits=[*held, *limits]),
            FAULTS,
            actor=Actor.SCENARIO,
            create=stored is None,
        )

    def spend_fault(self, index: str, used: int) -> WorldEvent:
        return self._write(
            fault_ref(index), wire.StoredFaultUse(used=used), FAULTS, actor=Actor.AGENT, create=used == 1
        )

    def write_item(self, item: wire.StoredWorkItem, *, actor: Actor, create: bool) -> WorldEvent:
        return self._store.apply(
            Change(
                entity=item_ref(item.id),
                operation=Operation.CREATE if create else Operation.UPDATE,
                actor=actor,
                body=wire.dump(item),
                parent=item.project,
                after=self.snapshot(item),
            )
        )

    def delete_item(self, item: wire.StoredWorkItem, *, actor: Actor) -> WorldEvent:
        return self._store.apply(
            Change(entity=item_ref(item.id), operation=Operation.DELETE, actor=actor, parent=item.project)
        )

    def write_comment(self, comment: wire.StoredComment, *, actor: Actor, create: bool) -> WorldEvent:
        return self._store.apply(
            Change(
                entity=comment_ref(comment.id),
                operation=Operation.CREATE if create else Operation.UPDATE,
                actor=actor,
                body=wire.dump(comment),
                parent=str(comment.workItemId),
                after=MessageSnapshot(
                    text=comment.text, channel=str(comment.workItemId), thread_of=str(comment.workItemId)
                ),
            )
        )

    def saw(self, ref: EntityRef, operation: Operation) -> WorldEvent:
        """Record that the agent read or searched something. It changes nothing."""
        return self._store.apply(Change(entity=ref, operation=operation, actor=Actor.AGENT))


def _text(fields: wire.Json, name: str) -> str | None:
    value = fields[name] if name in fields else None
    return value if isinstance(value, str) else None


def text_field(fields: wire.Json, name: str) -> str | None:
    """A field's value when it is text; None when the field is not held or holds something else."""
    return _text(fields, name)
