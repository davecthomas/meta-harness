# Muxxy for many users

## Why

Today Muxxy serves one team that shares everything. Every signed-in user sees every goal, can act on any
task, and spends from one set of model provider keys. That stops working when people who are not one team
use the same deployment: each needs their own work kept private, and each should pay for their own AI calls.

## Today

- **Sign-in is per user.** A user signs in with Google and must be on the invited-user list
  (`planner.console_user`), with the role `admin` or `user`.
- **Work has a creator and no owner check.** A goal records `created_by`, and no read or action checks it.
  `GET /v1/goals`, a goal's page, its plan, the task list, the events, what needs the operator, the Overview,
  narratives and Performance return every user's work. Any user can pause, cancel, retry or merge any other
  user's goal or task.
- **GitHub access is per user.** A user connects their own GitHub account, and a goal works in a repo that
  user can push to.
- **Costs are recorded per user.** `daily_cost.operator` holds the goal's creator.
- **Model keys are shared.** `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` and `GOOGLE_GEMINI_API_KEY` are in Secret
  Manager, written into the gateway's environment at boot. Every run uses them.
- **Capacity is one VM.** One n2-standard-48 (48 vCPU, 192 GB) runs the services, Postgres, Temporal and at
  most 12 sandboxes (`MH_MAX_SANDBOXES`). There is a limit per goal and none per user, so one user can hold
  all 12.

## Goals

1. A user sees and acts on only their own work.
2. Each user's own provider keys pay for every AI call made for their work.
3. One person, the sysadmin, has a separate console for user statistics and for the settings no other user
   may change.
4. No user can take all of the deployment's capacity, and capacity grows when tasks are waiting.
5. Every record that exists before this change keeps its history and gets an owner.

Sharing work between users is not part of this change. The owner check in the next section lets
sharing be added later without changing any route.

## Owners

Every goal has one owner: the user who created it. Everything made for a goal has the goal's owner: its
plans, tasks, runs, events, costs, narratives and reports.

One function answers whether a user may see a goal:

```python
def may_see(user: str, goal: dict) -> bool:
    """Whether this user may read or act on this goal. Today: only its owner."""
    return goal["owner"] == user
```

Every route that reads or changes a goal, or anything made for one, calls it. A request for a goal the user may
not see gets 404, the same as a goal that does not exist. Lists return only what `may_see` allows.

- `planner.goal` has an `owner` column. The task service reads a task's owner from its goal, so a task
  cannot disagree with its goal about who owns it.
- The edge already sends the signed-in user to each service as `X-MH-Actor`. Each service filters by it.
- A service that calls another inside a user's request names that user too (`X-MH-For`,
  `owners.for_headers`). Without it the second service answered as for its own work, with every user's rows:
  the planner's search, activity and pull request routes read the task service that way.
- A query that does not go through a store adds the owner's clause itself (`owners.goal_clause`): New goal's
  similar goals and the Task Manager's record do.
- A user reads a repo with their own GitHub access. The registry alone opens no repo to them.
- Reading configuration is a sysadmin's, as changing it is.
- Ending a user's access pauses their goals that plan or run, and removes their model keys and their GitHub
  connection.
- A user's own checks for a repo keep their results under a name of the user's own, apart from the results
  every task on that commit shares.
- Each owner has their own list of what needs them, and their own Overview, report, narratives and
  Performance.
- Each owner has their own daily spend limits for narratives, Overview answers and reports.
- A user's Performance and cost pages show the AI costs of their own work: what each goal, task and model
  cost them.
- The sysadmin sees statistics about every user's work and none of its content.

Sharing later adds a table of grants and one more clause in `may_see`. No caller changes.

## GitHub access

A user's goal acts on GitHub as that user. A user connects their own GitHub account once, by signing in to
GitHub from the console, and Muxxy stores their token encrypted. Creating a goal needs that connection, and
each repo the goal names must be one the user's account can push to. The repo registry alone opens no repo
to a user. Muxxy uses the shared GitHub App only for the deployment's own work, such as a deploy's smoke task,
and for goals created before their owner connected.

## Existing work

Every record that exists when this change is deployed gets an owner in one migration, so no history is lost.

- A goal whose creator is a console user keeps that user as its owner. In production the sysadmin's
  account created every goal that existed before this change, so all of it stays with that account.
- Any other goal, such as one a service made, goes to the first admin.
- A task, event, cost row, narrative or report takes the owner of its goal. One with no goal goes to the
  sysadmin's account.
- The migration only adds columns and fills them. It removes nothing, and running it again changes nothing.
- A test counts goals, tasks and events before and after, and fails if a count changes or any row has no
  owner.

## Model keys

A user has one key for each provider: Anthropic, OpenAI, Google and TypeSafe. TypeSafe's key pays for Jev, the
router's classifier.

