# Azure DevOps Services: where the fake's behaviour comes from

Every behaviour of this fake is either Azure DevOps Services' documented behaviour, cited below, or recorded of the
real service, or refused by name. Each row names its source and the test that holds the fake to it (tests are under
`tests/providers/azure_devops/`).

## Sources

- **The descriptions.** Six api-version 7.1 OpenAPI descriptions from MicrosoftDocs/vsts-rest-api-specs at commit
  `adb28786a3e9349d5b3deb43eb2134b682c33bb2` (Core, Operations, Work Item Tracking, Work, Graph, Member Entitlement
  Management), and their `httpExamples`. The repository's own address now answers 404; the commit is Microsoft's
  build commit "Rest documents updated by build 31488444", fetched 2026-12-16 from a fork holding it unchanged:
  https://github.com/TavoElgueaLopez/vsts-rest-api-specs/tree/adb28786a3e9349d5b3deb43eb2134b682c33bb2/specification.
  Every operation of the six is committed as `tests/data/vendor_surface/azure_devops.json`, with each one's query
  parameters and body properties. Rows citing an example name its file under `specification/<area>/7.1/httpExamples/`.
- **The REST reference.** https://learn.microsoft.com/en-us/rest/api/azure/devops/?view=azure-devops-rest-7.1, one
  page per operation; and Azure Boards' pages on processes, workflows, fields and WIQL, cited row by row.
- **Recorded answers of the real service**: `tests/data/azure_devops/observed/` (see its `README.md`), what a public
  organization answered on 2026-12-16 to requests made with no credentials; `test_azure_devops_recorded.py` holds the
  fake to each.

## Coverage

Of the 205 operations in the six descriptions, 24 are served and 181 are refused by name: the app raises
`NotServed`, answered 501 in Azure DevOps' error body naming the method and the description's host and template
(`surface.UNSERVED`). A path under a claimed host that no route answers is the recorded HTML 404, and a method a route
has not got the recorded 405. For each served operation, every query parameter and body property the description
documents is either acted on or refused by name in a 501 (`Served.refuses`, `Request.UNSERVED`).
`test_azure_devops_surface.py` holds all of this to the descriptions. `_apis/connectionData`, which no description
holds, is served as recorded.

## Credentials and permissions

Authentication is out of scope (`docs/design.md`, "Authentication is out of scope"). Any credential, or none, is let
in, and a credential only says who calls: a personal access token the seed names, sent as Basic's password with any
user name (as https://learn.microsoft.com/en-us/azure/devops/organizations/accounts/use-personal-access-tokens-to-authenticate
shows it sent) or as a Bearer token, acts as its user; anything else acts as the agent's user
(`test_a_personal_access_token_acts_as_its_user_and_anything_else_as_the_agent`). No project or area permission is
held: every user sees and changes everything. Not served, so never answered: the 203 sign-in page or 401 a real
organization may give an invalid token (a public organization answered an unissued token as an anonymous caller,
`invalid_pat.http`), and every security-namespace check.

## The answers

