"""The Bot Framework connector a Teams bot sends to, at the `serviceUrl` every pushed activity names
(`https://smba.trafficmanager.net/teams/`; any region segment is answered the same).

| Route (under `/{region}/v3`) | What it does |
|---|---|
| `POST /conversations` | Proactive 1:1 with a user of the tenant the bot is installed for |
| `POST /conversations/{id}/activities` | Send; a `;messageid=<root>` id, or `replyToId` in a channel, threads it |
| `POST /conversations/{id}/activities/{activityId}` | Reply to an activity |
| `PUT /conversations/{id}/activities/{activityId}` | Update the bot's own activity |
| `DELETE /conversations/{id}/activities/{activityId}` | Delete the bot's own activity |
| `GET /conversations/{id}/members`, `/pagedmembers`, `/members/{member}` | The conversation's roster |
| `GET /teams/{team}`, `/teams/{team}/conversations` | A team's details and channels |

Minutehand does not enforce credentials: any bearer token, or none, is accepted, and the bot calling is the app
the token names or else the world's own bot. A bot not installed in the conversation is refused 403, an unknown
conversation 404. Activities are stored whole: an Adaptive Card stays
the JSON the bot sent (`cards.cards_of` lists its inputs and actions).
"""

from __future__ import annotations

from pydantic import JsonValue
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route, Router

from minutehand.adapters.providers.microsoft import cards, tokens, wire
from minutehand.adapters.providers.microsoft.common import JSON, bearer, query
from minutehand.adapters.providers.microsoft.state import (
    SERVICE_URL,
    AppRecord,
    ConversationRecord,
    MicrosoftWorld,
    UserRecord,
    bot_mri,
    conversation_ref,
    graph_time,
    message_ref,
)
from minutehand.domain.errors import Asked, NotServed, Rendered, ServiceRefusal
from minutehand.domain.world import Actor, MessageSnapshot, Operation
from minutehand.ports.clock import Clock
from minutehand.ports.store import Store

# Teams' documented limits: a message of about 100 KB counted as UTF-16, and member pages of 50 to 500, 200 by default
# (bots/build-conversational-capability, bots/how-to/get-teams-context on learn.microsoft.com).
MAX_ACTIVITY_UTF16_BYTES = 100 * 1024
PAGE_DEFAULT = 200
PAGE_MIN = 50
PAGE_MAX = 500


class ConnectorRefusal(ServiceRefusal):
    """The Bot Framework connector refused a call, in its `{"error": {"code", "message"}}`."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message

    def render(self, asked: Asked) -> Rendered:
        body = wire.ConnectorError(error=wire.ConnectorErrorBody(code=self.code, message=self.message))
        return Rendered(status=self.status, content_type=JSON, body=wire.dump(body).encode())


def _refused(refusal: ConnectorRefusal) -> Response:
    body = wire.ConnectorError(error=wire.ConnectorErrorBody(code=refusal.code, message=refusal.message))
    return Response(wire.dump(body), status_code=refusal.status, media_type=JSON)


def split_conversation(conversation: str) -> tuple[str, str | None]:
    """A connector conversation id and the thread root its `;messageid=` suffix names, if any."""
    base, _, rest = conversation.partition(";messageid=")
    return base, rest or None


def snapshot(
    world: MicrosoftWorld, conversation: ConversationRecord, activity: wire.Activity, author: str | None
) -> MessageSnapshot:
    """A person's message as the checks read it: who it reaches is every human member but its author."""
    return _snapshot(conversation, activity, _emails(world, conversation, set(conversation.members), author))


def agent_snapshot(
    world: MicrosoftWorld,
    conversation: ConversationRecord,
    activity: wire.Activity,
    author: str | None,
    *,
    answering: str | None = None,
) -> MessageSnapshot:
    """The agent's message as the checks read it, addressed to whom it speaks to (`addressed`)."""
    spoken = addressed(world, conversation, activity, answering=answering)
    return _snapshot(conversation, activity, _emails(world, conversation, spoken, author))


