"""The Bot Framework connector, called as a bot calls it: every route, and each refusal in the connector's shape."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
import pytest

from minutehand.adapters.providers.microsoft import wire
from minutehand.adapters.providers.microsoft.state import (
    SERVICE_URL,
    ConversationRecord,
    UserRecord,
    graph_time,
    message_ref,
)
from minutehand.domain.world import Actor, MessageSnapshot, Operation
from tests.providers.microsoft.tenant import CONNECTOR, Intercepted, Tenant, bearer, token


@dataclass
class Bot:
    http: httpx.AsyncClient
    auth: dict[str, str]
    tenant: Tenant

    def chat(self, person: str) -> tuple[UserRecord, ConversationRecord]:
        user = self.tenant.world.person(person)
        assert user is not None
        chat = self.tenant.world.personal_with(user.user.id, self.tenant.directory.tenant_id)
        assert chat is not None
        return user, chat

    @property
    def general(self) -> str:
        return self.tenant.directory.general_channel_id


@pytest.fixture
async def connector(tenant: Tenant, microsoft: Intercepted) -> AsyncIterator[Bot]:
    async with microsoft.http() as http:
        auth = bearer(await token(http, tenant, "https://api.botframework.com/.default"))
        yield Bot(http=http, auth=auth, tenant=tenant)


def error_code(answered: httpx.Response, status: int) -> str:
    assert answered.status_code == status, answered.text
    return str(answered.json()["error"]["code"])


async def test_a_reply_in_a_channel_is_threaded_under_its_root(connector: Bot) -> None:
    root = await connector.http.post(
        f"{CONNECTOR}v3/conversations/{connector.general}/activities",
        json={"type": "message", "text": "Weekly status"},
        headers=connector.auth,
    )
    root_id = root.json()["id"]
    by_suffix = await connector.http.post(
        f"{CONNECTOR}v3/conversations/{connector.general};messageid={root_id}/activities",
        json={"type": "message", "text": "first reply"},
        headers=connector.auth,
    )
    by_route = await connector.http.post(
        f"{CONNECTOR}v3/conversations/{connector.general}/activities/{root_id}",
        json={"type": "message", "text": "second reply"},
        headers=connector.auth,
    )
    for answered in (by_suffix, by_route):
        assert answered.status_code == 201
        found = connector.tenant.world.message(answered.json()["id"])
        assert found is not None and found[1].replyToId == root_id


def _addressed(connector: Bot, activity: str) -> list[str]:
    events = connector.tenant.store.events()
    [created] = [e for e in events if e.entity == message_ref(activity) and e.operation is Operation.CREATE]
    assert isinstance(created.after, MessageSnapshot)
    return sorted(created.after.recipient_emails)


async def test_an_agents_channel_message_is_addressed_only_to_whom_it_mentions_or_answers(connector: Bot) -> None:
    """Everyone is in General. A bot's post there that @-mentions nobody asks nobody; one whose `mention` entity
    names Sofia asks her; its reply under Dania's root post answers Dania alone. The downstream case on Slack, where
    one person's question was answered and every member of the channel answered back, holds the same on Teams."""
    world = connector.tenant.world
    sofia, dania = world.person("sofia"), world.person("dania")
    assert sofia is not None and dania is not None
    general = connector.general
    url = f"{CONNECTOR}v3/conversations/{general}/activities"

    async def post(at: str, body: dict[str, object]) -> str:
        answered = await connector.http.post(at, json={"type": "message", **body}, headers=connector.auth)
        assert answered.status_code == 201, answered.text
        return str(answered.json()["id"])

    plain = await post(url, {"text": "Weekly status is up"})
    assert _addressed(connector, plain) == []
    mention = {"type": "mention", "text": "<at>Sofia</at>", "mentioned": {"id": sofia.mri, "name": "Sofia"}}
    named = await post(url, {"text": "<at>Sofia</at> please review", "entities": [mention]})
    assert _addressed(connector, named) == ["sofia@example.com"]

    root = wire.Activity(
        type=wire.ActivityType.MESSAGE,
        id=world.next_activity_id(connector.tenant.clock),
        timestamp=graph_time(connector.tenant.clock.now()),
        serviceUrl=SERVICE_URL,
        sender=wire.ChannelAccount(id=dania.mri, name=dania.user.displayName, aadObjectId=dania.user.id),
        conversation=wire.ConversationAccount(id=general, conversationType=wire.ConversationType.CHANNEL),
        recipient=wire.ChannelAccount(id=general),
        text="What do you need from me?",
    )
    world.write(message_ref(root.id), root, operation=Operation.CREATE, actor=Actor.PERSON, parent=general)
    answer = await post(f"{url}/{root.id}", {"text": "The sign-off, by Friday"})
    assert _addressed(connector, answer) == ["dania@example.com"]
    # Mutation: `agent_snapshot` addressing every member (`snapshot`, as before) fails the first assertion; dropping
    # the root author from `addressed` leaves the thread answer addressed to nobody.


