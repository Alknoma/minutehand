"""The Web API over the store: what the agent writes reads back, on the run's clock, recorded for the checks."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from minutehand.adapters.providers.slack import seed, state
from minutehand.adapters.providers.slack.provider import build
from minutehand.adapters.providers.slack.state import BOT_USER_ID
from minutehand.domain.errors import NotServed
from minutehand.domain.scenario import SignIn
from minutehand.domain.transitions import conversations
from minutehand.domain.world import Actor, EntityKind, MessageSnapshot, Operation
from minutehand.ports.provider import Provider, PushesEvents, PushesSubscribed
from tests.providers.slack.slack_workspace import (
    GENERAL,
    START,
    TOKEN,
    Workspace,
    body,
    client_for,
    form,
    messages_of,
    seeded_with,
    text_of,
)


def test_the_provider_is_a_provider_that_pushes_events() -> None:
    provider = build()
    as_provider: Provider = provider
    as_pusher: PushesEvents = provider
    as_subscribed: PushesSubscribed = provider
    assert as_provider.manifest.key == "slack" and as_pusher is provider and as_subscribed is provider


async def test_a_posted_message_reads_back_in_history(client: httpx.AsyncClient) -> None:
    posted = await body(client, "chat.postMessage", channel=GENERAL, text="checklist is up")
    assert posted["ok"] is True
    await form(client, "chat.postMessage", channel=GENERAL, text="sent as a form")

    history = await form(client, "conversations.history", channel=GENERAL)

    assert text_of(history) == ["sent as a form", "checklist is up"]
    assert messages_of(history)[1]["ts"] == posted["ts"]


async def test_query_string_arguments_are_read_on_a_get(client: httpx.AsyncClient) -> None:
    await body(client, "chat.postMessage", channel=GENERAL, text="by query")
    response = await client.get(f"/api/conversations.history?channel={GENERAL}&token={TOKEN}")
    assert text_of(response.json()) == ["by query"]


async def test_ts_is_the_clock_and_unique_inside_one_instant(workspace: Workspace, client: httpx.AsyncClient) -> None:
    first = await body(client, "chat.postMessage", channel=GENERAL, text="one")
    second = await body(client, "chat.postMessage", channel=GENERAL, text="two")
    workspace.clock.jump(START + timedelta(days=3))
    third = await body(client, "chat.postMessage", channel=GENERAL, text="three")

    stamps = [str(m["ts"]) for m in (first, second, third)]
    assert [int(s.split(".")[0]) for s in stamps] == [int(START.timestamp())] * 2 + [
        int((START + timedelta(days=3)).timestamp())
    ]
    assert len(set(stamps)) == 3
    assert [float(s) for s in stamps] == sorted(float(s) for s in stamps)


async def test_a_dm_records_the_recipient_email_on_its_snapshot(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    opened = await form(client, "conversations.open", users=state.user_id("tomas"))
    channel = opened["channel"]
    assert isinstance(channel, dict)
    posted = await body(client, "chat.postMessage", channel=channel["id"], text="can you sign off today?")

    event = workspace.store.events()[-1]
    stored = workspace.store.get(event.entity)

    assert event.actor is Actor.AGENT and event.operation is Operation.CREATE
    assert event.entity.kind is EntityKind.MESSAGE and event.entity.external_id == posted["ts"]
    assert event.after == MessageSnapshot(
        text="can you sign off today?", channel=workspace.dm("tomas"), recipient_emails=["tomas@example.com"]
    )
    assert stored is not None and stored.parent == workspace.dm("tomas")


def _addressed(workspace: Workspace) -> list[str]:
    after = workspace.store.events()[-1].after
    assert isinstance(after, MessageSnapshot)
    return sorted(after.recipient_emails)


async def test_a_channel_message_is_addressed_only_to_the_members_it_names(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    """A member who can read a channel is spoken to only when the message names them: nobody, one `<@U…>`, or
    everyone for `<!here>`; a rich text block's `user` element names its member as `<@U…>` in text does."""
    await body(client, "chat.postMessage", channel=GENERAL, text="checklist is up")
    assert _addressed(workspace) == []
    await body(client, "chat.postMessage", channel=GENERAL, text=f"<@{state.user_id('tomas')}> can you sign?")
    assert _addressed(workspace) == ["tomas@example.com"]
    await body(client, "chat.postMessage", channel=GENERAL, text="<!here> all hands at noon")
    assert _addressed(workspace) == ["iris@example.com", "noor@example.com", "tomas@example.com"]
    named = [{"type": "user", "user_id": state.user_id("noor")}, {"type": "text", "text": " can you sign?"}]
    blocks = [{"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": named}]}]
    await body(client, "chat.postMessage", channel=GENERAL, text="can you sign?", blocks=blocks)
    assert _addressed(workspace) == ["noor@example.com"]
    # Mutation: `_snapshot_in` addressing `human_emails` (every member, as before) fails the first assertion.


