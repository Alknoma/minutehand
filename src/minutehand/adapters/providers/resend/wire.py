"""Resend's wire: the send-email request, the email it answers, and its errors.

Every shape here is Resend's (`CLAIMS.md` cites each): the `SendEmailRequest`, `SendEmailResponse` and `Email`
schemas of its OpenAPI description (https://github.com/resend/resend-openapi, `resend.yaml`, committed as
`tests/data/resend/resend_openapi.yaml`), the error names, statuses and messages of
https://resend.com/docs/api-reference/errors, and the error body every error schema of that description shares:
`statusCode`, `name`, `message`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from minutehand.domain.errors import Asked, Rendered, ServiceRefusal
from minutehand.domain.scenario import Model

JSON = "application/json"

MAX_RECIPIENTS = 50
""""For multiple addresses, send as an array of strings. Max 50." (https://resend.com/docs/api-reference/emails/send-email;
`SendEmailRequest.to` `maxItems: 50`)."""

IDEMPOTENCY_KEY_MAX = 256
""""Have a maximum length of 256 characters" (https://resend.com/docs/api-reference/emails/send-email)."""

IDEMPOTENCY_WINDOW_SECONDS = 24 * 60 * 60
""""Idempotency keys are kept in the system for 24 hours." (https://resend.com/docs/dashboard/emails/idempotency-keys)."""

TAG_MAX = 256
"""A tag's name and value: "It can contain no more than 256 characters." (https://resend.com/docs/api-reference/emails/send-email)."""

# The messages, word for word, of https://resend.com/docs/api-reference/errors.
VALIDATION_ERROR = "An error was found with one or more fields in the request."
MISSING_REQUIRED_FIELD = "The request body is missing one or more required fields."
INVALID_ATTACHMENT = "Attachment must have either a `content` or `path`."
INVALID_IDEMPOTENCY_KEY = "Idempotency keys, if present, must have between 1 and 256 characters."
INVALID_IDEMPOTENT_REQUEST = (
    "This idempotency key has been used with this HTTP method and endpoint within the last 24 hours, but the "
    "request body was modified and doesn\u2019t match the original request."
)
NOT_FOUND = "The requested endpoint does not exist."


class Tag(Model):
    name: str
    value: str


class Attachment(Model):
    content: str | None = None
    filename: str | None = None
    path: str | None = None
    content_type: str | None = None
    content_id: str | None = None


class Template(Model):
    id: str
    variables: dict[str, str | int | float] | None = None


Recipients = str | list[str]


class SendEmailIn(Model):
    """`SendEmailRequest`: `from`, `to` and `subject` required, every other field optional."""

    from_: str = Field(alias="from")
    to: Recipients
    subject: str
    bcc: Recipients | None = None
    cc: Recipients | None = None
    reply_to: Recipients | None = None
    html: str | None = None
    text: str | None = None
    template: Template | None = None
    headers: dict[str, str] | None = None
    scheduled_at: str | None = None
    attachments: list[Attachment] | None = None
    tags: list[Tag] | None = None
    topic_id: str | None = None


class SendEmailOut(Model):
    """`SendEmailResponse`."""

    id: str


LastEvent = Literal[
    "bounced",
    "canceled",
    "clicked",
    "complained",
    "delivered",
    "delivery_delayed",
    "failed",
    "opened",
    "queued",
    "scheduled",
    "sent",
    "suppressed",
]


class EmailOut(Model):
    """`Email`, as `GET /emails/{email_id}` answers it."""

    object: Literal["email"] = "email"
    id: str
    to: list[str]
    from_: str = Field(serialization_alias="from")
    created_at: str
    subject: str
    html: str | None
    text: str | None
    bcc: list[str] | None
    cc: list[str] | None
    reply_to: list[str] | None
    last_event: LastEvent | None
    scheduled_at: str | None
    tags: list[Tag] | None = None


class ListEmailsItemOut(Model):
    """`ListEmailsItem`."""

    id: str
    message_id: str | None
    to: list[str]
    from_: str = Field(serialization_alias="from")
    created_at: str
    subject: str
    bcc: list[str] | None
    cc: list[str] | None
    reply_to: list[str] | None
    last_event: LastEvent | None
    scheduled_at: str | None


class ListEmailsOut(Model):
    """`ListEmailsResponse`."""

    object: Literal["list"] = "list"
    has_more: bool
    data: list[ListEmailsItemOut]


class ErrorOut(Model):
    """The body every error schema of Resend's OpenAPI description shares."""

    statusCode: int
    name: str
    message: str


class ResendRefusal(ServiceRefusal):
    """Resend would refuse this request: its status, the error's name and message."""

    def __init__(self, status: int, name: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.name = name
        self.message = message

    def render(self, asked: Asked) -> Rendered:
        return error_answer(self.status, self.name, self.message)


def error_answer(status: int, name: str, message: str) -> Rendered:
    body = ErrorOut(statusCode=status, name=name, message=message)
    return Rendered(status=status, content_type=JSON, body=body.model_dump_json().encode())


def recipients(given: Recipients | None) -> list[str] | None:
    """A recipient field as `Email` holds it: always a list."""
    if given is None:
        return None
    return [given] if isinstance(given, str) else list(given)
