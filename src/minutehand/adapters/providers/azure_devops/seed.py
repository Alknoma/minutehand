"""The organization a scenario starts in.

Provider-neutral facts come from the scenario: its people become the organization's users, its Azure DevOps tickets
become work items. Everything only Azure DevOps has comes from the scenario's Azure DevOps seed
(`Scenario.provider_seed("azure_devops")`), an `AzureDevOpsSeed` as JSON: the organization's name, the personal
access tokens that sign in and whose user each is, each user's access level and whether they are a guest, other
users, projects with their process, teams, iterations and tags, what each seeded work item (named by its ticket's
`key`) carries beyond its title, description, assignee, state, tags and comments, and the calls answered 429.

Without an Azure DevOps seed the organization is `minutehand`. Minutehand checks no credential: a seeded token says
which user calls, and any other credential, or none, is the agent.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import ClassVar, Self

from pydantic import Field, JsonValue, model_validator

from minutehand.adapters.providers.azure_devops import wire
from minutehand.adapters.providers.azure_devops.manifest import MANIFEST
from minutehand.adapters.providers.azure_devops.state import (
    ASSIGNED_TO,
    DEPENDS_ON,
    DESCRIPTION,
    PARENT_OF,
    STATE,
    TAGS,
    TITLE,
    WORK_ITEM_TYPE,
    AdoWorld,
    seeded_comment_id,
    seeded_item_ids,
)
from minutehand.domain.provider import Keyed
from minutehand.domain.scenario import Account, Model, Scenario, SeededTicket
from minutehand.domain.world import Actor
from minutehand.ports.store import Store

AGENT = "agent"
"""How a seed names the agent's own user."""

_IDS = uuid.UUID("6c1e9b0a-3f2d-4b7e-9a51-0d8e2f4c7b13")

PRIORITY = "Microsoft.VSTS.Common.Priority"
STORY_POINTS = "Microsoft.VSTS.Scheduling.StoryPoints"
EFFORT = "Microsoft.VSTS.Scheduling.Effort"
REMAINING_WORK = "Microsoft.VSTS.Scheduling.RemainingWork"
TARGET_DATE = "Microsoft.VSTS.Scheduling.TargetDate"
STATE_CHANGE_DATE = "Microsoft.VSTS.Common.StateChangeDate"
AREA_PATH = "System.AreaPath"
ITERATION_PATH = "System.IterationPath"
TEAM_PROJECT = "System.TeamProject"
REASON = "System.Reason"
CREATED_DATE = "System.CreatedDate"
CREATED_BY = "System.CreatedBy"
CHANGED_DATE = "System.ChangedDate"
CHANGED_BY = "System.ChangedBy"

SCRUM_PROCESS_ID = "6b724908-ef14-45cf-84f8-768b5384da45"
"""The Scrum process's `templateTypeId`, as Projects - Create's example names it (POST__projects.json in the pinned
description). The other processes' ids are not documented; this organization mints them (`process_id`)."""


def _state(name: str, category: wire.StateCategory, color: str | None = None) -> wire.StoredState:
    return wire.StoredState(name=name, category=category, color=color)


PROPOSED, IN_PROGRESS, RESOLVED = (
    wire.StateCategory.PROPOSED,
    wire.StateCategory.IN_PROGRESS,
    wire.StateCategory.RESOLVED,
)
COMPLETED, REMOVED = wire.StateCategory.COMPLETED, wire.StateCategory.REMOVED

