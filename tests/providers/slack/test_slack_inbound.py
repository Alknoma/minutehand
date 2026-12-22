"""A person's reply enters the workspace and reaches the agent as a signed Events API request."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from slack_sdk.signature import SignatureVerifier

from minutehand.adapters.providers.slack import state
from minutehand.adapters.providers.slack.inbound import DeliveryRefused
from minutehand.adapters.providers.slack.manifest import MANIFEST
from minutehand.adapters.providers.slack.state import BOT_USER_ID
from minutehand.application.refusals import AgentFailed, RunRefused, refuse_unsubscribed
from minutehand.domain.people import InboundTarget, PersonMessage, PersonReply
from minutehand.domain.scenario import PersonPosts
from minutehand.domain.world import Actor, EntityKind, EntityRef, MessageSnapshot, Operation, PushSnapshot
from tests.providers.slack.intercepted import SimulatedTime
from tests.providers.slack.slack_workspace import GENERAL, SCENARIO, START, Workspace, body, form, messages_of, text_of

SECRET = "a-secret-made-for-the-run"


@dataclass
class Received:
    body: bytes
    headers: dict[str, str]


@dataclass
class Agent:
    """A real HTTP endpoint standing where the agent's Slack events URL would."""

    url: str
    received: list[Received] = field(default_factory=list)
    status: int = 200


@pytest.fixture
def agent() -> Iterator[Agent]:
    handle = Agent(url="")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers["Content-Length"])
            handle.received.append(Received(self.rfile.read(length), {k: v for k, v in self.headers.items()}))
            self.send_response(handle.status)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    handle.url = f"http://127.0.0.1:{server.server_address[1]}/slack/events"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    yield handle
    server.shutdown()
    server.server_close()


def _target(url: str, subscribes: list[str] | None = None) -> InboundTarget:
    """The agent's Slack target, its app subscribed to every event this fake sends unless `subscribes` says less."""
    return InboundTarget(
        provider="slack", url=url, subscribes=MANIFEST.event_subscriptions if subscribes is None else subscribes
    )


def _message(ts: object) -> EntityRef:
    return EntityRef(provider="slack", kind=EntityKind.MESSAGE, external_id=str(ts))


async def _asked(client: httpx.AsyncClient, workspace: Workspace, person: str) -> dict[str, object]:
    return await body(client, "chat.postMessage", channel=workspace.dm(person), text="are you in for Thursday?")


async def test_a_reply_arrives_signed_the_way_slack_signs(
    workspace: Workspace, client: httpx.AsyncClient, agent: Agent
) -> None:
    asked = await _asked(client, workspace, "tomas")
    workspace.clock.jump(START + timedelta(hours=7))
    reply = PersonReply(
        person="tomas", in_reply_to=_message(asked["ts"]), text="yes, count me in", at=START + timedelta(hours=7)
    )

    await workspace.provider.deliver(reply, _target(agent.url), workspace.store, workspace.clock, secret=SECRET)

    [got] = agent.received
    verifier = SignatureVerifier(SECRET, clock=SimulatedTime(workspace.clock))
    assert verifier.is_valid_request(got.body, got.headers)
    assert not SignatureVerifier("another-secret", clock=SimulatedTime(workspace.clock)).is_valid_request(
        got.body, got.headers
    )
    assert not SignatureVerifier(SECRET).is_valid_request(got.body, got.headers), (
        "the request timestamp is the simulated send time, which the agent's sandbox clock reads, not this machine's"
    )
    callback = json.loads(got.body)
    assert callback["type"] == "event_callback" and callback["team_id"] == state.TEAM_ID
    assert callback["event_time"] == int((START + timedelta(hours=7)).timestamp())
    event = callback["event"]
    assert (event["type"], event["channel"], event["user"], event["text"], event["channel_type"]) == (
        "message",
        workspace.dm("tomas"),
        state.user_id("tomas"),
        "yes, count me in",
        "im",
    )
    assert "thread_ts" not in event


