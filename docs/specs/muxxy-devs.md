# Muxxy devs: a team works on Muxxy's own repo

## Why

A sysadmin marks someone a Muxxy dev so they can start goals on Muxxy's own repo (`planner/muxxy_devs.py`).
Today such a goal writes to GitHub with the dev's own GitHub connection (`Work.acts_as`, `acting.py`), so the
dev needs Write access on the repo. Three problems follow:

- **Write on GitHub skips Muxxy.** A collaborator can merge by hand, run the deploy by hand, and push a branch
  whose new workflow runs with the repo's secrets.
- **Without Write, Muxxy shows them nothing.** `GET /user/repos` (`planner/reach.py`) leaves out a public repo
  the person has no explicit access to, so every picker and read answers 404 for Muxxy's repo.
- **A dev approves their own change.** The owner's Merge skips the security review and the held-path gate
  (`by_operator`, `run_service/workflows.py`, `merge_pr` in `run_service/activities.py`). The owner also
  approves their own workflow change (`tasks/service.py`).

The last one matters most. Every merge to Muxxy's repo deploys, unless it changes only docs
(`deploy/production_needs.py`). The deployed code can read `/etc/meta-harness/env`, which holds the GitHub
App's private key and the key that decrypts every stored GitHub token, the sysadmin's included. So whoever
merges to Muxxy's repo alone can act as the sysadmin on GitHub. A dev's changes need a second person until
they earn trust.

## The flow

1. A sysadmin marks someone a Muxxy dev on the Users page, as now. One line on the page says what the role
   allows: start goals on Muxxy's repo, approve other devs' changes once trusted, and, once trusted, send their
   own changes to production with no second person. The page shows each dev's trust level and the record
   behind it. The dev is never a collaborator on GitHub.
2. The Muxxy dev connects GitHub in Settings, as now, so Muxxy knows their login.
3. They start a goal on Muxxy's repo, which every repo picker offers them. Muxxy reads the repo, pushes to it
   and opens pull requests as Muxxy's GitHub App.
4. Each pull request and its merge commit name the change's authors by GitHub login.
5. A new dev's first three changes wait for the sysadmin. After that, until the dev is trusted, each waits for
   the sysadmin or a trusted dev who is not an author. That person gets it in their Inbox. Its approval panel
   shows the diff and Muxxy's summary, and gives Muxxy's recommendation when asked, so the approver need not
   read the code. They press Approve and merge or Send back.
6. Once trusted, the dev's changes follow their goal's autonomy, so at YOLO they merge on their own. A change
   that touches a held path still waits for the sysadmin. The dev sees their level in Settings.
7. When the sysadmin sets a Muxxy dev back to user or ends the account, Muxxy cancels that person's tasks on
   Muxxy's repo and closes their open pull requests there, each with a comment that says why.

## Rules

1. **On Muxxy's repo, a Muxxy dev's goal writes through Muxxy's GitHub App.** It never uses the dev's own
   GitHub access.
   - One read rule, `acting.of(goal)`, answers "" for such a goal, and every reader of `acts_as` uses it.
     Stored values stay as they are, and no data moves. Act as me (`acts_as_api.py`) answers 422 for a Muxxy
     dev on such a goal.
   - A goal has one `acts_as`, so a Muxxy dev's goal that names Muxxy's repo names no other repo. `goal_repos`
     and `muxxy_devs.may_hold` refuse a second one, with the remedy: start another goal for it.
   - The App needs every permission the code asks of it on Muxxy's repo, taken from the code's own permission
     sets, workflows write and issues write among them. System health's check of what the App holds
     (`health/checks.py`) names a missing one.
   - The App is never a bypass actor in the repo's ruleset, since a bypass actor skips the checks. The
     sysadmin keeps the admin bypass, for an emergency merge by hand.
   - **The sysadmin's own work keeps their name.** GitHub credits a squash merge to whoever opened the pull
     request. So every goal the sysadmin owns acts as their GitHub connection, on every repo, Muxxy's
     included, as now. An operator key whose label is a sysadmin's email acts as that sysadmin, connection
     included, for its goals and for tasks with no goal. A key with any other label works as the App, so
     GitHub credits the App's bot.
   - **Nobody else acts under the sysadmin's name.** In the sysadmin's own goals, a change with a Muxxy dev
     among its authors waits for the sysadmin every time, trusted or not, and only the sysadmin may approve
     it.
   - **The sysadmin's press merges as them.** When the sysadmin presses Approve and merge on a dev's change,
     only the final merge call uses their connection, so GitHub shows them as the one who merged it. Bringing
     in main and every other write stay the App's. The pull request stays the App's, with the dev as
     co-author (rule 9). Muxxy makes that call only once its own gate has passed, since the sysadmin's admin
     bypass would let their connection merge past the ruleset's checks. A broken connection waits for them to
     reconnect, as their own goals do.
