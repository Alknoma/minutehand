"""Microsoft's own JSON: the only module that parses or builds it.

Six families, one per surface the provider answers:

- **Sign-in** — the identity platform's token answer and error, OpenID metadata, the JSON Web Key Set, and the
  claims of every token this provider issues.
- **Bot Framework** — the activity in the shape the connector stores and pushes it, and the bodies a bot sends.
- **Graph, Teams** — users, teams, channels, chats, chat messages, conversation members.
- **Graph, files** — sites, drives, drive items, permissions, upload sessions.
- **Graph, mail and calendar** — messages, mail folders, events, attendees and free/busy schedules.
- **Graph, common** — the OData collection envelope, the error envelope, subscriptions and change notifications.

What a caller SENDS is read with unknown fields ignored, as the real services ignore them; what this provider
STORES and ANSWERS is a frozen model with unknown fields refused. `$select` is applied to an answer's JSON text
here, never to a model.
"""

from __future__ import annotations

import base64
import binascii
import json
from enum import StrEnum
from typing import Literal, TypeVar
from urllib.parse import parse_qs

from pydantic import AliasChoices, AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, ValidationError

from minutehand.domain.scenario import Model


class Lenient(BaseModel):
    """A body a caller sends: the field this provider reads are typed, anything else is ignored."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)


class Aliased(Model):
    """A stored or answered body whose JSON names are not Python names (`from`, `@odata.type`)."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)


def dump(entity: BaseModel) -> str:
    return entity.model_dump_json(by_alias=True, exclude_none=True)


M = TypeVar("M", bound=BaseModel)


def parse(model: type[M], body: str | bytes) -> M:
    return model.model_validate_json(body)


class Unreadable(Exception):
    """A request body that is not the JSON the route takes. `field` names what was wrong."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def read(model: type[M], body: bytes) -> M:
    try:
        return model.model_validate_json(body or b"{}")
    except ValidationError as e:
        first = e.errors()[0]
        where = ".".join(str(p) for p in first["loc"]) or "body"
        raise Unreadable(f"{where}: {first['msg']}") from e


# =========================================================================== sign-in


class TokenUse(StrEnum):
    ACCESS = "access"
    REFRESH = "refresh"
    CODE = "code"
    ACTIVITY = "activity"


class JoseHeader(Lenient):
    alg: str
    kid: str | None = None


class Claims(Model):
    iss: str
    aud: str
    iat: int
    nbf: int
    exp: int
    tid: str | None = None
    appid: str
    azp: str
    oid: str | None = None
    sub: str
    roles: list[str] | None = None
    scp: str | None = None
    serviceurl: str | None = None
    ver: str
    nonce: str | None = None
    uti: str
    preferred_username: str | None = None
    name: str | None = None
    email: str | None = None
    redirect_uri: str | None = None
    minutehand_use: TokenUse


def dump_claims(claims: Claims) -> str:
    return claims.model_dump_json(exclude_none=True)


class TokenRequest(Lenient):
    """A token request's form body (RFC 6749 §4)."""

    grant_type: str = ""
    client_id: str = ""
    client_secret: str | None = None
    scope: str = ""
    code: str | None = None
    redirect_uri: str | None = None
    refresh_token: str | None = None


def read_form(model: type[M], body: bytes) -> M:
    fields = {k: v[0] for k, v in parse_qs(body.decode("utf-8", errors="replace")).items() if v}
    return model.model_validate(fields)


class TokenAnswer(Model):
    token_type: Literal["Bearer"] = "Bearer"
    scope: str
    expires_in: int
    ext_expires_in: int
    access_token: str
    refresh_token: str | None = None
    id_token: str | None = None


class TokenError(Model):
    """The identity platform's error: an OAuth `error` and an `AADSTS` description."""

    error: str
    error_description: str
    error_codes: list[int]
    timestamp: str
    trace_id: str
    correlation_id: str


class OpenIdConfiguration(Model):
    issuer: str
    authorization_endpoint: str | None = None
    token_endpoint: str | None = None
    jwks_uri: str
    id_token_signing_alg_values_supported: list[str]
    token_endpoint_auth_methods_supported: list[str] | None = None
    response_types_supported: list[str] | None = None
    subject_types_supported: list[str] | None = None
    scopes_supported: list[str] | None = None
    tenant_region_scope: str | None = None


class Jwk(Model):
    kty: Literal["RSA"] = "RSA"
    use: Literal["sig"] = "sig"
    kid: str
    n: str
    e: str
    endorsements: list[str] | None = None


class JwkSet(Model):
    keys: list[Jwk]


# =========================================================================== Bot Framework


class ActivityType(StrEnum):
    MESSAGE = "message"
    CONVERSATION_UPDATE = "conversationUpdate"
    INSTALLATION_UPDATE = "installationUpdate"
    INVOKE = "invoke"
    MESSAGE_REACTION = "messageReaction"
    MESSAGE_UPDATE = "messageUpdate"
    MESSAGE_DELETE = "messageDelete"


class ConversationType(StrEnum):
    PERSONAL = "personal"
    GROUP_CHAT = "groupChat"
    CHANNEL = "channel"


class ChannelAccount(Aliased):
    id: str
    name: str | None = None
    aadObjectId: str | None = None
    role: str | None = None


