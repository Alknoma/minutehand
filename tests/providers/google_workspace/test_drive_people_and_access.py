"""Who sees what, what people do without the agent, and the refusals that follow from both."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from minutehand.adapters.providers.google_workspace import state
from minutehand.adapters.providers.google_workspace.provider import build
from minutehand.adapters.providers.google_workspace.seed import FaultSeed, WorkspaceSeed
from minutehand.adapters.providers.google_workspace.wire import FaultKind
from minutehand.adapters.store.sqlite import SqliteStore
from minutehand.application.run_clock import RunClock
from minutehand.domain.scenario import (
    Access,
    AccessRole,
    Commented,
    DocumentHappening,
    Edited,
    FieldSet,
    Moved,
    ProviderSeed,
    SeededChannel,
    SeededDocument,
    Shared,
    SharedSpace,
)
from minutehand.domain.world import Actor, Operation
from tests.providers.google_workspace.drive_world import (
    AUTH,
    FOLDER,
    OWNER,
    SCENARIO,
    START,
    TOKEN,
    Drive,
    answer,
    client_for,
    create_doc,
    files_of,
    issue,
    listed,
    names_of,
    reason_of,
)

DOV = {"Authorization": "Bearer ya29.dov"}


def faults_seed(*faults: FaultSeed) -> ProviderSeed:
    """Drive's own seed, declaring these faults."""
    return ProviderSeed(provider="google_workspace", body=WorkspaceSeed(faults=list(faults)).model_dump_json())


@pytest.fixture
def dov(drive: Drive) -> dict[str, str]:
    issue(drive.store, "ya29.dov", "dov@example.com")
    return DOV


async def test_a_file_is_seen_only_by_its_owner_and_whoever_is_granted_it(
    drive: Drive, api: httpx.AsyncClient, dov: dict[str, str]
) -> None:
    made = await create_doc(api, "Owner Only", "private")
    hidden = await api.get(f"/drive/v3/files/{made['id']}", headers=dov)
    before = names_of(await listed(api, "name = 'Owner Only'"))
    dov_before = answer(await api.get("/drive/v3/files", params={"q": "name = 'Owner Only'"}, headers=dov))
    await api.post(
        f"/drive/v3/files/{made['id']}/permissions",
        json={"type": "user", "role": "reader", "emailAddress": "dov@example.com"},
        headers=AUTH,
    )
    seen = await api.get(f"/drive/v3/files/{made['id']}", headers=dov)
    write = await api.patch(f"/drive/v3/files/{made['id']}", json={"name": "Dov's"}, headers=dov)

    assert reason_of(hidden, 404) == "notFound", "a file you may not see is not found, as in Drive"
    assert before == ["Owner Only"] and dov_before["files"] == []
    assert seen.status_code == 200
    assert reason_of(write, 403) == "insufficientFilePermissions"


async def test_a_link_shared_with_anyone_opens_but_is_not_found_by_search(
    api: httpx.AsyncClient, dov: dict[str, str]
) -> None:
    made = await create_doc(api, "Linked", "by link")
    await api.post(f"/drive/v3/files/{made['id']}/permissions", json={"type": "anyone", "role": "reader"}, headers=AUTH)
    opened = await api.get(f"/drive/v3/files/{made['id']}", headers=dov)
    searched = answer(await api.get("/drive/v3/files", params={"q": "name = 'Linked'"}, headers=dov))
    assert opened.status_code == 200 and searched["files"] == []


async def test_a_writer_may_not_trash_or_delete_a_file_in_someone_elses_my_drive_is_refused(
    api: httpx.AsyncClient, dov: dict[str, str]
) -> None:
    made = await create_doc(api, "Mara's", "mine")
    await api.post(
        f"/drive/v3/files/{made['id']}/permissions",
        json={"type": "user", "role": "writer", "emailAddress": "dov@example.com"},
        headers=AUTH,
    )
    trash = await api.patch(f"/drive/v3/files/{made['id']}", json={"trashed": True}, headers=dov)
    delete = await api.delete(f"/drive/v3/files/{made['id']}", headers=dov)
    rename = await api.patch(f"/drive/v3/files/{made['id']}", json={"name": "Renamed by Dov"}, headers=dov)
    assert reason_of(trash, 403) == "insufficientFilePermissions"
    assert reason_of(delete, 403) == "insufficientFilePermissions"
    assert rename.status_code == 200


