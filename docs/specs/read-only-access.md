# Read-only access: a role can see a thing without changing it

## Why

Muxxy has three roles: sysadmin, Muxxy dev and user (`planner/users.py`). Muxxy stores and sends the
sysadmin's role as the value `admin` (`planner.console_user`, `X-MH-Role`, `muxxy.admin`); this spec says
sysadmin.
Access has two levels: a person sees and changes a thing, or never sees it. One check, `owners.may_see`, means
"may read or act". The edge's `admin_only` (`edge/app.py`) closes every `/v1/admin` and `/v1/sysadmin` path
whatever the method, and each service route behind it repeats the rule with `auth.admin_only`. So a user cannot
see the configuration that runs their own work. A Muxxy dev cannot see the goals Muxxy runs on itself (the
Self-healing system goal and System health's goals, `audience` sysadmin). Those goals change Muxxy's code, and a
Muxxy dev steers agents that change it. Both need a third level: read.

A few things are read-only already, each by code of its own. The kill switch banner tells everyone it is on and
who can lift it. `GET /v1/me/defaults` gives every user part of the planning, task policy, tiers and repos
documents for the Settings page. New goal shows the spend ceiling and the autonomy levels the sysadmin offers.
This spec makes read a level every area has.

## The flow

1. A sysadmin marks someone a Muxxy dev on the Users page, as now.
2. The Muxxy dev opens Goals and sees the system goals, marked as the system's, and the goals on Muxxy's own
   repo that others own, marked with their owner. Muxxy Health is in their Admin menu.
3. On a system goal they see what a sysadmin sees: the plan, tasks, runs, spend and history. No button, pencil,
   menu or field that changes anything is drawn. One line on the page says only a sysadmin can change it.
4. A user opens Configuration from the Admin menu and reads each kind the table below gives them, such as the
   router tiers their tasks run on. Nothing on the page changes anything, and the same line shows.
5. A change they try another way (the API, Talk with Muxxy, a tab left open) gets a 403 that says who can make
   it.

Nothing changes for a sysadmin, except that they also read and pause the Muxxy devs' goals on Muxxy's own
repo, and approve their merges (`docs/specs/muxxy-devs.md`). A sysadmin viewing the console as a regular user
counts as a user, as now.

## Who sees what

A sysadmin reads every area but the credentials, which no role reads, and changes every area that has a
change. The table gives the other two roles' level for each area. Every change in it stays the sysadmin's,
except approve, a level rule 1 defines.
What a Muxxy dev or user changes now (their own goals, keys and settings) is theirs and outside the table.

An area is invisible to a role for one of five reasons. Any other area gets the read level.

- **Credential**: it holds a key, token or password.
- **People**: it shows another person: who they are, what they spend or what they work on. A Muxxy dev's
  system goals and Muxxy Health problems are one exception: they may name other people, and the dev reads them
  to steer the agents that fix them. Goals on Muxxy's own repo that another person owns are the other: the
  devs work on that repo together and approve each other's merges.
- **Probe**: it maps the deployment for someone attacking it: raw logs, the cloud project's consoles, or repos
  the GitHub Apps reach that the reader cannot.
- **Follows**: it serves only an area that is invisible to the role.
- **Measure**: it sets the bar Muxxy measures a person against, which they could steer if they saw it.

Read is the default because a setting that shapes someone's work explains what they see: why a task ran on that
model, stopped at that time limit or waited for that review. A setting holds no credential (rule 4), so reading
it exposes nothing.

### Configuration (`/v1/config`, the Configuration page and the Repos page's Settings tab)

| Area | Muxxy dev | User | Why |
|---|---|---|---|
| AI models (`ai_models`, and `/v1/config/ai-models`) | Read | Read | Which model runs each job and which a user may pick. Settings shows part of it now. |
| Router tiers (`tiers`) | Read | Read | Which profile and model a task of each difficulty runs on. |
| Harness profiles (`profiles`) | Read | Read | What an agent may use and how long it may run, which explains a task that stopped at a limit. |
| Skills (`skills`) | Read | Read | The instructions an agent loads, so a person reads what their agent was told. |
| Repositories (`repos`) | Read | Read | `GET /v1/repos` lists every registered repo to every user now, and `/v1/me/defaults` their checks. |
| Issue trackers (`trackers`) | Read | Read | Users pick from its projects now. Its sign-in is the deployment's `MH_JIRA_EMAIL` and `MH_JIRA_TOKEN`, never in the document (`trackers/base.py`). |
| Planning (`planning`) | Read | Read | The planner's voice and spend limits. Settings shows part of it now. |
| Task policy (`task_policy`) | Read | Read | The limits on a person's tasks: how many run at once, what each may spend, who reviews them, which autonomy levels a goal may take. |
| Trust (`trust`) | None | None | Measure: the numbers that decide a Muxxy dev's trust level (`docs/specs/muxxy-devs.md`). A dev who knew them could steer their own level. A dev sees their level in Settings. |
| System health (`system_health`) | Read | None | Follows: it decides only System health's goals, which a user does not see. |
| Other harnesses (`other_harnesses`) | None | None | Follows: it feeds only the comparison with other harnesses. |
| Machine prices (`machine_prices`) | None | None | Follows: it feeds only Scale and cost. |
| Advanced (`advanced`) | Read | Read | Spend caps, planning limits, run limits and timing that shape a person's tasks (`docs/specs/advanced-settings.md`), such as the disk limit a task stopped at. None holds a credential. |
| A kind's version history and notes | As its kind | As its kind | A note says why a setting changed. |

Saving, rolling back and reading a skill to import are changes. That includes `GET /v1/config/skills/source`,
though it is a GET: it makes the server read any git URL the asker names (rule 3). The lists a configuration
form picks from (`/v1/config/models`, `classifiers`, `images`, `tools`) are open to every user now and stay
open.

### Muxxy's own work

| Area | Muxxy dev | User | Why |
|---|---|---|---|
| System goals: the Self-healing system goal and System health's goals, with their plans, tasks, runs, spend and history, and `/v1/sysadmin/self-healing` | Read | None | People: a system goal's page quotes the log lines it fixes (`HealthProblem.tsx`), which name other users' goals, repos and accounts. A Muxxy dev steers the agents these goals run. |
| Muxxy Health problems (`/v1/sysadmin/health`, its assignee and preview) | Read | None | People, as above: a problem is a logged warning or error. A Muxxy dev reads one before steering the goal that fixes it. Filing, sending, dismissing and setting a problem's kind are changes. |
| Logs (`/v1/admin/logs`) | None | None | People and Probe: every user's requests and model calls, and any credential that slipped past redaction. A Muxxy dev reads a problem's lines on Muxxy Health. |
| Goals on Muxxy's own repo that another person owns, a Muxxy dev or the sysadmin, with their plans, tasks, runs, pull requests and history | Approve once trusted, Read before | None | People's exception: Muxxy devs work on one repo together, see what is in progress, and approve each other's merges (`docs/specs/muxxy-devs.md`). Every other change stays the owner's. Spend stays the owner's, as other people's spend does everywhere. |
| Reviewer findings (`/v1/reviewers`) | Read: own and system goals' tasks | Read: own tasks | The route counts only the tasks the asker may read (`store.seen`), so each reader sees their own. |
| Kill switch (`/v1/kill-switch`) | Read | Read | Read now: the banner says it is on and who can lift it. |
| Deploys: version and commit (`GET /v1/version`, open to every signed-in user now) | Read | Read | The version a person runs, which main's public history explains. `/v1/admin/deploys` stays the sysadmin's. |
| Deploys: Google Cloud project, region and zone, and the Google Cloud page | None | None | Probe: links into the VM, Logs Explorer and Secret Manager, which only the project's own access opens. |
| Getting started: the deployment's steps | None | None | Each step is something only a sysadmin can do, and a reader is never asked to do what they cannot (rule 10). |

### People and money

| Area | Muxxy dev | User | Why |
|---|---|---|---|
| Users (`/v1/admin/users`): who may sign in, each role, who invited them | None | None | People. |
| User statistics (`/v1/sysadmin/users`) | None | None | People: each user's sign-in, goal and task counts, spend, key providers and GitHub login. |
| Invite domains and invite email (`/v1/admin/invite-domains`, `/v1/admin/invite-email`) | Read | Read | Who can be invited and what they are told. Every invitee gets the email. |
| Privacy and terms (`/v1/admin/pages`) | Read | Read | Published to everyone at `/privacy` and `/terms`. |
| Audit, Changes by people: a configuration saved or rolled back, the kill switch turned on or off | Read | Read | The facts each kind's version history and the banner show. A configuration row shows only to a reader of its kind. |
| Audit, Changes by people: a user invited, a role changed, access ended | None | None | People. |
| Audit, Decisions by AI | Read: own and system goals | Read: own goals | Each decision belongs to a goal, and the event rule (`owners.event_clause`) gives each reader their own. |
| Costs (`/sysadmin/costs`): every user's AI cost and the cloud bill | None | None | People, and the bill is the deployment's. A person's own cost is on Performance now. |
| Scale and cost (`/v1/costs/scale`), the comparison with other harnesses (`/v1/costs/harnesses`) | None | None | People: both count every user's work and the cloud bill, as their routes say. |

### Code host and credentials

| Area | Muxxy dev | User | Why |
|---|---|---|---|
| Repos the GitHub Apps reach that the registry lacks (`/v1/repos/available`) | None | None | Probe: it lists private repos the reader may have no access to. |
| The deployment's credentials: its provider keys, `GATEWAY_API_KEY`, `MH_JIRA_TOKEN`, the GitHub Apps' private keys, `MH_SERVICE_KEY`, `MH_SESSION_KEY`, `MH_OPERATOR_KEY`, `MH_TASK_API_KEY` | None | None | Credential. A sysadmin cannot read them either: they live in Secret Manager and the environment, and an answer says only whether the deployment has one. |
| Another user's provider keys | None | None | Credential. Their owner sees which providers have one and each key's last four characters (`user_keys.py`). Nobody sees a key. |

## Rules

1. **One table decides access.** A new module holds each role's level for each area: none, read, approve or change.
   Its areas and levels are the table above, plus a person's own goals, which their owner changes. A new role, or a
   new level for a role, is one line. Approve is read, plus Ask Muxxy, Approve and merge and Send back on a pull
   request that waits for the reader (`docs/specs/muxxy-devs.md`). A Muxxy dev holds it only once trusted, which is
   per person, so `may_approve` asks that spec's trust rule after the table.
2. **Read, approve and change are three questions.** `may_see` becomes `may_read`, `may_approve` and `may_change`,
   each answered from the table. Reads keep their one SQL rule (`owners.goal_clause`, `event_clause`,
   `row_rules.py`). For a Muxxy dev, each rule adds goals with `audience` sysadmin, and the goals on Muxxy's own
   repo that another person owns, with their tasks, events and costs. For a sysadmin it adds the Muxxy devs' goals
   on Muxxy's own repo. The rule learns Muxxy's repo from a session setting (rule 6) and the owner's role from
   `planner.console_user`. Rows of no goal and events about nobody stay the sysadmin's. Once the role reaches them
   (rule 6), a Muxxy dev reads these goals' tasks, events and costs through every existing reader.
3. **The method says which question, with two exceptions.** A GET asks `may_read`, and every other method asks
   `may_change`. One exception is a GET that makes the server reach an address the asker names: it asks
   `may_change`. Today that is `GET /v1/config/skills/source`, which runs `git ls-remote` on that URL. The other is
   Ask Muxxy, Approve and merge and Send back, which ask `may_approve`. The new module lists such routes. The edge's
   check and each route's check both read the module, so they cannot disagree. The edge's `ADMIN_WRITES` and its
   `/v1/admin` and `/v1/sysadmin` rule become checks of the table's areas, and so does each route's
   `auth.admin_only` or `is_admin` test.
4. **A read area holds no credential.** A credential lives in Secret Manager or the environment and is never in
   a configuration document or an answer. An area that would need one in its answer is invisible.
5. **An area that mixes rows gives each reader theirs.** Audit and Reviewer findings return only the rows the reader
   may read: a decision or a review of a goal they read, a saved or rolled-back configuration of a kind they read,
   and the kill switch turned on or off. No event about a person reaches them.
6. **The role goes wherever the admin flag goes.** The role is admin, muxxy_dev or user. Today the admin flag
   travels to six places, and each must carry the role instead:
   - **Edge to service**: `X-MH-Role`, which the edge sets to admin or user from `admin_now`. The edge's user
     list already holds muxxy_dev: `/v1/admin/users` returns it as the role (`users.py` `COLUMNS`), and
     `Directory.is_admin` checks only for admin.
   - **Inside a service**: `Work.is_admin`, and the `owners` context it sets, which `may_see`, `goal_clause` and
     `event_clause` read.
   - **Service to service**: `owners.for_headers`, which sends `X-MH-For` and `X-MH-For-Admin`, and `inbound`,
     which reads them. Without the role here, the planner's read of the tasks service leaves out a system
     goal's tasks for a Muxxy dev.
   - **The database**: `db.session` sets `muxxy.admin` (`db.ASKING`), and the row rules read it through
     `planner.muxxy_admin()` (`row_rules.py`). Without the role here, every SQL reader leaves out system goals
     for a Muxxy dev. `db.session` also sets Muxxy's own repo, for rule 2.
   - **The live event stream**: `events/service.py` passes `owners.asking_admin()` to the stream's filter.
     Without the role here, a Muxxy dev on a system goal's page sees no new events.
   - **Cached answers**: `kept.audience(is_admin, who)` keys the planner's and the cost service's caches.
     Without the role here, a user made a Muxxy dev gets cached answers without system goals until they expire.

   A deploy runs old and new code side by side, so each new header and setting goes beside the old one. A later
   pull request removes the old one, once no running code reads it.
7. **Every change asks `may_change`, in one place.** The stores' reads (`planner/store.get`, `tasks/store.get`,
   `sees_goal`) keep answering `may_read`. Each store gets a load for a change. It raises `inbound.NotAllowed`
   for a reader, with the remedy: who can make the change. An approval has a load of its own, which asks
   `may_approve`. Every write that names a goal or task uses it: the
   goal update in `planner/store.py`, pull request comments, stuck follow-ups and Talk with Muxxy's actions. The
   row rules' update and delete policies do not change, so this load is the only check. A test sends every
   write route that names a goal, task or issue as a reader of a system goal and expects 403. A new route that
   skips the check fails it.