class ConversationAccount(Aliased):
    id: str
    conversationType: ConversationType | None = None
    tenantId: str | None = None
    isGroup: bool | None = None
    name: str | None = None


class Attachment(Aliased):
    contentType: str
    content: JsonValue = None
    contentUrl: str | None = None
    name: str | None = None
    id: str | None = None


ADAPTIVE_CARD = "application/vnd.microsoft.card.adaptive"


class Mention(Aliased):
    type: Literal["mention"] = "mention"
    mentioned: ChannelAccount
    text: str


class TenantInfo(Aliased):
    id: str


class TeamInfo(Aliased):
    id: str
    name: str | None = None
    aadGroupId: str | None = None


class ChannelInfo(Aliased):
    id: str
    name: str | None = None


class ChannelData(Aliased):
    tenant: TenantInfo | None = None
    team: TeamInfo | None = None
    channel: ChannelInfo | None = None
    eventType: str | None = None
    userPrincipalName: str | None = None


class Reaction(Aliased):
    type: str


def mentions(activity: Activity) -> list[Mention]:
    """The activity's mention entities, in the order sent: those already parsed, and those an agent sent as plain
    JSON (`SentActivity.entities`), read as Bot Framework's `mention` shape; any other entity is not a mention."""
    found: list[Mention] = []
    for entity in activity.entities or []:
        if isinstance(entity, Mention):
            found.append(entity)
            continue
        try:
            found.append(Mention.model_validate(entity))
        except ValidationError:
            continue
    return found


class Activity(Aliased):
    """One Bot Framework activity, as the connector stores it and as it is pushed to a bot."""

    type: ActivityType
    id: str
    timestamp: str
    localTimestamp: str | None = None
    serviceUrl: str
    channelId: Literal["msteams"] = "msteams"
    sender: ChannelAccount = Field(validation_alias=AliasChoices("sender", "from"), serialization_alias="from")
    conversation: ConversationAccount
    recipient: ChannelAccount
    text: str | None = None
    textFormat: str | None = None
    attachments: list[Attachment] | None = None
    entities: list[Mention | JsonValue] | None = Field(
        default=None, description="As the sender sent them: a mention read as one, any other entity kept as it came"
    )
    channelData: ChannelData | None = None
    replyToId: str | None = None
    value: JsonValue = None
    name: str | None = None
    action: str | None = None
    membersAdded: list[ChannelAccount] | None = None
    membersRemoved: list[ChannelAccount] | None = None
    reactionsAdded: list[Reaction] | None = None
    reactionsRemoved: list[Reaction] | None = None
    locale: str | None = None
    graph: GraphPosted | None = Field(
        default=None, description="What a Graph `chatMessage` POST carried, as sent, for Graph to answer back"
    )


class SentActivity(Lenient):
    """What a bot sends to the connector. The connector fills in the rest."""

    type: str = "message"
    id: str | None = None
    text: str | None = None
    textFormat: str | None = None
    attachments: list[Attachment] | None = None
    entities: list[JsonValue] | None = None
    replyToId: str | None = None
    summary: str | None = None
    locale: str | None = None


class SentConversation(Lenient):
    """`POST /v3/conversations`: the conversation a bot asks the connector to create."""

    bot: ChannelAccount | None = None
    members: list[ChannelAccount] = []
    isGroup: bool | None = None
    topicName: str | None = None
    channelData: ChannelData | None = None
    tenantId: str | None = None
    activity: SentActivity | None = None


class ResourceResponse(Model):
    id: str


class ConversationResourceResponse(Model):
    id: str
    serviceUrl: str
    activityId: str | None = None


class TeamsChannelAccount(Aliased):
    id: str
    name: str
    aadObjectId: str
    email: str | None = None
    userPrincipalName: str
    givenName: str | None = None
    surname: str | None = None
    tenantId: str
    userRole: Literal["user", "bot"] = "user"


class PagedMembers(Model):
    members: list[TeamsChannelAccount]
    continuationToken: str | None = None


class TeamDetails(Model):
    id: str
    name: str
    aadGroupId: str


class ChannelSummary(Model):
    """One channel in a team's list. The General channel's `name` is sent as null, not left out: Teams localises it
    on the client."""

    id: str
    name: str | None


class ConversationList(Model):
    conversations: list[ChannelSummary]


class ConnectorErrorBody(Model):
    code: str
    message: str


class ConnectorError(Model):
    error: ConnectorErrorBody


class InvokeAnswer(Lenient):
    """What a bot answers an `invoke` with: `statusCode`, `type` and `value`. A card in `value` replaces the card
    the person pressed."""

    statusCode: int = 200
    type: str | None = None
    value: JsonValue = None


ACTIVITY_MESSAGE_ANSWER = "application/vnd.microsoft.activity.message"


# =========================================================================== Graph, common


class InnerError(Aliased):
    date: str
    request_id: str = Field(validation_alias=AliasChoices("request_id", "request-id"), serialization_alias="request-id")
    client_request_id: str = Field(
        validation_alias=AliasChoices("client_request_id", "client-request-id"), serialization_alias="client-request-id"
    )