def test_a_fault_naming_a_call_this_fake_does_not_answer_is_refused_at_seeding(tmp_path: Path) -> None:
    faulty = SCENARIO.model_copy(
        update={"provider_seeds": [faults_seed(FaultSeed(operation="files.watch", kind=FaultKind.NOT_FOUND))]}
    )
    with pytest.raises(
        ValueError, match=r"'files\.watch', which is not a Google Drive, Docs, Slides, Gmail or Calendar call"
    ):
        build().seed(faulty, SqliteStore(tmp_path / "w.db", "root", RunClock(START)))


def test_a_seeded_channel_on_google_workspace_is_refused_at_seeding(tmp_path: Path) -> None:
    """Gmail has no channel or chat, so a seeded channel would be dropped; it is refused, naming the provider."""
    chatty = SCENARIO.model_copy(
        update={"channels": [SeededChannel(provider="google_workspace", name="launch", members=["dov"])]}
    )
    with pytest.raises(
        ValueError, match=r"the seeded channel 'launch' is on google_workspace, which holds no channels"
    ):
        build().seed(chatty, SqliteStore(tmp_path / "w.db", "root", RunClock(START)))


async def test_a_fault_is_played_once_per_time_and_its_count_is_in_the_world(tmp_path: Path) -> None:
    faulty = SCENARIO.model_copy(
        update={
            "provider_seeds": [
                faults_seed(
                    FaultSeed(
                        operation="files.list",
                        kind=FaultKind.UNAVAILABLE,
                        times=2,
                        after=timedelta(hours=1),
                    )
                )
            ]
        }
    )
    clock = RunClock(START)
    store = SqliteStore(tmp_path / "w.db", "root", clock)
    build().seed(faulty, store)
    issue(store, "ya29.a token the run issued to the owner", "mara@example.com")
    async with client_for(build(), store, clock) as api:
        early = await api.get("/drive/v3/files", headers=AUTH)
        clock.jump(START + timedelta(hours=1))
        statuses = [(await api.get("/drive/v3/files", headers=AUTH)).status_code for _ in range(3)]
        fork = store.fork("before", at_seq=store.head() - 3, clock=RunClock(START + timedelta(hours=1)))
    async with client_for(build(), fork, RunClock(START + timedelta(hours=1))) as forked:
        replayed = (await forked.get("/drive/v3/files", headers=AUTH)).status_code
    assert early.status_code == 200
    assert statuses == [503, 503, 200]
    assert replayed == 503, "a fork before the second refusal plays it again"


async def test_people_edit_move_and_share_a_seeded_document_as_themselves(
    drive: Drive, api: httpx.AsyncClient, dov: dict[str, str]
) -> None:
    drive.clock.jump(START + timedelta(hours=2))
    for action in (
        Edited(append="Initech joined."),
        Moved(folder="Procurement/Archive"),
        Shared(access=Access(person="dov", role=AccessRole.COMMENTER)),
    ):
        drive.provider.change(
            DocumentHappening(
                document="Supplier Shortlist",
                person="mara",
                after=timedelta(hours=2),
                action=action,
            ),
            SCENARIO,
            drive.store,
            drive.clock,
        )
    shortlist = files_of(
        answer(
            await api.get(
                "/drive/v3/files",
                params={
                    "q": "name = 'Supplier Shortlist'",
                    "fields": "files(id,parents,modifiedTime,lastModifyingUser,shared)",
                },
                headers=AUTH,
            )
        )
    )[0]
    exported = await api.get(
        f"/drive/v3/files/{shortlist['id']}/export", params={"mimeType": "text/plain"}, headers=AUTH
    )
    parents, modifier = shortlist["parents"], shortlist["lastModifyingUser"]
    assert isinstance(parents, list) and isinstance(modifier, dict)
    archive = answer(await api.get(f"/drive/v3/files/{parents[0]}", params={"fields": "name"}, headers=AUTH))
    by_dov = await api.get(f"/drive/v3/files/{shortlist['id']}", headers=dov)
    people = [(e.actor, e.operation) for e in drive.store.events() if e.actor is Actor.PERSON]

    assert exported.text.endswith("Initech joined.\r\n")
    assert archive == {"name": "Archive"}
    assert shortlist["modifiedTime"] == "2026-09-14T10:30:00.000Z" and shortlist["shared"] is True
    assert modifier["emailAddress"] == "mara@example.com"
    assert by_dov.status_code == 200
    assert people and all(op in (Operation.CREATE, Operation.UPDATE) for _, op in people)