def addressed(
    world: MicrosoftWorld, conversation: ConversationRecord, activity: wire.Activity, *, answering: str | None = None
) -> set[str]:
    """The members (object ids) the agent's message speaks to, so whom it asks. In a 1:1 or group chat, every member.
    In a channel, only the members it @-mentions (a Bot Framework `mention` entity, by the MRI or the
    `aadObjectId` it names, or a Graph `chatMessageMention` of a user, by id), the author of the reply chain's root
    it answers, and `answering`, the person whose card action it answers. A member who can read the channel and is
    none of these is not spoken to and owes it no answer. A channel or team mention is not served (a Graph mention of
    other than a user or an application is refused by name), so nothing names every member."""
    if conversation.type is not wire.ConversationType.CHANNEL:
        return set(conversation.members)
    spoken: set[str] = set()
    for mention in wire.mentions(activity):
        named = world.user_by_mri(mention.mentioned.id)
        if named is not None:
            spoken.add(named.user.id)
        elif mention.mentioned.aadObjectId is not None:
            spoken.add(mention.mentioned.aadObjectId)
    if activity.graph is not None:
        spoken |= {m.mentioned.user.id for m in activity.graph.mentions if m.mentioned.user is not None}
    if activity.replyToId is not None and activity.replyToId != activity.id:
        root = world.message(activity.replyToId)
        sender = world.user_by_mri(root[1].sender.id) if root is not None else None
        if sender is not None:
            spoken.add(sender.user.id)
    if answering is not None:
        spoken.add(answering)
    return spoken


def _emails(world: MicrosoftWorld, conversation: ConversationRecord, among: set[str], author: str | None) -> list[str]:
    """The email of each human member in `among` but the author, in the conversation's member order."""
    emails: list[str] = []
    for oid in conversation.members:
        if oid == author or oid not in among:
            continue
        user = world.user(oid)
        if user is not None and user.user.mail is not None:
            emails.append(user.user.mail)
    return emails


def _snapshot(conversation: ConversationRecord, activity: wire.Activity, emails: list[str]) -> MessageSnapshot:
    thread = activity.replyToId if conversation.type is wire.ConversationType.CHANNEL else None
    return MessageSnapshot(
        text=cards.visible_text(activity),
        channel=conversation.id,
        recipient_emails=emails,
        thread_of=thread,
        actions=cards.message_actions(activity),
    )


def member_of(user: UserRecord) -> wire.TeamsChannelAccount:
    return wire.TeamsChannelAccount(
        id=user.mri,
        name=user.user.displayName,
        aadObjectId=user.user.id,
        email=user.user.mail,
        userPrincipalName=user.user.userPrincipalName,
        givenName=user.user.givenName,
        surname=user.user.surname,
        tenantId=user.tenant_id,
    )


def bot_account(app: AppRecord) -> wire.ChannelAccount:
    return wire.ChannelAccount(id=bot_mri(app.app_id), name=app.display_name)