class GraphErrorBody(Aliased):
    code: str | None = Field(
        default=None, description="Left out where Microsoft documents the status of a refusal but not its code"
    )
    message: str
    innerError: InnerError | None = Field(
        default=None, description="Every refusal of Graph's carries one; Minutehand's own errors, none"
    )


class GraphError(Model):
    error: GraphErrorBody


class Page[T: BaseModel](Aliased):
    context: str = Field(
        validation_alias=AliasChoices("context", "@odata.context"), serialization_alias="@odata.context"
    )
    count: int | None = Field(
        default=None, validation_alias=AliasChoices("count", "@odata.count"), serialization_alias="@odata.count"
    )
    value: list[T]
    next_link: str | None = Field(
        default=None,
        validation_alias=AliasChoices("next_link", "@odata.nextLink"),
        serialization_alias="@odata.nextLink",
    )
    delta_link: str | None = Field(
        default=None,
        validation_alias=AliasChoices("delta_link", "@odata.deltaLink"),
        serialization_alias="@odata.deltaLink",
    )


def select(answer: str, fields: list[str] | None, *, keep: frozenset[str] = frozenset()) -> str:
    """`$select` over one entity's JSON: its named properties, `id` and the OData annotations, and nothing else."""
    if not fields:
        return answer
    found = json.loads(answer)
    assert isinstance(found, dict)
    wanted = set(fields) | {"id"} | keep
    return json.dumps({k: v for k, v in found.items() if k in wanted or k.startswith("@")})


def select_page(answer: str, fields: list[str] | None, *, keep: frozenset[str] = frozenset()) -> str:
    if not fields:
        return answer
    found = json.loads(answer)
    assert isinstance(found, dict)
    values = found["value"]
    assert isinstance(values, list)
    wanted = set(fields) | {"id"} | keep
    found["value"] = [{k: v for k, v in item.items() if k in wanted or k.startswith("@")} for item in values]
    return json.dumps(found)


def with_context(answer: str, context: str) -> str:
    """One entity's JSON with `@odata.context` first, as Graph answers a single entity."""
    found = json.loads(answer)
    assert isinstance(found, dict)
    return json.dumps({"@odata.context": context, **found})


# =========================================================================== Graph, Teams


class GraphUser(Aliased):
    id: str
    displayName: str
    givenName: str | None = None
    surname: str | None = None
    mail: str | None = None
    userPrincipalName: str
    jobTitle: str | None = None
    businessPhones: list[str] = []
    accountEnabled: bool | None = Field(default=None, description="Returned only on $select")
    userType: Literal["Member", "Guest"] | None = Field(default=None, description="Returned only on $select")


USER_DEFAULT_FIELDS = [
    "businessPhones",
    "displayName",
    "givenName",
    "jobTitle",
    "mail",
    "mobilePhone",
    "officeLocation",
    "preferredLanguage",
    "surname",
    "userPrincipalName",
    "id",
]
"""The properties Graph returns for a user when the request selects none
(https://learn.microsoft.com/en-us/graph/api/user-get, "Optional query parameters")."""


class OutOfOfficeSettings(Aliased):
    message: str | None = None
    isOutOfOffice: bool


class Presence(Aliased):
    """`GET /users/{id}/presence`: `Away` and `OutOfOffice` while the person is out, else `Available`."""

    id: str
    availability: str
    activity: str
    outOfOfficeSettings: OutOfOfficeSettings


class PresencesByUserId(Aliased):
    """`POST /communications/getPresencesByUserId`'s body."""

    ids: list[str] = Field(min_length=1)


class DateTimeTimeZone(Aliased):
    dateTime: str
    timeZone: str = "UTC"


class AutomaticRepliesSetting(Aliased):
    """A person's automatic replies: `scheduled` with its window while an absence is known, else `disabled`."""

    status: Literal["disabled", "alwaysEnabled", "scheduled"]
    externalAudience: Literal["none", "contactsOnly", "all"] = "all"
    scheduledStartDateTime: DateTimeTimeZone | None = None
    scheduledEndDateTime: DateTimeTimeZone | None = None
    internalReplyMessage: str = ""
    externalReplyMessage: str = ""


class MailboxSettings(Aliased):
    automaticRepliesSetting: AutomaticRepliesSetting
    timeZone: str = "UTC"


class PropertyValue(Aliased):
    """One primitive property read by its own path (`/mailboxSettings/timeZone`): OData's `value`."""

    value: str


class GraphTeam(Aliased):
    id: str
    displayName: str
    description: str | None = None
    internalId: str
    webUrl: str


class GraphChannel(Aliased):
    id: str
    displayName: str
    description: str | None = None
    membershipType: Literal["standard", "private", "shared"] = "standard"
    isArchived: bool = False
    createdDateTime: str
    webUrl: str
    tenantId: str


class ServicePrincipal(Aliased):
    """An app's instance in the tenant (https://learn.microsoft.com/en-us/graph/api/resources/serviceprincipal): the
    properties this provider holds."""

    id: str
    appId: str
    appDisplayName: str
    displayName: str
    accountEnabled: bool = True
    appOwnerOrganizationId: str
    servicePrincipalType: Literal["Application"] = "Application"