| Claim | Class | Source | Test |
|---|---|---|---|
| An error is `{"$id", "innerException", "message", "typeName", "typeKey", "errorCode", "eventId"}`, `application/json; charset=utf-8` | observed | `tests/data/azure_devops/observed/workitem_unknown.http` | `test_a_recorded_refusal_is_answered_with_its_status_and_body` |
| A work item the organization does not hold (or holds in the recycle bin) is 404 `TF401232: Work item <id> does not exist, or you do not have permissions to read it.`, `WorkItemUnauthorizedAccessException` | observed | `tests/data/azure_devops/observed/workitem_unknown.http` | `test_a_recorded_refusal_is_answered_with_its_status_and_body`, `test_a_deleted_work_item_answers_the_recorded_404` |
| A GET without `api-version` is answered as one with 7.1 | observed | `tests/data/azure_devops/observed/workitem_unknown_no_api_version.http` | `test_a_recorded_refusal_is_answered_with_its_status_and_body` |
| A version above 7.2 is 400 `VssVersionOutOfRangeException`, naming the latest as 7.2 | observed | `tests/data/azure_devops/observed/api_version_out_of_range.http` | `test_a_recorded_refusal_is_answered_with_its_status_and_body` |
| A preview resource (comments, Graph users) asked for as `7.1` is 400 `VssInvalidPreviewVersionException`; the descriptions mark which resources are previews (`x-ms-preview`) | observed | `tests/data/azure_devops/observed/comments_without_preview.http` | `test_a_recorded_refusal_is_answered_with_its_status_and_body`, `test_graph_users_without_preview_is_the_recorded_400` |
| Comments of a work item the organization does not hold: 404 `TF401231: Work item <id> does not exist.`, `WorkItemNotFoundException` | observed | `tests/data/azure_devops/observed/comments_unknown_item.http` | `test_a_recorded_refusal_is_answered_with_its_status_and_body` |
| A batch naming a work item the organization does not hold is the same 404 as a read | observed | `tests/data/azure_devops/observed/batch_unknown_item.http` | `test_a_recorded_refusal_is_answered_with_its_status_and_body` |
| `fields` beside `$expand` on a work item read is 400 `ConflictingParametersException` | observed | `tests/data/azure_devops/observed/fields_and_expand.http` | `test_fields_beside_expand_is_the_recorded_400` |
| A method a route has not got is 405 `{"count":1,"value":{"Message":"The requested resource does not support http method '<M>'."}}` | observed | `tests/data/azure_devops/observed/wiql_get.http` | `test_a_method_a_route_has_not_got_is_the_recorded_405` |
| A path no route answers, and an organization nobody holds, is a 404 HTML page "404 - Page not found" | observed | `tests/data/azure_devops/observed/unknown_route.http`, `tests/data/azure_devops/observed/organization_unknown.http` | `test_a_path_no_route_answers_is_the_recorded_404_page`, `test_an_organization_the_world_does_not_hold_is_the_recorded_404_page` |
| A throttled call is 429 with `Retry-After` in seconds and the message `TF400733: The request has been canceled: Request was blocked due to exceeding usage of resource <resource> in namespace <namespace>.`; the page gives no exception type, so `typeName` and `typeKey` are null | documented | https://learn.microsoft.com/en-us/azure/devops/integrate/concepts/rate-limits | `test_a_rate_limit_answers_429_with_retry_after_once`, `test_a_rate_limit_declared_on_an_open_world_answers_429` |
| A work item reads `id`, `rev`, `fields`, `multilineFieldsFormat` (`System.Description: html` when the description is among the fields), `_links` (`self`, `workItemUpdates`, `workItemRevisions`, `workItemComments`, `html`, `workItemType`, `fields`) and `url`, the links under the project's id | observed | `tests/data/azure_devops/observed/workitem_shape.http` | `test_a_work_item_carries_the_recorded_keys`, `test_fields_keeps_exactly_the_fields_asked_for` |
| An identity field is an `IdentityRef`: `displayName`, `url`, `_links.avatar`, `id`, `uniqueName`, `imageUrl`, `descriptor` | observed | `tests/data/azure_devops/observed/workitem_shape.http` | `test_a_work_item_carries_the_recorded_keys` |
| `$expand=relations` on an item with no relations leaves `relations` out | observed | `tests/data/azure_devops/observed/workitem_shape.http` | `test_a_work_item_with_no_relations_has_no_relations_key` |
| A batch's items carry no `_links`, and a `url` without the project | observed | `tests/data/azure_devops/observed/batch_shape.http` | `test_a_batch_carries_the_recorded_keys` |
| A batch answers its items in the order the ids were asked, `count` and `value` | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/get-work-items-batch | `test_a_batch_answers_in_the_order_asked` |
| A batch holds at most 200 ids; more is refused by name, its answer not documented | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/get-work-items-batch | `test_a_batch_of_more_than_200_ids_is_refused_by_name` |
| Timestamps are UTC, the fraction cut without trailing zeros (`2026-12-11T11:46:36.85Z`) | observed | `tests/data/azure_devops/observed/workitem_shape.http` | `test_a_created_work_item_keeps_what_was_written_and_fills_what_azure_devops_assigns` |
| A create takes a JSON Patch of `add` operations at `POST {project}/_apis/wit/workitems/${type}`, and answers 200 with the item; Azure DevOps fills the id, `rev` 1, the created and changed dates and users, the project, area and iteration paths (the project's own name) and Priority 2 | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/create (the create example, POST__wit_workitems_create.json) | `test_a_created_work_item_keeps_what_was_written_and_fills_what_azure_devops_assigns` |
| A new item is in its type's first state | documented | https://learn.microsoft.com/en-us/azure/devops/boards/work-items/guidance/agile-process-workflow ("On creation, State defaults to the first workflow state") | `test_a_created_work_item_keeps_what_was_written_and_fills_what_azure_devops_assigns` |
| An update is a JSON Patch: `add`/`replace`/`remove` on `/fields/<ref>`, `add` on `/relations/-`, `remove` on `/relations/<n>`, `test` on `/rev`; each save is one revision, stamped `System.ChangedDate` and `System.ChangedBy`, and `Microsoft.VSTS.Common.StateChangeDate` when the state moves | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/update | `test_an_update_is_one_revision_stamped_by_the_clock_and_the_caller` |
| `project` is optional on a work item's read, update and delete, on a batch and on WIQL, and `team` on WIQL | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/update, https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/delete, https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/wiql/query-by-wiql | `test_a_batch_answers_in_the_order_asked`, `test_in_takes_a_list_of_values` |
| A delete sends the item to the recycle bin and answers 204, as the example does; `destroy=true` is refused by name | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/delete | `test_a_deleted_work_item_answers_the_recorded_404`, `test_destroy_is_refused_by_name` |
| A deleted item is found by no query | documented | https://learn.microsoft.com/en-us/azure/devops/boards/backlogs/remove-delete-work-items | `test_a_deleted_work_item_is_found_by_no_query` |
| Tags are one `System.Tags` text, `; `-separated; a seeded work item's are its ticket's labels, then its seed's `tags`, each as written | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/update ("Add a tag" example) | `test_a_seeded_work_item_reads_back_as_seeded`, `test_a_seeded_work_items_tags_are_one_field_separated_as_azure_devops_writes_them` |
| A link is read from both ends: Hierarchy-Reverse/Forward, Dependency-Reverse/Forward, Duplicate-Forward/Reverse (Duplicate, Duplicate Of), Related; `System.Parent` names the Hierarchy-Reverse end | documented | https://learn.microsoft.com/en-us/azure/devops/boards/queries/link-type-reference | `test_a_link_reads_from_both_ends_and_names_the_parent`, `test_a_duplicate_link_reads_duplicate_of_from_its_other_end` |
| A relation is `rel`, `url`, `attributes` (`isLocked`, `comment`) | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/update ("Add a link" example) | `test_a_relation_added_by_patch_is_kept_with_its_comment` |
| `System.CommentCount` is the number of the item's comments | observed | `tests/data/azure_devops/observed/workitem_shape.http` | `test_a_seeded_work_item_reads_back_as_seeded` |
| Comments: `POST` answers 200 with the comment; the list is newest first unless `order=asc`, `$top` pages it with a `continuationToken` and `nextPage`; `ids` keeps those; a comment reads `workItemId`, `id`, `version`, `text`, `createdBy`, `createdDate`, `modifiedBy`, `modifiedDate`, `isDeleted`, `url` (the examples spell the id `commentId`; the `Comment` definition names it `id`, which is kept) | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/comments/get-comments, https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/comments/add-comment | `test_comments_list_newest_first_and_a_new_one_is_stamped_and_kept_verbatim`, `test_comments_page_with_top_and_a_continuation_token` |
| A list answer is `{"count", "value"}` | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/core/projects/list (Projects_List's example) | `test_projects_list_with_their_references_and_page_by_top_and_skip` |
| A project reads `id`, `name`, `description`, `url`, `state` (`wellFormed`), `revision`, `_links` (`self`, `collection`, `web`), `visibility`, `defaultTeam`, `lastUpdateTime`; `includeCapabilities` adds `capabilities` | observed | `tests/data/azure_devops/observed/project_get.http` | `test_a_project_carries_the_recorded_keys`, `test_a_project_reads_by_name_or_id_with_its_default_team_and_process_when_asked` |
| A project is read by its id or its name | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/core/projects/get ("projectId: The project ID or project name") | `test_a_project_reads_by_name_or_id_with_its_default_team_and_process_when_asked` |
| Creating a project answers 202 with the operation's `id`, `status` `queued` and `url`; the operation reads `succeeded` once it has finished, here at once | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/core/projects/create, https://learn.microsoft.com/en-us/rest/api/azure/devops/operations/operations/get | `test_a_project_created_is_an_operation_and_its_capabilities_are_kept` |
| Scrum's `templateTypeId` is `6b724908-ef14-45cf-84f8-768b5384da45` | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/core/projects/create (POST__projects.json) | `test_a_project_reads_by_name_or_id_with_its_default_team_and_process_when_asked` |
| A user is a member of a project only once added to it, and adding them puts them in its default team; a seeded project's `members` are those added (every user when it names none), and the agent always | documented | https://learn.microsoft.com/en-us/azure/devops/organizations/security/add-users-team-project | `test_a_projects_default_team_holds_the_users_added_to_it_and_the_agent` |
| Target Date (`Microsoft.VSTS.Scheduling.TargetDate`) is a DateTime field (its date fields table); the moment a seed writes into it is the seed's convention (README) | documented | https://learn.microsoft.com/en-us/azure/devops/boards/queries/query-by-date-or-current-iteration | `test_a_target_date_seeded_as_a_delay_is_midnight_utc_of_that_day`, `test_a_seeded_work_item_with_both_target_date_and_target_after_is_refused` |
| A project's default team is `<project> Team`, "The default project team." | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/core/teams/get-teams (GET__projects__projectId__teams.json) | `test_teams_and_their_members_say_who_administers` |
| A team reads `id`, `name`, `url`, `description`, `identityUrl`; a member `isTeamAdmin` and an `identity` of `id`, `displayName`, `uniqueName`, `url`, `imageUrl` | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/core/teams/get-team-members-with-extended-properties (GET__projects__projectId__teams__teamId__members4.1_.json) | `test_teams_and_their_members_say_who_administers` |
| The Agile process's Bug, Epic, Feature, Task, User Story and Issue carry the reference names, colors, states and `transitions` the Agile example lists | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-item-types/list (GET__wit_workItemTypes.json) | `test_the_agile_process_types_carry_the_documented_states_colors_and_transitions` |
| A state reads `name`, `color`, `category`: New b2b2b2 Proposed, Active 007acc InProgress, Resolved ff9d00 Resolved, Closed 339933 Completed; a state no page gives a color for has none | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-item-type-states/list (GET__workitem_type_states.json) | `test_the_agile_process_types_carry_the_documented_states_colors_and_transitions` |
| Removed is in the Removed category; Scrum's New and Approved are Proposed, Committed In Progress, Done Completed; Basic's To Do, Doing, Done are Proposed, In Progress, Completed | documented | https://learn.microsoft.com/en-us/azure/devops/boards/work-items/workflow-and-state-categories | `test_the_basic_process_is_to_do_doing_done_any_to_any` |
| Scrum's Product Backlog Item and Bug are New, Approved, Committed, Done, Removed | documented | https://learn.microsoft.com/en-us/azure/devops/boards/work-items/guidance/scrum-process-workflow | `test_a_project_created_is_an_operation_and_its_capabilities_are_kept` |
| Basic's Epic, Issue and Task are To Do, Doing, Done | documented | https://learn.microsoft.com/en-us/azure/devops/boards/work-items/guidance/choose-process | `test_the_basic_process_is_to_do_doing_done_any_to_any` |
| A process with no documented transition map moves any state to any other | documented | https://learn.microsoft.com/en-us/azure/devops/boards/work-items/guidance/choose-process ("The default workflows in Azure DevOps support any-state-to-any-state transitions") | `test_any_state_moves_to_any_other_in_the_scrum_process` |
| A move the Agile type's documented transitions do not offer is refused by name (the rule error is not recorded) | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-item-types/list (GET__wit_workItemTypes.json) | `test_a_move_the_agile_workflow_does_not_offer_is_refused_and_changes_nothing` |
| User Story and Bug (Agile) are sized by Story Points, `Microsoft.VSTS.Scheduling.StoryPoints`; Product Backlog Item and Bug (Scrum) by Effort, `Microsoft.VSTS.Scheduling.Effort`; a Task holds Remaining Work, `Microsoft.VSTS.Scheduling.RemainingWork`, in hours | documented | https://learn.microsoft.com/en-us/azure/devops/boards/queries/query-numeric | `test_a_type_lists_the_fields_it_holds_and_sizes_by_its_process`, `test_work_is_held_by_its_unfinished_predecessors_and_its_remaining_work_is_left` |
| Priority is 1 to 4 | documented | https://learn.microsoft.com/en-us/azure/devops/boards/queries/planning-ranking-priorities | `test_a_seeded_work_item_reads_back_as_seeded` |
| Title is the one field every type requires (`alwaysRequired`) | documented | https://learn.microsoft.com/en-us/azure/devops/boards/work-items/guidance/agile-process-workflow ("Title is the only universally required field") | `test_a_type_lists_the_fields_it_holds_and_sizes_by_its_process` |
| Fields are named by the reference and friendly names of the field index | documented | https://learn.microsoft.com/en-us/azure/devops/boards/work-items/guidance/work-item-field | `test_keywords_and_field_names_are_read_in_any_case` |
| Iteration nodes: the root is named for the project at `\<project>\Iteration`, each child at `\<project>\Iteration\<name>`, with `id`, `identifier`, `name`, `structureType`, `hasChildren`, `path`, `url`, the root `_links` and `children` to `$depth` | observed | `tests/data/azure_devops/observed/iteration_nodes.http` | `test_iteration_nodes_carry_the_recorded_keys_and_paths` |
| An iteration's dates are date-only, midnight UTC; a team's iteration carries `timeFrame` past, current or future, and `$timeframe=current` keeps the current one | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/work/iterations/list (`TeamIterationAttributes`) | `test_iterations_carry_midnight_dates_and_the_team_keeps_its_own_with_their_time_frame` |
| A Graph user reads `subjectKind`, `metaType` (member or guest), `domain`, `principalName`, `mailAddress`, `origin`, `originId`, `displayName`, `_links`, `url`, `descriptor`, its descriptor `aad.` and its id in base64 | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/graph/users/list (GetAllUsers.json) | `test_graph_users_and_entitlements_say_member_or_guest_and_access_level` |
| A user entitlement reads `id`, `user`, `accessLevel` (`licensingSource`, `accountLicenseType`, `licenseDisplayName`, `status`…), `projectEntitlements`, `extensions`, `groupAssignments`; the list `items` and `totalCount` | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/memberentitlementmanagement/user-entitlements/get (GET__memberEntitlementManagement_UserEntitlementById.json) | `test_graph_users_and_entitlements_say_member_or_guest_and_access_level` |
| Access levels display as Stakeholder, Basic (`express`) and Basic + Test Plans (`advanced`) | documented | https://learn.microsoft.com/en-us/azure/devops/organizations/security/access-levels | `test_graph_users_and_entitlements_say_member_or_guest_and_access_level` |
| A disabled user's entitlement reads `status: disabled` | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/memberentitlementmanagement/user-entitlements/get (`AccessLevel.status`) | `test_disabling_a_persons_access_reads_disabled_and_enabling_it_reads_active` |
| `connectionData` names who calls: `authenticatedUser` and `authorizedUser` (`id`, `descriptor`, `providerDisplayName`, `isActive`, `properties.Account`, `resourceVersion`), `instanceId`, `deploymentType` `hosted` | observed | `tests/data/azure_devops/observed/connection_data.http` | `test_connection_data_carries_the_recorded_keys_of_who_calls` |

## WIQL (`wiql.py`, `search.py`)

| Claim | Class | Source | Test |
|---|---|---|---|
| `SELECT <fields> FROM WorkItems [WHERE …] [ORDER BY <field> [ASC\|DESC], …]`; keywords and field names in any case; fields bracketed or bare | documented | https://learn.microsoft.com/en-us/azure/devops/boards/queries/wiql-syntax | `test_keywords_and_field_names_are_read_in_any_case` |
| The answer is `queryType` flat, `queryResultType` workItem, `asOf`, `columns`, `sortColumns` and `workItems` of `id` and `url`, ids only whatever is selected | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/wiql/query-by-wiql | `test_a_flat_query_answers_its_ids_columns_and_sort_as_the_example_shows` |
| `=`, `<>`, `IN`, `NOT IN`, `CONTAINS`, `NOT CONTAINS` on text and identities; `UNDER`, `NOT UNDER` on paths; `>`, `<`, `>=`, `<=` on numbers; `CONTAINS WORDS` on Title and Description, with a trailing `*`; an operator a type does not take is refused by name | documented | https://learn.microsoft.com/en-us/azure/devops/boards/queries/query-operators-variables | `test_in_takes_a_list_of_values`, `test_contains_matches_part_of_a_title`, `test_contains_words_matches_a_phrase_and_a_trailing_wildcard`, `test_under_finds_an_iteration_subtree_and_numbers_compare` |
| An identity is named as `Name <mail>` | documented | https://learn.microsoft.com/en-us/azure/devops/boards/queries/wiql-syntax | `test_an_identity_is_named_as_name_and_mail` |
| `= ''` finds the empty field | documented | https://learn.microsoft.com/en-us/azure/devops/boards/queries/query-numeric ("Query for undefined field values") | `test_a_blank_value_finds_the_empty_field` |
| Tags `CONTAINS` finds a tag holding the text | documented | https://learn.microsoft.com/en-us/azure/devops/boards/queries/query-operators-variables | `test_tags_contain_a_tag` |
| `@project` is the project the URL names | documented | https://learn.microsoft.com/en-us/azure/devops/boards/queries/wiql-syntax | `test_project_needs_a_project_in_the_url_is_refused_otherwise` |
| `$top` keeps the first results | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/wiql/query-by-wiql | `test_top_keeps_the_first_of_the_ordered_answer` |
| A query longer than 32K characters, and a `CONTAINS WORDS` phrase over 100, are refused by name: the limits are documented, their answers are not | documented | https://learn.microsoft.com/en-us/azure/devops/boards/queries/wiql-syntax | `test_a_query_past_a_documented_limit_is_refused_by_name` |
| Refused by name, the pages leaving the answer unsaid: a text comparison whose answer changes with letter case; an empty field under a negated or ordering operator, or sorted; more than one result with no `ORDER BY`, or two results every `ORDER BY` field holds equal (the page: "The sorting preferences of the SQL server on the data tier determine the default sort order"); a `DateTime` clause (its literal is read in the caller's locale) | documented | https://learn.microsoft.com/en-us/azure/devops/boards/queries/wiql-syntax | `test_a_query_whose_answer_no_page_documents_is_refused` |
| Refused by name, documented and not served: `FROM WorkItemLinks`, `ASOF`, `MODE`, `EVER`, `IN GROUP`, a field compared to a field, every macro but `@project`, `timePrecision`; a query this reader cannot parse, whose answer is not recorded | documented | https://learn.microsoft.com/en-us/azure/devops/boards/queries/wiql-syntax | `test_wiql_the_fake_does_not_serve_is_refused_by_name`, `test_time_precision_is_refused_by_name` |

## People's transitions (`docs/design-transitions.md`)

| Claim | Class | Source | Test |
|---|---|---|---|
| A person moves an item to a state its workflow offers through the same code as `PATCH …/workitems/{id}`, as themselves; its comment is added as `POST …/comments` adds one | documented | https://learn.microsoft.com/en-us/rest/api/azure/devops/wit/work-items/update | `test_a_persons_move_is_a_revision_by_them_with_its_comment` |
| Work waits on its assignee until its state is in the Completed or Removed category, due on its Target Date (`Microsoft.VSTS.Scheduling.TargetDate`), ranked by Priority | documented | https://learn.microsoft.com/en-us/azure/devops/boards/work-items/workflow-and-state-categories | `test_what_waits_on_a_person_is_their_unfinished_work_due_and_ranked_by_priority` |
| Work is held by each predecessor (a Dependency link) not yet Completed or Removed, and what is left of it is its Remaining Work | documented | https://learn.microsoft.com/en-us/azure/devops/boards/queries/link-type-reference | `test_work_is_held_by_its_unfinished_predecessors_and_its_remaining_work_is_left` |

## Values Azure DevOps assigns that this fake fills with its own

Ids are Minutehand's: a work item's is an integer unique in the organization (`state.py`), a comment's likewise; a
user's, project's, team's and node's are GUIDs derived from what each is; the processes other than Scrum take
GUIDs derived from the organization (the seed may name them, `AzureDevOpsSeed.process_ids`). Clients must not parse
them. `System.Reason` is not written: no page gives the reason for each move of each type.

## Orders no page documents

No page says in what order these lists are answered: projects (by when each was made, then by name), teams and
Graph users and user entitlements (by name). The fake answers in those orders; a client must not rely on them.
