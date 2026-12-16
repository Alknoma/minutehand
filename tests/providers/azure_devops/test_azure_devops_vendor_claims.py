"""Each claim of `CLAIMS.md` about projects, teams, processes, iterations, users and versions, pinned: what Azure
DevOps' reference, its examples and the recorded answers say, answered by the fake."""

from __future__ import annotations

from datetime import timedelta

from tests.providers.azure_devops.ado_org import (
    AGENT,
    CORE,
    GRAPH,
    IRIS,
    IRIS_PAT,
    NOOR,
    PREVIEW,
    START,
    TOMAS,
    VSAEX,
    Org,
    V,
    basic,
    ok,
    refused,
)

SCRUM = "6b724908-ef14-45cf-84f8-768b5384da45"


async def test_a_personal_access_token_acts_as_its_user_and_anything_else_as_the_agent(org: Org) -> None:
    async with org.client(basic(IRIS_PAT)) as iris:
        assert ok(await iris.get(f"{CORE}/_apis/connectionData"))["authenticatedUser"]["id"] == IRIS
    async with org.client("Bearer " + IRIS_PAT) as bearer:
        assert ok(await bearer.get(f"{CORE}/_apis/connectionData"))["authenticatedUser"]["id"] == IRIS
    for authorization in (None, basic("nobody-seeded-this"), "Basic !!!"):
        async with org.client(authorization) as stranger:
            assert ok(await stranger.get(f"{CORE}/_apis/connectionData"))["authenticatedUser"]["id"] == AGENT


async def test_projects_list_with_their_references_and_page_by_top_and_skip(org: Org) -> None:
    listed = ok(await org.http.get(f"{CORE}/_apis/projects?{V}"))
    assert listed["count"] == 3
    launch = next(p for p in listed["value"] if p["name"] == "Launch")
    assert launch["state"] == "wellFormed" and launch["visibility"] == "private"
    assert launch["description"] == "Everything for the launch"
    assert launch["url"] == f"{CORE}/_apis/projects/{launch['id']}"
    paged = ok(await org.http.get(f"{CORE}/_apis/projects?{V}&$top=1&$skip=1"))
    assert [p["id"] for p in paged["value"]] == [listed["value"][1]["id"]]


async def test_a_project_reads_by_name_or_id_with_its_default_team_and_process_when_asked(org: Org) -> None:
    by_name = ok(await org.http.get(f"{CORE}/_apis/projects/Field Ops?{V}&includeCapabilities=true"))
    by_id = ok(await org.http.get(f"{CORE}/_apis/projects/{by_name['id']}?{V}"))
    assert by_id["id"] == by_name["id"] and by_id["defaultTeam"]["name"] == "Field Ops Team"
    assert by_name["capabilities"]["processTemplate"] == {"templateName": "Scrum", "templateTypeId": SCRUM}
    assert "capabilities" not in by_id


async def test_a_project_created_is_an_operation_and_its_capabilities_are_kept(org: Org) -> None:
    org.clock.jump(START + timedelta(minutes=1))
    body = {"name": "Ops", "description": "Run the show",
            "capabilities": {"versioncontrol": {"sourceControlType": "Git"}, "processTemplate": {"templateTypeId": SCRUM}}}  # fmt: skip
    queued = ok(await org.http.post(f"{CORE}/_apis/projects?{V}", json=body), 202)
    assert queued["status"] == "queued" and queued["url"] == f"{CORE}/_apis/operations/{queued['id']}"
    assert ok(await org.http.get(queued["url"] + f"?{V}"))["status"] == "succeeded"
    made = ok(await org.http.get(f"{CORE}/_apis/projects/Ops?{V}&includeCapabilities=true"))
    assert made["capabilities"]["versioncontrol"] == {"sourceControlType": "Git"}
    assert made["lastUpdateTime"] == "2026-08-24T10:51:03Z"
    types = ok(await org.http.get(f"{CORE}/Ops/_apis/wit/workitemtypes?{V}"))
    assert [t["name"] for t in types["value"]] == ["Product Backlog Item", "Bug"]


async def test_a_project_of_a_process_the_organization_has_not_got_is_refused_by_name(org: Org) -> None:
    body = {
        "name": "Odd",
        "capabilities": {"processTemplate": {"templateTypeId": "00000000-0000-0000-0000-000000000000"}},
    }
    assert "process template" in refused(await org.http.post(f"{CORE}/_apis/projects?{V}", json=body), 501)["message"]