class GraphChat(Aliased):
    id: str
    topic: str | None = None
    chatType: Literal["oneOnOne", "group", "meeting"]
    createdDateTime: str
    lastUpdatedDateTime: str
    tenantId: str
    webUrl: str


class Identity(Aliased):
    id: str
    displayName: str | None = None
    userIdentityType: str | None = None
    applicationIdentityType: str | None = None
    tenantId: str | None = None


class IdentitySet(Aliased):
    user: Identity | None = None
    application: Identity | None = None


class ItemBody(Aliased):
    contentType: Literal["text", "html"] = "html"
    content: str


class ChannelIdentity(Aliased):
    teamId: str
    channelId: str


class ChatMessageAttachment(Aliased):
    id: str
    contentType: str
    content: str | None = None
    contentUrl: str | None = None
    name: str | None = None


class MentionedIdentity(Aliased):
    user: Identity | None = None
    application: Identity | None = None


class ChatMessageMention(Aliased):
    id: int
    mentionText: str
    mentioned: MentionedIdentity


class ChatMessageReaction(Aliased):
    reactionType: str
    createdDateTime: str
    user: IdentitySet


class SetReaction(Aliased):
    """The body of chatmessage-setreaction and -unsetreaction: the reaction, as unicode."""

    reactionType: str = Field(min_length=1)


class ChatMessage(Aliased):
    id: str
    replyToId: str | None = None
    etag: str
    messageType: Literal["message", "systemEventMessage"] = "message"
    createdDateTime: str
    lastModifiedDateTime: str
    lastEditedDateTime: str | None = None
    deletedDateTime: str | None = None
    subject: str | None = None
    chatId: str | None = None
    channelIdentity: ChannelIdentity | None = None
    sender: IdentitySet | None = Field(
        default=None, validation_alias=AliasChoices("sender", "from"), serialization_alias="from"
    )
    importance: Literal["normal", "high", "urgent"] = "normal"
    body: ItemBody
    attachments: list[ChatMessageAttachment] = []
    mentions: list[ChatMessageMention] = []
    reactions: list[ChatMessageReaction] = []
    webUrl: str | None = None
    replies: list[ChatMessage] | None = None
    replies_context: str | None = Field(
        default=None,
        validation_alias=AliasChoices("replies_context", "replies@odata.context"),
        serialization_alias="replies@odata.context",
    )


class GraphPosted(Aliased):
    """A message sent through Graph's `chatMessage` POST, kept as sent: a bot's activity has no `contentType`,
    `subject`, `importance` or Graph-shaped mentions and attachments to hold them."""

    body: ItemBody
    subject: str | None = None
    importance: Literal["normal", "high", "urgent"] = "normal"
    attachments: list[ChatMessageAttachment] = []
    mentions: list[ChatMessageMention] = []


Activity.model_rebuild()


class PostedBody(Lenient):
    contentType: str = "text"
    content: str


class PostedIdentity(Lenient):
    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    id: str
    displayName: str | None = None
    userIdentityType: str | None = None


class PostedMentioned(Lenient):
    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    user: PostedIdentity | None = None
    application: PostedIdentity | None = None


class PostedMention(Lenient):
    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    id: int
    mentionText: str
    mentioned: PostedMentioned


class PostedAttachment(Lenient):
    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    id: str
    contentType: str
    content: str | None = None
    contentUrl: str | None = None
    name: str | None = None


class PostedChatMessage(Lenient):
    """`POST …/messages` and `…/replies`: the properties this provider keeps; any other it names is refused by name,
    never dropped (`model_extra`)."""

    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    body: PostedBody
    subject: str | None = None
    importance: str = "normal"
    attachments: list[PostedAttachment] = []
    mentions: list[PostedMention] = []


class PostedMember(Lenient):
    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    odata_type: str = Field(
        default="#microsoft.graph.aadUserConversationMember", validation_alias=AliasChoices("@odata.type", "odata_type")
    )
    roles: list[str] = []
    user_bind: str = Field(validation_alias=AliasChoices("user@odata.bind", "user_bind"))


class PostedChat(Lenient):
    """`POST /chats`."""

    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    chatType: str
    topic: str | None = None
    members: list[PostedMember] = []


class JoinedTeam(Aliased):
    """What `joinedTeams` populates of a team: `id`, `displayName`, `description`, `isArchived`, `tenantId`."""

    id: str
    displayName: str
    description: str | None = None
    isArchived: bool = False
    tenantId: str


class ConversationMember(Aliased):
    odata_type: Literal["#microsoft.graph.aadUserConversationMember"] = Field(
        default="#microsoft.graph.aadUserConversationMember",
        validation_alias=AliasChoices("odata_type", "@odata.type"),
        serialization_alias="@odata.type",
    )
    id: str
    roles: list[str] = []
    displayName: str
    userId: str
    email: str | None = None
    tenantId: str


# =========================================================================== Graph, files


class SiteCollection(Aliased):
    hostname: str


class Site(Aliased):
    id: str
    name: str
    displayName: str
    webUrl: str
    createdDateTime: str
    lastModifiedDateTime: str
    siteCollection: SiteCollection


class DriveOwner(Aliased):
    user: Identity | None = None
    group: Identity | None = None


class Quota(Aliased):
    total: int
    used: int
    remaining: int
    state: Literal["normal"] = "normal"


