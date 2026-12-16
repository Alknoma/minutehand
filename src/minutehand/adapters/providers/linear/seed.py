"""The Linear workspace a scenario starts in, written as actor SCENARIO and stamped at the scenario's start.

From the shared scenario: a user per person and one for the agent, a team per project the scenario's Linear tickets
name (a Linear issue belongs to a team: "issues (and most other objects) are team based",
https://linear.app/developers/graphql), and those tickets as issues: a ticket's `labels` are its labels (a workspace
label is made for one the seed does not define), its `comments` are comments by their people, and its `state` puts
it in the first workflow state of its team whose category means it (open: the team's default, the first Backlog
status). A ticket's `key` has no meaning in Linear, and a scenario that sets one is refused at load
(`Manifest.ticket_fields`).

From the scenario's Linear seed (`LinearSeed`), what only Linear has: the workspace's name and URL key, each user's
display name and whether they are an admin, active or a guest, teams with their key, members, workflow states and
cycles, labels, a seeded issue's workflow state, priority, estimate, due date, parent and cycle, and whom each API key
acts as. Every name the seed uses must name something; one that does not is refused before anything is written.

The seed's defaults (a team's key from its name, the default statuses, a workspace's name) are the scenario's, not
Linear's: a world declares what it starts as.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import ClassVar, Literal

from pydantic import Field

from minutehand.adapters.providers.linear import state, wire
from minutehand.adapters.providers.linear.manifest import MANIFEST
from minutehand.adapters.providers.linear.state import AGENT_ID, ORGANIZATION_ID, LinearWorld
from minutehand.domain.provider import Keyed
from minutehand.domain.scenario import Account, Model, Scenario, SeededTicket, TicketState
from minutehand.domain.world import Actor, Operation
from minutehand.ports.store import Store

_KEY = re.compile(r"[^A-Za-z0-9]")


class SeedOrganization(Model):
    name: str = state.WORKSPACE_NAME
    url_key: str = Field(default=state.WORKSPACE_URL_KEY, pattern=r"^[a-z0-9-]+$")
    team_owners: bool | None = Field(
        default=None,
        description="Whether the plan has team owners, which makes `teamCreate`'s maker an owner; None: not declared, "
        "and that membership's `owner` is refused by name",
    )


class SeedAgent(Model):
    """The user the agent acts as."""

    name: str = state.AGENT_NAME
    email: str = state.AGENT_EMAIL
    display_name: str | None = Field(default=None, description="None: the email's local part")
    admin: bool = False
    owner: bool = Field(default=False, description="A workspace owner")


class SeedUser(Model, Keyed):
    """What only Linear says of one of the scenario's people."""

    IDENTITY: ClassVar[tuple[str, ...]] = ("person",)
    person: str = Field(description="Person.key")
    display_name: str | None = Field(default=None, description="None: the email's local part")
    admin: bool = False
    owner: bool = Field(default=False, description="A workspace owner")


class SeedState(Model, Keyed):
    IDENTITY: ClassVar[tuple[str, ...]] = ("name",)
    name: str
    type: wire.StateType
    color: str | None = Field(default=None, description="None: not declared, and refused by name when asked for")
    description: str | None = None


class SeedCycle(Model, Keyed):
    IDENTITY: ClassVar[tuple[str, ...]] = ("number",)
    number: int = Field(ge=1)
    name: str | None = None
    starts_after: timedelta = Field(description="From the scenario's start; negative for one already running")
    lasts: timedelta = Field(default=timedelta(weeks=2), gt=timedelta(0))


class SeedTeam(Model, Keyed):
    IDENTITY: ClassVar[tuple[str, ...]] = ("name",)
    name: str
    key: str | None = Field(default=None, description="None: the first three letters and digits of the name")
    description: str | None = None
    members: list[str] | None = Field(default=None, description="Person keys; None: everyone")
    agent: bool = Field(default=True, description="Whether the agent's user is a member")
    states: list[SeedState] | None = Field(
        default=None, description="In order; None: Backlog, Todo, In Progress, Done and Canceled"
    )
    triage: bool = Field(default=False, description="Triage enabled: an issue made with no state starts in Triage")
    issue_estimation_type: Literal["notUsed", "exponential", "fibonacci", "linear", "tShirt"] | None = Field(
        default=None, description="None: not declared, and `Team.issueEstimationType` is refused by name"
    )
    parent: str | None = Field(default=None, description="The SeedTeam.name of the team directly above it")
    owners: list[str] = Field(default=[], description="Person keys of its owners, each a member")
    agent_owner: bool = Field(default=False, description="Whether the agent's user owns it (a member, then)")
    cycles: list[SeedCycle] = []


