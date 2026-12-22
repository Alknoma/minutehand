# Slack provider

Written from Slack's public Web API, Events API and interactivity reference, by reading it. No vendor code or example
payload was copied; every body and error text here is this provider's own.

## Scope

It answers what a Slack app needs: a bot that reads and writes conversations, is told what people do by the Events
API, and is used through buttons, person pickers, modals and slash commands.

Hosts: `slack.com` and `*.slack.com` (the Web API at `/api/<method>`, `files.slack.com` for `url_private`,
`hooks.slack.com` for a `response_url`, `wss-primary.slack.com` for Socket Mode).

| Call | Answered |
|---|---|
| `auth.test` | the workspace the token is for: its team id, name, bot user and bot id |
| `users.list`, `users.info`, `users.lookupByEmail` | the workspace's members; an absent person's status set (below) |
| `users.profile.get`, `users.getPresence`, `dnd.info` | a person's status, presence and do-not-disturb |
| `conversations.list/info/open/members/history/replies`, `users.conversations` | channels, IMs and group DMs of the workspace |
| `conversations.create/join/invite/kick/leave/archive/unarchive/rename/setTopic/setPurpose` | the agent makes and changes channels, with Slack's errors |
| `chat.postMessage/postEphemeral/update/delete`, `chat.getPermalink`, `reactions.add/remove/get/list`, `pins.add/remove/list` | as Slack keeps them |
| `chat.scheduleMessage`, `chat.scheduledMessages.list`, `chat.deleteScheduledMessage` | posted at `post_at` on the run's clock (`Manifest.books_work`) |
| `files.getUploadURLExternal`, the POST to its upload URL, `files.completeUploadExternal`, `files.info/list/delete` | `files_upload_v2`; the bytes kept as sent |
| `views.open/update/push/publish` | modals opened with a press's `trigger_id`, stacked up to three views, the Home tab |
| `oauth.v2.access` | the install's code exchanged for a bot token of the workspace it is for |
| `apps.connections.open` | a `wss://wss-primary.slack.com/link/?ticket=…` URL |

Every other method Slack lists (343 of them) is refused 501 `not_implemented`, naming the method (`methods.py`), and
an argument of a served method the fake does not model is refused the same way, naming the argument
(`app.UNSERVED_ARGUMENTS`). `CLAIMS.md` gives the source of every behaviour, and the credential checks Slack makes
that this fake deliberately does not: any token, or none, is answered.

Pushed to the app (`PushesEvents`, `PushesPresses`), signed with the world's signing secret: messages in a DM,
a channel or a thread, `app_mention`, `message_changed`, `message_deleted`, `reaction_added`,
`member_joined_channel` (a person joining, the bot being added), `app_home_opened`, slash commands, `block_actions`
and `view_submission`. What the agent's own calls cause is pushed after the call is answered (`pushing.py`,
`ListensForAgent`): `channel_created`, `member_joined_channel`, `member_left_channel`, `channel_rename`,
`channel_archive`, `reaction_removed`, `file_shared`, `file_deleted`. Each event is sent only when the agent file's
Slack target subscribes to it (`subscribes`, the app manifest's bot events: `message.channels`, `message.groups`,
`message.im`, `message.mpim` for messages by conversation, any other by its type; `PushesSubscribed` tells the run
whether a person's act is sent at all, so one that is not wakes nothing). A person answering the agent outside a DM
names it (`<@bot> …`), so the answer is an `app_mention` too. An agent's message in a channel is addressed to the
members it names, the root author of the thread it answers and whoever's command or control it answers
(`SlackWorld.addressed_emails`); only they are asked. `credential` (`MintsInboundCredentials`) signs a request a test builds itself:
`X-Slack-Request-Timestamp` and `X-Slack-Signature` for a given body and timestamp.

Socket Mode (`ServesSockets`, `socket_mode.py`): an agent whose Slack target says `delivery: socket_mode` names no
URL. It opens the URL `apps.connections.open` handed it through the proxy, which sends the upgrade to the provider's
socket server; every connection is let in, whatever ticket it carries, and told `hello`. Every event above that is
pushed to a request URL goes instead on the agent's newest connection as an `events_api` envelope (a press and a
submission as an `interactive` envelope whose acknowledgement may carry the answer to the submission), and the push
waits for its acknowledgement: unacknowledged for three seconds it is sent again as a new envelope with `retry_attempt`
counted up, three times, and then fails the agent; an event due with no connection open for 30 seconds fails it
too. Every message either way is recorded by the proxy
(`Exchange.frame`).

