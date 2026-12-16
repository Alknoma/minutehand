"""What the Azure DevOps provider claims. Data only: nothing else in the provider is imported to read it.

Azure DevOps Services answers an organization at `https://dev.azure.com/{organization}/...`, its Graph at
`https://vssps.dev.azure.com/{organization}/...` and its user entitlements at
`https://vsaex.dev.azure.com/{organization}/...` (the `host` of each of the REST API's descriptions). The
organization is the first segment of every path, so it is the world key.
"""

from __future__ import annotations

from minutehand.domain.items import COMMENT, TICKET
from minutehand.domain.provider import AgentSends, Manifest, PersonChange, TicketField, Tier, WorldKey
from minutehand.domain.world import EntityKind

MANIFEST = Manifest(
    key="azure_devops",
    title="Azure DevOps",
    sends=AgentSends.NONE,
    tier=Tier.FINISHED,
    hosts=["dev.azure.com", "vssps.dev.azure.com", "vsaex.dev.azure.com"],
    kinds=[EntityKind.TICKET, EntityKind.COMMENT],
    ticket_fields=[TicketField.KEY, TicketField.LABELS, TicketField.COMMENTS],
    world_keys=[WorldKey(path="/{key}/")],
    people_changes=[PersonChange.DEACTIVATED, PersonChange.REACTIVATED],
    item_types=[TICKET, COMMENT],
)
"""The Azure DevOps Services provider: Boards, Core, Graph and Member Entitlement Management REST APIs
(api-version 7.1) at `dev.azure.com`, `vssps.dev.azure.com` and `vsaex.dev.azure.com`, over the run's store and
clock."""