class Drive(Aliased):
    id: str
    name: str
    driveType: Literal["business", "documentLibrary", "personal"]
    webUrl: str
    createdDateTime: str
    lastModifiedDateTime: str
    owner: DriveOwner
    quota: Quota | None = None


class ItemReference(Aliased):
    driveId: str
    driveType: str
    id: str | None = None
    name: str | None = None
    path: str | None = None
    siteId: str | None = None


class Hashes(Aliased):
    quickXorHash: str | None = None
    sha256Hash: str | None = None


class FileFacet(Aliased):
    mimeType: str
    hashes: Hashes | None = None


class FolderFacet(Aliased):
    childCount: int


class DeletedFacet(Aliased):
    state: Literal["deleted"] = "deleted"


class RootFacet(Aliased):
    pass


class Shared(Aliased):
    scope: str


class DriveItem(Aliased):
    """A file or folder as Graph answers it. `content` is never part of the answer: it lives beside it in
    `StoredItem`."""

    id: str
    name: str
    eTag: str
    cTag: str
    size: int
    createdDateTime: str
    lastModifiedDateTime: str
    webUrl: str
    createdBy: IdentitySet
    lastModifiedBy: IdentitySet
    parentReference: ItemReference
    file: FileFacet | None = None
    folder: FolderFacet | None = None
    root: RootFacet | None = None
    deleted: DeletedFacet | None = None
    shared: Shared | None = None
    download_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("download_url", "@microsoft.graph.downloadUrl"),
        serialization_alias="@microsoft.graph.downloadUrl",
    )


class StoredItem(Model):
    """A drive item as the store holds it: Graph's own answer, the bytes, and the lock a person may hold."""

    item: DriveItem
    content_b64: str | None = None
    version: int = 1


def content_of(stored: StoredItem) -> bytes:
    return base64.b64decode(stored.content_b64) if stored.content_b64 is not None else b""


def encoded(content: bytes) -> str:
    return base64.b64encode(content).decode("ascii")


class SentItem(Lenient):
    """A PATCH, a folder create, or a copy: the fields a caller may set on an item."""

    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    name: str | None = None
    folder: JsonValue = None
    file: JsonValue = None
    parentReference: ItemReference | None = None
    conflict_behavior: str | None = Field(
        default=None,
        validation_alias=AliasChoices("conflict_behavior", "@microsoft.graph.conflictBehavior"),
        serialization_alias="@microsoft.graph.conflictBehavior",
    )


class ParentReferenceIn(Lenient):
    driveId: str | None = None
    id: str | None = None
    path: str | None = None


class CopyRequest(Lenient):
    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    name: str | None = None
    parentReference: ParentReferenceIn | None = None


class MoveRequest(Lenient):
    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    name: str | None = None
    parentReference: ParentReferenceIn | None = None
    file: JsonValue = None
    folder: JsonValue = None


class UploadSessionItem(Lenient):
    conflict_behavior: str | None = Field(
        default=None,
        validation_alias=AliasChoices("conflict_behavior", "@microsoft.graph.conflictBehavior"),
        serialization_alias="@microsoft.graph.conflictBehavior",
    )
    name: str | None = None


class UploadSessionRequest(Lenient):
    item: UploadSessionItem | None = None


class UploadSession(Model):
    uploadUrl: str
    expirationDateTime: str
    nextExpectedRanges: list[str]


class StoredUploadSession(Model):
    """An upload in progress, kept in the store: where it lands and the bytes received so far."""

    session: str
    drive: str
    parent: str
    name: str
    existing: str | None = None
    conflict: str
    expected: int | None = None
    received_b64: str = ""
    expires: str
    by: IdentitySet


class SharingLink(Aliased):
    type: str
    scope: str
    webUrl: str


class SharePointIdentity(Aliased):
    user: Identity | None = None


class Permission(Aliased):
    id: str
    roles: list[str]
    link: SharingLink | None = None
    grantedToV2: SharePointIdentity | None = None
    shareId: str | None = None


class CreateLinkRequest(Lenient):
    type: str
    scope: str | None = None


class InviteRecipient(Lenient):
    email: str


class InviteRequest(Lenient):
    recipients: list[InviteRecipient]
    roles: list[str]
    requireSignIn: bool | None = None
    sendInvitation: bool | None = None


class AsyncOperationStatus(Model):
    status: Literal["notStarted", "inProgress", "completed", "failed"]
    percentageComplete: float
    resourceId: str | None = None


# =========================================================================== subscriptions


class Subscription(Aliased):
    odata_context: str | None = Field(
        default=None,
        validation_alias=AliasChoices("odata_context", "@odata.context"),
        serialization_alias="@odata.context",
    )
    id: str
    resource: str
    applicationId: str
    changeType: str
    clientState: str | None = None
    notificationUrl: str
    lifecycleNotificationUrl: str | None = None
    expirationDateTime: str
    creatorId: str
    latestSupportedTlsVersion: str = "v1_2"
    notificationContentType: str | None = None


class SubscriptionRequest(Lenient):
    changeType: str = ""
    notificationUrl: str = ""
    resource: str = ""
    expirationDateTime: str = ""
    clientState: str | None = None
    lifecycleNotificationUrl: str | None = None