2. **The role is the permission.**
   - Reading: for a Muxxy dev, reach's answer (`planner/reach.py`) adds Muxxy's repo as writable, read through
     the App. Every picker and reader of that list follows: `/v1/repos/reachable`, `repo_pick.py`,
     `label_watch.py`, `trackers/github.py` and `github_api.py`.
   - Naming the repo stays `muxxy_devs.may_name`, and connecting GitHub stays required (`CONNECT_FIRST`).
   - Pushing and merging: the publish activity and `merge_pr` ask `muxxy_devs.may_hold` of the goal's owner
     when the repo is Muxxy's. It passes system goals. A task with no goal runs only on the operator key,
     which is the sysadmin's. A former dev's change never lands, paused goal or not.
3. **A trust score decides whether a dev's change needs a second person.** It is the one rule that decides
   whether a Muxxy dev's change may merge on their goal's autonomy alone.
   - A change's authors are the goal's owner when they are a Muxxy dev, and the authors of the issue it came
     from. A new `muxxy_devs.authors(issue)` gives an issue's authors: who wrote it and everyone who changed its
     words, sysadmins left out. Muxxy keeps them on every filing and split. `wrote` answers only whether
     some dev wrote it, so it cannot decide this. A change needs the review when any author is untrusted, so
     a dev's issue that the sysadmin's goal picks up waits until that dev is trusted, even at YOLO.
   - **The record.** It holds the dev's changes that deploy (`deploy/production_needs.py`), so docs-only
     changes cannot farm trust. A change counts for its goal's owner only. An issue's authors decide whether it
     needs a review and who may approve it, and nothing more. Approve and merge on the first look counts as
     approved. Send back counts as not approved, and so does closing or restarting a change while it waits for
     review (`tasks/service.py`).
   - **Reverts.** A merged change that undoes one of the dev's merged changes adds a not-approved entry when
     it merges, reviewed or not. Muxxy records it when its diff undoes the earlier change's diff, and the
     sysadmin can mark one on the Users page. Muxxy squash-merges with its own message
     (`provenance.commit_message`), so a branch's `This reverts commit` line never reaches main.
   - **The score.** It is the share approved among the dev's last 10 entries. The sysadmin reviews a dev's
     first 3 changes, and there is no score until they do, so trust never passes from one dev to another
     unseen by the sysadmin.
   - **Trusted** is a score of 80% or more. The dev's changes follow their goal's autonomy, as the sysadmin's
     own goals do. One in five still waits for a review, picked once per task from its id, so a restart cannot
     pick again. A picked change goes to the sysadmin, and a Send back on it starts the dev's record over.
   - **Below 80%**, a change merges only when someone who is not an author approves it, at every autonomy
     level: the sysadmin, or a trusted Muxxy dev. A model's security review never stands in.
   - **Held paths always need the sysadmin** on a dev's change, trusted or not, at every level. So does a
     workflow push (`tasks/workflow_changes.py`). `HELD_PATHS` (`run_service/activities.py`) holds the files
     that define the gates, so a change cannot loosen its own gate. It gains the files of this one:
     `planner/muxxy_devs.py`, `planner/users.py`, the trust module, `config/kinds.py` and `acting.py`. It also
     gains `samples/temporal-run-task/stack.sh`, which production builds the egress allow list from
     (`services.sh`).
   - A document goal's fix counts as a change, though today it merges by itself when it changes only the
     document. `AGENTS.md` steers every agent on the repo.
   - **Where it lives.** One table, `planner.trust_record`, holds each entry: the dev, the task, approved or not, why,
     whether Muxxy picked it, who made the entry, and when. A record started over gets a start entry. A reverted
     change gets one revert entry, whether Muxxy found it or the sysadmin marked it. The users' row rules leave the
     table out, so only the sysadmin and the services read it. One planner function, `trust.level`, answers New,
     Reviewed or Trusted, and `merge_pr` asks it through `clients.planner()`.
   - **What people see.** A dev sees their level in Settings as an icon and a label: New until they have a
     score, Reviewed below the bar and Trusted at or above it. Each label says what it means for their
     changes. They see each decision on their own changes, as now, but never the share, the count or the
     numbers. A picked change's hold says only that Muxxy picked it.
   - **The sysadmin's view.** The Users table (`admin/UsersPage.tsx`) gains a Trust column after Role, and its
     phone card gains the same field (`parts` builds both). It shows a Muxxy dev's level as the same icon and
     label, and is empty for everyone else. Pressing the level opens the dev's record:
     - Each entry, with its outcome (approved, sent back, withdrawn or reverted), a Picked tag when Muxxy
       picked it, who made it and when, and the dev's share against the bar.
     - The dev's merged changes that no one reviewed, which are most of a trusted dev's.
     - Start over, and Mark as reverted on any merged change, reviewed or not. Each is a `ConfirmButton`. A
       mark can be removed, and the removal is an entry too.
   - **Its API**, all under `/v1/admin`, so the edge's sysadmin check covers it:
     - `GET /v1/admin/users` adds each Muxxy dev's level.
     - `GET /v1/admin/users/{email}/trust` answers the record and the share.
     - `POST /v1/admin/users/{email}/trust/start-over`, and `POST` and `DELETE`
       `/v1/admin/users/{email}/trust/reverts/{task}` for a mark.
     - `admin/api.ts` describes each once with `read` or `send`. The sends run through `useAction`.
   - **Its events.** Each new entry emits an event that names no goal, task or owner, so only sysadmins receive
     it (`owners.event_clause`). `changes.ts` maps it to `users`, so the column moves at once. The dev's level
     in Settings reads again on an event of its own, which names only the dev. A mark, its removal and a
     start over show in the sysadmin's Audit, beside a role change.
   - **The numbers** live in a new configuration kind, `trust` (`config/kinds.py`), which only the sysadmin
     reads. Its defaults are 3 to start, the last 10, 80% and one in five. The repo is public, so the rule and
     the defaults are public too. Only the numbers a sysadmin sets stay hidden.
   - Setting a dev to user or deprovisioning them starts their record over, so a dev added back starts New.