async def test_teams_and_their_members_say_who_administers(org: Org) -> None:
    teams = ok(await org.http.get(f"{CORE}/_apis/projects/Launch/teams?{V}"))
    names = {t["name"]: t for t in teams["value"]}
    assert set(names) == {"Launch Team", "Launch Crew"}
    assert names["Launch Team"]["description"] == "The default project team."
    crew = names["Launch Crew"]
    members = ok(await org.http.get(f"{CORE}/_apis/projects/Launch/teams/{crew['id']}/members?{V}"))
    found = {m["identity"]["id"]: m["isTeamAdmin"] for m in members["value"]}
    assert found == {IRIS: True, TOMAS: False}
    assert set(members["value"][0]["identity"]) == {"id", "displayName", "uniqueName", "url", "imageUrl"}


async def test_the_agile_process_types_carry_the_documented_states_colors_and_transitions(org: Org) -> None:
    task = ok(await org.http.get(f"{CORE}/Launch/_apis/wit/workitemtypes/Task?{V}"))
    assert task["referenceName"] == "Microsoft.VSTS.WorkItemTypes.Task" and task["color"] == "F2CB1D"
    assert [s["name"] for s in task["states"]] == ["New", "Active", "Closed", "Removed"]
    assert [t["to"] for t in task["transitions"]["Closed"]] == ["Closed", "Active", "New"]
    assert task["transitions"][""] == [{"to": "New", "actions": None}]
    states = ok(await org.http.get(f"{CORE}/Launch/_apis/wit/workitemtypes/User Story/states?{V}"))
    assert states["value"][0] == {"name": "New", "color": "b2b2b2", "category": "Proposed"}
    assert states["value"][-1] == {"name": "Removed", "category": "Removed"}


async def test_the_basic_process_is_to_do_doing_done_any_to_any(org: Org) -> None:
    issue = ok(await org.http.get(f"{CORE}/Basics/_apis/wit/workitemtypes/Issue?{V}"))
    assert [(s["name"], s["category"]) for s in issue["states"]] == [
        ("To Do", "Proposed"), ("Doing", "InProgress"), ("Done", "Completed")
    ]  # fmt: skip
    assert {t["to"] for t in issue["transitions"]["Done"]} == {"To Do", "Doing", "Done"}


async def test_a_type_lists_the_fields_it_holds_and_sizes_by_its_process(org: Org) -> None:
    story = ok(await org.http.get(f"{CORE}/Launch/_apis/wit/workitemtypes/User Story/fields?{V}"))
    names = {f["referenceName"]: f for f in story["value"]}
    assert "Microsoft.VSTS.Scheduling.StoryPoints" in names and "Microsoft.VSTS.Scheduling.Effort" not in names
    assert names["System.Title"]["alwaysRequired"] is True
    pbi = ok(await org.http.get(f"{CORE}/Field Ops/_apis/wit/workitemtypes/Product Backlog Item/fields?{V}"))
    assert "Microsoft.VSTS.Scheduling.Effort" in {f["referenceName"] for f in pbi["value"]}


async def test_iterations_carry_midnight_dates_and_the_team_keeps_its_own_with_their_time_frame(org: Org) -> None:
    node = ok(await org.http.get(f"{CORE}/Launch/_apis/wit/classificationnodes/Iterations/Sprint 2?{V}"))
    assert node["attributes"] == {"startDate": "2026-08-23T00:00:00Z", "finishDate": "2026-09-05T00:00:00Z"}
    crew = ok(await org.http.get(f"{CORE}/Launch/Launch Crew/_apis/work/teamsettings/iterations?{V}"))
    assert [(i["name"], i["path"], i["attributes"]["timeFrame"]) for i in crew["value"]] == [
        ("Sprint 2", "Launch\\Sprint 2", "current")
    ]
    default = ok(
        await org.http.get(f"{CORE}/Launch/Launch Team/_apis/work/teamsettings/iterations?{V}&$timeframe=current")
    )
    assert [i["name"] for i in default["value"]] == ["Sprint 2"]