class Connector:
    def __init__(self, store: Store, clock: Clock) -> None:
        self._world = MicrosoftWorld(store)
        self._clock = clock

    # ------------------------------------------------------------------ lookups

    def _bot(self, request: Request) -> AppRecord:
        """The bot calling: the app its bearer token names. Minutehand does not enforce credentials: a missing,
        unreadable or foreign token, or one naming an app the world does not hold, is the world's own bot calling."""
        claims = tokens.presented(bearer(request))
        app = self._world.app(claims.appid) if claims is not None else None
        if app is None:
            app = next(iter(self._world.apps()), None)
        if app is None:
            raise NotServed("a connector call in a world with no bot registered")
        return app

    def _conversation(self, conversation: str, app: AppRecord) -> ConversationRecord:
        found = self._world.conversation(conversation)
        if found is None:
            raise ConnectorRefusal(404, "ConversationNotFound", "Conversation not found.")
        if not found.bot_installed or self._world.tenant(found.tenant_id) is None or app.tenant_id != found.tenant_id:
            raise ConnectorRefusal(403, "BotNotInConversationRoster", "The bot is not part of the conversation roster.")
        if found.type is wire.ConversationType.PERSONAL and not self._reachable(found):
            raise ConnectorRefusal(403, "BotNotInConversationRoster", "The bot is not part of the conversation roster.")
        return found

    def _reachable(self, personal: ConversationRecord) -> bool:
        """A 1:1 chat reaches its person while their account is there and enabled: a removed or disabled user's
        chat refuses the bot, as Teams does once the directory has dropped them."""
        users = [self._world.user(oid) for oid in personal.members]
        return all(u is not None and u.user.accountEnabled is not False for u in users)

    def _activity_body(self, request_body: bytes) -> wire.SentActivity:
        if len(request_body.decode("utf-8", errors="replace").encode("utf-16-le")) > MAX_ACTIVITY_UTF16_BYTES:
            raise ConnectorRefusal(413, "MessageSizeTooBig", "Message size too large.")
        try:
            return wire.read(wire.SentActivity, request_body)
        except wire.Unreadable as e:
            raise ConnectorRefusal(400, "Bad Argument", f"The activity could not be read: {e.message}.") from e

    # ------------------------------------------------------------------ send, reply

    async def send(self, request: Request) -> Response:
        return await self._answer(request, self._send)

    async def _send(self, request: Request) -> Response:
        app = self._bot(request)
        base, root = split_conversation(request.path_params["conversation"])
        conversation = self._conversation(base, app)
        sent = self._activity_body(await request.body())
        reply_to = ("activity" in request.path_params and request.path_params["activity"]) or sent.replyToId or root
        activity = self.post(app, conversation, sent, reply_to=reply_to)
        return Response(wire.dump(wire.ResourceResponse(id=activity.id)), status_code=201, media_type=JSON)

    def post(
        self, app: AppRecord, conversation: ConversationRecord, sent: wire.SentActivity, *, reply_to: str | None
    ) -> wire.Activity:
        if sent.type != wire.ActivityType.MESSAGE.value:
            raise ConnectorRefusal(
                400, "Bad Argument", f"Activity type '{sent.type}' cannot be sent to a conversation."
            )
        if not sent.text and not sent.attachments:
            raise ConnectorRefusal(400, "Bad Argument", "Activity must have text or attachments.")
        thread: str | None = None
        if reply_to is not None:
            found = self._world.message(reply_to)
            if found is None or found[0] != conversation.id:
                raise ConnectorRefusal(404, "ActivityNotFoundInConversation", "Conversation not found.")
            parent = found[1]
            thread = parent.replyToId or parent.id if conversation.type is wire.ConversationType.CHANNEL else parent.id
        activity = wire.Activity(
            type=wire.ActivityType.MESSAGE,
            id=self._world.next_activity_id(self._clock),
            timestamp=graph_time(self._clock.now()),
            serviceUrl=SERVICE_URL,
            sender=bot_account(app),
            conversation=wire.ConversationAccount(
                id=conversation.id,
                conversationType=conversation.type,
                tenantId=conversation.tenant_id,
                isGroup=conversation.type is not wire.ConversationType.PERSONAL,
            ),
            recipient=wire.ChannelAccount(id=conversation.id),
            text=sent.text,
            textFormat=sent.textFormat,
            attachments=sent.attachments,
            entities=list[wire.Mention | JsonValue](sent.entities) if sent.entities is not None else None,
            locale=sent.locale,
            replyToId=thread,
        )
        self._world.write(
            message_ref(activity.id),
            activity,
            operation=Operation.CREATE,
            actor=Actor.AGENT,
            parent=conversation.id,
            after=agent_snapshot(self._world, conversation, activity, None),
        )
        return activity

    # ------------------------------------------------------------------ update, delete

    async def update(self, request: Request) -> Response:
        return await self._answer(request, self._update)

    async def _update(self, request: Request) -> Response:
        app = self._bot(request)
        base, _ = split_conversation(request.path_params["conversation"])
        conversation = self._conversation(base, app)
        sent = self._activity_body(await request.body())
        found = self._world.message(request.path_params["activity"])
        if found is None or found[0] != conversation.id:
            raise ConnectorRefusal(404, "ActivityNotFoundInConversation", "Conversation not found.")
        current = found[1]
        if current.sender.id != bot_mri(app.app_id):
            raise ConnectorRefusal(403, "NotEnoughPermissions", "A bot can update only the activities it sent.")
        if sent.text and sent.attachments:
            raise NotServed(
                "an update carrying both text and an attachment: the connector's answer to it is not documented"
            )
        updated = current.model_copy(
            update={
                "text": sent.text if sent.text is not None else (None if sent.attachments else current.text),
                "attachments": sent.attachments if sent.attachments is not None else current.attachments,
            }
        )
        self._world.write(
            message_ref(updated.id),
            updated,
            operation=Operation.UPDATE,
            actor=Actor.AGENT,
            parent=conversation.id,
            after=agent_snapshot(self._world, conversation, updated, None),
        )
        return Response(wire.dump(wire.ResourceResponse(id=updated.id)), media_type=JSON)

    async def delete(self, request: Request) -> Response:
        return await self._answer(request, self._delete)

    async def _delete(self, request: Request) -> Response:
        app = self._bot(request)
        base, _ = split_conversation(request.path_params["conversation"])
        conversation = self._conversation(base, app)
        found = self._world.message(request.path_params["activity"])
        if found is None or found[0] != conversation.id:
            raise ConnectorRefusal(404, "ActivityNotFoundInConversation", "Conversation not found.")
        if found[1].sender.id != bot_mri(app.app_id):
            raise ConnectorRefusal(403, "NotEnoughPermissions", "A bot can delete only the activities it sent.")
        self._world.remove(
            message_ref(found[1].id),
            actor=Actor.AGENT,
            parent=conversation.id,
            before=agent_snapshot(self._world, conversation, found[1], None),
        )
        return Response(status_code=200)

    # ------------------------------------------------------------------ create conversation

    async def create(self, request: Request) -> Response:
        return await self._answer(request, self._create)

    async def _create(self, request: Request) -> Response:
        app = self._bot(request)
        try:
            asked = wire.read(wire.SentConversation, await request.body())
        except wire.Unreadable as e:
            raise ConnectorRefusal(400, "Bad Argument", f"The conversation could not be read: {e.message}.") from e
        tenant = asked.channelData.tenant.id if asked.channelData and asked.channelData.tenant else asked.tenantId
        if not tenant:
            raise ConnectorRefusal(400, "Bad Argument", "Tenant id is required to create a conversation in Teams.")
        if asked.bot is not None and asked.bot.id not in (app.app_id, bot_mri(app.app_id)):
            raise NotServed(
                "a conversation created naming another bot than the caller: the connector's answer is not documented"
            )
        if asked.isGroup or len(asked.members) != 1:
            raise ConnectorRefusal(
                400, "Bad Argument", "Only a 1:1 conversation with exactly one member can be created by a bot."
            )
        member = asked.members[0].id
        user = self._world.user_by_mri(member) or self._world.user(member)
        if user is None or user.tenant_id != tenant or app.tenant_id != tenant:
            raise NotServed(
                "a conversation with someone who is no user of the tenant: the connector's answer is not documented"
            )
        conversation = self._world.personal_with(user.user.id, tenant)
        if user.user.accountEnabled is False:
            raise ConnectorRefusal(403, "BotNotInConversationRoster", "The bot is not part of the conversation roster.")
        if conversation is None or not conversation.bot_installed:
            raise ConnectorRefusal(
                403, "ForbiddenOperationException", "The bot is not installed in the user's personal scope."
            )
        self._world.saw(conversation_ref(conversation.id), Operation.READ)
        activity_id: str | None = None
        if asked.activity is not None:
            activity_id = self.post(app, conversation, asked.activity, reply_to=None).id
        answer = wire.ConversationResourceResponse(id=conversation.id, serviceUrl=SERVICE_URL, activityId=activity_id)
        return Response(wire.dump(answer), status_code=201, media_type=JSON)

    # ------------------------------------------------------------------ members

    def _members(self, conversation: ConversationRecord) -> list[wire.TeamsChannelAccount]:
        found = (self._world.user(oid) for oid in conversation.members)
        return [member_of(u) for u in found if u is not None]

    async def members(self, request: Request) -> Response:
        return await self._answer(request, self._list_members)

    async def _list_members(self, request: Request) -> Response:
        app = self._bot(request)
        conversation = self._conversation(split_conversation(request.path_params["conversation"])[0], app)
        self._world.saw(conversation_ref(conversation.id), Operation.READ)
        body = "[" + ",".join(wire.dump(m) for m in self._members(conversation)) + "]"
        return Response(body, media_type=JSON)

    async def paged_members(self, request: Request) -> Response:
        return await self._answer(request, self._paged)

    async def _paged(self, request: Request) -> Response:
        app = self._bot(request)
        conversation = self._conversation(split_conversation(request.path_params["conversation"])[0], app)
        size_text = query(request, "pageSize")
        size = min(max(int(size_text), PAGE_MIN), PAGE_MAX) if size_text and size_text.isdigit() else PAGE_DEFAULT
        token = query(request, "continuationToken")
        everyone = self._members(conversation)
        start = 0
        if token:
            position = next((i for i, m in enumerate(everyone) if m.aadObjectId == token), None)
            if position is None:
                raise NotServed("a continuationToken the connector never gave: its answer is not documented")
            start = position
        page = everyone[start : start + size]
        following = everyone[start + size].aadObjectId if start + size < len(everyone) else None
        self._world.saw(conversation_ref(conversation.id), Operation.READ)
        return Response(wire.dump(wire.PagedMembers(members=page, continuationToken=following)), media_type=JSON)

    async def member(self, request: Request) -> Response:
        return await self._answer(request, self._member)

    async def _member(self, request: Request) -> Response:
        app = self._bot(request)
        conversation = self._conversation(split_conversation(request.path_params["conversation"])[0], app)
        wanted = request.path_params["member"]
        found = next((m for m in self._members(conversation) if wanted in (m.id, m.aadObjectId)), None)
        if found is None:
            raise NotServed("a member the conversation does not hold: the connector's answer is not documented")
        self._world.saw(conversation_ref(conversation.id), Operation.READ)
        return Response(wire.dump(found), media_type=JSON)

    # ------------------------------------------------------------------ teams

    async def team(self, request: Request) -> Response:
        return await self._answer(request, self._team)

    def _team_record(self, request: Request, app: AppRecord) -> tuple[str, ConversationRecord]:
        thread = request.path_params["team"]
        team = self._world.team_by_thread(thread) or self._world.team(thread)
        if team is None:
            raise NotServed(f"a team the world does not hold ({thread}): the connector's answer is not documented")
        general = self._conversation(team.general_channel_id, app)
        return team.id, general

    async def _team(self, request: Request) -> Response:
        app = self._bot(request)
        team_id, general = self._team_record(request, app)
        team = self._world.team(team_id)
        assert team is not None
        self._world.saw(conversation_ref(general.id), Operation.READ)
        answer = wire.TeamDetails(id=team.general_channel_id, name=team.display_name, aadGroupId=team.id)
        return Response(wire.dump(answer), media_type=JSON)

    async def team_conversations(self, request: Request) -> Response:
        return await self._answer(request, self._team_conversations)

    async def _team_conversations(self, request: Request) -> Response:
        app = self._bot(request)
        team_id, general = self._team_record(request, app)
        channels = self._world.channels_of(team_id)
        self._world.saw(conversation_ref(general.id), Operation.READ)
        answer = wire.ConversationList(
            conversations=[
                wire.ChannelSummary(id=c.id, name=None if c.id == general.id else c.display_name) for c in channels
            ]
        )
        # Written with its nulls: General's `name` is null on the wire, which `wire.dump` would drop.
        return Response(answer.model_dump_json(by_alias=True), media_type=JSON)

    # ------------------------------------------------------------------ answering

    @staticmethod
    async def _answer(request: Request, handler) -> Response:
        try:
            return await handler(request)
        except ConnectorRefusal as refusal:
            return _refused(refusal)