async def test_a_person_comments_on_a_seeded_document_and_the_agent_reads_it_as_theirs(
    drive: Drive, api: httpx.AsyncClient
) -> None:
    drive.clock.jump(START + timedelta(hours=3))
    happening = DocumentHappening(
        document="Supplier Shortlist", person="mara", after=timedelta(hours=3), action=Commented(text="Initech too?")
    )
    drive.provider.change(happening, SCENARIO, drive.store, drive.clock)
    found = files_of(
        answer(await api.get("/drive/v3/files", params={"q": "name = 'Supplier Shortlist'"}, headers=AUTH))
    )[0]
    listed_comments = answer(
        await api.get(
            f"/drive/v3/files/{found['id']}/comments",
            params={"fields": "comments(content,author(displayName,me),createdTime)"},
            headers=AUTH,
        )
    )
    assert listed_comments["comments"] == [
        {
            "content": "Initech too?",
            "author": {"displayName": "Mara Lindqvist", "me": False},
            "createdTime": "2026-09-14T11:30:00.000Z",
        }
    ]


def test_a_field_set_on_a_drive_document_is_refused_at_load_naming_the_happening() -> None:
    from minutehand.adapters.proxy.registry import Registry
    from minutehand.application.refusals import RunRefused, refuse_unheld

    happening = DocumentHappening(
        document="Supplier Shortlist",
        person="mara",
        after=timedelta(hours=1),
        action=FieldSet(field="Status", value="x"),
    )
    scenario = SCENARIO.model_copy(update={"happenings": [happening]})
    manifests = {m.key: m for m in Registry.installed().manifests}
    with pytest.raises(RunRefused, match=r"happening 1 \(mara field_set the seeded document 'Supplier Shortlist'\) "):
        refuse_unheld(scenario, manifests)
    commented = happening.model_copy(update={"action": Commented(text="ok")})
    refuse_unheld(SCENARIO.model_copy(update={"happenings": [commented]}), manifests)


async def test_a_change_listing_says_removed_for_a_file_deleted_and_the_token_is_checked(
    api: httpx.AsyncClient,
) -> None:
    start = str(answer(await api.get("/drive/v3/changes/startPageToken", headers=AUTH))["startPageToken"])
    made = await create_doc(api, "Short Lived", "x")
    await api.delete(f"/drive/v3/files/{made['id']}", headers=AUTH)
    changes = answer(await api.get("/drive/v3/changes", params={"pageToken": start}, headers=AUTH))
    missing = await api.get("/drive/v3/changes", headers=AUTH)
    future = await api.get("/drive/v3/changes", params={"pageToken": "999999"}, headers=AUTH)

    listed_changes = changes["changes"]
    assert isinstance(listed_changes, list)
    assert [(c["fileId"], c["removed"]) for c in listed_changes] == [(made["id"], True)]
    assert "file" not in listed_changes[0] and "newStartPageToken" in changes
    assert reason_of(missing, 400) == "required"
    assert reason_of(future, 400) == "invalid"


async def test_a_watch_without_an_address_type_or_unique_id_is_refused(api: httpx.AsyncClient) -> None:
    start = str(answer(await api.get("/drive/v3/changes/startPageToken", headers=AUTH))["startPageToken"])
    watch = "/drive/v3/changes/watch"
    kind = await api.post(
        watch, params={"pageToken": start}, json={"id": "c1", "type": "email", "address": "https://a"}, headers=AUTH
    )
    no_id = await api.post(
        watch, params={"pageToken": start}, json={"type": "web_hook", "address": "https://a"}, headers=AUTH
    )
    first = await api.post(
        watch,
        params={"pageToken": start},
        json={"id": "c1", "type": "web_hook", "address": "https://127.0.0.1:1/h"},
        headers=AUTH,
    )
    twice = await api.post(
        watch,
        params={"pageToken": start},
        json={"id": "c1", "type": "web_hook", "address": "https://127.0.0.1:1/h"},
        headers=AUTH,
    )
    assert reason_of(kind, 400) == "push.channelTypeNotSupported"
    assert reason_of(no_id, 400) == "required"
    assert first.status_code == 200 and answer(first)["kind"] == "api#channel"
    assert reason_of(twice, 400) == "channelIdNotUnique"