async def test_graph_users_and_entitlements_say_member_or_guest_and_access_level(org: Org) -> None:
    users = ok(await org.http.get(f"{GRAPH}/_apis/graph/users?api-version=7.1-preview.1"))
    by_mail = {u["mailAddress"]: u for u in users["value"]}
    assert by_mail["noor@example.com"]["metaType"] == "guest"
    assert by_mail["iris@example.com"]["metaType"] == "member"
    assert by_mail["casey@outside.example"]["displayName"] == "Casey Contractor"
    one = ok(
        await org.http.get(
            f"{GRAPH}/_apis/graph/users/{by_mail['noor@example.com']['descriptor']}?api-version=7.1-preview.1"
        )
    )
    assert one["originId"] == NOOR
    entitlement = ok(await org.http.get(f"{VSAEX}/_apis/userentitlements/{NOOR}?{V}"))
    assert entitlement["accessLevel"]["accountLicenseType"] == "stakeholder"
    assert entitlement["accessLevel"]["licenseDisplayName"] == "Stakeholder"
    listed = ok(await org.http.get(f"{VSAEX}/_apis/userentitlements?{V}"))
    assert listed["totalCount"] == 5


async def test_graph_users_without_preview_is_the_recorded_400(org: Org) -> None:
    body = refused(await org.http.get(f"{GRAPH}/_apis/graph/users?{V}"), 400)
    assert body["typeKey"] == "VssInvalidPreviewVersionException"


async def test_a_version_other_than_7_1_is_refused_by_name(org: Org) -> None:
    assert "7.1 only" in refused(await org.http.get(f"{CORE}/_apis/projects?api-version=7.0"), 501)["message"]


async def test_a_preview_flag_on_a_released_resource_is_refused_by_name(org: Org) -> None:
    assert "not a preview" in refused(await org.http.get(f"{CORE}/_apis/projects?{PREVIEW}"), 501)["message"]


async def test_a_write_without_api_version_is_refused_by_name(org: Org) -> None:
    answer = await org.http.post(f"{CORE}/_apis/wit/workitemsbatch", json={"ids": [org.seeded(0)]})
    assert "without api-version" in refused(answer, 501)["message"]


async def test_a_project_the_organization_has_not_got_is_refused_by_name(org: Org) -> None:
    assert "has not got" in refused(await org.http.get(f"{CORE}/_apis/projects/Nope?{V}"), 501)["message"]


async def test_a_projects_default_team_holds_the_users_added_to_it_and_the_agent(org: Org) -> None:
    """Adding a user to a project puts them in its default team
    (https://learn.microsoft.com/en-us/azure/devops/organizations/security/add-users-team-project): the seed's
    `members` of Field Ops, and the agent; Launch, naming none, holds every user."""
    field = ok(await org.http.get(f"{CORE}/_apis/projects/Field Ops?{V}"))["defaultTeam"]["id"]
    members = ok(await org.http.get(f"{CORE}/_apis/projects/Field Ops/teams/{field}/members?{V}"))
    assert {m["identity"]["id"] for m in members["value"]} == {AGENT, IRIS}
    launch = ok(await org.http.get(f"{CORE}/_apis/projects/Launch?{V}"))["defaultTeam"]["id"]
    everyone = ok(await org.http.get(f"{CORE}/_apis/projects/Launch/teams/{launch}/members?{V}"))
    assert {AGENT, IRIS, TOMAS, NOOR} <= {m["identity"]["id"] for m in everyone["value"]}


async def test_work_item_type_categories_hold_the_projects_types_by_process(org: Org) -> None:
    """Basic's as recorded, Scrum's as the List example gives them, Agile's with User Story as its requirement."""

    def held(answer: dict[str, object]) -> dict[str, list[str]]:
        found = answer["value"]
        assert isinstance(found, list)
        return {c["referenceName"]: [t["name"] for t in c["workItemTypes"]] for c in found}

    launch = ok(await org.http.get(f"{CORE}/Launch/_apis/wit/workitemtypecategories?{V}"))
    assert held(launch) == {
        "Microsoft.BugCategory": ["Bug"], "Microsoft.EpicCategory": ["Epic"], "Microsoft.FeatureCategory": ["Feature"],
        "Microsoft.RequirementCategory": ["User Story"], "Microsoft.TaskCategory": ["Task"],
    }  # fmt: skip
    requirement = next(c for c in launch["value"] if c["referenceName"] == "Microsoft.RequirementCategory")
    assert requirement["name"] == "Requirement Category"
    assert requirement["defaultWorkItemType"]["name"] == "User Story"
    assert requirement["defaultWorkItemType"]["url"].endswith(
        "/_apis/wit/workItemTypes/Microsoft.VSTS.WorkItemTypes.UserStory"
    )
    basics = ok(await org.http.get(f"{CORE}/Basics/_apis/wit/workitemtypecategories?{V}"))
    assert held(basics) == {
        "Microsoft.BugCategory": ["Issue"], "Microsoft.EpicCategory": ["Epic"],
        "Microsoft.RequirementCategory": ["Issue"], "Microsoft.TaskCategory": ["Task"],
    }  # fmt: skip
    field_ops = ok(await org.http.get(f"{CORE}/Field Ops/_apis/wit/workitemtypecategories?{V}"))
    assert held(field_ops) == {
        "Microsoft.BugCategory": ["Bug"],
        "Microsoft.RequirementCategory": ["Product Backlog Item"],
    }