# The Agile process's types, states and transitions as Work Item Types - List's example answers them for an Agile
# project (GET__wit_workItemTypes.json in the pinned description: names, reference names, colors, the `transitions`
# map); the states' categories and colors as Work Item Type States - List's example answers them
# (GET__workitem_type_states.json: New b2b2b2 Proposed, Active 007acc InProgress, Resolved ff9d00 Resolved, Closed
# 339933 Completed) and Removed in the Removed category
# (https://learn.microsoft.com/en-us/azure/devops/boards/work-items/workflow-and-state-categories).
_NEW, _ACTIVE = _state("New", PROPOSED, "b2b2b2"), _state("Active", IN_PROGRESS, "007acc")
_RESOLVED, _CLOSED, _REMOVED = (
    _state("Resolved", RESOLVED, "ff9d00"),
    _state("Closed", COMPLETED, "339933"),
    _state("Removed", REMOVED),
)
AGILE_TRANSITIONS: dict[str, dict[str, list[str]]] = {
    "Bug": {"": ["New"], "New": ["Closed", "Resolved", "Active"], "Active": ["Closed", "Resolved", "New"],
            "Resolved": ["Closed", "Active", "New"], "Closed": ["Resolved", "Active", "New"]},
    "Epic": {"": ["New"], "New": ["Removed", "Closed", "Resolved", "Active"],
             "Active": ["Removed", "Closed", "Resolved", "New"], "Resolved": ["Removed", "Closed", "Active", "New"],
             "Closed": ["Resolved", "Active", "New"], "Removed": ["New"]},
    "Task": {"": ["New"], "New": ["Removed", "Closed", "Active"], "Active": ["Removed", "Closed", "New"],
             "Closed": ["Active", "New"], "Removed": ["New"]},
    "Issue": {"": ["Active"], "Active": ["Closed"], "Closed": ["Active"]},
}  # fmt: skip
AGILE_TRANSITIONS["Feature"] = AGILE_TRANSITIONS["Epic"]
AGILE_TRANSITIONS["User Story"] = AGILE_TRANSITIONS["Epic"]


def _agile() -> list[wire.StoredType]:
    def kind(name: str, color: str, states: list[wire.StoredState], estimate: str | None = None) -> wire.StoredType:
        return wire.StoredType(
            name=name,
            referenceName=f"Microsoft.VSTS.WorkItemTypes.{name.replace(' ', '')}",
            color=color,
            states=states,
            estimate=estimate,
            transitions=AGILE_TRANSITIONS[name],
        )

    full = [_NEW, _ACTIVE, _RESOLVED, _CLOSED, _REMOVED]
    return [
        kind("Bug", "CC293D", [_NEW, _ACTIVE, _RESOLVED, _CLOSED], STORY_POINTS),
        kind("Epic", "FF7B00", full),
        kind("Feature", "773B93", full),
        kind("Task", "F2CB1D", [_NEW, _ACTIVE, _CLOSED, _REMOVED]),
        kind("User Story", "009CCC", full, STORY_POINTS),
        kind("Issue", "B4009E", [_ACTIVE, _CLOSED]),
    ]


def _scrum() -> list[wire.StoredType]:
    """Product Backlog Item and Bug: New, Approved, Committed, Done, Removed
    (https://learn.microsoft.com/en-us/azure/devops/boards/work-items/guidance/scrum-process-workflow), in the
    categories the state categories page gives them, sized by Effort
    (https://learn.microsoft.com/en-us/azure/devops/boards/queries/query-numeric). The other Scrum types' states are
    not given in text by Microsoft's pages, so a seed that wants them declares them (`SeededType`)."""
    states = [_state("New", PROPOSED), _state("Approved", PROPOSED), _state("Committed", IN_PROGRESS),
              _state("Done", COMPLETED), _state("Removed", REMOVED)]  # fmt: skip
    return [
        wire.StoredType(name=name, referenceName=f"Microsoft.VSTS.WorkItemTypes.{ref}", states=states, estimate=EFFORT)
        for name, ref in (("Product Backlog Item", "ProductBacklogItem"), ("Bug", "Bug"))
    ]


def _basic() -> list[wire.StoredType]:
    """Epic, Issue and Task, each To Do, Doing, Done (https://learn.microsoft.com/en-us/azure/devops/boards/
    work-items/guidance/choose-process), in the Proposed, In Progress and Completed categories (the state categories
    page)."""
    states = [_state("To Do", PROPOSED), _state("Doing", IN_PROGRESS), _state("Done", COMPLETED)]
    return [
        wire.StoredType(name=name, referenceName=f"Microsoft.VSTS.WorkItemTypes.{name}", states=states)
        for name in ("Epic", "Issue", "Task")
    ]