async def test_a_shared_drive_member_reads_its_files_and_a_stranger_does_not(tmp_path: Path) -> None:
    spaced = SCENARIO.model_copy(
        update={
            "spaces": [
                SharedSpace(
                    provider="google_workspace", name="Team", members=[Access(person="dov", role=AccessRole.READER)]
                )
            ],
            "documents": [SeededDocument(provider="google_workspace", title="Team Plan", text="hi", space="Team")],
        }
    )
    clock = RunClock(START)
    store = SqliteStore(tmp_path / "w.db", "root", clock)
    build().seed(spaced, store)
    issue(store, "ya29.dov", "dov@example.com")
    issue(store, "ya29.mara", "mara@example.com")
    params = {
        "q": "trashed = false",
        "supportsAllDrives": "true",
        "includeItemsFromAllDrives": "true",
        "fields": "files(name)",
    }
    async with client_for(build(), store, clock) as api:
        dov_sees = answer(await api.get("/drive/v3/files", params=params, headers={"Authorization": "Bearer ya29.dov"}))
        mara_sees = answer(
            await api.get("/drive/v3/files", params=params, headers={"Authorization": "Bearer ya29.mara"})
        )
        drives = answer(await api.get("/drive/v3/drives", headers={"Authorization": "Bearer ya29.mara"}))
    assert dov_sees["files"] == [{"name": "Team Plan"}]
    assert mara_sees["files"] == [] or {"name": "Team Plan"} not in files_of(mara_sees)
    assert drives["drives"] == []


async def test_owned_by_me_answers_whether_the_caller_owns_the_file(
    drive: Drive, api: httpx.AsyncClient, dov: dict[str, str]
) -> None:
    made = await create_doc(api, "Orchard Rota", "rows")
    await api.post(
        f"/drive/v3/files/{made['id']}/permissions",
        json={"type": "user", "role": "reader", "emailAddress": "dov@example.com"},
        headers=AUTH,
    )
    fields = {"fields": "id,driveId,ownedByMe"}
    owner_sees = answer(await api.get(f"/drive/v3/files/{made['id']}", params=fields, headers=AUTH))
    shared_sees = answer(await api.get(f"/drive/v3/files/{made['id']}", params=fields, headers=dov))

    assert owner_sees == {"id": made["id"], "ownedByMe": True}
    assert shared_sees == {"id": made["id"], "ownedByMe": False}


async def test_owned_by_me_is_not_answered_for_a_file_in_a_shared_drive(tmp_path: Path) -> None:
    spaced = SCENARIO.model_copy(
        update={
            "spaces": [
                SharedSpace(
                    provider="google_workspace", name="Team", members=[Access(person="dov", role=AccessRole.READER)]
                )
            ],
            "documents": [SeededDocument(provider="google_workspace", title="Team Plan", text="hi", space="Team")],
        }
    )
    clock = RunClock(START)
    store = SqliteStore(tmp_path / "w.db", "root", clock)
    build().seed(spaced, store)
    issue(store, "ya29.dov", "dov@example.com")
    dov = {"Authorization": "Bearer ya29.dov"}
    params = {
        "q": "name = 'Team Plan'",
        "supportsAllDrives": "true",
        "includeItemsFromAllDrives": "true",
        "corpora": "allDrives",
        "fields": "files(id,driveId,ownedByMe)",
    }
    async with client_for(build(), store, clock) as api:
        (listed_file,) = files_of(answer(await api.get("/drive/v3/files", params=params, headers=dov)))
        got = answer(
            await api.get(
                f"/drive/v3/files/{listed_file['id']}",
                params={"fields": "id,driveId,ownedByMe", "supportsAllDrives": "true"},
                headers=dov,
            )
        )

    assert "ownedByMe" not in listed_file and listed_file["driveId"]
    assert got == {"id": listed_file["id"], "driveId": listed_file["driveId"]}