async def test_processes_list_the_organizations_with_the_default_marked(org: Org) -> None:
    listed = ok(await org.http.get(f"{CORE}/_apis/process/processes?{V}"))
    by_name = {p["name"]: p for p in listed["value"]}
    assert set(by_name) == {"Agile", "Scrum", "Basic"} and listed["count"] == 3
    assert by_name["Scrum"]["id"] == SCRUM and by_name["Scrum"]["type"] == "system"
    assert [n for n, p in by_name.items() if p["isDefault"]] == ["Agile"]
    one = ok(await org.http.get(f"{CORE}/_apis/process/processes/{SCRUM}?{V}"))
    assert one["name"] == "Scrum" and one["url"] == f"{CORE}/_apis/process/processes/{SCRUM}"


async def test_projects_skip_as_many_as_the_continuation_token_says_were_fetched(org: Org) -> None:
    every = ok(await org.http.get(f"{CORE}/_apis/projects?{V}"))["value"]
    rest = ok(await org.http.get(f"{CORE}/_apis/projects?{V}&continuationToken=1&$top=5"))["value"]
    assert [p["id"] for p in rest] == [p["id"] for p in every[1:]]


async def test_a_storage_key_resolves_to_the_users_descriptor(org: Org) -> None:
    found = ok(await org.http.get(f"{GRAPH}/_apis/graph/descriptors/{NOOR}?{V}"))
    user = ok(await org.http.get(f"{GRAPH}/_apis/graph/users/{found['value']}?api-version=7.1-preview.1"))
    assert user["originId"] == NOOR
    assert set(found["_links"]) == {"self", "storageKey", "subject"}


async def test_user_entitlements_filter_by_name_user_type_license_and_status(org: Org) -> None:
    async def mails(query: str) -> set[str]:
        answer = ok(
            await org.http.get(f"{VSAEX}/_apis/userentitlements", params={"api-version": "7.1", "$filter": query})
        )
        return {e["user"]["mailAddress"] for e in answer["items"]}

    assert await mails("name eq 'casey'") == {"casey@outside.example"}
    assert await mails("name eq 'Iris'") == {"iris@example.com"}
    assert await mails("userType eq 'guest'") == {"noor@example.com", "casey@outside.example"}
    assert await mails("licenseId eq 'Account-Stakeholder' and userType eq 'guest'") == {"noor@example.com"}
    assert await mails("licenseStatus eq 'Disabled'") == set()


async def test_an_entitlement_filter_the_fake_cannot_answer_is_refused_by_name(org: Org) -> None:
    for query, named in (("name eq 'IRIS'", "letter case"), ("userType eq 'guest' or name eq 'x'", "$filter clause")):
        answer = await org.http.get(f"{VSAEX}/_apis/userentitlements", params={"api-version": "7.1", "$filter": query})
        assert named in refused(answer, 501)["message"]
    answer = await org.http.get(f"{VSAEX}/_apis/userentitlements?{V}&continuationToken=abc")
    assert "continuationToken" in refused(answer, 501)["message"]


async def test_a_permission_evaluation_batch_is_refused_by_name(org: Org) -> None:
    body = {"alwaysAllowAdministrators": False, "evaluations": [
        {"securityNamespaceId": "52d39943-cb85-4d7f-8fa8-c6baac873819", "token": "$PROJECT:vstfs:///x", "permissions": 1}]}  # fmt: skip
    answer = await org.http.post(f"{CORE}/_apis/security/permissionevaluationbatch?{V}", json=body)
    assert (
        "POST dev.azure.com/{organization}/_apis/security/permissionevaluationbatch" in refused(answer, 501)["message"]
    )
