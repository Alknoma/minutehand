# Azure DevOps provider

Written from Microsoft's REST API descriptions for Azure DevOps Services (api-version 7.1, MicrosoftDocs/
vsts-rest-api-specs at `adb28786a3e9349d5b3deb43eb2134b682c33bb2`), Microsoft Learn's Azure Boards pages and answers
recorded from the real service (`tests/data/azure_devops/`). `CLAIMS.md` cites the source of every behaviour.

## What it serves

| Host | Paths (each under `/{organization}`) |
|---|---|
| `dev.azure.com` | `_apis/connectionData`; `_apis/projects` (list, get, create as an operation), `_apis/operations/{id}`; a project's teams and their members; `{project}/_apis/wit/workitemtypes` (+ `/{type}`, `/states`, `/fields`); `wit/workitems` (create `$Type`, get, JSON Patch update, delete), `wit/workitemsbatch`, `wit/wiql`, a work item's comments (add, list); `wit/classificationnodes/iterations`; `{project}/{team}/_apis/work/teamsettings/iterations` |
| `vssps.dev.azure.com` | `_apis/graph/users`, `_apis/graph/users/{descriptor}` |
| `vsaex.dev.azure.com` | `_apis/userentitlements`, `_apis/userentitlements/{id}` |

Every other operation of the seven descriptions (186 of 214) is refused by name with a 501 (`surface.py`), as is every
documented parameter or body property a served operation does not act on, and every case no page or recording
answers. `project` is optional where the reference says it is (a work item's read, update and delete, a batch, WIQL),
and `team` on WIQL.

Processes: Agile (Bug, Epic, Feature, Task, User Story, Issue, with the transitions Microsoft's example lists), Scrum
(Product Backlog Item, Bug) and Basic (Epic, Issue, Task); any state moves to any other where no transition map is
documented. A seed adds or replaces types (`SeededType`). Story Points size Agile's User Story and Bug, Effort Scrum's
Product Backlog Item and Bug; a Task holds Remaining Work.

WIQL (`wiql.py`, `search.py`): flat `SELECT … FROM WorkItems WHERE … ORDER BY …`, with `=`, `<>`, `IN`, `NOT IN`,
`CONTAINS`, `NOT CONTAINS`, `CONTAINS WORDS` (Title, Description), `UNDER`, number comparisons, `@project`, `$top`.
Everything else WIQL documents is refused by name, and so is a query whose answer the pages leave unsaid here (letter
case, empty fields under a negated operator, more than one result with no `ORDER BY`, ties).

**Credentials and permissions are not enforced.** Any credential, or none, is let in: a seeded personal access token
(Basic, any user name, or Bearer) acts as its user, anything else as the agent. Every user sees and changes
everything.

Seeding: `seed.AzureDevOpsSeed`, the scenario's `provider_seeds` entry for `azure_devops`: the organization, users'
access levels and guests, personal access tokens, projects (process, teams, iterations), and what each seeded work
item (named by its ticket's `key`) carries beyond its title, description, assignee, state, tags and comments: type,
state, priority, estimate, Remaining Work, target date, more tags, parent, predecessors, iteration. Faults declared there
(`rate_limits`), or on an open standing world through `DeclaresFaults`, answer 429 with `Retry-After`. World key: the
organization, the first segment of every path.

A seeded target date, given as a day (`target_date`) or as a delay after the scenario's start (`target_after`, never
both), is written at midnight UTC of that day: a convention of the seed, so a day reads back the same whatever the
scenario's time zone, and no claim about the moment Azure DevOps stores a day set in its own UI.

People: a work item assigned to a person whose state is not in the Completed or Removed category waits on them
(`ProvidesTransitions`); they move it to a state its workflow offers through the same code as the API's update, with
an optional comment, or comment, reassign or delete it. It is work they carry (`CarriesWork`): due on its Target
Date, ranked by Priority, held back by each predecessor not yet finished, with its Remaining Work left. An
administrator disables or enables a person's access (`ChangesPeople`): their entitlement reads `status: disabled`.
No service hooks are served: the agent finds a person's move on its next read.

## What it does not do

- Everything `surface.UNSERVED` names (501): processes, project update and delete, team writes, classification
  node writes and areas, fields, queries, tags, the recycle bin, revisions and updates, attachments, templates,
  reporting, boards, backlogs, capacities, plans, Graph writes, groups, memberships and descriptors, and
  entitlement writes.
- Service hooks, the 203 sign-in page or 401 for a token nobody issued, security namespaces.
- `System.Reason`, `System.History`, rules beyond the type's states and transitions.