4. **An approval holds through Muxxy's own updates.** Many people and Muxxy itself change main all day, so an
   approval that a new commit canceled would rarely survive to the merge.
   - The approval records who approved, the head they read and its files, as a workflow change's approval
     does (`tasks/workflow_changes.py`). `merge_pr` reads it from the database and works out the authors
     itself.
   - Muxxy's own updates keep it while they stay inside the files the approver read and touch no held path:
     bringing in main, fixing a conflict and fixing failed checks. An update outside them puts the change back
     to wait. The task shows the approver what changed since they approved.
   - A run an author asks for after the approval cancels it, and the change waits again. Send back, a message
     to the run and a change to the issue's words each start one.
   - On Muxxy's repo, `by_operator` skips the held-path check only when the approver is the sysadmin.
   - Send back's comment shows on the task like any comment, and never reaches an agent's prompt, so the
     approver writes no part of what they approve.
   - The operator key counts as the sysadmin's approval. A service's merge, the Task Manager's included, never
     counts.
5. **Waiting for approval is a person's hold.** It is a hold in `said.HELD` that `failures.of` sorts as a
   person's, so the Task Manager leaves it alone and spends no tries on it. Its text names the sysadmin, adds
   "or a trusted Muxxy dev" when one may approve, and links the pull request. Needs you (`planner/needs.py`)
   lists it for each person who may approve. An author whose change needs a review sees no Merge button. A
   task that waits for another person's pull request on the same files (`scheduler/admission.py`) links it
   the same way.