8. **The answer says what the asker may do.** Each goal and task row has its access for the asker, and
   `/v1/me` has the role and each area's level. The console reads these and never works access out from a
   role. A console route or menu entry names its area where it now says `admin: true`, and the menu lists an
   entry for anyone who reads its area.
9. **The shared controls apply it, element by element.** Every change in the console already runs through
   `useAction`, from `ActionButton`, `ConfirmButton`, `ActionMenu`, `InlineField` or `CommandButton`, and the
   goal page's pencils and `NeedButton` sit on them. Each control knows the goal or task its send changes, from
   the send's `about`, or its area. On a thing the viewer can only read, the control is not drawn and a field
   shows its value. No page checks a role. The goal page's `open`, which hides pencils on an ended goal, reads
   the goal's access too. The Configuration page keeps the read-only mode it has: its staging's `readOnly`,
   which every view honors, and the badge that says only a sysadmin can change the kind. The page sets
   `readOnly` from the kind's access, where it now uses `!admin`. For a reader it draws no Save, Rollback or
   Edit JSON, which today never check `readOnly`.
10. **What a reader cannot do is never asked of them.** Needs you (`planner/needs.py`) lists only what the
    viewer may change or approve. So a system goal's needs reach a sysadmin and never a Muxxy dev, and a pull
    request that waits for approval reaches each person who may approve it (`docs/specs/muxxy-devs.md`).