def connector_router(store: Store, clock: Clock) -> Router:
    api = Connector(store, clock)
    conv = "/{region}/v3/conversations"
    return Router(
        routes=[
            Route(conv, api.create, methods=["POST"]),
            Route(conv + "/{conversation}/activities", api.send, methods=["POST"]),
            Route(conv + "/{conversation}/activities/history", not_served, methods=["POST"]),
            Route(conv + "/{conversation}/activities/{activity}", api.send, methods=["POST"]),
            Route(conv + "/{conversation}/activities/{activity}", api.update, methods=["PUT"]),
            Route(conv + "/{conversation}/activities/{activity}", api.delete, methods=["DELETE"]),
            Route(conv + "/{conversation}/members", api.members, methods=["GET"]),
            Route(conv + "/{conversation}/pagedmembers", api.paged_members, methods=["GET"]),
            Route(conv + "/{conversation}/members/{member}", api.member, methods=["GET"]),
            Route("/{region}/v3/teams/{team}", api.team, methods=["GET"]),
            Route("/{region}/v3/teams/{team}/conversations", api.team_conversations, methods=["GET"]),
            Route("/{rest:path}", not_served, methods=EVERY_METHOD),
        ]
    )


EVERY_METHOD = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


async def not_served(request: Request) -> Response:
    """Every other call on the host is refused by name (501), never answered with a bare 404 or 405."""
    raise NotServed("not an operation this provider serves on this host")