class SeedLabel(Model, Keyed):
    IDENTITY: ClassVar[tuple[str, ...]] = ("name",)
    name: str
    team: str | None = Field(default=None, description="SeedTeam.name; None: a workspace label")
    color: str | None = None
    description: str | None = None
    group: bool = Field(default=False, description="A group holding child labels; never applied to an issue")
    parent: str | None = Field(default=None, description="The SeedLabel.name of the group holding it")
    group_type: wire.GroupType | None = Field(default=None, description="A group's selection; None: single-select")


class SeedIssue(Model, Keyed):
    """What only Linear says of one seeded ticket."""

    IDENTITY: ClassVar[tuple[str, ...]] = ("ticket",)
    ticket: str = Field(description="SeededTicket.title of a linear ticket")
    state: str | None = Field(default=None, description="A workflow state of its team; None: as the ticket's state")
    priority: int = Field(default=0, ge=0, le=4)
    estimate: float | None = None
    due_after: timedelta | None = Field(default=None, description="Due on the day this long after the start")
    parent: str | None = Field(default=None, description="SeededTicket.title of another linear ticket")
    cycle: int | None = Field(default=None, description="SeedCycle.number of its team")


class SeedKey(Model, Keyed):
    IDENTITY: ClassVar[tuple[str, ...]] = ("key",)
    key: str = Field(min_length=1)
    person: str | None = Field(default=None, description="Person.key it acts as; None: the agent")


class LinearSeed(Model):
    organization: SeedOrganization = SeedOrganization()
    agent: SeedAgent = SeedAgent()
    users: list[SeedUser] = []
    teams: list[SeedTeam] = Field(default=[], description="Teams the linear tickets name are added if absent")
    labels: list[SeedLabel] = []
    issues: list[SeedIssue] = []
    keys: list[SeedKey] = Field(default=[], description="Who each API key acts as; any other, or none, is the agent")


def linear_seed(scenario: Scenario) -> LinearSeed:
    found = scenario.provider_seed(MANIFEST.key)
    return LinearSeed() if found is None else LinearSeed.model_validate_json(found.body)


def tickets(scenario: Scenario) -> list[SeededTicket]:
    return [t for t in scenario.tickets if t.provider == MANIFEST.key]


def issue_id(scenario: Scenario, ticket: SeededTicket) -> str:
    """The UUID of the issue seeded from `ticket`: its team, title and place among that team's tickets of that
    title, never where it sits among the scenario's tickets."""
    alike = [t for t in tickets(scenario) if (t.project, t.title) == (ticket.project, ticket.title)]
    place = next(i for i, t in enumerate(alike) if t is ticket)
    return state.derived("issue", ticket.project, ticket.title, str(place))


def team_key(team: SeedTeam) -> str:
    return team.key if team.key is not None else _KEY.sub("", team.name)[:3].upper()


def seed(scenario: Scenario, world: Store) -> None:
    _Seeding(scenario, linear_seed(scenario), LinearWorld(world)).write()