Faults (`SlackSeed.faults`): `ratelimited` with `Retry-After`, or any of Slack's error codes, per method, counted,
from an offset, optionally only for calls carrying blocks.

## Workspaces

A world is one workspace, `T0WORKSPACE` with bot user `U0AGENTBOT`, that answers any token, or none, as its bot,
unless its seed says otherwise:

```json
{"workspaces": [
  {"team_id": "TACME", "bot_user_id": "UACMEBOT", "bot_id": "BACME", "domain": "acme", "tokens": ["xoxb-acme"]},
  {"team_id": "TBETA", "bot_user_id": "UBETABOT", "bot_id": "BBETA", "domain": "beta", "tokens": ["xoxb-beta"],
   "members": ["sofia"], "oauth_code": "code-beta"}
]}
```

- A workspace's `tokens`, and the tokens its own install minted, select it: the token decides which workspace a call
  is answered in. Any other token, or none, is answered in the first workspace that lists no `tokens`, else in the
  first workspace. No token is ever refused.
- Two worlds with different team ids and tokens share nothing: each world's store is its own, and the proxy routes
  each token to the world that claims it.
- Within one world, each workspace has its own members (`members`, every person when left out), its own user ids for
  the same person, its own `#general`, IMs and channels. The default workspace's ids are those of earlier versions.
- A person's push comes from the first workspace they are a member of; a happening naming a channel comes from the
  first of their workspaces holding that channel with them in it; a reply, an edit, a delete or a press comes from the
  workspace of the conversation it is in. A seeded channel is in the first workspace holding all its members and
  authors.
- `oauth.v2.access` answers the workspace whose `oauth_code` the code is, else the first.

## People while the world is open

`ChangesPeople`: `deactivated` and `reactivated`. A deactivated account stays in `users.list` with `deleted: true` and
cannot be opened a DM with (`user_disabled`). Slack has no way to remove an account, so `removed` is refused as
unsupported.

An absence the scenario gives a person (`Person.absences`, anchored as the checks anchor it: at the start, or at the
agent's first message to them) shows while it lasts: its reason, when it has one, as `status_text` with
`status_expiration` at its end; `users.getPresence` `away`; `dnd.info` snoozed until its end. Nothing the scenario did
not give is written into the status.

## What it does not do

- Enterprise Grid: a person in two workspaces is two unrelated users, and no shared channel spans workspaces.
- `X-Slack-Request-Timestamp` on a push is the agent's own clock as the request is sent (its sandbox's, which runs
  ahead of the run's by the real time the agent spends starting and working), as an app's verifier needs; `ts` and
  `event_time` are simulated.
- Opening the Home tab writes only a read, so `act` with `opens_agent` is pushed and then answered 409 by the control
  API ("recorded nothing").
- No user tokens of their own: any token acts as the bot, a declared Slack sign-in included.
- Over Socket Mode a slash command (`slash_commands`) on a socket-mode target is refused. Slack never asks the agent to
  reconnect
  (`disconnect`), and a connection is not routed to its world in `minutehand serve` (the upgrade carries no
  credential), only under `minutehand run`.
- The app's own `chat.postMessage`, `chat.update` and `chat.delete` push no event back to it.
- The methods most worth serving next, by how prominently Slack's guides and SDKs feature them: `bookmarks.*`, and
  for agents `assistant.threads.setStatus` and `chat.startStream`/`appendStream`/`stopStream`.
- A modal's stack takes a trigger from a `view_submission`; a button inside a modal is not a press the scenario can play,
  so `views.push` is tried with the trigger a submission hands the agent.
- A scheduled message posts in a run; in `minutehand serve` no booking fires, so it is listed and never posted.