class SubscriptionPatch(Lenient):
    expirationDateTime: str


class ResourceData(Aliased):
    odata_type: str = Field(
        validation_alias=AliasChoices("odata_type", "@odata.type"), serialization_alias="@odata.type"
    )
    odata_id: str = Field(validation_alias=AliasChoices("odata_id", "@odata.id"), serialization_alias="@odata.id")
    id: str


class ChangeNotification(Aliased):
    subscriptionId: str
    clientState: str | None = None
    changeType: str | None = None
    lifecycleEvent: str | None = None
    resource: str
    subscriptionExpirationDateTime: str
    tenantId: str
    resourceData: ResourceData | None = None


class NotificationCollection(Model):
    value: list[ChangeNotification]


def b64_bytes(text: str) -> bytes:
    try:
        return base64.b64decode(text)
    except binascii.Error as e:
        raise Unreadable("not base64") from e


# =========================================================================== Graph, mail and calendar


class EmailAddress(Aliased):
    name: str | None = None
    address: str


class Recipient(Aliased):
    emailAddress: EmailAddress


class MailFolderName(StrEnum):
    """The well-known folders a mailbox holds; Graph accepts each name in place of the folder's id."""

    INBOX = "inbox"
    SENT = "sentitems"
    DRAFTS = "drafts"
    DELETED = "deleteditems"


class MeetingMessageType(StrEnum):
    REQUEST = "meetingRequest"
    CANCELLED = "meetingCancelled"
    ACCEPTED = "meetingAccepted"
    TENTATIVE = "meetingTentativelyAccepted"
    DECLINED = "meetingDeclined"


class MailMessage(Aliased):
    """A message as Graph reads it; an event message (a meeting request or a response) says so in `@odata.type`."""

    odata_type: str | None = Field(
        default=None, validation_alias=AliasChoices("odata_type", "@odata.type"), serialization_alias="@odata.type"
    )
    odata_etag: str = Field(
        validation_alias=AliasChoices("odata_etag", "@odata.etag"), serialization_alias="@odata.etag"
    )
    id: str
    createdDateTime: str
    lastModifiedDateTime: str
    changeKey: str
    receivedDateTime: str
    sentDateTime: str
    hasAttachments: bool = False
    subject: str | None = Field(
        default=None, description="Left out where Outlook composes it and no source says how (a declined invitation)"
    )
    bodyPreview: str | None = Field(default=None, description="Left out with the body")
    importance: Literal["low", "normal", "high"] = "normal"
    parentFolderId: str
    conversationId: str
    isReadReceiptRequested: bool = False
    isRead: bool
    isDraft: bool = False
    webLink: str
    inferenceClassification: Literal["focused", "other"] = "focused"
    body: ItemBody | None = Field(
        default=None,
        description="Left out of a reply: Graph composes it from the comment and the quoted original, and no source "
        "says how",
    )
    sender: Recipient | None = Field(default=None, description="Left out of a draft: the page's example has none")
    from_: Recipient | None = Field(
        default=None,
        validation_alias=AliasChoices("from_", "from"),
        serialization_alias="from",
        description="Left out of a draft: the page's example has none",
    )
    toRecipients: list[Recipient]
    ccRecipients: list[Recipient] = []
    bccRecipients: list[Recipient] = []
    replyTo: list[Recipient] = []
    meetingMessageType: MeetingMessageType | None = None


class StoredAttachment(Aliased):
    """A file attached to a message, as Graph answers it (`fileAttachment`): its bytes are kept as the base64 text
    that was sent."""

    odata_type: Literal["#microsoft.graph.fileAttachment"] = Field(
        default="#microsoft.graph.fileAttachment",
        validation_alias=AliasChoices("odata_type", "@odata.type"),
        serialization_alias="@odata.type",
    )
    id: str
    lastModifiedDateTime: str
    name: str
    contentType: str | None = None
    size: int
    isInline: bool = False
    contentId: str | None = None
    contentLocation: str | None = None
    contentBytes: str


class StoredMail(Model):
    """Minutehand's own: a message in one mailbox's folder, and, for a meeting request, the event it invites to."""

    message: MailMessage
    folder: MailFolderName
    event: str | None = Field(default=None, description="The event a meeting request invites to")
    said: str | None = Field(
        default=None,
        description="What the writer of a reply or forward draft wrote, where Graph composes the body and no source "
        "says how",
    )
    attachments: list[StoredAttachment] = []


class MailFolder(Aliased):
    id: str
    displayName: str
    parentFolderId: str
    childFolderCount: int = 0
    unreadItemCount: int
    totalItemCount: int
    isHidden: bool = False


class SentBody(Lenient):
    contentType: str = "text"
    content: str = ""


class SentEmailAddress(Lenient):
    address: str = ""
    name: str | None = None


class SentRecipient(Lenient):
    emailAddress: SentEmailAddress


class SentAttachment(Lenient):
    """A file attachment a caller sends: `name` and `contentBytes` are required (fileattachment)."""

    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    odata_type: str = Field(
        default="#microsoft.graph.fileAttachment", validation_alias=AliasChoices("@odata.type", "odata_type")
    )
    name: str
    contentBytes: str
    contentType: str | None = None
    isInline: bool = False
    contentId: str | None = None


