"""Resend, as the backend of a product that sends email through it sees it.

A backend sends an email with `POST /emails` and Resend answers with the email's id; it can read the email back
with `GET /emails/{email_id}`. There is no mailbox in a run, so the world keeps what would have been sent: every
email accepted is a RECORD entity (`RecordSnapshot`, resource "email") the agent made, its body the `EmailRecord`
below, which a test reads back from the world log to see the email a person would have received (its subject, its
links) and act on it.

What it decides, from Resend's documentation (`CLAIMS.md` cites each): `from`, `to` and `subject` are required
(422 `missing_required_field`); a field of the wrong type, more than 50 recipients, a tag outside its alphabet or
length, or an idempotency key outside 1 to 256 characters is refused by name; an attachment needs `content` or
`path` (422 `invalid_attachment`); the same idempotency key within 24 hours answers the first email's id without
sending again, and with another body 409 `invalid_idempotent_request`.

What it cannot do, loudly: a field Resend's description does not name, sending with a `template` or a `topic_id`
(each names a resource of the account, which a world does not hold), and every other endpoint of the API answer
501, naming what is not served. No API key is checked: authentication is out of scope (`docs/design.md`).
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta

from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route, Router

from minutehand.adapters.providers.resend import wire
from minutehand.adapters.providers.resend.manifest import MANIFEST
from minutehand.domain.errors import NotServed, Rendered
from minutehand.domain.model import Model
from minutehand.domain.provider import Manifest
from minutehand.domain.scenario import Scenario
from minutehand.domain.world import Actor, Change, EntityKind, EntityRef, Operation, RecordSnapshot
from minutehand.ports.clock import Clock
from minutehand.ports.provider import ASGIApp
from minutehand.ports.store import Store

IDEMPOTENCY_WINDOW = timedelta(seconds=wire.IDEMPOTENCY_WINDOW_SECONDS)
TAG_ALPHABET = re.compile(r"^[A-Za-z0-9_-]+$")
"""A tag's name and value: "It can only contain ASCII letters (a-z, A-Z), numbers (0-9), underscores (_), or dashes (-)."
(https://resend.com/docs/api-reference/emails/send-email)."""

SERVED = "POST /emails, GET /emails and GET /emails/{email_id}"
NAMED_UNDER_EMAILS = ("batch", "receiving", "metrics")
"""The literal paths Resend's description puts directly under /emails/ (`/emails/batch`, `/emails/receiving`,
`/emails/metrics`): each its own operation, none an email id."""
EMAILS = "emails"
"""The parent every sent email is kept under, so `GET /emails` lists them and nothing else."""
IDEMPOTENCY_KEYS = "idempotency_keys"


class ResendSeed(Model):
    """`ProviderSeed.body` for `resend`. Empty: a Resend account holds nothing a send reads (no API key is checked),
    and the emails a world holds are the ones the agent sends."""


class EmailRecord(Model):
    """One email Resend accepted, as the world keeps it."""

    id: str
    from_: str
    to: list[str]
    subject: str
    cc: list[str] | None
    bcc: list[str] | None
    reply_to: list[str] | None
    html: str | None
    text: str | None
    headers: dict[str, str] | None
    tags: list[wire.Tag] | None
    attachments: list[wire.Attachment] | None
    scheduled_at: str | None
    created_at: datetime
    idempotency_key: str | None


class IdempotencyRecord(Model):
    key: str
    body_digest: str
    email_id: str
    at: datetime


def _email_ref(email_id: str) -> EntityRef:
    return EntityRef(provider=MANIFEST.key, kind=EntityKind.RECORD, external_id=f"email/{email_id}")


def _idempotency_ref(key: str) -> EntityRef:
    digest = hashlib.sha256(key.encode()).hexdigest()
    return EntityRef(provider=MANIFEST.key, kind=EntityKind.RECORD, external_id=f"idempotency/{digest}")


class Emails:
    """The emails sent and the idempotency keys used, as the world log holds them."""

    def __init__(self, world: Store) -> None:
        self.world = world

    def email(self, email_id: str) -> EmailRecord | None:
        stored = self.world.get(_email_ref(email_id))
        return EmailRecord.model_validate_json(stored.body) if stored is not None else None

    def key(self, key: str) -> IdempotencyRecord | None:
        stored = self.world.get(_idempotency_ref(key))
        return IdempotencyRecord.model_validate_json(stored.body) if stored is not None else None

    def every(self) -> list[EmailRecord]:
        """Every email sent, newest first."""
        found: list[EmailRecord] = []
        after: str | None = None
        while True:
            page = self.world.children(MANIFEST.key, EntityKind.RECORD, EMAILS, after=after)
            found += [EmailRecord.model_validate_json(stored.body) for stored in page]
            if len(page) < 100:
                break
            after = page[-1].entity.external_id
        return sorted(found, key=lambda e: e.created_at, reverse=True)

    def put(self, record: EmailRecord, key: IdempotencyRecord | None) -> None:
        changes = [
            Change(
                entity=_email_ref(record.id),
                operation=Operation.CREATE,
                actor=Actor.AGENT,
                body=record.model_dump_json(),
                parent=EMAILS,
                after=RecordSnapshot(resource="email", text=f"{', '.join(record.to)} {record.subject}"),
            )
        ]
        if key is not None:
            existed = self.world.get(_idempotency_ref(key.key)) is not None
            changes.append(
                Change(
                    entity=_idempotency_ref(key.key),
                    operation=Operation.UPDATE if existed else Operation.CREATE,
                    actor=Actor.AGENT,
                    body=key.model_dump_json(),
                    parent=IDEMPOTENCY_KEYS,
                    after=RecordSnapshot(resource="idempotency_key", text=record.id),
                )
            )
        self.world.apply_all(changes)


def _refused_fields(raw: bytes) -> list[str]:
    """The top-level fields of a send that `SendEmailRequest` does not name. A body that is no JSON object names
    none; `_parsed` refuses it as Resend does."""
    try:
        parsed: object = json.loads(raw or b"{}")
    except ValueError:
        return []
    if not isinstance(parsed, dict):
        return []
    known = {f.alias or name for name, f in wire.SendEmailIn.model_fields.items()}
    return sorted(str(n) for n in parsed if str(n) not in known)


def _parsed(raw: bytes) -> wire.SendEmailIn:
    unknown = _refused_fields(raw)
    if unknown:
        raise NotServed(
            f"POST /emails with {', '.join(unknown)}: Resend's description of the request names no such field, and "
            "what it does with one is not documented"
        )
    try:
        asked = wire.SendEmailIn.model_validate_json(raw or b"{}")
    except ValidationError as e:
        missing = sorted(
            {str(err["loc"][0]) for err in e.errors() if err["type"] == "missing" and len(err["loc"]) == 1}
        )
        if missing:
            raise wire.ResendRefusal(422, "missing_required_field", wire.MISSING_REQUIRED_FIELD) from e
        raise wire.ResendRefusal(400, "validation_error", wire.VALIDATION_ERROR) from e
    if asked.template is not None:
        if asked.html is not None or asked.text is not None:
            raise wire.ResendRefusal(400, "validation_error", wire.VALIDATION_ERROR)
        raise NotServed(
            "POST /emails with a template: a template is a resource of the account, which a world does not hold"
        )
    if asked.topic_id is not None:
        raise NotServed(
            "POST /emails with topic_id: a topic and its contacts are resources of the account, which a world does not hold"
        )
    for field in (asked.to, asked.cc, asked.bcc):
        if isinstance(field, list) and len(field) > wire.MAX_RECIPIENTS:
            raise wire.ResendRefusal(400, "validation_error", wire.VALIDATION_ERROR)
    for tag in asked.tags or []:
        for part in (tag.name, tag.value):
            if not TAG_ALPHABET.match(part) or len(part) > wire.TAG_MAX:
                raise wire.ResendRefusal(400, "validation_error", wire.VALIDATION_ERROR)
    for attachment in asked.attachments or []:
        if attachment.content is None and attachment.path is None:
            raise wire.ResendRefusal(422, "invalid_attachment", wire.INVALID_ATTACHMENT)
    return asked


def _created_at(when: datetime) -> str:
    """`created_at` as Resend's description writes it: '2023-04-03 22:13:42.674981+00'."""
    return when.strftime("%Y-%m-%d %H:%M:%S.%f") + "+00"


def _email_out(record: EmailRecord) -> wire.EmailOut:
    return wire.EmailOut(
        id=record.id,
        to=record.to,
        from_=record.from_,
        created_at=_created_at(record.created_at),
        subject=record.subject,
        html=record.html,
        text=record.text,
        bcc=record.bcc,
        cc=record.cc,
        reply_to=record.reply_to,
        last_event="scheduled" if record.scheduled_at is not None else "sent",
        scheduled_at=record.scheduled_at,
        tags=record.tags,
    )


class ResendProvider:
    manifest: Manifest = MANIFEST
    seed_model = ResendSeed

    def error(self, status: int, code: str, message: str) -> Rendered:
        return wire.error_answer(status, code, message)

    def seed(self, scenario: Scenario, world: Store) -> None:
        """Nothing to seed (`ResendSeed`). A `SignIn` on this provider is refused: Resend has no sign-in, a backend
        sends an API key, and no credential names a person here."""
        if any(s.provider == MANIFEST.key for s in scenario.sign_ins):
            raise ValueError(
                f"a seeded sign_in is on {MANIFEST.key}, which has no sign-in of its own: a backend sends an API key, "
                "and no credential names a person here"
            )
        given = scenario.provider_seed(MANIFEST.key)
        if given is not None:
            ResendSeed.model_validate_json(given.body)

    def app(self, world: Store, clock: Clock) -> ASGIApp:
        emails = Emails(world)

        async def send_email(request: Request) -> Response:
            key = request.headers.get("idempotency-key")
            if key is not None and not (1 <= len(key) <= wire.IDEMPOTENCY_KEY_MAX):
                raise wire.ResendRefusal(400, "invalid_idempotency_key", wire.INVALID_IDEMPOTENCY_KEY)
            raw = await request.body()
            asked = _parsed(raw)
            now = clock.now()
            digest = hashlib.sha256(raw).hexdigest()
            if key is not None:
                used = emails.key(key)
                if used is not None and now - used.at <= IDEMPOTENCY_WINDOW:
                    if used.body_digest != digest:
                        raise wire.ResendRefusal(409, "invalid_idempotent_request", wire.INVALID_IDEMPOTENT_REQUEST)
                    return Response(wire.SendEmailOut(id=used.email_id).model_dump_json(), media_type=wire.JSON)
            record = EmailRecord(
                id=str(uuid.UUID(hashlib.sha256(f"{world.head()}:{digest}".encode()).hexdigest()[:32])),
                from_=asked.from_,
                to=wire.recipients(asked.to) or [],
                subject=asked.subject,
                cc=wire.recipients(asked.cc),
                bcc=wire.recipients(asked.bcc),
                reply_to=wire.recipients(asked.reply_to),
                html=asked.html,
                text=asked.text,
                headers=asked.headers,
                tags=asked.tags,
                attachments=asked.attachments,
                scheduled_at=asked.scheduled_at,
                created_at=now,
                idempotency_key=key,
            )
            emails.put(
                record,
                IdempotencyRecord(key=key, body_digest=digest, email_id=record.id, at=now) if key is not None else None,
            )
            return Response(wire.SendEmailOut(id=record.id).model_dump_json(), media_type=wire.JSON)

        async def list_emails(request: Request) -> Response:
            paged = sorted(set(request.query_params) & {"limit", "after", "before"})
            if paged:
                raise NotServed(
                    f"GET /emails with {', '.join(paged)}: Resend documents the parameters but not the list's order or "
                    "its default page size, so a page of it is not served; the list is answered whole"
                )
            items = [
                wire.ListEmailsItemOut(
                    id=e.id,
                    message_id=None,
                    to=e.to,
                    from_=e.from_,
                    created_at=_created_at(e.created_at),
                    subject=e.subject,
                    bcc=e.bcc,
                    cc=e.cc,
                    reply_to=e.reply_to,
                    last_event="scheduled" if e.scheduled_at is not None else "sent",
                    scheduled_at=e.scheduled_at,
                )
                for e in emails.every()
            ]
            listed = wire.ListEmailsOut(has_more=False, data=items)
            return Response(listed.model_dump_json(by_alias=True), media_type=wire.JSON)

        async def get_email(request: Request) -> Response:
            found = emails.email(request.path_params["email_id"])
            if found is None:
                raise wire.ResendRefusal(404, "not_found", wire.NOT_FOUND)
            return Response(_email_out(found).model_dump_json(by_alias=True), media_type=wire.JSON)

        async def unserved(request: Request) -> Response:
            raise NotServed(f"Resend {request.method} {request.url.path} is not served: only {SERVED} are")

        return Router(
            routes=[
                Route("/emails", send_email, methods=["POST"]),
                Route("/emails", list_emails, methods=["GET"]),
                # Resend's own paths under /emails/ that are no email id, refused before `{email_id}` reads them as one.
                *(Route(f"/emails/{named}", unserved, methods=["GET", "POST"]) for named in NAMED_UNDER_EMAILS),
                Route("/emails/{email_id}", get_email, methods=["GET"]),
                Route("/{rest:path}", unserved, methods=["GET", "POST", "PATCH", "PUT", "DELETE"]),
            ]
        )


def build() -> ResendProvider:
    return ResendProvider()