PROCESSES: dict[wire.Process, Callable[[], list[wire.StoredType]]] = {
    wire.Process.AGILE: _agile,
    wire.Process.SCRUM: _scrum,
    wire.Process.BASIC: _basic,
}
DEFAULT_TYPE = {wire.Process.AGILE: "Task", wire.Process.SCRUM: "Product Backlog Item", wire.Process.BASIC: "Issue"}
"""The type a seeded ticket is when its seed names none: the seed's own choice, not Azure DevOps'."""


class SeededUser(Model, Keyed):
    """A user that is not one of the scenario's people, or what only Azure DevOps says of a person."""

    IDENTITY: ClassVar[tuple[str, ...]] = ("key",)

    key: str = Field(
        pattern=r"^[a-z][a-z0-9_]*$", description="A Person.key, or a key of its own for a user who is none"
    )
    name: str | None = Field(default=None, description="For a user who is no person: the display name")
    email: str | None = Field(default=None, description="For a user who is no person: the mail address")
    guest: bool | None = Field(default=None, description="None: a person's account says (Account.GUEST)")
    access_level: wire.AccessLevel = wire.AccessLevel.EXPRESS


class SeededCredential(Model):
    """A personal access token, sent as Basic with an empty user name and the token as the password
    (https://learn.microsoft.com/en-us/azure/devops/organizations/accounts/use-personal-access-tokens-to-authenticate)."""

    account: str = Field(description="'agent', a Person.key or a SeededUser.key")
    pat: str = Field(min_length=1)


class SeededState(Model):
    name: str
    category: wire.StateCategory


class SeededType(Model, Keyed):
    """A work item type the project has beyond, or in place of, its process's: its states in order, the first being
    a new item's."""

    IDENTITY: ClassVar[tuple[str, ...]] = ("name",)

    name: str
    reference_name: str | None = Field(default=None, description="By default Custom.<name without spaces>")
    states: list[SeededState] = Field(min_length=1)
    estimate: str | None = Field(default=None, description="The reference name of the field that sizes it")


class SeededTeam(Model, Keyed):
    IDENTITY: ClassVar[tuple[str, ...]] = ("name",)

    name: str
    description: str = ""
    members: list[str] = Field(default=[], description="'agent', Person.key or SeededUser.key")
    admins: list[str] = []
    iterations: list[str] | None = Field(default=None, description="Iteration names it selected; None: every one")


class SeededIteration(Model, Keyed):
    IDENTITY: ClassVar[tuple[str, ...]] = ("name",)

    name: str
    starts: timedelta | None = Field(default=None, description="Offset from the scenario's start")
    lasts: timedelta | None = None


class SeededProject(Model, Keyed):
    IDENTITY: ClassVar[tuple[str, ...]] = ("name",)

    name: str = Field(description="As the scenario's tickets name it")
    description: str = ""
    process: wire.Process = wire.Process.AGILE
    members: list[str] | None = Field(
        default=None,
        description="Who was added to the project ('agent', Person.key or SeededUser.key), each put in its default "
        "team; None: every user. The agent is always a member",
    )
    types: list[SeededType] = Field(default=[], description="Types added to the process's, or replacing one by name")
    teams: list[SeededTeam] = Field(
        default=[], description="Beyond the default team, '<name> Team', which holds the project's members"
    )
    iterations: list[SeededIteration] = []


class SeededComment(Model):
    by: str = Field(description="'agent', a Person.key or a SeededUser.key")
    text: str = Field(min_length=1)
    at: timedelta = Field(default=timedelta(0), description="Offset from the scenario's start; negative is before")