async def test_the_reply_is_in_the_world_as_the_person(
    workspace: Workspace, client: httpx.AsyncClient, agent: Agent
) -> None:
    asked = await _asked(client, workspace, "iris")
    reply = PersonReply(person="iris", in_reply_to=_message(asked["ts"]), text="I am", at=START)
    await workspace.provider.deliver(reply, _target(agent.url), workspace.store, workspace.clock, secret=SECRET)

    *_, written, pushed = workspace.store.events()
    assert (written.actor, written.operation, written.entity.kind) == (
        Actor.PERSON,
        Operation.CREATE,
        EntityKind.MESSAGE,
    )
    assert isinstance(pushed.after, PushSnapshot) and pushed.actor is Actor.SCENARIO, "every send is recorded"
    assert (pushed.after.attempt, pushed.after.status, pushed.after.url) == (0, 200, agent.url)
    assert written.after == MessageSnapshot(text="I am", channel=workspace.dm("iris"), recipient_emails=[])
    history = await form(client, "conversations.history", channel=workspace.dm("iris"))
    assert text_of(history) == ["I am", "are you in for Thursday?"]
    assert messages_of(history)[0]["user"] == state.user_id("iris") and "bot_id" not in messages_of(history)[0]
    assert json.loads(agent.received[0].body)["event"]["ts"] == messages_of(history)[0]["ts"]


async def test_a_reply_to_a_channel_message_goes_in_its_thread(
    workspace: Workspace, client: httpx.AsyncClient, agent: Agent
) -> None:
    asked = await body(client, "chat.postMessage", channel=GENERAL, text="who owns the rollback plan?")
    reply = PersonReply(person="noor", in_reply_to=_message(asked["ts"]), text="I do", at=START)
    await workspace.provider.deliver(reply, _target(agent.url), workspace.store, workspace.clock, secret=SECRET)

    event = json.loads(agent.received[0].body)["event"]
    assert (event["thread_ts"], event["channel_type"]) == (asked["ts"], "channel")
    thread = await form(client, "conversations.replies", channel=GENERAL, ts=str(asked["ts"]))
    assert text_of(thread) == ["who owns the rollback plan?", f"<@{BOT_USER_ID}> I do"]


async def test_an_agent_that_answers_an_error_is_raised_not_swallowed(
    workspace: Workspace, client: httpx.AsyncClient, agent: Agent
) -> None:
    agent.status = 500
    asked = await _asked(client, workspace, "tomas")
    reply = PersonReply(person="tomas", in_reply_to=_message(asked["ts"]), text="yes", at=START)
    with pytest.raises(DeliveryRefused) as refused:
        await workspace.provider.deliver(reply, _target(agent.url), workspace.store, workspace.clock, secret=SECRET)
    assert refused.value.status == 500


