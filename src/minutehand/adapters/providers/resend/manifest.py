"""What the Resend provider claims. Data only: nothing else in the provider is imported to read it.

`FINISHED` covers what its tests exercise through plain HTTPS, as a backend sending email calls it: `POST /emails`,
which records the email it would send, and `GET /emails/{email_id}`, which reads it back. Every other endpoint of
the API answers 501, naming it (see `CLAIMS.md`).
"""

from __future__ import annotations

from minutehand.domain.provider import Manifest, Tier
from minutehand.domain.world import EntityKind

MANIFEST = Manifest(
    key="resend",
    title="Resend",
    tier=Tier.FINISHED,
    hosts=["api.resend.com"],
    kinds=[EntityKind.RECORD],
)
