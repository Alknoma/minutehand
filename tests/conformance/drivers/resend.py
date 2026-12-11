"""Resend, driven through its REST API (https://resend.com/docs/api-reference/introduction), as a backend that
sends email calls it: an `Authorization: Bearer` API key and a `User-Agent` on every call, JSON both ways.

Resend has no accounts of the scenario's people, so this driver is in the accounts family only, and its writes are
emails: `POST /emails` sends one, `GET /emails/{email_id}` reads it back with its `created_at`. A world is reached by
the API key it claims, its own by `tag`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import ClassVar

import httpx

from minutehand.adapters.control.wire import Claims, CreateWorld, WorldView
from minutehand.domain.scenario import Seed
from tests.conformance.contract import Api, Driver, IdKind, PersonSeen, Session, ok

PROVIDER = "resend"
API = "https://api.resend.com"
UNSEEDED = "re_conformance_key_no_world_claims"
"""An API key of Resend's shape (`re_`) that no world claims."""

NO_PEOPLE = (
    "the scenario's people are no Resend principals: its resources are emails, domains, API keys, audiences, "
    "contacts and broadcasts, and an API key names a team, not a person "
    "(https://resend.com/docs/api-reference/introduction), so it has no account of theirs to list or act as"
)
NO_WHOAMI = (
    "the Resend API has no call that answers who the caller is (https://resend.com/docs/api-reference/introduction): "
    "an API key belongs to a team and acts for it"
)


def key(tag: str) -> str:
    """An API key of Resend's shape (`re_`) for the world's agent."""
    return f"re_c_{tag}_conformance"


def _created_at(answered: str) -> datetime:
    """`created_at` in the format Resend's description writes it: '2023-04-03 22:13:42.674981+00'."""
    return datetime.strptime(answered, "%Y-%m-%d %H:%M:%S.%f+00").replace(tzinfo=UTC)


class ResendSession(Session):
    def __init__(self, api: Api, secret: str) -> None:
        self._http = api.http({"Authorization": f"Bearer {secret}", "User-Agent": "conformance/1.0"})
        self.secrets = (secret, UNSEEDED)

    def close(self) -> None:
        self._http.close()

    def _send(self, subject: str) -> str:
        body = {
            "from": "Conformance <hello@conformance.example>",
            "to": "dana@example.com",
            "subject": subject,
            "text": subject,
        }
        answered = ok("emails.send", self._http.post(f"{API}/emails", json=body)).json()
        return str(answered["id"])

    def _read(self, email_id: str) -> Mapping[str, object]:
        found = ok("emails.get", self._http.get(f"{API}/emails/{email_id}")).json()
        if not isinstance(found, dict):
            raise TypeError("an email read back is not a JSON object")
        return found

    def whoami(self) -> str:
        raise NotImplementedError(NO_WHOAMI)

    def people(self) -> list[PersonSeen]:
        raise NotImplementedError(NO_PEOPLE)

    def people_pages(self, page_size: int) -> list[list[str]]:
        raise NotImplementedError(NO_PEOPLE)

    def stranger(self, *, credentialed: bool) -> httpx.Response:
        """The list of emails sent: Resend has no "who is this credential", and this read answers any key."""
        url = f"{API}/emails"
        if credentialed:
            return self._http.get(url, headers={"Authorization": f"Bearer {UNSEEDED}"})
        request = self._http.build_request("GET", url)
        request.headers.pop("authorization", None)
        return self._http.send(request)

    def observe(self) -> str:
        """The list of every email sent, as Resend answers it."""
        return ok("emails.list", self._http.get(f"{API}/emails")).text

    def change(self, label: str) -> None:
        """An email sent with the subject `label`."""
        self._send(label)

    def stamp(self, label: str) -> tuple[str, datetime]:
        sent = self._send(label)
        return sent, self.stamped(sent)

    def stamped(self, made: str) -> datetime:
        return _created_at(str(self._read(made)["created_at"]))


class ResendDriver(Driver):
    provider: ClassVar[str] = PROVIDER
    session: ClassVar[type[Session]] = ResendSession
    absent: ClassVar[Mapping[str, str]] = {
        "accounts.people": NO_PEOPLE,
        "accounts.whoami": NO_WHOAMI,
        "accounts.person_credentials": NO_PEOPLE,
        "accounts.title": NO_PEOPLE,
        "accounts.bot": NO_PEOPLE,
        "accounts.guest": NO_PEOPLE,
        "accounts.deactivated": NO_PEOPLE,
        "accounts.no_email": NO_PEOPLE,
        "accounts.vendor_login": NO_PEOPLE,
        "listing.people": NO_PEOPLE,
    }
    # No id kind of the accounts family applies: the provider lists no person (`accounts.people` is absent).
    id_formats: ClassVar[Mapping[IdKind, re.Pattern[str]]] = {}
    page_floor: ClassVar[Mapping[str, int]] = {}

    def world(self, seed: dict[str, object], tag: str, *, logins: Mapping[str, str] | None = None) -> CreateWorld:
        if logins:
            raise NotImplementedError(f"Resend has no login of a person's own: {NO_PEOPLE}")
        given = seed["provider_seeds"] if "provider_seeds" in seed else []
        if not isinstance(given, list):
            raise TypeError("the seed's provider_seeds is not a list")
        merged = dict(seed) | {"provider_seeds": [*given, {"provider": PROVIDER, "body": {}}]}
        return CreateWorld(seed=Seed.model_validate(merged), claims=Claims(tokens=[key(tag)]))

    def connect(self, api: Api, world: WorldView, *, person: str | None = None) -> Session:
        if person is not None:
            raise NotImplementedError(NO_PEOPLE)
        return ResendSession(api, world.claims.tokens[0])

    def credential_of(self, world: WorldView, person: str | None) -> str | None:
        return None if person is not None else world.claims.tokens[0]


DRIVER = ResendDriver()