async def test_update_and_delete_change_only_the_bots_own_activity(connector: Bot) -> None:
    _, chat = connector.chat("sofia")
    url = f"{CONNECTOR}v3/conversations/{chat.id}/activities"
    sent = (await connector.http.post(url, json={"type": "message", "text": "draft"}, headers=connector.auth)).json()
    updated = await connector.http.put(
        f"{url}/{sent['id']}", json={"type": "message", "id": sent["id"], "text": "final"}, headers=connector.auth
    )
    assert updated.status_code == 200
    found = connector.tenant.world.message(sent["id"])
    assert found is not None and found[1].text == "final"
    deleted = await connector.http.delete(f"{url}/{sent['id']}", headers=connector.auth)
    assert deleted.status_code == 200
    assert connector.tenant.world.message(sent["id"]) is None
    last = connector.tenant.store.events()[-1]
    assert (last.actor, last.operation) == (Actor.AGENT, Operation.DELETE)
    said = [e for e in connector.tenant.store.events() if e.entity == last.entity and e.operation is not Operation.READ]
    assert [(e.operation, e.after.text if isinstance(e.after, MessageSnapshot) else None) for e in said] == [
        (Operation.CREATE, "draft"),
        (Operation.UPDATE, "final"),
        (Operation.DELETE, "final"),
    ], "every change to a message carries what it said, a delete what it said when it went"
    assert isinstance(last.after, MessageSnapshot) and last.after.recipient_emails == ["sofia@example.com"]


async def test_an_update_with_text_and_a_card_together_is_refused_by_name(connector: Bot) -> None:
    _, chat = connector.chat("sofia")
    url = f"{CONNECTOR}v3/conversations/{chat.id}/activities"
    sent = (await connector.http.post(url, json={"type": "message", "text": "x"}, headers=connector.auth)).json()
    both = {
        "type": "message",
        "text": "x",
        "attachments": [
            {"contentType": "application/vnd.microsoft.card.adaptive", "content": {"type": "AdaptiveCard"}}
        ],
    }
    assert (
        error_code(await connector.http.put(f"{url}/{sent['id']}", json=both, headers=connector.auth), 501)
        == "not_implemented"
    )


async def test_a_proactive_conversation_answers_the_persons_chat(connector: Bot) -> None:
    user, chat = connector.chat("dania")
    created = await connector.http.post(
        f"{CONNECTOR}v3/conversations",
        json={
            "bot": {"id": connector.tenant.directory.bot_app_id},
            "members": [{"id": user.mri}],
            "channelData": {"tenant": {"id": connector.tenant.directory.tenant_id}},
            "isGroup": False,
        },
        headers=connector.auth,
    )
    assert created.status_code == 201 and created.json()["id"] == chat.id


async def test_a_proactive_conversation_with_a_person_who_never_installed_the_bot_is_refused(connector: Bot) -> None:
    user, chat = connector.chat("dania")
    world = connector.tenant.world
    world.write_conversation(
        chat.model_copy(update={"bot_installed": False}), operation=Operation.UPDATE, actor=Actor.SCENARIO
    )
    refused = await connector.http.post(
        f"{CONNECTOR}v3/conversations",
        json={"members": [{"id": user.mri}], "channelData": {"tenant": {"id": connector.tenant.directory.tenant_id}}},
        headers=connector.auth,
    )
    assert error_code(refused, 403) == "ForbiddenOperationException"
    sending = await connector.http.post(
        f"{CONNECTOR}v3/conversations/{chat.id}/activities",
        json={"type": "message", "text": "hi"},
        headers=connector.auth,
    )
    assert error_code(sending, 403) == "BotNotInConversationRoster"


