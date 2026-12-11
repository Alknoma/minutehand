"""Resend, reached the way a backend that sends email reaches it: plain HTTPS to api.resend.com with an API key, in a
process of its own configured only by the environment Minutehand hands an agent, through the proxy."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from minutehand.adapters.providers.resend.manifest import MANIFEST
from minutehand.adapters.providers.resend.provider import EmailRecord, ResendSeed
from minutehand.adapters.proxy.policy import Routing
from minutehand.adapters.proxy.registry import Registry
from minutehand.adapters.proxy.server import Proxy
from minutehand.adapters.store.sqlite import SqliteStore
from minutehand.application.run_clock import RunClock
from minutehand.domain.scenario import AfterScript, Person, ProviderSeed, Scenario, Scripted, SignIn
from minutehand.domain.world import Actor
from tests.providers.google_workspace.proxied import Client, client_environment

pytestmark = pytest.mark.timeout(120)

START = datetime(2026, 9, 14, 8, 30, tzinfo=UTC)
KEY = "re_conformance_sending_key"

PRELUDE = f"""
import json, sys
import httpx

http = httpx.Client(base_url="https://api.resend.com", headers={{"Authorization": "Bearer {KEY}", "User-Agent": "ines-shop/1.0"}})

def say(**found):
    print(json.dumps(found), flush=True)

def wait():
    return sys.stdin.readline().strip()

def send(body, **headers):
    answer = http.post("/emails", json=body, headers=headers)
    return [answer.status_code, answer.json()]
"""

WELCOME = {
    "from": "Shop <hello@shop.example.com>",
    "to": "dana@example.com",
    "subject": "Your invitation",
    "html": '<p>Join us: <a href="https://shop.example.com/join?token=t1">join</a></p>',
}


def answered(value: object) -> tuple[int, object]:
    """One `send` the client reported: its status and its JSON body."""
    assert isinstance(value, list) and len(value) == 2 and isinstance(value[0], int), value
    return value[0], value[1]


def field(body: object, name: str) -> object:
    assert isinstance(body, dict), body
    return body[name]


@dataclass
class Resend:
    store: SqliteStore
    clock: RunClock
    environment: dict[str, str]

    async def client(self, program: str) -> Client:
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            PRELUDE + program,
            env=self.environment,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        return Client(child)

    def sent(self) -> list[EmailRecord]:
        return [
            EmailRecord.model_validate_json(self.store.versions(e.entity)[-1].body)
            for e in self.store.events()
            if e.entity.provider == MANIFEST.key
            and e.actor is Actor.AGENT
            and e.entity.external_id.startswith("email/")
        ]


def scenario() -> Scenario:
    return Scenario(
        name="shop",
        goal="Invite the team.",
        owner="ines",
        starts_at=START,
        people=[
            Person(key="ines", name="Ines Moreau", email="ines@example.com", reply=Scripted(then=AfterScript.SILENT))
        ],
        provider_seeds=[ProviderSeed(provider=MANIFEST.key, body=ResendSeed().model_dump_json())],
    )


@pytest.fixture
async def resend(tmp_path: Path) -> AsyncIterator[Resend]:
    clock = RunClock(START)
    store = SqliteStore(tmp_path / "world.db", "run", clock)
    registry = Registry()
    registry.discover("minutehand.adapters.providers")
    async with Proxy(Routing(registry), store, clock, confdir=tmp_path / "ca") as proxy:
        proxy.mount(store, clock, {}, scenario=scenario())
        yield Resend(store, clock, client_environment(proxy))


async def test_an_email_is_accepted_with_its_id_kept_by_the_world_and_read_back(resend: Resend) -> None:
    client = await resend.client(
        f"""
status, answer = send({WELCOME!r})
read = http.get("/emails/" + answer["id"])
say(status=status, answer=answer, read_status=read.status_code, read=read.json())
"""
    )
    heard = await client.heard()
    await client.finished()

    assert heard["status"] == 200
    answer = heard["answer"]
    assert isinstance(answer, dict) and set(answer) == {"id"}
    [sent] = resend.sent()
    assert sent.id == answer["id"]
    assert (sent.from_, sent.to, sent.subject) == (
        "Shop <hello@shop.example.com>",
        ["dana@example.com"],
        "Your invitation",
    )
    assert sent.html is not None and "join?token=t1" in sent.html
    read = heard["read"]
    assert heard["read_status"] == 200 and isinstance(read, dict)
    assert read["object"] == "email" and read["id"] == sent.id and read["from"] == sent.from_
    assert read["to"] == ["dana@example.com"] and read["last_event"] == "sent"
    assert read["created_at"] == "2026-09-14 08:30:00.000000+00"


async def test_a_send_missing_a_required_field_is_missing_required_field_422(resend: Resend) -> None:
    """Deliberate refusals: no `subject`, then `to` of the wrong type, then 51 recipients."""
    client = await resend.client(
        """