class SeededWorkItem(Model, Keyed):
    """What one seeded Azure DevOps ticket carries beyond the scenario's title, body, assignee, state, labels (as
    tags) and comments."""

    IDENTITY: ClassVar[tuple[str, ...]] = ("ticket",)

    ticket: str = Field(description="The key (`SeededTicket.key`) of the scenario's ticket it describes")
    type: str | None = Field(default=None, description="A work item type of its project; by default the process's")
    state: str | None = Field(default=None, description="A state of its type; by default the first meaning its state")
    priority: int | None = Field(default=None, ge=1, le=4)
    estimate: float | None = Field(default=None, description="The type's sizing field: Story Points or Effort")
    remaining_work: float | None = None
    tags: list[str] = Field(
        default=[],
        description="Tags beside the ticket's labels, kept as written; System.Tags holds them `; `-separated, as the "
        'Update reference\'s "Add a tag" example writes them',
    )
    target_date: date | None = None
    target_after: timedelta | None = Field(
        default=None, description="Target Date on the day this long after the scenario's start; not with target_date"
    )

    @model_validator(mode="after")
    def _one_target(self) -> Self:
        if self.target_date is not None and self.target_after is not None:
            raise ValueError(f"{self.ticket!r} gives both target_date and target_after: give one")
        return self

    parent: str | None = Field(default=None, description="The key of another seeded ticket, seeded before it")
    predecessors: list[str] = Field(
        default=[], description="Keys of seeded tickets, seeded before it, it depends on (a Dependency link)"
    )
    iteration: str | None = Field(default=None, description="An iteration's name; by default the project's root")
    created_by: str | None = None
    created: timedelta = Field(default=timedelta(0), description="Offset from the scenario's start")
    comments: list[SeededComment] = []


class AzureDevOpsSeed(Model):
    organization: str = Field(default="minutehand", pattern=r"^[a-z0-9][a-z0-9-]*$")
    tenant: str | None = Field(default=None, description="The directory's GUID; by default derived from the name")
    agent_name: str = "Agent"
    agent_email: str = "agent@minutehand.invalid"
    users: list[SeededUser] = []
    credentials: list[SeededCredential] = []
    process_ids: dict[wire.Process, str] = Field(default={}, description="Each process's id, where the seed names one")
    default_process: wire.Process = Field(
        default=wire.Process.AGILE, description="The organization's default process (`isDefault`): the seed's choice"
    )
    projects: list[SeededProject] = []
    work_items: list[SeededWorkItem] = []
    rate_limits: list[wire.StoredRateLimit] = []


def ado_seed(scenario: Scenario) -> AzureDevOpsSeed:
    seed = scenario.provider_seed(MANIFEST.key)
    return AzureDevOpsSeed() if seed is None else AzureDevOpsSeed.model_validate_json(seed.body)


def user_id(organization: str, mail: str) -> str:
    """A user's id: the same for the same mail in the same organization, in every run."""
    return str(uuid.uuid5(_IDS, f"user/{organization}/{mail.strip().lower()}"))


def project_id(organization: str, name: str) -> str:
    return str(uuid.uuid5(_IDS, f"project/{organization}/{name.strip().lower()}"))


def team_id(project: str, name: str) -> str:
    return str(uuid.uuid5(_IDS, f"team/{project}/{name.strip().lower()}"))


def node_guid(project: str, path: str) -> str:
    return str(uuid.uuid5(_IDS, f"node/{project}/{path.strip().lower()}"))


def process_id(organization: str, process: wire.Process, named: dict[wire.Process, str]) -> str:
    if process in named:
        return named[process]
    if process is wire.Process.SCRUM:
        return SCRUM_PROCESS_ID
    return str(uuid.uuid5(_IDS, f"process/{organization}/{process.value}"))


def tenant_id(organization: str) -> str:
    return str(uuid.uuid5(_IDS, f"tenant/{organization}"))


def types_for(process: wire.Process, added: list[SeededType]) -> list[wire.StoredType]:
    """The process's types, with each seeded type added or put in place of the process's type of its name."""
    found = {t.name.lower(): t for t in PROCESSES[process]()}
    for seeded in added:
        found[seeded.name.lower()] = wire.StoredType(
            name=seeded.name,
            referenceName=seeded.reference_name or f"Custom.{seeded.name.replace(' ', '')}",
            states=[wire.StoredState(name=s.name, category=s.category) for s in seeded.states],
            estimate=seeded.estimate,
        )
    return list(found.values())


