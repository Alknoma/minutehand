# Resend: where each behaviour comes from

**Documented** means Resend's public reference says so (linked). **Observed** means it rests on Resend's
machine-readable description of its API (https://github.com/resend/resend-openapi, `resend.yaml`, info.version 1.5.1,
committed byte for byte as `tests/data/resend/resend_openapi.yaml`), read or exercised in the tests. Where the
reference is silent, the call is refused 501, naming what is not served.

Tests are in `tests/providers/resend/`: `test_resend.py` (R) and `test_resend_coverage.py` (C); the conformance
driver is `tests/conformance/drivers/resend.py` (D).

**Authentication is out of scope (`docs/design.md`, "Authentication is out of scope").** No API key is read: any
`Authorization`, or none, is answered. A world is chosen by the key it claims (`claims.tokens`), as for every
provider. Resend's key errors (`missing_api_key`, `restricted_api_key`, `suspended_api_key`, an invalid key's
`validation_error`) and its `User-Agent` requirement are therefore never answered.

## The surface

| Claim | Class | Test | Source |
|---|---|---|---|
| The API is at `https://api.resend.com`, JSON both ways | documented | R every test | https://resend.com/docs/api-reference/introduction |
| `POST /emails`, `GET /emails` and `GET /emails/{email_id}` are served; every other operation of the description answers 501 naming its method and path, `/emails/batch`, `/emails/receiving` and `/emails/metrics` included (they are operations of their own, never an email id) | observed | C `test_every_other_operation_is_refused_by_name`; R `test_what_is_not_served_is_refused_by_name_501` | `tests/data/resend/resend_openapi.yaml` |
| An error body is `statusCode`, `name`, `message`: the fields every error schema of the description shares | observed | R `test_a_send_missing_a_required_field_is_missing_required_field_422` | `tests/data/resend/resend_openapi.yaml` (`ResourceInUseError` and the other error schemas) |
| Each error's name, status and message are the errors page's, word for word | documented | R the refusal tests | https://resend.com/docs/api-reference/errors |

## Sending

| Claim | Class | Test | Source |
|---|---|---|---|
| `from`, `to` and `subject` are required; a send missing one is 422 `missing_required_field` | documented | R `test_a_send_missing_a_required_field_is_missing_required_field_422` | `SendEmailRequest.required`; https://resend.com/docs/api-reference/errors |
| `to`, `cc`, `bcc` and `reply_to` take a string or an array of strings; a field of another type is 400 `validation_error` | documented | R the same | https://resend.com/docs/api-reference/emails/send-email; https://resend.com/docs/api-reference/errors |
| More than 50 recipients in `to` is 400 `validation_error` ("Max 50") | documented | R the same | https://resend.com/docs/api-reference/emails/send-email (`maxItems: 50`) |
| A tag's name and value hold only ASCII letters, digits, `_` and `-`, at most 256 characters; another is 400 `validation_error` | documented | R `test_an_attachment_with_neither_content_nor_path_is_invalid_attachment_422` | https://resend.com/docs/api-reference/emails/send-email |
| An attachment with neither `content` nor `path` is 422 `invalid_attachment` | documented | R the same | https://resend.com/docs/api-reference/errors |
| A `template` with `html` or `text` is 400 `validation_error` | documented | — | https://resend.com/docs/api-reference/emails/send-email ("you cannot send html, text, or react in the payload") |
| An accepted send answers 200 with `{"id": ...}` | documented | R `test_an_email_is_accepted_with_its_id_kept_by_the_world_and_read_back` | https://resend.com/docs/api-reference/emails/send-email; `SendEmailResponse` |
| An `Idempotency-Key` of 1 to 256 characters: the same key within 24 hours answers the first email's id without sending again; with another body, 409 `invalid_idempotent_request` | documented | R `test_an_idempotency_key_sends_once_and_refuses_another_body_409`, `test_a_key_older_than_24_hours_sends_again` | https://resend.com/docs/dashboard/emails/idempotency-keys; https://resend.com/docs/api-reference/errors |
| A key outside 1 to 256 characters is 400 `invalid_idempotency_key` | documented | R `test_an_idempotency_key_sends_once_and_refuses_another_body_409` | https://resend.com/docs/api-reference/errors |

## Reading back

| Claim | Class | Test | Source |
|---|---|---|---|
| `GET /emails/{email_id}` answers the `Email`: `object` "email", `id`, `to` (a list), `from`, `created_at`, `subject`, `html`, `text`, `bcc`, `cc`, `reply_to`, `last_event`, `scheduled_at`, `tags` | observed | R `test_an_email_is_accepted_with_its_id_kept_by_the_world_and_read_back` | `tests/data/resend/resend_openapi.yaml` (`Email`) |
| `created_at` is written as the description writes it, `2023-04-03 22:13:42.674981+00`, on the run's clock | observed | R the same; D `stamp` | `tests/data/resend/resend_openapi.yaml` (`Email.created_at` example) |
| `last_event` of an accepted send is `sent` ("Occurs whenever the API request was successful. Resend will attempt to deliver the message to the recipient's mail server."), `scheduled` when `scheduled_at` was given ("Occurs whenever the email is scheduled to be sent.") | documented | R the same | https://resend.com/docs/dashboard/webhooks/event-types; `Email.last_event` enum |
| `GET /emails` answers `{"object": "list", "has_more": false, "data": [...]}`, each item a `ListEmailsItem` | observed | D `observe` | `tests/data/resend/resend_openapi.yaml` (`ListEmailsResponse`, `ListEmailsItem`) |
| An email id the world never sent is 404 `not_found`, with the errors page's one `not_found` message | documented | — | https://resend.com/docs/api-reference/errors |

## Choices the reference leaves open

These are Minutehand's, said here so no answer rests on them unseen.

- **An email's id** is a UUID, as Resend's are; it is drawn from the log's position and the body, so a replay sends the same ids.
- **`GET /emails` is answered whole, newest first.** Resend documents `limit`, `after` and `before` but not the
  list's order or its default page size, so a request with any of them answers 501 naming them.
- **`message_id` is null**: a world sends no mail, so no Message-ID header was ever written.

## What it does not do

- **A field the description does not name**, sending with a **`template`** (a resource of the account) or a
  **`topic_id`** (a topic and its contacts): 501, naming it. What Resend does with an unknown field is not documented.
- **Delivery.** No email reaches a mailbox: the world keeps every email accepted (RECORD entities, resource
  "email", under the parent `emails`), and a test reads what a person would have received from there.
- **Rate limits and quotas** (`rate_limit_exceeded`, `daily_quota_exceeded`, `monthly_quota_exceeded`) are never answered.