1. The user pastes their keys into Settings.
2. Muxxy writes each key to Secret Manager and keeps only its ID. Muxxy builds the ID from the user's ID and
   the provider, for example `u-7f3a91-anthropic`, so no two users share one. The key is never written to
   Postgres, a log or an event.
3. Muxxy builds the user's model list: the routing tiers and fallback chains from the deployment's
   configuration, without any model from a provider the user gave no key for. It names key IDs and holds no
   key.
4. Muxxy registers the list with the gateway under the user's ID before each grant. The gateway returns the
   list's hash, which changes only when the list does.
5. For each run, Muxxy asks the gateway for a run grant, as it does today. The grant also records the
   owner's list ID and hash.
6. The run sends only its grant key. The gateway takes the model, the list and the key ID from the grant,
   reads the key from Secret Manager and calls the provider.

The planner's own calls for a goal (titles, sizing, updates, narratives, the Overview's answers) name the
owner's list in the same way, so the owner's keys pay for them.

A user with no key for any provider cannot start a goal: New goal sends them to Settings. An admin is the
exception: with no key of their own, the deployment's keys pay for their work. A key the provider
rejects stops the task with the provider's reason and a button that opens Settings.

## The gateway and the library

The gateway is `ai-api-unified-http`. The library inside it, `ai-api-unified`, makes each model call. Both
read one key for each provider from the process environment today, and neither accepts a key for one caller.
Both need a change, each made in its own repository.

The change must not break today's use. Every new argument, field and route is optional. With none of them
used, the gateway reads its keys from the environment as it does now.

Both are released: `ai-api-unified` 3.32.0 and `ai-api-unified-http` 1.21.0. With no profile named and
`HTTP_SECRET_BACKEND` unset, the gateway behaves as 1.20.0.

**Library**

- Each engine takes an optional `api_key`. Without one it reads the environment setting.
- `AIFactory.get_ai_completions_client` takes an optional `config` (a models document for one call),
  `api_keys` for each provider, and a `credential_id` that is not secret.
- A provider entry in a models document may name a `credential_ref`. The library passes it on and never
  reads the key.
- The credential ID is part of the model-check memo, the cooldown record and the response cache key. One
  user's rate limit, rejected key or cached answer then never reaches another user.

**Gateway**

- `PUT /v1/model-profiles/{profile_id}` registers a user's models document. Only the issuer's API key may
  call it. The gateway reads each `credential_ref` from the secret store, stores the document under the
  issuer's label and returns its `content_hash`. `GET` and `DELETE` exist too.
- `POST /v1/run-grants` takes an optional `profile_id`. The grant records the profile and its hash, so a
  profile edited later does not change a run that has started. The old version stays readable for 25 hours.
- The planner's own calls name a profile with the header `X-Model-Profile`, sent with the issuer's API key
  on `/v1/completions`, `/v1/structured` and `/v1/conversations/turn`. A grant key that sends it gets 403.
- A key is the Secret Manager secret `aiapi-<label>--<credential_ref>`, where the label is the one on
  Muxxy's own gateway API key. One issuer cannot name another issuer's keys. The VM's service account needs
  `roles/secretmanager.secretAccessor`.
- A `credential_ref` holds letters, digits, `_` and `-`, so a user's Anthropic key is `u-7f3a91-anthropic`.
- When a call names a profile, any key in it that cannot be read fails the call. The gateway never uses the
  deployment's key in its place.
- A grant still pins one model. The profile supplies the fallback chain and the allow and deny lists. The
  gateway stores a profile's router tiers and does not apply them: Muxxy picks the tier and the model before
  it asks for a grant.
- A key failure answers 424 with the profile ID and the `credential_ref`: `credential_unavailable`,
  `credential_rejected` or `credential_quota_exhausted`.
- The first time the gateway sees a key with a model, issuing the grant makes one free call to the provider,
  so a rejected key fails before the run starts.
- The gateway stores profiles in Redis with no expiry, and a flushed Redis loses them. Muxxy sends the `PUT`
  before each grant, which changes nothing when the document is the same.
- Cost events carry `tag_profile_id` and `tag_credential_ref`, never the key.
- The gateway turns this on with `HTTP_SECRET_BACKEND=gcp` and `HTTP_SECRET_GCP_PROJECT`. A file backend
  is for development.

## The sysadmin console

The sysadmin console is at `/sysadmin`, in the same app. It opens only for an account named in the setting
`MH_SYSADMINS`, checked after Google sign-in at the edge and again at each service. An email address is not
a secret, so the setting is plain configuration, set in the platform Terraform stack. Google sign-in proves
who the person is.

It holds:

- **User statistics:** for each user, their last sign-in, goals, tasks, spend, sandbox time and which
  providers they have a key for.
