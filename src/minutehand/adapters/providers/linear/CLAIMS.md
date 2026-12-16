# Linear: where each behaviour comes from

Each row is a fact about how Linear answers that this provider keeps, the test that pins it, and its source:
**documented** (Linear's developer pages, or the description its published schema gives the field; linked), or
**observed** (a public recording of api.linear.app holding the real answer; linked). A case no page, schema description
or recording gives Linear's answer to is not answered: it raises the shared not-served refusal (501, naming the case
and saying Linear's answer to it is not documented), as every root field, field, argument and input key this provider
does not serve does.
Paths are under `tests/providers/linear/`; `claims` is `test_linear_vendor_claims.py`, `fidelity` is
`test_linear_fidelity.py`, `surface` is `test_linear_surface.py`, `work` is `test_linear_work.py`.

The surface is Linear's published schema, `packages/sdk/src/schema.graphql` in https://github.com/linear/linear at
`c63e12e087dbdb34deb75bda112d2afbea0e94fe` (2026-12-09), the schema Apollo Studio serves at
https://studio.apollographql.com/public/Linear-API/variant/current/schema/reference. `surface.py` holds its 167 query
and 351 mutation root fields, and every field of each type this provider answers: 20 query and 10 mutation root fields
are served, the other 488 raise the shared not-served refusal naming them (`surface`). "The schema" below is that file;
a field's description there is Linear's documentation of it.

The observed rows cite brekkylab/backlot's issues, each a measurement of api.linear.app with a personal API key on the
date it gives, request by request, beside the answer the real service gave.

## Credentials

Authentication is out of scope (`docs/design.md`, "Authentication is out of scope"). What Linear would refuse, and this
stack does not test, follows. Linear answers a request with no key, an unknown key, or a key under the wrong scheme 401
`{"errors":[{"message":"Authentication required, not authenticated","extensions":{"type":"authentication error",
"code":"AUTHENTICATION_ERROR","statusCode":401,"userError":true,"userPresentableMessage":"You need to authenticate to
access this operation.","meta":{},"http":{"status":401}}}]}` (https://github.com/brekkylab/backlot/issues/372, section
3); this provider answers it. A key the scenario seeded (`LinearSeed.keys`, or a `SignIn` for `linear`) acts as its
user, sent bare or after `Bearer`; any other key, or none, acts as the agent. Under `minutehand serve`, the bare
header is the credential a world is found by (`Manifest.bare_authorization`, `tests/serve/test_linear_keys.py`). No scope, role, team privacy or plan is
enforced.

## Kept

| Claim | Class | Pinned by | Source |
|---|---|---|---|
| The API is one GraphQL endpoint, `POST https://api.linear.app/graphql`; `/graphql/` and `/GRAPHQL` are served as it | documented | every test; `fidelity::test_another_path_or_method_is_refused` | https://linear.app/developers/graphql, https://github.com/brekkylab/backlot/issues/372 |
| A personal API key is sent as `Authorization: <API_KEY>`, an OAuth token as `Authorization: Bearer <ACCESS_TOKEN>`; a seeded key acts as its user either way | documented | `claims::test_a_seeded_key_acts_as_its_user_sent_bare_or_after_bearer` | https://linear.app/developers/graphql |
| Every answer is `application/json; charset=utf-8`, compact, ending in a newline | observed | `claims::test_every_answer_is_json_in_utf8_ending_in_a_newline` | https://github.com/brekkylab/backlot/issues/372 |
| A Float holding a whole number (`number`, `priority`, `position`) is written as a JSON integer | observed | `claims::test_a_float_holding_a_whole_number_is_written_as_an_integer` | https://github.com/brekkylab/backlot/issues/981 |
| An empty body is 400 "POST body missing, invalid Content-Type, or JSON object has no keys.", a JSON array "Operation batching disabled.", a query that is not a string "GraphQL queries must be strings." (each `code: BAD_REQUEST`), a missing or empty query "GraphQL operations must contain a non-empty `query` or a `persistedQuery` extension." (`INVALID_INPUT`, `type: "invalid input"`); variables or an operationName of the wrong JSON type are refused in Apollo's words; each error carries `extensions.http`, `code`, `type` and `userError` | observed | `claims::test_an_empty_body_a_batch_and_a_missing_query_are_refused_in_apollos_words` | https://github.com/brekkylab/backlot/issues/372 |
| `{` is 400 "Syntax Error: Expected Name, found <EOF>." with `code: GRAPHQL_PARSE_FAILED` and its location | observed | `claims::test_a_document_ending_where_a_name_is_expected_is_the_parse_error` | https://github.com/brekkylab/backlot/issues/372 |
| A field the type does not have is 400 `Cannot query field "x" on type "T".`, `code: GRAPHQL_VALIDATION_FAILED`, `type: "graphql error"`, `userError: true`, with its location; nothing runs | observed | `surface::test_a_field_linears_schema_does_not_have_is_its_validation_error` | https://github.com/brekkylab/backlot/issues/372 |
| A declared variable no field uses is 400 `Variable "$n" is never used.`, `GRAPHQL_VALIDATION_FAILED` | observed | `claims::test_a_declared_variable_no_field_uses_is_refused_never_used` | https://github.com/brekkylab/backlot/issues/372 |
| A named fragment's spread is the inline fragment it names; `operationName` chooses among the document's operations | documented | `claims::test_named_fragments_and_a_chosen_operation_are_answered` | https://spec.graphql.org/October2021/#sec-Fragments |
| `issue(id:)` takes a UUID or an identifier such as `ENG-123`; an upper-case UUID resolves as its lower-case one does, on `issue`, `team`, `user` and `workflowState` | documented | `claims::test_an_issue_is_found_by_its_uuid_its_identifier_and_its_uuid_upper_cased` | `Query.issue` in the schema, https://linear.app/developers/graphql, https://github.com/brekkylab/backlot/issues/1530 |
| `issue`, `team` and `user` naming nothing answer 200 with `data: null` and one error: "Entity not found: Issue" (`Team`, `User`), `path`, `locations`, `extensions` `{type: "invalid input", code: "INPUT_ERROR", statusCode: 400, userError: true, userPresentableMessage: "Could not find referenced Issue."}`, errors before data | observed | `claims::test_an_issue_a_team_and_a_user_naming_nothing_are_entity_not_found_with_data_null` | https://github.com/brekkylab/backlot/issues/372, https://github.com/brekkylab/backlot/issues/923 |
| `user(id: "me")` is the caller | documented | `claims::test_user_me_is_the_caller` | https://linear.app/developers/rate-limiting |
| A user's `title` is their job title and `app` says whether the account "represents an installed application rather than a person": a seeded person's title, and true for a seeded bot | documented | `claims::test_a_users_title_and_whether_it_is_an_app_are_as_seeded` | `User.title`, `User.app` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| A user's `displayName` is their email's local part where the seed gives none | observed | `claims::test_a_display_name_is_the_email_local_part_unless_the_seed_gives_one` | https://github.com/brekkylab/backlot/issues/569 |
| Connections page Relay-style: 50 by default, `first` after a cursor newest first, `last` before one oldest first and served last one first; a cursor is the node's id; `startCursor`/`endCursor` are the ids of the first and last node served; the flag for the other direction is false | documented | `claims::test_a_page_is_newest_first_and_a_last_page_is_served_last_one_first` | https://linear.app/developers/pagination, `Query.issues.orderBy` in the schema, https://github.com/brekkylab/backlot/issues/471, https://github.com/brekkylab/backlot/issues/914, https://github.com/brekkylab/backlot/issues/370 |
| On a root connection, `first`/`last` outside 1 to 250, a cursor that is not one, a cursor with no size to page by, and `first` beside `last` or `before` are "Argument Validation Error", `code: INVALID_INPUT`, the constraints in `validationErrors`, `userPresentableMessage` the first constraint with a full stop, `data: null` | observed | `claims::test_a_page_size_outside_1_to_250_is_refused_as_an_argument_validation_error`, `claims::test_a_cursor_alone_or_first_with_last_is_refused_naming_each_constraint` | https://github.com/brekkylab/backlot/issues/370 |
| An `eq` on an id filter that is not a UUID is "Argument Validation Error" with `{"isUuid":"eq must be a UUID"}` nested under each level it sits at, and no presentable message | observed | `claims::test_an_id_filter_that_is_no_uuid_is_refused_at_each_level_it_sits_at` | https://github.com/brekkylab/backlot/issues/370 |
| A root field's arguments are refused before any root field's lookup answers | observed | `claims::test_a_refused_argument_answers_ahead_of_any_lookup` | https://github.com/brekkylab/backlot/issues/1067 |
| An argument bound to a variable the request does not supply has no value: it is not asked for, so one this provider does not serve is refused only when its variable carries a value | documented | `claims::test_an_argument_bound_to_a_variable_not_supplied_has_no_value` | https://spec.graphql.org/October2021/#sec-Coercing-Field-Arguments ("if hasValue is false ... no entry in coercedValues") |
| `issues(sort: [{ dueDate: { order: Ascending\|Descending, nulls: first\|last } }])` orders issues by due date, undated ones first or last as `nulls` says | documented | `claims::test_issues_sort_by_due_date_with_undated_ones_where_nulls_says` | `IssueSortInput.dueDate`, `DueDateSort.order`, `DueDateSort.nulls` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| A filter's conditions all hold; `and` lists more, `or` alternatives of which one holds while the rest of its level still holds, and an empty `or` adds nothing | documented | `claims::test_or_takes_alternatives_while_the_other_conditions_still_hold` | https://linear.app/developers/filtering, `IssueFilter.or` in the schema |
| `contains`, `startsWith`, `endsWith` and `eq` match the operand as written; the `IgnoreCase` operators fold case | observed | `claims::test_a_string_operator_matches_the_case_as_written_unless_it_ignores_case` | https://github.com/brekkylab/backlot/issues/1529 |
| A labels condition given directly matches when some label does, `every` when all do; an empty label list passes only a filter made of exclusions | documented | `claims::test_a_label_filter_matches_when_some_label_does_or_every_label_does` | https://linear.app/developers/filtering, `IssueLabelCollectionFilter.some` and `.every` in the schema |
| A date condition may be an ISO 8601 duration from now (`P1W`, `-P1D`) | documented | `claims::test_a_date_condition_may_be_a_duration_from_now` | https://linear.app/developers/filtering, `DateTime` and `DateTimeOrDuration` in the schema |
| `isMe: { eq: true }` on a user filter is the caller | documented | `claims::test_is_me_filters_by_the_caller` | `NullableUserFilter.isMe` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| An issue made with no `stateId` is in its team's first Backlog state, or its triage state where triage is on and the caller is no member of the team | documented | `claims::test_a_created_issue_is_numbered_in_its_team_and_starts_in_its_first_backlog_state`, `claims::test_an_issue_a_non_member_makes_in_a_triage_team_starts_in_triage` | https://linear.app/developers/graphql, `Team.triageEnabled` in the schema |
| A new issue's `number` is the next in its team and its `identifier` the team key and that number; `priorityLabel` names the priority (0 No priority, 1 Urgent, 2 High, 3 Medium, 4 Low) | documented | `claims::test_a_created_issue_is_numbered_in_its_team_and_starts_in_its_first_backlog_state` | `Issue.number`, `Issue.identifier`, `Issue.priority`, `Issue.priorityLabel` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| An issue's `url` is `https://linear.app/<urlKey>/issue/<identifier>/<title slug>`, the slug lower-case with every run of other characters one `-` | documented | `claims::test_a_created_issue_is_numbered_in_its_team_and_starts_in_its_first_backlog_state` | https://linear.app/developers/graphql ("https://linear.app/yourworkspaceurl/issue/LIN-123/some-issue"), https://github.com/brekkylab/backlot/issues/569 |
| An update keeps what it omits, replaces `labelIds`, adds and removes with `addedLabelIds`/`removedLabelIds`, and clears a nullable field sent as null | documented | `claims::test_an_update_keeps_what_it_omits_and_clears_what_it_sends_as_null` | `Mutation.issueUpdate` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| `startedAt` is set as the issue enters a started state and cleared back in triage, backlog or unstarted; `completedAt` set entering completed, null otherwise; `canceledAt` set entering canceled or duplicate, cleared leaving them | documented | `claims::test_moving_an_issue_keeps_the_times_of_the_categories_it_enters` | `Issue.startedAt`, `Issue.completedAt`, `Issue.canceledAt` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| `issueAddLabel` keeps the issue's other labels and takes a label available to its team (the workspace's or the team's); `issueRemoveLabel` removes one | documented | `claims::test_a_label_is_added_and_removed_keeping_the_others` | `Mutation.issueAddLabel`, `Mutation.issueRemoveLabel` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| `issueDelete` moves the issue and its unarchived sub-issues to the trash (`trashed: true`, archived), gone from its team as a delete is; listings leave it out unless `includeArchived`; `issue(id:)` still answers it; `Team.issueCount` counts live issues | documented | `claims::test_a_deleted_issue_goes_to_the_trash_with_its_sub_issues_and_is_still_read_by_id` | `Mutation.issueDelete`, `Issue.trashed`, `Query.issue`, `Query.issues`, `Team.issueCount` in the schema, https://github.com/brekkylab/backlot/issues/568 |
| A comment is the caller's, its body Markdown as sent, on the issue named by UUID or identifier, a reply under `parentId` | documented | `claims::test_a_comment_is_written_by_the_caller_as_sent`, `fidelity::test_what_the_agent_writes_comes_back_as_it_was_sent` | `Mutation.commentCreate`, `Comment.user`, `Comment.body` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| `issueRelationCreate` reuses an identical relation and replaces a conflicting one between the pair; `relations` are those whose source is the issue, `inverseRelations` those whose target it is | documented | `claims::test_a_relation_reuses_an_identical_one_and_replaces_a_conflicting_one` | `Mutation.issueRelationCreate`, `Issue.relations`, `Issue.inverseRelations` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| `teamCreate` makes a team with the statuses Backlog, Todo, In Progress, Done and Canceled in the Backlog, Unstarted, Started, Completed and Canceled categories, and its maker a member | documented | `claims::test_a_created_team_has_the_default_statuses_and_its_maker_as_a_member` | `Mutation.teamCreate` in the schema, https://linear.app/docs/configuring-workflows |
| `issueLabelCreate` makes a label of the team `teamId` names, or of the workspace with none, its words as sent | documented | `claims::test_a_label_is_made_for_a_team_or_the_workspace` | `Mutation.issueLabelCreate`, `IssueLabel.organization` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| A label group (`isGroup`) holds child labels (`children`); a child names its group (`parent`, null outside one); `groupType` is `singleSelect` or `multiSelect`, null for a regular label and for a group with no explicit type | documented | `claims::test_a_label_group_holds_its_child_labels` | `IssueLabel.isGroup`, `.children`, `.parent`, `.groupType` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| Issues filter by a label's group (`labels: { parent: ... }`), and labels by their group and by `isGroup` | documented | `claims::test_issues_are_filtered_by_a_labels_group_and_labels_by_theirs` | `IssueLabelFilter.parent`, `IssueLabelFilter.isGroup`, `IssueLabelCollectionFilter.parent` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| An issue carries at most one label of a single-select group (a group with no explicit type is single-select); a second, on create, update or `issueAddLabel`, is refused by name since the API's answer to it is not documented | documented | `claims::test_a_second_label_of_a_single_select_group_is_refused` | "labels within groups are exclusive, so when applying labels to issues only one label from each group may be applied", https://linear.app/changelog/2022-11-10-label-groups; `IssueLabel.groupType` in the schema |
| A multi-select group's labels may sit together on one issue | documented | `claims::test_a_multi_select_group_takes_several_labels_on_one_issue` | `IssueLabel.groupType` ("multiSelect permits several") in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| A group is never applied to an issue; doing so is refused by name, its words not documented | documented | `claims::test_a_label_group_applied_to_an_issue_is_refused` | `IssueLabel.isGroup` ("Groups cannot be applied directly to issues") in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| `issueLabelCreate` makes a group with `isGroup` and a child with `parentId` naming a group; a group inside a group, and a `parentId` naming a label that is no group, are refused by name | documented | `claims::test_a_label_is_made_in_a_group_and_a_group_inside_a_group_is_refused` | `IssueLabelCreateInput.isGroup`, `.parentId` ("Groups cannot be nested inside other groups") in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| A user's `owner` says whether they are a workspace owner, as the seed declares (`SeedUser.owner`, `SeedAgent.owner`) | documented | `claims::test_a_users_owner_says_whether_they_own_the_workspace` | `User.owner` ("Whether the user is a workspace owner, which is the highest permission level") in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| A team's `issueEstimationType` is one of notUsed, exponential, fibonacci, linear, tShirt, as the seed or `teamCreate` gives it; where neither does, it is refused by name, since no source gives the default | documented | `claims::test_a_teams_estimation_type_is_the_one_declared_and_refused_where_none_is` | `Team.issueEstimationType`, `TeamCreateInput.issueEstimationType` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| A team's `viewerMembership` is the caller's membership in it, its `owner` whether the caller owns the team (`SeedTeam.owners`, `agent_owner`), null where the caller is no member | documented | `claims::test_the_viewers_membership_is_its_own_and_null_where_it_is_no_member` | `Team.viewerMembership`, `TeamMembership.owner` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| `teamCreate`'s maker becomes a member, and an owner where the plan has team owners (`SeedOrganization.team_owners`); where the world does not declare it, that membership's `owner` is refused by name | documented | `claims::test_the_maker_of_a_team_owns_it_only_where_the_plan_has_team_owners` | `TeamCreateInput` ("The current user becomes a member and, for private teams or plans with team owners, an owner") in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| `teamMembershipCreate` adds a user to a team | documented | `claims::test_a_membership_adds_a_user_to_a_team` | `Mutation.teamMembershipCreate` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| `searchIssues` with `orderBy` matches each word of the term (punctuation separating words) in an issue's title or description, or a comment with `includeComments`; a term that is an identifier finds its issue | documented | `claims::test_a_term_search_without_an_order_is_refused_by_name` | `Query.searchIssues` in the schema, https://github.com/brekkylab/backlot/issues/1275, https://github.com/brekkylab/backlot/issues/1013 |
| What the agent writes (a title, a description, a comment's body) comes back byte for byte | documented | `fidelity::test_what_the_agent_writes_comes_back_as_it_was_sent` | `Issue.description`, `Comment.body` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| Every id is a lower-case UUID, a seeded one the same in every world seeded from the scenario | documented | `fidelity::test_every_id_is_a_lower_case_uuid_and_a_seeded_one_is_the_same_in_every_world` | `Issue.id` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| Every timestamp is the run's clock as `YYYY-MM-DDTHH:mm:ss.sssZ` in UTC | documented | `fidelity::test_every_timestamp_is_the_runs_clock_in_linears_form` | `DateTime` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| An assigned issue that is not finished and not trashed is work its assignee carries, ranked by priority (Urgent first, no priority unranked), due on its `dueDate` | documented | `work::test_an_assigned_unfinished_issue_is_work_ranked_by_priority_and_due_on_its_due_date` | `Issue.priority`, `Issue.dueDate` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| A person moves an issue to another workflow state of its team by name, its meaning that of its category (triage, backlog, unstarted open; started started; completed done; canceled and duplicate cancelled) | documented | `work::test_a_person_moves_an_issue_to_a_workflow_state_by_name_with_a_comment` | `Issue.state`, `WorkflowState.type` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |
| What holds an issue back is each issue that blocks it and is not finished | documented | `work::test_an_issue_is_held_back_by_each_unfinished_issue_that_blocks_it` | `Issue.inverseRelations` in the schema, https://github.com/linear/linear/blob/c63e12e087dbdb34deb75bda112d2afbea0e94fe/packages/sdk/src/schema.graphql |

## Refused by name

What Linear's schema gives a served type, root field or input and this provider does not act on, and every case whose
answer no page, description or recording gives, raises the shared not-served refusal naming it (501):

- **Root fields**: the 488 query and mutation fields not served (`surface`), introspection (`__schema`, `__type`) and
  subscriptions.
- **Fields of served types** not in `surface.SERVED_FIELDS`
  (`surface::test_a_field_linear_has_and_this_fake_does_not_serve_is_refused_by_name`), arguments not in
  `execute.ROOT_ARGUMENTS` or `execute.NESTED_ARGUMENTS`, and input keys not in `wire.SERVED_INPUT`.
- **The language**: directives, a document that does not read other than ending where a name is expected, several
  validation errors at once (Linear's order for them is not recorded), a misspelt field graphql-js would suggest a
  name for (whether Linear's message carries the suggestion is not recorded), an argument a field does not take, a
  required argument or variable missing, a variable used and never declared, and an unused variable in a named
  operation. Several operations sent with no `operationName`, or one naming none of them: the words are recorded, the
  HTTP status they come with is not.
- **The body**: one that is not JSON (Linear answers it in its JavaScript engine's words for where the JSON broke),
  `variables` sent as a JSON-encoded string, and `extensions`.
- **Lookups**: `workflowState`, `issueLabel`, `comment`, `cycle` and `teamMembership` naming nothing; `team(id:)` given
  a team's key; `comment(hash:)`; a mutation naming an issue, team, user, state, label, cycle or comment the world does
  not hold.
- **Pages**: a constraint whose words are not recorded (`last` above 250, `after` beside `before` or `last`), a valid
  cursor naming no node of the connection, a page refusal on a connection inside a type, and a page refusal beside a
  filter refusal.
- **Filters**: a condition, comparator or operator not served, `timezone`, `today` and `containsIgnoreCaseAndAccent`,
  an id operator other than `eq` given something that is not a UUID, an exclusion on a field that holds nothing, and a
  duration in months or years.
- **Sorting**: any `IssueSortInput` key but `dueDate`, more than one sort, a `dueDate` sort without both `order` and
  `nulls` (their defaults are not documented), `sort` beside `orderBy`, and `sort` anywhere but `Query.issues`.
  Issues of one due date keep this fake's own order, newest first: Linear documents no tie order, so this is the
  fake's choice, not a claim about Linear.
- **Null cursors**: an explicit `after: null` or `before: null`. Linear's recorded cursor refusal is of a string that
  is no cursor (https://github.com/brekkylab/backlot/issues/370), not of null, so null is refused by name.
- **Search**: `searchIssues` without `orderBy` (relevance by meaning is not reproduced), and a term outside 1 to 1024
  characters.
- **Mutations**: an issue with no title; `stateId` naming a state of another team; a label another team holds;
  `labelIds` beside `addedLabelIds`/`removedLabelIds`; null for `title`, `priority`, `stateId` or `labelIds`; removing a
  label the issue does not carry; `issueDelete` with `permanentlyDelete`; `issueRelationCreate` of type `duplicate`
  (it closes the source and moves its customer requests) and of an issue to itself; `teamCreate` with a key another
  team holds, or with no key (Linear derives one it does not document); `issueLabelCreate` with a name another label of its scope holds, `replaceTeamLabels`, a group inside a group, a
  `parentId` naming no group and a `groupType` on a label that is no group; a label group applied to an issue, and a
  second label of a single-select group on one issue (its documented exclusivity, the API's answer to a breach not
  documented); `teamMembershipCreate` for a member ("fails if
  the user is already a member", in words not documented).
- **What Linear chooses and does not document**: a workflow state's or label's `color` the world does not declare, the
  `position` of a state `teamCreate` made, the `labels` and `cyclesEnabled` of a team `teamCreate` made, a team's
  `issueEstimationType` nobody declared, and the `owner` of `teamCreate`'s maker where the world does not say whether
  its plan has team owners; an `issueEstimationType` the schema does not list.

## Not built

- **Rate limits.** Linear answers a request over its limits 429 with `extensions.code: RATELIMITED` and `Retry-After`
  (https://linear.app/developers/rate-limiting), but the page elides the message (`"message": "..."`) and no recording
  holds one, so no seeded throttling is offered; the `x-ratelimit-*` and `x-complexity` headers are not sent.
- **Webhooks.** None are served, so a person's move is found on the agent's next read.