def new_project(
    organization: str,
    processes: dict[wire.Process, str],
    *,
    name: str,
    description: str,
    process: wire.Process,
    types: list[SeededType],
    iterations: list[SeededIteration],
    starts_at: datetime,
    at: datetime,
) -> wire.StoredProject:
    """A project as Azure DevOps makes one: its process's types, a root iteration named for it, and the iterations
    the seed declares under it, numbered by their place."""
    pid = project_id(organization, name)
    return wire.StoredProject(
        id=pid,
        name=name,
        description=description,
        process=process,
        processId=processes[process],
        rootIterationId=100,
        rootIteration=node_guid(pid, name),
        iterations=[
            wire.StoredIteration(
                identifier=node_guid(pid, f"{name}\\{i.name}"),
                nodeId=101 + n,
                name=i.name,
                startDate=starts_at + i.starts if i.starts is not None else None,
                finishDate=starts_at + i.starts + i.lasts if i.starts is not None and i.lasts is not None else None,
            )
            for n, i in enumerate(iterations)
        ],
        types=types_for(process, types),
        defaultTeam=team_id(pid, f"{name} Team"),
        lastUpdateTime=at,
        revision=1,
    )


def seed(scenario: Scenario, world: Store) -> None:
    ado = AdoWorld(world)
    spec = ado_seed(scenario)
    org = spec.organization
    tenant = spec.tenant or tenant_id(org)
    agent = user_id(org, spec.agent_email)
    processes = {p: process_id(org, p, spec.process_ids) for p in wire.Process}
    ado.write_organization(
        wire.StoredOrganization(
            name=org,
            instanceId=str(uuid.uuid5(_IDS, f"instance/{org}")),
            agent=agent,
            processes=processes,
            defaultProcess=spec.default_process,
            rateLimits=spec.rate_limits,
        ),
        actor=Actor.SCENARIO,
    )
    detail = {u.key: u for u in spec.users}
    users: dict[str, wire.StoredUser] = {
        AGENT: wire.StoredUser(
            id=agent,
            descriptor=wire.descriptor(agent),
            displayName=spec.agent_name,
            mail=spec.agent_email,
            license=detail[AGENT].access_level if AGENT in detail else wire.AccessLevel.EXPRESS,
            tenant=tenant,
        )
    }
    people = {p.key for p in scenario.people}
    for person in scenario.people:
        if person.account is Account.BOT:
            raise ValueError(
                f"azure_devops cannot hold {person.key}, a bot: an app reaches Azure DevOps as a service principal, "
                "which this fake does not hold"
            )
        mail = person.held_email(MANIFEST.key, "every Azure DevOps user is a directory account with a mail address")
        given = detail[person.key] if person.key in detail else None
        uid = user_id(org, mail)
        users[person.key] = wire.StoredUser(
            id=uid,
            descriptor=wire.descriptor(uid),
            displayName=person.name,
            mail=mail,
            guest=given.guest if given is not None and given.guest is not None else person.account is Account.GUEST,
            license=given.access_level if given is not None else wire.AccessLevel.EXPRESS,
            active=person.account is not Account.DEACTIVATED,
            tenant=tenant,
        )
    for extra in spec.users:
        if extra.key in people or extra.key == AGENT:
            continue
        if extra.name is None or extra.email is None:
            raise ValueError(f"the Azure DevOps seed's user {extra.key!r} is no person: give it a name and an email")
        uid = user_id(org, extra.email)
        users[extra.key] = wire.StoredUser(
            id=uid,
            descriptor=wire.descriptor(uid),
            displayName=extra.name,
            mail=extra.email,
            guest=bool(extra.guest),
            license=extra.access_level,
            tenant=tenant,
        )
    for user in users.values():
        ado.write_user(user, actor=Actor.SCENARIO)

    def who(name: str) -> str:
        if name not in users:
            raise ValueError(f"the Azure DevOps seed names {name!r}, who is not the agent, a person or a seeded user")
        return users[name].id

    for n, credential in enumerate(spec.credentials):
        ado.write_credential(
            wire.StoredCredential(id=str(n + 1), account=who(credential.account), secret=credential.pat),
            actor=Actor.SCENARIO,
        )
    signs_in = [s for s in scenario.sign_ins if s.provider == MANIFEST.key]
    for n, sign_in in enumerate(signs_in, start=len(spec.credentials) + 1):
        ado.write_credential(
            wire.StoredCredential(id=str(n), account=who(sign_in.person or AGENT), secret=sign_in.credential),
            actor=Actor.SCENARIO,
        )

    mine = [t for t in scenario.tickets if t.provider == MANIFEST.key]
    declared = [p.name for p in spec.projects]
    named = list(dict.fromkeys(t.project for t in mine if t.project not in declared))
    everyone = [u.id for u in users.values()]
    projects: dict[str, wire.StoredProject] = {}
    for name in [*declared, *named]:
        given = next((p for p in spec.projects if p.name == name), SeededProject(name=name))
        made = new_project(
            org,
            processes,
            name=name,
            description=given.description,
            process=given.process,
            types=given.types,
            iterations=given.iterations,
            starts_at=scenario.starts_at,
            at=scenario.starts_at,
        )
        ado.write_project(made, actor=Actor.SCENARIO)
        projects[name] = made
        ado.write_team(
            wire.StoredTeam(
                id=made.defaultTeam,
                name=f"{name} Team",
                project=made.id,
                description="The default project team.",
                members=[who(m) for m in dict.fromkeys([AGENT, *given.members])]
                if given.members is not None
                else everyone,
                iterations=[i.identifier for i in made.iterations],
            ),
            actor=Actor.SCENARIO,
        )
        for team in given.teams:
            chosen = team.iterations if team.iterations is not None else [i.name for i in made.iterations]
            unknown = [i for i in chosen if all(it.name != i for it in made.iterations)]
            if unknown:
                raise ValueError(f"team {team.name!r} selects {unknown[0]!r}, which is no iteration of {name}")
            ado.write_team(
                wire.StoredTeam(
                    id=team_id(made.id, team.name),
                    name=team.name,
                    project=made.id,
                    description=team.description,
                    members=[who(m) for m in team.members],
                    admins=[who(a) for a in team.admins],
                    iterations=[i.identifier for i in made.iterations if i.name in chosen],
                ),
                actor=Actor.SCENARIO,
            )

    keys = {t.key for t in mine if t.key is not None}
    for described in spec.work_items:
        if described.ticket not in keys:
            raise ValueError(f"the Azure DevOps seed describes {described.ticket!r}, the key of no seeded ticket")

    def identity(ticket: SeededTicket) -> str:
        if ticket.key is not None:
            return f"key\x1f{ticket.key}"
        alike = [t for t in mine if (t.project, t.title) == (ticket.project, ticket.title)]
        return f"{ticket.project}\x1f{ticket.title}\x1f{next(i for i, t in enumerate(alike) if t is ticket)}"

    ids = seeded_item_ids([identity(t) for t in mine])
    by_key: dict[str, wire.StoredWorkItem] = {}
    for position, ticket in enumerate(scenario.tickets):
        if ticket.provider != MANIFEST.key:
            continue
        found = next((w for w in spec.work_items if w.ticket == ticket.key), None) if ticket.key else None
        described = found or SeededWorkItem(ticket=ticket.key or "")
        item = _item(
            projects[ticket.project], ticket, described, scenario, who, by_key, position, ids[identity(ticket)]
        )
        ado.write_item(item, actor=Actor.SCENARIO, create=True)
        comments = [(c.by, c.text, scenario.starts_at) for c in ticket.comments]
        comments += [(c.by, c.text, scenario.starts_at + c.at) for c in described.comments]
        for n, (by, text, at) in enumerate(comments):
            author = who(by)
            ado.write_comment(
                wire.StoredComment(
                    id=seeded_comment_id(item.id, n),
                    workItemId=item.id,
                    text=text,
                    createdBy=author,
                    createdDate=at,
                    modifiedBy=author,
                    modifiedDate=at,
                    seededFrom=n,
                ),
                actor=Actor.SCENARIO,
                create=True,
            )
        if ticket.key is not None:
            by_key[ticket.key] = item