async def test_the_agents_thread_answer_to_one_person_is_addressed_to_them_alone(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    """The downstream case: Iris asked the agent in a channel of three, the agent answered in her thread, and the
    record had the answer addressed to all three, so Tomas and Noor each answered a question that was Iris's. The
    answer speaks to the thread's root author; members who can merely read the channel owe it nothing."""
    iris = state.user_id("iris")
    root = seed.write_post(
        workspace.slack,
        GENERAL,
        iris,
        f"<@{BOT_USER_ID}> what do you need from me?",
        None,
        [],
        at=int(START.timestamp()),
        actor=Actor.PERSON,
    )
    await body(client, "chat.postMessage", channel=GENERAL, text="the sign-off, by Friday", thread_ts=root)

    assert _addressed(workspace) == ["iris@example.com"]
    events = workspace.store.events()
    owed = {p: conversations(f"{p}@example.com", "slack", events) for p in ("iris", "tomas", "noor")}
    assert [w.shown for w in owed["iris"]] == ["the sign-off, by Friday"]
    assert owed["tomas"] == [] and owed["noor"] == [], "nobody else is asked, so nobody else answers"
    # Mutation: `_snapshot_in` addressing `human_emails` puts Tomas and Noor in `owed`; dropping the root author from
    # `addressed_emails` leaves Iris owing nothing.


async def test_a_blocks_only_message_is_recorded_with_the_text_its_reader_sees(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": "sign-off needed"}}]
    await body(client, "chat.postMessage", channel=GENERAL, blocks=blocks)
    after = workspace.store.events()[-1].after
    assert isinstance(after, MessageSnapshot) and after.text == "sign-off needed"


async def test_a_message_with_text_and_blocks_is_recorded_with_its_blocks_not_its_notification_text(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    blocks = [
        {"type": "section", "text": {"type": "mrkdwn", "text": "Here is the comparison."}},
        {
            "type": "table",
            "rows": [
                [{"type": "raw_text", "text": "Work"}, {"type": "raw_text", "text": "Owner"}],
                [{"type": "raw_text", "text": "Venue booking"}, {"type": "raw_text", "text": "Sofia, 2 days"}],
            ],
        },
    ]
    await body(client, "chat.postMessage", channel=GENERAL, text="Here is the comparison.", blocks=blocks)
    after = workspace.store.events()[-1].after
    assert isinstance(after, MessageSnapshot)
    assert after.text == "Here is the comparison.\nWork | Owner\nVenue booking | Sofia, 2 days"


async def test_an_update_with_text_and_blocks_is_recorded_with_its_blocks(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    posted = await body(client, "chat.postMessage", channel=GENERAL, text="draft")
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": "the full update, with every figure"}}]
    await body(client, "chat.update", channel=GENERAL, ts=posted["ts"], text="update", blocks=blocks)
    after = workspace.store.events()[-1].after
    assert isinstance(after, MessageSnapshot) and after.text == "the full update, with every figure"


async def test_reads_are_recorded_as_reads_and_listings_as_searches(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    before = workspace.store.head()
    await form(client, "conversations.history", channel=GENERAL)
    await form(client, "users.info", user=state.user_id("iris"))
    await form(client, "users.list")
    await form(client, "users.lookupByEmail", email="noor@example.com")

    events = workspace.store.events(since=before)
    assert [(e.actor, e.operation, e.entity.external_id) for e in events] == [
        (Actor.AGENT, Operation.READ, GENERAL),
        (Actor.AGENT, Operation.READ, state.user_id("iris")),
        (Actor.AGENT, Operation.SEARCH, state.TEAM_ID),
        (Actor.AGENT, Operation.SEARCH, state.TEAM_ID),
    ]


async def test_an_edit_and_a_delete_are_agent_writes(workspace: Workspace, client: httpx.AsyncClient) -> None:
    posted = await body(client, "chat.postMessage", channel=GENERAL, text="draft")
    updated = await body(client, "chat.update", channel=GENERAL, ts=posted["ts"], text="final")
    assert updated["text"] == "final"
    assert text_of(await form(client, "conversations.history", channel=GENERAL)) == ["final"]
    edit = workspace.store.events()[-2]
    assert edit.operation is Operation.UPDATE and isinstance(edit.after, MessageSnapshot) and edit.after.text == "final"

    deleted = await form(client, "chat.delete", channel=GENERAL, ts=str(posted["ts"]))
    assert deleted["ok"] is True
    assert text_of(await form(client, "conversations.history", channel=GENERAL)) == []
    assert workspace.store.events()[-2].operation is Operation.DELETE


async def test_a_reaction_lands_on_the_message(client: httpx.AsyncClient) -> None:
    posted = await body(client, "chat.postMessage", channel=GENERAL, text="react to me")
    assert (await form(client, "reactions.add", channel=GENERAL, timestamp=str(posted["ts"]), name="eyes"))["ok"]
    again = await form(client, "reactions.add", channel=GENERAL, timestamp=str(posted["ts"]), name="eyes")
    assert again == {"ok": False, "error": "already_reacted"}
    assert messages_of(await form(client, "conversations.history", channel=GENERAL))[0]["reactions"] == [
        {"name": "eyes", "users": [BOT_USER_ID], "count": 1}
    ]


async def test_auth_test_names_the_app_and_its_workspace(client: httpx.AsyncClient) -> None:
    answer = await form(client, "auth.test")
    assert answer["ok"] is True
    assert (answer["user_id"], answer["team_id"], answer["bot_id"]) == (BOT_USER_ID, state.TEAM_ID, state.BOT_ID)


async def test_a_token_in_the_form_body_is_accepted(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/auth.test", data={"token": "xoxp-a-user-token"})
    assert response.json()["ok"] is True


async def test_a_method_the_fake_does_not_serve_is_refused_as_not_served_by_name(client: httpx.AsyncClient) -> None:
    """Slack has `bookmarks.add`; the fake leaves it out and says so, which the proxy answers 501 naming it, or hands
    to the run's own declaration for slack.com (`tests/capture/test_store.py`)."""
    with pytest.raises(NotServed, match=r"bookmarks\.add, a Slack Web API method this fake does not serve"):
        await form(client, "bookmarks.add")


async def test_lookup_by_email_finds_the_seeded_person(client: httpx.AsyncClient) -> None:
    answer = await form(client, "users.lookupByEmail", email="tomas@example.com")
    user = answer["user"]
    assert isinstance(user, dict) and user["id"] == state.user_id("tomas") and user["tz"] == "Europe/Lisbon"
    assert await form(client, "users.lookupByEmail", email="nobody@example.com") == {
        "ok": False,
        "error": "users_not_found",
    }


async def test_a_dm_a_person_opens_with_their_user_token_names_the_other_person_as_its_user(tmp_path: Path) -> None:
    """DOCUMENTED: a user token may call conversations.open, which adds the caller itself ("Don't include the ID of the
    user you're calling conversations.open on behalf of - we do that for you"), and an IM's `user` is "The other
    user's ID (DM-specific)". https://docs.slack.dev/reference/methods/conversations.open,
    https://docs.slack.dev/reference/objects/conversation-object"""
    world = seeded_with(tmp_path, sign_ins=[SignIn(provider="slack", credential="xoxp-noor", person="noor")])
    try:
        async with client_for(world.provider, world.store, world.clock) as c:
            opened = await form(
                c, "conversations.open", token="xoxp-noor", users=state.user_id("tomas"), return_im="true"
            )
        assert opened["ok"] is True
        assert opened["channel"]["user"] == state.user_id("tomas")  # type: ignore[index]
    finally:
        world.store.close()


async def test_a_dm_reads_with_the_other_member_as_its_user_whoever_opened_it(tmp_path: Path) -> None:
    """DOCUMENTED: an IM's `user` is "The other user's ID (DM-specific)": the DM Noor opens with Tomas names Tomas to
    Noor and Noor to Tomas, and the app's DM with Tomas names the app's bot to Tomas.
    https://docs.slack.dev/reference/objects/conversation-object"""
    world = seeded_with(
        tmp_path,
        sign_ins=[
            SignIn(provider="slack", credential="xoxp-noor", person="noor"),
            SignIn(provider="slack", credential="xoxp-tomas", person="tomas"),
        ],
    )
    noor, tomas = state.user_id("noor"), state.user_id("tomas")
    try:
        async with client_for(world.provider, world.store, world.clock) as c:
            opened = await form(c, "conversations.open", token="xoxp-noor", users=tomas, return_im="true")
            dm = opened["channel"]["id"]  # type: ignore[index]
            info = await form(c, "conversations.info", token="xoxp-tomas", channel=dm)
            reopened = await form(c, "conversations.open", token="xoxp-tomas", channel=dm, return_im="true")
            listed = await form(c, "conversations.list", token="xoxp-tomas", types="im")
            with_app = await form(
                c, "conversations.info", token="xoxp-tomas", channel=state.conversation_id([BOT_USER_ID, tomas])
            )

        assert info["channel"]["user"] == noor  # type: ignore[index]
        assert reopened["channel"]["user"] == noor  # type: ignore[index]
        by_id = {ch["id"]: ch["user"] for ch in listed["channels"]}  # type: ignore[union-attr,index]
        assert by_id[dm] == noor
        assert with_app["channel"]["user"] == BOT_USER_ID  # type: ignore[index]
    finally:
        world.store.close()
