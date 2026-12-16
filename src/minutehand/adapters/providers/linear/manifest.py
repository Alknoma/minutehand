"""What the Linear provider claims. Data only: nothing else in the provider is imported to read it.

Linear's API is one GraphQL endpoint, `https://api.linear.app/graphql` (https://linear.app/developers/graphql). What a
tracker client reaches is served: the viewer, the workspace, its users, teams with their members, memberships, workflow
states, labels and cycles, issues (by UUID or identifier, listed with filters, searched by text), their comments and
relations, and the mutations that create and change them (`surface.SERVED_QUERY`, `surface.SERVED_MUTATION`). Every
other root field of Linear's published schema, and every field of a served type that is not served, is answered 501
by name; a field the schema does not have is Linear's validation error. Credentials are not enforced: a seeded key acts
as its user, any other or none as the agent.
"""

from __future__ import annotations

from minutehand.domain.items import COMMENT, TICKET
from minutehand.domain.provider import Manifest, TicketField, Tier
from minutehand.domain.world import EntityKind

MANIFEST = Manifest(
    key="linear",
    title="Linear",
    tier=Tier.FINISHED,
    hosts=["api.linear.app"],
    kinds=[EntityKind.TICKET, EntityKind.COMMENT],
    ticket_fields=[TicketField.LABELS, TicketField.COMMENTS],
    bare_authorization=True,
    item_types=[TICKET, COMMENT],
)