async def test_an_agent_that_cannot_be_reached_is_refused_as_a_failed_agent(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    asked = await _asked(client, workspace, "tomas")
    reply = PersonReply(person="tomas", in_reply_to=_message(asked["ts"]), text="yes", at=START)
    with pytest.raises(AgentFailed, match="could not be reached"):
        await workspace.provider.deliver(
            reply,
            _target("http://127.0.0.1:9/events"),
            workspace.store,
            workspace.clock,
            secret=SECRET,
        )


async def test_a_person_dms_the_bot_unprompted_as_a_signed_im_event(workspace: Workspace, agent: Agent) -> None:
    await workspace.provider.say(
        PersonMessage(person="iris", text="Please chase the pricing.", at=START),
        _target(agent.url),
        workspace.store,
        workspace.clock,
        secret=SECRET,
    )

    *_, written, _pushed = workspace.store.events()
    assert (written.actor, written.operation) == (Actor.PERSON, Operation.CREATE)
    assert written.after == MessageSnapshot(
        text="Please chase the pricing.", channel=workspace.dm("iris"), recipient_emails=[]
    )
    [got] = agent.received
    assert SignatureVerifier(SECRET, clock=SimulatedTime(workspace.clock)).is_valid_request(got.body, got.headers)
    event = json.loads(got.body)["event"]
    assert (event["channel"], event["user"], event["channel_type"]) == (
        workspace.dm("iris"),
        state.user_id("iris"),
        "im",
    )
    assert "thread_ts" not in event


async def test_a_message_from_someone_outside_the_workspace_is_refused(workspace: Workspace, agent: Agent) -> None:
    with pytest.raises(LookupError, match="not a member"):
        await workspace.provider.say(
            PersonMessage(person="stranger", text="hi", at=START),
            _target(agent.url),
            workspace.store,
            workspace.clock,
            secret=SECRET,
        )
    assert agent.received == []


async def test_events_are_signed_with_the_secret_the_provider_is_given_and_no_other(
    workspace: Workspace, client: httpx.AsyncClient, agent: Agent
) -> None:
    asked = await _asked(client, workspace, "tomas")
    reply = PersonReply(person="tomas", in_reply_to=_message(asked["ts"]), text="yes", at=START)
    await workspace.provider.deliver(
        reply,
        _target(agent.url),
        workspace.store,
        workspace.clock,
        secret="the-agents-own-secret",
    )
    got = agent.received[0]
    at = SimulatedTime(workspace.clock)
    assert SignatureVerifier("the-agents-own-secret", clock=at).is_valid_request(got.body, got.headers)
    assert not SignatureVerifier(SECRET, clock=at).is_valid_request(got.body, got.headers)


async def test_a_reply_to_a_message_that_does_not_exist_is_refused(workspace: Workspace, agent: Agent) -> None:
    reply = PersonReply(person="tomas", in_reply_to=_message("1.000001"), text="yes", at=START)
    with pytest.raises(LookupError):
        await workspace.provider.deliver(reply, _target(agent.url), workspace.store, workspace.clock, secret=SECRET)


async def test_an_answer_to_an_ephemeral_message_is_posted_where_it_was_shown_not_in_a_thread(
    workspace: Workspace, client: httpx.AsyncClient, agent: Agent
) -> None:
    shown = await form(client, "chat.postEphemeral", channel=GENERAL, user=state.user_id("iris"), text="Ready?")
    reply = PersonReply(person="iris", in_reply_to=_message(shown["message_ts"]), text="Ready.", at=START)
    await workspace.provider.deliver(reply, _target(agent.url), workspace.store, workspace.clock, secret=SECRET)

    event = json.loads(agent.received[0].body)["event"]
    assert (event["channel"], event["text"]) == (GENERAL, f"<@{BOT_USER_ID}> Ready.")
    assert "thread_ts" not in event


# -- what an app that subscribes to mentions and DMs alone is sent -----------------------------------------------------

MENTIONS_AND_DMS = ["app_mention", "message.im"]
"""The bot events of an app that acts on what mentions it and on its DMs, as most do: no `message.channels`."""


async def test_a_reply_in_a_channel_thread_names_the_agent_and_reaches_an_app_that_hears_only_mentions(
    workspace: Workspace, client: httpx.AsyncClient, agent: Agent
) -> None:
    """The downstream case: Iris asked the agent in a channel, it answered in the thread, and her answer there, sent
    as a plain `message`, never reached an app that acts only on mentions and DMs."""
    asked = await body(client, "chat.postMessage", channel=GENERAL, text="who owns the rollback plan?")
    reply = PersonReply(person="iris", in_reply_to=_message(asked["ts"]), text="Tomas does", at=START)
    await workspace.provider.deliver(
        reply, _target(agent.url, MENTIONS_AND_DMS), workspace.store, workspace.clock, secret=SECRET
    )

    [got] = agent.received
    event = json.loads(got.body)["event"]
    assert (event["type"], event["text"], event["thread_ts"], event["user"]) == (
        "app_mention",
        f"<@{BOT_USER_ID}> Tomas does",
        asked["ts"],
        state.user_id("iris"),
    ), "the answer names the agent, and the app is sent the mention alone: it never subscribed to message.channels"
    thread = await form(client, "conversations.replies", channel=GENERAL, ts=str(asked["ts"]))
    assert text_of(thread)[-1] == f"<@{BOT_USER_ID}> Tomas does"
    # Mutation: `deliver` posting `reply.text` with `mentions=False` (as before) sends nothing to this app; with the
    # subscription check removed from `push_event`, the plain `message` is sent as well and `[got]` fails.


async def test_a_reply_in_a_dm_is_a_plain_message_under_message_im_and_never_names_the_agent(
    workspace: Workspace, client: httpx.AsyncClient, agent: Agent
) -> None:
    asked = await _asked(client, workspace, "tomas")
    reply = PersonReply(person="tomas", in_reply_to=_message(asked["ts"]), text="yes", at=START)
    await workspace.provider.deliver(
        reply, _target(agent.url, MENTIONS_AND_DMS), workspace.store, workspace.clock, secret=SECRET
    )

    [got] = agent.received
    event = json.loads(got.body)["event"]
    assert (event["type"], event["text"], event["channel_type"]) == ("message", "yes", "im")


async def test_a_channel_post_is_not_sent_to_an_app_that_did_not_subscribe_to_channel_messages(
    workspace: Workspace, agent: Agent
) -> None:
    """Slack sends an app only the event types it subscribes to: a post in a channel the bot is in, mentioning
    nobody, is a `message.channels` event, which this app never asked for, so nothing is sent and nothing recorded."""
    await workspace.provider.happen(
        PersonPosts(provider="slack", person="iris", channel=state.GENERAL, text="lunch is here"),
        _target(agent.url, MENTIONS_AND_DMS),
        workspace.store,
        workspace.clock,
        secret=SECRET,
    )
    assert agent.received == []
    assert not [e for e in workspace.store.events() if isinstance(e.after, PushSnapshot)]
    assert not workspace.provider.hears(
        PersonPosts(provider="slack", person="iris", channel=state.GENERAL, text="lunch is here"),
        _target(agent.url, MENTIONS_AND_DMS),
        workspace.store,
    ), "nothing is sent, so the run counts no wake for it"

    await workspace.provider.happen(
        PersonPosts(provider="slack", person="iris", channel=state.GENERAL, text="lunch is here"),
        _target(agent.url, [*MENTIONS_AND_DMS, "message.channels"]),
        workspace.store,
        workspace.clock,
        secret=SECRET,
    )
    [got] = agent.received
    assert json.loads(got.body)["event"]["type"] == "message", "subscribed, the same post is sent"
    # Mutation: `push_event` without its `subscribed` check sends the first post too, and `agent.received` is not
    # empty; `happening_heard` answering True whatever the subscriptions fails the `hears` assertion.


async def test_an_answer_the_app_is_not_subscribed_to_hear_is_no_wake(
    workspace: Workspace, client: httpx.AsyncClient
) -> None:
    """Whether a person's written answer wakes the agent follows what Slack would send its app: an answer in a
    channel is an `app_mention` (and a `message.channels` message), one in a DM a `message.im` message."""
    iris = next(p for p in SCENARIO.people if p.key == "iris")
    in_channel = await body(client, "chat.postMessage", channel=GENERAL, text=f"<@{state.user_id('iris')}> ready?")
    in_dm = await _asked(client, workspace, "iris")

    def heard(asked: dict[str, object], subscribes: list[str]) -> bool:
        talking = workspace.provider.talking(_target("http://127.0.0.1:9/events", subscribes), SECRET)
        return talking.heard_of(_message(asked["ts"]), iris, workspace.store, workspace.clock)

    assert heard(in_channel, MENTIONS_AND_DMS) and heard(in_dm, MENTIONS_AND_DMS)
    assert not heard(in_channel, ["message.im"]), "an app hearing only its DMs is sent nothing from the channel"
    assert not heard(in_dm, ["app_mention", "message.channels"]), "nor one hearing no DMs anything from a DM"
    # Mutation: `PushedConversations.heard_of` answering `self._target is not None` (as before) wakes on both.


def test_a_slack_target_without_subscriptions_or_with_one_this_fake_never_sends_is_refused() -> None:
    manifests = {MANIFEST.key: MANIFEST}
    with pytest.raises(RunRefused, match="declares no `subscribes`"):
        refuse_unsubscribed([InboundTarget(provider="slack", url="http://a/e")], manifests)
    with pytest.raises(RunRefused, match="team_join"):
        refuse_unsubscribed(
            [InboundTarget(provider="slack", url="http://a/e", subscribes=["app_mention", "team_join"])], manifests
        )
    refuse_unsubscribed([_target("http://a/e", MENTIONS_AND_DMS)], manifests)
    sends_everything = MANIFEST.model_copy(update={"key": "everything", "event_subscriptions": []})
    with pytest.raises(RunRefused, match="sends every event"):
        refuse_unsubscribed(
            [InboundTarget(provider="everything", url="http://a/e", subscribes=["app_mention"])],
            {"everything": sends_everything},
        )