class _Seeding:
    """One pass over the scenario and its Linear seed, refusing any name that names nothing."""

    def __init__(self, scenario: Scenario, seed: LinearSeed, linear: LinearWorld) -> None:
        self.scenario = scenario
        self.seed = seed
        self.linear = linear
        self.at = wire.stamp(scenario.starts_at)
        self.people = {p.key: p for p in scenario.people}
        self.tickets = tickets(scenario)
        declared = [t.name for t in seed.teams]
        extra = [SeedTeam(name=n) for n in dict.fromkeys(t.project for t in self.tickets) if n not in declared]
        self.teams = [*seed.teams, *extra]
        keys = [team_key(t) for t in self.teams]
        for key in keys:
            if not key or keys.count(key) != 1:
                raise ValueError(f"the linear seed gives {keys.count(key)} teams the key {key!r}; each needs its own")

    def user(self, person: str | None) -> str:
        if person is None:
            return AGENT_ID
        if person not in self.people:
            raise ValueError(f"the linear seed names the person {person!r}, who is not in the scenario")
        return state.user_id(person)

    def team_of(self, name: str) -> SeedTeam:
        found = next((t for t in self.teams if t.name == name), None)
        if found is None:
            raise ValueError(f"the linear seed names the team {name!r}, which it does not define")
        return found

    def write(self) -> None:
        self._organization()
        self._users()
        for team in self.teams:
            self._team(team)
        self._labels()
        details = {i.ticket: i for i in self.seed.issues}
        titles = [t.title for t in self.tickets]
        for title in details:
            if titles.count(title) != 1:
                raise ValueError(
                    f"the linear seed details the ticket {title!r}; {titles.count(title)} linear tickets have that title"
                )
        for ticket in self.tickets:
            self._issue(ticket, details[ticket.title] if ticket.title in details else None)
        for team in self.teams:
            made = self.linear.team(state.team_id(team.name))
            assert made is not None
            count = sum(1 for t in self.tickets if t.project == team.name)
            self.linear.put_record(
                made.model_copy(update={"issue_count": count}),
                parent=state.TEAMS,
                actor=Actor.SCENARIO,
                operation=Operation.UPDATE,
            )
        for ticket in self.tickets:
            self._comments(ticket)

    def _organization(self) -> None:
        self.linear.put_record(
            wire.LinearOrganization(
                id=ORGANIZATION_ID,
                name=self.seed.organization.name,
                url_key=self.seed.organization.url_key,
                team_owners=self.seed.organization.team_owners,
                created_at=self.at,
            ),
            parent=state.ORGANIZATION,
            actor=Actor.SCENARIO,
        )

    def _users(self) -> None:
        agent = self.seed.agent
        self.linear.put_record(
            wire.LinearUser(
                id=AGENT_ID,
                name=agent.name,
                display_name=agent.display_name or agent.email.split("@")[0],
                email=agent.email,
                admin=agent.admin,
                owner=agent.owner,
                created_at=self.at,
                updated_at=self.at,
            ),
            parent=state.USERS,
            actor=Actor.SCENARIO,
        )
        detail = {u.person: u for u in self.seed.users}
        for key in detail:
            self.user(key)
        for person in self.scenario.people:
            email = person.held_email(MANIFEST.key, "every Linear account signs in with an email address")
            given = detail[person.key] if person.key in detail else SeedUser(person=person.key)
            self.linear.put_record(
                wire.LinearUser(
                    id=state.user_id(person.key),
                    name=person.name,
                    display_name=given.display_name or email.split("@")[0],
                    email=email,
                    active=person.account is not Account.DEACTIVATED,
                    admin=given.admin,
                    owner=given.owner,
                    guest=person.account is Account.GUEST,
                    app=person.account is Account.BOT,
                    title=person.title,
                    created_at=self.at,
                    updated_at=self.at,
                ),
                parent=state.USERS,
                actor=Actor.SCENARIO,
            )
        for given_key in self.seed.keys:
            self._credential(given_key.key, given_key.person)
        for sign_in in (s for s in self.scenario.sign_ins if s.provider == MANIFEST.key):
            self._credential(sign_in.credential, sign_in.person)

    def _credential(self, key: str, person: str | None) -> None:
        self.linear.put_record(
            wire.LinearCredential(id=state.credential_id(key), user=self.user(person)),
            parent=state.CREDENTIALS,
            actor=Actor.SCENARIO,
        )

    def _nested(self, team: SeedTeam, members: list[str]) -> None:
        """A sub-team as https://linear.app/docs/sub-teams describes one: "multi level sub-teams with up to 5 levels of
        nesting", so no team sits more than five levels deep, and none is its own ancestor; "Members in a sub-team must
        also be members of the parent team. Guests are the exception to this and may belong to a sub-team but not its
        parent"."""
        chain = [team.name]
        above = team.parent
        while above is not None:
            if above in chain:
                raise ValueError(f"the linear team {team.name!r} sits under itself: {[*chain, above]}")
            chain.append(above)
            if len(chain) > 5:
                raise ValueError(f"the linear team {team.name!r} sits more than five levels deep: {chain}")
            above = self.team_of(above).parent
        if team.parent is None:
            return
        parent = self.team_of(team.parent)
        held = [p.key for p in self.scenario.people] if parent.members is None else parent.members
        for key in members:
            person = self.people[key] if key in self.people else None
            if key not in held and (person is None or person.account is not Account.GUEST):
                raise ValueError(f"{key} is in the linear sub-team {team.name!r} and not in its parent {parent.name!r}")
        if team.agent and not parent.agent:
            raise ValueError(f"the agent is in the linear sub-team {team.name!r} and not in its parent {parent.name!r}")

    def _team(self, team: SeedTeam) -> None:
        made = state.team_id(team.name)
        self.linear.put_record(
            wire.LinearTeam(
                id=made,
                name=team.name,
                key=team_key(team),
                description=team.description,
                triage_enabled=team.triage,
                issue_estimation_type=team.issue_estimation_type,
                cycles_enabled=bool(team.cycles),
                parent=state.team_id(self.team_of(team.parent).name) if team.parent is not None else None,
                created_at=self.at,
                updated_at=self.at,
            ),
            parent=state.TEAMS,
            actor=Actor.SCENARIO,
        )
        members = [p.key for p in self.scenario.people] if team.members is None else team.members
        users = [*([AGENT_ID] if team.agent else []), *(self.user(k) for k in members)]
        self._nested(team, members)
        owners = [*([AGENT_ID] if team.agent_owner else []), *(self.user(k) for k in team.owners)]
        for owner in owners:
            if owner not in users:
                raise ValueError(f"the linear team {team.name!r} has an owner who is not one of its members")
        for user in users:
            self.linear.put_record(
                wire.LinearMembership(
                    id=state.membership_id(made, user),
                    team=made,
                    user=user,
                    owner=user in owners,
                    created_at=self.at,
                    updated_at=self.at,
                ),
                parent=state.MEMBERSHIPS,
                actor=Actor.SCENARIO,
            )
        statuses = team.states or [SeedState(name=n, type=t) for n, t in state.DEFAULT_STATES]
        if team.triage and not any(s.type is wire.StateType.TRIAGE for s in statuses):
            raise ValueError(f"the linear team {team.name!r} has triage enabled and no triage state")
        names = [s.name for s in statuses]
        for status in statuses:
            position = [s.name for s in statuses if s.type is status.type].index(status.name)
            if names.count(status.name) != 1:
                count = names.count(status.name)
                raise ValueError(f"the linear team {team.name!r} has {count} states named {status.name!r}")
            self.linear.put_record(
                wire.LinearState(
                    id=state.state_id(made, status.name),
                    team=made,
                    name=status.name,
                    type=status.type,
                    color=status.color,
                    position=float(position),
                    description=status.description,
                    created_at=self.at,
                    updated_at=self.at,
                ),
                parent=state.STATES,
                actor=Actor.SCENARIO,
            )
        for cycle in team.cycles:
            starts = self.scenario.starts_at + cycle.starts_after
            self.linear.put_record(
                wire.LinearCycle(
                    id=state.cycle_id(made, cycle.number),
                    team=made,
                    number=cycle.number,
                    name=cycle.name,
                    starts_at=wire.stamp(starts),
                    ends_at=wire.stamp(starts + cycle.lasts),
                    created_at=self.at,
                    updated_at=self.at,
                ),
                parent=state.CYCLES,
                actor=Actor.SCENARIO,
            )

    def _labels(self) -> None:
        declared = {lb.name: lb for lb in self.seed.labels}
        for ticket in self.tickets:
            for name in ticket.labels:
                if name not in declared:
                    declared[name] = SeedLabel(name=name)
        for label in declared.values():
            self._grouping(label, declared)
            team = state.team_id(self.team_of(label.team).name) if label.team is not None else None
            self.linear.put_record(
                wire.LinearLabel(
                    id=state.label_id(label.name),
                    name=label.name,
                    color=label.color,
                    description=label.description,
                    team=team,
                    is_group=label.group,
                    parent=state.label_id(label.parent) if label.parent is not None else None,
                    group_type=label.group_type,
                    created_at=self.at,
                    updated_at=self.at,
                ),
                parent=state.LABELS,
                actor=Actor.SCENARIO,
            )

    def _grouping(self, label: SeedLabel, declared: dict[str, SeedLabel]) -> None:
        """A group holds labels and is not held ("Groups cannot be nested inside other groups",
        `IssueLabelCreateInput.parentId`); a label's parent is a group; no ticket carries a group, nor two labels of
        one single-select group."""
        if label.group_type is not None and not label.group:
            raise ValueError(f"the linear label {label.name!r} has a group type and is no group")
        if label.parent is not None:
            above = declared[label.parent] if label.parent in declared else None
            if above is None or not above.group:
                raise ValueError(f"the linear label {label.name!r} names {label.parent!r} as its group, which is none")
            if label.group:
                raise ValueError(f"the linear label group {label.name!r} sits inside another group")
        for ticket in self.tickets:
            if label.group and label.name in ticket.labels:
                raise ValueError(f"the linear ticket {ticket.title!r} carries the label group {label.name!r}")
            if label.group and label.group_type is not wire.GroupType.MULTI_SELECT:
                held = [n for n in ticket.labels if n in declared and declared[n].parent == label.name]
                if len(held) > 1:
                    raise ValueError(
                        f"the linear ticket {ticket.title!r} carries {held}, all of the single-select group {label.name!r}"
                    )

    def _state_for(self, team: SeedTeam, ticket: SeededTicket, detail: SeedIssue | None) -> wire.LinearState:
        made = state.team_id(team.name)
        statuses = self.linear.states(made)
        if detail is not None and detail.state is not None:
            named = next((s for s in statuses if s.name == detail.state), None)
            if named is None:
                raise ValueError(f"the linear team {team.name!r} has no workflow state {detail.state!r}")
            return named
        wanted = {
            TicketState.OPEN: (wire.StateType.BACKLOG, wire.StateType.UNSTARTED),
            TicketState.STARTED: (wire.StateType.STARTED,),
            TicketState.DONE: (wire.StateType.COMPLETED,),
            TicketState.CANCELLED: (wire.StateType.CANCELED, wire.StateType.DUPLICATE),
        }[ticket.state]
        for kind in wanted:
            found = next((s for s in statuses if s.type is kind), None)
            if found is not None:
                return found
        raise ValueError(f"the linear team {team.name!r} has no workflow state that means {ticket.state}")

    def _ticket_by_title(self, title: str) -> SeededTicket:
        found = [t for t in self.tickets if t.title == title]
        if len(found) != 1:
            raise ValueError(f"the linear seed names the ticket {title!r}; {len(found)} linear tickets have that title")
        return found[0]

    def _issue(self, ticket: SeededTicket, detail: SeedIssue | None) -> None:
        team = self.team_of(ticket.project)
        made = state.team_id(team.name)
        for name in ticket.labels:
            owner = next((lb.team for lb in self.seed.labels if lb.name == name), None)
            if owner is not None and owner not in (team.name, team.parent):
                raise ValueError(
                    f"the linear ticket {ticket.title!r} in {team.name!r} carries {name!r}, a label of {owner!r}: issues "
                    "use labels of their team, its parent team or the workspace"
                )
        mine = [t for t in self.tickets if t.project == ticket.project]
        number = next(i for i, t in enumerate(mine) if t is ticket) + 1
        before = len(self.tickets) - next(i for i, t in enumerate(self.tickets) if t is ticket)
        created = wire.stamp(self.scenario.starts_at - timedelta(milliseconds=before))
        parent: str | None = None
        cycle: str | None = None
        due: str | None = None
        if detail is not None and detail.parent is not None:
            above = self._ticket_by_title(detail.parent)
            if above is ticket:
                raise ValueError(f"the linear seed makes {ticket.title!r} its own parent")
            parent = issue_id(self.scenario, above)
        if detail is not None and detail.cycle is not None:
            if detail.cycle not in [c.number for c in team.cycles]:
                raise ValueError(f"the linear team {team.name!r} has no cycle {detail.cycle}")
            cycle = state.cycle_id(made, detail.cycle)
        if detail is not None and detail.due_after is not None:
            due = (self.scenario.starts_at + detail.due_after).date().isoformat()
        issue = wire.LinearIssue(
            id=issue_id(self.scenario, ticket),
            team=made,
            number=number,
            title=ticket.title,
            description=ticket.body or None,
            priority=detail.priority if detail is not None else 0,
            estimate=detail.estimate if detail is not None else None,
            due_date=due,
            state="",
            assignee=self.user(ticket.assignee) if ticket.assignee is not None else None,
            creator=self.user(self.scenario.owner),
            parent=parent,
            labels=[state.label_id(n) for n in dict.fromkeys(ticket.labels)],
            cycle=cycle,
            sort_order=float(number),
            created_at=created,
            updated_at=self.at,
        )
        issue = self.linear.moved(issue, self._state_for(team, ticket, detail), self.scenario.starts_at)
        self.linear.put_issue(
            issue.model_copy(update={"updated_at": self.at}), operation=Operation.CREATE, actor=Actor.SCENARIO
        )

    def _comments(self, ticket: SeededTicket) -> None:
        made = issue_id(self.scenario, ticket)
        for position, shared in enumerate(ticket.comments):
            self.linear.put_comment(
                wire.LinearComment(
                    id=state.derived("comment", made, str(position)),
                    issue=made,
                    body=shared.text,
                    user=self.user(shared.by),
                    created_at=self.at,
                    updated_at=self.at,
                ),
                actor=Actor.SCENARIO,
            )