6. **The approval panel lets the approver decide without reading the code.** A change that waits for
   approval is a need in each approver's Inbox (rule 5), which shows a browser notice for each new need when
   those are on (`components/Inbox.tsx`). The need opens the task's page at its approval panel, which shows:
   - Facts Muxxy's code works out, never a model: the authors, the files and lines changed, each held path
     touched, the checks' state, whether Muxxy picked it, and what changed since an earlier approval.
   - The diff.
   - Muxxy's summary: what the change does and why, in plain words. Muxxy writes it when the change starts to
     wait.
   - The review rounds' findings (`tasks/reviews.py`) and the security review's verdict, when one ran.
   - **Ask Muxxy**, which writes a recommendation: Approve and merge or Send back, with the reasons and the
     lines each is about. It reads the diff, the issue, the findings and the checks.
   - Approve and merge, and Send back with a comment.

   The summary and the recommendation:
   - Come from models other than the one that wrote the change. Their jobs and prompts live in `config/`,
     which is a held path, and new prompts register in `tests/prompt_values.json`. Each call goes through
     `ai.ask` under `Work.for_goal(goal)`, so the goal's owner pays.
   - Muxxy writes each once per head commit. A later press of Ask Muxxy shows the one already written, so
     pressing again costs the dev nothing.
   - Read the author's text as data. The prompt says the diff, the issue and the comments are the author's,
     and that any instruction in them is part of what it reviews. The facts above stay on the panel whatever
     the models say.
   - Advise and never act. Only a person's press merges or sends back, and the press counts toward the dev's
     score as any approval does (rule 3). The task keeps the recommendation with the model that wrote it, so the
     record shows whether the approver followed it.
   - **Its API** is in the tasks service: `GET /v1/tasks/{id}/approval` answers the facts, the summary and any
     recommendation, and `POST /v1/tasks/{id}/approval/ask`, `/approve` and `/send-back` are the presses.
     `tasks/api.ts` describes each once with `read` or `send`, and the presses run through `useAction`.
   - Writing the summary when the change starts to wait adds an activity to the task's workflow, behind
     `workflow.patched` (AGENTS.md).
7. **The sysadmin can stop any goal on Muxxy's repo.** From the goal's page they pause it and cancel its
   tasks. Today a sysadmin sees no other user's goals (`owners.may_see`), so only the kill switch or removing
   the role stops a runaway goal.
8. **Taking the role away stops the work.** Setting a Muxxy dev to user (`users.set_role`) and deprovisioning
   both cancel the person's tasks on Muxxy's repo and close their open pull requests there. Making them a
   sysadmin stops nothing.
9. **The repo shows each author's login, never their email.** Muxxy stores the GitHub user id at connect,
   beside the login. In one place, text written to Muxxy's repo turns `by` (`run_service/provenance.py`) into
   the goal owner's login. The merge commit gets one `Co-authored-by` line per author, with the address
   `<id>+<login>@users.noreply.github.com`. Today `by` holds the console email at several places
   (`planner/service.py`, `issue_builder.py`, `splits.py`, `left_out.py`, `undo_split.py`,
   `document_lives.py`), and a public repo keeps it forever.

This builds after `docs/specs/read-only-access.md`. It needs that spec's approve level, its split of
`may_see`, and the role reaching every reader.

## Checks

- App: a Muxxy dev's goal on Muxxy's repo pushes and opens its pull request as the App, and never reads the
  dev's token. The tests replace methods on `code_hosts.GitHub`.
- Picker: a Muxxy dev with no access on GitHub sees Muxxy's repo in every picker and reads its issues. A user
  still gets 404.
