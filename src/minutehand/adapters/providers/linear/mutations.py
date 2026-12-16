"""The mutations this provider serves, each as its description in Linear's schema says it acts.

Every input key the agent sends must be one the schema gives the input and this provider acts on (`wire.SERVED_INPUT`);
one the schema gives and this provider does not act on is refused by name, never ignored. A case Linear's schema and
pages describe but whose answer they do not give (an id naming nothing, a key already taken) is refused by name.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import JsonValue

from minutehand.adapters.providers.linear import state, surface, wire
from minutehand.adapters.providers.linear.state import LinearWorld
from minutehand.domain.errors import NotServed
from minutehand.domain.world import Actor, Operation

Made = (
    wire.LinearIssue
    | wire.LinearComment
    | wire.LinearRelation
    | wire.LinearTeam
    | wire.LinearMembership
    | wire.LinearLabel
)


def _input(type_name: str, value: JsonValue) -> dict[str, JsonValue]:
    """`value` as the input object `type_name`, every key one this provider acts on."""
    if not isinstance(value, dict):
        raise wire.undocumented(f"a {type_name} that is not an input object")
    fields = surface.INPUTS[type_name]
    for key in value:
        if key not in fields:
            raise wire.undocumented(f"`{key}` in a {type_name}, which Linear's schema does not give it")
        if key not in wire.SERVED_INPUT[type_name]:
            raise NotServed(f"`{key}` in a {type_name}")
    return value


class Mutations:
    """The served mutations, made by `caller` at `now`."""

    def __init__(self, linear: LinearWorld, caller: wire.LinearUser, now: datetime) -> None:
        self.linear = linear
        self.caller = caller
        self.now = now
        self.at = wire.stamp(now)

    def run(self, name: str, given: dict[str, JsonValue]) -> Made:
        match name:
            case "issueCreate":
                return self.issue_create(_required(given, "input"))
            case "issueUpdate":
                return self.issue_update(_id(given), _required(given, "input"))
            case "issueDelete":
                permanently = given["permanentlyDelete"] if "permanentlyDelete" in given else None
                return self.issue_delete(_id(given), permanently)
            case "issueAddLabel" | "issueRemoveLabel":
                return self.issue_label(_id(given), _string(given, "labelId"), add=name == "issueAddLabel")
            case "commentCreate":
                return self.comment_create(_required(given, "input"))
            case "issueRelationCreate":
                return self.relation_create(_required(given, "input"))
            case "teamCreate":
                return self.team_create(_required(given, "input"))
            case "teamMembershipCreate":
                return self.membership_create(_required(given, "input"))
            case "issueLabelCreate":
                return self.label_create(_required(given, "input"))
            case _:
                raise NotServed(f"the mutation field `{name}`")

    # ------------------------------------------------------------------ lookups

    def _issue(self, wanted: str) -> wire.LinearIssue:
        """An issue "by UUID or human-readable identifier" (`Mutation.issueUpdate`)."""
        found = self.linear.issue(wanted) or self.linear.issue_by_identifier(wanted)
        if found is None:
            raise wire.undocumented("a mutation naming an issue the world does not hold")
        return found

    def _team(self, wanted: str) -> wire.LinearTeam:
        found = self.linear.team(wanted)
        if found is None:
            raise wire.undocumented("a mutation naming a team the world does not hold")
        return found

    def _user(self, wanted: str) -> wire.LinearUser:
        found = self.linear.user(wanted)
        if found is None:
            raise wire.undocumented("a mutation naming a user the world does not hold")
        return found

    def _state(self, team: wire.LinearTeam, wanted: str) -> wire.LinearState:
        found = self.linear.state(wanted)
        if found is None or found.team != team.id:
            raise wire.undocumented("a `stateId` naming no workflow state of the issue's team")
        return found

    def _labels(self, team: wire.LinearTeam, wanted: list[str]) -> list[str]:
        """Labels "available to the issue's team" (`Mutation.issueAddLabel`): "Issues in a sub-team can use labels
        scoped to the sub-team, its parent team, or the workspace" (https://linear.app/docs/sub-teams); never a group
        ("Groups cannot be applied directly to issues", `IssueLabel.isGroup`). A label of a team further up is refused
        by name: the page names the parent only."""
        found: list[str] = []
        above = [t.id for t in self.linear.ancestors(team)]
        for label_id in wanted:
            label = self.linear.label(label_id)
            if label is not None and label.team is not None and label.team in above[1:]:
                raise wire.undocumented("a label of a team above the issue's team's parent")
            if label is None or label.team not in (None, team.id, team.parent):
                raise wire.undocumented("a label that is not available to the issue's team")
            if label.is_group:
                raise wire.undocumented("a label group applied to an issue")
            if label.id not in found:
                found.append(label.id)
        return found

    def _one_of_each_group(self, labels: list[str]) -> list[str]:
        """`labels`, refused by name when two belong to one single-select group: Linear documents that only one may
        be applied, and not what its API answers to a second."""
        group = self.linear.clash(labels)
        if group is not None:
            raise wire.undocumented(f"a second label of the single-select label group {group.name!r} on one issue")
        return labels

    def _cycle(self, team: wire.LinearTeam, wanted: str) -> str:
        cycle = self.linear.cycle(wanted)
        if cycle is None or cycle.team != team.id:
            raise wire.undocumented("a `cycleId` naming no cycle of the issue's team")
        return cycle.id

    def _parent(self, wanted: str, issue: str | None) -> str:
        parent = self._issue(wanted)
        if parent.id == issue:
            raise wire.undocumented("an issue made its own parent")
        return parent.id

    # ------------------------------------------------------------------ issues

    def issue_create(self, value: JsonValue) -> wire.LinearIssue:
        """ "Creates an issue in the chosen team and returns it with its assigned identifier"; with no `stateId`, "the
        issue will be assigned to the team's first state in the Backlog workflow state category"
        (https://linear.app/developers/graphql), or the triage state when triage is on and the caller is not a
        member ("When enabled, issues created by non-members or integrations are routed to a triage state",
        `Team.triageEnabled`)."""
        sent = wire.read_input(wire.IssueCreateIn, _input("IssueCreateInput", value), "IssueCreateInput")
        team = self._team(sent.teamId)
        if sent.title is None:
            raise wire.undocumented("an issue created with no title")
        if sent.stateId is not None:
            status = self._state(team, sent.stateId)
        else:
            statuses = self.linear.states(team.id)
            member = any(m.team == team.id and m.user == self.caller.id for m in self.linear.memberships())
            kind = wire.StateType.TRIAGE if team.triage_enabled and not member else wire.StateType.BACKLOG
            found = next((s for s in statuses if s.type is kind), None)
            if found is None:
                raise wire.undocumented(f"an issue created with no state in a team with no {kind.value} state")
            status = found
        made = self.linear.mint("issue")
        number = team.issue_count + 1
        issue = wire.LinearIssue(
            id=made,
            team=team.id,
            number=number,
            title=sent.title,
            description=sent.description,
            priority=sent.priority if sent.priority is not None else 0,
            estimate=float(sent.estimate) if sent.estimate is not None else None,
            due_date=sent.dueDate.isoformat() if sent.dueDate is not None else None,
            state="",
            assignee=self._user(sent.assigneeId).id if sent.assigneeId is not None else None,
            creator=self.caller.id,
            parent=self._parent(sent.parentId, None) if sent.parentId is not None else None,
            labels=self._one_of_each_group(self._labels(team, sent.labelIds or [])),
            cycle=self._cycle(team, sent.cycleId) if sent.cycleId is not None else None,
            sort_order=float(number),
            created_at=self.at,
            updated_at=self.at,
        )
        issue = self.linear.moved(issue, status, self.now)
        self.linear.put_record(
            team.model_copy(update={"issue_count": number}),
            parent=state.TEAMS,
            actor=Actor.AGENT,
            operation=Operation.UPDATE,
        )
        self.linear.put_issue(issue, operation=Operation.CREATE, actor=Actor.AGENT)
        return issue

    def issue_update(self, wanted: str, value: JsonValue) -> wire.LinearIssue:
        """ "Omitted fields keep their values; list inputs replace their existing lists unless an add/remove field is
        used" (`Mutation.issueUpdate`); a nullable field sent as null is cleared."""
        issue = self._issue(wanted)
        sent = wire.read_input(wire.IssueUpdateIn, _input("IssueUpdateInput", value), "IssueUpdateInput")
        given = sent.model_fields_set
        team = self._team(issue.team)
        update: dict[str, object] = {}
        held = {"title": sent.title, "priority": sent.priority, "stateId": sent.stateId, "labelIds": sent.labelIds}
        for key, value in held.items():
            if key in given and value is None:
                raise wire.undocumented(f"`{key}` sent as null on an issue")
        if "labelIds" in given and given & {"addedLabelIds", "removedLabelIds"}:
            raise wire.undocumented("`labelIds` sent beside `addedLabelIds` or `removedLabelIds`")
        if sent.title is not None:
            update["title"] = sent.title
        if "description" in given:
            update["description"] = sent.description
        if "assigneeId" in given:
            update["assignee"] = self._user(sent.assigneeId).id if sent.assigneeId is not None else None
        if sent.priority is not None:
            update["priority"] = sent.priority
        if "estimate" in given:
            update["estimate"] = float(sent.estimate) if sent.estimate is not None else None
        if "dueDate" in given:
            update["due_date"] = sent.dueDate.isoformat() if sent.dueDate is not None else None
        if "parentId" in given:
            update["parent"] = self._parent(sent.parentId, issue.id) if sent.parentId is not None else None
        if "cycleId" in given:
            update["cycle"] = self._cycle(team, sent.cycleId) if sent.cycleId is not None else None
        labels = list(issue.labels)
        if sent.labelIds is not None:
            labels = self._labels(team, sent.labelIds)
        for added in self._labels(team, sent.addedLabelIds or []):
            if added not in labels:
                labels.append(added)
        removed = sent.removedLabelIds or []
        labels = [lb for lb in labels if lb not in {r.lower() for r in removed}]
        update["labels"] = self._one_of_each_group(labels)
        update["updated_at"] = self.at
        changed = issue.model_copy(update=update)
        if sent.stateId is not None:
            changed = self.linear.moved(changed, self._state(team, sent.stateId), self.now)
        self.linear.put_issue(changed, operation=Operation.UPDATE, actor=Actor.AGENT)
        return changed

    def issue_delete(self, wanted: str, permanently: JsonValue) -> wire.LinearIssue:
        """ "Moves an issue to the trash and trashes its unarchived sub-issues that you can access"
        (`Mutation.issueDelete`): a trashed issue is archived ("Trashed issues are also archived", `Issue.trashed`)
        and `issue(id:)` still answers it ("Archived issues can also be returned", `Query.issue`)."""
        if permanently is True:
            raise NotServed("`issueDelete` with `permanentlyDelete`")
        issue = self._issue(wanted)
        self._trash(issue)
        trashed = self.linear.issue(issue.id)
        assert trashed is not None
        return trashed

    def _trash(self, issue: wire.LinearIssue) -> None:
        for child in self.linear.issues():
            if child.parent == issue.id and child.archived_at is None:
                self._trash(child)
        self.linear.trash(issue.model_copy(update={"archived_at": self.at, "trashed": True}), actor=Actor.AGENT)

    def issue_label(self, wanted: str, label: str, *, add: bool) -> wire.LinearIssue:
        """`issueAddLabel`: "Add a label without replacing the issue's existing labels. The label must be available to
        the issue's team"; `issueRemoveLabel`: "Remove one label while keeping the issue's other labels"."""
        issue = self._issue(wanted)
        team = self._team(issue.team)
        found = self._labels(team, [label])[0]
        if add:
            labels = issue.labels if found in issue.labels else [*issue.labels, found]
        else:
            if found not in issue.labels:
                raise wire.undocumented("`issueRemoveLabel` of a label the issue does not carry")
            labels = [lb for lb in issue.labels if lb != found]
        changed = issue.model_copy(update={"labels": self._one_of_each_group(list(labels)), "updated_at": self.at})
        self.linear.put_issue(changed, operation=Operation.UPDATE, actor=Actor.AGENT)
        return changed

    # ------------------------------------------------------------------ comments and relations

    def comment_create(self, value: JsonValue) -> wire.LinearComment:
        """ "Creates a comment on one resource, or a reply when parentId is supplied" (`Mutation.commentCreate`), by
        the caller, its body as written."""
        sent = wire.read_input(wire.CommentCreateIn, _input("CommentCreateInput", value), "CommentCreateInput")
        issue = self._issue(sent.issueId)
        if not sent.body.strip():
            raise wire.undocumented("a comment with no words")
        parent: str | None = None
        if sent.parentId is not None:
            above = self.linear.comment(sent.parentId)
            if above is None or above.issue != issue.id:
                raise wire.undocumented("a `parentId` naming no comment of the issue")
            parent = above.id
        comment = wire.LinearComment(
            id=self.linear.mint("comment"),
            issue=issue.id,
            body=sent.body,
            user=self.caller.id,
            parent=parent,
            created_at=self.at,
            updated_at=self.at,
        )
        self.linear.put_comment(comment, actor=Actor.AGENT)
        return comment

    def relation_create(self, value: JsonValue) -> wire.LinearRelation:
        """ "Creates a relationship between two issues, replacing any conflicting relation between the pair and reusing
        an identical one" (`Mutation.issueRelationCreate`). A duplicate, which also closes the source and moves its
        customer requests, is refused by name."""
        sent = wire.read_input(
            wire.IssueRelationCreateIn, _input("IssueRelationCreateInput", value), "IssueRelationCreateInput"
        )
        if sent.type is wire.RelationType.DUPLICATE:
            raise NotServed("`issueRelationCreate` of type `duplicate`")
        issue, related = self._issue(sent.issueId), self._issue(sent.relatedIssueId)
        if issue.id == related.id:
            raise wire.undocumented("an issue related to itself")
        pair = {issue.id, related.id}
        between = [r for r in self.linear.relations() if {r.issue, r.related} == pair]
        same = next((r for r in between if (r.issue, r.related, r.type) == (issue.id, related.id, sent.type)), None)
        if same is not None:
            return same
        for conflicting in between:
            self.linear.delete_record(conflicting.id, parent=state.RELATIONS, actor=Actor.AGENT)
        relation = wire.LinearRelation(
            id=self.linear.mint("relation"),
            type=sent.type,
            issue=issue.id,
            related=related.id,
            created_at=self.at,
            updated_at=self.at,
        )
        self.linear.put_record(relation, parent=state.RELATIONS, actor=Actor.AGENT)
        return relation

    # ------------------------------------------------------------------ teams

    def team_create(self, value: JsonValue) -> wire.LinearTeam:
        """ "Creates a team with workflow states, labels, and other initial resources. You become a member"
        (`Mutation.teamCreate`): the statuses a new team has (https://linear.app/docs/configuring-workflows), and the
        caller's membership. Its labels and settings Linear does not document are refused by name when asked for."""
        sent = wire.read_input(wire.TeamCreateIn, _input("TeamCreateInput", value), "TeamCreateInput")
        if self.linear.team_by_key(sent.key) is not None:
            raise wire.undocumented("a team created with a key another team holds")
        if sent.issueEstimationType is not None and sent.issueEstimationType not in wire.ESTIMATION_TYPES:
            raise wire.undocumented("an `issueEstimationType` the schema does not list")
        made = self.linear.mint("team")
        team = wire.LinearTeam(
            id=made,
            name=sent.name,
            key=sent.key,
            description=sent.description,
            made_by_api=True,
            issue_estimation_type=sent.issueEstimationType,
            created_at=self.at,
            updated_at=self.at,
        )
        statuses = [
            wire.LinearState(
                id=self.linear.mint("state", name),
                team=made,
                name=name,
                type=kind,
                created_at=self.at,
                updated_at=self.at,
            )
            for name, kind in state.DEFAULT_STATES
        ]
        membership = wire.LinearMembership(
            id=self.linear.mint("membership"),
            team=made,
            user=self.caller.id,
            owner=self.linear.organization().team_owners,
            created_at=self.at,
            updated_at=self.at,
        )
        self.linear.put_record(team, parent=state.TEAMS, actor=Actor.AGENT)
        for status in statuses:
            self.linear.put_record(status, parent=state.STATES, actor=Actor.AGENT)
        self.linear.put_record(membership, parent=state.MEMBERSHIPS, actor=Actor.AGENT)
        return team

    def label_create(self, value: JsonValue) -> wire.LinearLabel:
        """A label of the team `teamId` names, or of the workspace with none ("Workspace labels are identified by their
        team being null", `IssueLabel.organization`), its words as sent. A name another label of that scope holds is
        refused by name: Linear's answer is not documented."""
        sent = wire.read_input(wire.IssueLabelCreateIn, _input("IssueLabelCreateInput", value), "IssueLabelCreateInput")
        team = self._team(sent.teamId).id if sent.teamId is not None else None
        if any(lb.name == sent.name and lb.team == team for lb in self.linear.labels()):
            raise wire.undocumented("a label named as another of the same team or workspace")
        group = sent.isGroup is True
        if sent.groupType is not None and not group:
            raise wire.undocumented("a `groupType` on a label that is not a group")
        parent: str | None = None
        if sent.parentId is not None:
            if group:
                raise wire.undocumented("a label group made inside another group")
            above = self.linear.label(sent.parentId)
            if above is None or not above.is_group:
                raise wire.undocumented("a `parentId` naming no label group")
            parent = above.id
        label = wire.LinearLabel(
            id=self.linear.mint("label"),
            name=sent.name,
            color=sent.color,
            description=sent.description,
            team=team,
            is_group=group,
            parent=parent,
            group_type=sent.groupType,
            created_at=self.at,
            updated_at=self.at,
        )
        self.linear.put_record(label, parent=state.LABELS, actor=Actor.AGENT)
        return label

    def membership_create(self, value: JsonValue) -> wire.LinearMembership:
        """ "Adds a user to an active team ... The operation fails if the user is already a member"
        (`Mutation.teamMembershipCreate`); the words it fails with are not documented, so that case is refused by
        name."""
        sent = wire.read_input(
            wire.TeamMembershipCreateIn, _input("TeamMembershipCreateInput", value), "TeamMembershipCreateInput"
        )
        team, user = self._team(sent.teamId), self._user(sent.userId)
        if any(m.team == team.id and m.user == user.id for m in self.linear.memberships()):
            raise wire.undocumented("a team membership for a user already a member")
        membership = wire.LinearMembership(
            id=self.linear.mint("membership"), team=team.id, user=user.id, created_at=self.at, updated_at=self.at
        )
        self.linear.put_record(membership, parent=state.MEMBERSHIPS, actor=Actor.AGENT)
        return membership


def _string(given: dict[str, JsonValue], name: str) -> str:
    value = given[name] if name in given else None
    if not isinstance(value, str):
        raise wire.undocumented(f"`{name}` given something that is not a string")
    return value


def _required(given: dict[str, JsonValue], name: str) -> JsonValue:
    if name not in given:
        raise wire.undocumented(f"`{name}` given as a variable that was not sent")
    return given[name]


def _id(given: dict[str, JsonValue]) -> str:
    return _string(given, "id")
