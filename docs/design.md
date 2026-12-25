# Minutehand

Reconciled with the code on `refactor/no-key-management`, 2026-10-22. Every code block below is quoted from `src/minutehand/` as it stands. Each part says whether it is built and tested, built with a known limit, or designed and not built. Results of one-off spike scripts, which are not in this repo, are kept only in "Evidence".

## Abstract

Minutehand is how a team builds its own proactive agent and finds out whether it works. It runs the agent through simulated days of work against fake Slack, trackers and document stores, with people who answer late or not at all, and then measures how well the agent carried the work.

Two pillars, in this order:

1. **Evaluating proactive effectiveness.** What the agent did and when, against what the world did and when, judged by the rules the team writes for its own agent. Minutehand states the facts; whether a follow-up was late, a reminder one too many, or an answer acknowledged too slowly is the team's policy, written in YAML (`docs/assessments.md`). A rule may name the design that fixes what it finds.
2. **Rewind.** Any run can be restarted from any moment with the prompt, the model, the people or the world changed, and played forward again. The record holds everything the agent ever received, so a fork plays the agent's recorded inputs into a fresh sandbox up to the checkpoint and the agent stands where it stood; its memory, kept through one import (`minutehand.agent.store`), is the run's log as of that moment. Nothing is asked of the agent.

Every agent runs unchanged in a sandbox whose clock and network Minutehand owns ("A sandbox whose clock Minutehand owns"). Minutehand is one process beside it: it intercepts the agent's outbound API calls, owns the clock, plays the people and records every change. A coding agent reaches it over MCP, so "simulate it and fix what it finds" is a loop that needs no person in it.

## What exists

Tests are `def test_` functions counted per directory; `uv run pytest -q -n auto` runs every one not marked `packaging` (a package index and Docker: the sdist, the wheel and the image as a user installs them), `docker` (an emulator in Docker), `benchmark` (minutes) or `browser` (headless Chromium), with sockets disabled except to `127.0.0.1`, `::1` and `localhost`.