def _item(
    project: wire.StoredProject,
    ticket: SeededTicket,
    described: SeededWorkItem,
    scenario: Scenario,
    who: Callable[[str], str],
    earlier: dict[str, wire.StoredWorkItem],
    position: int,
    item_id: int,
) -> wire.StoredWorkItem:
    type_name = described.type or DEFAULT_TYPE[project.process]
    kind = project.work_item_type(type_name)
    if kind is None:
        raise ValueError(f"project {project.name} has no work item type {type_name!r}")
    if described.state is not None:
        state = kind.state(described.state)
        if state is None:
            raise ValueError(f"{kind.name} in {project.name} has no state {described.state!r}")
        if state.category.outcome() is not ticket.state:
            raise ValueError(f"{ticket.title!r} is {ticket.state.value}, and {state.name} is not")
    else:
        state = next((s for s in kind.states if s.category.outcome() is ticket.state), None)
        if state is None:
            raise ValueError(f"{kind.name} in {project.name} has no state that is {ticket.state.value}")
    created = scenario.starts_at + described.created
    creator = who(scenario.acting(described.created_by, f"who created {ticket.title!r} (created_by)"))
    iteration_path = project.name
    if described.iteration is not None:
        iteration = next((i for i in project.iterations if i.name == described.iteration), None)
        if iteration is None:
            raise ValueError(f"project {project.name} has no iteration {described.iteration!r}")
        iteration_path = project.iteration_path(iteration)
    fields: dict[str, JsonValue] = {
        AREA_PATH: project.name,
        TEAM_PROJECT: project.name,
        ITERATION_PATH: iteration_path,
        WORK_ITEM_TYPE: kind.name,
        STATE: state.name,
        CREATED_DATE: wire.ado_time(created),
        CREATED_BY: creator,
        CHANGED_DATE: wire.ado_time(created),
        CHANGED_BY: creator,
        TITLE: ticket.title,
        STATE_CHANGE_DATE: wire.ado_time(created),
        PRIORITY: described.priority if described.priority is not None else 2,
    }
    if ticket.body:
        fields[DESCRIPTION] = ticket.body
    if ticket.assignee is not None:
        fields[ASSIGNED_TO] = who(ticket.assignee)
    tags = list(dict.fromkeys([*ticket.labels, *described.tags]))
    if tags:
        fields[TAGS] = "; ".join(tags)
    if described.estimate is not None:
        if kind.estimate is None:
            raise ValueError(f"{kind.name} in {project.name} has no field that sizes it")
        fields[kind.estimate] = described.estimate
    if described.remaining_work is not None:
        fields[REMAINING_WORK] = described.remaining_work
    target = described.target_date
    if described.target_after is not None:
        target = (scenario.starts_at + described.target_after).astimezone(UTC).date()
    if target is not None:
        fields[TARGET_DATE] = wire.ado_time(datetime(target.year, target.month, target.day, tzinfo=UTC))
    relations: list[wire.StoredRelation] = []
    if described.parent is not None:
        if described.parent not in earlier:
            raise ValueError(f"{described.ticket!r} has parent {described.parent!r}, which is not seeded before it")
        parent = earlier[described.parent]
        relations.append(wire.StoredRelation(rel=PARENT_OF, target=parent.id))
    for predecessor in described.predecessors:
        if predecessor not in earlier:
            raise ValueError(f"{described.ticket!r} depends on {predecessor!r}, which is not seeded before it")
        relations.append(wire.StoredRelation(rel=DEPENDS_ON, target=earlier[predecessor].id))
    return wire.StoredWorkItem(
        id=item_id, rev=1, project=project.id, fields=fields, relations=relations, seededFrom=position
    )