## Checks

- Access: the table answers each role, area and level as above. A Muxxy dev reads a system goal, its tasks, events
  and costs, and Muxxy Health; a user still gets 404 for a system goal. A Muxxy dev reads another person's goal on
  Muxxy's own repo and gets 403 for any change but Ask Muxxy, Approve and merge and Send back; a user gets 404 for
  it.
- Role: a Muxxy dev reading a system goal gets its tasks from the planner, which reads them from the tasks
  service. They get its costs and its SQL rows under `db.session`, and its new events on the live stream. A
  user made a Muxxy dev reads system goals on their next request.
- Credentials: a test sets each credential setting to a known value, reads every read area as a user and as a
  Muxxy dev, and finds none of the values in any answer.
- Rows: a user's Audit holds no user invited, role changed or access ended event, and their Reviewer findings
  count only their own tasks.
- Writes: the route test above, and a Muxxy dev's change to a system goal answers 403 with its remedy.
- Edge: a user still gets 403 on every configuration, kill switch, `/v1/admin` and `/v1/sysadmin` change. A
  user and a Muxxy dev read each area the table gives them, and get 403 on each it does not.
  `GET /v1/config/skills/source` answers 403 to both. A sysadmin still passes.
- Console: on a goal or configuration kind the viewer can only read, no send control renders and the line
  or badge shows. On their own goal, every control shows as now. A user's Admin menu lists the areas they
  read. A Muxxy dev's Needs you holds none of a system goal's needs.
- `docs/technical-design.md`, "Users", says the four levels and the table.

Paths: src/meta_harness/owners.py, src/meta_harness/row_rules.py, src/meta_harness/work.py,
src/meta_harness/db.py, src/meta_harness/kept.py, src/meta_harness/auth.py, src/meta_harness/inbound.py,
src/meta_harness/edge, src/meta_harness/config, src/meta_harness/planner, src/meta_harness/tasks,
src/meta_harness/events, src/meta_harness/costs, src/meta_harness/scheduler, tests, console/src/App.tsx,
console/src/action.ts, console/src/components, console/src/api.ts, console/src/features/types.ts,
console/src/features/goals, console/src/features/overview, console/src/features/config,
console/src/features/admin, console/src/features/repos, docs/technical-design.md