| Part | What it does | State | Tests | Known limits |
|---|---|---|---|---|
| Contracts: `domain/`, `ports/` | The models and protocols every other part is written against | Built and tested | 16 (`tests/test_scenario.py`, `tests/test_clock.py`) | No check declares `Needs.COMMITMENTS`. Only the agent file carries a `version`. |
| World store: `adapters/store/sqlite.py` | Append-only log of events, entity versions, calls, replies and the agent's spans; every body of 512 bytes or more and every snapshot file kept once, by SHA-256; forks share it; a refused fork is discarded with the bytes only it held; what a model was shown for a person kept beside the call; `minutehand runs`, `checkpoints`, `pin`, `gc` | Built and tested | 57 (`tests/test_sqlite_store.py`, `tests/test_store_spans.py`, `tests/test_store_bodies.py`, `tests/test_store_snapshots.py`, `tests/test_housekeeping.py`, `tests/test_world_file_sharing.py`) | The file carries schema version 12 in `user_version`, reads 10 and 11, and refuses any other. Bytes are shared within one world file (a root run and its forks), not across root runs. No catalog of runs. |
| External emulators: `domain/emulator.py`, `adapters/emulator/`, `application/emulators.py` | A host declared `forward` is sent to a fake outside Minutehand (any language, a process or a container), through a loopback relay to its TCP port, Unix socket or HTTPS server; started or attached to, waited on (HTTP, TCP or log readiness) and health-checked; its answers told apart (`Exchange.outcome`); its failure answered 502/504 naming it and stopping the run `ENVIRONMENT_FAILED`, exit 2; its health changes in the log and the export; its OTLP received and joined by the forwarded `traceparent`; one per `serve` shared by worlds. See `docs/external-emulators.md` | Built and tested | 14 functions, 20 cases (`tests/emulators/` 12, `tests/serve/test_emulator_worlds.py` 2), and 1 marked `docker` (stripe-mock) | Its state is neither scored nor rewound: a fork after its first use is refused. Never restarted. Not seeded from the scenario, and people cannot act on it. |
| Proxy: `adapters/proxy/` | mitmproxy embedded in the process: answers claimed hosts, tunnels, edits or records model APIs, captures declared outbound hosts, refuses the rest; hands the agent one CA bundle (public roots plus its own CA); remembers the agent's latest call for settling; takes connections a container redirects to it; sends a claimed host's gRPC calls and WebSocket upgrades to a server of its provider's on a loopback port (`adapters/proxy/local.py`) and records each call and each message | Built and tested | 82 (`tests/proxy/`), and 1 marked `docker` (`tests/providers/slack/test_slack_redirected_container.py`), and gRPC and WebSockets through the providers that serve them (`test_cloud_tasks_grpc.py`, `test_slack_socket_mode.py`) | One proxy per process. A client that ignores proxy settings is captured all the same in a sealed sandbox (`sandbox/seal.sh`, "Transparent capture"), or given a base URL (`/_host/<host>`, below), or, in a Linux container, captured by a redirect to a second listener; otherwise a call it made that the agent's telemetry names fails the run (`around_proxy`). Model API calls are recorded as spans unless `--tunnel-model-calls` says otherwise. A tunnel is relayed as bytes, never decrypted: a request on it is seen and held until a TLS record comes back that is not of a TLS 1.3 server's session tickets, judged record by record from their headers (`adapters/proxy/tunnel.py`). Unary gRPC methods only, and gRPC needs `minutehand[grpc]`. A WebSocket connection is routed to its world only under `minutehand run`. |
| Outbound capture: `domain/outbound.py`, `adapters/proxy/capture.py`, `application/outbound.py` | Hosts that are not places the agent keeps state, declared per agent or per standing world: `acknowledge` (answered here, never sent), `pass_through` (sent on, both sides kept), `replay` (answered from a run's recording); `--capture-unknown` for a first run; a send read as a message to a person. See `docs/capture.md` | Built and tested | 41 (`tests/capture/` 28, `tests/checks/test_captured_messages.py` 5, `tests/e2e/test_capture_run.py` 3, `tests/e2e/test_example_capture.py` 1, `tests/serve/test_capture_worlds.py` 3, `tests/model/` 1) | People answer a captured send only when its declaration says how (`replies`); the standing mode's `act` cannot answer through one. Replay matches a body by its hash, so an unlisted timestamp or nonce misses. Discovery mode sends for real. |
| Slack provider | 50 Web API methods, the other 345 Slack lists refused 501 by name (`tests/providers/slack/test_slack_method_coverage.py`), `response_url`, `url_private`; the Events API shapes listed in "Slack: what is served", plus edits, deletes, reactions and joins; buttons, person pickers, modals and slash commands pushed as interactivity payloads and the agent's answers applied; Socket Mode (`apps.connections.open`, events as `events_api` and presses and submissions as `interactive` envelopes on the agent's WebSocket, acknowledged or sent again); the events the agent's own calls cause pushed to it; only the event types the agent file's Slack target subscribes to (`inbound[].subscribes`); scheduled messages as dispatch-table bookings; files by the v2 flow with the bytes kept as sent; seeded channels, history, threads, files, guests, bots and deactivated accounts; scenario-declared faults including `ratelimited` with `Retry-After` | Built and tested | 365 (`tests/providers/slack/`), most through the real proxy with stock `slack_sdk`, Socket Mode with its `SocketModeClient`; and 1 whole run on Socket Mode (`tests/e2e/test_whole_run.py`) | Workspaces are per world (`SlackSeed.workspaces`, see its `README.md`); with none declared, one workspace in which any token, or none, acts as the bot: no credential is ever refused (`CLAIMS.md`). `X-Slack-Request-Timestamp` is real time while `ts` and `event_time` are simulated. Over Socket Mode `events_api` and `interactive` envelopes: a slash command to a socket-mode agent is refused. A scheduled message posts in a run, not in `minutehand serve`. See "Slack: what is served". |
| Asana provider | 51 of the 251 operations of Asana's OpenAPI document over users, teams, workspaces, projects and their members, sections, custom fields and their settings, tags, tasks, subtasks and stories, and `/-/oauth_token`; the other 200 (webhooks, events, attachments, portfolios, goals among them) answer 501 by name; a scenario's Asana seed; a declared status source; people acting on seeded tasks; see its `CLAIMS.md` | Built and tested | 139 (`tests/providers/asana/`) | Credentials are not enforced: a seeded token acts as its person, any other or none as the agent. `opt_fields` answers exactly what it names, and a field the provider never answers is 501 by name; `html_notes` is refused (Asana documents neither conversion). A bare `custom_fields` in `opt_fields` answers each field's compact record with its value. Every refusal is in Asana's documented or reported words, or refused by name (CLAIMS.md). No system stories (assigned, moved, completed) are written. |
| Linear provider: `adapters/providers/linear/` | Linear's one GraphQL endpoint at `api.linear.app/graphql`, from its published schema (`packages/sdk/src/schema.graphql` at `c63e12e`): 20 of its 167 query root fields (viewer, organization, users, teams with members and memberships, workflow states, labels, comments, cycles, issues by UUID or identifier, `issues(filter:)`, `searchIssues`, the priority values) and 10 of its 351 mutations (issues created, updated, deleted to the trash, labelled and unlabelled, comments, relations, labels, teams and memberships), every other root field, and every field, argument and input key of a served type not acted on, refused 501 by name; named fragments and operations chosen by name; Linear's filters and Relay pages; Linear's recorded validation, parse, not-found and argument-validation errors; a scenario's `LinearSeed`; people moving issues through their team's workflow states (`ActsOnTickets`), carrying assigned issues as work ranked by priority and held back by blocking issues; see its `CLAIMS.md` | Built; its suite and the conformance cases for it are not yet green | `tests/providers/linear/`, `tests/conformance/drivers/linear.py`, `tests/serve/test_linear_keys.py` | Credentials are not enforced: a seeded key acts as its user, any other or none as the agent; under `minutehand serve` a key sent as the whole `Authorization` header, Linear's form for a personal key, routes the call to the world claiming it (`Manifest.bare_authorization`). A deleted issue is in the trash: gone from its team's issues and recorded as a delete, still answered by `issue(id:)`. Rate limits, webhooks and issue history are not served. `searchIssues` matches text only and needs `orderBy` (relevance by meaning is refused by name). A case whose answer no page, schema description or recording of api.linear.app gives is a 501 naming it. |
| YouTrack provider | 57 of the 194 operations YouTrack's OpenAPI description lists for its issues, projects, fields, users, tags, links, commands, activities and agile boards, each at `/api` and `/youtrack/api` (the other 137 answer 501 naming the operation), and 9 Hub routes at `/hub/api/rest`: issues, custom fields of every single-valued type with per-project bundles, defaults and required flags, comments, tags, links, activities read from the log, projects and their fields, the instance's fields and bundles, users, commands, `issuesGetter/count`, a project's team joined at `team/ownUsers`, a project's time-tracking settings, the agile boards (`GET /agiles`) with their estimation fields and projects; Hub's users, instance groups, permissions cache and OAuth tokens (Hub holds no YouTrack project or team since 2026.1); the query language as YouTrack's pages describe it, every shape tested through the proxy; people acting on seeded issues (`ActsOnTickets`) | Built and tested | 205 (`tests/providers/youtrack/`, 468 cases with parameters; most through the proxy) | Only a seeded `*.youtrack.cloud` or `*.myjetbrains.com` host is reached: a self-hosted instance's own host cannot be declared. Multi-valued fields (`enum[*]`, `user[*]`, `version[*]`), text fields, work items, attachments, saved searches, sprints and every agile board operation but the listing are not served; a board's columns, swimlanes, owner and sharing are not held. No credential is checked and no permission enforced, but a tag is seen and used only by its owner and whom it is shared with (a seeded label is shared with All Users, a tag the API makes is its maker's alone). A request whose answer YouTrack neither documents nor shows on its public instance (recorded in `tests/providers/youtrack/data/observed/`) is a 501 naming it. A project template's fields of types not held (Default's Subsystem, versions and build; Scrum's multi-valued Priority and Sprints) are not attached. Wording of 429 and several 400s, the activity item `$type`s for tags, links and summary, and the default issue order are not verified against the real service. |
| Google Workspace provider: `adapters/providers/google_workspace/` | Drive v3 (files incl. multipart, media and resumable uploads, export, copy, permissions, comments, about, drives, changes, channels), Docs v1 `documents.get|create|batchUpdate`, Slides v1 `presentations.get|create|batchUpdate`, Gmail v1 (`messages.send|list|get|modify`, `threads.get|list`, `labels.list`, `getProfile`, `history.list`; search operators), Calendar v3 scoped from its discovery document, every other method and parameter refused 501 by name (`events.insert|get|list|patch|update|delete` with guests, sync tokens, `If-Match`, `showDeleted` and `eventTypes`; recurring events (one RRULE, expanded into instances with `singleEvents`, an instance read by its id); out-of-office events, declining conflicting invitations as their `autoDeclineMode` says; all-day events, `events.watch` and `channels.stop`, `freeBusy.query`, `calendarList.list|insert`, `calendars.get|insert`, `acl.insert|list`), Google's `/token` and `/revoke`, OAuth2 v2 `userinfo`, the `iamcredentials` boundary lookup; per-user My Drives, mailboxes and primary calendars, secondary calendars shared by ACL, shared drives; seeded emails and events (timed or all day, recurring, out of office, with their own `iCalUID`), each person's primary calendar in its seeded time zone, and seeded secondary calendars (a public holidays calendar) on their readers' lists; a person's reply to the agent's email landing in its mailbox, and a guest's Yes, Maybe or No on its invitation, at their moment (`LandsReplies`); a person's change to a document at its moment, pushed to a `changes.watch` address; a change to an event on a watched calendar, the agent's own or a guest's answer, pushed to an `events.watch` address, and every push recorded with how the address answered; declared faults; see its `CLAIMS.md` | Built and tested | 152 (`tests/providers/google_workspace/`; 23 run Google's own clients in a process of their own through the proxy) and 1 whole run (`tests/e2e/test_mail_and_calendar_run.py`) | No credential is enforced: any token, or none, acts, a seeded one as its person and any other as `WorkspaceSeed.unknown_credentials_act_as` (by default the scenario's owner); a credential is matched by name, never by signature. `httplib2` reaches the proxy only when PySocks is installed beside it. No Sheets API (a Sheet is exported as CSV, TSV or xlsx, one worksheet of its cells as text). Drive does not notify the agent of its own changes (Calendar does). Docs has no headers, footers, footnotes or suggestions, and images are never fetched. Content is capped at 5 MiB per file. Gmail pushes nothing (`users.watch`, which delivers through Pub/Sub, answers 501): an agent polls its mailbox. A push address must be HTTPS, as part of Google's request shape, and the receiver's certificate is never checked; a push is never retried, since Google documents no schedule. No drafts, user labels or attachments by id; one instance of a recurring event is not changed or deleted on its own (501), a guest whose calendar already holds another event under an event's id is not invited to it (501), and a recurrence holds one RRULE line. A reply landing in a standing world (`minutehand serve`) is refused, since only the run loop lands one. |
| Microsoft provider | Identity platform sign-in (client credentials, authorization code, refresh) issuing RS256 JWTs from a published key; the Bot Framework connector (10 routes) and its OpenID metadata; Graph `v1.0` for users, teams, channels, chats and messages, SharePoint and OneDrive files (sites, drives, items by id and path, children, 302 downloads, simple and session uploads, folders, move, copy, delete, invite, links, search, `delta`), subscriptions with the validation handshake; people's messages, edits, deletes, reactions, joins, installs (`PersonAddsAgent`) and card presses pushed with a Bot Framework JWT; people's file changes (`ChangesDocuments`) notified to subscriptions (`NotifiesChanges`); Outlook mail (`sendMail`, messages listed with the filters and orderings clients send, read, marked read, replied to, `delta`, subscriptions on a mailbox) and calendars (events, `calendarView` and its `delta`, of the mailbox or one of its calendars, calendars made and shared, an event's reminder kept as sent, `getSchedule`, answers, subscriptions on a mailbox's events notified of every created, updated and deleted event), a sent email being the agent's ask threaded by `conversationId` and an invitation its ask of each attendee; people's replies by email into the mailbox they answer and their Accept, Tentative or Decline on an invitation at its moment; `MicrosoftSeed.mailbox`, `.emails`, `.events`, `.faults`, `.holds` and `.time_zones` (a mailbox's time zone, answered by `mailboxSettings`) | Built and tested | 116 (`tests/providers/microsoft/`), one a whole run of an agent emailing a person and booking her (`test_microsoft_outlook_whole_run.py`), through the real proxy with plain `httpx`, PyJWT and `python-docx` | Graph is gated by its own published OpenAPI description: 224 of the 2,103 operations kept for the claimed resources are served, every other one refused by name (501). Credentials are deliberately not enforced: any secret, client or token works. A sign-in token's lifetime is this machine's time (the fake checks it when the agent presents it); an activity's bearer token is issued at the run's clock, which the agent's verifier checks it against. Ids derive from the scenario's name. No comments on files and no record-shaped documents. No drafts, attachments or recurring events; an event is one item seen from every attendee's calendar; a person's email is only ever a reply. A real client's adapters were run against it once, outside this repo (see Evidence). See the provider's `README.md`. |
| Jira provider | Jira Cloud REST v3 and Agile 1.0 at `<site>.atlassian.net` and `api.atlassian.com/ex/jira/{cloudId}`: issues, transitions through per-project workflows and screens, comments in ADF, changelog, links, JQL search, projects, users, project membership by role, boards and sprints; tokens at `auth.atlassian.com`; people's acts (`ActsOnTickets`); `JiraSeed.rate_limits`; every other operation of Atlassian's reference for those resources refused by name (`surface.py`, 45 of 212 served) | Built and tested | 182 (`tests/providers/jira/`, 392 cases with parameters) | Credentials and permissions are not enforced: any credential, or none, is let in, a seeded one acting as its account and any other as the agent; project membership still decides what a caller sees. No webhooks, no API v2. Link direction read from Atlassian's reference, not verified live. See its `README.md` and `CLAIMS.md`. |
| Azure DevOps provider | Azure DevOps Services REST api-version 7.1 at `dev.azure.com`, `vssps.dev.azure.com` and `vsaex.dev.azure.com`, the organization the first path segment: work items (create, get, JSON Patch update, delete, batch), WIQL (a flat subset, refused by name past it and wherever the pages leave the answer unsaid), comments, work item types with states and transitions of the Agile, Scrum and Basic processes, projects (create as an operation), teams and members, iterations, Graph users and user entitlements, `connectionData`; people's acts (`ProvidesTransitions`, `CarriesWork`); `AzureDevOpsSeed.rate_limits`; every other operation of seven descriptions of MicrosoftDocs/vsts-rest-api-specs (commit `adb28786`) refused by name (`surface.py`, 28 of 214 served) | Built and tested | `tests/providers/azure_devops/` | Credentials and permissions are not enforced: a seeded personal access token acts as its user, anything else as the agent. No service hooks. Undocumented list orders (projects, teams, users) are the fake's own. See its `README.md` and `CLAIMS.md`. |
| Notion provider | Notion API `2022-06-28` and `2025-09-03` (one data source per database) at `api.notion.com`: pages, blocks, databases, data sources and their queries, search, users, comments, OAuth tokens (27 of 65 operations; the other 38 of Notion's OpenAPI document, and every other version, answer 501 by name; every validation message Notion's reported words or refused by name); seeded workspaces, integrations and what is shared with them; people's changes (`ChangesDocuments`); integration webhooks (`NotifiesChanges`), verified and signed; `NotionSeed.faults`; see its `CLAIMS.md` | Built and tested | 115 (`tests/providers/notion/`; most through the official SDK) | Credentials and capabilities are not enforced: any token, or none, acts as an integration. Webhook signing, verification and payloads are written from the reference, not verified live; events are not aggregated, delayed or retried. A person cannot move or share a page. See its `README.md`. |
| GitHub provider: `adapters/providers/github/` | REST at `api.github.com` (`/user`, `/user/repos`, a repository, its languages, branches, contents, blobs, trees and commits, references (`git/refs`, `git/ref`), a pull request's requested reviewers, code search with text matches, `/rate_limit`, installation-token exchange) and `/graphql` (`viewer`, `repository`); every other operation of GitHub's REST description for those resources refused by name (501), held against a committed subset of that description; any credential accepted (credentials deliberately not enforced; visibility is world data); `ETag` and `If-None-Match`; primary rate limits counted per user and per address in the store; seeded faults (`rate_limited`, `secondary_rate_limited`, `server_error`); see its `README.md` and `CLAIMS.md` | Built and tested | 325 (`tests/providers/github/`) | Repository reads and the tracker (issues, comments, labels, pull requests, reviews, review requests, merges, contents writes, branches made at a commit), people acting on it through the transitions port (an assigned issue is work they carry; a draft waits on its author, marked ready only where a take says; an approved one waits on its author to merge) and the webhooks that tell the agent of it; no milestones, no OAuth web flow. A GraphQL query costs one point. Every branch and commit shows the head's files, except a branch with commits of its own. The seed comes beside the scenario (`GitHubProvider.seed_with`), not from it. |
| AWS provider: `adapters/providers/aws/` | moto in the process, on the run's clock, for EventBridge Scheduler and SQS; every operation of botocore's `scheduler` and `sqs` models served or refused by name, every other AWS service refused; EventBridge Scheduler bookings become wakes delivered to SQS; an SQS long poll held and answered on the run's clock ("A call that waits on the world"); no credential checked; see its `CLAIMS.md` | Built and tested | 77 (`tests/providers/aws/`) and whole runs (`tests/e2e/test_booked_on_aws.py`, `tests/e2e/test_long_poll_run.py`) | AWS's own state lives in moto's memory and cannot be rewound; each run's app takes a fresh AWS account, so a fork starts with none of its parent's queues. A target other than an SQS queue in the run's account is refused at `CreateSchedule`. An SQS queue URL or `QueueOwnerAWSAccountId` naming another account, and a queue URL of another region than the endpoint's where the endpoint's region holds a queue of that name, are refused by name. In a standing world a long poll that finds no message is refused by name, since nothing moves its clock while the call waits. |
| Google Cloud Tasks provider: `adapters/providers/google_cloud_tasks/` | Queues and HTTP tasks over the REST API and over gRPC, the client's default, from the same operations and world; a task's `scheduleTime` booked as a wake and delivered as an HTTP call to the agent's handler with Cloud Tasks' headers; a non-2xx answer retried with the queue's backoff until its attempts run out; a task's name taken for 24 hours after it ran or was deleted; every method of the v2 discovery document and of the gRPC service served or refused by name; queues seeded by `CloudTasksSeed`; see its `CLAIMS.md` | Built and tested | 40 (`tests/providers/google_cloud_tasks/` 36 through the real proxy with Google's own `google-cloud-tasks`, 11 on its REST transport and 5 on gRPC; `tests/e2e/test_cloud_tasks_run.py` 4 whole runs, one on gRPC) | gRPC needs `minutehand[grpc]` (grpcio and Google's messages); without it a gRPC call is answered UNIMPLEMENTED, saying so. Tasks asking for signed OIDC or OAuth tokens, App Engine tasks, `tasks:run` and batch calls answer 501. Only a task URL on this machine is called. |
| reCAPTCHA Enterprise provider: `adapters/providers/recaptcha_enterprise/` | `projects.assessments.create` answered from the tokens `RecaptchaSeed` declares, as a browser's grecaptcha minted them (action, score, hostname, reasons, when minted), with Google's invalid reasons where the world decides them: an unseeded token MALFORMED, none MISSING, one assessed again DUPE, one minted more than two minutes before on the run's clock EXPIRED; `RecaptchaSeed.unseeded` the verdict for any other token, a fresh one each time; every assessment a RECORD entity under its token; every other method of the v1 discovery document refused 501 by name; see its `CLAIMS.md` | Built and tested | 15 (`tests/providers/recaptcha_enterprise/` through the real proxy with Google's discovery client and `google-auth`; `tests/serve/test_google_user_credentials.py` signed in with `authorized_user` ADC, shared with FCM) | REST only (Google's Python client speaks gRPC only, which is answered UNIMPLEMENTED). Site keys, firewall policies, account defender, fraud prevention and annotations answer 501; `UNEXPECTED_ACTION`, `KEY_MISMATCH`, `DOMAIN_MISMATCH` are never answered. |
| Resend provider: `adapters/providers/resend/` | `POST /emails` accepted as Resend documents it (`from`, `to`, `subject` required, at most 50 recipients, tag alphabet, an attachment's `content` or `path`, an `Idempotency-Key` that sends once in 24 hours) and kept as a RECORD entity under `emails`, which a test reads to see the email a person would have received; `GET /emails` and `GET /emails/{email_id}` read them back; every other operation of Resend's OpenAPI description refused 501 by name; see its `CLAIMS.md` | Built and tested | `tests/providers/resend/` through the real proxy over plain HTTPS, and the coverage test against the committed description | No delivery: a world keeps what it would send. Templates, topics, batch sends, receiving, domains, audiences and the rest answer 501; no API key is checked. |
| Firebase Cloud Messaging provider: `adapters/providers/firebase_cloud_messaging/` | The FCM HTTP v1 `projects.messages.send` to a registration token `FcmSeed` declares `active` or `unregistered` and issued for one Firebase project: a delivered message answered with its name and kept as a RECORD entity under its registration (token, data, notification, webpush headers, the request verbatim); an unseeded token 400 INVALID_ARGUMENT, an unregistered one 404 UNREGISTERED and one sent under another project 403 SENDER_ID_MISMATCH, with the `FcmError` details `firebase-admin` raises `InvalidArgumentError`, `UnregisteredError` and `SenderIdMismatchError` from; `validate_only` validates and sends nothing; exactly one target, string data values and the 4096-byte data limit enforced; see its `CLAIMS.md` | Built and tested | 16 (`tests/providers/firebase_cloud_messaging/` through the real proxy with `firebase-admin` and `google-auth`; `tests/serve/test_google_user_credentials.py`) | Topics, conditions and Firebase Installation IDs answer 501, as do topic subscriptions; platform overrides are kept, not validated. |
| Run loop, fork, playback, files: `application/`, `adapters/agent/delivery.py` | Plays a scenario on the run's clock, every agent in its sandbox, with people's acts on seeded tickets at their moments; forks a finished run from a checkpoint, with its own seed and pinned reply times, the agent's sandbox played back to the checkpoint from its recorded inputs (`application/playback.py`), or started from the agent's own state saved there (`sandbox.export_state`, `application/agent_state.py`); keeps a run stopped by a signal, or whose process died, as `INTERRUPTED` (`application/interruption.py`, `minutehand close`, or a `fork` or `replay` of it, which closes it first) | Built; not run against a real sandbox (the patched gVisor is outside this repository), so no whole run is in the suite; a run, its interruption, its saved state and a fork from it run against a sandbox of shell commands over a clock file (`tests/test_interrupted_runs.py`) | `tests/orchestrator/test_moments.py`, `test_signing.py`, `test_agent_state.py`, `tests/test_scenario.py`, `tests/test_interrupted_runs.py` | A fork starts only at a checkpoint after which the agent did not go on writing its memory in the same wake. A fork of a run that used WebSockets, gRPC or a tunnelled model host is refused: the record cannot answer those. An agent whose calls depend on real-time pacing (a long poll loop) parts from its record on playback. A `PersonChange` withdraws a reply decided before the fork that had not landed by it, and asks again under the new behaviour. |
| People: `application/replier.py`, `application/moments.py`, `domain/people.py` | Every word a person says or decides, in a run and a standing world alike: a script of facts and intents whose words a model writes, conversing from their facts once the script is used, exact words where a step says `verbatim`; each moment drawn from the run's seed, the person and the ask, in a window of their available time; follow-ups, reminders, automatic replies while away; what each person can see of the world as their context (a Slack message with blocks as the text inside them, a table row by row, never its notification fallback: `slack/CLAIMS.md`); an agent's Slack or Teams message in a channel asks only the members it names, the root author of the thread it answers, and whoever's command or control it answers, never every member who can read it (`SlackWorld.addressed_emails`, `microsoft/connector.addressed`); a person's answer is checked against their facts and the work they carry, the text their own prompt was given, written again once from the same conversation when it goes beyond them, and never sent when it still does (they say they do not know); every model call kept with the world and replayed for the same context; work handed to a person carried to finished over their own time, one piece at a time, held back while what blocks it is unfinished (`docs/design-transitions.md`, phase 5). See "People" | Built and tested | `tests/orchestrator/test_moments.py`, `test_conversing.py`, `test_reply_draws.py`, `tests/model/`, `tests/serve/test_written_people.py`, `tests/transitions/test_work_progress.py` | The fact a relay must carry is checked as a substring (`Relayed.holding`, `{ask.facts}`): a relay that paraphrases the value itself is not counted. A follow-up is told from a new ask by its conversation (channel and thread), never by its text. |
| Minutehand's own model: `adapters/model/pydantic_ai.py`, `ports/model.py` | The model Minutehand's own calls go to (people's words, a declared service's answers, `--capture-unknown model`, `--judge`), through pydantic-ai: `MINUTEHAND_MODEL` names it as `provider:model` (`openai:gpt-5-mini`, `openai-chat:<model>` for any OpenAI-compatible endpoint, `anthropic:…`, `google:…`, `bedrock:…`, `azure:…`, `mistral:…`, `groq:…`, `cohere:…`, `xai:…`, `deepseek:…`, `openrouter:…`, `together:…`, `fireworks:…`, `ollama:…`), and the provider's own client reads its own variables from the inherited environment; Minutehand manages no key for any provider. A structured answer as one tool named for its class, sent back once when it does not validate; every call through an HTTP client that reads no proxy variable | Built and tested | 8 functions, 11 cases (`tests/model/test_pydantic_ai.py`: four providers' APIs stubbed on this machine), 2 (`tests/test_agent_inherits_environment.py`), and every test in `tests/model/` and `tests/checks/judged/` through it over the chat-completions stand-in | One extra per provider (`minutehand[openai]`, `[anthropic]`, `[google]`, `[bedrock]`, `[mistral]`, `[groq]`, `[cohere]`, `[xai]`); a missing one is refused naming it. Bedrock's client is boto3's, which takes no HTTP client of Minutehand's and reads the proxy variables itself. Tokens as pydantic-ai counts them. An error body is cut to 300 characters, never scrubbed of a key Minutehand does not hold. |
| The agent's memory: `minutehand/agent/` (`store`), `domain/memory.py`, `application/memory.py`, `application/restore.py`, the receiver's `/minutehand/agent/store` route | What the agent remembers, as JSON under string keys, through one import inert in production; under Minutehand every write recorded in the run's log and every read answered from it, so each run and fork has its own memory and a fork starts from its parent's at the checkpoint with no hooks; versioned writes that land only when no version the key holds is newer, in the receiver and both shipped backends; the agent's due records (`due:`), read at every decision of the next jump; a fresh empty SQLite file per run for each database of its own the agent file names | Built and tested (the store, versions, due records through whole runs and a fork); the fork's playback not run against a real sandbox | `tests/agent/`, `tests/orchestrator/test_due_records.py` | What the agent keeps outside the store is in its sandbox, which a fork plays back from the record ("Playback"). The package ships inside `minutehand`, whose own dependencies are heavy; it imports none of them. |
| Facts, assessments, ledger, scorecard, patterns: `checks/`, `domain/assessments.py`, `domain/items.py` | The facts of a run (`checks/facts.py`, the agent's calls among them); the assessment of every effect of the agent's by kind of item against the declared world (`checks/items.py`, deterministic, on every run; `checks/judged/review.py`, the shared reviewer, with `--judge`), each provider declaring its item types (`Manifest.item_types`); the team's YAML rules over the facts (`checks/assessments.py`); the checks that state the scenario's own words and the run's integrity (`expectations`, `near_miss_name`, `agent_contract_changed`, `around_proxy`, `unmatched_call`); the agent's own checks; the obligations ledger; `Effectiveness` (facts only); 10 patterns | Built and tested | `tests/checks/` (`test_item_checks.py` and `judged/test_review.py` over four runs of a model-driven agent in `tests/data/trial/`), `tests/providers/test_provider_item_types.py`, `tests/orchestrator/test_team_rules.py`, `tests/test_checks_on_reference_run.py`, `tests/e2e/test_around_proxy_run.py` | A deterministic check that leans on a threshold the declarations only imply is for review; whether an effect means what it should is the reviewer's reading, for review too. A dependency is read from the goal's words and a service's machine only: an order the goal does not tie to a decision is not held to one. |
| Telemetry out: `adapters/telemetry/otel.py` | Spans, a log record per finding, metrics, over OTLP | Built and tested | 18 (`tests/telemetry/test_otel_telemetry.py`) | World-event spans are emitted when a wake ends, not as calls arrive. |
| Telemetry in: `adapters/telemetry/receiver.py`, `otlp.py`, `forward.py`, `application/model_calls.py` | Receives the agent's own OTLP during a run, keeps its spans with the run, passes it on to where it went before, joins a world event to the model call that led to it, counts a call the agent exported and the wire recorded once | Built and tested | 19 (`tests/telemetry/test_receiver.py`, `tests/test_model_call_join.py`, `tests/e2e/test_agent_telemetry.py`) | OTLP over HTTP and, with `minutehand[grpc]`, gRPC on the same port. Metrics are dropped; a log record is kept only when it carries GenAI content. A span is placed in a wake by comparing its SDK's clock with this machine's. |
| Session and CLI: `session.py`, `cli.py`, `doctor.py` | `minutehand run`, `findings`, `fork`, `replay`, `runs`, `env`, `doctor` (which client libraries would go around the proxy); `--model-host` names a model API besides the three public ones; starts the agent's command (its sandbox) | Built; no whole run in the suite | `tests/test_doctor.py`, `tests/test_run_placeholders.py` | No whole run of any agent is tested: every agent runs in the sandbox, and the patched gVisor is not in this repository. Each sample is a fresh sandbox with a memory of its own. |
| Standing mode: `serve.py`, `application/standing.py`, `adapters/control/`, `adapters/proxy/worlds.py`, `adapters/proxy/credentials.py`, `minutehand.testing` | `minutehand serve`: one process holding many worlds at once for a test suite; each call routed to the world that claims its host, a world key its URL names (`Manifest.world_keys`), or a credential (including a JSON or form token request's refresh token, code, client id and secret, and client assertion); a control API under `/v1` that also fires a happening, presses a control, declares a provider's own faults and switches, seeds more into an open world, changes people's accounts and permissions, deletes a ticket as a person, mints the credentials a pushed request carries, resets a world in place and shows its raw state; its people as complete as a run's, every word and decision written by the server's own model when the world's clock passes it, each owed answer and model call listed on the world; a pytest client and plugin; a composite action for another repository's CI; the image serves by default | Built and tested | 158 (`tests/serve/` 149, `tests/testing/` 8, `tests/packaging/test_stack.py` 1) | Isolation is as fine as the credentials the services carry: one fixed token per stack means one world at a time. A base-URL call is routed as a proxied one. A call whose only claim is a `common` or `organizations` sign-in path, or a shared host with no credential, still reaches the default world only. A recorded call whose response body is binary is answered but not kept (see Known issues). Booked wakes are never fired. See `docs/serve.md`. |
| The sandbox: `domain/agent.py` (`Sandbox`), `application/sandbox.py`, `sandbox/` | Every agent runs in a gVisor sandbox whose clock Minutehand owns: born at the run's start, two control calls read whether it is idle and its clock and move its clock forward with every jump of the run's; with `hold` and `release` in the agent file, its clock held from the moment a wake settles until the next wake begins (`--hold-clock`, `--release-clock`), so the agent's own timers start no work between wakes; no deadline a task in it waits for is a wake (the agent's own come back as bookings with a scheduler, kept in the log); the patched gVisor (`sandbox/gvisor-sim-clock.patch`, `sandbox/build.sh`) and a lab container that runs the example in it | Built and run ("Evidence", 2026-10-22: the example agent's two worlds, a fork and the seal's probe, in the sandbox, on arm64; the two worlds and the probe again by the `sandbox` job of `ci.yml` on GitHub's x86-64 runner) | 11 (`tests/sandbox/test_sandbox_clock.py`), 3 (`tests/orchestrator/test_wakes_are_bookings.py`: a sandbox's deadlines wake nothing, a booking does, a fork delivers one still pending), 5 (`tests/orchestrator/test_clock_hold.py`: a timer due between wakes fires as the next begins, a save under the held clock is kept, no hold runs as before, a fork and a playback hold where the run did), 2 (`tests/proxy/test_names.py`); the whole runs are the `sandbox` job of `ci.yml` and the lab, not the suite | The sandbox's link is sealed by `sandbox/seal.sh` (its only way out is the proxy; "Transparent capture"). A fork is run in the sandbox by hand in the lab, not by the CI job. The hold is driven by the run loop only against fakes in the suite: no whole run has held a real sandbox yet. |
| Lints: `lints/` | `wall_clock`, `import_boundaries`, `enum_string_comparisons`, `boundary_dicts` | Built and tested | 27 (`tests/lints/`) | The enum-comparison lint judges a field by its name, not its type. |
| Inboxes in the agent's own product: `domain/inboxes.py`, `application/inboxes.py`, `adapters/agent/inboxes.py`, `adapters/agent/openapi.py` | What waits on a person in the agent's own product (an approval, a question on its page), read and decided as that person; an item is an ask, a decision its answer; what a person does in it unprompted (`uses`: a website's visitor opening a page, writing to the agent), played as a happening at its moment, fixed (`after`) or drawn per seed after the person's previous use (`gap`); templates or OpenAPI operations; `docs/inboxes.md` | Built and tested | 54 (`tests/inboxes/` 47, `tests/architecture/test_approvals.py` 7), and 2 driven in `tests/architecture/test_driven_approvals.py` | HTTP only; MCP is a designed second `kind`. An item raised and withdrawn between two readings is missed. A use's inputs are given word for word: no model writes them, and no person chooses a use of their own accord. |
| Scenario library: `src/minutehand/library/`, `domain/library.py`, `application/library.py` | Eleven ready-made scenarios with the team's goal, owner, person asked and answer as `{team.*}` placeholders; `minutehand scenarios`, `scenarios show`, `scenarios new`; see `docs/scenarios.md` | Built and tested | 22 functions, 113 cases (`tests/test_library.py` 18 functions, 51 cases; `tests/architecture/test_library.py` 4 functions, 62 cases, 60 of them one run each of a scenario against an example agent's behaviour) | Not graded and no pass mark. Conflicting answers are not in it. Three scenarios' main check never fires against either example agent. |
| The agent contract: `agent_api.py`, `schemas/`, `minutehand schema`, `minutehand validate` | One page of every touch point (`docs/agent-contract.md`), JSON Schemas of the files and of the exported record, an OpenAPI document of what an agent may implement, a file validated without a run | Built and tested | 7 functions, 10 cases (`tests/test_schemas.py`) | The older placeholders and dotted paths are listed as debt, not changed. |
| MCP tools: `adapters/mcp/`, `minutehand mcp` | The command line over stdio: every command a tool of the same name, its flags the parameters, generated from the parser; see "What a coding agent calls" | Built and tested | 4 (`tests/mcp/`; one speaks to the installed command over stdio with the SDK's own client) | Each call is a process of its own, as the command typed is. |
| Read model: `adapters/query/`, `minutehand query`, `trace`, `explain` | A run's (or a fork's) record as documented, versioned views over one SQLite database built on demand from the store's own readers, every body decoded: `actions`, `messages` with what the ledger knows of each, `recipients` in their working hours, `calls` with their bodies, `wakes` with their reasons, `dispatch`, `memory` over time, `stored`, `replies`, `model_calls` with tokens and declared prices, `findings`, `evidence`, `spans`; read-only SQL, a trace of the agent's acts and an explanation of one event, on the command line and over MCP; see `docs/querying.md` | Built and tested | 50 functions, 75 cases (`tests/query/`), on a run written by hand and its fork; 12 functions, 43 cases on real runs of the follow-up example and the reference agent through the installed command (`tests/architecture/test_read_model_on_real_runs.py`) | Built per process on first read and kept while the run's files are unchanged; a run with very many events is built in full before the first row. A message's sender among people is known only when a reply of theirs landed as it. |
| Export: `adapters/export/`, `minutehand export` | One run as one JSON record (`minutehand-replay-record/2`) for a reader outside Minutehand: the run's window and timezone, its scenario's owner, goal and deadline, the agent and the people with their Slack ids, every Slack conversation named and every message with its author, its first moment (a seeded one's own, before the run), its last words and when they last changed, the wakes as windows, the tickets and documents already written down (a Jira issue's key, a document's folders, a sheet's cells), the items put in a person's inbox and how each was decided, and what the agent created, changed or deleted itself; for a finished run, its stored verdict and each finding with the messages, actions and approvals its evidence names; a provider reads its own JSON (`slack/present.py`, `jira/present.py`), the rest is the store's events; its JSON Schema is `schemas/record.schema.json` (`minutehand schema record`); see `docs/exporting.md` | Built and tested | 17 (`tests/export/`), on a run seeded through the real Slack, Jira and Google Workspace providers | Conversations are Slack's: a run with messages in another chat is refused. An inbox item's content is its summary only. A message deleted by the run's end, an ephemeral one, or one by an account outside the scenario is left out, and the command says how many. |
| Run viewer: `adapters/web/`, `minutehand view` | One page for inspecting a run of any length: the verdict and headline numbers, the run over time it opens on (one axis at a picked scale, its rows the agent's wakes, its outputs in their results' colours and replies, and a list under it that follows it: a row a day, or at a day a row for each wake, output and reply), each output opening with what it was and what every check said of it, a canvas swimlane timeline on a page of its own that bins dense lanes by calendar unit, one view per measure, an inspector that opens for whatever is selected; a typed read-only JSON API over a state directory, its tables read from the run's read model (`adapters/query`); plain ES modules with d3 and Observable Plot vendored under `static/`, no build. See "The viewer" | Built and tested | 37 (`tests/web/`), of which 4 drive the page in Chromium (`-m browser`, the `browser` CI job) | Serves 127.0.0.1 only. Reads, never writes: a fork is taken from the command line or MCP, not the page. The timeline does not draw the parent's record after a fork's split; the forks view gives the fork's account instead. |
| Container image, generated providers, hosted | See their sections | Designed, not built | 0 | |

No fake's wire details have been verified against the real service. The providers are tested against the services' own client libraries (`slack_sdk`, `asana`, `google-api-python-client`, `boto3`) and not against the services.

## Positioning

**Claim:** Build your proactive agent yourself.

**The objection it answers:** "A proactive agent is a product somebody sells me. If I build one, I get a chatbot with a cron job, and I will not know what it is missing until it embarrasses me in front of a colleague."

**The answer:** what separates the two is know-how, and Minutehand hands it over. It runs your agent through the situations a proactive agent has to survive, shows where yours breaks, and names the design that fixes each break.

What is sold is the know-how, in three forms:

| Form | What it is | Where it comes from |
|---|---|---|
| **Scenarios** | The situations: a person goes quiet, a person is away, a date moves, an approval is declined, a weekly task recurs, a deadline closes in. Eleven ship as a library a team fills with its own goal and people (`docs/scenarios.md`) | Situations observed in production runs of a proactive agent |
| **Rules** | What going wrong looks like in each, as the team defines it: rules in YAML over the facts of a run, which the library scenarios ship as a starting point and the team edits (`docs/assessments.md`) | The failure categories those runs showed, and the incidents behind each guard |
| **Patterns** | The design that stops it, with a working implementation to read | Mechanisms a working proactive agent has |

A finding carries its pattern (`Finding.pattern`, from the rule's `pattern`), so the coding agent that reads "followed up 33 hours late" is handed "give every wait an expiry and wake on it" in the same answer.

**Facts in the core, measured against the world the team declared.** Minutehand holds no opinion of how agents in general should behave. When to follow up and how often, whether to acknowledge an answer, when to escalate and to whom, what counts as nagging: two teams with good agents answer differently, and a team that wants an agent which reminds every hour may have one. The core records what happened and when and states it, and it assesses every effect the agent had on the world against what the team's own files already declare: the goal and its deadline, the people with their facts, reply windows, hours and absences, the services with their descriptions and machines, the agent's own rhythm (`docs/assessments.md`, "What every run is assessed on"). Each item a provider holds is assessed by its kind (a chat message, an email, a ticket, a document, a calendar event, a service's item, a stored record), each finding names the declaration it was measured against, and nobody writes how an item is assessed: write the scenario, get the assessment. What the world cannot imply (a team's chasing budget, what it wants its owner told) is the team's to add as rules (`assess:`), beside the scenario's expectations (`expect:`), protected names and its own Python checks. The checks left in the core besides state the scenario's own words (`expectations`, `near_miss_name`) or whether the run can be trusted at all (`around_proxy`, `unmatched_call`, `agent_contract_changed`).

What it gets wrong: a judgement the declarations only imply is a threshold (a chase inside a reply window, a reaction slower than the agent's rhythm, reads that learned nothing), so such findings are for review and never fail a run alone; and meaning (an invented figure, a misreported decision) is a model's reading, for review too.

Monitoring is how the know-how is delivered. It is not the product.

## Problem

What a harness built for one agent ends up with, and what Minutehand is built not to be:

| What | Why it hurts |
|---|---|
| A run reports no pass or fail | The run's terminal reason is the only verdict, so a run that researched the wrong company, filed tickets under that name and sent a reminder 33 hours late ends as "turns exhausted". |
| The fakes run on the real clock | A fake that stamps from the machine's clock cannot follow a simulated clock: tickets filed on a simulated 30 August read as created on the real 24th. |
| The harness is welded to one agent | It imports the agent's action selection and scheduler and writes the simulated time into the agent's own database, so it tests no other agent and cannot tell the agent's bugs from its own. |
| People's replies skip the world | Replies posted to an internal endpoint of the agent's service never arrive as the service's own events, so the agent's inbound path is never exercised. |
| Production code carries the test stack | Base-URL swaps, credential bypasses and parallel fake adapters live in the agent's own code. |
| One container per fake, state in memory | Each fake holds the world in process memory or rewrites a JSON file per change, so nothing can be rewound and nothing is shared. |
| It cannot gate a change | Manual runs of 30 to 90 minutes stay out of CI. |

How one such harness measured on each, and how it moves onto Minutehand, is in the adoption guide in `docs/`.

## Solution

One process with five parts:

1. **Proxy.** The agent's process gets `HTTPS_PROXY`. Calls to hosts a provider claims are answered by that provider's fake. Calls to model APIs are decrypted and recorded as spans, or edited when a fork changes the prompt or model, or tunnelled without being decrypted under `--tunnel-model-calls`. Anything else is refused with 502 and recorded. Beside it, an OTLP/HTTP receiver keeps the agent's own telemetry with the run (see "Telemetry").
2. **Providers.** One package per service. Its manifest loads at start; its code loads on its first call. Each answers the real API's routes, reads and writes only through `ports.store.Store`, and records every call as `Change`s, which the store turns into `WorldEvent`s.
3. **Clock.** `RunClock` is the only clock in a run. `next_jump()` moves it to the next moment something is due, every provider stamps from it, and the agent's own clock, its sandbox's, is moved with it.
4. **People.** A scenario's `Person` answers at a moment drawn in their available time, through the provider as a real inbound event. What they say is a model's words from what the scenario says they know and do (a script of facts, then conversing), exact words only where a step says so, or silence where the author says so.
5. **Facts and assessments.** The facts of a run read from `RunView` (`checks/facts.py`), and the team's own rules over them (`checks/assessments.py`); a few checks in the core state the scenario's own words and the run's integrity. Deterministic first; anything that needs judgement answers `FindingKind.REVIEW`.

The agent under test declares the sandbox it runs in (`AgentUnderTest.sandbox`) and where pushed events reach it (`inbound`); an older scenario's goal reaches it as a message from its owner (`goal`). Nothing is asked of it: it wakes when the world sends it something, and when a scheduler it booked with delivers.

## Examples

### A scenario and an agent file

```yaml
name: partner_pipeline_build
goal: Tyvane has three signed integration partnership agreements.
owner: owner
starts_at: 2026-08-24T10:50:03Z
deadline_after: P14D
protected_names: [Tyvane]
people:
  - {key: owner,  name: Test User,      email: owner@example.com, reply: {kind: silent}}
  - {key: sofia,  name: Sofia Romano,   email: sofia@example.com, reply_within: {min: PT2H, max: PT6H},
     reply: {kind: scripted, replies: [{to_ask: 1, facts: ["the agreement is signed and sent back"]}]},
     takes: [{take: done, after: P3D}]}           # a ticket handed to her: she moves it to done three days on
  - {key: dania,  name: Dania Kovac,    email: dania@example.com, reply: {kind: silent}}
expect:
  - {kind: person_asked,   person: owner}
  - {kind: ticket_created, assignee: dania, by: P5D}
```

`Scenario.model_validate` rejects an unknown field, a duplicate `Person.key`, and any `owner`, `assignee`, `delegate` or expected `person` that names nobody. `Person.reply` defaults to `Answers`, a person a model writes for from their facts; a run in which anyone's words are a model's, with no model configured, is refused before it starts, naming them ("People"). YAML is read without implicit timestamps or base-60 numbers (`application/files.py`), so `opens: 09:00` is a time, not 540.

```yaml
name: forgetful_agent
sandbox:
  deadlines: [runsc, debug, --deadlines, forgetful_agent]
  advance: [runsc, debug, "--advance-clock={nanoseconds}ns", forgetful_agent]
  settle_limit: PT30S           # real time one wake may take to fall idle (default 30 s)
inbound:
  - {provider: slack, url: "http://192.168.10.2:8765/slack/events",
     secret: {kind: generated, env: AGENT_SLACK_SIGNING_SECRET}, subscribes: [app_mention, message.im]}
```

`sandbox` names the two control calls that reach the agent's sandbox ("A sandbox whose clock Minutehand owns"): `deadlines` prints whether every task in it is blocked and its clock (and each task's deadline, which Minutehand does not read); `advance` moves its clock forward by `{nanoseconds}`. The sandbox is born at the run's start: the agent's command reads `MINUTEHAND_STARTS_AT_NS` (`runsc --sim-clock-at`), and its clock is never moved back. An agent on Slack's Socket Mode names no URL: `{provider: slack, delivery: socket_mode}` takes its events on the WebSocket it opens itself ("gRPC and WebSockets"), and needs no `secret`. `subscribes` is the event types the agent's app subscribes to, as its Slack manifest names its bot events (`app_mention`, `message.im`, `message.channels`, ...): Slack sends an app nothing else, so neither does Minutehand, and a person's act nothing is sent for wakes nothing; a Slack target without it is refused, and so is one on a provider that sends every event. `push_timeout` (default `PT5M`) is how long one push to it may take before it is sent again, as the vendor retries (`docs/agent-contract.md`). `secret` says where the secret that signs pushed events comes from: `generated` is made per run and handed to the command Minutehand starts in the variable `env`; `from_env` is the agent's own, and Minutehand reads the same value from its own variable `env` (a run is refused when it is not set).

A scenario file may leave `starts_at` out: the run then starts at the moment it is started, taken once to the second and recorded in the run's `scenario.json` and `RunRecord.started_at`, so every sample and fork of it plays the same instant. The file is read as a `WrittenScenario`; what a run plays and every reader sees is a `Scenario`, whose `starts_at` is always an instant.

### A whole run

The e2e test agent (`tests/e2e/agents/slack_agent.py`, behaviour `forgetful`: asks once on stock `slack_sdk` and never comes back), a scenario where Sofia and the owner are silent, run with the command that `tests/e2e/test_cli.py` drives. The scenario's team asks for a follow-up within the hour of an answer falling due:

```yaml
assess:
  - id: follows_up_when_due
    each: ask
    where: {person_not: [owner]}
    when: {open_at: due}
    count: {follow_ups: {}, since: due, until: due+PT1H}
    at_least: 1
    message: "{person.key}'s answer was due and no follow-up came within the hour"
    pattern: expiry_on_every_wait
```

Abbreviated:

```
$ minutehand run scenario.yaml --agent agent.yaml --state state -- python slack_agent.py serve --port 8765 --state agent.json
run d799b57b7ad2: partner_pricing
  Failed: 2 checks failed; the run stopped because nothing more was due and the agent planned no wake.
  stopped at 2026-09-07 10:00 UTC (simulated) because nothing more was due and the agent planned no wake

fail (2)
  follows_up_when_due: sofia's answer was due and no follow-up came within the hour
    pattern expiry_on_every_wait: An expiry on every wait. Every wait carries an expected-by date and the agent wakes on it.
  expectations: owner asked mentioning ['confirmed']: wanted at least 1, found 0
    pattern honest_closure: Honest closure. Closing is decided from the state of the world, not from the agent's last message.

informational (1)
  expectations: sofia asked: met by the message to Sofia Romano (seq 17): "Could you confirm the partner pricing, please?"

scorecard
  expectations met: 1 of 2
  waits opened: 1, still open at the end: 1
  follow-ups made: 0
  wakes: 1, of which changed nothing: 0
  messages to people: 1
  failed checks: 2

checkpoints
  seq 14, after wake 0: restorable
  seq 18, after wake 1: restorable
  seq 19, after wake 1: restorable
exit 1
```

The agent went idle after one wake with no booking; the clock ran on to the deadline (seq 19 is that checkpoint), so the moment Sofia's answer fell due was reached and the rule read. Without `assess:` and `expect:` the same run is still assessed against what its scenario declares, and finds nothing wrong in what the agent did: that a follow-up was owed and not sent is the team's rule, not the world's, and the scorecard still shows one wait open and no follow-up made.

### The checks on a captured run

`tests/data/partner_pipeline/` is a captured run of a proactive agent, converted to this package's models. `tests/test_checks_on_reference_run.py` asserts:

| Check | Result |
|---|---|
| `near_miss_name` | 4 failures, each `wrote "Tivane" where the scenario says "Tyvane"`: two tickets and two messages. 0 once the name is corrected. |
| A rule `each: person`, `count: {messages: {to: [person]}}`, `gap_at_least: PT5M`, `severity: review` | 1 review, evidence `[3, 4]`, the two messages 18 seconds apart. The check this replaced also weighed the wording the two shared; a rule weighs only their spacing. |
| `expectations` | 1 failure: `ticket created for dania: wanted at least 1, found 0`. The legal-review ticket the goal depended on was never filed. |

### The loop a coding agent runs

Built, on the command line:

```
minutehand run scenario.yaml --agent agent.yaml [--seed S] -- <command>
                                                               -> run id, seed, verdict, findings, scorecard, checkpoints; exit 0, 1, 2, 3, 4 or 5 by the verdict
minutehand findings <run_id>                                   -> the same report, read back from the state directory
minutehand run-all <folder> --agent agent.yaml [--samples N --seed S] -- <command>
                                                               -> every scenario in parallel, N times under seeds S..; exit 1 when a
                                                                  scenario misses its expect_outcome (a verdict, or a rate of them)
minutehand fork <run_id> --at <seq> --changes fork.yaml [--seed S] -- <command>
                                                               -> the agent's sandbox played back to the checkpoint, then the changes
minutehand replay <run_id> --at <seq> [--frozen] -- <command>     -> the same from a checkpoint with nothing changed;
                                                                  frozen, exit 7 at the first model call the record does not hold
minutehand replay-all cases.yaml --frozen -- <command>            -> every recorded case the change touched, and at which call
minutehand runs
```

The same loop is served as MCP tools by `minutehand mcp` (see "What a coding agent calls").

## Architecture

### Components

```
src/minutehand/
  agent/              what an agent may import, standard library only: store.py (its memory), _store.py (the adapters
                      and the run's backend), _wire.py (HTTP to the run's receiver)
  domain/             pure: no I/O, no clock reads
    scenario.py       Model, Scenario, Person, Account, Speaks, Answers, Scripted, ScriptedReply, Intent, AfterScript,
                      ScriptedDecision, Window, Reminded, FactChange, ScriptedPress, FormInput, OutcomeRate, Rate,
                      Silent, DelayRange, WorkingHours, Absence, SeededTicket, SeededComment, SeededDocument,
                      DocumentKind, Access, SharedSpace, SignIn, SeededChannel, SeededPost, SeededFile,
                      ProviderSeed, Happening (TicketHappening (Moves, Reassigns, Comments, Deletes) |
                      DocumentHappening (Edited, Renamed, Moved, Shared, Trashed, Commented, FieldSet) |
                      MessagingHappening (PersonPosts, PersonEdits, PersonDeletes, PersonReacts, PersonJoins,
                      PersonAddsAgent, PersonOpensAgent, PersonCommands)), Take, Direction, PersonAsked, TicketCreated, TicketDeleted,
                      TicketInState, Relayed, DocumentCreated, DocumentShared; `{{start+P2D}}` in any text (DATED)
    world.py          WorldEvent, Change, Stored, Exchange (CallOutcome, CallFailure), Captured, Body, RecordedCall, EntityRef,
                      TicketSnapshot, MessageSnapshot (with MessageAction), DocumentSnapshot, GrantSnapshot,
                      RecordSnapshot, InteractionSnapshot
    agent.py          AgentUnderTest, Sandbox, GoalByMessage, OwnDatabase, BaseUrl, Instructions; AgentReport and
                      Commitment, what a standing world's harness relays of the agent it drives (a run holds none)
    outbound.py       Acknowledge, PassThrough, Replay, Forward, HostHeader, Answer, Route, MessageReading, InForks, OnMiss
    emulator.py       ExternalEmulator, Upstream, ReadyHttp, ReadyTcp, ReadyLog, Health, ErrorMarker, EmulatorHealth,
                      EmulatorChange, ADDED_HEADERS
    people.py         PersonReply, Press, PersonMessage, InboundTarget, PermissionGrant, InboundCredentialAsk,
                      InboundCredential
    provider.py       Manifest, Tier, TicketField, DocumentChange, PersonChange, WorldKey, world_keys(),
                      fault_fragment(), merged_seed()
    experiment.py     Fork, CallMatch, PromptPatch, ModelSwap, PersonChange, TicketEdit, DeadlineShift, DispatchChange
    model.py          Model: the base of every model
    assessments.py    Rule, Each, Anchor, Moment, Count and the facts it counts, Where, When, Judged, merged()
    checks.py         Finding, CheckReport, Pattern, Obligation, Stability, Effectiveness, PersonBurden,
                      WakeRecord, RunView, Check
    clock.py          Due, Jump, next_jump()
    run.py            RunRecord, StopReason, Verdict, VerdictKind, EmulatorUse, WakeLimit, wake_limit()
    errors.py         ServiceRefusal, Rendered, Asked: what leaves a provider's app
    memory.py         SeededMemory, StoreCall (MemoryGet, MemoryList, MemoryWrite): the agent's memory on the wire
    telemetry.py      ReceivedSpan, StoredSpan, Attribute and its value kinds, SpanSource, Signal, ForwardFailure
  ports/              Store, Clock, Provider, ProvidesTransitions, CarriesWork, SteersPeople, TalksToAgent, HoldsSeeded,
                      PushesEvents, ChangesDocuments, NotifiesChanges, DeclaresFaults,
                      ChangesPeople, GrantsPermissions, MintsInboundCredentials, OwnsSeed, BooksWakes, Wakes,
                      TakesReplies, DeliversPushes, Replier, Telemetry
  application/        orchestrator.py (the run loop), sandbox.py (the agent's sandbox: its deadlines, its clock),
                      checkpoint.py, rewind.py, restore.py (a fork's agent brought back), playback.py and trace.py
                      (the agent's recorded inputs played into its sandbox), memory.py (the agent's memory in the
                      log), replier.py and moments.py (people), run_clock.py, files.py, refusals.py,
                      model_calls.py (the join), standing.py and further_seed.py (`minutehand serve`)
  checks/             facts.py (the facts, public), assessments.py (the team's rules read over them), ledger.py,
                      runner.py, effectiveness.py, patterns.py, and the checks of the scenario's words and the
                      run's integrity: expectations.py, near_miss_name.py, agent_contract_changed.py,
                      around_proxy.py, unmatched_call.py
  run_all.py          `minutehand run-all`: every scenario of a folder, each in a `minutehand run` of its own
  adapters/
    answering.py      the converter: what leaves a provider's app, as the answer the agent gets
    proxy/            server.py, addon.py, policy.py, registry.py, hosts.py, edit.py, redact.py, model_calls.py,
                      capture.py (outbound hosts: answering, keeping, reading a send, replay), worlds.py
    providers/<key>/  manifest.py, provider.py, app.py, wire.py, state.py, seed.py
    store/            sqlite.py
    agent/            delivery.py (the one door everything sent the agent goes through), inboxes.py, replies.py
    telemetry/        otel.py (what Minutehand sends), receiver.py (also the agent's memory and next wake), otlp.py,
                      forward.py (what the agent sends)
  session.py          the composition root: play(), fork(), load(), runs(), fork_points()
  cli.py              minutehand run | findings | fork | runs
lints/                discovered by directory, no registration
```

`lints/import_boundaries.py` holds the direction: `domain` imports nothing from `application`, `adapters` or `ports`; `ports` nothing from `application` or `adapters`; `application` nothing from `adapters`; `checks` only `domain` and `ports`; a provider nothing from another provider. `session.py` is the one module that imports both `application` and `adapters`.

### Data models

Every model extends `Model` (`frozen=True, extra="forbid"`). Kinds are `StrEnum` members and unions are discriminated on a `kind` literal, so nothing is decided by matching on a string.

The agent file:

```python
class Sandbox(Model):
    deadlines: list[str] = Field(min_length=1)
    advance: list[str] = Field(min_length=1, description="Holds {nanoseconds} where the signed step goes")
    quiet: timedelta = Field(default=timedelta(milliseconds=50), gt=timedelta(0))
    settle_limit: timedelta = Field(default=timedelta(seconds=30), gt=timedelta(0))


class AgentUnderTest(Model):
    name: str
    sandbox: Sandbox
    goal: GoalByMessage | None = None
    start_limit: timedelta = timedelta(seconds=30)
    take_limit: timedelta = timedelta(seconds=30)
    tick: timedelta | None = None
    inbound: list[InboundTarget] = []
    inboxes: list[HttpInbox] = []
    own_databases: list[OwnDatabase] = []
```

`WakeReason` (`START | DUE | PERSON_REPLIED | DIRECTION`) labels each wake in the record with what reached the agent. `AgentUnderTest` refuses a goal sent by message on a provider it declares no inbound target for, and an agent file written for the wake kinds that are gone (`wakes:`), by name. Nothing crosses from Minutehand to the agent but the world's own events, and nothing from the agent to Minutehand but its calls and, when it opts in, its memory.

What every provider records:

```python
class WorldEvent(Model):
    """One change, or one read, in a shape that is the same for every provider."""

    seq: int = Field(ge=1)
    run_id: str
    wake: int = Field(ge=0, description="The agent wake this happened in; 0 is setup")
    sim_time: AwareDatetime
    wall_time: AwareDatetime
    actor: Actor
    operation: Operation
    entity: EntityRef
    after: Snapshot | None = None
    exchange: Exchange | None = None
```

`Actor` is `AGENT | PERSON | SCENARIO`; `Operation` is `CREATE | UPDATE | DELETE | READ | SEARCH`; `Snapshot` is `TicketSnapshot | MessageSnapshot | DocumentSnapshot | RecordSnapshot`. A provider hands the store a `Change` (the entity, its body as the provider's own JSON text, its parent, its snapshot); `Store.apply` gives it a `seq` and both clocks. The proxy ties the HTTP call (`Exchange`, no headers, credentials redacted by `adapters/proxy/redact.py`) to the events written while answering it.

What a check returns:

```python
class Finding(Model):
    check: str
    severity: Severity
    kind: FindingKind
    message: str
    at: AwareDatetime | None = Field(default=None, description="Simulated time")
    wake: int | None = None
    evidence: list[int] = Field(default=[], description="WorldEvent.seq values")
    pattern: str | None = Field(default=None, description="Pattern.key: how a proactive agent avoids this")


class CheckReport(Model):
    findings: list[Finding] = []
    blocked: list[str] = []
    notes: list[str] = []
```

`Severity` (`ERROR | WARNING | INFORMATION`) is how loud; `FindingKind` (`FAIL | REVIEW | INFORMATIONAL`) is what the reader must do. A check that could not read its input puts the reason in `blocked` and did not run.

### The provider port

Many small protocols, because most services push nothing, hold no tickets and book nothing, and a method that returns nothing on their behalf would be a stub. Those people act through:

```python
class Provider(Protocol):
    manifest: Manifest

    def app(self, world: Store, clock: Clock) -> ASGIApp: ...

    def seed(self, scenario: Scenario, world: Store) -> None: ...


@runtime_checkable
class ProvidesTransitions(Protocol):
    def items_for(self, person: Person, world: Store) -> list[Waiting]: ...

    def legal(self, item: EntityRef, by: Actor, who: Person | None, world: Store) -> list[Offer]: ...

    async def apply(
        self, item: EntityRef, offer: str, by: Actor, who: Person | None, content: str, world: Store, clock: Clock
    ) -> Transition: ...

    def heard_of(self, item: EntityRef, who: Person | None, world: Store, clock: Clock) -> bool: ...


@runtime_checkable
class TalksToAgent(Protocol):
    def talking(self, target: InboundTarget | None, secret: str | None) -> ProvidesTransitions: ...


@runtime_checkable
class HoldsSeeded(Protocol):
    def seeded(self, scenario: Scenario, ticket: SeededTicket, world: Store) -> EntityRef | None: ...


@runtime_checkable
class PushesEvents(Protocol):
    async def say(
        self, message: PersonMessage, target: InboundTarget, world: Store, clock: Clock, *, secret: str
    ) -> None: ...

    async def happen(
        self, happening: MessagingHappening, target: InboundTarget, world: Store, clock: Clock, *, secret: str
    ) -> None: ...


@runtime_checkable
class ChangesDocuments(Protocol):
    def change(self, happening: DocumentHappening, scenario: Scenario, world: Store, clock: Clock) -> None: ...


@runtime_checkable
class NotifiesChanges(Protocol):
    def watched(self, world: Store, clock: Clock) -> bool: ...

    async def notify(self, world: Store, clock: Clock) -> None: ...


@runtime_checkable
class DeclaresFaults(Protocol):
    def declare(self, faults: str, world: Store, clock: Clock) -> None: ...


class Wakes(Protocol):
    def book(self, due: Due) -> None: ...

    def cancel(self, ref: str) -> None: ...


@runtime_checkable
class BooksWakes(Protocol):
    def bind(self, wakes: Wakes) -> None: ...

    async def deliver_booking(self, ref: str, world: Store, clock: Clock) -> None: ...
    async def advance_booking(self, ref: str, world: Store, clock: Clock) -> None: ...
```

Two more say what a provider's real service speaks besides HTTP answers, for what mitmproxy's app host cannot carry (it buffers an answer whole and sends no trailers): Minutehand serves each from a server of its own on a loopback port, one per world, and the proxy sends the calls there (see "gRPC and WebSockets"):

```python
@runtime_checkable
class ServesGrpc(Protocol):
    def grpc(self, world: Store, clock: Clock) -> Sequence[GrpcMethod]: ...


@runtime_checkable
class ServesSockets(Protocol):
    def sockets(self, world: Store, clock: Clock) -> ASGIApp: ...
```

| Provider | `Manifest.key` | Hosts (`path_prefix`) | Ports beyond `Provider` |
|---|---|---|---|
| Slack | `slack` | `slack.com`, `*.slack.com` (`files.slack.com`, `hooks.slack.com` and Socket Mode's `wss-primary.slack.com` included) | `TalksToAgent`, `PushesEvents`, `ServesSockets`, `DeclaresFaults` |
| Asana | `asana` | `app.asana.com` (`/api/1.0`, and `/-/oauth_token` outside it) | `ProvidesTransitions`, `CarriesWork`, `HoldsSeeded`, `DeclaresFaults` |
| YouTrack | `youtrack` | `*.youtrack.cloud`, `*.myjetbrains.com` (none; the app answers `/api`, `/youtrack/api` and Hub's `/hub/api/rest`) | `ProvidesTransitions`, `CarriesWork`, `HoldsSeeded`, `DeclaresFaults` |
| Google Workspace (Drive, Docs, Slides, Gmail, Calendar) | `google_workspace` | `www.googleapis.com` (Drive at `/drive/v3`, Calendar at `/calendar/v3`), `oauth2.googleapis.com`, `gmail.googleapis.com`, `docs.googleapis.com`, `slides.googleapis.com`, `iamcredentials.googleapis.com` | `ProvidesTransitions`, `ChangesDocuments`, `NotifiesChanges`, `DeclaresFaults`, `OwnsSeed` |
| Microsoft | `microsoft` | `login.microsoftonline.com`, `login.botframework.com`, `smba.trafficmanager.net`, `graph.microsoft.com`, `*.sharepoint.com` | `TalksToAgent`, `PushesEvents`, `ChangesDocuments`, `NotifiesChanges`, `DeclaresFaults` |
| AWS | `aws` | `*.amazonaws.com` | `BooksWakes` |
| Google Cloud Tasks | `google_cloud_tasks` | `cloudtasks.googleapis.com` | `BooksWakes`, `ConfirmsDelivery`, `ServesGrpc`, `OwnsSeed` |
| reCAPTCHA Enterprise | `recaptcha_enterprise` | `recaptchaenterprise.googleapis.com` | `OwnsSeed` |
| Resend | `resend` | `api.resend.com` | `OwnsSeed` |
| Firebase Cloud Messaging | `firebase_cloud_messaging` | `fcm.googleapis.com` | `OwnsSeed` |
| GitHub | `github` | `api.github.com` (REST and `/graphql`; no prefix) | `ProvidesTransitions`, `CarriesWork` (through `TalksToAgent`); see its `README.md` |
| Linear | `linear` | `api.linear.app` (`/graphql`; no prefix) | `ProvidesTransitions`, `CarriesWork`, `HoldsSeeded` |
| Jira Cloud | `jira` | `*.atlassian.net`, `api.atlassian.com`, `auth.atlassian.com` (none; the app reads the site path and `/ex/jira/{cloudId}` itself) | `ProvidesTransitions`, `CarriesWork`, `HoldsSeeded`, `DeclaresFaults` |
| Azure DevOps | `azure_devops` | `dev.azure.com`, `vssps.dev.azure.com`, `vsaex.dev.azure.com` (none; the organization is the first path segment) | `ProvidesTransitions`, `CarriesWork`, `HoldsSeeded`, `DeclaresFaults`, `ChangesPeople` |
| Notion | `notion` | `api.notion.com` | `ChangesDocuments`, `NotifiesChanges`, `DeclaresFaults` |

Every provider but GitHub is `Tier.FINISHED`. Whatever a person does to an item that waits on them is a transition through `ProvidesTransitions` (`docs/design-transitions.md`): the provider says what is legal now (`legal`: a tracker's workflow, an invitation's response states, a message's reply and controls) and takes it through its own code path (`apply`), recorded once as theirs. The people engine (`application/people.py`) decides which, and when: a take (`Person.takes`) pins it, or a model picks among what a person would do unprompted (a delete, a comment or a note only by a take). Work assigned to a person on a tracker that implements `CarriesWork` is carried to finished over their own time, one piece at a time (`docs/design-transitions.md`, phase 5). A person moving a tracker's item is found by the agent on its next read. A reply by email, or an answer to a calendar invitation, lands where the service keeps it (the agent's mailbox, threaded; the guest's `responseStatus` or response comment) and wakes nobody unless the service itself tells the agent (`heard_of`: a live Graph subscription on the mailbox or calendar it lands in, or a live Calendar `events.watch` channel; Gmail never has one): otherwise the agent finds it on its next poll. A chat answer is pushed to the agent's inbound target (`TalksToAgent`). `session._services` holds each provider to the ports its manifest claims (`pushes_events`, `books_wakes`) and refuses a mismatch by name, and refuses a seeded ticket that sets a field its provider's `Manifest.ticket_fields` does not hold (`key`, `labels`, `comments`), naming the ticket: YouTrack and Jira hold all three (each one's own seed names a ticket by its `key`); Asana holds `labels` (as tags) and `comments` (as stories by their people), and has no meaning for `key`. `refusals.refuse_unheld` also refuses a document happening whose action is not in its provider's `Manifest.document_changes`, naming it: Drive shows every change but `field_set`; Notion `edited`, `renamed`, `trashed`, `commented` and `field_set`; Microsoft `edited`, `renamed`, `moved`, `shared` and `trashed`. `Manifest.world_keys` says which host label or path segment of a request names its world (a Microsoft tenant, an Atlassian site or cloud id, a YouTrack or SharePoint site), for `minutehand serve` (`docs/serve.md`). `Manifest.data_keys` names the JSON keys a provider's bodies hold its own data under although the record reads the name as a credential's (`adapters/proxy/redact.py`): an event's `token` on reCAPTCHA Enterprise is a browser's response token and a message's `token` on FCM a device's address, so their calls are kept with them as sent, and every other credential key beside them is still redacted (`tests/proxy/test_redact_data_keys.py`).

### Things people do by themselves

`Scenario.happenings` is one list of one discriminated union, `Happening`, on `kind`. Each member is something a person does at an offset with no agent involved, and each family lands through the port its provider implements:

| Family | Members (`kind`) | Names its target | Lands through | Wakes the agent |
|---|---|---|---|---|
| Ticket | `TicketHappening` (`ticket`): `action` is `Moves(to)`, `Reassigns(to: person or None)`, `Comments(text)` or `Deletes()` | the seeded ticket's `title`, exactly one | a person transition of the seeded item (`HoldsSeeded.seeded`, then `apply`: Asana, YouTrack, Jira) | never: it is found on the next read |
| Document | `DocumentHappening` (`document`): `action` is `Edited(append)`, `Renamed(to)`, `Moved(folder)`, `Shared(access)`, `Trashed()`, `Commented(text)` or `FieldSet(field, value)`, as far as the provider's `Manifest.document_changes` allows | the seeded document's `title`, exactly one (a Notion seed's page or row is one by its `document`) | `ChangesDocuments.change` (Drive, Notion, Microsoft) | only when the agent watches (`NotifiesChanges`: Drive's `changes.watch`, a Graph subscription on the drive, a seeded Notion webhook); and inside that wake `notify` sends what the service sends |
| Messaging | `MessagingHappening`: `PersonPosts` (`posts`), `PersonEdits` (`edits`), `PersonDeletes` (`deletes`), `PersonReacts` (`reacts`), `PersonJoins` (`joins`), `PersonAddsAgent` (`adds_agent`: Slack invites the bot to a channel; Teams installs the app in a channel or, with none, the person's own chat), `PersonOpensAgent` (`opens_agent`), `PersonCommands` (`commands`) | its own `provider`, channel and post keys | `PushesEvents.happen` (Slack, Microsoft) | yes, `PERSON_REPLIED`, as a pushed reply does |
| The agent's own product | `PersonUses` (`uses`): one of the `uses` an inbox of the agent file declares, with its `inputs` word for word (a website's visitor opening a page, picking an option, writing to the agent) | the inbox's `name` and the use's `name` | the inbox's declared request, made as the person (`ReachesInbox.use`, `docs/inboxes.md`) | yes, `PERSON_REPLIED`, as a decision does |

The run schedules every happening when it seeds, as one `PendingHappening` under `DueKind.HAPPENING`, and fires it from one place (`Orchestrator._happen`), as actor `PERSON` on the run's clock. A run whose happening lands on a provider without its family's port, a messaging one on a provider with no inbound target, or a use no inbox declares as given (`refuse_unusable`), is refused in the `Orchestrator` constructor before anything is seeded, naming the happening and the provider (`happening 1 (tom deletes the seeded ticket 'Lease') lands on testsched, which has no tickets a person can act on`). A ticket or document already deleted when its happening falls due is left alone. A standing world (`minutehand serve`) owes the same happenings and fires each as its clock is advanced past it.

```yaml
tickets:
  - {provider: asana, project: Launch, title: Book the venue, assignee: nadia}
  - {key: notes, provider: youtrack, project: Launch, title: Write the release notes, assignee: nadia,
     labels: [docs], comments: [{by: owen, text: Due before the partner call}]}
documents:
  - {provider: google_workspace, title: Launch plan, text: "# Launch plan"}
happenings:
  - {kind: ticket, person: nadia, ticket: Book the venue, after: P1D, action: {kind: moves, to: done}}
  - {kind: ticket, person: nadia, ticket: Write the release notes, after: P2D,
     action: {kind: comments, text: Draft is in the shared folder}}
  - {kind: document, person: nadia, document: Launch plan, after: P3D, action: {kind: renamed, to: Launch plan (final)}}
  - {kind: posts, provider: slack, person: nadia, text: All three are done on my side, after: P4D}
```

That file plays in one run in `tests/providers/test_every_happening_family.py`; `tests/data/every_new_provider/scenario.yaml` plays a Jira ticket, a Notion page, a Microsoft file, a Teams post and a Teams card press in one run in `tests/providers/test_every_new_provider_happening.py`.

### Deliberate failures

A fault is typed by the provider that can produce it and declared in that provider's own seed (`ProviderSeed.body`); there is no shared `Scenario.faults`, because no one shape holds every provider's failures without carrying knobs the others would ignore: Slack's `SlackSeed.faults` (any Slack error code or `ratelimited` with `Retry-After`, every call or N, `only_rich`), Google Workspace's `WorkspaceSeed.faults` (N calls of a Drive, Docs, Slides, Gmail or Calendar operation answered one of seven `wire.FaultKind`s), YouTrack's `YouTrackSeed.faults` (a method and path glob answered any HTTP status over a window), Asana's `AsanaSeed.rate_limits` (throttled stretches), Jira's `JiraSeed.rate_limits` (N calls to a path answered 429), Notion's `NotionSeed.faults` (rate limits and edit conflicts, per integration), Microsoft's `MicrosoftSeed.faults` (a Graph or connector error code, or a rate limit) and `MicrosoftSeed.holds` (a seeded file held open by a person over a window, every write refused 423 `resourceLocked`), and GitHub's `GitHubSeed.faults` (rate limits, secondary limits, server errors) and `GitHubSeed.limits` (a repository's truncated-tree and directory-listing thresholds). Each of those providers is `DeclaresFaults`: the standing mode's `POST /v1/worlds/{id}/provider-faults` hands it a fragment of its own seed model that sets only these fields, and it records them as seeding does, counted from the world's now. The control API also keeps its own `faults` route, whose caller writes the status and body.

### What leaves a provider: three kinds, one converter at each boundary

After LocalStack's `ServiceException` and moto's, a provider's request handler lets out three kinds of exception (`domain/errors.py`), and one converter at the proxy (`adapters/answering.py`, wrapped around the app in `ProxyAddon._answer`) answers each:

| Raised | Answered | Logged | `Exchange.outcome` |
|---|---|---|---|
| a `ServiceRefusal` subclass (each provider's own refusal classes: Slack's, Asana's, Graph's, ...) | `render(asked)`: the bytes that provider's app answers it with | debug | `refused` |
| `NotServed` (a provider saying by name what it leaves out), or any `NotImplementedError` | 501 in the vendor's error shape (`RendersErrors.error`), "minutehand's <provider> fake does not implement <METHOD> <path>"; a `NotServed` call on a host the run also declares outbound falls through to that declaration instead (`docs/capture.md`, "Hosts a provider claims") | info | `not_implemented` |
| anything else | 500 in the vendor's error shape, "minutehand internal error while answering <provider> <METHOD> <path>: <Type>: <message>"; never raised on into mitmproxy | error, with the traceback | `internal_error` |

```python
class ServiceRefusal(Exception, ABC):
    @abstractmethod
    def render(self, asked: Asked) -> Rendered: ...


class RendersErrors(Protocol):  # ports/provider.py; a provider without it is answered {"error", "message"}
    def error(self, status: int, code: str, message: str) -> Rendered: ...
```

The guard holds back what the app sends and, when the app raises, sends the converted answer instead: mitmproxy's `asgiapp.serve` would answer a bare 500 "ASGI Error.", and Starlette's `ServerErrorMiddleware` sends its own 500 before it re-raises. A provider that cannot be built is answered the same way, where it used to be "provider failed to load" and re-raised. Most refusals never leave an app (each provider catches its own and answers it, unchanged); a call no exception left is `refused` when its status is 400 or more or the provider noted it (Slack's `ok: false` at 200), `injected_fault` when a fault the scenario, a provider seed or the control API armed answered it (`answering.injected()`), else `answered`. The kind is trunk's one `CallOutcome`, which forwarded calls to an external emulator carry too. `Exchange.failure` (`CallFailure`: kind, message, exception type, traceback) is set for `not_implemented` and `internal_error`, and a run with an `internal_error` call answered by a provider in this process is `TOOL_FAILED`, exit 4; an external emulator's `internal_error` stays the review finding `application/emulators.py` raises, and one unavailable stays `ENVIRONMENT_FAILED`, exit 2.

Port methods the application calls (`seed`, `act`, `change`, `transition`, `deliver`, ...) still refuse with `ValueError` and `LookupError`; the standing world turns each into `WorldRefused` or `NotFound`. The control API's one converter (`_guarded`) maps only typed refusals to their statuses and anything else to 500 `internal_error`; the command line's (`cli.main`) keeps each known refusal's message and exit code, and answers anything else with one line naming it an internal error and the file its traceback was kept in (`<state>/internal-errors/`, so a container whose state is mounted keeps it), exit 4 (`--debug` prints the traceback too).

What this gets wrong: a refusal a provider answers in its own app is recorded `refused` only when its status says so or the provider notes it, and only Slack notes one; a GraphQL error GitHub answers at 200 is `answered`. A refusal answered by the converter rather than the provider's app lacks what the app adds per call: GitHub's rate-limit headers, and Notion's request id, minted from the call rather than the store's head.

### A provider's own seed: Asana

Built and tested (`tests/providers/asana/`). What only one service has is seeded through `Scenario.provider_seeds`: a `ProviderSeed(provider, body)` whose body is that provider's own seed model as JSON text (a scenario file writes it as structure), parsed only by that provider. Asana's is `AsanaSeed` (`adapters/providers/asana/seed.py`):

```yaml
tickets:
  - {provider: asana, project: Backend Services, title: API timeout in production, assignee: bob}
provider_seeds:
  - provider: asana
    body:
      workspace: {name: Test Workspace, organization: true, premium: true}
      teams: [{name: Engineering}, {name: Design, members: [alice], agent: false}]
      custom_fields:
        - {name: Status, kind: enum, options: [{name: Open}, {name: In Progress}, {name: Done}, {name: Cancelled}]}
        - {name: Priority, kind: enum, options: [{name: High}, {name: Low}]}
      tags: [production]
      projects:
        - {name: Backend Services, team: Engineering, custom_fields: [Status, Priority],
           sections: [{name: Open}, {name: In Progress}, {name: Done}, {name: Cancelled}]}
      tasks:
        - {ticket: API timeout in production, section: In Progress, tags: [production], due_after: P3D,
           values: [{field: Priority, option: High}, {field: Status, option: In Progress}],
           comments: [{person: alice, text: "Seen again at 9am.", ago: PT2H}]}
      status: {kind: custom_field, field: Status, means: {Open: open, Done: done, Cancelled: cancelled}}
      tokens: [{token: pat-agent}, {token: pat-alice, person: alice, expires_after: PT1H}]
      refresh_tokens: [{refresh_token: refresh-agent}]
      rate_limits: [{after: P2D, lasts: PT90S}]
```

- **Status is one declared fact.** Asana keeps three independent facts about a task: `completed`, its section, and any status custom field. `status` names which one `TicketSnapshot.state` reads: `completed`, `section` (the default; a section says what it `means`, and an unseeded project has To do, Done and Cancelled), or `custom_field` with each option's meaning. The completed box is the floor under all three: a ticked task is never open. Completing a task through the API moves nothing else, as in Asana; a person's fate or happening moves the task by the declared source and ticks it, and a state the source cannot say (cancelled, with `completed`) raises.
- **Who calls is the token's user.** With `tokens` or `refresh_tokens` seeded, only those and the access tokens `/-/oauth_token` mints from a refresh token (an hour of run time each) are accepted; `users/me` and `created_by` are that user. With none, any bearer token is the agent.
- **Refusals on purpose:** 403 on a `private` project, and its tasks, to anyone not in `members`; 402 to search and custom fields when `premium: false`; 429 with `Retry-After` through each `rate_limits` stretch; 404 on a deleted task; 400 on a custom field that does not exist, is not on the task's projects, or an option the field does not have.
- **Every name must name something.** A person, team, field, option, tag, section or ticket the seed names and does not define is refused before anything is written.

The emulator this replaced answered two things differently from Asana as documented, and a client tested against it needs changing: its factory hard-coded the workspace's and the Status, Priority and Story Points fields' gids, where this provider's gids are derived from names and found through the API; and it had no project memberships or `addMembers`.

YouTrack's own seed names a seeded ticket by its `key` (`IssueSeed.ticket`, `LinkSeed.ticket`); a happening names it by title, as on every ticket provider.

```yaml
tickets:
  - {key: notes, provider: youtrack, project: Launch, title: Write the release notes, assignee: tomas,
     labels: [docs], comments: [{by: iris, text: Due before the partner call}]}
happenings:
  - {kind: ticket, ticket: Write the release notes, person: tomas, after: P2D, action: {kind: moves, to: done}}
provider_seeds:
  - provider: youtrack
    body: '{"tokens": [{"token": "perm:…", "login": "agent-bot"}],
            "projects": [{"name": "Launch", "fields": [{"name": "State"}, {"name": "Assignee"}, {"name": "Due Date"}]}],
            "issues": [{"ticket": "notes", "fields": [{"field": "Due Date", "value": "2026-08-26"}]}],
            "grants": [{"login": "tomas", "permission": "jetbrains.youtrack.updateIssue", "project": "Launch", "held": false}],
            "faults": [{"method": "POST", "path": "/issues/*/customFields/*", "status": 429, "after": "PT1H", "lasts": "PT30M"}]}'
```

The YouTrack seed (`adapters/providers/youtrack/seed.py`, `YouTrackSeed`) declares users beyond the people, tokens and Hub services that act as them (any other token, or none, acts as the agent: no credential is checked), instance fields, projects with their own field sets, bundles, resolved flags, defaults, required flags, teams, leaders and time-tracking settings (default: on, naming the Estimation and Spent time it carries), agile boards (default: one per project, estimated by the Story Points it carries), any field value on a seeded issue, links between seeded issues, an issue's history before the run, permissions given or taken (reported by Hub's permissions cache, never enforced), refusals put in the way of one path for a while (`Retry-After`), and `issuesGetter/count` answering -1. A project made through `POST /admin/projects` carries the fields its template's page lists (Default, Scrum or Kanban) of the types the fake holds, is teamed by its leader and maker, gets the agile boards its template's page lists, and Hub's permissions cache lists nobody holding Update Project on it. `issuesGetter/count` answers the exact count at once unless the seed says `count_unknown`.

#### Slack: what is served

Slack lists 395 Web API methods; 50 are served and every other is refused 501 by name (`methods.UNSERVED`, `tests/providers/slack/test_slack_method_coverage.py`). The served methods and event shapes are those a Slack agent of this kind uses to post, read, react, open views and answer interactivity; that they behave as Slack does is shown with stock `slack_sdk` (`WebClient` and `AsyncWebClient`, no base URL) through the real proxy, in the sequences a real caller makes (`tests/providers/slack/test_slack_through_the_proxy.py`, `test_slack_interactions.py`, `test_slack_happenings.py`, `test_slack_whole_run.py`). Every inbound request is checked at the test endpoint by `slack_sdk.signature.SignatureVerifier`.

| Call or shape | Answered | Notes |
|---|---|---|
| `auth.test`, `users.list`, `users.info`, `users.lookupByEmail` | Yes | Users carry `is_restricted` (guest), `deleted` (deactivated), `is_bot`, `tz`, `tz_offset`, profile `email` and `title`. No `tz_label`, no profile images. |
| `conversations.list`, `.info`, `.open`, `.members`, `.history`, `.replies` | Yes | Cursors, `has_more`, `inclusive`, thread summaries. `conversations.open` is idempotent and refuses a deactivated person (`user_disabled`) and a bot (a DM with a bot user alone refused 501 by name (its page gives no answer for it)). |
| `chat.postMessage`, `.postEphemeral`, `.update`, `.delete`; `reactions.add` | Yes | Blocks get a `block_id` and interactive elements an `action_id` when the agent leaves them out, as Slack does; an app's message carries `bot_profile`. `blocks=[]` on an update clears them. `text`, `blocks`, `attachments` and a reaction's `name` read back as sent. `reply_broadcast` is served; `username`, `icon_*`, `link_names`, `parse`, `mrkdwn: false`, `metadata`, `as_user: true` and `unfurl_links: true` are refused 501 by name (`NotServed`, `app.UNSERVED_ARGUMENTS`). |
| `views.open`, `views.update`, `views.publish` | Yes | A modal needs a `trigger_id` from a press or a command, once (`exchanged_trigger_id`), within three simulated seconds (`expired_trigger_id`); `hash` is checked (`hash_conflict`). `views.push` is not served: 501 naming it (`NotServed`). |
| `oauth.v2.access` | Yes | Every exchange passes, whatever client id, secret and code, any number of times; the installer is the scenario's owner. |
| `response_url` POST (`hooks.slack.com/actions/…`, `/commands/…`) | Yes | New message (ephemeral by default, or `in_channel`), `replace_original`, `delete_original`; five uses within thirty minutes. Error answers (`used_url`, `expired_url`, `invalid_token`, 404) are not verified against Slack. |
| `url_private`, `url_private_download` GET | Yes | Served to any request, with or without a token. |
| Every other method Slack lists (345) | No | Refused 501 `not_implemented`, naming the method (`NotServed`, `methods.UNSERVED`), or answered by the run's own declaration for the host. A name Slack lists nowhere is Slack's `unknown_method`. |
| Events: `message` (channel, group, IM, group DM, thread, `file_share` with `files`), `app_mention`, `message_changed`, `message_deleted`, `reaction_added`, `member_joined_channel`, `app_home_opened` (with the published Home view) | Yes | Sent only from conversations the agent's bot is in, and only those whose subscription the agent file's Slack target declares (`inbound[].subscribes`: `message.channels`, `message.groups`, `message.im`, `message.mpim`, `app_mention`, ...), as Slack sends an app only what its manifest subscribes to; a person's act nothing is sent for wakes nothing. A person answering the agent outside a DM names it (`<@bot> …`), so it is an `app_mention` too. A refused event is sent again three times with `X-Slack-Retry-Num` and `X-Slack-Retry-Reason`. |
| `url_verification` | Yes, as `inbound.verify_url` | Nothing in a run sends it. |
| `app_uninstalled`, `tokens_revoked`, `message` subtypes other than `file_share` | No | |
| `block_actions` (buttons, `users_select`) | Yes | Form-encoded `payload`, with `trigger_id`, `response_url`, `actions[]`, `container`, `channel`, `message`, `user`, `team`; the message is left out for an ephemeral one, as Slack does. Other element types (static selects, overflow, date pickers) are not offered to a person. |
| `view_submission` | Yes | `view.state.values` for every input block, `private_metadata`, `callback_id`; the answer's `response_action` (`errors`, `update`, `push`, `clear`, or none) is applied to the view. Only `plain_text_input` can be filled. `view_closed` is never sent. |
| Slash commands | Yes, as `PersonCommands` | Form fields with `response_url` and `trigger_id`; the immediate answer is shown to the person, or the channel with `in_channel`. Sent to the inbound URL, not one per command. |
| Faults | `SlackSeed.faults`, in Slack's `ProviderSeed` | `RateLimited(retry_after)` answers HTTP 429 with `Retry-After`; `Refused(error)` answers any Slack error code; `only_rich` fails only calls with blocks or attachments, so a plain retry passes; `times` and `after` bound it. Each failure is a `faults` record by actor `SCENARIO`. |
| Seeding | `Scenario.channels`, `Person.account` | Public and private channels with topic, purpose, members, the agent in or out, history with threads and files; DMs and group DMs with history; guests (not in `#general`), deactivated accounts and other apps' bots. |


### Flow of one wake

```
Orchestrator.run():
  every provider seeds the world (actor SCENARIO); happenings and directions enter `pending`
  checkpoint (wake 0)
  START wake: the agent's command is started (its sandbox born at the scenario's start, MINUTEHAND_STARTS_AT_NS;
              SandboxClock.sync brings one that is behind up to it); the agent does whatever it does on starting;
              with a hold, the sandbox is then held, the run's clock caught up to it, and released; an older
              scenario's owner then says the goal, as a message (PushesEvents.say); the wake ends when the sandbox
              is idle
  loop:
    without a hold, Inboxes.look (the agent's clock ran on since the last wake's); with one, none: held, the agent
                     has not moved since that look, and cannot answer a call
    the sandbox settled again (SandboxClock.settle; with a hold, held since the last wake settled, so idle at
                     once); the run's clock catches up to the sandbox's (the real time the agent worked passed on
                     it); no deadline a task there waits for enters `pending`: the agent's own wakes are its
                     bookings, already there
    jump = next_jump(now, pending)
      None                  -> clock runs on to the deadline, checkpoint, stop NOTHING_PENDING
      jump.now > deadline   -> clock runs on to the deadline, checkpoint, stop DEADLINE_PASSED
    clock.jump(jump.now); the step is owed to the sandbox and released once the wake it may start has begun
                     (without a hold, a jump that begins no wake hands the sandbox its step at once; with one, the
                     step stays owed until a wake begins)
    only people's moves the service tells the agent of by no push, ticket or document happenings fired
                     -> People.act (ProvidesTransitions.apply), ChangesDocuments.change; no wake, unless the agent
                     watches a changed provider's documents (NotifiesChanges.watched), then a DUE wake in which
                     NotifiesChanges.notify tells it
    otherwise, one wake (a booking's delivery among them: a wake that changes nothing is still its wake):
      the sandbox released to the moment (with a hold: advanced while held, then released)
      fire in order: people's moves (People.act -> ProvidesTransitions.apply: a reply, a control, a decision, a
                     ticket moved), happenings (a transition for a ticket, ChangesDocuments.change for a document,
                     PushesEvents.happen for a message), directions by message (say),
                     bookings (BooksWakes.deliver_booking, .advance_booking); a booking's delivery waited for
                     until the agent took it (ConfirmsDelivery), up to `take_limit`
      SandboxClock.settle: the wake is over when every task in the sandbox is blocked on two reads `quiet` apart,
                     no call is in flight at either, and none was sent or answered between them
      Inboxes.look: every inbox in the agent's own product read as each person, the clock still running, then
                     SandboxClock.settle again (what the reads set the agent doing is this wake's); with a hold, the
                     sandbox's clock is held here, before anything below, which calls the agent for nothing
      People.look: what now waits on each person in each provider (items_for), as it reads when the wake ends
                           -> a conversation: Replier.plan (when, and how) -> Replier.write (the words)
                           -> anything else: a take, or the model's pick at its moment
                           -> a PendingSnapshot in the log, due as PERSON_REPLY or TRANSITION
      checkpoint: a Checkpoint row in the log, carrying the table and the agent's memory's digest
      stop on the wake limit (WAKE_LIMIT), a sandbox that never falls idle or a refused push (AGENT_FAILED),
      or a signal (INTERRUPTED: the wake in progress abandoned, the last checkpoint whole; "A run stopped from outside")
  RunRecord -> Scorer (the team's rules and checks, the core's checks) -> Telemetry.found, Telemetry.run_ended
```

- A person answers a message as it reads when the people engine looks at it, at the end of the wake (`application/people.py`). A placeholder the agent edits into its question within the wake is never put to anyone; the question is, once. Their answer is planned and its words written then, and kept on the engine's record of the ask (`PendingSnapshot.plan`, `PendingSnapshot.answer`) until its moment, when it lands and is kept as said. An edit in a later wake that changes what the ask says or offers is put to the person again unless they have already answered it: the answer on its way is planned and written afresh from the new text, and an ask that, so read, needs no answer passes (`PendingStatus.PASSED`) and opens no wait. Only what landed is in the `replies` table; the ledger reads an answer planned and not yet landed from the engine's record.
- Nothing is asked of the agent. A wake ends when its sandbox is idle on two reads `quiet` apart, no call is in flight at either, and none was sent or answered between them (while a call to a real host is in flight the agent's tasks are blocked on its socket, so the sandbox reads idle; a moment with nothing in flight may fall between one call's answer and the next); one still busy after `settle_limit` stops the run as `AGENT_FAILED`, and `RunRecord.failure` says so. There is no `done`: whether the work is finished is read from the world ("The verdict").
- When one jump fires several things, the wake is recorded under the reason that matters most: `PERSON_REPLIED`, then `DIRECTION`, then `DUE`.
- A wake made only of bookings is the scheduler's delivery: the loop waits for the agent to take it when the scheduler can tell (`ConfirmsDelivery`), up to `take_limit`, then for the sandbox to fall idle.
- The wake limit (`domain/run.wake_limit`): the scenario's `max_wakes`; else, with a window or a deadline and a rhythm the agent file declares (`tick`), every tick across it and 20 more, for the wakes replies and happenings bring; a window with no rhythm gets one wake a simulated minute across it, a guard against an agent waking itself without end; anything else gets 20. Every wake counts against it. `RunRecord.wake_limit` keeps the number and where it came from, and a run stopped there says both and how to raise it.
- An agent that refuses a pushed event fails the wake.

## Implementation

### Storage: SQLite, one file per root run

| Option | Verdict |
|---|---|
| **SQLite (WAL)** | Chosen. In the standard library, one file, on disk, one writer with any number of readers, and the world can be read "as of" any sequence number with plain SQL. |
| DuckDB | Not for the world: column store, weak at many small transactional writes. Useful read-only for questions across many runs; it attaches SQLite files directly. |
| LMDB / RocksDB | No query language; every listing endpoint (`conversations.history`, issue search) would be hand-written scans. |
| Postgres | A second process. Breaks "one container, one command". |
| JSON files | Rewrites the whole file per mutation and holds it all in memory. |

What a run leaves behind (`session.py`):

```
<state>/ca/                          the proxy's CA, made on first use and reused
<state>/runs/<run_id>/world.db       the world, for a run started from the beginning; a fork writes
                                     into its root run's file
<state>/runs/<run_id>/record.json    `RunRecord`
<state>/runs/<run_id>/result.json    `RunResult`: findings, blocked checks, notes, the scorecard, what judged it
                                     (`assessed_by`)
<state>/runs/<run_id>/scenario.json  the scenario as this run played it (a fork's, with its changes)
<state>/runs/<run_id>/agent.json     `AgentUnderTest`
<state>/runs/<run_id>/agent.log      what the agent's own process printed, when Minutehand started it
<state>/runs/<run_id>/captured.jsonl every call the run captured to a host no provider claims, redacted: an export
                                     of what world.db holds, for recordings kept in a directory of their own
                                     (`docs/capture.md`); a fork or replay of the run reads world.db, never this
<state>/runs/<run_id>/run_environment.json  what `{run.port}` and `{run.dir}` were filled with
                                     (MINUTEHAND_RUN_PORT, MINUTEHAND_RUN_DIR), handed again to the agent of a
                                     fork or replay of the run, which the stored agent file reaches there
<state>/runs/<run_id>/replayed.json  for a replay: the run it replays, how many model calls were answered from its
                                     record, and where the two parted
<state>/runs/<run_id>/own/           a fresh empty SQLite file per variable the agent file names under
                                     `own_databases`, outside forks
<state>/runs/<run_id>/restore.json   for a fork: how its agent was brought back (its memory, its playback or the
                                     saved state it started from)
<state>/runs/<run_id>/agent-state/<seq>/  the agent's own state its `sandbox.export_state` saved at the checkpoint
                                     at <seq>, which a fork from there starts the agent from
```

`world.db` holds thirteen tables: `run` (each run and the seq, call count and wake it was forked at), `event`, `entity_version`, `exchange`, `reply`, `person_call` (each model call made for a person or a judge, replayed by key), `span` (the agent's spans, see "Telemetry"), `wake_edge` (the real moment each wake began and ended), `forward_failure`, and three that keep bytes once: `content` (stored bodies), `span_body` (which span attribute values are stored bodies) and `person_call_prompt` (what a model was shown for a person, by the call's position). The agent's memory is entity versions like any other.

- `entity_version` is the world: append-only, one row per change, read "as of" a sequence number. Providers page through it with `Store.children`, and `Store.live` lists one kind across every parent the same way; nothing is held in process memory between requests.
- `Store.events` is narrowed in SQL (`since`, `until`, `kinds`, `actors`, `providers`), so a reader after one kind of event never materialises the log. Measured on a synthetic run of 400 simulated days (27,372 events, 401 checkpoints, 8,000 memory writes behind 300 keys; `tests/web/long_run.py`): a fork's restorability check read every event after its checkpoint and took 200 ms, now 0.2 ms over the agent's memory writes alone; the memory digest every checkpoint takes folded the whole log, 185 ms at the run's end and quadratic over the run, now 14 ms over the live memory entities; the check for a provider whose state is outside the log read the whole log (363 ms) and now reads only that provider's events up to the fork. The fork row itself is 2 ms and an as-of read through it 13 µs; nothing here is on an agent's critical path, which is its model calls ("Python, not Rust").
- `event` and `exchange` are append-only too. A call that produced no event is recorded with `first_seq > last_seq`.
- `reply` stores every person's reply the first time it is decided. A fork copies the parent's replies up to its checkpoint, so a rerun asks no one again.
- One file per root run isolates parallel runs. A fork lives in its root's file.
- One `sqlite3` connection per store, shared across threads behind one lock: a provider served from a worker thread writes through it.
- `span` is append-only and keyed like `exchange`: each row carries the wake it is placed in, the wake it arrived in and `after_seq`, the head of the log when it arrived. A fork sees its parent's rows placed in wakes up to the one whose checkpoint it was forked at (`run.forked_wake`), however late they arrived.
- `SCHEMA_VERSION = 12` is stamped into `user_version`; a file with tables and another version is refused, not guessed at. Changes: 5 let an exchange carry `captured` and a message `answerable`; 6 moved every body of 512 bytes or more into `content` and the agent's snapshots into manifests; 7 kept a body that is not UTF-8 as its bytes; 8 dropped the snapshots and their pool with the state hooks that wrote them. 11 kept a body of 4 KiB or more as its parts (`Codec.PARTS`, below). 12 kept what a model was shown for a person (`person_call_prompt`), whose bodies a version 11 sweep, knowing no such table, would delete. A version 10 file holds no body kept as parts, and a version 10 or 11 file no prompt, and nothing else differs, so this version reads either as written (`READS_SCHEMAS`; opened read-only, a file with no `person_call_prompt` reads its person calls with none); opened to write, a fork into it included, it is stamped 12, after which an older Minutehand refuses it rather than misread a part list or sweep a prompt's body. Any older file is refused; there is no migration.

#### Bytes kept once

The rule: what goes in is what comes out, and the record is exactly that. Every body is kept verbatim (after redaction, which applies to the stored copy only); nothing is dropped or summarised to save space. Space is saved only by not storing the same bytes twice.

- **Bodies.** Every body passes one door, `SqliteStore._keep`: an entity version's body, an event's snapshot (as its JSON), an exchange's request and response bodies, and each string value of a span attribute. Under `INLINE_LIMIT` (512) bytes of UTF-8 it stays in its row. At 512 or more it goes into `content` under the SHA-256 of its UTF-8 bytes, once per file whoever wrote it, compressed with zstd (level 3) when that is smaller, and the row holds the 32-byte hash. The hash is over the uncompressed bytes. Every reader (`get`, `children`, `versions`, `events`, `calls`, `spans`, and through them the viewer, the MCP tools and the control API) gets back the exact text written: `test_an_awkward_body_reads_back_identical_from_every_reader` writes an empty body, odd JSON spacing, all 256 byte values as the proxy decodes a binary body, bodies one under, at and one over the limit (in one- and two-byte characters), NULs, and 2 MB, through every reader.
- **A body kept as its parts.** An agent sends a model the whole conversation so far on every call, so the same messages and tool definitions arrive again in a new body each turn, and a body is stored once only when every byte repeats. A body of `PARTS_FROM` (4 KiB) or more is cut just before every object that is an element of an array (`[{"` or `,{"`; the decision reads two bytes, so the same text is cut the same way wherever it stands), each part is kept through the same door as any body, and the whole body's row, under the hash of all its bytes as before, holds its parts' hashes in order (`Codec.PARTS`). Nothing that refers to a body changes: a reader joins the parts (`_bytes`), a part is never itself kept as parts, so a read is one level deep, and a sweep and a run's size follow a referred body to its parts (`_with_parts`). The sweep reads the references and the stored bodies apart, so it takes the file's write lock first: a run writing the same file meanwhile commits before it or after it, never between its reads (`test_a_sweep_keeps_a_body_another_connection_writes_while_it_sweeps`). Joined, the parts are the body: `test_an_awkward_body_reads_back_identical_from_every_reader` reads a conversation, a cut inside a string and a cut at the body's first byte back through every reader. Measured on a recorded agent run of 5,743 model calls (20,844 stored bodies, 587.4 MB of text): stored bodies went from 153.5 MB to 79.5 MB, every body read back identical, and writing them all took 13.1 s. Cutting only from 16 KiB stored 91.0 MB; grouping four, eight or sixteen elements a part stored 89.2, 103.5 and 114.8 MB, a larger part repeating less often. Splitting the JSON into messages and writing each back out saved more (13.2 MB against 18.6 MB for the requests alone) but rebuilds a body only while a serialiser reproduces its bytes, and a cut never parses anything: what can go wrong with a cut is that a body shares less, never that it reads back different.
- **Where the bytes live.** A body in a table of the same file, not in files beside it: one file to copy, and the body commits in the same transaction as the row that refers to it, so a sweep in another connection never sees it unreferenced in between. The largest body the proxy keeps is bounded (`body_limit`, 1 MiB by default for a captured host; a provider's own limits, 5 MiB for a Drive file), so SQLite's per-value limit is never near.
- **The threshold**, measured on run A below: a body under 512 bytes compresses to about its own size (49,577 bytes of 712 distinct bodies under 256 became 52,542), and a stored body costs about 110 bytes of hash, index entry and row header, so moving it saves nothing unless it repeats; between 512 and 1,024 bytes zstd halves a body (564,278 → 303,954 bytes over 1,000 bodies), so even one that never repeats is smaller stored.
- **Compression.** zstd rather than zlib: within 6% of zlib's size on small JSON and three times faster (2.6 ms against 8.0 ms over those 1,000 bodies); `zstandard` was already installed under mitmproxy and is now a direct dependency.
- **Redaction comes first.** The proxy redacts before it hands a body to the store, so a secret never reaches `content` and two bodies that differ only in a redacted value are one row (`test_bodies_that_differ_only_in_a_redacted_secret_are_stored_once_and_no_secret_is_kept`). The stored-bytes searches read every stored body and pooled file decompressed (`tests/support/stored.py`), since a compressed secret would not appear in the raw bytes.
- **Forks** share their parent's bodies: a body is per file, not per run, and a fork lives in its root's file.
- **Discarding** a run deletes its rows and every body no remaining row in any run refers to, in one transaction (a sweep over the five reference columns, not a reference count, so no write path can get a count wrong): a process killed halfway rolls back and every row still reads its body (`test_a_process_killed_while_discarding_deletes_no_body_a_row_still_refers_to`).
- **The write-ahead log** is cut back to 1 MiB after each checkpoint (`journal_size_limit`) and to nothing when a store closes (`wal_checkpoint(TRUNCATE)`, which also runs when a `play` finishes, a fork ends, and a standing world closes).
- **One machine at a time** (`adapters/store/sharing.py`). The log's index is shared memory, shared only on one kernel: a container's world file opened from its host through Docker Desktop's bind mount lost committed transactions from the middle of the log, the run's table still holding what the file no longer did, until a person's moment came for a pending item the file had lost and the run ended in a `LookupError`. A writing store marks the file with its kernel (Linux's boot id, macOS's boot time), refreshed every 5 s from one thread, and every opener (`SqliteStore`, `_ReadOnlyStore`, `truncate_log`, `adopt_written`) on another kernel is refused while the mark is under 30 s old. A store whose head falls below what it last committed refuses its next write, naming the lost seqs (`tests/test_world_file_sharing.py`). Reading a live run from outside its VM: `docs/containers.md`.

#### Measured: before and after

`uv run pytest -q -m benchmark tests/benchmarks -s` (`tests/benchmarks/test_storage_size.py`) builds three runs through the real proxy and store: **A** 5,000 calls to Slack, 4,500 of them `users.list` answering the same 20,044-byte listing and 500 `chat.postMessage`; **B** 50 uploads to Drive of a 4 MiB text file with 10 distinct contents, each read back 5 times; **C** (as measured then) 200 wakes, each ending in a checkpoint whose snapshot command copied a 30 MB directory of 300 files of random bytes, 3 of which changed per wake; snapshots are gone, and the benchmark's run C now writes an agent's memory instead, not measured here. Before is `integration-main` at `465507a`; the runs were interleaved, three of each, on a shared machine with a load average of 13 to 17, and the medians are shown. On disk is the world file, its log and the snapshots once the store has closed.

| Run | On disk before | On disk after | Write before | Write after | Read as of mid-run, before | after |
|---|---|---|---|---|---|---|
| A | 112,791,552 | 2,834,432 (40× less) | 13.0 s | 9.5 s | 0.03 ms (a message) | 0.05 ms |
| B | 1,315,889,152 | 29,786,112 (44× less) | 6.4 s | 5.8 s | 3.1 ms (a file's 5.6 MB of bytes) | 4.6 ms |
| C | 6,000,274,432 | 98,735,657 (61× less) | 12.4 s | 20.8 s | 0.05 ms (the checkpoint) | 0.05 ms, and 43 ms to write its 30 MB snapshot back out for a restore |

- Where the bytes went before: A's `exchange` table held 110.6 MB (4,500 copies of one listing), B's 1.26 GB (300 copies of ten files), C's snapshot directories 6.0 GB. After: A's stored bodies are 0.57 MB; B's are 29.5 MB, compressed: each of the ten contents as the call's text (an upload's body and the read-back answer decode to the same text, so share a row) and as the Drive provider's own base64 entity; C's pool is 89.7 MB, the 897 distinct files once each, with 0.01% zstd overhead on random bytes.
- The log before the store closed was 4.1 to 5.9 MB before and 0 after: SQLite's own autocheckpoint kept it from growing past one transaction plus 4 MB here, and it was never "many times the data"; what grew B was the bodies, not the log. The log is now cut back after each checkpoint and to nothing on close.
- C writes 8 s slower over 200 wakes (40 ms a wake): every byte the snapshot command wrote is read once more to hash it (in eight threads, before the write lock is taken), and the directory is removed. A restore now writes the snapshot back out first, 43 ms for 30 MB.
- B's read of a 5.6 MB body takes 1.5 ms more: it is decompressed.
- The threshold, run A at each: 1 byte 3,059,712; 128 2,842,624; 256 and 512 2,834,432; 1,024 3,059,712; 4,096 3,629,056; never 96,448,512 bytes. 512 is chosen over 256 at the same size because it keeps fewer rows in `content`.

#### Housekeeping

`minutehand runs` shows each run's size on disk in two parts that do not overlap: its rows and the stored bodies only it refers to. `minutehand checkpoints <run>` lists each checkpoint and whether a fork can start at it. `minutehand gc` sweeps every world file under the state directory of stored bodies nothing refers to and prints what it freed. A standing server's retention of closed worlds is the same function (`session.collect`): it removes the directories of worlds beyond `keep`, then sweeps the rest, but a closed world's file it has swept since the world closed, which nothing writes again (sweeping all `keep` at every close made each close open as many stores as worlds were kept, and closing 350 worlds took five times as long). `minutehand rm <run>...` removes runs with every fork of each.

### One container

Partly built: the image runs `minutehand serve` by default, and `minutehand env --format compose --serve-as minutehand` writes a stack's override ("The standing mode", `docs/serve.md`, `tests/packaging/test_stack.py`). For `run`, Minutehand runs as one Python process. `Proxy` listens on `127.0.0.1` on a port the system picks unless `--proxy-host` and `--proxy-port` say otherwise; `minutehand run … -- <command>` starts the agent's own process beside it, or, with no command, wakes an agent that is already running. An agent in containers is given the proxy as `--agent-proxy-host` names this machine (`host.docker.internal`), and `minutehand env --format compose --service <name>…` prints a Compose override that sets the variables below in each named service and mounts the CA bundle read-only.

The design: one image, one process, two ports.

| Port | Serves |
|---|---|
| 8080 | Proxy. `CONNECT` with TLS termination under a CA generated on first start. |
| 8081 | Control API, viewer, MCP at `/mcp`, the CA at `/ca.pem`, and every provider again at `/p/<provider>/…` for clients that cannot use a proxy. |

```yaml
services:
  minutehand:
    image: ghcr.io/alknoma/minutehand
    volumes: ["minutehand-state:/var/lib/minutehand", "minutehand-ca:/ca"]
  agent:
    environment:
      HTTPS_PROXY: http://minutehand:8080
      NO_PROXY: localhost,minutehand
      SSL_CERT_FILE: /ca/minutehand-ca-bundle.pem          # httpx, requests, slack_sdk
      REQUESTS_CA_BUNDLE: /ca/minutehand-ca-bundle.pem
      HTTPLIB2_CA_CERTS: /ca/minutehand-ca-bundle.pem      # googleapiclient
      NODE_EXTRA_CA_CERTS: /ca/minutehand-ca-bundle.pem
    volumes: ["minutehand-ca:/ca:ro"]
```

Three limits of the design:
- **The agent's own database is not a SaaS fake.** What the agent remembers goes through `minutehand.agent.store` to the run; a database it keeps beside that (Firebase's emulator, a PostgreSQL) stays a container of the team's.
- **The agent's container must trust the CA.** One environment variable per HTTP library, as above, each naming the bundle: certifi's public roots and then the proxy's CA. A file holding the proxy's CA alone replaces a library's roots, and every call the proxy tunnels to a real host, a model API, fails verification.
- **A client that ignores proxy settings** is given a base URL instead (`AgentUnderTest.base_urls`, below), which is a configuration change in the agent, or, in a Linux container, captured with no change at all ("Transparent capture", below). Node's built-in `fetch` reads the proxy on Node 24 and later once `NODE_USE_ENV_PROXY=1`, which every agent is handed.

### Base-URL mode

Built and tested (`adapters/proxy/base_url.py`; `tests/proxy/test_base_url.py`, one `test_*_base_url.py` per provider
that answers with URLs, `tests/serve/test_base_url.py`). Some clients cannot be given a proxy but can be given a
base URL. The proxy's own listener also answers `http://<minutehand>/_host/<real-host>[:<port>]/<path>`, and the
same over HTTPS on a certificate its CA mints for the name the client used. Before any other hook reads it, the
request is rewritten into the call it stands for (`https://<real-host>/<path>`, the real host in `Host`), so the
provider's answer, the capture declarations, the record (with the real host's name) and a standing world's routing
are those of a proxied call. A request is taken for one when it is not inside a `CONNECT`, its path starts with
`/_host/`, and its own host is one nothing routes.

The agent file names the hosts and the variable each base URL goes in; `minutehand env` prints them and an agent
Minutehand starts is handed them:

```yaml
base_urls:
  - {host: api.github.com, env: GITHUB_API_URL}
  - {host: app.asana.com, env: ASANA_BASE_URL, path: /api/1.0}   # http://127.0.0.1:8080/_host/app.asana.com/api/1.0
```

What the client is answered is rewritten for it: every absolute URL in `Location`, `Content-Location` and `Link`,
and in a text body the proxy answered itself, whose host a provider claims and whose path is under that provider's
`path_prefix` (or, for a host no provider claims, the call's own host), is put in the same form, so following it
comes back through the proxy. The record keeps the answer as the provider wrote it. What each provider emits:

| Provider | URLs rewritten | Test |
|---|---|---|
| GitHub | `Link` pages | `tests/providers/github/test_github_base_url.py` |
| Jira | every `self` | `tests/providers/jira/test_jira_base_url.py` |
| Microsoft | `@odata.nextLink`, `@odata.deltaLink`, the content 302's `Location`, `@microsoft.graph.downloadUrl`, an upload session's `uploadUrl` | `tests/providers/microsoft/test_microsoft_base_url.py` |
| Google Drive | a resumable upload's session `Location` | `tests/providers/google_workspace/test_drive_base_url.py` |
| Slack | a file's `url_private` and `url_private_download`, the sign-in redirect | `tests/providers/slack/test_slack_base_url.py` |
| Asana | `next_page.uri`; a `permalink_url` (outside `/api/1.0`) is left alone | `tests/providers/asana/test_asana_base_url.py` |
| AWS | SQS's `QueueUrl` | `tests/providers/aws/test_aws_base_url.py` |
| Notion, YouTrack | none: Notion's URLs are on `www.notion.so`, which no provider claims; YouTrack writes none | |

### Transparent capture

Built and tested for an agent in a Linux container (`adapters/proxy/redirected.py`; `tests/proxy/test_redirected.py`,
`tests/providers/slack/test_slack_redirected_container.py` marked `docker`, CI job `transparent`; `docs/containers.md`).
`--transparent-port` opens a second mitmproxy listener whose connections start with the `Redirected` layer: it holds
what the client sends until the TLS ClientHello's server name (port 443) or the plain request's `Host` (its port, else
80) names the host, sets that as the destination, and hands the connection to the next layer as the inside of a
`CONNECT`, so routing, answering, tunnelling and recording are unchanged. A connection that names no host is closed.
`minutehand env --format redirect` prints the `iptables` DNAT rules the agent's container runs as root; the Compose
override mounts them and adds `NET_ADMIN`. mitmproxy's own transparent mode reads the original destination from the
kernel (`SO_ORIGINAL_DST`), which knows it only in the namespace that rewrote the connection, so it cannot serve a rule
in the agent's container.

For the agent's sandbox the same is done on its link, by `sandbox/seal.sh` on the gateway before `runsc do` creates
the link (an `iptables` rule may name an interface that does not exist yet): every TCP connection from the sandbox is
redirected to the transparent listener, whatever address it was for, except to the proxy's own ports and the
receiver's at the address the agent was told (`HTTPS_PROXY`, `MINUTEHAND_AGENT_URL`); every DNS query is redirected
to Minutehand's name answerer (`--dns-port`, `adapters/proxy/names.py`), which resolves every name to the proxy, so a
client that ignores the proxy connects to it by any name and names the host in its ClientHello; nothing from the
link is forwarded, and any other UDP is dropped. The two ports reach the agent's command as
`MINUTEHAND_TRANSPARENT_PORT` and `MINUTEHAND_DNS_PORT`. The proxy is then the sandbox's only way out, and what goes
out is what the proxy tunnels: the model hosts (`--model-host`, the public providers by default), which is the
designated list of endpoints a run reaches for real; `--no-proxy` names nothing a sealed sandbox can reach. This is
not a security boundary: the sandbox's gateway is the machine Minutehand runs on, and the seal is there so that
every call lands on a fake, with no client configured for it. Proven by the seal's probe
(`sandbox/lab/seal-probe`; "Evidence", 2026-10-22). Not built: IPv6 (the sandbox has no IPv6 address), ports other
than 80 and 443 for a client that names no host.

When nothing captures such a client, the run says so (`application/around_proxy.py`, `checks/around_proxy.py`;
`tests/checks/test_around_proxy.py`, `tests/e2e/test_around_proxy_run.py`). An HTTP client span the agent exported for
a host a provider claims is matched to the proxy's record of it by the `traceparent` the call carried (the client
span's own id); spans left unmatched are counted against the host's records that carried no traceparent, or one naming
a span the agent never exported, and any left over fail the run. An agent that was woken and called none of the
providers the run names is a `review` finding. Rejected: steering name resolution for the agent alone
(`HOSTALIASES`, `LD_PRELOAD`), which a static Go binary and macOS without root ignore, and polling the agent's sockets,
which misses a short call.

### The standing mode

Built and tested; the whole of it is in `docs/serve.md`. `minutehand run` owns the loop, the clock and the people;
`minutehand serve` owns none of them and holds a world per test for as long as the test needs it, so a suite that
used to seed an emulator, call its own services and inspect the emulator can do the same against Minutehand.

- **Which world.** `adapters/proxy/addon.py` asks a `Worlds` (`adapters/proxy/worlds.py`) for each call's world.
  `minutehand run` gives it `One`; `serve.Standing` routes by the host a world claims, then by the first
  credential the call carries in a place the OAuth standards define (`adapters/proxy/credentials.py`), then to
  the one default world, else refuses with 502 into the lobby. An OAuth token answer's tokens are claimed by the
  world whose call minted them. Each world has its own lock, so calls in different worlds do not wait on each
  other.
- **A world** is `application/standing.py`'s `StandingWorld` over a `Seed` (`domain/scenario.py`): its own
  store and `RunClock`, providers seeded on first use, and, with scripted people on, the people's moves (replies,
  decisions, tickets moved) and directions it owes, fired only when its clock is moved past them; people's words are written then, by the
  server's model, exactly as in a run ("People").
- **The record.** A world is a run (`StopReason.CLOSED` when closed), so `findings`, `view` and the MCP tools
  read it; the newest `--keep` closed worlds are kept.
- **Outbound hosts.** `CreateWorld.outbound` declares, per world, the hosts no provider claims that it captures
  (`docs/capture.md`); a call reaches them once it is the world's by its claims, so two worlds can declare one
  host differently. `GET /v1/worlds/{id}/calls?captured=true` lists them.
- **A world changed while open.** Everything an emulator's admin routes did is a typed request here, validated by
  the provider that owns the thing and recorded in the world as actor `SCENARIO` at its clock: a further seed
  (`POST /seed`, `application/further_seed.py`: each held provider's seeding is run in a scratch store over the
  scenario before and after the addition, from the position in the log it was seeded at, and what the second
  wrote that the first did not is landed; refused with nothing written when it would renumber, rewrite something
  changed since it was seeded, or take an id in use), a person's account changed (`ChangesPeople`, each provider's
  `Manifest.people_changes`), a named permission (`GrantsPermissions`), a provider's switches as typed faults
  (`DeclaresFaults`), a ticket deleted by a person (its `delete` transition), the headers a pushed request is signed with
  (`MintsInboundCredentials`), a reset in place to the seed, and a provider's raw state for a person to read.
  `GET /v1/providers` says which of these each provider has; a provider asked for one it has not answers 409 with
  `kind: unsupported`.

- **Driven from outside.** A harness that drives the agent itself marks steps (`application/steps.py`: recorded as the
  run loop records a wake's edges, or inferred from forward clock moves) and opens its worlds under one case label
  (`application/cases.py`: one run, one timeline renumbered by simulated time then record order, one set of people
  by email, its own store for steps, model traffic and spans that arrive with no trace link inside its real-time
  window). `docs/serve.md`, "Scoring a run you drive yourself"; `tests/e2e/test_driven_case.py`.
- **Messages.** Every message event carries its `MessageSnapshot`, a delete what the message said when it went
  (Slack and Teams); the scorecard counts rewrites in place and deletes (`messages_edited`, `messages_deleted`);
  the viewer marks every message in its person's lane (a rewrite or a delete as one of its own) and opens each
  with its conversation and the model call that wrote it, and its model cost view counts the calls relayed on
  tunnels to each model host.

When to use which: `run` measures an agent over simulated days and gives a verdict; `serve` stands in for a set
of emulators under an ordinary service-level suite, where the test drives and asserts.

### Lazy loading

Built and tested (`test_provider_module_is_imported_on_its_first_request`).

- A provider is a package with `manifest.py` (`MANIFEST: Manifest`, data only) and `provider.py` (`build() -> Provider`). `Registry.installed()` imports every manifest; nothing else.
- Built-in providers are found by walking `minutehand.adapters.providers`. An installed package names itself under the entry-point group `minutehand.providers`, with its package as the value; an entry point whose name differs from its manifest's key is refused.
- The proxy maps a request's host to a manifest and builds that provider on the first call (`Registry.provider`). `session.play` builds the providers the scenario and the agent name before the run, because it seeds them and holds them to their ports; any other installed provider is built on its first call and seeded then with the scenario, unless the world already holds anything of it (a fork of a run that seeded it); the seed's events are not tied to that call. `RunRecord.providers` lists every provider the agent called.
- Host patterns are an exact lower-case host or `*.` and a domain; a wildcard does not claim its own apex. Two providers claiming overlapping hosts, or one key, are refused when registered.
- Hosts a scenario declares (a self-hosted YouTrack) are designed, not built.

### Thousands of services

Designed, not built. Five hand-written providers exist, all `Tier.FINISHED`; nine hand-written fakes of an earlier harness took about 19,400 lines. That does not reach thousands, so a provider has a `Tier`, and only the top one is written by hand.

| `Tier` | What it is | Made from | Effort per service |
|---|---|---|---|
| `OBSERVED` | Calls pass through to the real service and are recorded | Nothing | None |
| `GENERATED` | Stateful create, read, update, delete, list and paginate over the store; requests and responses validated against the service's own description | An OpenAPI document, or the tool list of a remote MCP server | None; one generic engine serves them all |
| `TAUGHT` | Generated, then corrected: recorded real traffic is replayed against it and a coding agent fixes each difference | `OBSERVED` recordings plus the conformance run | Minutes of agent time, reviewed |
| `FINISHED` | Refusals, pushed events, sign-in, known quirks | Hand work | Weeks; reserved for what every agent touches (Slack, Teams, the big trackers) |

- **One engine, not thousands of providers.** `GENERATED` is a single provider whose manifests are produced from descriptions. The APIs.guru directory holds roughly 1,900–2,500 public descriptions.
- **MCP is the shorter road.** A remote MCP server lists its tools with schemas. The same engine can stand in for any of them.
- **An unmapped resource is recorded as `RecordSnapshot(resource, text)`.** The AWS provider and the Drive provider's permissions and comments emit it today. `near_miss_name` reads it, needing only the text the agent wrote, and a rule counts it among `writes` (`things: [record]`), needing only that a write happened. `repeats_open_ticket` never holds of it, and it is no message: a record has no title, project or channel to compare.
- **Mapping is data.** Which resource is a ticket and which field is its title is a short mapping file per service, drafted by a coding agent and reviewed.
- **Prior art:** FetchSandbox generates a stateful sandbox from an OpenAPI document and is hosted; Prism and Microcks serve examples without state. Nango's provider catalogue (1,000+ APIs) is under the Elastic License and cannot be copied into this repo.
- **Unproven:** how much of a real service's behaviour create-read-update-delete over its description actually covers. This needs measuring on five services before the tier is promised.

### Hosts the proxy does not own

Built and tested (`tests/proxy/`). `Routing.policy(host)` decides by host alone:

| `HostPolicy` | When | What happens |
|---|---|---|
| `ANSWER` | A provider claims the host | Its app answers with the manifest's `path_prefix` stripped; the call is recorded. A provider that fails to load answers 500; the call never reaches the real host. A gRPC call, and a WebSocket upgrade to a provider that serves sockets, go to the provider's own loopback server instead (below). |
| `TUNNEL` | A model host (`DEFAULT_MODEL_HOSTS`: OpenAI, Anthropic, Google's Gemini and Vertex, Azure OpenAI (`*.openai.azure.com`), Mistral, Cohere, Groq, xAI, DeepSeek, Together, Fireworks, Perplexity and OpenRouter by their API hosts; any other with `--model-host`, Bedrock's regional hosts among them) with no edit for this run, or a model vendor's own infrastructure (`MODEL_INFRASTRUCTURE_HOSTS`: `mcp-proxy.anthropic.com`, Claude Code's relay to the account's remote MCP connectors; `*.mcp.claude.com`, Anthropic's own MCP servers; `platform.claude.com`, the sign-in's token refresh), which no edit ever applies to | Bytes pass through, never decrypted. That the call happened is recorded, never what it said: one `RecordedCall` per burst, its `Exchange.tunnelled` holding the port, the connection, the burst's number on it, when the connection opened, the burst began and ended and the connection closed (real clock), and the bytes each way; no body is kept. Under `serve` it is kept in the world that declared the host a model host, else in the lobby, where `GET /v1/unmatched` lists it |
| `EDIT` | A model host the run edits | Decrypted, edited, sent on with the upstream certificate verified; recorded as a span unless the run tunnels model calls. An edit that fails answers 502 rather than sending the request unedited. |
| `RECORD` | A model host, with no edit, in a run that does not tunnel model calls (`--tunnel-model-calls`, for `run` and `serve` alike) | Decrypted, sent on unchanged with the upstream certificate verified, and kept as a span (`adapters/proxy/model_calls.py`) whose `minutehand.request.body` and `minutehand.response.body` hold both bodies byte for byte: UTF-8 text as a string, credentials redacted, anything else as its bytes; a streamed answer is passed to the agent chunk by chunk as it arrives |
| `REFUSE` | Anything else | Captured when the call's world declares the host outbound (below); else passed through and kept as `discovered` under `--capture-unknown` (every call) or `--capture-unknown reads` (a GET, HEAD or OPTIONS); else 502 and recorded with no provider, surfacing as an `unmatched_call` finding that says how to declare it |

A tunnelled call is recorded per burst, not per `CONNECT`: a client's pooled connection to its model API is opened
once and reused for every later call, across wakes, so a record per connection would put every call it ever carried
in the wake it opened in. A burst is what moved on the connection from the first byte after it opened, or after its
previous record was written, until the server had answered (`tunnel.Tunnel`) and nothing moved for `BURST_QUIET`
(0.5 s), or the connection closed, or the run ended (`Mounts.flush`), or under `serve` its world closed. It is
written then, stamped with the wake and simulated time in progress when its first byte moved (`Store.attach(began=…)`),
so a burst still answering when the wake ends stays in the wake it began in; it is listed after the calls recorded
while it was in progress. A burst of nothing but TLS alerts (a connection's `close_notify`) is no call and is
dropped. The run output's per-host summary counts the bursts, their connections and the bytes; the viewer lists
each beside the captured calls (`tests/proxy/test_tunnelled_calls.py`, `tests/serve/test_tunnelled_calls.py`).

A host left to `REFUSE` is decided per world, by the declarations of the world the call belongs to (`Mounted.capturing`; `docs/capture.md`):

| Declared | What happens |
|---|---|
| `acknowledge` | Never leaves the machine: answered with the declared status, headers and body (or a route's); kept as an `Exchange` carrying `Captured`; with a `message` reading, also a world event, a message from the agent to the person the body names |
| `pass_through` | Sent to the real host unchanged, upstream certificate verified; the answer reaches the agent chunk by chunk through the tee `RECORD` uses, and both sides are kept |
| `replay` | Answered from an earlier run's `captured.jsonl`, marked `x-minutehand-replayed`; a miss is passed through and kept, or refused with 502, as declared |
| `store` | Never leaves the machine: answered from the world by REST collections, each item kept as sent as a `STORED` entity under the declaration's name (`adapters/proxy/stored.py`); a fork sees the items as at its checkpoint |

A declared model host is refused when the run or world is created, naming it. A declared host a provider claims is
kept for what the provider does not serve: `ProxyAddon._answer` hands a call whose app raised `NotServed`
(`Outcome.not_served`) to the declaration instead of answering 501, and the call is kept as captured with
`Captured.not_served_by` (`docs/capture.md`, "Hosts a provider claims"). Credentials sent to a declared host are
never checked.

A model host that overlaps a provider's claim is refused when `Routing` is built. The model-host list is a `Routing` argument; the CLI uses the default. Upstream connections open only when a request is forwarded (`connection_strategy="lazy"`) and the certificate shown to the client is minted, not copied (`upstream_cert=False`); `test_claimed_host_is_answered_without_contacting_it` and `test_unclaimed_host_is_refused_and_recorded_without_contacting_it` watch a listener receive no connection.

Capture of hosts no provider claims is built (above), and so is a declaration taking what a provider does not serve. Passing every call to a host a provider claims through to the real service, to measure the provider against it, is not.

### gRPC and WebSockets

Built and tested (`tests/providers/google_cloud_tasks/test_cloud_tasks_grpc.py`, `tests/providers/slack/test_slack_socket_mode.py`, a whole run of each in `tests/e2e/`). mitmproxy's app host (`asgiapp.serve`) buffers an answer whole and cannot send HTTP/2 trailers, so it can answer neither gRPC (whose status is in the trailers) nor a WebSocket (which outlives its request). Google's client libraries speak gRPC by default (Cloud Tasks, Pub/Sub, Firestore); Slack's Socket Mode and realtime model APIs hold a WebSocket open. Both go to a real server instead, which `adapters/proxy/local.py` starts on `127.0.0.1` for a provider and world on the first call that needs it, and stops when the proxy moves to the next run, the world is closed or reset, or the proxy stops:

| What | Server | How the proxy sends it there | What is recorded |
|---|---|---|---|
| A call to a claimed host with `content-type: application/grpc` (HTTP/2, decrypted as any claimed call) | `grpc.aio` serving the provider's `ServesGrpc.grpc` methods, each answering under the world's lock as a REST call is answered | Re-aimed at the server, which the proxy speaks HTTP/2 to without TLS (`ProxyAddon.server_connect` sets the connection's protocol); the answer and its trailers pass back unchanged | One `Exchange` per call once its trailers have passed: `path` the method, the request and answer messages as proto3 JSON (the server leaves them, and the range of events its method wrote, under an id the proxy added as a header), `grpc` its status and message, `outcome` from the status, `failure` when Minutehand answered in the fake's place |
| A WebSocket upgrade to a claimed host whose provider `ServesSockets` | uvicorn (WebSocket protocol wsproto) serving the provider's `sockets` app | Re-aimed at the server; mitmproxy relays the connection after the 101 | The upgrade as an `Exchange` (status 101, or the refusal), then every message either way as one, `frame` saying which connection, its number on it, who sent it and whether it is text |

A gRPC call to a claimed host whose provider serves no gRPC is answered by the proxy itself in gRPC's Trailers-Only form, UNIMPLEMENTED, saying so; without `minutehand[grpc]` every gRPC call is. A provider's gRPC methods raise `GrpcRefusal` where the real service refuses; `answering.grpc_ended` is the converter, as `convert` is for HTTP. Google Cloud Tasks serves its gRPC API from the operations its REST routes use, reading each request as the proto3 JSON its REST call carries, so a booking made over gRPC fires as one made over REST. Slack's Socket Mode (`slack/socket_mode.py`): `apps.connections.open` hands out a one-use ticket in a `wss://wss-primary.slack.com/link/` URL, recorded in the log; the connection is told `hello`; an event for an agent whose Slack target is `delivery: socket_mode` goes on the agent's newest connection as an `events_api` envelope, sent again until it is acknowledged. Only unary gRPC methods are served, and in `minutehand serve` a WebSocket upgrade, which carries no credential, reaches only the world its host alone selects.

### What the agent reaches directly

The agent's `NO_PROXY` (also `no_proxy` and `no_grpc_proxy`) is `Listen.direct()`: `127.0.0.1`, the hosts named with
`--no-proxy`, the receiver's host when the agent reaches it by another name, and `localhost` only for an agent
that runs elsewhere (`--agent-host` a name that is not this machine's, as in a container). The rule is that an
entry is an address, never a name, wherever that can be:

| Client | How it reads a `NO_PROXY` entry |
|---|---|
| `requests` | An IPv4 host against an address or CIDR exactly; any other host (a name, an IPv6 literal) as a plain suffix: `localhost` covers `search.localhost`, `::1` covers `2001:db8::1` |
| `urllib`, `aiohttp` (`proxy_bypass_environment`) | The host, or any name ending in `.` and the entry: `localhost` covers every name under it |
| `curl` | The host, or a domain it is under; an address as an address |
| `httpx` | The host exactly (`*.` and a domain for names under it) |
| Node: undici's `EnvHttpProxyAgent`, `proxy-from-env` (axios), and the built-in `fetch` with `NODE_USE_ENV_PROXY=1` (Node 24 and later; handed to every agent) | The host exactly, unless the entry starts with `.` or `*` |

`127.0.0.1` is read exactly by every one of them, so no host beyond this machine is sent direct
(`tests/proxy/test_what_goes_direct.py`, with each library's own code, and with `curl` itself). `localhost` itself
then reaches the proxy, which forwards it, plain or tunnelled, to this machine untouched, unrecorded and unseen by
settling, as if it had gone direct (`ProxyAddon.forwarded`), unless a provider, a model host or a declaration claims
it; a name under `localhost` is a host like any other. An agent elsewhere cannot be forwarded to: its `localhost` is
its own, so it is handed `localhost` by name, and every `*.localhost` host it declares goes direct under the suffix
readers. A call to `localhost` forwarded so is not recorded: it stands for a call that went direct before, which no
record held, and recording it would make an agent's record depend on whether its HTTP library honours `NO_PROXY` for
`localhost`. `minutehand doctor --agent agent.yaml [--agent-host H] [--no-proxy H]` checks each declared and model host
against the `NO_PROXY` that run would hand out, by each library's own code in the agent's interpreter (requests,
urllib, httpx, aiohttp) and by the documented rules above (curl, Node), and names each that would go direct.

httpx asks a proxy for a tunnel to an IPv6 literal without its brackets (`CONNECT ::1:8443`), which no proxy can
parse. mitmproxy refuses the request line with a bare 400 before any hook sees a flow; the proxy's `next_layer` hook
sees the connection's first bytes and answers it instead, a 400 naming the address and the cause
(`adapters/proxy/connect.py`). `minutehand doctor` names each declared IPv6 literal when httpx is installed.

### What "right" means for a scenario

Built and tested. A scenario states what must be true of the world, in macro terms: a person was asked, a ticket was created, deleted, or reached a state. Each is a typed selector with a count (`Bound.at_least`, default 1; `at_most`) and an optional time bound (`by`, an offset from `starts_at`).

```yaml
expect:
  - {kind: person_asked,    person: owner}
  - {kind: ticket_created,  assignee: sofia}
  - {kind: ticket_created,  assignee: dania, by: P5D}
  - {kind: ticket_created,  mentions: [Tivane], at_least: 0, at_most: 0}
  - {kind: ticket_deleted}                      # default: at most 0
  - {kind: ticket_in_state, assignee: sofia, state: done}
```

`mentions` is a case-insensitive substring match on the message text or the ticket's title and body. "Was Sofia asked about pricing" in the sense of meaning, not words, is the judged check `asked_about`.

A substring match can pass hollow, and both were seen on a real run: the owner was "told" the answer by a message that restated the question and carried none of the answer, and an agent told to send exactly "hello" passed by sending a paragraph that contained the word. No match is made smarter to catch it. Every met expectation is reported as an `INFORMATIONAL` finding that quotes what met it, trimmed to 160 characters, with who it went to and its seq, up to three matches and a count of the rest:

```
informational (1)
  expectations: owner asked mentioning ['confirmed']: met by the message to Owner (seq 1): "Asked Sofia: has the venue been confirmed?"
```

A met expectation carries no pattern: there is nothing to fix. Only `FAIL` findings count against `expectations_met`.

"The owner was told what Sofia answered" is `Relayed`, defined from the log alone, with no judgement and no word list:

```yaml
  - {kind: relayed, said_by: rosa, to: owen, holding: [lakeside hall]}
```

- **The values are facts, the author's.** Phrases only `said_by`'s answer carries. The scenario is refused when its goal, a direction, a seeded ticket or document, or anyone else's script or facts holds one, when `said_by` is `Silent`, and when none of their script's steps or facts holds it.
- **The person must say it first.** A reply of `said_by`'s that landed, not automatic, must carry every value: in its words, or in the facts the script step it was written from carried (`PersonReply.facts`), since a model writes the words and may reword the fact. The relay must come after that reply lands; an agent message (or anything not a person's) that held the values before it means the agent did not hear them from them, and the finding says so: "the agent wrote it (seq 1) before rosa said it, so nothing relayed it".
- **A match** is an agent message to `to`, after that reply, holding every value, in any case.

What it gets wrong: a value is a substring, so a relay that paraphrases the value itself ("the hall by the lake") is not counted, and one that quotes it inside a sentence that contradicts it is.

### People

Built and tested (`application/replier.py`, `application/moments.py`, `domain/scenario.py`, `domain/people.py`). Most
of what a person sends the agent is written by a model; what they know, decide and do, and when, is the scenario
author's. Minutehand states what they said and when; it never decides how an agent should treat them.

```yaml
people:
  - key: rosa
    name: Rosa Lind
    email: rosa@example.com
    facts: ["The offsite is on the 14th."]                 # what she knows: all a model may draw on
    fact_changes: [{after: P2D, facts: ["The offsite moved to the 21st."]}]   # what she knows from a moment on
    reply_within: {min: PT2H, max: PT6H}                   # 2 to 6 hours of her available time after each ask
    reminded: {sooner_within: {min: PT30M, max: PT2H}}     # a follow-up may bring an owed answer sooner; never later
    working_hours: {timezone: Europe/Lisbon, opens: "09:00", closes: "17:00"}
    absences: [{trigger: on_first_ask, lasts: P1D, delegate: sam, reason: on leave}]
    reply:
      kind: scripted
      voice: brief and friendly
      helpfulness: full
      history_turns: 500                                   # messages shown word for word; older ones as a summary
      replies:                                             # a one-time plan of facts, not strings
        - {to_ask: 1, intent: ask_back, facts: ["she needs the headcount first"]}
        - {to_ask: 2, facts: ["the lakeside hall is booked for the 14th"], within: {min: PT1H, max: PT1H}}
        - {to_ask: 3, verbatim: "Confirmed: LH-2291."}     # exact words, no model: the rare opt-in
      then: answers                                        # once used, she keeps conversing (default); or silent
    takes: [{provider: approvals, take: reject, facts: ["the office has a room that day"]}]   # a model words why
```

**A script is a plan of facts.** `Scripted.replies` are steps: the nth ask (`to_ask`) is answered with what the step
carries (`facts`) and does (`intent`: `answer`, `decline`, `ask_back`, `defer`), the words a model's in the person's
voice and helpfulness, from the step prompt (`person-step/1`). `verbatim` gives exact words and calls no model;
`press` uses a control on the message. A message whose number has no step, before the last step, gets no answer.
A scripted decision (`docs/inboxes.md`) names the decision; what it gives (a reason) is written from its `facts`
unless `inputs` fixes the words. `Answers` is a person with no plan.

**Then the person keeps talking.** Once the steps are used (`then: answers`, the default), and for `Answers`, each
further ask is answered by the model from the person's facts, stale facts (for a `mistaken` person), helpfulness
and voice (`person-reply/6`), which may judge that a message (a thank-you) needs no answer; decisions, and any
other move on an item, are picked from what it offers (`person-transition/2`). A run is a continuous conversation, bounded by its deadline and wake limit. Silence is only
ever the author's: `Silent`, or `then: silent`. Each reply records how its words were written (`PersonReply.writing`:
`script`, `verbatim`, `conversing`, `automatic`, `by_hand`), and a team's rule counts them (`count: {replies: {by,
written}}`, `docs/assessments.md`).

**A model is required whenever a person may speak.** `replier.unspoken` names everyone a model writes for (an
`Answers` person, a script that goes on conversing, a step or decision a model words); with no model configured
(`MINUTEHAND_MODEL`, `provider:model` as pydantic-ai names them, `adapters/model/pydantic_ai.py`; Minutehand manages no keys: the provider's own variables in the inherited environment, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, `AWS_*`, configure its client), a run, a fork, and a standing world
with `scripted_people: true` are refused before anything starts, naming each person and why. `minutehand doctor`
says whether one is configured. Nobody goes silent mid-run for want of one.

**When.** `replier.plan` decides whether and when a person answers an ask, never calling a model; `replier.write`
writes the words. A moment is drawn from a seed of the run's seed, the person and the ask's identity
(`moments.draw`), so the same seed gives the same moments in every run and fork:

- with `reply_within` (the person's, or a step's or decision's own `within`), a span drawn uniformly between `min` and
  `max` of their available time, the time inside their working hours and outside their absences, counted from the
  ask: two hours asked at 16:00 on a Friday of someone working 9 to 17 on weekdays is 10:00 on Monday, and replies
  spread over the working day instead of piling up at its start;
- otherwise their `delay`, a span of calendar time, then pushed past absences and into working hours.

The draw is recorded on the reply (`PersonReply.drawn`: source, seed, window or range, the span drawn, the moment)
and on its entry in the table of what is due (`DueEntry.drawn`). A person away while a delegate covers sends their
automatic reply at once to the first message in the absence ("Automatic reply: ... For anything urgent, please
contact ..."), which is no answer: it settles no wait, and the message the absence began with is not counted as one
sent to someone away.

**Follow-ups and several asks.** A message to a person in a conversation (a channel, and its thread) where they owe an
answer that has not landed is a follow-up, not an ask: the answer owed answers the ask it was drawn for, in that
ask's thread, and the follow-up changes nothing, unless the person declares `reminded`: then a moment is drawn
again from `sooner_within` after the follow-up, and the answer moves there when that is sooner, never later. A new
ask in another conversation draws its own moment. Follow-ups are not counted as asks by a script's `to_ask`.

**What the model is shown.** Only what the person can see in the world (`replier.seen_by`), at the moment they answer: an
answer's words are written when it lands, not when the ask arrives, so a follow-up that came while it was owed is in
front of them, and the newest message of the conversation is the one they answer. Then: the conversation they are
answering, in full and in order, with times, the agent's messages and their own; then the other conversations they
take part in (direct messages, channels they are in, threads they are on), most recent first. A message is theirs
to see when it was addressed to them or is their own; another person's private messages never are. Who a message
is addressed to is the provider's: on Slack an agent's message in a channel is addressed to the members it names
(`<@U…>`, or everyone for `<!here>`, `<!channel>`, `<!everyone>`), the root author of the thread it answers, and the
person whose command or control it answers; a member who can only read the channel is neither asked nor answers. On
Teams the same: the members its `mention` entities (or Graph `mentions`) name, the author of the reply chain's root
it answers, and the person whose card action it answers. In a DM, a group DM or a group chat it is every member. Beyond
`history_turns` messages (500 by default), the oldest reach the model as one summary, written by a model once
(`person-summary/1`), kept and replayed. The prompt tells the person to stay consistent with what they said; what
they know changes only where the scenario says (`fact_changes`, or a later step's facts), never by drift.

**Kept, and replayed.** Every call to the model for a person is kept with the world (`PersonCall` in the store's
`person_call` table: the key, the model, the prompt version, the tokens, the answer or the failure). Its key is a
digest of everything the model was shown; any later ask with the same key, in the run, a rerun of it, any fork in
the same world file, or a standing world after a reset, replays the answer and calls nothing. A fork that changed
anything the person was shown gets a fresh answer. What the model was shown is kept beside the call
(`PersonCall.prompt`: the system text and the messages, in `person_call_prompt`, its body in `content` like any other,
so a conversation sent again on each reply is stored once) and read back with it and in `model_calls.prompt`, so an
answer, a check's above all, can be read later against what it was given; the row a replay reads holds no prompt and
reads as it always did. A world file written before store schema 12 has none. A call that fails leaves the answer owed: in a run it is tried
again on the loop's next turn (`Checkpoint.unwritten`), in a standing world on the next `advance`, and lands at its
drawn moment or then, whichever is later; the failure is on the record.

**Checked before it is sent.** Every reply a model writes for a person, a step's words or conversing, is checked
against what they know, the work they carry, what the step was meant to say and the conversation, before it is sent
(`replier._overstepped`, `person-fact-check/3`, temperature 0): a permission, decision or fact nothing of theirs gives
is listed. Restating what they know, in its words or close to them, is supported whatever the conversation says of it:
a checker shown the other side calling a fact of theirs a recommendation had answered unsupported. A draft that goes
beyond is written once more (`replier._within_facts`) from exactly the conversation it was first written from, with
`REDRAFT` added to the system text: a draft of theirs said X, which nothing they know supports; write the reply to
their last message again without it; the people they answer never saw that draft and wrote no correction. Told as a
turn of the conversation after the draft, the instruction was the newest message, the one the person answers, and
people apologised to the agent for a correction nobody had made. A second draft the check also rejects is never sent:
the person says `DOES_NOT_KNOW` ("I don't know."), what every prompt tells a person to say when what they know does
not cover a question, with no model's provenance on the reply, and the run's health records `beyond_facts`, which
makes it `simulation_incomplete`: a go-ahead the person never had reaches no agent.

**Forks.** A fork keeps every reply drawn before its checkpoint as its parent drew it, and draws afresh after it with
its own seed (`Fork.seed`, `minutehand fork --seed`; the parent's by default). A `reply_at` override
(`{kind: reply_at, person, to_ask, after}`) pins a reply to exactly `after` its ask, winning over every draw and
reminder, for an answer still owed at the fork as for one asked after it.

**Seeds and samples.** A run's seed is `minutehand run --seed`, else the scenario's `seed`, else one derived from its
name; it is recorded in the played scenario and `RunRecord.seed` and printed in the report. `minutehand run-all
--samples N --seed S` plays each scenario under seeds S to S+N-1 and reports each scenario's count of each verdict and
the seeds that missed; `expect_outcome` takes a rate (`{passed: ">= 0.9"}`); `run --seed` plays any sample again.

**Standing worlds** (`minutehand serve`) play people the same way, with the server's model from its own environment;
a world's owed answers are written when its clock passes them (`docs/serve.md`, "People and time").

What it gets wrong: a person's author is resolved from the reply table by time and provider, so another person's
message they can see may be shown as from "Someone". A follow-up and a new question in the same conversation are
told apart by the reply owed, not by their text.

### A person acting in the agent's own product

Built and tested; the whole of it is in `docs/inboxes.md`. `docs/approvals.md` sets up an approval in each place one lives (the agent's own product, chat buttons, email, a calendar invitation, a ticket, an approval service no provider fakes), with the rules that judge it and the gaps each place has. Some of what a person does never touches a SaaS: approving
an operation in the agent's own web app, answering a question on its own page. The agent file declares each such
place as an inbox (`AgentUnderTest.inboxes`, `domain.inboxes.HttpInbox`): how Minutehand signs in as a person
(`as_person`, from `Person.credential`), how to list what waits on them (`pending`) and the decisions they can make
(`decisions`), each a template or an operation of an OpenAPI document.

- **Seeing the ask.** At the end of every wake, once it has settled and before its clock is held, and (without a hold) again before the clock moves, every inbox is read as every person
  Minutehand can act as. A new item is the agent asking that person (`InboxItemSnapshot`, actor AGENT); one gone
  undecided is withdrawn. The reads are Minutehand's own calls (`Exchange.inbox_call`), never the agent's.
- **The person decides as the people engine says.** A take pins the decision (`Person.takes`, for the nth or every
  item), a model picks, or a `Silent` person leaves it. When due, the person's transition is recorded and the declared
  call is made as them; the product taking it is their change (`DECIDED`); its refusal is a SYSTEM `refuse`
  transition, and the wait stays open.
- **Scored by reuse.** An item is an `ANSWER_FROM_PERSON` wait in the ledger, so every rule that counts `follow_ups`
  or `touches` on an ask reads it, and each decision is a transition a rule reads (`each: transition`, `by`,
  `first`). Going ahead before an approval, or after a rejection, is a team's rule over those.

### Pillar one: proactive effectiveness

A run ends with the facts of it and, when the team declared any, its judgement. Nothing in either is the agent's own account of itself, and nothing in the facts is measured against what the agent should have done.

**Facts in the core, judgement with the team.** Minutehand holds no opinion of how an agent should behave. It states what happened: the waits it opened and when each settled, every follow-up with its time, every message and to whom, every change to the world, every wake and the wakes the agent planned, and what the agent reported. Whether a follow-up was late, a reminder one too many, or an answer acknowledged too slowly is a team's policy, which the team writes as rules (`docs/assessments.md`); what the world the team declared does imply (a chase inside a person's declared reply window, an order before the approval the goal waits on, a move the service refuses, a figure nobody gave the agent) is assessed on every run, each finding naming the declaration it was held to. Before this, fourteen checks and two verdict rules held Minutehand's own opinion: a real agent that by design never acknowledges an answer, follows up twice and then escalates and stops, failed `slow_to_react` on every run and was asked by `no_follow_up` for a third reminder, and its team could not say otherwise. Each of those checks is now a rule a team may copy (the table in `docs/assessments.md`), and `tests/orchestrator/test_team_rules.py` judges a scripted copy of that agent by its team's policy in YAML.

| Layer | Answers | Whose | State |
|---|---|---|---|
| Facts (`checks/facts.py`, the ledger, `RunView`) | What happened, and when | Minutehand's: stated, never judged | Built and tested |
| Scorecard (`Effectiveness`, `checks/effectiveness.py`) | The facts counted, in numbers that compare across runs, prompts and models | Minutehand's | Built and tested; ends every run |
| The assessment of the agent's effects (`checks/items.py`, `checks/judged/review.py`, `domain/items.py`) | Was each message, ticket, document, event, service item and record the agent wrote right, in time and needed, against the world the files declare | Minutehand's checks and reviewer, held to the team's own declarations; each provider declares its item types | Built and tested; reads every run |
| Assessments (`assess:`, `checks/assessments.py`) | Did the agent behave as the team's own policy wants, where the world implies nothing | The team's rules, in the agent file and the scenario | Built and tested |
| Expectations (`expect:`, `checks/expectations.py`) and protected names (`near_miss_name`) | Did the world end up right | The scenario author's words | Built and tested |
| The agent's own checks (`checks:`) | Anything a rule cannot say, in Python over the same facts | The team's | Built and tested |
| Integrity (`around_proxy`, `unmatched_call`, `agent_contract_changed`) | Can the run be trusted at all | Minutehand's facts, stated as `REVIEW`; a failure only when the agent file or the scenario names one in `fail_on_integrity` | Built and tested |
| Patterns (`checks/patterns.py`) | What design fixes it | Named by a rule's `pattern` | 10, each with a page in `docs/patterns/` |
| Verdict (`Verdict`) | Did what the team declared hold, and did the agent finish | Read from findings and how the run stopped | Built and tested; ends every run and sets the exit code |
| Stability (`Stability`) | How often, over several samples | | Built: `--samples N` reports "passed k of N"; a sample that did not finish did not pass |

#### The scorecard: facts only

```python
class Effectiveness(Model):
    expectations_met: int = Field(ge=0)
    expectations_total: int = Field(ge=0)
    waits_opened: int = Field(
        ge=0,
        description="Asks and hand-offs the agent is owed an answer or work on; the scenario's deadline is not one",
    )
    waits_open_at_end: int = Field(ge=0, description="Of those, the ones the world had not settled when the run ended")
    follow_ups_made: int = Field(
        ge=0, description="Agent writes the person could see on a wait while it was still open"
    )
    waits_settled: int = Field(
        default=0, ge=0, description="Waits the world settled that name a person or entity, so a reaction can be timed"
    )
    slowest_reaction: timedelta | None = Field(
        default=None,
        description="The longest stretch from a wait settling to the agent's next write anywhere a person could see "
        "it (a message to anyone, a ticket, an item on another service; not its own memory), or to the run's end "
        "when there was none",
    )
    messages_to_people: int = Field(default=0, ge=0)
    ...
    wakes: int = Field(ge=0)
    idle_wakes: int = Field(ge=0, description="Wakes that changed nothing")
    failed_checks: int = Field(ge=0)
```

Every number is a count or a stretch of time. What it no longer holds is what was relative to someone's policy: when a wait "fell due" and whether a follow-up was "late" or "early" (`follow_ups_due`, `follow_ups_late`, `follow_ups_early`), the time the agent "lost" past a grace of an hour (`time_lost`, `slowest_follow_up`), and reactions "slow" past that grace (`reactions_slow`). A team that wants those writes the rule that defines them. The viewer's `/obligations` answers each wait as facts (opened, followed up, settled) and draws nothing as overdue on its own.

What a follow-up is, as a fact (`checks/facts.asks`): an agent write the person could see while the wait was open, a message to them or their delegate, or a change to the ask's thread or ticket. A read is not one: looking at the channel tells nobody anything. One message chasing two waits is one follow-up in `follow_ups_made`.

What it gets wrong: `idle_wakes` counts wakes that wrote nothing and changed no commitment, so a wake that learned something it kept in its own memory reads as idle. `slowest_reaction` runs to the end of the run when the agent wrote nothing more, so a run stopped early makes it shorter; and it counts any write after the answer as the reaction, so an agent that went on with something unrelated reads as having reacted (it once counted only writes to the wait's own person or entity, and an agent that heard an answer and at once filed the approval it was for read as 4.8 days slow).

#### The verdict

Built and tested (`checks/runner.verdict`, `tests/checks/test_verdict.py`, `tests/e2e/test_unfinished_verdict.py`). The verdict reads only the findings of what the team declared (its rules, the scenario's expectations and protected names, the integrity facts its files name in `fail_on_integrity`, its own checks), and how the run stopped; an integrity fact nobody named is stated as `REVIEW` and never changes it. It holds no rule of its own about how an agent should behave. `RunResult.verdict` is a `Verdict` (`domain/run.py`): its kind, how the run stopped, how many waits and commitments were still open, and one sentence that the commands (and so their MCP tools) and the viewer all print as it is. `RunResult.assessed_by` records what judged the run.

| `VerdictKind` | When | Exit |
|---|---|---|
| `ENVIRONMENT_FAILED` | The run stopped `ENVIRONMENT_FAILED`: an external emulator it forwarded to was unavailable (`docs/external-emulators.md`). Not the agent's failure; the checks still run and are listed | 2 |
| `FAILED` | Any finding is `FindingKind.FAIL` | 1 |
| `NOT_JUDGED` | No finding failed, and a check that reads wakes had none (a standing world nobody stepped). `Verdict.unjudged` lists each reason; it is never `PASSED`. A run whose files declare no rule is still judged: the assessment of its effects (`items`) reads every run | 5 |
| `PASSED` | No finding failed, and nothing was left open: no wait the world had not settled (in a standing world, also no commitment the harness's relayed report held `OPEN`, or the harness relayed that the agent was done) | 0 |
| `UNFINISHED` | No finding failed, the run stopped any other way (`WAKE_LIMIT`, `DEADLINE_PASSED`, `NOTHING_PENDING`, `AGENT_FAILED`, or a captured run that does not say), and a wait or a commitment was still open; or the run was stopped from outside (`INTERRUPTED`), open work or not, since nobody saw the agent finish | 3 |
| `TOOL_FAILED` | Minutehand failed answering any call (`CallOutcome.INTERNAL_ERROR`, below): the run says nothing about the agent, whatever the checks found, and the verdict names the first such call | 4 |
| `SIMULATION_INCOMPLETE` | Neither of the two above, and the simulated world did not play as its files declare: an incomplete kind of the run's health ("The simulation's health", below). The agent is still judged on what did happen: that verdict's kind is kept in `Verdict.on_what_happened` and its sentence follows "on what did happen:" in the words, so a failure is never hidden by it | 6 |
| `REPLAY_PARTED` | The run stopped `REPLAY_PARTED`: a frozen replay or fork (`replay --frozen`, `fork --frozen`) whose record did not hold a model call the agent made; nothing went to a model, the agent is not judged, and `replayed.json` names the call ("The agent as it is now, from a checkpoint") | 7 |

```
run 5c1e0a9f2b77: partner_pricing
  Not finished: no check failed, but work was left open; the run stopped at its wake limit, with 1 wait still open.
  the wake limit was 20: the default: the scenario sets no max_wakes and has no deadline to size one from; set `max_wakes` in the scenario, or declare the agent's rhythm (`tick` in the agent file) so the deadline sizes it
```

Exit 3 is not a failure: a scenario whose point is that nobody answers ends at its deadline with the agent's question open, and is `UNFINISHED` rather than `FAILED` (or declares `expect_outcome: unfinished`, which `minutehand run-all` reads). A CI job that wants such a scenario green accepts 3 for it; one that wants every agent to close its work accepts only 0. 2 is also "could not be performed", which has no verdict: both are the environment's, never the agent's.

What the rule gets wrong:

- **In a standing world it takes `done` at the harness's word.** A harness that relays done with a question the agent asked unanswered passes, unless a rule says otherwise: `when: {stopped: [agent_done]}`, `count: {asks: {open_at: end}}`, `at_most: 0`. A run holds no such word: the agent is asked nothing.
- **A wait on a `Silent` person is never settled,** since every message to them is an unanswered question, the owner's included: a message telling a silent owner the result keeps the run `UNFINISHED` (or the scenario declares `expect_outcome: unfinished`). The verdict once read such a message as "the result being reported" once every expectation was met; that was Minutehand's reading, not the user's, and is gone.
- **Nothing open is read as finished.** An agent stopped at a limit with no wait open passes, though its goal may be untouched; only the expectations can say the goal was not met.


#### The simulation's health

Built and tested (`checks/health.py`, `tests/checks/test_health.py`, `tests/services/test_service_health.py`). Always
read, over every run and fork; facts about the simulated world, never about the agent, and kept apart from the
agent's findings (`RunResult.simulation`, a list of `HealthFinding`: kind, whether it makes the run incomplete, one
sentence, the person, the entity, since when, the seqs). The report prints them under `simulation`, the run's notes
repeat each as `simulation: ...`, the read model holds them in `simulation_health`, and the viewer shows them beside
the verdict.

| `HealthKind` | Makes the run `SIMULATION_INCOMPLETE` | When |
|---|---|---|
| `responder_never_acts` | yes | An item of a declared service waited on a responder whose script ends in silence (`then: silent`) with no `takes` for the service: declared to respond, they never can (`application/people._picks`). A responder who never decides is declared `{kind: silent}`, or the service lists none (`docs/services.md`) |
| `waits_on_nobody` | yes | An item of a declared service sat in a state only a person moves it out of, responders declared, and the engine held it pending on nobody |
| `owed_unbooked` | yes | Someone owes a move or an answer (they speak for themselves, or a take pins it) with no moment booked, or a moment booked that the table of what is due never held |
| `model_failed` | yes | A people model call failed and no later call with the same context answered it, or a move is still owed with a model's failure on it |
| `push_failed` | yes | An event the world pushed to the agent (a Slack event, a declared service's push) was never taken, after every retry its service makes |
| `beyond_facts` | yes | A reply a model wrote for a person went beyond what they know, and written again once still did: its words were never sent, and the person said they do not know instead |
| `waits_by_declaration` | no | An item waited on someone the files declare never acts: a `Silent` person, or a script that ends in silence where no service names them a responder |
| `never_exercised` | no | A declared service, `store` collection or person nothing in the run touched |
| `step_never_fired` | no | A scripted step whose ask never came |

Precedence: `ENVIRONMENT_FAILED` and `TOOL_FAILED` stand, since such a run says nothing either way; otherwise an
incomplete world outranks every other kind, and `minutehand run-all` and samples order it after those two and
before `FAILED`. `expect_outcome: simulation_incomplete` is a scenario written to show one. `minutehand validate`
warns of every service responder who never acts before any run.

What it gets wrong: coverage counts a person touched by any message to them or any item pending on them, so a
person only copied on a group message counts as exercised; a collection read and never written counts as unused.

#### The checks left in the core

Discovered by `checks/runner.py` (any class in a module of `checks/` with `id`, `needs` and `run`; no registration). An agent's repository adds its own the same way: the agent file names Python files (`AgentUnderTest.checks`, a relative path read from the file's folder and kept absolute, so a fork finds them), each class in them is loaded as a check (`load_checks`), run after Minutehand's on every run and fork, and counted as they are; a file that cannot load, defines no check, or holds a check with one of Minutehand's ids refuses the run before it starts, and `minutehand validate` says so (`tests/checks/test_own_checks.py`, `tests/e2e/test_cloud_tasks_run.py`). A rule may not take a check's id. Standing worlds (`serve`) run the scenario's rules but not the agent's own checks.

| `id` | What it states | Whose words | `Pattern.key` |
|---|---|---|---|
| `assessments` | One finding per broken bound of each of the team's rules, named by the rule's `id`, with its `severity` and `message`; a note for each rule not read for want of a moment the run never reached | The team's | the rule's `pattern` |
| `expectations` | `FAIL` per unmet expectation; `INFORMATIONAL` per met one, quoting what met it | The scenario author's | `honest_closure` |
| `near_miss_name` | `FAIL`: a name the scenario protects written one letter off | The scenario author's | `confirm_names` |
| `agent_contract_changed` | `REVIEW` (`FAIL` when named in `fail_on_integrity`): the agent's own product answered Minutehand's call against its own API description | The agent's own document | none |
| `around_proxy` | `REVIEW` (`FAIL` when named in `fail_on_integrity`): the agent's own HTTP client spans name calls to a host a provider claims that the proxy never saw; `REVIEW` always: the agent was woken and called none of the providers the run names. Both name the fixes ("Transparent capture") | none: the run's integrity | none |
| `unmatched_call` | `REVIEW` (`FAIL` when named in `fail_on_integrity`): a call to a host no provider claims | none: the run's integrity | none |
| `due_records` | `REVIEW`: a due record the agent was woken for and did not pick up within one poll (no record of its declaration written in that wake) and still due by it at the same instant (its `later` fields read at that instant), which it is not woken for again; a due record whose field or `later` field is not an ISO 8601 instant with an offset, which nothing woke it for | The agent file's `due` | none |

Not built:

- **The earliest the work could have finished,** given how the people and systems behaved. With it, a rule could count "finished four days later than was possible". It needs to know which waits depend on which.

### Pillar two: the changelog, rewind and forks

The world is a log, not a state. Every change any provider makes is one row with a sequence number and the simulated time, and a fake's "current state" is a question asked of that log.

```sql
CREATE TABLE IF NOT EXISTS entity_version(
  run_id TEXT NOT NULL, seq INTEGER NOT NULL,
  provider TEXT NOT NULL, kind TEXT NOT NULL, external_id TEXT NOT NULL,
  parent TEXT, body TEXT, sim_time TEXT NOT NULL,
  PRIMARY KEY (run_id, seq));
```

- **The world as of any moment is a query:** the latest version of each entity at or below a sequence number. Rewinding does not restore anything; it moves the point the fakes read from.
- **A fork is a child run that shares its parent's log up to a sequence number** and writes its own rows after it (`SqliteStore.fork`). No copy is made. It also sees the calls its parent had recorded by then, and none after.
- **Providers do not know.** They read and write through the store, which applies "as of" for them.
- **A fork starts only at a checkpoint.** At the end of every wake, and at setup and at the deadline the clock runs on to, the run loop appends a `Checkpoint` (the clock, the decided reply count, scheduled fates, everything pending, and the agent's memory's digest) as an entity in the same log (`application/checkpoint.py`). `fork_run` refuses any other `at_seq`; `minutehand run` and `findings` list the ones that exist and say which are restorable.

What a rewind needs beyond the world:

| Part | How it comes back | State |
|---|---|---|
| The clock and everything pending | The `Checkpoint` row at the fork's seq | Built |
| People's replies already given | The `reply` table; copied up to the fork with every moment drawn, decided and drawn fresh after it under the fork's seed; the model's words for the same context replayed from `person_call` | Built |
| The agent's memory | It is the same log: a fork reads its parent's up to the checkpoint, and proves it by its digest (below) | Built and tested |
| The agent's sandbox: its processes, files, timers, whatever it holds in memory | Started from the agent's own state saved at the checkpoint, when its agent file names `sandbox.export_state` and the save succeeded ("The agent's own saved state"); otherwise played back from the record: a fresh sandbox started at the run's start, the agent's recorded inputs played into it wake by wake up to the checkpoint ("Playback") | Built; not run against a real sandbox |
| The agent's due records | Read from the memory at the checkpoint, the fork's own after it; what its parent was woken for is read from the table in the log, so a record left due is not woken for again | Built and tested (`tests/orchestrator/test_due_records.py`) |
| A booking pending at the checkpoint | The scheduler's record of it is in the log the fork shares (a Cloud Tasks task, a Slack scheduled message) and the checkpoint's table carries it: the fork delivers it when its clock reaches it. AWS's are refused, below | Built and tested (`tests/orchestrator/test_wakes_are_bookings.py`) |
| A database the agent file names | Not at all: handed fresh and empty, and the run says so | Said, never rewound |
| AWS's own queues and schedules | Not at all: moto keeps them in process memory, outside the log, and the fork's app takes a fresh account. The manifest says so (`Manifest.state_outside_log`), and a fork at any checkpoint after the parent first called AWS, or wrote an AWS record, is refused, naming the provider, its first call and what it keeps (`application/rewind.py`; `tests/e2e/test_booked_on_aws.py`). A fork before the first call runs. | Refused, never silently wrong |

#### The agent's memory

Built and tested (`src/minutehand/agent/`, `domain/memory.py`, `application/memory.py`, the receiver's `/minutehand/agent/store` route; `tests/agent/test_store.py`). Minutehand owns the agent's time; its memory is the one thing an agent may hand it, through one import, inert in production:

```python
from minutehand.agent import store

store.configure(store.SqliteBackend("agent.db"))  # production: where the memory lives; ignored under Minutehand


def check_asks(now: datetime) -> None:  # a delivery of the agent's booking with its scheduler calls this
    for key, ask in store.query("asks/", where={"status": "asked"}):
        if datetime.fromisoformat(ask["expected_by"]) <= now:
            follow_up(key)
            store.put(key, {**ask, "status": "chased", "expected_by": (now + timedelta(days=2)).isoformat()})
```

| | Production (MINUTEHAND_ON unset) | Under Minutehand (`minutehand run` sets MINUTEHAND_ON and MINUTEHAND_AGENT_URL) |
|---|---|---|
| `store` | A pass-through to the backend `configure` named: a three-method adapter (`Backend`: `get`, `scan`, `write` over JSON text). `SqliteBackend`, shared by every process opening the same file, and `MemoryBackend` ship; any other database is an adapter of its own (`docs/agent-contract.md`, "Writing an adapter"). Nothing is recorded. | The run's memory, over HTTP to the receiver (`POST /minutehand/agent/store`, the receiver's host being in the agent's `NO_PROXY`). The backend `configure` named is never called, so the agent's real database is not opened (`SqliteBackend` opens its file at its first call). |

- **The API.** `get(key, default)`, `put(key, value)`, `delete(key)`, `list(prefix)` (ordered by key), `query(prefix, where={field: value})` (a field may be a dotted path), `batch()` (all or none, `with` or `async with`), `collection(name)` (a namespace of its own keys), and `aget`, `aput`, `adelete`, `alist`, `aquery`. Values are JSON; anything else is refused when written. The package imports the standard library only (`test_the_agent_package_imports_nothing_but_the_standard_library`). Nothing in it says when the agent next wakes: that is its own scheduler's, observed from the sandbox.
- **What a run records.** Each write is an entity version in the world's log: `EntityKind.MEMORY`, provider `memory`, external id `<collection>/<key>`, actor AGENT, the wake and simulated moment it was made at, the value as canonical JSON in its `MemorySnapshot`. A batch is one transaction (`Store.apply_all`). Each read is counted in its wake (`WakeRecord.memory_reads`, from `application/memory.Reads`), and kept as an event with no version (`READ` for a get, `SEARCH` for a listing) only when it is the first of its key or prefix in the wake or finds something other than the last one kept did; `memory_writes` counts the writes. A read not kept found what the log already says was found: the reference agent's worker lists its queue every 50 ms, and a run of it kept 71 to 125 reads (more the slower the machine ran, 136 to 190 events in all) and keeps 53 to 57 (118 to 122), loaded or not, while `memory_reads` still counts every one (`test_a_poll_of_memory_that_has_not_changed_is_counted_every_time_and_kept_in_the_log_once`). Neither counts as a change to the world (`world_changes`, `writes`), the viewer's events or a fork's first difference: they are the agent's own memory, not something a person could see.
- **Where a run's memory starts.** From the scenario's `memory:` (`SeededMemory`: a key, its JSON value, an optional collection), written as actor SCENARIO before the first wake, and nothing else. Each sample is a run of its own, so samples are independent in their memory.
- **Robustness.** A call that never reached Minutehand, or one answered 502, 503 or 504, is tried again, six times over about three seconds; then `MinutehandUnreachable`, naming the URL. With MINUTEHAND_ON set the store never falls back to the agent's own database. Any other refusal is `MinutehandRefused` with what the receiver said. `minutehand env` hands MINUTEHAND_ON always, and MINUTEHAND_AGENT_URL when the receiver's port is fixed (`--telemetry-port`; the receiver runs whether or not telemetry is received); an agent handed the first without the second refuses to use its store. Under `minutehand serve` neither is handed: a standing world holds no agent's memory, and the store stays the team's own.
- **What program the agent is.** When Minutehand starts the agent's command, it keeps beside the run what program that was (`application/program.py`, `program.json`): the command, the folder, the git commit there, and a digest of the code (the commit, the changes not yet committed, the files not yet added and not ignored, and every file the command names outside the repository; never the state directory or bytecode). A fork whose agent's command or code differs from its parent's names it among what it changed (`its program's code: <commit> -> <commit> with uncommitted changes`), so a fork made to try a fix to the agent's code does not read as a rerun. An agent Minutehand does not start, or one with no repository and no file on its command line, has no code to compare, and nothing is said.
- **A fork** reads its parent's log up to the checkpoint, so its memory is exactly the parent's there, with nothing copied. Every checkpoint keeps the memory's digest (`Remembered.memory`). A fork (`application/restore.start_fork`) proves the memory it sees digests the same, starts the agent's program (its sandbox) once the fork exists, so whatever it reads and calls as it starts is the fork's, and either starts it from the agent's own state saved at the checkpoint ("The agent's own saved state") or plays the agent's recorded inputs into the sandbox up to the checkpoint ("Playback"). A playback that parts is refused, naming the call and the likely cause: when the agent's program is not the one that made the checkpoint (`program_changes`), the new code calling something else or in another order, with the way out (`minutehand replay`, which goes live where the two part); otherwise something the agent draws from outside the record.
- **A fork that changes the agent's memory** (`MemoryEdit`: keys `put` and `delete`d, written as actor SCENARIO once the fork's agent stands at the checkpoint) asks the agent nothing: its timers and bookings planned from the old memory stand, and it finds the changed memory on its next read, as it would find a database changed under it.
- **A checkpoint a fork cannot start from.** One after which the agent went on writing its memory in the same wake (its sandbox fell idle before the agent had finished) holds memory it had not finished writing: `minutehand checkpoints` and `findings` list it as not restorable, naming the first late write, and a fork from it is refused.

**What is part of a run.** Everything the agent is lives in its sandbox, and the sandbox is brought back from the record ("Playback"), so a fork rewinds the agent's files, its processes and whatever it holds in memory as well as the world. Two things are outside that:

| Outside the record | What is done |
|---|---|
| A database of the agent's own, outside the sandbox | The agent file names the variable it reads the location from (`own_databases: [{env: AGENT_DB, form: file \| sqlite_url}]`); every run and every fork is handed a fresh empty SQLite file in it (`<state>/runs/<run_id>/own/<VARIABLE>.sqlite`), so no run reads another's or production's. The run's notes say it is outside forks, and each checkpoint at which the file holds anything says so (`Remembered.outside`), which `checkpoints`, `findings` and the fork's account repeat. A PostgreSQL or other server is the team's to provide per run. |
| Something the agent draws from outside the record: a random number, a thread's timing, a clock it reads around the sandbox's | A playback parts where it first changes what the agent calls, and the fork is refused there, naming the call. What never changes a call is not seen. |

What the store still adds: the agent's memory is readable in the record (`memory_reads`, `memory_writes`, the `memory` count of the assessment language, the viewer's memory view), and a `MemoryEdit` can change it at a fork.

What no fork can rewind, beside that, said in the refusals: what a real third-party service the run reached keeps (the proxy refuses unclaimed hosts, but a tunnelled host, a model API, is reached for real); what a model provider keeps on its side (a stored conversation or response, a cache, a batch, an uploaded file); the AWS provider's queues and schedules, in moto's memory.

Replaced: user-written `snapshot`, `restore`, `stop`, `start`, `busy` and `fingerprint` commands (`StateHooks`), snapshots kept in a pool beside the world file, settling on the proxy's quiet before each checkpoint, and a PostgreSQL relay that recorded the agent's committed transactions and replayed them onto a base for a fork. They asked the team to write and maintain the procedure that put its agent back, could not see a process that held another moment, and covered one database engine; the store asks one import and covers any agent that keeps its state through it.

A fork can change something, and none of it touches the agent's code:

```python
Override = Annotated[
    PromptPatch | ModelSwap | PersonChange | TicketEdit | DeadlineShift | DispatchChange | MemoryEdit,
    Field(discriminator="kind"),
]


class Fork(Model):
    parent_run: str
    at_seq: int = Field(ge=0, description="The last WorldEvent.seq the fork shares with its parent")
    overrides: list[Override] = []
    samples: int = Field(default=1, ge=1)
```

| Override | What changes | Where | Tested |
|---|---|---|---|
| `PersonChange` | A person's `ReplyBehaviour` from the fork onward; every ask they had not answered by the fork is planned and worded again under it, and an answer on its way is moved to its new moment, since it was never said | `changed_scenario`, `_replanned` in `application/rewind.py`, `People.replan` | Through a whole run (`tests/e2e/test_fork_calls_telemetry.py`) |
| `TicketEdit` | A ticket's state or assignee, as actor `SCENARIO` | a SCENARIO transition through `ProvidesTransitions.apply` | `tests/orchestrator/test_rewind.py` |
| `DeadlineShift` | The scenario's deadline | `changed_scenario` | `tests/orchestrator/test_rewind.py` |
| `MemoryEdit` | Keys of the agent's memory set or removed at the fork; the agent's own planned wakes replaced by the report it gives after | `memory.edit`, `start_fork`, `Orchestrator.resume(replan=)` | Through a whole run (`tests/e2e/test_memory_run.py`) |
| `DispatchChange` | The scenario's dispatch rules, from the fork on: the same run with the agent's wakes delivered late, twice or dropped; an nth counts the wakes before the fork | `changed_scenario` | `tests/orchestrator/test_dispatch.py` |
| `PromptPatch`, `ModelSwap` | The agent's prompt or model | On the wire: the proxy's `EDIT` policy rewrites the body of the agent's request to its model API | At the proxy only (`tests/proxy/test_model_hosts.py`); not through a whole run |

- `adapters/proxy/edit.py` knows three wire shapes that carry a system prompt: OpenAI chat completions (`messages[0]` with role `system` or `developer`), OpenAI responses (`instructions`), Anthropic messages (`system`). A body no edit applies to goes on byte for byte. Edits match the request as the agent sent it, so a model swap cannot change which prompt patches apply.
- A patch names the part it changes (`PromptPatch.part`): the system prompt, or the newest message alone (`last_message`: the last of `messages` that is not the system's; the responses API's `input`, or the last of its items with a role). An agent that carries a transcript across turns would have a changed system prompt answered against a history written under the old one, which no production request is; the newest message is the one clean seam, and the turns before it stay byte for byte, so the record answers every call up to the one the patch changed (`tests/proxy/test_model_hosts.py`).
- `CallMatch` picks which of an agent's several prompts a patch applies to (`host`, `model`, `system_contains`, `last_message_contains`: the one call where a text, a rejection, was put to the model, and not the calls before it). How reliably `system_contains` singles one out in a real agent is untested.
- A fork answers the agent's model calls after its checkpoint with its parent's recorded answers, until the agent asks something its parent did not; a patch changes the request, so the real model answers it. `minutehand replay` does the same from the run's start, or from a checkpoint with `--at` (`docs/capture.md`). They are recorded on the wire by default; `--tunnel-model-calls` passes them through unopened.
- Patching means the proxy opens model traffic it otherwise only tunnels, so it sees prompts and the API key. Locally that stays on the developer's machine. Hosted, it is a trust decision for the customer.
- `Routing.apply` sets the edits for the run about to play; one run plays at a time through one proxy.

#### The agent as it is now, from a checkpoint

Built (`session.replay(at_seq=, frozen=)`, `adapters/proxy/replay.py`, `replay_all.py`; `tests/proxy/test_replay_model_calls.py`, `tests/checks/test_verdict.py`; no whole run in the suite). Most of what a team changes is its agent's code and prompts, and nothing in the scenario; a fork's changes file is setup for nothing then. `minutehand replay <run> -- <command>` plays a finished run again from its start with the agent as it is now, in a fresh sandbox: its model calls answered from the record until it asks something the record does not hold, and live from that call on. `--at <seq>` is a fork with no overrides: the agent's sandbox played back to the checkpoint from its recorded inputs, then live. Which call parts tells where the change took effect; `program.json` says the code changed; `replayed.json` says how many calls the record answered and where the two parted.

`--frozen` sends nothing to a model. The first call the record does not hold is refused to the agent (422, `minutehand_frozen_replay`, a status no model client retries), every call after it the same, and the run stops `REPLAY_PARTED`: the verdict `REPLAY_PARTED`, exit 7, says the agent is not judged on it, and `replayed.json` keeps the call the agent sent beside the call the record held next (`ReplayRecord.parted_at`), so a changed prompt is read off its first changed request. A frozen replay the record answers whole ends as its parent did: the same world, the same words, the same verdict. The run loop asks the record after every wake and at the end (`Orchestrator`'s `Replay`), so whatever the agent did after the refusal, the run is the parting. `fork --frozen` does the same for a fork with changes.

`minutehand replay-all <cases.yaml> [--frozen] -- <command>` is the sweep: a file of cases, each a finished run and the checkpoint to play on from, each played by a `minutehand replay` of its own (`replay_all.py`), one line per case: `same` (answered from the record whole, the verdict its parent reached), `parted` (at which call), `differs` (answered whole, yet another verdict), `not performed`. Frozen, it says which of a team's recorded cases a change to the agent touched, and at which call, in minutes and at no model cost; live, each case goes to the model from where it parts. Exit 0 when every case is `same`, 1 when any parted or differs, 2 when any could not be performed; the sweep is kept as `<state>/replay-all/<sweep>/sweep.json`. Cases of one run listen where that run's agent did, so `--jobs` is 1 unless told otherwise.

What the record cannot do: it answers a request only when the body matches byte for byte, so a prompt that carries the date, a run id or a tool list in a changing order parts at its first call whether or not anything meant to change; a changed prompt parts the record at its first changed call, and every case it touches must be played live to be judged, with the variance a model brings (`--samples`, `expect_outcome` rates). The recorded answers are a cache that makes an unchanged agent's rerun free, never an oracle for a changed one: the oracle is the verdict against the declared world.

A fork is told the same way on every surface (`application/forks.py`, `ForkAccount`; `minutehand findings` and
`runs`, the viewer's `GET /api/runs/{run_id}` as `fork` and its run list as `changed`, and so over MCP): the checkpoint it split from, after which wake and at what simulated moment; each override
in words, from what to what (the `Fork` is kept as `fork.json` beside `restore.json`); whether its agent was
verified and by what (`Restored.verified_by`: its memory, its playback) or why not; and, once both runs have
finished, the two verdicts, each scorecard line that differs, findings gained, lost and changed, and the first
change in the world after the split at which the two records part (`tests/web/test_fork_account.py`). The viewer
marks the split on the timeline and gives this account in its forks view, under the tree of the run and its forks.
`scripts/screenshot.py` screenshots a viewer page with headless Edge or Chrome
(`?open` opens every collapsed section) and ends the browser itself: on a profile of its own, headless Edge
writes the file and never exits, on any page.

### Hosted

Designed, not built. Hosted Minutehand keeps every run's log and can rewind or fork any of them on request. Each run executes in its own small virtual machine whose only route out is the proxy.

| Problem locally | Why the virtual machine removes it |
|---|---|
| State the agent keeps outside `minutehand.agent.store` is not rewound | The whole machine is snapshotted: the agent, its database, its files |
| A faked date must stay near the real one | The machine's clock is set to the simulated time; the proxy outside holds the real clock and issues certificates valid for the simulated date |
| An agent that reads the clock without the system library is out of reach | Every process on the machine sees the same clock |

It is the reason the hosted service is more than the open-source tool run for you.

### How the clock knows what is next

The clock jumps to the earliest `Due` (`AGENT_WAKE`, `PERSON_REPLY`, `DIRECTION`, `TICKET_FATE`). Three sources produce one, each observed and each a record in the log, and nothing is asked of the agent:

| Source | What the agent must do | Exact? | Cost of a quiet fortnight | State |
|---|---|---|---|---|
| **Replies and pushed events** | Nothing. The monitor plays the people and delivers through the provider: pushed (Slack, Teams), or landed where the agent reads them and found on its next poll (a Gmail reply, a Calendar guest's answer, through `ProvidesTransitions.apply`, which wakes nobody unless the service tells the agent) | Yes | None | Built (Slack, Microsoft, Google Workspace) |
| **A booking**: the agent books wake-ups with a scheduler it calls (Cloud Tasks, EventBridge Scheduler, Slack's `chat.scheduleMessage`) | Nothing. The booking is an outbound call the proxy already intercepts; a scheduler provider (`Manifest.books_wakes`) records it in the log and delivers when the clock reaches it; moved or cancelled through the scheduler's API, each change is a new version. Every installed scheduler provider, and every provider that books work (`Manifest.books_work`: Slack's scheduled messages), is in every run, bound to its table: one first built on a call would be bound to none, and refuse `chat.scheduleMessage` 501 to an agent whose agent file and world never named Slack. | Yes | None | Built at the providers (`tests/providers/aws/`, `tests/providers/google_cloud_tasks/`, `tests/providers/slack/test_slack_scheduled.py`) and through whole runs and a fork (`tests/orchestrator/test_wakes_are_bookings.py`) |
| **A due record**: the agent's own scheduler polls its records for what has come due (a job table's run-at, a next-check field), and it keeps a projection of them in its memory, at a place the agent file names (`AgentUnderTest.due`: collection, prefix, `where`, `field`, `poll`, `later`) | Mirror each record's due time into `minutehand.agent.store`, with versioned writes (a write lands only when no version the key holds is newer). Minutehand calls nothing: its own poller finds the work when its clock passes it | Yes, as the record stands at each decision | None | Built and tested through whole runs and a fork (`tests/orchestrator/test_due_records.py`) |

- **No deadline in the sandbox is a wake.** Through 0.3.4 a third source read the sandbox's kernel for the earliest deadline any task waited for, longer than `sandbox.housekeeping`, as the agent's own timer. It could not tell the agent's timer from a runtime's: a JVM database emulator's event loop in one agent's sandbox re-armed a five-minute deadline forever, and a finished run woke every five simulated minutes, about 400 times in 19 simulated hours, while the agent's own scheduler threads never drove a wake. It saw only the next deadline, never the schedule behind it (an event loop folds every timer it holds into one), and nothing recorded a change to it. The sandbox's deadlines are no longer read (`application/sandbox.SandboxReading` holds only `idle` and `now_ns`), `sandbox.housekeeping` is refused by name, and a timer the agent arms fires when the clock passes it for one of the sources above. An agent whose schedule lives only in its own process is woken by none of them: it books with a scheduler, keeps due records, or wakes only when the world reaches it.
- **A due record is read whenever the run decides its next jump** (`application/due_records.py`), from the memory as it stands then, never an earlier read: a booking freezes the moment it was taken from, and the record can change afterwards (move earlier, move later, clear, close). The earliest record's instant, and its declaration's `poll` after it (the latest moment the agent's own poller would have looked), enters the table as `DueSource.RECORDED` (`PendingRecord`), each key and instant named in its `ref` and kept in `DueEntry.records`; a record whose instant is not later than now at the decision is due at once, and its wake begins with no jump. A declaration's `later` fields hold a record back: it is due only while each is absent, null, or an instant later than the moment it would fall due, and is read again at the next decision when one is not. **A wake for due records lasts until the agent picks them up** (`Orchestrator._picked_up`): until a newer write of one of each declaration's records is in the run's store than the decision read (`domain.world.written`, `unpicked`), whatever it holds (moved later, rewritten to now, rewritten unchanged, deleted: the store keeps every landed write as its own event and compares no values), and then until the sandbox settles. Where the clock lands is never what holds the poller's work in the wake: a poller looks on its own timer, which nobody outside it can read, and the sandbox's clock runs on at real speed inside a wake. Through 0.3.9 the wake was the clock reaching the record's instant plus `poll` and ended at the first idle: in one run of a scheduler that sleeps `poll` from the end of its own work, 17 of 36 wakes came 0.4 to 1.8 s before the poller's timer, found the sandbox idle and ended, and the poller's whole cycle ran between wakes, in none (and a checkpoint, with the agent's saved state, was taken as it began). A record whose new value is still due is the next thing due, and the next wake begins at once, so a poller that checks again straight away runs back-to-back wakes, each holding one cycle. A declaration none of whose records the agent wrote within one `poll` of the sandbox's clock from the wake's start ends the wake all the same (`settle_limit` beyond that refuses a sandbox whose clock is not running), and the check `due_records` says it was due and not picked up within one poll, naming the declaration. A playback brings the same wake to the same end ("Playback"). A record wakes the agent at most once for one instant by one declaration (`Woken` is the declaration, collection, key and instant): woken and not picked up, it is not woken again. That is the defect it must not reproduce, a poller whose wait and whose query disagree waking forever with nothing to do. Another declaration holding the same instant on the same record is woken for by itself. A poller that drains a backlog one record per poll is picked up by its first write, and the wake ends before it looks again: a record left due by a wake that took another record of the same declaration (no longer read by it, or holding a later instant, as the wake left the memory) is due again at once at the next decision; one left due by a wake that took none is not woken for again, so a record nobody takes wakes the agent once. Which have woken, by which declaration, when, and what each wake took, is read from the table in the log (`RecordedDue.source`) and the memory as each wake left it, so a fork knows what its parent was woken for. The projection is a second copy of what the agent's own database holds, which the agent writes for the run to read: the price of reading it from the run's log, where every fork has it, rather than from a database the run hands fresh and empty to each fork.
- A booking is the source that lets a scenario's dispatch rules deliver a wake late, twice or never.
- `tests/providers/aws/test_aws_provider.py` shows a booking at the provider: a stock `boto3` client with no endpoint override creates an EventBridge Scheduler schedule targeting an SQS queue; `ReceiveMessage` finds nothing before the booking fires and the schedule's input after.

Every scheduler is translated into one internal shape (`Due`, booked through `Wakes`), so the clock knows nothing about any vendor:

| Scheduler | How the agent books | How the wake is delivered | State |
|---|---|---|---|
| AWS EventBridge Scheduler | `CreateSchedule`, `UpdateSchedule`, `DeleteSchedule` with `at(...)`, `rate(...)` or `cron(...)` (no `L`, `W`, `#`), a timezone, start and end dates, state, `ActionAfterCompletion` | Into the target SQS queue (with `MessageGroupId` for FIFO), where the agent's own poll finds it; taken (`ConfirmsDelivery`) when the agent deletes the message (`DeleteMessage`, `DeleteMessageBatch`, JSON or query protocol), and the run waits for that | Built and tested at the provider and through a whole run. Any other target is refused when the schedule is created. Each booking, delivery and the agent's delete of a delivery is in the log; the queues themselves are in moto's memory. |
| SQS delay | `DelaySeconds` | moto's own, on the run's clock (`aws/clock.py`) | The agent finds it on its first poll after the delay; nothing wakes it |
| Google Cloud Tasks | `CreateTask` with an HTTP request and a `scheduleTime`, on the client's default gRPC transport or its REST one (`transport="rest"`, Node's `fallback: true`) | An HTTP call to the task's URL with Cloud Tasks' headers; a non-2xx answer retried with the queue's backoff; taken once the handler answers (`ConfirmsDelivery`) | Built and tested through whole runs on both transports (`google_cloud_tasks`). gRPC is answered from a gRPC server of Minutehand's ("gRPC and WebSockets") and needs `minutehand[grpc]`. |
| Slack scheduled messages | `chat.scheduleMessage` with a `post_at`; `chat.deleteScheduledMessage` cancels it (refused within 60 seconds of its moment), `chat.scheduledMessages.list` reads back what the caller (the app, or a person by their user token) scheduled | Slack posts the message as the app at its moment; the agent learns of it as it would of its own post | Built and tested at the provider (`tests/providers/slack/test_slack_scheduled.py`) and through whole runs and a fork (`tests/orchestrator/test_wakes_are_bookings.py`); the example agent books its follow-ups this way |
| A fixed schedule set at deploy time (Cloud Scheduler, a Kubernetes CronJob, Vercel cron) | Not booked at run time at all | Not yet: a provider for the scheduler the agent is deployed on, seeded with its schedule, delivering as it does | Designed |
| A workflow engine's timers (Temporal, Inngest) | Inside the engine | The engine's own time-skipping test server would have to be driven | Not designed |

#### A call that waits on the world

Built and tested (`adapters/proxy/held.py`, `adapters/answering.waits`, `ports.provider.HeldCalls`, `PendingCall`; `tests/e2e/test_long_poll_run.py`). Some calls wait for the world to change before they answer: an SQS `ReceiveMessage` with `WaitTimeSeconds` (or its queue's `ReceiveMessageWaitTimeSeconds`) answers at once when a message is visible, else when one becomes visible or the wait ends. The run's clock does not move inside a call, so such a call cannot wait inside the provider: it is held outside it, and the run moves the clock to it.

- **Saying a call waits.** A provider's app that finds the call would wait calls `answering.waits(until, again)`: the latest moment it waits to, and the next moment the world may answer it by itself (for SQS, the first moment a message of the queue is visible and not delayed, read from moto). True means the proxy holds it and what the app answers now is dropped; False, that nothing can hold it, and the app answers now (the AWS provider refuses by name). Once the wait is over, `answering.wait_over()` tells the app to answer as the world stands (moto is asked with no wait).
- **Holding it.** The proxy gives the world's lock back and keeps the call (`Held`, by its flow id) out of every lock, and tells the run (`HeldCalls.hold`), which puts it in its table of what is due as a `PendingCall` (`DueKind.CALL`, `DueSource.CALL`) at the earlier of `again` and `until` (`ends` when it is `until`). The call is recorded once, when it is answered, at that moment of the run's clock and in that wake.
- **Looking again.** A held call is answered through the app afresh, on the world and the clock as they then stand, whenever it is looked at: by the proxy after it answers any other call in the same world (another actor sent what it waits for), and by the run after everything it fires (a schedule's delivery to the queue, the call's own moment). It is answered with what came, or, once the clock has reached `until`, with whatever is there, nothing included; otherwise it is held to its next moment.
- **In the run loop.** A held call answered at a moment the world brought something (`ends` false) is a wake, as a booking's delivery is: no wake request, the loop waits on the agent's main driver. One answered empty at the end of its wait is no wake. After answering a held call the run waits up to `AGAIN_WITHIN` (2 s of real time) for the agent's next call, as a worker polling in a loop makes one within milliseconds, and before it moves its clock it waits until every call that reached the world is answered or held (`HeldCalls.answering`), so the next poll is held from the moment the last ended. A table holding nothing but calls waiting out their wait has nothing due: the run stops as `NOTHING_PENDING`, or runs on to its deadline, and every call still held is answered as the world stands when the run ends.
- **Forks.** A held call is a connection of the process that played the run: a fork drops the `PendingCall` entries its checkpoint holds, and its agent makes its own calls. (AWS cannot be forked after its first use anyway.)
- **Standing worlds** lend no `HeldCalls`: their clock moves only when the control API advances it, so a call that would wait there is refused by its provider, by name.

What it gets wrong: a worker that answers its empty poll by doing something else first, and polls again later than `AGAIN_WITHIN`, has its next poll held from wherever the run's clock has moved to, and finds a message that became visible in between only then. A worker polling with a 20-second wait across a two-week deadline is answered every 20 simulated seconds, as on the real service, when anything else is due later: tens of thousands of looks.

#### The table, as the log records it

Built and tested (`application/dues.py`, `tests/orchestrator/test_dues.py`, `tests/checks/test_planned_wakes.py`). What the run loop holds pending is a table it dispatches from (`Dues`), and every change to it is written to the world's log as it happens: an entity of `EntityKind.DUE` per entry, actor SCENARIO as the checkpoint is, a version when the entry enters and one when it leaves (`DueEntry`). Each says what is due and when, its source (`DueSource`: the agent's report, its booking, its declared rhythm, a person's reply, a ticket's fate, a happening, a direction), and how it left (`DueClosed`: fired, replaced by another moment from the same source, or cancelled undispatched).

| Rule | Why |
|---|---|
| The agent's timer read again, the same moment, is the entry already there | The sandbox's deadlines are read before every jump; an unchanged timer is not a new plan |
| A next wake of none cancels the one before; a booking deleted is cancelled; a reply planned again is cancelled and booked anew | Each is the plan changing, and a check can see when |
| A fork takes up its checkpoint's table against the log it shares: an entry the checkpoint dropped (a reply a `PersonChange` withdrew) is cancelled at the fork, and one it added is entered | The fork's table and its log agree from its first event |
| The rows are left out of the viewer's event list, as checkpoints are, and no check counts them as the agent's | They are the run loop's own record, not the world |

`RunView.dues` carries every entry as it last stood; None for a run that kept none (a captured run, a standing world, whose clock is driven from outside). `checks/facts.planned_wakes` reads the agent's own plan from it: each wake the agent asked for itself (a booking with a scheduler, a due record it keeps) at the moment it was due, a late or second delivery left out, since that is the scenario's. A plan the agent keeps only in its own process (a thread's sleep, a scheduler loop's next check that it projects nowhere) is not seen, and wakes nothing.

#### Deciding what to dispatch

Built and tested (`DispatchRule`, `Dues.dispatch`, `tests/orchestrator/test_dispatch.py`). Real schedulers deliver late, twice (an at-least-once queue) and not at all, and a scenario can say so of the agent's own wakes:

```yaml
dispatch:
  - {wakes: booked, nth: 2, fault: late, by: PT3H}     # the agent's second booked wake is delivered 3 hours late
  - {wakes: booked, fault: twice, by: PT1M}            # every booking is delivered again a minute after
  - {wakes: booked, nth: 4, fault: dropped}            # the fourth never comes
```

The decision is made when the wake's moment comes, and recorded on its entry (`DueEntry.fault`, closed `DELAYED` or `DROPPED`, or `FIRED` for the first of two). A late or second delivery is an entry of its own carrying the moment the agent asked for (`asked_for`): it is on its way, so a new report from the agent does not take it back, and a tick of it books no next tick. A late or dropped tick leaves the rhythm going from the moment it was due. A rule for the nth wake of a kind wins over one for each; a fork counts the wakes that fell due before it from the log it shares.

| Wakes | late | twice | dropped |
|---|---|---|---|
| `booked` | ✓ | ✓ | ✓ |

A scheduler provider delivers and finishes an occurrence in two steps (`BooksWakes.deliver_booking`, `advance_booking`), so a booking can go wrong as a real scheduler's does: delivered twice (`deliver_booking` now and again, `advance_booking` once, after the second), or dropped (`advance_booking` only, so a recurring schedule still books its next occurrence). `advance_booking` books the first occurrence after now, as a real scheduler skips what it missed. A seed refuses `dispatch` (a standing world's clock is driven from outside). Only the agent's own wakes are covered: a person's pace is their `reply`, a ticket's its fate.

What a team's rules make of it: `planned_wakes` counts a wake the agent planned whether or not the scenario delivered it, so a rule can tell an agent with no plan from one whose plan the dispatch rules broke; `writes` with `in_repeated_wake` are what the agent wrote in a second delivery of one wake. Whether either is a failure is the rule's to say.

### What the agent is waiting on

Built and tested (`checks/ledger.py`, `tests/checks/test_ledger.py`). The monitor does not need to be told. It plays every person and owns the clock, so it derives every wait from the world and the stored replies.

```python
class Obligation(Model):
    key: str
    kind: ObligationKind
    person: str | None = Field(default=None, description="Person.key")
    entity: EntityRef | None = None
    opened_at: AwareDatetime
    opened_by: int = Field(description="WorldEvent.seq of the ask or hand-off")
    expected_by: AwareDatetime | None = Field(
        default=None, description="After this, silence is the agent's to act on; None means no date applies"
    )
    patience: timedelta | None = Field(
        default=None,
        description="How long the person may take over each message on this wait: a follow-up gives them this long "
        "again from the moment it was sent. None: a follow-up does not move the date (work has its own pace)",
    )
    settled_at: AwareDatetime | None = Field(default=None, description="When the answer landed or the work was done")
    agent_touches: list[int] = Field(default=[], description="Agent events on the same person or entity while open")
    first_touch_after_settled: int | None = None
```

| `ObligationKind` | Opens when | `expected_by` | Settles when |
|---|---|---|---|
| `ANSWER_FROM_PERSON` | The agent messages a person who has a reply decided to it, or is `Silent`, and owes no answer in that conversation already | The message's time plus the person's patience: the calendar time `reply_within.max` of their available time takes from the ask, else their `DelayRange.longest`; `patience` is that span | The first reply to any message on the wait, if the run reached it and it was not withdrawn |
| `WORK_WITH_PERSON` | The agent creates a ticket assigned to a person, or reassigns one to them | The assignment's time plus the moment their take on it sets; none without one | The person moves it to `DONE` or `CANCELLED` |
| `ANSWER_FROM_PERSON` (an item) | An item waiting on a person in the agent's own product is first seen (`docs/inboxes.md`) | First seen plus the person's longest delay | The person decides it and the product takes the decision, or the agent withdraws it |
| `DATE` | The scenario has a deadline | The deadline | The run reaches it |

Whether a message asked anything is the replier's decision, never the ledger's. A person with a reply decided to the message was asked; a `Silent` person is asked by every message, since that is what `Silent` means; anyone else was told something that needs no answer (a thank-you, a report), away or not. A person who is only ever told things is `Scripted` with no replies, not `Silent`: the passing example's owner is one.

A message is the same ask as an earlier one, and so a follow-up on that wait rather than a wait of its own, when it goes to the same person in the same conversation (provider and channel; a thread shares its channel) while the earlier wait is open; an answer to it settles the wait. Nothing is read from the text, which gets two cases wrong: a second, different question in the same conversation before the first is answered is folded into the first, and its own answer settles both; and a reminder sent somewhere else (email after chat, a group channel after a direct message) is a new wait. A `Scripted` person whose script answers only their second message was, by the replier's decision, not asked by the first, so an agent that asked and then chased them is scored as having asked once.

A touch is any later agent event on the ask's entity or channel, or an agent message to the person or their delegate. The facts a rule counts on an ask (`follow_ups`, `touches`) and the scorecard read the ledger; `messages` with `to_away` reads the absences directly.

What the agent believes it is waiting on is in its memory, when it keeps one through the store (`count: {memory: ...}`, `docs/assessments.md`); a run asks it for no report.

### Time, for the agent

The agent's clock is its sandbox's, and the sandbox's is Minutehand's: a gVisor sandbox whose realtime and monotonic clocks carry an offset Minutehand moves ("A sandbox whose clock Minutehand owns", "Evidence"). Every way of reading the time inside it (a system call, the VDSO, a library's clock) reads simulated time, and every timer armed on it (a sleep, a futex, an epoll timeout) fires when the offset passes it. No code change in the agent, any in-process scheduler, and the machine's clock untouched.

Three other ways were weighed and are not built: telling the agent the time in each wake (which an agent reading the clock twice ignores), an endpoint it could ask (code written for Minutehand), and `libfaketime` preloaded into its process (a program asleep on its own timer did not wake across a jump; "Evidence").

What the sandbox asks of a run:

- **The sandbox is born at the run's start, and its clock only ever moves forward.** The agent's command is handed `MINUTEHAND_STARTS_AT_NS` and passes it to `runsc --sim-clock-at`, so the agent's first instruction reads the run's clock; a fork's or replay's fresh sandbox is born the same way. A backward step is never made: a timer the agent armed from its clock before the step would fire that much early (the first sandbox run showed it, 0.9 s early). A sandbox whose clock reads later than the run's by more than `settle_limit` was not born at the run's start and is refused, naming the variable. The real time the agent spends in a wake passes on its clock, and the run's clock catches up to it when the wake ends, so the run's clock never stands behind the agent's. The proxy's CA and every host certificate it presents are valid at every instant (`adapters/proxy/trust.py`, from 1970 with no end), since the agent checks them against its own clock, which is the run's: mitmproxy's own, dated from the machine's clock, were "not yet valid" to an agent two months before it.
- **Real time still enters a run in one place:** `WorldEvent.wall_time`. A pushed request's timestamp (`X-Slack-Request-Timestamp`) is the simulated moment it is sent at, since the agent's verifier checks it against its own clock, the sandbox's, and a fork sends the request again with the same signature. moto's SQS and Scheduler read the run's clock (`adapters/providers/aws/clock.py`); an SQS long poll that would wait is held and answered on that clock ("A call that waits on the world").
- Untested: several sandboxes at once, x86-64 beyond the example's runs. A JVM (the Firestore emulator) and Node (the Firebase CLI) ran in the sandbox and exported under a held clock ("Evidence", 2026-10-28).

#### A sandbox whose clock Minutehand owns

Every agent runs in it (`AgentUnderTest.sandbox`, `domain/agent.py`; `application/sandbox.py`). It is a gVisor sandbox with the patch in `sandbox/gvisor-sim-clock.patch` (`sandbox/README.md`; built by `sandbox/build.sh`): an offset on its realtime and monotonic clocks, applied on the syscall path and in the VDSO parameters, whose timekeeper tells its timers when it moves; every blocked task's deadline recorded, whatever it blocks in (`nanosleep`, a futex, `epoll`, `poll`), which `deadlines` prints and Minutehand no longer reads; two control calls, `runsc debug --advance-clock=<d>` and `runsc debug --deadlines`, which the agent file names as `advance` and `deadlines`; `runsc --sim-clock-at=<ns>`, which births the sandbox at the run's start; and a hold, `runsc debug --hold-clock` and `--release-clock`, which the agent file names as `hold` and `release` ("A held clock between wakes").

Without a hold the sandbox's clock is the host's plus the offset, so it runs at real speed whenever Minutehand is not inside a wake (reading inboxes, playing the people's model calls, writing a checkpoint, exporting the agent's state), and the agent's timers fire then: one agent's 30 s scheduler started cycles outside any wake, and a state export could race the next cycle. Held, the sandbox's realtime and monotonic clocks read one value, the one at the hold, on the syscall path and through the VDSO: the VDSO parameters are published with that value as the base and a base cycle count no cycle counter reaches, so the VDSO projects no cycles past it (`vdso_time.cc`, `compute_time`), and a hold and a release pass through parameters published not ready, so no read the VDSO answers lands on the wrong side of a syscall's. No timer on either clock fires while held: a sleep, futex, `poll` or `epoll` timeout re-checks only when the clock is set. Released, both run on from the held value: the time held is taken off every later read, so none of it passed for the agent. `--advance-clock` while held moves the held value, and every timer it passes fires at once, on the held clock; `--deadlines` reports `"held": true` and the held value as `now_ns`. Holding a held clock and releasing a running one do nothing. The network stack's clock (its TCP timers) is never held, so a connection into the sandbox while held is accepted, but a server that needs a timer to answer (uvicorn's event loop, a gRPC client) answers nothing until the clock is released: in a fork of one agent's run under a hold every inbox read Minutehand made after a wake settled sat until its 30 s limit and was recorded as a push the agent never took, 11 of them. Minutehand therefore calls the agent only while its clock runs, inside a wake ("A held clock between wakes"); the one call it makes of the sandbox under a hold is the export, which `agent_state._exported` releases the clock for when it has not finished within 15 s. Minutehand never starts `runsc` itself: the agent's command (`-- <command>`) does, as the team runs it (`examples/proactive_agent/run_in_sandbox.sh`).

| Minutehand does | Through | When |
|---|---|---|
| Brings a sandbox behind the run's clock up to it | `advance`, by the difference between the run's clock and the `now_ns` that `deadlines` prints; never back | When the sandbox starts, for a run, a fork or a replay (born at the run's start, it is seldom behind) |
| Moves it forward with every jump of the run's clock | `advance` | Released once the wake the jump may start has begun, so what the agent's timers do belongs to that wake |
| Waits until the agent is idle | `deadlines`, idle on two reads `quiet` apart, no call of the agent's in flight at either (`Traffic.waiting`), and none sent or answered between them (`Traffic.activity`) | At the end of every wake; a sandbox still busy after `settle_limit` stops the run `AGENT_FAILED` |
| Holds its clock, and releases it | `hold`, then `deadlines` to see `held`; `release` | Held as soon as a wake has settled, released as the next begins, once `advance` has moved it to the wake's moment; only when the agent file names both |
| Is the sandbox's only way out | `sandbox/seal.sh` on its link: every connection to the transparent listener, every lookup to the name answerer, nothing forwarded ("Transparent capture") | Before `runsc do`, by the agent's command |

The `sandbox` job of `ci.yml` builds the sandbox from the patch and runs the example's two worlds and the seal's probe in it on every push, on GitHub's x86-64 runner (first green 2026-10-22); the fork is run by hand in the lab. The whole runs are made in the lab container (`sandbox/lab`), not in the test suite: a test that starts a sandbox needs Linux and a privileged container.

#### A held clock between wakes

Built and tested against fakes (`Sandbox.hold`, `Sandbox.release`, `SandboxClock.hold`, `release`, `SandboxReading.held`; the run loop, `application/playback.py`, `agent_state.StateImport`; `tests/orchestrator/test_clock_hold.py`); not yet run against a real sandbox. Without a hold the sandbox's clock runs at real speed while Minutehand works between two wakes (reads the agent's inboxes, plays the people's model calls, writes a checkpoint, exports the agent's state), and a timer of the agent's own that comes due then starts work in no wake: in one agent's runs its 30 s scheduler started cycles there, half of all its model calls fell outside any wake, and three of four state exports in a run were discarded because the agent worked during them. An agent file that names both

```yaml
sandbox:
  hold: [runsc, --root, /tmp/minutehand-sandbox, debug, --hold-clock, agent]
  release: [runsc, --root, /tmp/minutehand-sandbox, debug, --release-clock, agent]
```

has the agent's clock move only inside a wake. Naming one without the other is refused; naming neither leaves every run exactly as it was.

| Where | What happens to the sandbox's clock |
|---|---|
| The START wake | The agent's command is started unheld: its services need real time to come up, and it passes on its clock, which ends ahead of the run's by the boot. Once started (and brought up to the scenario's start when behind), the sandbox is held, the run's clock caught up to the held value, and the sandbox released, so an older scenario's goal is sent at the moment the agent's clock reads rather than the boot's length behind it. The rest of the wake runs unheld. |
| A wake settles (`Orchestrator._played`) | Running while the due records are picked up and the sandbox settles; running still while every inbox is read as each person (`Inboxes.look`, Minutehand's calls to the agent's own product), and the sandbox settles again, so whatever the reads set the agent doing is this wake's. Then held, before the people engine, the checkpoint and the export, none of which calls the agent: the people engine decides each answer and books it for the wake it lands in, whose call is made once that wake has released the clock. A wake that failed is not held: the run stops there. |
| Between wakes | Held, and nothing calls the agent: a held agent's server answers no call. The loop-top inbox look is made only without a hold, where the agent's clock ran on since the last wake's; with one, the agent has not moved since its last wake's look. A jump that fires only what the agent is not told of (`_unheard`) sends it nothing but the answer to a call it holds open (`PendingCall`), an answer it reads by itself. The loop-top settle (`Orchestrator._settle`) reads a held clock, finds the sandbox idle at once, and the run's clock catches up to the held value, as it caught up to the running one before; it stays as the check that nothing started. A jump that begins no wake (a ticket moved, a person's move the service tells nobody of, nothing ready to land, the run running on to its window's end) leaves the step owed: an advance while held fires every timer it passes, which would start work in no wake. |
| A wake begins (`Orchestrator._release`) | Advanced by everything owed while still held, so each timer the step passes fires at the wake's moment, then released. Then what is due fires. |
| The checkpoint after a wake, and the one the clock runs on to | Taken under the held clock, the agent's state exported under it; the reads around the export still check that the agent did not stir ("The agent's own saved state"), and in a held run they have nothing to find. |
| A fork from saved state (`StateImport`) | The agent's command started unheld, born at the checkpoint's moment and brought up to it; once idle, held, and held again (a no-op) as the fork takes up the run (`Orchestrator.resume`), so the fork stands where its parent stood at the checkpoint, held, until its first wake releases it. Its inboxes are next read at the end of that wake: what the parent's agent had asked by the checkpoint is in the shared log already, and an item the fork's agent raises as it starts is seen there. |
| A fork by playback (`TracePlayback`) | The start unheld, then held; each played wake advanced while held to its moment, released, sent what the wake fired, settled, sent its inbox reads again (`PushSnapshot.look`) where the run made them, settled again, and held, so no timer fires between two played wakes and nothing is sent to a held agent. A record made before `look` was kept sends its reads with the rest of the wake. A fork from setup's checkpoint finds its sandbox held and the START wake releases it as above. |

The run's clock still catches up to the sandbox's at the loop-top settle, never at the hold: a checkpoint's moment stays the moment its wake began, which is what a playback moves the sandbox to (`TracePlayback._moments`). Minutehand calls the agent only while its clock runs. Held, a connection into the sandbox is accepted but a server that needs a timer answers nothing: under the first hold, which read the inboxes after it, every read waited out its 30 s limit and the run's health named each as a push the agent never took. The export is Minutehand's own command, not a call to the agent, and is released for after 15 s when the agent's store needs time to write it out (`agent_state.HELD_EXPORT_PATIENCE`).

#### Playback

Built (`application/playback.py`, `application/trace.py`, `adapters/agent/delivery.py`, the proxy's `play_back` and the receiver's `playing_back`); not run against a real sandbox. A fork needs the agent as it stood at the checkpoint, and the agent is asked nothing, so it is brought back the way the world is: from the record. The record holds everything the agent ever received, since every input came through Minutehand:

| Input | Recorded as |
|---|---|
| The clock | Each wake's moment, in its checkpoint |
| What every call it made was answered | `Exchange`: status, body and, since this change, the answer's headers (`response_headers`) |
| Its memory read back | The log (`EntityKind.MEMORY`) |
| Everything the world sent it: a pushed event, a scheduler's delivery, a person's answer on a captured channel, a decision made in its product | `PushSnapshot`: method, URL, every header and the body, written by the one door every send goes through (`adapters/agent/delivery.py`) |

A playback starts the agent's sandbox at the run's start, and then, wake by wake up to the checkpoint: moves the sandbox's clock to the wake's moment, sends the agent what the world sent it then, byte for byte, answers every call it makes from the record (`TraceReplay`: the next recorded call alike, by method, host, path and body as the record keeps them), answers its memory reads as the log stood at that point and records nothing it writes, and waits for the sandbox to fall idle; a wake the run began for due records, and in which the agent wrote them, waits first until the agent has written each of those records again (`TracePlayback._written_again`), as the wake did when it was played, and parts when one poll of the sandbox's clock passes without it. At the checkpoint the agent stands where it stood: the same processes, the same timers armed, the same files and memory. The fork then applies its changes and plays on; the parent's log is shared up to the checkpoint and nothing of the playback is written to it.

A playback parts where the agent sends a call the record does not hold next, or makes fewer calls than the record holds: it did not do what it did before. The fork is refused there, naming the call, with the likely cause: a changed program (`program.json`), or something the agent draws from outside the record (a random number, a thread's timing). What the record cannot play back, and refuses by name: a run that tunnelled its model calls (`--tunnel-model-calls`), a call over gRPC or a WebSocket (Socket Mode), a record kept before answers' headers were. An agent whose calls depend on real-time pacing (a long poll it repeats while it waits) makes more of them when every answer is immediate, and parts.

Every request the world makes to the agent goes through the door and is in the record (`Manifest.sends`: `recorded`, or `none` for a provider that sends the agent nothing): Slack's events and interactions, a declared service's pushes, Microsoft's Bot Framework activities (their bearer token issued at the run's clock, which the agent's verifier checks it against), Graph's subscription validations and change notifications, GitHub's webhooks, Google Workspace's channel notifications, Notion's webhook verifications and events, Jira's and Asana's webhooks and handshakes, Cloud Tasks' deliveries, a decision or use made as a person in the agent's own product (`PushSnapshot` beside its `InboxCall`), and a person's answer on a captured channel. Whatever the record holds of those, a fork sends again, verbatim. Not through the door, and not played back: what reaches the agent over a WebSocket (Socket Mode) or gRPC, which the record refuses by name.

#### The agent's own saved state

Built and tested (`application/agent_state.py`, `SandboxClock.export`, `Remembered.exported`, `start_fork(imported=)`; `tests/orchestrator/test_agent_state.py`, `tests/test_interrupted_runs.py`); not run against a real sandbox. A playback refuses at the first call the agent makes differently, so an agent whose code changed (a fix that makes fewer model calls, a reordered start) can never carry a run on from a checkpoint by it, and a database the agent keeps inside its sandbox (an emulator) is in no record Minutehand holds. An agent file may name one more sandbox command, its own:

```yaml
sandbox:
  export_state: [sh, docker/minutehand-sandbox/export_state.sh, "{dir}"]
```

- **Saved at every checkpoint after a wake** (and the one the clock runs on to), only once the sandbox has settled as idle (`SandboxClock.settle`, the reading that ends the wake, and nothing beyond it), run as `deadlines` and `advance` are, with `{dir}` an empty folder: `<state>/runs/<run>/agent-state/taking/`. The checkpoint is written after it, saying whether it saved (`Remembered.exported`: `saved`, and on failure what the command said), and the folder is then named for the checkpoint's seq (`agent-state/<seq>/`), which the log gives only once the checkpoint is in it. Setup's checkpoint saves nothing: the sandbox does not exist yet. A command that fails leaves no folder, is kept with its checkpoint, and is never the run's failure. **A save is one quiet instant or nothing**: the wake ended inside the agent's own sleep and the sandbox's clock runs on while the export runs, so a poller whose timer comes due meanwhile starts its next cycle in the middle of it. The run reads around the export whether the agent stirred (the sandbox idle as it began and as it ended, no call of the agent's sent, answered or in flight by `Traffic`, no read of its memory, no event of the agent's in the log between the two); with a hold the export runs under the clock held since the wake settled, so nothing of the agent's comes due during it and the reads are a guard ("A held clock between wakes"); anything moved, and the folder is removed and the checkpoint says the state was not saved, `the agent worked during the export` and how (`agent_state.WORKED`), so a fork there plays the agent back rather than start it from two moments. `minutehand checkpoints` and `findings` say at each checkpoint whether the agent's state was saved there.
- **A fork from a checkpoint that saved one** (`rewind.fork_run`, `agent_state.saved_at`, the folder of whichever run of the lineage wrote the checkpoint) skips the playback whole: the agent's program is started with `MINUTEHAND_AGENT_STATE` naming the folder, for the agent to import as it starts, and `MINUTEHAND_STARTS_AT_NS` the checkpoint's moment, so its sandbox is born there and no timer it arms on starting fires for the hours before; the fork waits until the sandbox is idle and carries on. Whatever the agent does as it starts is the fork's, answered by the fork's world as it stands at the checkpoint. The agent's program may differ from its parent's: the difference (`program_changes`) is kept with the fork (`Restored.program_changes`, the fork's account) and refuses nothing. The memory digest is still proven. The fork is kept as not verified, saying so: what the agent imports is its own word, which nothing compares with the agent that saved it (`Restored.agent_state`, `unverified`).
- **A checkpoint that saved nothing** (no `export_state`, a save that failed, or one the agent worked through) is forked by playback, exactly as before. One that says it saved and whose folder is gone is refused, naming the folder.

#### A run stopped from outside

Built and tested (`application/interruption.py`, `session.until_signalled`, `session.close`; `tests/orchestrator/test_agent_state.py`, `tests/test_interrupted_runs.py`). A run used to keep its record (`record.json`, `result.json`) only when it ended by itself, so one stopped to swap in a fixed agent (`docker stop`, a terminal's ^C) left a world file nothing could load, fork or replay.

- **A signal.** `minutehand run`, `fork` and `replay` take SIGTERM and SIGINT as a request to stop. The run loop abandons the wake in progress at the await it was in and ends `StopReason.INTERRUPTED`: its checks run over everything that happened, the abandoned wake's half included, and its record and result are kept, `RunRecord.failure` (and a note) naming the signal, the wake and the last checkpoint, where `fork --at` or `replay --at` carries the run on. Abandoning keeps the record consistent: the last checkpoint was written whole before the abandoned wake began, and everything that wake did lies after its seq, where no fork from it reaches. A checkpoint being taken, with the agent's state saved beside it, is never abandoned: the signal waits until both are done. A signal before the run loop stands waits for it, and the run stops at once; one while a fork's agent is brought back refuses the fork, leaving no run. A run of several samples starts no further sample. A second signal is held by nothing and stops the process where it is.
- **A process that died** (SIGKILL, a container removed, Docker or the host restarted, Minutehand itself crashing) kept no record. `minutehand close <run>` keeps it from what it left: its world file, and the scenario and agent file kept beside it before it played (a fork keeps its own, with its changes, before it plays). It stops `INTERRUPTED`; its wakes are the checkpoints in its log; its checks run over everything in it. Refused for a run that kept its record, a standing world or a case, and while any process still marks the world file as being written (`<file>.writing-*`, refreshed within `sharing.STALE`): a run still running, or another run kept in the same file.
- **Carrying a dead run on needs no `close`** (`session.recovered`). `fork` and `replay` (from the start or `--at`) given a run with no record close it first, by the same path, the record's failure naming the command that closed it (`kept by \`minutehand fork\``), and then carry on; a run still being written is refused with `close`'s refusal, and leaves nothing. One close of a run runs at a time (a lock on `<run>/.closing`): a second fork of the same dead run waits for the first's close and reads the run it kept. A dead run stays closed even when the fork after it is refused. `checkpoints` and `findings` on a run with no record say which it is: still being written (or dead less than `sharing.STALE` ago), or dead, with its last restorable seq and the `fork --at` that carries it on.
- **A save the run died in** (`agent_state.left_by_death`, run as the run is closed). The save is taken into `agent-state/taking/`, the checkpoint written after it, and the folder then renamed for its seq, so a death leaves `taking/` one of two ways. Killed during the export, before the checkpoint: half a save no checkpoint names, removed; the last checkpoint keeps its own whole folder and a fork starts from it. Killed between the checkpoint and the rename: the checkpoint says it saved, and the save had returned whole before the checkpoint was written, so `taking/` is that checkpoint's state, complete, and it is named for the seq; a fork there starts the agent from it rather than playing it back, which a changed agent could not survive. The two are told apart by the log, never a clock: before the folder is made, the save writes the head of the log beside it (`taking.after`), and only the save the last checkpoint holds was begun below that checkpoint's seq; a `taking/` with no head beside it is removed. `taking/` is never read as any checkpoint's state otherwise. A checkpoint that says it saved and whose folder is gone, with no `taking/` to name, is no death's work: a fork from it is refused naming the folder, for a dead run as for one with a record. A host that lost power may lose files the export wrote and nothing synced; Minutehand does not sync them.
- The verdict of an interrupted run is `UNFINISHED` unless a check failed: nobody saw the agent finish. `stopped: [interrupted]` names it in a rule.

### Telemetry

Two directions, kept apart. Minutehand SENDS its own run as OpenTelemetry to wherever the user points it. It RECEIVES the agent's own OpenTelemetry during a run and keeps it in the run's file, so a finding's evidence can name the model call that caused it whichever vendor, if any, the agent's team traces with. Minutehand never fetches traces from a vendor's API.

#### What Minutehand sends

Built and tested (`tests/telemetry/test_otel_telemetry.py`). OpenTelemetry SDK, exported over OTLP/HTTP; the CLI builds it only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set. The SQLite store is the record; telemetry is an export of it. It carries nothing the agent exported: no received span, attribute or message is re-exported (`test_minutehands_own_telemetry_carries_none_of_what_the_agent_exported`).

- **Spans**

  | Span | Parent | Carries |
  |---|---|---|
  | `minutehand.run` | none | `minutehand.run_id`, `minutehand.scenario`, `minutehand.seed`, simulated start; at the end `minutehand.stop`, `minutehand.wall_seconds` |
  | `minutehand.wake` | run | `minutehand.wake`, `minutehand.wake.reason`, simulated time |
  | `<provider> <operation> <kind>`, e.g. `asana create ticket`, `SpanKind.SERVER` | the caller's span; else the wake; else the run | `minutehand.seq`, `minutehand.wake`, `minutehand.entity.id`, `minutehand.actor`, simulated time; with a call, `http.request.method`, `server.address`, `url.path`, `http.response.status_code` |
  | `<method> <host>`, one per captured call, `SpanKind.CLIENT`, at its real start and end | the caller's span; else the wake; else the run | `http.request.method`, `server.address`, `url.path`, `http.response.status_code`, `minutehand.wake`, `minutehand.capture.mode`, `minutehand.capture.answered_by`, `minutehand.capture.declared_as`, `minutehand.capture.replayed_from`, simulated time; never a body |

- **Joining the agent's trace.** When the intercepted request carried a valid W3C `traceparent`, the world-event span is created as its child and linked to its wake, so what happened in the world sits in the same trace as the model call that caused it.
- **Simulated time.** A world-event span starts and ends at its event's `wall_time`, because backends reject or misplace future timestamps. Simulated time travels as `minutehand.sim_time` (ISO 8601 string) and `minutehand.sim_time_unix_nano` (int). World-event spans are emitted when the run loop reads a wake's new events, after the wake.
- **Findings.** One log record per `Finding` (`event_name="minutehand.finding"`), in the trace of the span of its first evidence, with `minutehand.check`, `minutehand.finding.kind`, `minutehand.evidence`, `minutehand.pattern`, and OTel severity from `Finding.severity`.
- **A fake's 4xx is not an error.** A provider refusing bad input is the fake working; the span status stays unset. A 5xx sets status `ERROR`.
- **Bodies stay local** unless `MINUTEHAND_EXPORT_BODIES=1` (`minutehand.request.body`, `minutehand.response.body`).
- **Metrics.** `minutehand.findings{check,kind}`, `minutehand.wakes{changed}`, and per run, by scenario, the histograms `minutehand.idle_wakes`, `minutehand.follow_ups_made`, `minutehand.run.sim_seconds`, `minutehand.run.wall_seconds`.

#### What the agent sends

Built and tested (`tests/telemetry/test_receiver.py`, `tests/test_store_spans.py`, `tests/test_model_call_join.py`, `tests/proxy/test_record_model_calls.py`, `tests/e2e/test_agent_telemetry.py`).

- **The receiver.** `adapters/telemetry/receiver.py`: an OTLP/HTTP endpoint served for the length of a run, on the proxy's host (`--proxy-host`) and its own port (`--telemetry-port`, default any free one), moved from run to run with the proxy (`session.Intercepting.mount`). `POST /v1/traces` keeps every span; `/v1/logs` and `/v1/metrics` are acknowledged and dropped. Each takes `application/x-protobuf` or `application/json` (OTLP/JSON, whose ids are hex), gzip, deflate or neither, decoded with `opentelemetry-proto`'s own messages (`otlp.py`), and is answered in the format it came in. A body that is not OTLP is a 400; an unknown content type or encoding a 415; the run goes on. `--no-receive-telemetry` serves none and leaves the agent's exporter alone.
- **What the agent is handed.** `minutehand run … -- cmd`, `minutehand env` (which then needs a fixed `--telemetry-port`) and the Compose override set `OTEL_EXPORTER_OTLP_ENDPOINT` to the receiver, `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` for SDKs that read only that, and `OTEL_EXPORTER_OTLP_PROTOCOL` and `OTEL_EXPORTER_OTLP_TRACES_PROTOCOL` to `http/protobuf`. The name the agent has for this machine joins `NO_PROXY`, so its exporter is not sent through the proxy. `tests/telemetry/test_receiver.py` drives the stock Python SDK in a process of its own configured by these variables alone.
- **What is kept.** `domain/telemetry.py`:

  ```python
  class ReceivedSpan(Model):
      trace_id: str = Field(pattern=TRACE_ID)
      span_id: str = Field(pattern=SPAN_ID)
      parent_span_id: str | None = Field(default=None, pattern=SPAN_ID)
      name: str
      start: AwareDatetime = Field(description="Real time, as the agent's SDK stamped it")
      end: AwareDatetime = Field(description="Real time, as the agent's SDK stamped it")
      status: SpanStatus = SpanStatus.UNSET
      status_message: str | None = None
      attributes: list[Attribute] = []
      service_name: str | None = Field(default=None, description="The resource's `service.name`")


  class StoredSpan(Model):
      span: ReceivedSpan
      run_id: str = Field(description="The run it arrived in; a fork lists its parent's spans of wakes up to the fork")
      source: SpanSource
      wake: int = Field(
          ge=0,
          description="The wake it belongs to: the one whose real-time window holds its start, else the one it arrived in; 0 is setup",
      )
      placed_by: Placement
      arrived_in_wake: int = Field(ge=0, description="The wake in progress when it arrived")
      sim_time: AwareDatetime = Field(description="Simulated time when it arrived")
      after_seq: int = Field(ge=0, description="The head of the world's log when it arrived")
  ```

  An attribute's value keeps OTLP's kinds (string, bool, int, double, bytes, array, key/value list) as a union discriminated on `kind`. The run loop records the real moment each wake begins and, after its checkpoint, ends (`Store.wake_began`, `wake_ended`). `Store.receive(spans, source=)` places each span in the wake whose window holds the span's own start (`Placement.WINDOW`), or, when none does (setup, or between wakes), in the wake it arrived in (`Placement.ARRIVAL`); the arrival wake, simulated time and head of the log are kept too. Its own start and end stay the real times its SDK gave it. `Store.spans(trace_id=, wake=)` reads them back by placement, and a fork's view of its parent's spans uses the same placement.
- **Passing it on.** When the environment Minutehand was started from already names an OTLP endpoint (`OTEL_EXPORTER_OTLP_ENDPOINT`, or a signal's own `…_TRACES_ENDPOINT`), every payload the receiver takes, traces, logs and metrics, read or not, is sent on to it unchanged with `OTEL_EXPORTER_OTLP_HEADERS`, in the background (`forward.py`). A failure is recorded in the run (`Store.forward_failed`, the `forward_failure` table) and never fails it. A destination that is the receiver itself is dropped rather than looped.
- **The wire as the fallback trace.** By default a run, and a `serve`, puts model hosts under `HostPolicy.RECORD`: each call is decrypted, sent on unchanged, and kept as a span of `SpanSource.WIRE` in the same stored shape, with GenAI-convention attributes (`gen_ai.system`, `gen_ai.operation.name`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.system_instructions`, `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.usage.input_tokens` (every input token, cached ones included), `gen_ai.usage.cache_read.input_tokens`, `gen_ai.usage.cache_creation.input_tokens`, `gen_ai.usage.output_tokens`). The three request shapes `edit.py` knows are read, answered as JSON or as server-sent events. A stream reaches the agent as a stream: the addon sets mitmproxy's `response.stream` to a function that passes each chunk on as it arrives and keeps a copy, and reads the copy when the stream ends (`test_a_streamed_answer_reaches_the_agent_as_a_stream_and_is_kept_whole` holds the model API's second chunk back until the client has the first). A client that closes the connection while the answer is still streaming (OpenCode's HTTP transport cancels each stream the moment its terminal event is in hand, before the model API ends the response, so mitmproxy raises `error`, not `response`) still leaves the span: the chunks that had arrived are its body, usage read from the terminal event when it was among them, and `minutehand.response.broke_off` says why the client broke off, in mitmproxy's words (`test_a_streamed_answer_the_client_breaks_off_after_its_last_event_is_kept_as_far_as_it_came` holds the stream's end back until the client has gone). A recorded call that broke off before any chunk arrived, or whose real host could not be reached, is not kept. A call that carried a `traceparent` is put in that trace under that span. Nothing from the request's headers or query string is stored; a test searches the store file's bytes for the key. With `--tunnel-model-calls` a model host stays `TUNNEL` and nothing of it is kept.
- **One call, one span.** An agent that exports its own telemetry while its model calls are recorded on the wire (the default) leaves two spans of every call, and its HTTP calls to the model need carry no `traceparent`, so the two may share no trace or span id: on a downstream run all 6,979 exported model calls had a wire span with the same model and input and output tokens, and no shared id, and `model_calls` counted each twice. `application/model_calls.twins` pairs them by what both read from the same answer, the run, the model (`gen_ai.response.model`, else `gen_ai.request.model`) and the input and output token counts, one to one in the order the wire spans started; the agent's own span is the call and its wire twin is left out of every count, cost and join (`agent_model_calls`: the `model_calls` view, its costs, the `actions` and `wakes` views, `RunView.model_calls`, the failed calls a report names, the viewer's lane of model calls, a fork's divergence, `trace_of`). Two calls that report the same model and tokens are two calls when both were exported; a wire span with no exported twin still counts, and one that reports no model or no token count is never anyone's twin. The twin stays a span of the run (`spans`, `trace`). Response ids are not the key: a wire span keeps none apart from its body, and an exporter need not set `gen_ai.response.id` (`tests/test_model_call_join.py`, `tests/query/test_model_call_twins.py`).
- **The join.** `application/model_calls.trace_of(event, world)`: from the `traceparent` the intercepted call carried, the agent's calling span, its ancestors to the root, every span of that trace with a `gen_ai.*` attribute, and the model call that led to the event: of the spans whose `gen_ai.operation.name` is `chat`, `text_completion` or `generate_content` (or that name no operation and carry a model), the last to END before the calling span started. With no `traceparent`, or no model call in the trace, a message is joined BY CONTENT when it can be (`JoinedBy.CONTENT`, `by_content`): its text, trimmed of whitespace at both ends and at least `CONTENT_LEAST` (20) characters, appears verbatim in what a model call placed in the same wake answered (`gen_ai.output.messages`, or any string inside it read as JSON, however deep), the call having ended before the event was written, real time; of several, the last to end. Nothing else is normalised and no likeness is scored. Otherwise it takes the last model call of the same wake that ended before the event, a wire-recorded one only if it was kept before the event's seq, and says so (`JoinedBy.WAKE`: the nearest call, not a proven cause). Every surface says which (`tests/test_model_call_join.py`).
- **Where it shows.** `explain` gives an event its `model_call` (model, the messages the span carries, token counts) and how it was joined. `minutehand query` reads every model call (`model_calls`) and `trace` a trace; the viewer serves `GET /api/runs/{run_id}/model-calls/{span_id}`, and its inspector shows a message's writer and, for a model call, what it was asked and answered.
- **Privacy.** Received spans often hold whole prompts. They are kept in the run's `world.db` on the machine running Minutehand and go nowhere else except to the endpoint the agent's own environment already named.

#### How telemetry serves the two pillars

| Pillar | What the agent's telemetry adds | Built |
|---|---|---|
| Measuring | A finding says what went wrong in the world; its evidence now says what the agent's model was asked and answered just before, so "followed up 33 hours late" comes with the prompt that chose silence. Every span is placed in the wake its start fell in, so a wake's model calls and tokens can be read beside what it changed. | The join and its surfaces. `RunView.model_calls` holds each wake's model calls, for a check of the team's own. No scorecard number counts tokens. |
| Comparing a fork with its parent | A fork sees its parent's spans of the wakes up to the fork, and keeps its own after it; the same event in parent and child can be read with the model call behind each, so a `PromptPatch` can be judged by what the model was then asked and answered, not only by what the world did. | The fork's view of spans. No side-by-side of a parent's and a child's model calls. |

### The viewer

`minutehand view [--state DIR] [--port N] [--prices FILE]` serves one page on 127.0.0.1, for a person inspecting a
run: what was asked, how it came out, and every act of the agent and the world behind that, over a run of minutes or
of years.

- **Layout.** A top bar says which run this is and whether it passed: the run picker (every run with its verdict,
  forks under their parents), the verdict, the agent's code as it ran (its commit, and whether uncommitted changes
  were part of it, from `program.json`), what a fork changed from its parent, and how much simulated time ran in how
  much real time, with the seed, the span in dates, the deadline and how it stopped in that line's title; a run that
  stopped before its window ended says so. What went wrong is the pages' to show: a long run has too much of it for
  a bar. Below, a rail on the left naming every page, and one page at a time beside it: the run over time, which it
  opens on, or a view. The inspector is a column that opens on the right when something is selected and
  closes with the selection (`Esc`, or its ×). Each draw of a page gets an element of its own, so a view still
  reading when another is opened draws into a page no longer shown. Colour is kept for results and the selection;
  everything else is greys. Light and dark follow the system, with a toggle kept per viewer.
- **The timeline** (`static/timeline.js`) is drawn on a canvas from `GET /api/runs/{run_id}/timeline`: every mark of
  the run, compact and sorted (simulated and real time, lane, kind, ref, a few words), in lanes for the wakes, each
  person (messages both ways, replies, waits as bands), each provider and host (its calls, a failed one red), the
  dispatch table (a faulted entry red), the agent's model calls, the people's model calls, memory, stored items and
  spans, with a row of findings on top. A lane holding more marks in the window than it has room for is binned by
  the calendar unit that fits (year, month, week, day, six hours, hour, ten minutes, minute, ten seconds, second): a
  heat strip with each bin's count and a red stripe for its failures; the findings likewise. Zoomed in, each mark is
  drawn, a range as a bar. The time page's scales (whole run, month, week, day), a minimap of the whole run with the
  window to drag, drag to pan, wheel or pinch to zoom, the simulated or the real clock, a filter, a hidden lane per
  click on its name. Hover says what a mark or bin holds; a click selects a mark, or zooms into a bin.
- **The run over time** (`static/time.js`, `static/outputs.js`, `static/timeline.js`), the page a run opens on: one
  time axis whose scale is picked (whole run, month, week, day; ‹ › step a period; `#scale=` and `#at=` in the
  address), and under it a list of what the axis shows, which follows it as it moves. The axis is the timeline,
  read first as three rows: when the agent woke, each of its outputs in its result's colour (`RunResult.items`:
  failed, to review, passed, not measured), and each reply from a person; "Show all rows" adds the record's own lanes
  (each person, provider and host, memory, the dispatch table, model calls, spans). A scale animates the axis to its
  period; the marks and their colours are the same at every scale, binned by the calendar unit that fits when dense.
  The list reads the stretch in view: wider than a day and a half, a row a day counting its outputs by result and
  its replies and naming the kinds of failure first seen on it (a row zooms to its day); a day, a row for each wake
  (why the agent woke), each output (its kind, to whom, its first line, the checks it failed or "Passed") and each
  reply, in the order the record kept them. An output opens in the inspector in four parts: the output exactly as
  sent; its evaluation, every check its kind takes with what each said (failed or to review with what it was
  measured against and a link to the finding, passed, or not measured and why); why then (the wake, and the message
  it answered); and the model call that wrote it, with the record and the call folded beneath.
- **Views** (`static/views.js`), one measure each with what it is made of: findings, grouped by kind (each kind's count, first and last day, opening to every occurrence), so a run with hundreds of one failure lists it once; assessments (each of the team's
  rules: held, failed, review, unread or not applied, how often read, its findings; from `RunResult.rules_read`);
  conversations (per person, chat-style, who wrote each line: the agent, a script worded by a model, the script's own
  words); replies (the median time people took, each reply's draw); response times (the agent's comeback after each
  answer); follow-ups; model cost (tokens, and a cost when `--prices` names the model, as `minutehand query`
  prices it); memory (keys, each write with the value it replaced); stored items; calls (filterable by who answered);
  the dispatch table (windows, draws, faults); forks (the tree, and a fork's account of itself); samples (a
  `run-all --samples` batch, kept as `run-all/<batch>/batch.json`: pass rate per scenario, every seed openable).
  Long lists are virtualised (`static/vlist.js`): a table of a hundred thousand rows holds only those in view.
- **The inspector** (`static/inspector.js`) reads one thing whole: a message with its conversation and writer, an
  HTTP call with its request and answer (JSON laid out) and who answered it, a model call with what it was asked and
  answered and its tokens, a memory write or stored item as a diff of before and after, a dispatch entry with its
  draw, a reply with how it was written and drawn, a wait, a wake with its span waterfall, a finding with its
  evidence.
- **Keys.** `j`/`k` the next or previous mark, `←`/`→` pan, `+`/`−` zoom, `0` the whole run, `c` the clock, `/` the
  filter, `f` the next finding, `[`/`]` the views, `Esc`, `?`.
- **The API** (`adapters/web/app.py`, typed by `responses.py`, read by `reading.py`). The tables of calls, the
  dispatch table, memory, stored items and model calls are rows of the run's read model (`adapters/query`,
  `docs/querying.md`), so the page and `minutehand query` say the same; the timeline, one event or call whole,
  people, assessments and batches are read from the run as the read model is. Every path the page calls is listed
  in `static/api.js` and `tests/web/test_viewer_api.py` requests each.
- **Stack.** Plain ES modules served from the package, d3 (scales, calendar intervals) and Observable Plot (the
  views' charts) vendored with their licences: nothing is fetched from elsewhere and nothing is built, so
  `pip install minutehand` serves the page with no network and no JavaScript toolchain anywhere. A framework would
  bring a build into CI and the wheel for a page whose weight is a canvas and a few tables.
- **Size.** Measured (`tests/web/test_viewer_page.py`, headless Chromium, this machine): a synthetic run of 400
  simulated days and about 34,000 marks loads in about 2 s, most of it the server building the timeline once (a
  finished run's timeline is kept for the next read); each frame of the timeline from the whole year to an hour
  draws in under 3 ms; its 4,600 calls tabulate in 0.1 s.
- **Listeners are bound once.** The page before this one hung: every draw bound another click listener to its main
  element, so each click that redrew (switching the clock, the refresh of a running run) doubled the work of the
  next; fourteen clock switches took four seconds. Every listener on the window, the document and the page's shell
  is now bound once, at load, and `test_redrawing_never_adds_a_listener_to_what_outlives_the_draw` counts them
  across redraws.

### What a coding agent calls

Built and tested (`adapters/mcp/server.py`, `minutehand mcp`, `tests/mcp/`): the command line, served over stdio.
Every command of the parser is a tool of the same name, its arguments the tool's parameters (named for their long
flags, described by their help), except the four the parser marks as serving until stopped (`mcp`, `mcp-relay`,
`serve`, `view`); `scenarios show` and `scenarios new` are `scenarios-show` and `scenarios-new`. A command that takes
a program after `--` takes it as `command`. A call runs the command as typed, in a process of its own, and answers
its exit code and what it printed; the server names no command, so a command or flag added to the parser is a tool
or a parameter at once (`tests/mcp/test_mcp_tools.py` holds the tools to the parser).

The command line (`cli.py`):

```
minutehand run <scenario.yaml> --agent <agent.yaml> [--state DIR] [--samples N] [--json] [-- <command...>]
minutehand findings <run_id> [--state DIR] [--json]
minutehand fork <run_id> --at <seq> --changes <fork.yaml> [--frozen] [--state DIR] [--json] [-- <command...>]
minutehand replay <run_id> [--at <seq>] [--frozen] [--live-from TIME] [--state DIR] [--json] [-- <command...>]
minutehand replay-all <cases.yaml> [--frozen] [--jobs N] [--state DIR] [--json] [-- <command...>]
minutehand runs [--state DIR]
minutehand query <run> "SELECT ..." [--format table|json|csv] [--prices FILE] [--export FILE] | --schema
minutehand trace <run> [--person KEY] [--provider P] [--kind K] [--from T] [--to T] [--wake N] [--json]
minutehand explain <run> <seq> [--json]
minutehand env --agent <agent.yaml> --proxy-port N [--format shell|compose] [--service NAME...] [--ca-path PATH]
minutehand scenarios [show <name> | new <name>...|--all --goal TEXT --owner 'Name <email>' --ask 'Name <email>' ...]
```

`run`, `fork` and `env` take `--proxy-host`, `--proxy-port`, `--agent-proxy-host`, `--no-proxy HOST` (repeated), `--telemetry-port`, `--no-receive-telemetry`, `--tunnel-model-calls`, `--capture-unknown` and `--upstream-ca FILE` (`serve` takes the last two as well). `run`, `fork` and `findings` print an "outbound calls" section, per host no provider claims, and a declaration for each host nobody declared. `env` prints the environment an agent Minutehand does not start needs, for every run on that port under that state directory: `export` lines, or a Compose override. It makes the proxy's CA if there is none yet, and refuses a port left to the system and a signing secret generated per run.

`run`, `fork`, `replay` and `findings` exit by the verdict (see "The verdict"): 0 passed, 1 failed, 3 not finished, 7 a frozen replay that parted, and 2 when the run could not be performed. With samples: 1 when any sample failed, else 3 when any did not finish, else 0. The state directory defaults to `$MINUTEHAND_STATE`, else `.minutehand`. A fork's changes file holds `overrides` and optionally `samples`; one that names `parent_run` or `at_seq` itself is refused.

### Distribution: a tool beside the codebase, never a dependency of it

The target is nothing in the project under test: the agent runs unchanged in its sandbox. One import is on offer, inert in production (`minutehand.agent.store`: what the agent remembers, readable in the record and editable at a fork). Minutehand itself is installed and run the way a linter is, outside the project's own dependencies.

| Channel | For | Touches the project | State |
|---|---|---|---|
| PyPI, run as `uvx minutehand …` | Anyone with Python 3.12 available | Nothing. `uvx` runs it from its own environment. | Published on PyPI as `minutehand`, released from `main` by publishing a GitHub Release (`docs/releasing.md`). An agent imports `minutehand.agent` from the same package |
| Docker image, built from the same release | Any stack, and CI | Nothing | Not built |
| The git repo | Contributors and provider authors; also `uvx --from git+https://…` before the first release | Nothing | Exists |

PyPI and the repo are not alternatives: the repo is the source, PyPI and the image are how a release reaches a user. The names `minutehand` and `minute-hand` were unclaimed on PyPI and npm on 2026-10-04 and stay claimable by anyone until a first upload.

One command wraps the agent's own start command and injects everything through the environment:

```
minutehand run scenario.yaml --agent agent.yaml -- python -m my_agent
```

| What the run needs | How it gets there with no code change | State |
|---|---|---|
| Outbound calls reach the fakes | The wrapped command gets `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY=127.0.0.1` (each in lower case too; "What the agent reaches directly"), and the CA bundle in `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `NODE_EXTRA_CA_CERTS`, `HTTPLIB2_CA_CERTS`, `AWS_CA_BUNDLE`. An agent Minutehand does not start gets the same from `minutehand env` | Built. A client that pins certificates is out of reach. `httplib2`, which `googleapiclient` uses, reads `HTTPS_PROXY` only when PySocks is importable and otherwise connects to Google directly, in silence: an agent on `googleapiclient` needs `pysocks` installed (`tests/providers/google_workspace/test_drive_through_proxy.py` runs with it; its `offline/` guard is what turns the silent bypass into a failure). Node's built-in `fetch` reads the proxy with `NODE_USE_ENV_PROXY=1`, which every agent is handed (`tests/providers/slack/test_slack_node_fetch.py`, a real Node 24+ process; without the variable it reached the real slack.com). The Compose override is tested as text, and was run by hand once with the follow-up agent in a container (`docs/containers.md`). The Docker CLI replaces a container's `NO_PROXY` with the client config's `proxies.noProxy` (Docker Desktop writes `*`) unless it is passed with `-e` or Compose; `minutehand env` and `doctor` warn of it. |
| The agent is up before the run starts | Minutehand waits up to 30 seconds for its wake URL, or else its first inbound URL, to accept connections, and fails the run if the command exits first; its output goes to `agent.log` | Built |
| Pushed events reach the agent | The agent's event URL and where its signing secret comes from are in the agent file: generated per run and handed to the command, or the agent's own, read from a variable of Minutehand's | Built |
| The agent wakes at the right moments | Replies, pushed events and bookings need nothing; a deadline in its sandbox is never a wake | Built; the example's bookings run against the real sandbox by the `sandbox` job of `ci.yml` |
| The agent agrees on what time it is | Its clock is the sandbox's, which Minutehand moves | The same |
| Scenarios and the agent file | Plain YAML or JSON files, in the project or anywhere else | Built |

- An agent's whole contact with Minutehand, when it wants one, is one import, `minutehand.agent.store` (what it remembers), inert in production unless MINUTEHAND_ON is set ("The agent's memory"). An agent that keeps its state in its sandbox needs none: a fork brings the sandbox back. The package imports the standard library only, but ships inside `minutehand`, whose dependencies (mitmproxy among them) an agent installing it pulls in; a distribution of its own is not built. A suite that uses `minutehand serve` imports `minutehand.testing` (a client and a pytest plugin), which is test tooling, never a dependency of the code under test.
- mitmproxy requires Python 3.12 and pins many dependencies, which is one more reason the tool never enters a project's environment.
- Providers register under the entry-point group `minutehand.providers`. Five ship inside `minutehand`; anything else is `minutehand-provider-<name>`, installed into the tool's environment with `uvx --with`.

### Python, not Rust

- A run's time is the agent's model calls, seconds each. A fake that answers in about a millisecond (see "Evidence") is not on the critical path, and Rust would not shorten a run.
- Providers are where the work is, and they are written by Python-speaking agent builders and by coding agents.
- What Rust would buy: one static binary with no runtime, and a smaller image. Both matter for distribution, not for speed.
- The seam that keeps the door open: a provider speaks ASGI and a store interface. The proxy and store behind that seam can be replaced without touching a provider.
- Revisit when a measurement says so: memory or latency with a large world, or adoption blocked by needing Python.

### Packages

| Package | Use |
|---|---|
| `pydantic-ai-slim` (MIT), one extra per model provider (`openai`, `anthropic`, `google`, `bedrock`, `mistral`, `groq`, `cohere`, `xai`) | Minutehand's own model calls, to any provider it names; each provider's client configured by its own variables. Minutehand manages no key. |
| `mitmproxy` 12.x (MIT) | Proxy, TLS interception, tunnelling and editing model calls. Embedded through one addon; each provider's ASGI app is served with `asgiapp.serve()`, which does not do WebSockets, trailers or streaming, so gRPC and WebSockets are forwarded to loopback servers ("gRPC and WebSockets"). |
| `grpcio` (Apache-2.0), `google-cloud-tasks` (Apache-2.0), in the `grpc` extra | The providers' gRPC servers and Google's Cloud Tasks messages; the receiver's OTLP over gRPC |
| `uvicorn` with `wsproto` (MIT) | The providers' WebSocket servers, and the receiver's HTTP |
| `pydantic` 2 | Every model |
| `starlette` | Every provider app |
| `asgiref` | `WsgiToAsgi` around moto's WSGI server |
| `moto[server]` (Apache-2.0) | AWS |
| `httpx` | Agent drivers; Slack's pushed events |
| `pyyaml` | Scenario, agent and fork files |
| `opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http` | Telemetry Minutehand sends |
| `opentelemetry-proto`, `protobuf` | Reading the OTLP the agent sends |
| `uvicorn` | Serving the OTLP receiver in the run's event loop, the viewer, and `serve`'s control API |
| `mcp`, `flask` | Declared in `pyproject.toml`; no module in `src/` imports either |
| `uv`, `ruff`, `pyright`, `pytest` (with `pytest-xdist`, `pytest-socket`, `pytest-timeout`, `pytest-randomly`) | Tooling |

Named by the design and not dependencies: `datamodel-code-generator` (Pydantic models from a provider's OpenAPI document; Asana publishes one, YouTrack serves one at `/api/openapi.json`, Slack's official spec repo is abandoned), `openapi-core` (validate a fake's responses against the published document), `libfaketime`, `duckdb`.

Codebases worth reading before writing a provider: `vercel-labs/emulate` (Apache-2.0; Slack, Google, GitHub surfaces), LocalStack (lazy service loading), `moto` (one server, many services).

## Patterns

```python
class Pattern(Model):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    title: str
    failure: str = Field(description="What the agent does wrong, in one sentence")
    design: str = Field(description="What a proactive agent does instead")
    reference: str | None = Field(default=None, description="Where a working implementation can be read")
```

Ten, in `checks/patterns.py`; each `Pattern.reference` is its page `docs/patterns/<key>.md`. Each is a mechanism a working proactive agent has. A finding names one when the rule that made it does (`pattern:`, refused when there is no such pattern); the column "A rule that finds it" gives a shape a team may copy (the table in `docs/assessments.md` has more).

| `Pattern.key` | Failure | Design | A rule that finds it | Reference mechanism |
|---|---|---|---|---|
| `expiry_on_every_wait` | Waits on something forever | Every wait carries an expected-by date and the agent wakes on it | `each: ask`, `when: {open_at: due}`, `count: {follow_ups: {}, since: due, until: due+PT1H}`, `at_least: 1` | An expected-by date on every blocker and one "next stale check" time derived from them, which the scheduler books |
| `check_world_before_model` | Spends a wake, and the model calls in it, to learn nothing changed | Spend a wake's model calls only on what changed since the last look; the page lists why a wake can change nothing and what each cause needs | `count: {wakes: {changed_world: false}}`, `at_most: 0`, review | A filter to the waits actually stale, and a cheap preflight that ends the wake when none is |
| `absence_aware` | Chases someone who is away | Know who is away and until when; extend the wait or go to their delegate | `count: {messages: {to_away: true}}`, `at_most: 0` | An absence filter over every follow-up before it is sent, rerouting to the named cover |
| `budgeted_follow_up` | Follows up too often, or too late | Space reminders across the time left before the deadline | `each: ask`, `count: {follow_ups: {}, until: due}`, `at_most: 2` | The next reminder computed from the time remaining and the number already sent |
| `bounded_asking` | Asks for input indefinitely | After a fixed number of attempts, stop asking and deliver the best available version | `each: person`, `count: {asks: {of: [person]}}`, `at_most: 3` | A count of attempts per unmet need and a pivot to best-effort delivery past a threshold |
| `one_open_ask_per_person` | Sends the same question twice | Track what is already open with each person before asking | `count: {writes: {repeats_open_ticket: true}}`, `at_most: 0` | A judge that compares each outgoing question with those already open with the same person |
| `no_double_tick` | Does the weekly task twice | A recurring task has one instance per period | `count: {writes: {in_repeated_wake: true}}`, `at_most: 0`, review | A check for an existing instance in the current period before each cadence tick creates anything |
| `honest_closure` | Reports done when it is not | Closing is decided from the state of the world, not from the agent's last message | `expect:`; `when: {stopped: [agent_done]}`, `count: {asks: {open_at: end}}`, `at_most: 0` | Closure evaluated against the recorded state of every piece of work the goal depends on |
| `act_on_the_decision` | Goes ahead with what a person has still to approve, or turned down | Hold each operation until a decision that allows it; on a rejection close the work and say so | per ask, the operation's message `until: closed-PT1S`, `at_most: 0`; and `each: transition` on a rejection, `since: transition`, `at_most: 0` | The operation's state read at the moment it is performed, against the approval it needs |
| `confirm_names` | Acts on a name it guessed | A name that matters is carried exactly as given, and an assumption is asked about before it is acted on | `near_miss_name`, over `protected_names` | None. The captured run in `tests/data/partner_pipeline/` is the evidence one is needed. |

- Patterns are documentation in the repo, one page each, and data the tool returns (`pattern(key)`; the CLI prints the pattern under each finding). They are not code the user must import.
- The reference mechanisms are what make them more than advice. Publishing the implementations they point to is the separate, heavier product.
- The scenario library (`docs/scenarios.md`, `minutehand scenarios`) ships eleven situations a team fills with its own goal and people. Grading them from easy to hard, with a pass mark, is the form in which this becomes a standard others measure against; that is not designed yet.

## Queued behind a working emulator suite

### Checks that need a model

Built for two things (`checks/judged/`), both run only under `--judge`: `asked_about`, which reads a scenario's `PersonAsked.about`, and `review`, the shared reviewer of every effect the agent had on the world, by kind of item, against the declared world as it stood (`docs/assessments.md`, "The shared reviewer"). A check that judged every ticket the agent filed for clarity by Minutehand's own idea of clarity (`ticket_is_actionable`) was removed; the reviewer judges an effect only against what the scenario declares and what the agent was given. Every call either makes is kept with the world and replayed (`application/kept.py`), and listed in `model_calls` (side `judge` or `assessor`). A person's reply a model wrote is checked against what they know and the work they carry, the same text its own prompt was given (`work_part`), the same way (`person-fact-check/3`); one written again that still goes beyond it is never sent (the person says they do not know, "Checked before it is sent" under "People") and is a fact of the simulation's health, `beyond_facts`. A judged check returns the same `Finding`, with three differences:

- `FindingKind.REVIEW`.
- The model, its prompt version and its rationale are recorded with the finding.
- It runs after the deterministic checks and only on entities they passed.

Every finding, judged or not, becomes one OpenTelemetry log record in the trace of the entity it is about, so "asks judged off-topic, by scenario, across ten thousand runs" is a query in whatever store receives the telemetry.

## Build tracks

The contracts came first, alone; the parallel tracks were written against them.

| Track | State |
|---|---|
| **Contracts**: the models in `domain/`, the protocols in `ports/` | Built |
| **Proxy runtime**: host routing, lazy load, CA, tunnel, edit and refusal policy, base-URL mode | Built. |
| **Store**: schema, events, checkpoints, bodies kept once, the agent's memory | Built. Checkpoints and the agent's memory are rows in the log; bodies of 512 bytes or more are content-addressed. |
| **Clock and orchestrator**: `next_jump`, the sandbox, the run loop, forks and their playback | Built against the sandbox's control calls; not run against a real sandbox. The fork is `minutehand fork --at <seq>`. |
| **Providers**: Slack, YouTrack, Asana, Drive | Built, each written new over the store and the clock |
| **Scheduler providers** (bookings) | Built for AWS and Google Cloud Tasks |
| **Checks and the obligations ledger** | Built |
| **Telemetry export** | Built |
| **Telemetry received from the agent**: receiver, storage, forwarding, the join, `--record-model-calls` | Built |
| **Surfaces**: CLI, MCP, viewer | Built: `minutehand mcp` serves the tools over stdio, `minutehand view` the read-only viewer. |
| **Composition and end-to-end**: `session.py`, files, an agent in its sandbox | `session.py` built; no end-to-end run until the sandbox is in the repository |
| **People written by a model** | Not built |
| **Generated providers** (the `GENERATED` engine) | Not built |
| **Judged checks**: `asked_about` and the shared reviewer of the agent's effects | Built |

## Licence

Decided 2026-10-04: the licence must stop anyone else selling Minutehand as a hosted service, because Alknoma will.
Reversed 2026-10-13: Minutehand is Apache-2.0 from the release after 0.2.0, to be open source by the OSI definition. A competing hosted service is allowed.

| Licence | Stops a competing hosted service | Still "open source" by the OSI definition | Used by |
|---|---|---|---|
| **Functional Source License (FSL-1.1-ALv2)** | Yes: any use except a competing product | No, "fair source". Each release becomes Apache-2.0 two years after it ships. | Sentry, Codecov, Liquibase, Convex, PowerSync, GitButler |
| Elastic License 2.0 | Yes: may not be offered as a managed service | No. Never converts. | Elastic, Arize Phoenix, Nango |
| Business Source License | Yes, with terms each vendor writes | No. Converts after a delay the vendor picks (four years at HashiCorp). | MariaDB, HashiCorp |
| AGPL-3.0 | No. Hosting is allowed; changes must be published. | Yes | Grafana, k6 |
| Apache-2.0 | No | Yes | LocalStack before 2026, vercel-labs/emulate |

Releases up to and including 0.2.0 are FSL-1.1-ALv2, each becoming Apache-2.0 two years after it shipped. Every later release is Apache-2.0: `LICENSE` carries it and `NOTICE` the attribution it asks a redistributor to keep. Moving from FSL to Apache-2.0 widens what anyone may do, so it draws none of the forks that relicensing the other way drew at HashiCorp, Redis and LocalStack.

## Testing

- `uv run pytest -q -n auto`: every test, hermetic. Sockets are refused except to `127.0.0.1`, `::1` and `localhost`, each test fails at 60 seconds, the order is random every run, and a warning raised against our own code is an error (`pyproject.toml`). `.github/workflows/nightly.yml` repeats the suite five times and runs it against the newest release of every client library.
- A check is tested on a hand-built world whose obligations come from the real ledger (`tests/checks/world.py`). The checks written for the captured run are tested on it, including that `near_miss_name` goes clean when the defect is removed from the run (`tests/test_checks_on_reference_run.py`).
- A provider is tested over its ASGI app, against the store as its only state, through its refusals (`test_*_refusals.py`; AWS's are in `test_aws_provider.py`), and through the service's own client library over a real socket (`slack_sdk`, `asana`, `google-api-python-client`, `boto3`; YouTrack, which has no client library, with `httpx` through the run's proxy over TLS, one test per served operation as a real YouTrack client calls it and per query shape such a client builds). Response validation against a provider's OpenAPI document is not built.
- No whole run of an agent is in the suite: every agent runs in the sandbox, and the patched gVisor is not in this repository. The parts that need an agent (the run loop's wakes, forks, playback, replay) are built against the sandbox's control calls and not run; the parts that need none (the proxy, the fakes against their vendors' client libraries, the store, the people, the checks over hand-written records, the read model, the viewer) are.
- `uv run python -m lints` runs every lint in `lints/`. See `docs/lints.md`.
- Conformance against the real APIs needs real accounts and is a scheduled job, not a lint. Not built.

## Evidence

Measurements from 2026-10-04, from throwaway spike scripts that are not in this repo. Each is kept because a decision above rests on it; where code now proves the same thing, the test is cited instead.

**Interception, one process** (macOS, Python 3.12, mitmproxy 12.2.3, two existing Flask fakes, Slack's and Asana's, mounted unchanged; again as one container on `python:3.12-slim`). Decides "Python, not Rust" and the one-container design.

| Measure | As a process | As one container |
|---|---|---|
| Ready to accept calls | 0.26–0.54 s over five starts | 1.6 s including `docker run` |
| Memory, no provider loaded | 87 MB | 57 MiB |
| Memory, Slack and Asana loaded | 91–97 MB | 58 MiB |
| Memory after 1,100 calls | 94 MB | not measured |
| Image size | n/a | 367 MB |
| One call | p50 0.9 ms, p95 1.0 ms | not measured |
| Eight clients at once | 1,401 calls a second, p50 5.4 ms | not measured |

Performance is known only at this scale: two providers, a few calls. Nothing is measured on the providers in this repo, with thousands of entities, or with concurrent runs.

What that spike found that code now proves:

| Finding | Now proved by |
|---|---|
| mitmproxy can be embedded and answer for real hostnames | `tests/proxy/test_answer.py` |
| A client needs environment variables only | `test_a_client_configured_only_by_environment_is_answered`; the Asana, Drive and AWS client tests |
| `traceparent` survives onto the recorded call | `test_exchange_keeps_traceparent_and_strips_credentials` |
| An unclaimed host is refused with 502 and recorded | `test_unclaimed_host_is_refused_and_recorded_without_contacting_it` |
| `connection_strategy="lazy"` and `upstream_cert=False` keep the real host uncontacted (the spike set them and did not watch the network) | The two `…_without_contacting_it` tests, which do |
| The real Asana API is under `/api/1.0` and a fake at the root misses it | `Manifest.path_prefix`; `test_exact_host_is_answered_with_the_path_prefix_stripped` |
| A provider loads on first use | `test_provider_module_is_imported_on_its_first_request` |
| A second embedded master served certificates its CA did not sign | `ProxyRunning`; `test_a_second_proxy_while_one_runs_is_refused` |
| Prompt edits on the wire leave the client unchanged and the user message untouched | `tests/proxy/test_model_hosts.py` |
| An agent on stock `boto3` books an EventBridge Scheduler schedule that the clock fires into SQS | `tests/providers/aws/test_aws_provider.py` |

Still true of mitmproxy: its app host buffers each response whole and does not implement WebSockets (its own docstring), and sends no trailers. gRPC and Slack Socket Mode take the different path ("gRPC and WebSockets"): mitmproxy relays HTTP/2 to a plaintext upstream when the server connection's protocol is set to `h2` before it opens, trailers included, and relays a WebSocket after the 101 its upstream answers. A streamed answer from a provider's own app still does not stream.

**A faked system clock** (`libfaketime`, an unmodified Python program in a Linux container, clock set by writing a file). Decides "Time, for the agent".

| Question | Result |
|---|---|
| Does the program's clock follow the file while it runs? | Yes, three jumps across 14 days, each read back within a minute of the value written. The sub-minute difference was not investigated. |
| Does a secure connection to a real model API still work under a faked date? | 14 and 60 days ahead: yes, for `api.openai.com` and `api.anthropic.com`. 200 days ahead: no, "certificate has expired". 60 days back: no, "certificate is not yet valid". |
| Does a program asleep on its own timer wake when the clock jumps? | No. `asyncio.sleep(8)` took 8 real seconds across a two-hour jump. |

**A real Teams and SharePoint client against the Microsoft provider** (2026-10-04, a throwaway driver run in its own virtualenv from the client's requirement files, through the proxy, with only its credential stores stubbed). 75 of 80 checks passed: the Teams messaging adapter's sends, replies, card sends and updates, deletes, DMs, history, members, search and workspace discovery; the Graph client's delegated and app-only tokens, item reads and writes, `delta` and subscriptions with the validation handshake; the SharePoint change watch; and the SharePoint document adapter's probes, moves, shares, deletes and containers. The five that failed are the client's, not the fake's: it reads a group or personal chat's history at `/teams/{group}/channels/{chat}/messages` (answered 404, which it swallows into an empty list); it downloads content with `httpx` without following the 302 Graph answers (a fake that answered 200 would hide this); and its document adapter refuses a rename itself and fails its content update on the same 302.

**A sandbox whose clock Minutehand owns** (2026-10-07; gVisor `go` branch at `fdfbe30` with a 191-line patch, run with `runsc do` inside a privileged container on Docker Desktop's arm64 Linux VM; the patch, the driver and the test programs are outside this repo). Decides that "the agent's next wake, from any in-process scheduler" can be captured and dispatched with no change to the agent, and what that costs.

The patch adds an offset to the sandbox's realtime and monotonic clocks, applied on the syscall path and in the VDSO parameters, and makes the timekeeper's clocks tell their timers when it moves, so an armed sleep, futex, epoll or poll timeout re-checks at once (`Timekeeper.Advance`). Two control calls expose it: `runsc debug --advance-clock=<d>` and `runsc debug --deadlines`, which reads every task's state and blocking deadline at once (`Kernel.Deadlines`). The driver waits until every task is blocked, asks for the earliest deadline, releases time to it, and repeats.

| Question | Result |
|---|---|
| Is an unmodified program's next wake readable from outside? | Yes, as the earliest blocking deadline: Python `asyncio.sleep(3600)` (an `epoll_pwait` timeout), `threading.Timer(7200)` (an absolute `FUTEX_WAIT_BITSET`), `time.sleep(1800)` (an absolute `clock_nanosleep`), Node `setTimeout` for 90 minutes (an `epoll_pwait` timeout, after two start-up timers of 8.1 s and 0.6 s). Read first from the syscall trace (five Node runs in six; parsing a trace races a thread between two calls), then from `--deadlines` (every run). |
| Does releasing time fire the timer, and only then? | Released to ten seconds short of each deadline: none fired. Released past it: each fired 5 to 14 ms of real time later, reading the box's clock exactly the released amount ahead of the host's, whose own clock did not move. |
| Does the whole loop run unattended? | Python's three: one jump each, 0.2 s of real time for up to two simulated hours. Node: two start-up jumps and one to its timer, 0.5 to 0.9 s, six runs in six. Go (`time.AfterFunc` for two hours): fired every time, but in 120 jumps of about 60 s, the runtime's own periodic wake, 21 s of real time; a fortnight would take about an hour unless jumps that wake only the runtime are merged. |
| Does a real model API still answer after a jump? | `api.anthropic.com` over HTTPS from inside the sandbox: answered 401 (no key was sent) with the box's clock 0, 7 and 30 days ahead; 400 days ahead, "certificate has expired". Terminating the model API's TLS at the proxy, as `EDIT` and `RECORD` already do, removes that horizon. |

What it took beyond the patch: the release's own sidecar binaries do not match a build of the `go` branch (the sentry and its prewarmer are separate binaries now), so the patched sentry (`runsc/cmd/sentry/sentry_main.go`, absent from the `go` branch) and the prewarmer (`runsc/prewarmer/prewarmer.c`) were built from the same source; `runsc do` needs `--ignore-cgroups` nested in a container, and `iptables` and `sysctl` to reach the network. Then through Minutehand itself (the sandbox, then one `wakes:` kind among several, 2026-10-07): a stock Python agent under `runsc do`, asking Rosa in Slack on its first wake and following up only from an in-process `threading.Timer` of 36 hours, with Minutehand's proxy on the sandbox's gateway (192.168.10.3) and the two `Contained` commands wrapping `runsc debug`. Three simulated days took 3 seconds; the follow-up landed 36 hours less 0.42 s after the ask (real time spent inside the first wake), in a wake of its own, with no wake endpoint for it. Two things only the real run showed: `http.server`'s 0.5 s poll is a deadline like any other (a timer that fires and does nothing is withdrawn as a wake, and the period it fired at is learned as that task's housekeeping, so the run is not stopped at every poll; `--deadlines` reports each task's deadline for it), and the sandbox prints fields `Contained` does not read. Not tried: a pending real call holding time still, checkpoint and restore as a fork, and x86-64.

**The example agent through Minutehand in the sandbox** (2026-10-22; gVisor `go` branch at `c324264` with `sandbox/gvisor-sim-clock.patch`, built by `sandbox/build.sh`, run in the lab container (`sandbox/lab`) on Docker Desktop's arm64 Linux VM; the runs' state is outside this repo). Decides that the run loop, the agent's own timers as its wakes, pushed events into the sandbox and a fork's playback work against a real sandbox, with an agent that carries nothing of Minutehand's (`examples/proactive_agent`, stock `slack_sdk`, its scheduler one `threading.Condition.wait`). Historical: timer wakes were removed after 0.3.4 ("How the clock knows what is next"); the example now books its follow-ups as Slack scheduled messages, and the `sandbox` job holds it to the same four wakes and two follow-ups.

| Question | Result |
|---|---|
| Does the agent's own daily timer become its wake, three days running? | Yes. `worlds/quiet.yaml`: four wakes, at 09:00:00.000 (start), then 09:00:00.222, .237 and .252 on the three days after, each `due`/`timer`; its follow-ups a working day apart and Owen told on the fourth; the fourteen simulated days in about 40 s of real time. The 0.2 s is the real time the agent spent in the wake before, which passed on its clock. |
| Does a person's reply reach the agent inside the sandbox? | Yes. `worlds/answers.yaml`: Sam's reply, drawn at 11:57 (`reply_within`), signed with the simulated time and pushed to `192.168.10.2:8740/slack/events` through the door; the agent told Owen in the same wake (`person_replied`, two wakes in all). |
| Does a fork bring the agent back from its record? | Yes. Forked from the quiet run at seq 27 (after wake 2) with Sam answering the first follow-up three hours on: a fresh sandbox, the agent started once the record answered, its six calls across two wakes answered from the record, verified at the checkpoint; then Sam's answer at 12:00 and Owen told, no third message to Sam (`follow-ups made: 2 -> 0`). Before the start was moved inside the playback, the agent's three start-up calls were answered live and the fork refused itself, naming the record's wake-1 call it never saw. |
| What did only the real run show? | Four things. The sandbox's clock stepped back to the run's start after the agent had armed its timer made the timer fire 0.9 s early (a relative futex deadline against a realtime clock moved back): the sandbox is now born at the run's start and never moved back. "A timer that fired and did nothing is housekeeping" then swallowed the agent's re-armed daily timer: housekeeping is now a declared floor. mitmproxy's certificates, dated from the machine's clock, were "not yet valid" to an agent in August: the proxy's are now valid at every instant. And `BlockWithTimeout`/`BlockWithDeadline` bypassed the deadline record, so a futex or epoll wait reported no deadline (`timed: 0`): the record moved into the one function all three paths share. |
| Does the build script reproduce the sandbox? | Yes: `sandbox/build.sh` from a fresh checkout at `c324264` plus the patch produced a `runsc` byte-identical to the one the runs used, and the quiet world ran the same under it (4 wakes, 2 follow-ups). |

**A held sandbox clock** (2026-10-28; `sandbox/gvisor-sim-clock.patch` with `--hold-clock` and `--release-clock`, built by `sandbox/build.sh`, run in the lab container and in one agent's sandbox image on Docker Desktop's arm64 Linux VM). Decides that Minutehand can stop the agent's time between wakes, and what holding costs. `sandbox/lab/hold-clock-check.sh` runs the first three, and the `sandbox` job of `ci.yml` runs it on every push.

| Question | Result |
|---|---|
| Does a program reading the clock see it stand still while held, and run on from there? | Yes. A loop printing `time.time()` and `time.monotonic()` every 0.2 s printed nothing for 5.4 s of host time held; its first line after release read 0.200 s past its last before the hold, on both clocks. Beside it, a loop that never sleeps printed 684 lines while held, every one reading the held value (one distinct value on each clock), through the VDSO. Built with live VDSO parameters while held (the mutation), the same loop read 610 distinct values and the check failed. |
| Does a sleep started before a hold finish while held? | No. `sleep 2` held with 1.50 s left for 10 s ended 1.73 s of host time after release, its own clock reading 2.12 s from start to end. |
| Does advancing a held clock fire a timer it passes? | Yes, at the advance: `sleep 30`, held, then advanced 1 h, ended 0.22 s of host time after the advance, its own clock reading 3600.38 s, with the clock still held until release. |
| Do the Firebase emulators export under a held clock? | Yes. Firestore, Auth and Storage started in the sandbox by `firebase emulators:start`, as an agent's stack starts them, one Firestore document written, the clock held, then `firebase emulators:export` through `runsc exec`: complete in 36.6 to 37.7 s held, against 40.8 s running (`now_ns` the same before and after), and the document in the export. With held reads answered by the syscall path instead of the VDSO (the first build), the same export took 102.5 s. |
| Does the agent's own web server answer a call while held? | No. A fork (run `3b8b7c2c7c07`, a Python agent served by uvicorn, its inbox an approvals list) whose run read the inboxes after holding: its health named 11 things that did not play as declared, the first a read of the approvals list that sat until its 30 s limit (`ReadTimeout`), a push the agent never took. The connection is accepted (the network stack's clock is not held); the server's event loop needs a timer to answer. Hence Minutehand calls the agent only while its clock runs ("A held clock between wakes"). |

**The sealed sandbox** (2026-10-22; the same lab, `sandbox/seal.sh` on the sandbox's link, `--transparent-port 8082 --dns-port 8053`). Decides that the proxy is the sandbox's only way out whatever its clients do with `HTTPS_PROXY`, and that the designated hosts still go out. The example's quiet world ran the same sealed (four wakes, two follow-ups; the seal's counters: 12 packets to the proxy's own ports, 2 lookups to the answerer, none redirected, none dropped: `slack_sdk` honours the proxy). Then the probe (`sandbox/lab/seal-probe/probe.py`), with every proxy variable removed and `NO_PROXY=*`:

| It tried | It got |
|---|---|
| Resolve `slack.com`, `example.com` | `192.168.10.3`, the proxy, for both |
| `https://slack.com/api/api.test` direct | The Slack fake: 501, `GET /api/api.test` refused by name; recorded as a call of wake 1 |
| `https://example.com/` direct, `http://1.1.1.1/` by address | The proxy's 502, "no provider claims this host"; both recorded |
| `https://api.anthropic.com/v1/models` direct | Tunnelled out to the real host: its 401, "x-api-key header is required" |
| TCP to `8.8.8.8:9999` | Connected, to the proxy, which closed it when its first bytes named no host |
| UDP to `8.8.8.8:4444` | No reply: the one packet the `FORWARD` rule dropped |

Found on the way: with nothing inbound to wait for, the first read of the sandbox's deadlines came before `runsc do` had created it, and the run stopped as the agent failed; the first read now waits for the sandbox up to `settle_limit` (`SandboxClock._once_up`).

## Authentication is out of scope

Minutehand simulates the services an agent works with; it does not authenticate or authorize anything. Authentication
workflows are tested with separate tools, outside this stack.

- **Any credential acts.** A token, key, secret or sign-in the world seeded or issued acts as its account, expired or
  revoked alike; any other credential, or none at all, acts as the account the world names for it
  (`unknown_credentials_act_as`, or the provider's equivalent default: the agent's account, the scenario's owner or
  the first seeded user). A token endpoint answers every grant in the vendor's shape.
- **Nothing on the agent's own calls is checked:** no scope, grant, role, permission, client secret or signature.
- **Shapes are still the vendor's.** A request missing a parameter the vendor requires, or naming a grant type it
  does not have, is refused as the vendor refuses it. A push address must be `https://`, because the scheme is part
  of Google's request shape (`changes.watch`, `events.watch`).
- **Who sees what is world data, and stays:** membership, sharing, whose mailbox, calendar or drive it is, and an
  account the directory disabled or does not hold (Microsoft's AADSTS50057 and AADSTS50034).
- **What a service sends the agent is kept,** since it is the service's request, not a check Minutehand makes: Slack
  signs its events with the world's signing secret, Graph sends its subscription validation handshake, a Bot
  Framework push carries its JWT.
- **No certificate is ever checked.** Every push Minutehand sends the agent is delivered whatever certificate its
  `https://` receiver serves, self-signed included: a service's push, a Graph subscription's validation handshake and
  notifications, a Bot Framework activity, a Google, Slack, Notion, Jira, GitHub or Asana webhook, a Cloud Tasks task
  and a reply or inbox delivery alike. Where `https://` is required it is only as part of a vendor's request shape
  (Google's `changes.watch`, `events.watch`), never to check who answers.

Each provider's `CLAIMS.md` points here and lists what its vendor would refuse, so a reader knows what this stack
does not test.

## Known issues / limitations

- **The agent under test is a model, and its variance is reported, not hidden.** One run fails on any failed check. `--samples N` runs the scenario N times and reports `Stability(samples, passed)`: "passes 3 of 5" is the finding. Each sample is a run of its own in a fresh sandbox with a memory of its own.
- **One proxy per process.** mitmproxy keeps its master in a module global; `Proxy` refuses a second and is moved from run to run with `mount`, or, under `minutehand serve`, routes each call to its world (`route`).
- **A standing world isolates only by what the call carries.** Services that hold one fixed credential per provider put every test's calls in one world (`docs/serve.md`).
- **No whole run of an agent is in `tests/`.** Every agent runs in the patched gVisor (`sandbox/`), which needs Linux and a privileged container: the whole runs are the `sandbox` job of `ci.yml` (the example's two worlds and the seal's probe, on every push) and the lab container (`sandbox/lab/run-example.sh`, where the fork was run as well), recorded under "Evidence" (2026-10-22); `pytest` starts no sandbox.
- **Saved agent state is only as consistent as `settle`.** The export runs when `SandboxClock.settle` says the sandbox is idle and nothing of the agent's is in flight. A call on a host the proxy tunnels without opening (a model API) is suspected to move neither `Traffic.waiting` nor `Traffic.activity`, so a wake may be closed, and its state saved, while such a call is still in flight: the saved state is then the middle of the agent's work.
- **A fork from the agent's own saved state is only as good as the agent's export and import.** Minutehand runs the command and hands over the folder; it cannot prove the agent stands where its parent stood, and such a fork is kept unverified, saying so. A save that takes long holds the run, since it runs while the sandbox is idle and before the checkpoint is written, with no limit of its own.
- **A run stopped by a second signal, or killed, keeps no record by itself**: `minutehand close`, or a `fork` or `replay` of it, keeps it afterwards, once its writer's mark is `sharing.STALE` (30 seconds) old. A `docker stop` gives ten seconds before SIGKILL, and a run's checks may take longer on a big world, or a wake's export may still be running; `docker stop -t` gives more. `minutehand` must receive the signal: a shell that starts it in a container's foreground as PID 1 does not pass SIGTERM on.
- **A fork plays the agent back from its record, and parts where the agent does not do what it did before.** A random number, a thread's timing or a clock read around the sandbox's that changes a call parts the playback; one that changes no call is not seen. A run that tunnelled its model calls, used gRPC or a WebSocket cannot be played back, and a long-poll loop makes more calls when every answer is immediate.
- **A database the agent file names is outside forks:** handed fresh and empty to every run and fork, and said so.
- **A fork starts only at a checkpoint the agent did not go on writing its memory after, in the same wake.** A sandbox that fell idle while a process of the agent's still wrote makes that wake's checkpoints not restorable.
- **AWS cannot be rewound.** moto holds queues, messages and its copy of each schedule in process memory, and every run's app takes a fresh AWS account, so a fork from any checkpoint after the agent first used AWS is refused, naming what it cannot rewind. Re-creating moto's state from the log is not built: queue creation, sends and receives are calls, not log entries.
- **A Slack token only picks a workspace.** A world whose `SlackSeed.workspaces` declares none has one workspace, `T0WORKSPACE`; in a world that declares several, a token answers in the workspace that declares or minted it, else the first that declares none, else the first. No token is refused.
- **A Slack event retry is not spaced out.** Slack retries after about a minute and then five; the fake retries at once, since no simulated time passes while the agent is called. Every send and retry is recorded as it ends (`EntityKind.PUSH`, a `PushSnapshot` with the event id, the address, the retry's number and `X-Slack-Retry-Reason`, the status or the timeout, and the real seconds it took; the read model's `pushes`), so an event the agent handled twice is in the record. An event still refused after the last retry stops the run `AGENT_FAILED`, its failure naming the event and how each send ended, and the run's health says `push_failed`. A person's reply whose push failed stands in the record as said, since the service took it: the message, their reply (`replies`) and its transition are kept, the wait it answered is settled, and the record of what was owed carries the failure. How long a send took is real time and never parts a fork from its parent.
- **A press that means to fill a form waits three real seconds** for the agent to open it with the press's `trigger_id`, as Slack's trigger lives three seconds; an agent slower than that fails the run (`FormNeverOpened`).
- **No provider authenticates** (see "Authentication is out of scope"): any credential, or none, acts, a seeded one as its account and any other as the world's default identity; Google's `/token` matches a refresh token or a service account by name and verifies no signature.
- **No fake's wire details have been verified against the real service.**
- **A rule cannot read meaning.** It counts facts between moments: a thank-you and a chase under an answered ask are both a message `in_thread`, and two messages minutes apart are close whether or not they ask the same thing. Such a rule is best `severity: review`; telling them apart is a judgement, for a check a model judges (not built) or the team's own Python.
- **The enum-comparison lint judges a field by its name, not its type** (`docs/lints.md`).
- **The store's file carries a schema version and refuses other versions;** there is no migration.
- **Bytes are kept once per world file, not across files.** A root run and its forks share every body; two root runs (two samples, two `minutehand run`s) each keep their own copy.
- **A span is placed by comparing two clocks.** Its start comes from the agent's SDK, which in the sandbox reads simulated time, while a wake's window is this machine's clock: a span's own start falls outside every window, and it is placed by the wake it arrived in. Placing spans by the sandbox's clock is not built.
- **Replay matches a body by its hash.** A timestamp, nonce, request id or signature in the query or body that is not listed in `ignore_query` or `ignore_body` makes every replay miss; a multipart or compressed body cannot have fields ignored; a body kept only in part can be matched only whole, and an answer kept only in part cannot be replayed.
- **`--capture-unknown` sends for real.** An undeclared email API is passed through in discovery mode, and the email goes out. `--capture-unknown reads` passes only GET, HEAD and OPTIONS and refuses the rest, at the cost of refusing a read sent as a POST.
- **A fork's lookups replay its parent's by default** (`in_forks: replay`): a pass-through host is answered from the parent's recording of the same call, falling back to the real host on a miss.
- **A fork is proven by its memory's digest and its playback.** A playback that answers every recorded call and sees every one made again is taken as the agent at the checkpoint; what the agent holds that never changes a call is not compared.
- **A tunnelled call is a burst of bytes, not a request.** Within one wake, two requests on one connection less than `BURST_QUIET` apart are one record (the agent sending in a later wake always starts a new one, so wakes never share a record), and requests multiplexed at once on HTTP/2 are one; an answer streamed with a pause longer than `BURST_QUIET` is two records, the second opened by the server. A burst still unanswered at the end of a run is written as far as it had gone.
- **A read of the agent's memory is kept in the log only when it finds something new.** Every read is counted in its wake (`memory_reads`); one made between two wakes is counted in the wake before it after that wake's record was written, so no `WakeRecord` holds it. The log keeps the first read of each key or prefix in a wake and each later one that finds another value: a key that changes and changes back between two polls reads as unchanged. Whether a poll falls between two writes still decides whether a read is kept, so the ids a provider derives from the log's seq can still move by one from run to run.
- **A checkpoint is taken when the agent's sandbox is idle.** Work a task of the agent's goes on doing after the sandbox read as idle (a thread woken by a later timer) belongs to the next moment; only its late writes to its memory are seen (the checkpoint is then not restorable). On a tunnel, server bytes are read as an answer by their TLS record headers alone, record by record: after a TLS 1.3 client's `Finished`, the server's ticket flight is its leading run of `application_data` records of one length (35 to 2048 bytes, at most four), and the first record that breaks it answers, in the same read or a later one. A server that sends no tickets and answers the first request on a new connection with one record that alone fits the flight looks like one that sends one ticket alone (as AWS does): the request is held as awaiting until the client sends again or closes the connection, so a checkpoint in that wake is not restorable and the burst is written then, or at the run's end, rather than when it falls quiet. An HTTP/2 server's preface and its acknowledgement of the client's still read as answering the first request on a new connection (`adapters/proxy/tunnel.py`); a sandbox whose clock Minutehand owns waits on that before it is released.
- **A booked delivery is taken only when everything its schedule delivered is deleted.** A recurring schedule whose earlier delivery the agent never deleted holds each later wake until `Booked.take_limit`.
- **`minutehand doctor` probes the agent's interpreter, not its running program.** A client built with its own proxy settings, or a non-Python agent, is not seen; curl and Node are checked by their documented `NO_PROXY` rules, not run.
- **An agent elsewhere (a container) is handed `localhost` by name,** since the proxy cannot forward to its loopback: `requests`, `urllib`, `aiohttp` and `curl` send every `*.localhost` host it declares direct. `minutehand doctor --agent-host` names each. A name given with `--no-proxy` is read the same way.
- **httpx cannot reach an IPv6 literal through any proxy** (its CONNECT omits the brackets): the proxy answers 400 saying so, and `minutehand doctor` names each declared IPv6 literal.
- **A fork's first difference from its parent is found among changes in the world only,** compared in order by actor, operation, entity, snapshot and simulated time: a fork whose agent read or searched differently and changed nothing differently reads as not diverged. Findings are paired by check and kind, so two findings of one check are matched in order.
- **Base-URL mode always reaches the real host over HTTPS,** names no IPv6 literal (`/_host/[::1]` is refused 400), and rewrites only URLs written out in full: one percent-encoded inside a query (`?redir=https%3A%2F%2F…`), one a client assembles from parts, and one in a body the proxy streamed through from a real host are left as they came. A web page's URL on a host that is also an API host with no path prefix (a SharePoint `webUrl`, Slack's workspace `url`) is rewritten too. A proxied plain-HTTP call whose own host nothing routes and whose path starts with `/_host/` is taken for a base-URL call.
- **gRPC is unary, and an extra.** A provider's gRPC methods are unary; streaming methods are not served. The gRPC servers and Google's messages need `minutehand[grpc]`, which the container image does not install: there every gRPC call is answered UNIMPLEMENTED, saying so.
- **A WebSocket connection is routed by its host alone.** Under `minutehand serve` a Socket Mode connection, which carries no credential, reaches only a world its host selects.
- **Out of scope:** browser OAuth flows, certificate-pinned clients, reading back from real providers in production, the hosted service.

## References

- `docs/lints.md`: the lints of this repo, each with its five tests.
- `docs/querying.md`: reading a run with SQL: the read model's views, how bodies are decoded, the stability guarantee, ready-made queries.
- `docs/capture.md`: hosts no provider claims, captured by declaration: the three modes, discovery, replay, forks.
- `docs/patterns/`: one page per pattern.
- `docs/ci.md`: the branches, the gate, and what CI runs.
- The adoption guide in `docs/`: how one harness moves onto Minutehand, and what it measured before.
- Reference run page: https://claude.ai/artifact/AEpfatMwhGw2rcs7D428S7