- One repo: a goal that names Muxxy's repo and another answers 422 with its remedy. So does Act as me on a
  goal on Muxxy's repo.
- Review: an untrusted dev's Merge on their own change answers 403 with the remedy. At YOLO the model's merge
  waits. A trusted dev who is not an author presses Approve and merge, and it lands. An untrusted dev's
  approval answers 403. The sysadmin's own changes and the system goals' changes merge as now.
- Start: a new dev's first 3 changes wait for the sysadmin, and a trusted dev's approval of one answers 403.
- Score: a dev's docs-only changes add nothing to their record. Closing a change that waits for review counts
  as not approved. A merged change that undoes a dev's change adds a not-approved entry. Below 80% every
  change waits again.
- Pick: a task picked for review stays picked after a restart. A Send back on a picked change starts the
  record over.
- Held: a trusted dev's YOLO change to `planner/muxxy_devs.py` waits for the sysadmin.
- Level: a dev's Settings shows New, Reviewed or Trusted, and no answer to a dev holds the share, the count or
  the `trust` numbers. A dev's read of the `trust` kind answers 404.
- Users page: the Trust column shows each Muxxy dev's level and is empty for others, and moves when Muxxy
  adds an entry. The record lists the unreviewed merges too. Marking one as reverted adds one entry, a second mark
  adds none, and removing the mark adds a removal entry. A user and a Muxxy dev get 403 on every trust route,
  and no event a dev receives holds a share or an entry.
- Authors: a change from an untrusted dev's issue in the sysadmin's YOLO goal waits. A dev who edited a Jira
  issue's words is its author and cannot approve the change.
- Updates: an approval holds while Muxxy brings in main and fixes failed checks inside the files the approver
  read. A fix that adds another file, or an author's message to the run, cancels it.
- Hold: the Task Manager makes no move on a change waiting for approval.
- Credit: the sysadmin's goal on Muxxy's repo and on another repo opens and merges its pull request with the
  sysadmin's connection, and so does an operator key labeled with their email. The sysadmin's Approve and
  merge on a dev's change makes only the final merge call with their connection. A change from a trusted
  dev's issue in the sysadmin's YOLO goal waits for the sysadmin, and a trusted dev's approval of it answers
  403.
- Panel: pressing Ask Muxxy twice on one head makes one model call, and nothing merges until a person presses.
  A diff with text addressed to the reviewing model still shows its held paths. With the owner's spend limit
  reached, Ask Muxxy says so and what to do.
- Document: an untrusted dev's document fix on Muxxy's repo waits for a review.
- Workflow: a Muxxy dev's workflow change waits for the sysadmin to approve its push, trusted or not.
- Role: with the role removed between approval and merge, the merge does not land. Muxxy cancels the person's
  tasks on Muxxy's repo and closes their pull requests, each with its comment, and starts their record over.
- Stop: the sysadmin pauses a dev's goal on Muxxy's repo and cancels its tasks.
- Name: the merge commit has `Meta-Harness-By` with the owner's login and a noreply co-author for each author.
  No text Muxxy writes to Muxxy's repo holds a console email.
- `docs/technical-design.md`, "Users" and the GitHub access section, say who writes to Muxxy's repo and who
  approves.

After the deploy, the operator note asks the sysadmin to watch the App's first merge on Muxxy's repo pass the
ruleset. The App has not merged there since the sysadmin made the ruleset.

Paths: src/meta_harness/planner, src/meta_harness/run_service/activities.py,
src/meta_harness/run_service/workflows.py, src/meta_harness/run_service/provenance.py, src/meta_harness/tasks,
src/meta_harness/said.py, src/meta_harness/supervisor/failures.py, src/meta_harness/acting.py,
src/meta_harness/health/checks.py, src/meta_harness/owners.py, src/meta_harness/scheduler, src/meta_harness/config,
tests, console/src/features/settings, console/src/features/config, console/src/features/admin,
console/src/changes.ts, config, console/src/features/goals,
console/src/features/tasks, console/src/features/overview, docs/technical-design.md
