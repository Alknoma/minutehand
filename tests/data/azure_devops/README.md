# Answers recorded from the real service

`observed/` holds what Azure DevOps Services answered on 2026-12-16, each the whole HTTP answer as
`curl -si --http1.1` printed it, less `Set-Cookie`. The requests were made with no credentials (one with a personal
access token nobody issued, `invalid_pat.http`) to a public organization that lets anonymous callers read; its name is
written here as `puborg` and its project's as `pub`. Where an answer carried content of the organization's own (a
work item's title and description, a person's display name, the project's description), the value is written
`REDACTED`; every key, every other value and every status is as answered. A 404 page is cut to its title and its
message: the rest of it is inline images and styles. Every identifier the organization itself assigned (its project, instance and deployment GUIDs, an identity's
id, the build service's descriptor rebuilt from those, `X-MSEdge-Ref`) is replaced by an invented one, the same
invented value wherever the same original appeared, so the recordings do not identify the organization.

These are answers to an anonymous caller. Where a signed-in caller would be answered otherwise (an unknown project or
a WIQL query, which an anonymous caller is redirected to sign in for), nothing is recorded, and the fake refuses
those cases by name.

| File | Request |
|---|---|
| `workitem_unknown.http` | `GET /puborg/pub/_apis/wit/workitems/999999999?api-version=7.1` |
| `workitem_unknown_no_api_version.http` | `GET /puborg/pub/_apis/wit/workitems/999999999` |
| `api_version_out_of_range.http` | `GET /puborg/pub/_apis/wit/workitems/999999999?api-version=9.9` |
| `invalid_pat.http` | `GET /puborg/pub/_apis/wit/workitems/999999999?api-version=7.1` with `Authorization: Basic` of `:notarealpat` |
| `comments_without_preview.http` | `GET /puborg/pub/_apis/wit/workItems/999999999/comments?api-version=7.1` |
| `comments_unknown_item.http` | `GET /puborg/pub/_apis/wit/workItems/999999999/comments?api-version=7.1-preview.4` |
| `batch_unknown_item.http` | `POST /puborg/pub/_apis/wit/workitemsbatch?api-version=7.1` body `{"ids":[999999999]}` |
| `wiql_get.http` | `GET /puborg/pub/_apis/wit/wiql?api-version=7.1` |
| `fields_and_expand.http` | `GET /puborg/pub/_apis/wit/workitems/2?api-version=7.1&$expand=relations&fields=System.Title` |
| `workitem_shape.http` | `GET /puborg/pub/_apis/wit/workitems/2?api-version=7.1&$expand=relations` |
| `batch_shape.http` | `POST /puborg/pub/_apis/wit/workitemsbatch?api-version=7.1` body `{"ids":[2,3],"fields":["System.Id","System.Title"]}` |
| `project_get.http` | `GET /puborg/_apis/projects/pub?api-version=7.1` |
| `iteration_nodes.http` | `GET /puborg/pub/_apis/wit/classificationnodes/iterations?api-version=7.1&$depth=1` |
| `batch_omit.http` | `POST /puborg/pub/_apis/wit/workitemsbatch?api-version=7.1` body `{"ids":[2,999999999],"fields":["System.Id"],"errorPolicy":"omit"}` |
| `type_categories.http` | `GET /puborg/pub/_apis/wit/workitemtypecategories?api-version=7.1` (a Basic project) |
| `connection_data.http` | `GET /puborg/_apis/connectionData` |
| `unknown_route.http` | `GET /puborg/pub/_apis/wit/nosuchthing?api-version=7.1` |
| `organization_unknown.http` | `GET https://dev.azure.com/zzqq-no-such-org-4711/_apis/projects?api-version=7.1` |

Every request is to `https://dev.azure.com` but the last, which names its host whole.