- **Users:** invite a user and remove one.
- **Costs of the deployment:** the cloud costs, and the AI costs of all users together and for each user.
  No other user sees these.
- **Settings no other user may change:** models, harness profiles, routing tiers, task policy, the kill
  switch, logs and deploys.

Today's Admin menu and Configuration page move there. A sysadmin is a user with the `admin` role who is
also one of `MH_SYSADMINS`, which the deployment sets to its admins. Nobody becomes a sysadmin from inside
the console.

## Sysadmin settings and user settings

A setting is the sysadmin's when it decides who gets in, uses the deployment's own money or capacity, or
changes what every user's work does. A setting is a user's when it affects only that user's own work, which
their own keys pay for.

The sysadmin's, at `/sysadmin`:

- Users, invitations and the allowed domains.
- User statistics.
- The kill switch.
- Deploys, logs and the audit record.
- Google Cloud costs and the AI costs of all users.
- Harness profiles and skills: what any agent may run.
- How many tasks run at once.
- The most one goal and one task may spend.
- Reviewer models, review rounds and retry counts.
- The models the planner itself uses.
- The issue trackers: the Jira site, its sign-in and the projects it lists.

A user's, in Settings:

- Their GitHub connection and their model keys.
- Their own Jira project, one of those the sysadmin lists.
- What New goal starts from, appearance and notifications.
- How the planner writes to them: its tone and detail.
- Their own costs and Performance.

The sysadmin sets a default and each user may override it for themselves, for:

- Which model runs each kind of task.
- The budget for a task of each size, and the planning spend limits. A user's value never passes the
  sysadmin's ceiling.
- A repo's own settings: which checks to run and which check says a change is deployed.

A user who is not a sysadmin changes only what is theirs.

Every user shares the trackers the sysadmin set up. A user's goals work in the user's own Jira project.

Sign-up is by invitation only. An admin invites each user by address, and an invite goes only to an
address at an allowed domain. The admin sets the allowed domains on the Users page, and the list starts
with `codeandtheory.com`. The deployment's access list makes nobody a user: when the user list is first
filled, Muxxy adds only the admins, each as an invitation.

## Capacity

One VM with 8 sandboxes serves a few users running at once. Many users need more.

**Fair share.** The scheduler admits tasks by user in turn. When more tasks wait than there are free
sandboxes, each user with waiting tasks gets the next free one in rotation, so a user who starts 20 tasks
does not delay a user who starts one. A goal's own limit still applies.

**Growth.** Sandboxes move from the control plane's VM to a managed group of worker VMs. The group grows
while tasks wait for a sandbox and shrinks to none when no task runs. Growth follows waiting tasks. A
signed-in user who runs nothing uses nothing. Postgres moves to Cloud SQL, and Temporal from its development
server to a deployment with a database, since both hold every user's state and the VM's disk is a single
point of failure.

The sysadmin console shows sandboxes in use and tasks waiting for one (User statistics). From those two numbers the sysadmin can see
whether the group's maximum is too low.

## Build order

1. The library and the gateway add per-user keys, unused by Muxxy.
2. Muxxy moves to those versions with no profile in use. The zero-cost end-to-end check and a real task in
   production must pass before anything else changes. Done in PR #754: the deploy's smoke task ran on the new
   gateway, and the Overview answered a question through it.
3. Owners: the columns, giving existing work an owner, `may_see` on every route. The planner's part is
   built: goals, plans, what needs the user, the Overview and narratives. So is the task service's (tasks,
   Performance and the reviewers table) and the event service's (reads and the live stream).
4. Model keys: Settings, Secret Manager, the model list, grants that name a profile. Built. An admin with
   no key of their own uses the deployment's keys, so the deployment keeps running as users add theirs.
5. The sysadmin console. Built: user statistics at /sysadmin, with the pages only a sysadmin may open.
   A user's own planner voice, spend limits, models for each kind of task and repo settings are built. The
   trackers are the sysadmin's: every user shares the one Jira site, and each sets a project of their own.
6. Fair share in the scheduler. Built: users take turns for a free sandbox (scheduler/admission.py).
7. The worker group, Cloud SQL and Temporal.

The version becomes 1.0.0 when step 5 has merged: by then users are separate, pay for their own calls, and
the sysadmin has a console.

## Decisions

- Each user's keys pay for every AI call on their work, the planner's included.
- Sign-up is by invitation.
- The sysadmin sets up the trackers. Every user shares the Jira site, and each works in their own project.
- Existing work stays with its creator, and work with no user as its creator goes to the first admin.
- A user's model list is a models document that names key IDs. It holds no key.
- A run grant pins one model, and the profile supplies the fallback chain.
- A user sees the AI costs of their own work. Cloud costs and the AI costs of all users are the sysadmin's.
- Sharing is left for later, behind `may_see`.