say(missing=send({"from": "a@shop.example.com", "to": "b@example.com"}),
    wrong=send({"from": "a@shop.example.com", "to": 7, "subject": "s"}),
    many=send({"from": "a@shop.example.com", "to": [f"p{i}@example.com" for i in range(51)], "subject": "s"}))
"""
    )
    heard = await client.heard()
    await client.finished()

    assert heard["missing"] == [
        422,
        {
            "statusCode": 422,
            "name": "missing_required_field",
            "message": "The request body is missing one or more required fields.",
        },
    ]
    validation = {
        "statusCode": 400,
        "name": "validation_error",
        "message": "An error was found with one or more fields in the request.",
    }
    assert heard["wrong"] == [400, validation]
    assert heard["many"] == [400, validation]
    assert resend.sent() == []


async def test_an_attachment_with_neither_content_nor_path_is_invalid_attachment_422(resend: Resend) -> None:
    client = await resend.client(
        f"""
say(refused=send(dict({WELCOME!r}, attachments=[{{"filename": "a.pdf"}}])),
    bad_tag=send(dict({WELCOME!r}, tags=[{{"name": "has space", "value": "x"}}])))
"""
    )
    heard = await client.heard()
    await client.finished()

    assert heard["refused"] == [
        422,
        {
            "statusCode": 422,
            "name": "invalid_attachment",
            "message": "Attachment must have either a `content` or `path`.",
        },
    ]
    assert answered(heard["bad_tag"])[0] == 400
    assert resend.sent() == []


async def test_an_idempotency_key_sends_once_and_refuses_another_body_409(resend: Resend) -> None:
    """The same key and body answer the first id without sending again; another body is refused, deliberately."""
    client = await resend.client(
        f"""
first = send({WELCOME!r}, **{{"Idempotency-Key": "invite-dana"}})
again = send({WELCOME!r}, **{{"Idempotency-Key": "invite-dana"}})
other = send(dict({WELCOME!r}, subject="Something else"), **{{"Idempotency-Key": "invite-dana"}})
too_long = send({WELCOME!r}, **{{"Idempotency-Key": "k" * 257}})
say(first=first, again=again, other=other, too_long=too_long)
"""
    )
    heard = await client.heard()
    await client.finished()

    assert answered(heard["first"])[0] == 200 and heard["again"] == heard["first"]
    status, body = answered(heard["other"])
    assert status == 409 and field(body, "name") == "invalid_idempotent_request"
    assert heard["too_long"] == [
        400,
        {
            "statusCode": 400,
            "name": "invalid_idempotency_key",
            "message": "Idempotency keys, if present, must have between 1 and 256 characters.",
        },
    ]
    assert len(resend.sent()) == 1


async def test_a_key_older_than_24_hours_sends_again(resend: Resend) -> None:
    client = await resend.client(
        f"""
first = send({WELCOME!r}, **{{"Idempotency-Key": "invite-dana"}})
say(first=first)
wait()
say(later=send({WELCOME!r}, **{{"Idempotency-Key": "invite-dana"}}))
"""
    )
    first = (await client.heard())["first"]
    resend.clock.jump(START + timedelta(hours=24, seconds=1))
    await client.go()
    later = (await client.heard())["later"]
    await client.finished()

    (first_status, first_body), (later_status, later_body) = answered(first), answered(later)
    assert first_status == later_status == 200 and field(first_body, "id") != field(later_body, "id")
    assert len(resend.sent()) == 2


async def test_what_is_not_served_is_refused_by_name_501(resend: Resend) -> None:
    """Deliberate refusals: a field the description does not name, a template, a topic, and another endpoint."""
    client = await resend.client(
        f"""
def answered(response):
    return [response.status_code, response.text]
say(unknown=send(dict({WELCOME!r}, priority="high")),
    template=send({{"from": "a@shop.example.com", "to": "b@example.com", "subject": "s", "template": {{"id": "t"}}}}),
    topic=send(dict({WELCOME!r}, topic_id="news")),
    domains=answered(http.get("/domains")))
"""
    )
    heard = await client.heard()
    await client.finished()

    for name, said in (
        ("unknown", "priority"),
        ("template", "template"),
        ("topic", "topic_id"),
        ("domains", "/domains"),
    ):
        status, body = answered(heard[name])
        assert status == 501, name
        assert said in str(body), name
    assert resend.sent() == []


def test_a_sign_in_on_resend_is_refused_at_seeding(tmp_path: Path) -> None:
    from minutehand.adapters.providers.resend.provider import build

    given = scenario().model_copy(update={"sign_ins": [SignIn(provider=MANIFEST.key, credential=KEY, person="ines")]})
    with pytest.raises(ValueError, match="has no sign-in of its own"):
        build().seed(given, SqliteStore(tmp_path / "world.db", "run", RunClock(START)))
