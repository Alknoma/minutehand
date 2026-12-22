"""Graph for people and Teams: users, `/me`, teams, channels, chats, their messages and members.

Messages are the connector's activities, read in Graph's `chatMessage` shape: the bot's are from an application,
a person's from a user; an Adaptive Card is an attachment whose `content` is the card's JSON as a string. A
channel's id is the same in both; a 1:1 chat has a connector id (`a:…`) and a Graph id (`19:…@unq.gbl.spaces`).

Posting: a signed-in user posts a message to a chat or a channel and replies to a channel message
(`chatmessage-post`, `chatmessage-post-replies`), keeping what they send as sent; `POST /chats` makes a one-on-one
or group chat (`chat-post`); `joinedTeams` lists a user's teams and `primaryChannel` is the team's General channel.

Query options: `$select` everywhere; `$top` and `@odata.nextLink` on every list; `$expand=replies` on a channel's
messages; `$filter` on users (`mail`, `userPrincipalName`, `displayName`, `id` with `eq`, `startswith` on
`displayName`) and on channels (`displayName eq`). Any other `$filter`, `$orderby` or `$search` is refused 400, as
Graph refuses a clause it does not support.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from datetime import UTC, datetime

from starlette.requests import Request
from starlette.responses import Response

from minutehand.adapters.providers.microsoft import wire
from minutehand.adapters.providers.microsoft.common import (
    GRAPH_JSON,
    GraphRefusal,
    bad_request,
    graph_caller,
    not_found,
    query,
)
from minutehand.adapters.providers.microsoft.connector import agent_snapshot
from minutehand.adapters.providers.microsoft.state import (
    GRAPH,
    SERVICE_URL,
    AwayRecord,
    ConversationRecord,
    MicrosoftWorld,
    TeamRecord,
    UserRecord,
    conversation_ref,
    derived_uuid,
    graph_time,
    message_ref,
    reaction_ref,
    reactions_of,
    team_ref,
    user_ref,
)
from minutehand.adapters.providers.microsoft.subscriptions import conversation_watch, notify
from minutehand.domain.errors import NotServed
from minutehand.domain.world import Actor, Operation, RecordSnapshot
from minutehand.ports.clock import Clock

PAGE_DEFAULT = 20
PAGE_MAX = 50
USERS_PAGE_MAX = 999


def chat_message(world: MicrosoftWorld, conversation: ConversationRecord, activity: wire.Activity) -> wire.ChatMessage:
    user = world.user_by_mri(activity.sender.id)
    if user is not None:
        sender = wire.IdentitySet(
            user=wire.Identity(
                id=user.user.id, displayName=user.user.displayName, userIdentityType="aadUser", tenantId=user.tenant_id
            )
        )
    else:
        app_id = activity.sender.id.removeprefix("28:")
        sender = wire.IdentitySet(
            application=wire.Identity(id=app_id, displayName=activity.sender.name, applicationIdentityType="bot")
        )
    attachments = [
        wire.ChatMessageAttachment(
            id=f"{activity.id}-{n}",
            contentType=a.contentType,
            content=json.dumps(a.content) if a.content is not None else None,
            contentUrl=a.contentUrl,
            name=a.name,
        )
        for n, a in enumerate(activity.attachments or [])
    ]
    mentions = [
        wire.ChatMessageMention(
            id=n,
            mentionText=m.text.removeprefix("<at>").removesuffix("</at>"),
            mentioned=wire.MentionedIdentity(
                application=wire.Identity(id=m.mentioned.id.removeprefix("28:"), displayName=m.mentioned.name)
                if world.user_by_mri(m.mentioned.id) is None
                else None,
                user=wire.Identity(id=mentioned.user.id, displayName=m.mentioned.name)
                if (mentioned := world.user_by_mri(m.mentioned.id)) is not None
                else None,
            ),
        )
        for n, m in enumerate(wire.mentions(activity))
    ]
    team = world.team(conversation.team_id) if conversation.team_id is not None else None
    channel = conversation.type is wire.ConversationType.CHANNEL
    reactions = [
        wire.ChatMessageReaction(
            reactionType=reaction.type,
            createdDateTime=graph_time(at),
            user=wire.IdentitySet(
                user=wire.Identity(
                    id=oid,
                    displayName=reactor.user.displayName if (reactor := world.user(oid)) is not None else None,
                    userIdentityType="aadUser",
                )
            ),
        )
        for oid, reaction, at in world.reactions(activity.id)
    ]
    text = activity.text or ""
    for n, mention in enumerate(wire.mentions(activity)):
        text = text.replace(
            mention.text, f'<at id="{n}">{mention.text.removeprefix("<at>").removesuffix("</at>")}</at>'
        )
    posted = activity.graph
    if posted is not None:
        return wire.ChatMessage(
            id=activity.id,
            replyToId=activity.replyToId if channel else None,
            etag=activity.id,
            createdDateTime=activity.timestamp,
            lastModifiedDateTime=activity.localTimestamp or activity.timestamp,
            lastEditedDateTime=activity.localTimestamp,
            subject=posted.subject,
            importance=posted.importance,
            chatId=None if channel else conversation.graph_id,
            channelIdentity=wire.ChannelIdentity(teamId=team.id, channelId=conversation.graph_id)
            if channel and team
            else None,
            sender=sender,
            body=posted.body,
            attachments=posted.attachments,
            mentions=posted.mentions,
            reactions=reactions,
            webUrl=f"https://teams.microsoft.com/l/message/{conversation.graph_id}/{activity.id}",
        )
    return wire.ChatMessage(
        id=activity.id,
        replyToId=activity.replyToId if channel else None,
        etag=activity.id,
        createdDateTime=activity.timestamp,
        lastModifiedDateTime=activity.localTimestamp or activity.timestamp,
        lastEditedDateTime=activity.localTimestamp,
        chatId=None if channel else conversation.graph_id,
        channelIdentity=wire.ChannelIdentity(teamId=team.id, channelId=conversation.graph_id)
        if channel and team
        else None,
        sender=sender,
        body=wire.ItemBody(content=text),
        attachments=attachments,
        mentions=mentions,
        reactions=reactions,
        webUrl=f"https://teams.microsoft.com/l/message/{conversation.graph_id}/{activity.id}",
    )


def message_resource(world: MicrosoftWorld, conversation: ConversationRecord, message: str) -> str:
    """The `resource` of a message's change notification, as the page shows it: `chats('{id}')/messages('{id}')`, and
    in a channel `teams('{id}')/channels('{id}')/messages('{id}')`
    (https://learn.microsoft.com/en-us/graph/teams-changenotifications-chatmessage)."""
    team = world.team(conversation.team_id) if conversation.team_id is not None else None
    if team is not None and conversation.type is wire.ConversationType.CHANNEL:
        return f"teams('{team.id}')/channels('{conversation.graph_id}')/messages('{message}')"
    return f"chats('{conversation.graph_id}')/messages('{message}')"


def _quoted(text: str) -> str:
    return text.replace("''", "'")


class TeamsGraph:
    def __init__(self, world: MicrosoftWorld, clock: Clock) -> None:
        self._world = world
        self._clock = clock

    # ------------------------------------------------------------------ paging

    @staticmethod
    def _bounds(request: Request, default: int, most: int) -> tuple[int, int]:
        top = query(request, "$top")
        if top is not None and (not top.isdigit() or int(top) < 1):
            raise NotServed(f"$top={top}: the page names 1 and up, and no answer to anything else")
        size = min(int(top), most) if top else default
        if top and int(top) > most:
            raise NotServed(f"$top={top}: past the documented most of {most}, whose answer is not documented")
        skip = query(request, "$skiptoken")
        offset = 0
        if skip:
            try:
                offset = int(base64.urlsafe_b64decode(skip + "=" * (-len(skip) % 4)).decode())
            except (binascii.Error, ValueError) as e:
                raise bad_request("The $skiptoken is not valid.") from e
        return size, offset

    def _page(
        self,
        request: Request,
        items: list[wire.M],
        context: str,
        *,
        default: int = PAGE_DEFAULT,
        most: int = PAGE_MAX,
        keep: frozenset[str] = frozenset(),
        unselected: list[str] | None = None,
    ) -> Response:
        size, offset = self._bounds(request, default, most)
        page = items[offset : offset + size]
        following: str | None = None
        if offset + size < len(items):
            kept = [
                f"{k}={request.query_params[k]}" for k in ("$select", "$expand", "$filter") if k in request.query_params
            ]
            skip = base64.urlsafe_b64encode(str(offset + size).encode()).decode().rstrip("=")
            following = f"{GRAPH}{request.url.path.removeprefix('/v1.0')}?{'&'.join([*kept, f'$top={size}', f'$skiptoken={skip}'])}"
        body = "{" + f'"@odata.context":{json.dumps(context)},"value":[' + ",".join(wire.dump(i) for i in page) + "]"
        body += f',"@odata.nextLink":{json.dumps(following)}' + "}" if following else "}"
        return Response(wire.select_page(body, self._fields(request) or unselected, keep=keep), media_type=GRAPH_JSON)

    @staticmethod
    def _fields(request: Request) -> list[str] | None:
        return [f for f in (query(request, "$select") or "").split(",") if f] or None

    def _one(
        self, request: Request, entity: wire.Aliased, context: str, unselected: list[str] | None = None
    ) -> Response:
        """`unselected`: the properties answered when the request selects none, where Graph has a default set."""
        return Response(
            wire.select(wire.with_context(wire.dump(entity), context), self._fields(request) or unselected),
            media_type=GRAPH_JSON,
        )

    @staticmethod
    def _refuse_options(request: Request, allowed: set[str]) -> None:
        for option in ("$filter", "$orderby", "$search", "$expand", "$count"):
            if option in request.query_params and option not in allowed:
                raise NotServed(f"the query option {option} here")

    # ------------------------------------------------------------------ users

    def _user(self, key: str) -> UserRecord:
        found = self._world.user_by(key)
        if found is None:
            raise GraphRefusal(
                404,
                "Request_ResourceNotFound",
                f"Resource '{key}' does not exist or one of its queried reference-property objects are not present.",
            )
        return found

    def _filter_users(self, clause: str) -> list[UserRecord]:
        users = self._world.users()
        equal = re.fullmatch(r"\s*(mail|userPrincipalName|displayName|id)\s+eq\s+'((?:[^']|'')*)'\s*", clause)
        if equal is not None:
            field, value = equal.group(1), _quoted(equal.group(2)).lower()
            return [u for u in users if (getattr(u.user, field) or "").lower() == value]
        starts = re.fullmatch(
            r"\s*startswith\(\s*(displayName|mail|userPrincipalName)\s*,\s*'((?:[^']|'')*)'\s*\)\s*", clause
        )
        if starts is not None:
            field, value = starts.group(1), _quoted(starts.group(2)).lower()
            return [u for u in users if (getattr(u.user, field) or "").lower().startswith(value)]
        raise NotServed(f"the $filter clause {clause!r}")

    async def users(self, request: Request, parts: list[str]) -> Response:
        claims = graph_caller(request, self._world)
        if parts[0] == "me":
            if claims.oid is None:
                raise NotServed("/me with no signed-in user: Graph documents no answer to an application")
            parts = ["users", claims.oid, *parts[1:]]
        if request.method != "GET":
            raise NotServed(f"{request.method} on a user")
        if parts[2:] == ["joinedTeams"]:
            return self._joined_teams(request, self._user(parts[1]))
        if len(parts) == 1:
            self._refuse_options(request, {"$filter", "$count"})
            clause = query(request, "$filter")
            found = self._filter_users(clause) if clause else self._world.users()
            self._world.saw(user_ref("all"), Operation.SEARCH)
            return self._page(
                request,
                [u.user for u in found],
                f"{GRAPH}/$metadata#users",
                default=100,
                most=USERS_PAGE_MAX,
                unselected=wire.USER_DEFAULT_FIELDS,
            )
        user = self._user(parts[1])
        if len(parts) == 2:
            self._refuse_options(request, set())
            self._world.saw(user_ref(user.user.id), Operation.READ)
            return self._one(
                request, user.user, f"{GRAPH}/$metadata#users/$entity", unselected=wire.USER_DEFAULT_FIELDS
            )
        if parts[2:] == ["presence"]:
            self._world.saw(user_ref(user.user.id), Operation.READ)
            return self._one(
                request, self.presence(user), f"{GRAPH}/$metadata#users('{user.user.id}')/presence/$entity"
            )
        if parts[2:] == ["mailboxSettings"]:
            self._world.saw(user_ref(user.user.id), Operation.READ)
            settings = wire.MailboxSettings(
                automaticRepliesSetting=self._replies(user), timeZone=user.time_zone or "UTC"
            )
            return self._one(request, settings, f"{GRAPH}/$metadata#users('{user.user.id}')/mailboxSettings")
        if parts[2:] == ["mailboxSettings", "timeZone"]:
            self._world.saw(user_ref(user.user.id), Operation.READ)
            context = f"{GRAPH}/$metadata#users('{user.user.id}')/mailboxSettings/timeZone"
            return self._one(request, wire.PropertyValue(value=user.time_zone or "UTC"), context)
        if parts[2:] == ["mailboxSettings", "automaticRepliesSetting"]:
            self._world.saw(user_ref(user.user.id), Operation.READ)
            context = f"{GRAPH}/$metadata#users('{user.user.id}')/mailboxSettings/automaticRepliesSetting"
            return self._one(request, self._replies(user), context)
        if parts[2:] == ["chats"]:
            if claims.oid is not None and claims.oid != user.user.id:
                raise NotServed(
                    "a signed-in user's token listing another user's chats: chat-list serves that to application "
                    "permission only, and Graph's answer to a user is not documented or recorded"
                )
            chats = [
                self._chat(c)
                for c in self._world.conversations()
                if c.type is not wire.ConversationType.CHANNEL and user.user.id in c.members
            ]
            return self._page(request, chats, f"{GRAPH}/$metadata#users('{user.user.id}')/chats")
        raise NotServed(f"the segment '{'/'.join(parts[2:])}'")

    # ------------------------------------------------------------------ presence and automatic replies

    def presence(self, user: UserRecord) -> wire.Presence:
        """Out of office while an absence of theirs lasts, with their automatic reply; available otherwise."""
        now = self._clock.now()
        away = self._world.away(user, now)
        if away is None or not away[0] <= now < away[1]:
            return wire.Presence(
                id=user.user.id,
                availability="Available",
                activity="Available",
                outOfOfficeSettings=wire.OutOfOfficeSettings(isOutOfOffice=False),
            )
        return wire.Presence(
            id=user.user.id,
            availability="Away",
            activity="OutOfOffice",
            outOfOfficeSettings=wire.OutOfOfficeSettings(message=_reply_text(user, away), isOutOfOffice=True),
        )

    def _replies(self, user: UserRecord) -> wire.AutomaticRepliesSetting:
        """Scheduled over the absence that lasts now, or the next one known; disabled when none is."""
        away = self._world.away(user, self._clock.now())
        if away is None:
            return wire.AutomaticRepliesSetting(status="disabled")
        message = _reply_text(user, away)
        return wire.AutomaticRepliesSetting(
            status="scheduled",
            scheduledStartDateTime=wire.DateTimeTimeZone(dateTime=_mailbox_time(away[0])),
            scheduledEndDateTime=wire.DateTimeTimeZone(dateTime=_mailbox_time(away[1])),
            internalReplyMessage=message,
            externalReplyMessage=message,
        )

    async def communications(self, request: Request, parts: list[str]) -> Response:
        """`GET /communications/presences/{id}` and `POST /communications/getPresencesByUserId`."""
        if request.method == "GET" and len(parts) == 3 and parts[1] == "presences":
            user = self._user(parts[2])
            self._world.saw(user_ref(user.user.id), Operation.READ)
            return self._one(request, self.presence(user), f"{GRAPH}/$metadata#communications/presences/$entity")
        if request.method == "POST" and parts[1:] == ["getPresencesByUserId"]:
            try:
                asked = wire.read(wire.PresencesByUserId, await request.body())
            except wire.Unreadable as e:
                raise NotServed(
                    f"a request body that cannot be read ({e.message}): Graph's answer is not recorded"
                ) from e
            found = [self.presence(self._user(i)) for i in asked.ids]
            return self._page(request, found, f"{GRAPH}/$metadata#Collection(microsoft.graph.presence)")
        raise NotServed(f"the segment '{'/'.join(parts)}'")

    # ------------------------------------------------------------------ teams and channels

    def _team(self, key: str) -> TeamRecord:
        found = self._world.team(key)
        if found is None:
            raise GraphRefusal(404, "NotFound", f"No team found with Group Id {key}")
        return found

    def _channel(self, team: TeamRecord, key: str) -> ConversationRecord:
        found = next((c for c in self._world.channels_of(team.id) if c.graph_id == key), None)
        if found is None:
            raise GraphRefusal(404, "NotFound", f"Channel {key} was not found in team {team.id}.")
        return found

    def _graph_channel(self, channel: ConversationRecord) -> wire.GraphChannel:
        return wire.GraphChannel(
            id=channel.graph_id,
            displayName=channel.display_name or "General",
            description=channel.description,
            membershipType="private" if channel.private else "standard",
            isArchived=channel.archived,
            createdDateTime=channel.created,
            webUrl=f"https://teams.microsoft.com/l/channel/{channel.graph_id}",
            tenantId=channel.tenant_id,
        )

    async def teams(self, request: Request, parts: list[str]) -> Response:
        if len(parts) < 2:
            raise NotServed("listing teams")
        team = self._team(parts[1])
        rest = parts[2:]
        if not rest and request.method == "GET":
            self._world.saw(team_ref(team.id), Operation.READ)
            answer = wire.GraphTeam(
                id=team.id,
                displayName=team.display_name,
                internalId=team.general_channel_id,
                webUrl=f"https://teams.microsoft.com/l/team/{team.general_channel_id}",
            )
            return self._one(request, answer, f"{GRAPH}/$metadata#teams/$entity")
        if rest == ["members"]:
            return self._members(request, team.members, team.tenant_id, f"teams('{team.id}')/members")
        if rest == ["primaryChannel"]:
            self._refuse_options(request, set())
            general = self._world.conversation(team.general_channel_id)
            if general is None:
                raise NotServed("the primary channel of a team whose General channel the world does not hold")
            self._world.saw(conversation_ref(general.id), Operation.READ)
            return self._one(
                request, self._graph_channel(general), f"{GRAPH}/$metadata#teams('{team.id}')/primaryChannel/$entity"
            )
        if rest[:1] != ["channels"]:
            raise NotServed(f"the segment '{'/'.join(rest)}'")
        if len(rest) == 1:
            self._refuse_options(request, {"$filter"})
            channels = self._world.channels_of(team.id)
            clause = query(request, "$filter")
            if clause:
                equal = re.fullmatch(r"\s*displayName\s+eq\s+'((?:[^']|'')*)'\s*", clause)
                if equal is None:
                    raise NotServed(f"the $filter clause {clause!r}")
                channels = [c for c in channels if (c.display_name or "General") == _quoted(equal.group(1))]
            self._world.saw(team_ref(team.id), Operation.SEARCH)
            return self._page(
                request,
                [self._graph_channel(c) for c in channels],
                f"{GRAPH}/$metadata#teams('{team.id}')/channels",
                default=100,
                most=999,
            )
        channel = self._channel(team, rest[1])
        if len(rest) == 2:
            self._world.saw(conversation_ref(channel.id), Operation.READ)
            return self._one(
                request, self._graph_channel(channel), f"{GRAPH}/$metadata#teams('{team.id}')/channels/$entity"
            )
        if rest[2:] == ["members"]:
            return self._members(
                request,
                channel.members,
                channel.tenant_id,
                f"teams('{team.id}')/channels('{channel.graph_id}')/members",
            )
        if rest[2] == "messages":
            return await self._messages(
                request, channel, rest[3:], f"teams('{team.id}')/channels('{channel.graph_id}')/messages"
            )
        raise NotServed(f"the segment '{'/'.join(rest[2:])}'")

    def _members(self, request: Request, members: list[str], tenant: str, context: str) -> Response:
        found: list[wire.ConversationMember] = []
        for oid in members:
            user = self._world.user(oid)
            if user is None:
                continue
            found.append(
                wire.ConversationMember(
                    id=f"MCMjMSMj{oid}",
                    displayName=user.user.displayName,
                    userId=oid,
                    email=user.user.mail,
                    tenantId=tenant,
                )
            )
        return self._page(request, found, f"{GRAPH}/$metadata#{context}", default=100, most=999)

    # ------------------------------------------------------------------ chats

    def _chat(self, conversation: ConversationRecord) -> wire.GraphChat:
        kind = "oneOnOne" if conversation.type is wire.ConversationType.PERSONAL else "group"
        return wire.GraphChat(
            id=conversation.graph_id,
            topic=conversation.display_name,
            chatType=kind,
            createdDateTime=conversation.created,
            lastUpdatedDateTime=conversation.created,
            tenantId=conversation.tenant_id,
            webUrl=f"https://teams.microsoft.com/l/chat/{conversation.graph_id}/0",
        )

    async def chats(self, request: Request, parts: list[str]) -> Response:
        claims = graph_caller(request, self._world)
        if len(parts) == 1 and request.method == "POST":
            return await self._create_chat(request, claims)
        if len(parts) == 1:
            if claims.oid is None:
                raise NotServed(
                    "GET /chats with no signed-in user: Graph lists a signed-in user's chats, and does not document "
                    "its answer to an application"
                )
            mine = [
                self._chat(c)
                for c in self._world.conversations()
                if c.type is not wire.ConversationType.CHANNEL and claims.oid in c.members
            ]
            return self._page(request, mine, f"{GRAPH}/$metadata#chats")
        chat = self._world.conversation_by_graph_id(parts[1])
        if chat is None or chat.type is wire.ConversationType.CHANNEL:
            raise GraphRefusal(404, "NotFound", f"Chat {parts[1]} was not found.")
        rest = parts[2:]
        if not rest:
            self._world.saw(conversation_ref(chat.id), Operation.READ)
            return self._one(request, self._chat(chat), f"{GRAPH}/$metadata#chats/$entity")
        if rest == ["members"]:
            return self._members(request, chat.members, chat.tenant_id, f"chats('{chat.graph_id}')/members")
        if rest[0] == "messages":
            return await self._messages(request, chat, rest[1:], f"chats('{chat.graph_id}')/messages")
        raise NotServed(f"the segment '{'/'.join(rest)}'")

    # ------------------------------------------------------------------ messages

    async def _messages(
        self, request: Request, conversation: ConversationRecord, rest: list[str], context: str
    ) -> Response:
        channel = conversation.type is wire.ConversationType.CHANNEL
        every = self._world.messages(conversation.id)
        roots = [m for m in every if not channel or m.replyToId is None]
        if request.method == "POST" and rest[-1:] in (["setReaction"], ["unsetReaction"]):
            return await self._react(request, conversation, rest, every)
        if request.method == "POST":
            return await self._post(request, conversation, rest, every, context)
        if rest in (["delta"], ["delta()"]):
            return self._delta(request, conversation, context)

        def modified(m: wire.Activity) -> str:
            return m.localTimestamp or m.timestamp

        def replies_of(root: str) -> list[wire.ChatMessage]:
            """Newest first, as the documented example answer of chatmessage-list-replies lists them."""
            replies = sorted(
                reversed([m for m in every if m.replyToId == root]), key=lambda m: m.timestamp, reverse=True
            )
            return [chat_message(self._world, conversation, m) for m in replies]

        def latest(m: wire.Activity) -> str:
            """A channel message by its whole reply chain's last change (channel-list-messages), a chat's by its own
            `lastModifiedDateTime`, the default chat-list-messages documents; newest first either way."""
            if not channel:
                return modified(m)
            return max([modified(m), *(modified(r) for r in every if r.replyToId == m.id)])

        if not rest:
            self._refuse_options(request, {"$expand"} if channel else set())
            expand = query(request, "$expand")
            if expand is not None and expand != "replies":
                raise NotServed(f"$expand={expand}")
            found = []
            for m in sorted(reversed(roots), key=latest, reverse=True):
                message = chat_message(self._world, conversation, m)
                if expand == "replies":
                    message = message.model_copy(
                        update={
                            "replies": replies_of(m.id),
                            "replies_context": f"{GRAPH}/$metadata#{context}('{m.id}')/replies",
                        }
                    )
                found.append(message)
            self._world.saw(conversation_ref(conversation.id), Operation.READ)
            return self._page(request, found, f"{GRAPH}/$metadata#{context}")
        root = next((m for m in every if m.id == rest[0]), None)
        if root is None:
            raise not_found(rest[0])
        if len(rest) == 1:
            self._world.saw(conversation_ref(conversation.id), Operation.READ)
            return self._one(
                request, chat_message(self._world, conversation, root), f"{GRAPH}/$metadata#{context}/$entity"
            )
        if rest[1:] == ["replies"] and channel:
            self._refuse_options(request, set())
            self._world.saw(conversation_ref(conversation.id), Operation.READ)
            return self._page(request, replies_of(root.id), f"{GRAPH}/$metadata#{context}('{root.id}')/replies")
        raise NotServed(f"the segment '{'/'.join(rest[1:])}'")

    # ------------------------------------------------------------------ joined teams

    def _joined_teams(self, request: Request, user: UserRecord) -> Response:
        """`joinedTeams`: the teams the user is a direct member of, with what the page says is populated
        (user-list-joinedteams); it takes no OData query parameter."""
        for option in request.query_params:
            raise NotServed(f"the query option {option} on joinedTeams: the page says it supports none")
        teams = [
            wire.JoinedTeam(id=t.id, displayName=t.display_name, tenantId=t.tenant_id)
            for t in self._world.teams()
            if user.user.id in t.members
        ]
        self._world.saw(user_ref(user.user.id), Operation.READ)
        return self._page(request, teams, f"{GRAPH}/$metadata#teams")

    # ------------------------------------------------------------------ chats, created

    def _member_user(self, member: wire.PostedMember) -> UserRecord:
        bound = re.fullmatch(r".*/users(?:\('([^']+)'\)|/([^/]+))", member.user_bind)
        if bound is None:
            raise NotServed(f"a member bound as {member.user_bind!r}: only a user of the tenant by id is held")
        found = self._world.user_by(bound.group(1) or bound.group(2))
        if found is None:
            raise NotServed(f"a chat member {bound.group(1) or bound.group(2)!r}, who is no user of the tenant")
        return found

    async def _create_chat(self, request: Request, claims: wire.Claims) -> Response:
        """`POST /chats`: every participant, the caller included, is listed with the role `owner`; a one-on-one chat
        between two people that exists is returned, not made again (chat-post)."""
        if claims.oid is None:
            raise NotServed("POST /chats with no signed-in user: chat-post documents delegated permissions only")
        try:
            asked = wire.read(wire.PostedChat, await request.body())
        except wire.Unreadable as e:
            raise NotServed(
                f"a request body that cannot be read ({e.message}): Graph's answer is not documented"
            ) from e
        if asked.model_extra:
            raise NotServed(
                f"the chat properties {', '.join(sorted(asked.model_extra))}: they would not be kept as sent"
            )
        for member in asked.members:
            if member.model_extra:
                raise NotServed(f"the member properties {', '.join(sorted(member.model_extra))}")
            if member.odata_type.lower() != "#microsoft.graph.aadUserConversationMember".lower():
                raise NotServed(f"a member of the type {member.odata_type!r}: only aadUserConversationMember is held")
            if member.roles != ["owner"]:
                raise NotServed(
                    f"the member roles {member.roles}: only owner is held, as no guest user is in the tenant"
                )
        people = list(dict.fromkeys(self._member_user(m).user.id for m in asked.members))
        if len(people) != len(asked.members):
            raise NotServed("a chat naming one user twice: Graph's answer is not documented")
        if claims.oid not in people:
            raise NotServed(
                "a chat that leaves out the user making it: the page requires them in members, and no answer"
            )
        tenant = self._user(claims.oid).tenant_id
        if asked.chatType == "oneOnOne":
            if len(people) != 2 or asked.topic is not None:
                raise NotServed(
                    "a oneOnOne chat of other than two members, or with a topic: Graph's answer is not documented"
                )
            existing = next(
                (
                    c
                    for c in self._world.conversations()
                    if c.type is wire.ConversationType.PERSONAL and sorted(c.members) == sorted(people)
                ),
                None,
            )
            if existing is None:
                chat_id = "19:" + "_".join(sorted(people)) + "@unq.gbl.spaces"
                existing = self._new_chat(chat_id, wire.ConversationType.PERSONAL, None, people, tenant)
        elif asked.chatType == "group":
            if len(people) < 3:
                raise NotServed("a group chat of fewer than three people: Graph's answer is not documented")
            chat_id = f"19:{derived_uuid('chat', str(self._world.next_seq())).replace('-', '')}@thread.v2"
            existing = self._new_chat(chat_id, wire.ConversationType.GROUP_CHAT, asked.topic, people, tenant)
        else:
            raise NotServed(f"the chatType {asked.chatType!r}: chat-post names group and oneOnOne")
        return Response(
            wire.with_context(wire.dump(self._chat(existing)), f"{GRAPH}/$metadata#chats/$entity"),
            status_code=201,
            media_type=GRAPH_JSON,
        )

    def _new_chat(
        self, chat_id: str, kind: wire.ConversationType, topic: str | None, people: list[str], tenant: str
    ) -> ConversationRecord:
        made = ConversationRecord(
            id=chat_id,
            graph_id=chat_id,
            type=kind,
            tenant_id=tenant,
            display_name=topic,
            members=people,
            bot_installed=False,
            created=graph_time(self._clock.now()),
        )
        self._world.write_conversation(made, operation=Operation.CREATE, actor=Actor.AGENT)
        return made

    # ------------------------------------------------------------------ messages, posted

    async def _react(
        self, request: Request, conversation: ConversationRecord, rest: list[str], every: list[wire.Activity]
    ) -> Response:
        """The signed-in user's reaction set on, or taken off, a message or a channel message's reply
        (chatmessage-setreaction, chatmessage-unsetreaction): 204, and the message lists it."""
        channel = conversation.type is wire.ConversationType.CHANNEL
        target = rest[:-1]
        if len(target) == 3 and target[1] == "replies" and channel:
            found = next((m for m in every if m.id == target[2] and m.replyToId == target[0]), None)
        elif len(target) == 1:
            found = next((m for m in every if m.id == target[0]), None)
        else:
            raise NotServed(f"POST on '{'/'.join(rest)}'")
        if found is None:
            raise not_found(target[-1])
        claims = graph_caller(request, self._world)
        if claims.oid is None:
            raise NotServed(
                f"{rest[-1]} with no signed-in user: its page lists application permissions as not supported, and "
                "documents no answer"
            )
        user = self._user(claims.oid)
        try:
            asked = wire.read(wire.SetReaction, await request.body())
        except wire.Unreadable as e:
            raise NotServed(
                f"a request body that cannot be read ({e.message}): Graph's answer is not documented"
            ) from e
        entity = reaction_ref(found.id, user.user.id, asked.reactionType)
        if rest[-1] == "setReaction":
            self._world.write(
                entity,
                wire.Reaction(type=asked.reactionType),
                operation=Operation.UPDATE if self._world.store.get(entity) is not None else Operation.CREATE,
                actor=Actor.AGENT,
                parent=reactions_of(found.id),
                after=RecordSnapshot(resource="reaction", text=asked.reactionType),
            )
        elif self._world.store.get(entity) is not None:
            self._world.remove(entity, actor=Actor.AGENT, parent=reactions_of(found.id))
        return Response(status_code=204)

    async def _post(
        self,
        request: Request,
        conversation: ConversationRecord,
        rest: list[str],
        every: list[wire.Activity],
        context: str,
    ) -> Response:
        """A message to a chat or a channel, or a reply to a channel message, from the signed-in user, kept as sent
        (chatmessage-post, chatmessage-post-replies)."""
        channel = conversation.type is wire.ConversationType.CHANNEL
        claims = graph_caller(request, self._world)
        root: str | None = None
        if rest:
            found = next((m for m in every if m.id == rest[0]), None)
            if found is None:
                raise not_found(rest[0])
            if rest[1:] != ["replies"] or not channel:
                raise NotServed(f"POST on '{'/'.join(rest)}'")
            if found.replyToId is not None:
                raise NotServed("a reply to a reply: Graph's answer is not documented")
            root = found.id
        if claims.oid is None:
            raise NotServed(
                "a message posted with no signed-in user: chatmessage-post documents application permissions "
                "for migration only"
            )
        user = self._user(claims.oid)
        if conversation.archived:
            raise NotServed(
                "a message posted to an archived channel: channel-archive says users can't send new messages to it, "
                "and documents no answer"
            )
        if user.user.id not in conversation.members:
            raise NotServed("a message posted where the user is no member: Graph's answer is not documented")
        try:
            asked = wire.read(wire.PostedChatMessage, await request.body())
        except wire.Unreadable as e:
            raise NotServed(
                f"a request body that cannot be read ({e.message}): Graph's answer is not documented"
            ) from e
        posted = self._kept(asked)
        activity = wire.Activity(
            type=wire.ActivityType.MESSAGE,
            id=self._world.next_activity_id(self._clock),
            timestamp=graph_time(self._clock.now()),
            serviceUrl=SERVICE_URL,
            sender=wire.ChannelAccount(id=user.mri, name=user.user.displayName, aadObjectId=user.user.id),
            conversation=wire.ConversationAccount(
                id=conversation.id,
                conversationType=conversation.type,
                tenantId=conversation.tenant_id,
                isGroup=conversation.type is not wire.ConversationType.PERSONAL,
            ),
            recipient=wire.ChannelAccount(id=conversation.id),
            text=posted.body.content,
            attachments=[
                wire.Attachment(
                    contentType=a.contentType,
                    content=json.loads(a.content),
                    id=a.id,
                    name=a.name,
                    contentUrl=a.contentUrl,
                )
                for a in posted.attachments
                if a.contentType == wire.ADAPTIVE_CARD and a.content is not None
            ]
            or None,
            replyToId=root,
            graph=posted,
        )
        self._world.write(
            message_ref(activity.id),
            activity,
            operation=Operation.CREATE,
            actor=Actor.AGENT,
            parent=conversation.id,
            after=agent_snapshot(self._world, conversation, activity, user.user.id),
        )
        await notify(
            self._world,
            self._clock,
            conversation_watch(conversation.id),
            change="created",
            odata_type="#Microsoft.Graph.chatMessage",
            resource=message_resource(self._world, conversation, activity.id),
            item=activity.id,
        )
        where = f"{context}('{root}')/replies" if root is not None else context
        return Response(
            wire.with_context(
                wire.dump(chat_message(self._world, conversation, activity)), f"{GRAPH}/$metadata#{where}/$entity"
            ),
            status_code=201,
            media_type=GRAPH_JSON,
        )

    # ------------------------------------------------------------------ messages, delta

    @staticmethod
    def _delta_token(*numbers: int) -> str:
        return base64.urlsafe_b64encode("|".join(str(n) for n in numbers).encode()).decode().rstrip("=")

    @staticmethod
    def _delta_numbers(token: str) -> tuple[int, int, int]:
        try:
            since, offset, size = (
                int(n) for n in base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode().split("|")
            )
        except (binascii.Error, ValueError, UnicodeDecodeError) as e:
            raise bad_request("The delta or skip token is not valid.") from e
        return since, offset, size

    def _delta(self, request: Request, conversation: ConversationRecord, context: str) -> Response:
        """`messages/delta`: every message, paged by `$skiptoken` to a `@odata.deltaLink`, then the messages posted
        or changed since; a channel's replies are left to the replies operations (chatmessage-delta)."""
        for option in request.query_params:
            if option not in ("$top", "$skiptoken", "$deltatoken"):
                raise NotServed(f"{option} on a message delta: only $top and the state tokens are served")
        channel = conversation.type is wire.ConversationType.CHANNEL
        token = query(request, "$skiptoken") or query(request, "$deltatoken")
        top = query(request, "$top")
        if token:
            since, offset, size = self._delta_numbers(token)
        else:
            if top is not None and (not top.isdigit() or not 1 <= int(top) <= PAGE_MAX):
                raise NotServed(f"$top={top}: the page names an upper limit of {PAGE_MAX}, and no answer to more")
            since, offset, size = 0, 0, int(top) if top else PAGE_DEFAULT
        changed = sorted(
            (seq, m)
            for seq, m in self._world.message_versions(conversation.id)
            if seq > since and (not channel or m.replyToId is None)
        )
        page = changed[offset : offset + size]
        link = f"{GRAPH}{re.sub(r'/delta(\(\))?$', '/delta', request.url.path.removeprefix('/v1.0'))}"
        if offset + size < len(changed):
            closing = (
                f'"@odata.nextLink":{json.dumps(f"{link}?$skiptoken={self._delta_token(since, offset + size, size)}")}'
            )
        else:
            closing = f'"@odata.deltaLink":{json.dumps(f"{link}?$deltatoken={self._delta_token(self._world.store.head(), 0, size)}")}'
        body = (
            "{"
            + f'"@odata.context":{json.dumps(f"{GRAPH}/$metadata#Collection(microsoft.graph.chatMessage)")},'
            + closing
            + ',"value":['
            + ",".join(wire.dump(chat_message(self._world, conversation, m)) for _, m in page)
            + "]}"
        )
        del context
        self._world.saw(conversation_ref(conversation.id), Operation.READ)
        return Response(body, media_type=GRAPH_JSON)

    @staticmethod
    def _kept(asked: wire.PostedChatMessage) -> wire.GraphPosted:
        """What a posted message carries, as sent; a property this provider would not keep is refused by name."""
        if asked.model_extra:
            raise NotServed(
                f"the message properties {', '.join(sorted(asked.model_extra))}: they would not be kept as sent"
            )
        if asked.body.contentType not in ("text", "html"):
            raise NotServed(f"the body content type {asked.body.contentType!r}: chatMessage names text and html")
        if asked.importance not in ("normal", "high", "urgent"):
            raise NotServed(f"the importance {asked.importance!r}: chatMessage names normal, high and urgent")
        for item in asked.attachments:
            if item.model_extra:
                raise NotServed(f"the attachment properties {', '.join(sorted(item.model_extra))}")
            if item.contentType == wire.ADAPTIVE_CARD and item.content is not None:
                try:
                    json.loads(item.content)
                except ValueError as e:
                    raise NotServed(
                        "an Adaptive Card attachment whose content is not JSON: Graph's answer is not documented"
                    ) from e
        mentions: list[wire.ChatMessageMention] = []
        for mention in asked.mentions:
            if mention.model_extra or mention.mentioned.model_extra:
                raise NotServed("a mention of other than a user or an application")
            who = mention.mentioned.user or mention.mentioned.application
            if who is None or who.model_extra:
                raise NotServed("a mention naming neither a user nor an application")
            identity = wire.Identity(id=who.id, displayName=who.displayName, userIdentityType=who.userIdentityType)
            mentions.append(
                wire.ChatMessageMention(
                    id=mention.id,
                    mentionText=mention.mentionText,
                    mentioned=wire.MentionedIdentity(
                        user=identity if mention.mentioned.user is not None else None,
                        application=identity if mention.mentioned.user is None else None,
                    ),
                )
            )
        return wire.GraphPosted(
            body=wire.ItemBody(contentType=asked.body.contentType, content=asked.body.content),  # type: ignore[arg-type]
            subject=asked.subject,
            importance=asked.importance,  # type: ignore[arg-type]
            attachments=[
                wire.ChatMessageAttachment(
                    id=a.id, contentType=a.contentType, content=a.content, contentUrl=a.contentUrl, name=a.name
                )
                for a in asked.attachments
            ],
            mentions=mentions,
        )


def _mailbox_time(at: datetime) -> str:
    """A `dateTimeTimeZone`'s `dateTime`: local to its `timeZone` (UTC here), seven digits of fraction."""
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.0000000")


def _reply_text(user: UserRecord, away: tuple[datetime, datetime, AwayRecord]) -> str:
    """The automatic reply a person away set: the reason the scenario gives, as written, and nothing composed around
    it (Minutehand keeps data as sent); empty when none is given."""
    del user
    return away[2].reason or ""
