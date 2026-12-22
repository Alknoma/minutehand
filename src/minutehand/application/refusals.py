"""What the run loop raises. Adapters raise `AgentFailed`; the loop turns it into `StopReason.AGENT_FAILED`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from minutehand.domain.people import InboundTarget
from minutehand.domain.provider import DocumentChange, Manifest, TicketField
from minutehand.domain.scenario import DocumentHappening, ProviderKey, Scenario, Seed


class AgentFailed(Exception):
    """The agent could not be reached, exited with an error, or answered with something that is not a report."""


class Unheard(AgentFailed):
    """A person's answer the world took, whose push to the agent then failed, retries and all: what they said stands
    in the record as said, with the transition it made (`seq`), and the run stops as the agent failed."""

    def __init__(self, why: str, *, seq: int) -> None:
        super().__init__(why)
        self.seq = seq


class RunRefused(Exception):
    """The run cannot start or continue as configured: a missing provider, an unsupported person, no state hooks."""


def refuse_unheld(scenario: Scenario | Seed, manifests: Mapping[ProviderKey, Manifest]) -> None:
    """A seeded ticket that sets a field its provider cannot hold is refused, naming the ticket, and a document
    happening its provider cannot show is refused, naming the happening: the provider would drop the one in silence
    and could not do the other, and the scenario would claim a world that never existed. A provider not installed
    is refused elsewhere, by name."""
    for n, happening in enumerate(scenario.happenings, start=1):
        if not isinstance(happening, DocumentHappening):
            continue
        provider = scenario.happening_document(happening).provider
        manifest = manifests.get(provider)
        if manifest is not None and DocumentChange(happening.action.kind) not in manifest.document_changes:
            raise RunRefused(
                f"happening {n} ({happening.person} {happening.action.kind} the seeded document "
                f"{happening.document!r}) lands on {provider}, which has no way to show that"
            )
    for space in scenario.spaces:
        manifest = manifests.get(space.provider)
        if manifest is not None and not manifest.holds_spaces:
            raise RunRefused(f"the shared space {space.name!r} is on {space.provider}, which holds no shared spaces")
    for ticket in scenario.tickets:
        manifest = manifests.get(ticket.provider)
        if manifest is None:
            continue
        given = {TicketField.KEY: ticket.key is not None, TicketField.LABELS: bool(ticket.labels)}
        given[TicketField.COMMENTS] = bool(ticket.comments)
        unheld = [f.value for f, set_ in given.items() if set_ and f not in manifest.ticket_fields]
        if unheld:
            raise RunRefused(
                f"the seeded ticket {ticket.title!r} sets {', '.join(unheld)}, which {ticket.provider} tickets "
                "cannot hold"
            )


def refuse_unsubscribed(inbound: Sequence[InboundTarget], manifests: Mapping[ProviderKey, Manifest]) -> None:
    """An inbound target on a provider whose service sends an app only the events it subscribes to (Slack) must
    declare them (`InboundTarget.subscribes`), each one the provider sends; one on a provider that sends every event
    declares none. Either way the run would otherwise push what the agent's real app is never sent, or keep from it
    what it is, in silence. A provider not installed is refused elsewhere, by name."""
    for target in inbound:
        if target.provider not in manifests:
            continue
        known = manifests[target.provider].event_subscriptions
        if not known:
            if target.subscribes is not None:
                raise RunRefused(
                    f"the inbound target on {target.provider} declares `subscribes`, and {target.provider} sends "
                    "every event to an app: give it none"
                )
            continue
        if target.subscribes is None:
            raise RunRefused(
                f"the inbound target on {target.provider} declares no `subscribes`: {target.provider} sends an app "
                f"only the events it subscribes to, so list them as the app's manifest does (of {', '.join(known)})"
            )
        unknown = [name for name in target.subscribes if name not in known]
        if unknown:
            raise RunRefused(
                f"the inbound target on {target.provider} subscribes to {', '.join(unknown)}, which this "
                f"{target.provider} does not send; it sends {', '.join(known)}"
            )