class SentMessage(Lenient):
    """A message a caller sends: the properties this provider keeps; any other it names is refused by name, never
    dropped (`model_extra`)."""

    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    subject: str = ""
    body: SentBody | None = None
    toRecipients: list[SentRecipient] = []
    ccRecipients: list[SentRecipient] = []
    bccRecipients: list[SentRecipient] = []
    replyTo: list[SentRecipient] = []
    importance: Literal["low", "normal", "high"] = "normal"
    attachments: list[SentAttachment] = []


class SendMailRequest(Lenient):
    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    message: SentMessage | None = None
    saveToSentItems: bool = True


class ReplyRequest(Lenient):
    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    comment: str | None = None
    message: SentMessage | None = None


class MessagePatch(Lenient):
    """What a PATCH of a message may change here: whether it is read, and of a draft its subject, body, recipients
    and importance. Anything else it names is not served."""

    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    isRead: bool | None = None
    subject: str | None = None
    body: SentBody | None = None
    toRecipients: list[SentRecipient] | None = None
    ccRecipients: list[SentRecipient] | None = None
    bccRecipients: list[SentRecipient] | None = None
    replyTo: list[SentRecipient] | None = None
    importance: Literal["low", "normal", "high"] | None = None


class ForwardRequest(Lenient):
    """`forward` and `createForward`: a comment or a message, and the recipients."""

    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    comment: str | None = None
    toRecipients: list[SentRecipient] | None = None
    message: SentMessage | None = None


class DestinationRequest(Lenient):
    """`move` and `copy`."""

    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    destinationId: str


class ResponseKind(StrEnum):
    NONE = "none"
    ORGANIZER = "organizer"
    TENTATIVE = "tentativelyAccepted"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    NOT_RESPONDED = "notResponded"


class ResponseStatus(Aliased):
    response: ResponseKind
    time: str = "0001-01-01T00:00:00Z"


class Attendee(Aliased):
    type: Literal["required", "optional", "resource"] = "required"
    status: ResponseStatus
    emailAddress: EmailAddress


class Location(Aliased):
    displayName: str = ""


class RecurrencePattern(Aliased):
    """How often an event repeats (recurrencepattern): the daily and weekly types are held."""

    type: Literal["daily", "weekly"]
    interval: int
    month: int = 0
    dayOfMonth: int = 0
    daysOfWeek: list[str] = []
    firstDayOfWeek: str = "sunday"
    index: str = "first"


class RecurrenceRange(Aliased):
    """Over how long an event repeats (recurrencerange)."""

    type: Literal["endDate", "noEnd", "numbered"]
    startDate: str
    endDate: str | None = None
    recurrenceTimeZone: str = "UTC"
    numberOfOccurrences: int = 0


class Recurrence(Aliased):
    pattern: RecurrencePattern
    range: RecurrenceRange


ShowAs = Literal["free", "tentative", "busy", "oof", "workingElsewhere", "unknown"]
"""How an event shows its organizer's time (`freeBusyStatus`): `oof` is out of office."""


class Event(Aliased):
    """An event as Graph reads it from one mailbox: `isOrganizer` and `responseStatus` are that mailbox's own."""

    odata_etag: str = Field(
        validation_alias=AliasChoices("odata_etag", "@odata.etag"), serialization_alias="@odata.etag"
    )
    id: str
    createdDateTime: str
    lastModifiedDateTime: str
    changeKey: str
    iCalUId: str
    transactionId: str | None = None
    hasAttachments: bool = False
    subject: str
    bodyPreview: str
    body: ItemBody
    start: DateTimeTimeZone
    end: DateTimeTimeZone
    location: Location
    attendees: list[Attendee]
    organizer: Recipient
    isOrganizer: bool
    responseStatus: ResponseStatus
    responseRequested: bool = True
    isAllDay: bool = False
    isCancelled: bool = False
    isOnlineMeeting: bool = False
    isReminderOn: bool = Field(
        default=True, description="As sent; when a create leaves it out, true, as calendar-post-events answers"
    )
    reminderMinutesBeforeStart: int = Field(
        default=15, description="As sent; when a create leaves it out, 15, as calendar-post-events answers"
    )
    showAs: ShowAs = "busy"
    type: Literal["singleInstance", "occurrence", "exception", "seriesMaster"] = "singleInstance"
    seriesMasterId: str | None = None
    recurrence: Recurrence | None = None
    webLink: str


class StoredEvent(Model):
    """Minutehand's own: one event, in its organizer's calendar and seen from every attendee's, the moments it
    spans in UTC, the conversation its messages share, and the meeting request it went out as."""

    event: Event
    organizer_id: str
    starts: AwareDatetime
    ends: AwareDatetime
    conversation: str
    request: str | None = Field(default=None, description="The meeting request message, when it invited anyone")
    attachments: list[StoredAttachment] = []
    calendar: str | None = Field(
        default=None, description="The organizer's calendar that holds it, by id; None, their default calendar"
    )


class CalendarResource(Aliased):
    """A user's calendar: their default one, or one made with `POST /calendars` (user-post-calendars)."""

    id: str
    name: str = "Calendar"
    color: str = "auto"
    isDefaultCalendar: bool = True
    canEdit: bool = True
    canShare: bool = True
    canViewPrivateItems: bool = True
    owner: EmailAddress