async def test_paged_members_below_the_minimum_page_size_answer_fifty_and_this_roster_whole(connector: Bot) -> None:
    """Teams' documented minimum page size is 50, so a smaller pageSize still answers up to 50 members: this
    three-person roster comes back whole, with no continuation token
    (https://learn.microsoft.com/en-us/microsoftteams/platform/bots/how-to/get-teams-context)."""
    page = (
        await connector.http.get(
            f"{CONNECTOR}v3/conversations/{connector.general}/pagedmembers",
            params={"pageSize": "1"},
            headers=connector.auth,
        )
    ).json()
    seen = [m["email"] for m in page["members"]]
    assert "continuationToken" not in page or page["continuationToken"] is None
    assert sorted(seen) == ["dania@example.com", "owen@example.com", "sofia@example.com"]
    user, _ = connector.chat("sofia")
    one = await connector.http.get(
        f"{CONNECTOR}v3/conversations/{connector.general}/members/{user.mri}", headers=connector.auth
    )
    assert one.json()["aadObjectId"] == user.user.id


async def test_a_team_and_its_channels_are_answered_even_with_a_doubled_slash(connector: Bot) -> None:
    team = await connector.http.get(f"{CONNECTOR}/v3/teams/{connector.general}", headers=connector.auth)
    assert team.status_code == 200 and team.json()["aadGroupId"] == connector.tenant.directory.team_id
    channels = await connector.http.get(
        f"{CONNECTOR}/v3/teams/{connector.general}/conversations", headers=connector.auth
    )
    assert [c["id"] for c in channels.json()["conversations"]] == [connector.general]


async def test_any_token_or_none_is_the_worlds_bot_sending(tenant: Tenant, microsoft: Intercepted) -> None:
    """Minutehand does not enforce credentials: no token, a Graph token and a forged one each send as the bot."""
    url = f"{CONNECTOR}v3/conversations/{tenant.directory.general_channel_id}/activities"
    async with microsoft.http() as http:
        graph = await token(http, tenant, "https://graph.microsoft.com/.default")
        answers = [
            await http.post(url, json={"type": "message", "text": "none"}),
            await http.post(url, json={"type": "message", "text": "graph"}, headers=bearer(graph)),
            await http.post(url, json={"type": "message", "text": "forged"}, headers=bearer(graph[:-4] + "AAAA")),
            await http.post(url, json={"type": "message", "text": "junk"}, headers=bearer("not-a-jwt")),
        ]
    assert [a.status_code for a in answers] == [201, 201, 201, 201]
    sent = tenant.world.messages(tenant.directory.general_channel_id)
    assert [m.text for m in sent] == ["none", "graph", "forged", "junk"]
    assert {m.sender.id for m in sent} == {f"28:{tenant.directory.bot_app_id}"}


async def test_an_unknown_conversation_and_an_oversized_activity_are_refused(connector: Bot) -> None:
    missing = await connector.http.post(
        f"{CONNECTOR}v3/conversations/a:nobody/activities",
        json={"type": "message", "text": "x"},
        headers=connector.auth,
    )
    assert error_code(missing, 404) == "ConversationNotFound"
    huge = await connector.http.post(
        f"{CONNECTOR}v3/conversations/{connector.general}/activities",
        json={"type": "message", "text": "x" * 60_000},
        headers=connector.auth,
    )
    assert error_code(huge, 413) == "MessageSizeTooBig"


async def test_connector_operations_not_served_are_refused_by_name(connector: Bot) -> None:
    """The connector's other operations (Get Conversations, Send Conversation History, Upload Attachment, an
    activity's members) are refused by name, 501, never a bare 404 or 405."""
    base = f"{CONNECTOR}v3/conversations"
    general = connector.general
    for method, url in (
        ("GET", base),
        ("POST", f"{base}/{general}/activities/history"),
        ("POST", f"{base}/{general}/attachments"),
        ("GET", f"{base}/{general}/activities/1/members"),
    ):
        answered = await connector.http.request(method, url, json={}, headers=connector.auth)
        assert error_code(answered, 501) == "not_implemented"
        assert f"{method} /teams/v3/conversations" in answered.json()["error"]["message"]


async def test_a_member_the_conversation_does_not_hold_is_refused_by_name(connector: Bot) -> None:
    """Teams' status-code table has no code for a member that is not there, so the call is refused by name."""
    answered = await connector.http.get(
        f"{CONNECTOR}v3/conversations/{connector.general}/members/29:nobody", headers=connector.auth
    )
    assert error_code(answered, 501) == "not_implemented"


async def test_a_payload_the_connector_cannot_use_is_bad_argument_as_teams_spells_it(connector: Bot) -> None:
    """Teams' status-code table spells the 400 code `Bad Argument`, with its space."""
    answered = await connector.http.post(
        f"{CONNECTOR}v3/conversations/{connector.general}/activities", json={"type": "message"}, headers=connector.auth
    )
    assert error_code(answered, 400) == "Bad Argument"
