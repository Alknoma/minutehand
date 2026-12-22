"""What the Slack provider claims. Data only: nothing else in the provider is imported to read it."""

from __future__ import annotations

from minutehand.domain.items import CHAT_MESSAGE, DOCUMENT
from minutehand.domain.provider import AgentSends, Manifest, PersonChange, Tier
from minutehand.domain.world import EntityKind

MANIFEST = Manifest(
    key="slack",
    title="Slack",
    sends=AgentSends.RECORDED,
    tier=Tier.FINISHED,
    hosts=["slack.com", "*.slack.com"],
    kinds=[EntityKind.MESSAGE, EntityKind.CHANNEL],
    pushes_events=True,
    books_work=True,
    people_changes=[PersonChange.DEACTIVATED, PersonChange.REACTIVATED],
    item_types=[CHAT_MESSAGE, DOCUMENT],
    # The bot events an app's manifest subscribes to (`settings.event_subscriptions.bot_events`,
    # https://docs.slack.dev/reference/app-manifest) whose events this fake sends; an app is sent only the event
    # types it subscribes to (https://docs.slack.dev/apis/events-api, "Subscribing to event types")
    event_subscriptions=[
        "app_home_opened",
        "app_mention",
        "channel_archive",
        "channel_created",
        "channel_rename",
        "file_deleted",
        "file_shared",
        "member_joined_channel",
        "member_left_channel",
        "message.channels",
        "message.groups",
        "message.im",
        "message.mpim",
        "reaction_added",
        "reaction_removed",
    ],
)