class StoredCalendar(Model):
    """Minutehand's own: a calendar a user made beside their default one, and whose it is."""

    calendar: CalendarResource
    owner_id: str


class SentCalendar(Lenient):
    """`POST /calendars`: a property other than `name` is refused by name (`model_extra`)."""

    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    name: str


class CalendarRole(StrEnum):
    """`calendarRoleType` (calendarpermission)."""

    NONE = "none"
    FREE_BUSY_READ = "freeBusyRead"
    LIMITED_READ = "limitedRead"
    READ = "read"
    WRITE = "write"
    DELEGATE_WITHOUT_PRIVATE_EVENT_ACCESS = "delegateWithoutPrivateEventAccess"
    DELEGATE_WITH_PRIVATE_EVENT_ACCESS = "delegateWithPrivateEventAccess"
    CUSTOM = "custom"


class CalendarPermission(Aliased):
    """Who a calendar is shared with or delegated to, and as what (calendarpermission). `isInsideOrganization` and
    `isRemovable` are as sent and left out when not sent; `allowedRoles` is left out (no page says how Exchange
    computes it)."""

    id: str
    emailAddress: EmailAddress
    role: CalendarRole
    isInsideOrganization: bool | None = None
    isRemovable: bool | None = None


class SentCalendarPermission(Lenient):
    """`POST …/calendarPermissions`: a property other than these is refused by name (`model_extra`)."""

    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    emailAddress: SentEmailAddress
    role: CalendarRole
    isInsideOrganization: bool | None = None
    isRemovable: bool | None = None


class SentAttendee(Lenient):
    emailAddress: SentEmailAddress
    type: Literal["required", "optional", "resource"] = "required"


class SentLocation(Lenient):
    displayName: str = ""


class SentDateTime(Lenient):
    dateTime: str
    timeZone: str = "UTC"


class SentPattern(Lenient):
    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    type: str
    interval: int
    daysOfWeek: list[str] = []
    firstDayOfWeek: str | None = None


class SentRange(Lenient):
    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    type: str
    startDate: str
    endDate: str | None = None
    numberOfOccurrences: int | None = None
    recurrenceTimeZone: str | None = None


class SentRecurrence(Lenient):
    pattern: SentPattern
    range: SentRange


class EventRequest(Lenient):
    """An event a caller creates or changes: every field is optional, so a PATCH reads as what it names."""

    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    recurrence: SentRecurrence | None = None

    subject: str | None = None
    body: SentBody | None = None
    start: SentDateTime | None = None
    end: SentDateTime | None = None
    location: SentLocation | None = None
    attendees: list[SentAttendee] | None = None
    transactionId: str | None = None
    isOnlineMeeting: bool | None = None
    isAllDay: bool | None = None
    showAs: ShowAs | None = None
    isReminderOn: bool | None = None
    reminderMinutesBeforeStart: int | None = None


class CancelRequest(Lenient):
    comment: str = ""


class EventResponseRequest(Lenient):
    """`accept`, `tentativelyAccept` and `decline`: a parameter other than these two (`proposedNewTime`) is refused by
    name (`model_extra`)."""

    model_config = ConfigDict(frozen=True, extra="allow", populate_by_name=True)

    comment: str = ""
    sendResponse: bool = True


class ScheduleRequest(Lenient):
    schedules: list[str] = Field(min_length=1)
    startTime: SentDateTime
    endTime: SentDateTime
    availabilityViewInterval: int = 30


class ScheduleItem(Aliased):
    isPrivate: bool = False
    status: Literal["free", "tentative", "busy", "oof", "workingElsewhere", "unknown"]
    subject: str | None = None
    location: str | None = None
    start: DateTimeTimeZone
    end: DateTimeTimeZone


class FreeBusyError(Aliased):
    message: str
    responseCode: str


class ScheduleInformation(Aliased):
    scheduleId: str
    availabilityView: str = ""
    scheduleItems: list[ScheduleItem] = []
    error: FreeBusyError | None = None


# =========================================================================== faults


class StoredHold(Model):
    """Minutehand's own: a person holds a file open for editing from a moment, for a while or for good, so every
    write to it is refused 423, as SharePoint refuses a locked file."""

    position: int
    item: str
    by: str = Field(description="The holder's email")
    from_time: int = Field(description="Simulated seconds since the epoch")
    until_time: int | None = Field(default=None, description="None: held for good")


class StoredFault(Model):
    """Minutehand's own: a call the scenario fails on purpose, and how many more times it will."""

    position: int
    call: str | None = Field(default=None, description="'METHOD /path prefix' or '/path prefix'; None: every call")
    error: str = Field(description="Graph's or the connector's own error code")
    status: int
    retry_after: int | None = Field(default=None, description="Seconds; set for a rate limit or an outage")
    remaining: int | None = Field(default=None, description="None: every call")
    from_time: int = Field(description="Simulated seconds since the epoch from which it applies")
    only_rich: bool = Field(default=False, description="Only a connector POST: a send, a reply or a new conversation")
    without_id: bool = Field(default=False, description="Answered as sent, with no id; only a connector POST")