async def test_a_change_listing_held_to_my_drive_leaves_out_shared_files_and_says_removed_for_one_that_left(
    tmp_path: Path,
) -> None:
    """restrictToMyDrive omits "shared files which have not been added to My Drive" (documented), and a file that
    leaves the caller's My Drive is `removed` from the list held to it while the whole log still lists it (observed
    for a move into a shared drive: tests/data/google_drive_v3/restrict-to-my-drive-move-out-2026-12-11.json)."""
    shared = SCENARIO.model_copy(
        update={
            "documents": [
                SeededDocument(
                    provider="google_workspace",
                    title="Dov Draft",
                    text="his own",
                    owner="dov",
                    shared_with=[Access(person="mara", role=AccessRole.READER)],
                )
            ],
        }
    )
    clock = RunClock(START)
    store = SqliteStore(tmp_path / "w.db", "root", clock)
    build().seed(shared, store)
    issue(store, TOKEN, OWNER)
    issue(store, "ya29.dov", "dov@example.com")
    fields = "changes(fileId,removed,file(name))"
    async with client_for(build(), store, clock) as api:
        work = answer(await api.post("/drive/v3/files", json={"name": "Shared Work", "mimeType": FOLDER}, headers=AUTH))
        answer(
            await api.post(
                f"/drive/v3/files/{work['id']}/permissions",
                json={"type": "user", "role": "writer", "emailAddress": "dov@example.com"},
                headers=AUTH,
            )
        )
        start = str(answer(await api.get("/drive/v3/changes/startPageToken", headers=AUTH))["startPageToken"])
        kept = await create_doc(api, "Stays Home", "mine")
        (draft,) = files_of(answer(await api.get("/drive/v3/files", params={"q": "name = 'Dov Draft'"}, headers=AUTH)))
        answer(await api.patch(f"/drive/v3/files/{draft['id']}", json={"name": "Dov Draft v2"}, headers=DOV))
        passing = answer(
            await api.post(
                "/drive/v3/files",
                json={"name": "Passing Through", "mimeType": FOLDER, "parents": [work["id"]]},
                headers=DOV,
            )
        )
        answer(
            await api.post(
                f"/drive/v3/files/{passing['id']}/permissions",
                json={"type": "user", "role": "reader", "emailAddress": OWNER},
                headers=DOV,
            )
        )
        answer(
            await api.patch(
                f"/drive/v3/files/{passing['id']}",
                json={},
                params={"addParents": state.root_id("dov@example.com"), "removeParents": str(work["id"])},
                headers=DOV,
            )
        )
        held = answer(
            await api.get(
                "/drive/v3/changes",
                params={"pageToken": start, "fields": fields, "restrictToMyDrive": "true"},
                headers=AUTH,
            )
        )
        whole = answer(await api.get("/drive/v3/changes", params={"pageToken": start, "fields": fields}, headers=AUTH))

    assert held["changes"] == [
        {"fileId": kept["id"], "removed": False, "file": {"name": "Stays Home"}},
        {"fileId": passing["id"], "removed": True},
    ]
    assert whole["changes"] == [
        {"fileId": kept["id"], "removed": False, "file": {"name": "Stays Home"}},
        {"fileId": draft["id"], "removed": False, "file": {"name": "Dov Draft v2"}},
        {"fileId": passing["id"], "removed": False, "file": {"name": "Passing Through"}},
    ]


async def test_restrict_to_my_drive_on_a_shared_drives_log_or_a_watch_is_refused_by_name(
    api: httpx.AsyncClient,
) -> None:
    start = str(answer(await api.get("/drive/v3/changes/startPageToken", headers=AUTH))["startPageToken"])
    on_a_drive = await api.get(
        "/drive/v3/changes",
        params={"pageToken": start, "driveId": "0Asomedrive", "restrictToMyDrive": "true", "supportsAllDrives": "true"},
        headers=AUTH,
    )
    watched = await api.post(
        "/drive/v3/changes/watch",
        params={"pageToken": start, "restrictToMyDrive": "true"},
        json={"id": "c-held", "type": "web_hook", "address": "https://hooks.example.com/drive"},
        headers=AUTH,
    )

    assert on_a_drive.status_code == 501 and "restrictToMyDrive" in on_a_drive.text
    assert watched.status_code == 501 and "restrictToMyDrive" in watched.text
