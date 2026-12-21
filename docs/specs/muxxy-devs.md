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
   the sysadmin or a trusted dev who is not an author. That person gets it in their Inbox. The task's page
   shows them Muxxy's review of the change, so they need not read the code. They press Merge now, Review again
   or Send back. The sysadmin can also press YOLO: Muxxy reviews the change, fixes what it finds and merges
   it.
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
   - **The sysadmin's press merges as them.** When the sysadmin presses Merge now or YOLO on a dev's change,
     only the final merge call uses their connection, so GitHub shows them as the one who merged it. Bringing
     in main and every other write stay the App's. The pull request stays the App's, with the dev as co-author
     (rule 9). Muxxy makes that call only once its own gate has passed, since the sysadmin's admin bypass
     would let their connection merge past the ruleset's checks. A broken connection waits for them to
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
     changes cannot farm trust. A change counts for its goal's owner only. An issue's authors decide whether
     it needs a review and who may approve it, and nothing more. Merge now on the first look counts as approved,
     and so does a YOLO whose review passes the first time. A YOLO that needed a fix adds no entry. Send back
     counts as not approved, and so does closing or restarting a change while it waits for review
     (`tasks/service.py`).
   - **Reverts.** A merged change that undoes one of the dev's merged changes adds a not-approved entry when
     it merges, reviewed or not. Muxxy records it when its diff undoes the earlier change's diff, and the
     sysadmin can mark one on the Users page. Muxxy squash-merges with its own message
     (`provenance.commit_message`), so a branch's `This reverts commit` line never reaches main.
   - **The score.** It is the share approved among the dev's last 10 entries. The sysadmin reviews a dev's
     first 3 changes, and there is no score until they do, so trust never passes from one dev to another
     unseen by the sysadmin.
   - **Trusted** is a score of 80% or more. The dev's changes follow their goal's autonomy, as the sysadmin's
     own goals do. One in five is a spot check: it waits for the sysadmin, chosen once per task from its id, so
     a restart cannot choose again. A Send back on a spot check starts the dev's record over.
   - **Below 80%**, a change merges only when someone who is not an author approves it, at every autonomy
     level: the sysadmin, or a trusted Muxxy dev. A model's review stands in only when the sysadmin presses YOLO
     on the change (rule 6).
   - **Held paths always need the sysadmin** on a dev's change, trusted or not, at every level. So does a
     workflow push (`tasks/workflow_changes.py`). `HELD_PATHS` (`run_service/activities.py`) holds the files
     that define the gates, so a change cannot loosen its own gate. It gains the files of this one:
     `planner/muxxy_devs.py`, `planner/users.py`, the trust module, `config/kinds.py` and `acting.py`. It also
     gains `samples/temporal-run-task/stack.sh`, which production builds the egress allow list from
     (`services.sh`).
   - A document goal's fix counts as a change, though today it merges by itself when it changes only the
     document. `AGENTS.md` steers every agent on the repo.
   - **Where it lives.** One table, `planner.trust_record`, holds each entry: the dev, the task, approved or
     not, the reason, why it was reviewed, who decided and whether by YOLO, and when. A record started over
     gets a start entry. A reverted change gets one revert entry, whether Muxxy found it or the sysadmin
     marked it. The users' row rules leave the table out, so only the sysadmin and the services read it. One
     planner function, `trust.level`, answers New, Reviewed or Trusted, and `merge_pr` asks it through
     `clients.planner()`.
   - **What people see.** A dev sees their level in Settings as an icon and a label: New until they have a
     score, Reviewed below the bar and Trusted at or above it. Each label says what it means for their
     changes. They see each decision on their own changes, as now, but never the share, the count or the
     numbers. A spot check's hold says only that it is a spot check.
   - **The sysadmin's view.** The Users table (`admin/UsersPage.tsx`) gains a Trust column after Role, and its
     phone card gains the same field (`parts` builds both). It shows a Muxxy dev's level as the same icon and
     label, with the share once there is one, and is empty for everyone else. Pressing the level opens the
     dev's record:
     - Each entry, with its outcome (approved, sent back, withdrawn or reverted), why it was reviewed (New dev,
       Not trusted yet, Spot check or Protected file), who decided and when, and the dev's share against the
       bar. One decided by YOLO says so.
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
   - A YOLO holds through every update Muxxy makes, whatever files it touches, since the sysadmin left the
     change to Muxxy's review.
   - A run an author asks for after the approval cancels it, a YOLO too, and the change waits again. Send
     back, a message to the run and a change to the issue's words each start one.
   - On Muxxy's repo, `by_operator` skips the held-path check only when the approver is the sysadmin.
   - Send back's comment shows on the task like any comment, and never reaches an agent's prompt, so the
     approver writes no part of what they approve.
   - The operator key counts as the sysadmin's approval. A service's merge, the Task Manager's included, never
     counts, except to finish a YOLO the sysadmin pressed.
5. **Waiting for approval is a person's hold.** It is a hold in `said.HELD` that `failures.of` sorts as a
   person's, so the Task Manager leaves it alone and spends no tries on it. Its text names the sysadmin, adds
   "or a trusted Muxxy dev" when one may approve, and links the pull request. Needs you (`planner/needs.py`)
   lists it for each person who may approve. An author whose change needs a review sees no Merge button. A
   task that waits for another person's pull request on the same files (`scheduler/admission.py`) links it
   the same way.
6. **A waiting change uses the review and the merge every change uses.** A change waits only after Muxxy's own
   review loop has passed it, so nothing here adds a second reviewer, prompt or merge path. The need in the
   approver's Inbox (rule 5) opens the task's page, which shows:
   - Facts Muxxy's code works out, never a model: the authors, why it waits, the files and lines changed, each
     held path touched, the checks' state, and what changed since an earlier approval.
   - The latest review round (`tasks/reviews.py`): its verdict, summary and findings. The model that wrote the
     change never reviews it (`review_policy`). The security review's verdict shows too, when one ran.
   - The pull request's description (`PullSummaries.tsx`) and the diff, in the tabs that hold them now.

   Its buttons, in order:
   - **YOLO**, for the sysadmin only, on any waiting change: a new dev's, an untrusted dev's, a spot check or a
     held path. It is the sysadmin's approval, and the change goes on as it would in a YOLO goal. Muxxy runs one
     more review round and fixes what blocks the merge. A change to a held path also gets the security review
     (`run_service/security_review.py`). Then it merges, and nobody is asked again. When the fix rounds run out
     or the security review refuses twice, the change waits for the sysadmin again, with the findings.
   - **Merge now**, the press a task has now (`POST /v1/tasks/{id}/merge`). It merges with no other review.
   - **Review again**, which sends the pull request back through its review loop and then waits again, with the
     new round on the page. The approver decides once they have read it.
   - **Send back**, with a comment.

   How it reuses what runs today:
   - YOLO and Review again queue the task with `resume` set to `review`, as the Task Manager's own send-back
     does (`store.drive`). Each asks for a new round, so a review that passed at the same commit does not stand
     in for it. `resume_by` says the press is a person's, so neither counts as one of the task's drives.
   - The approval's row (rule 4) says whether it is a YOLO. `leaves_it_to_review` answers yes for a task whose
     approval is one, so the security review and its fix run follow the path a YOLO goal's do.
   - The review runs under the task's spend limit and the goal owner's keys, as every review does. When the
     limit is reached, the task holds for budget as it does now.
   - The press counts toward the dev's score (rule 3), and the record says it was a YOLO.
   - The new routes are `POST /v1/tasks/{id}/approval/yolo`, `/approval/review` and `/approval/send-back`, in
     the tasks service. `tasks/api.ts` describes each once with `send`, and the presses run through
     `useAction`.
   - A new branch in the task's workflow goes behind `workflow.patched` (AGENTS.md).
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

10. **The sysadmin sees trust over time.** User activity (`admin/UserActivity.tsx`) gains a Trust score figure:
    a line per Muxxy dev from the day they have a score, and a line at the bar. A Trusted devs tile counts them.
    Both are worked out from `planner.trust_record`, with no storage of their own.
11. **The sysadmin can view Muxxy as a Muxxy dev.** The account menu offers it beside View as a regular user
    (`components/ViewAs.tsx`). The edge keeps the view in the session and answers with that role's access, as it
    does for a regular user. The view shows the level New.
12. **Reaching Trusted is celebrated.** The first time a dev reaches Trusted, the celebration plays for them
    once, through the notices that play the others (`planner/notices.py`, `console/src/features/celebrate`).
    It says their changes to Muxxy now merge on their own at YOLO. A dev who drops and climbs back sees no
    second one.
13. **Help has a topic for Muxxy devs.** It says what they can do, what each level means and what they are
    responsible for, with no number and no rule for the score. Only Muxxy devs and sysadmins see it, from the
    access the console already reads (`access.ts`).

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
  waits. A trusted dev who is not an author presses Merge now, and it lands. An untrusted dev's
  approval answers 403. The sysadmin's own changes and the system goals' changes merge as now.
- Start: a new dev's first 3 changes wait for the sysadmin, and a trusted dev's approval of one answers 403.
- Score: a dev's docs-only changes add nothing to their record. Closing a change that waits for review counts
  as not approved. A merged change that undoes a dev's change adds a not-approved entry. Below 80% every
  change waits again.
- Spot check: a task chosen for one stays chosen after a restart. A Send back on a spot check starts the
  record over.
- Held: a trusted dev's YOLO change to `planner/muxxy_devs.py` waits for the sysadmin.
- Level: a dev's Settings shows New, Reviewed or Trusted, and no answer to a dev holds the share, the count or
  the `trust` numbers. A dev's read of the `trust` kind answers 404.
- Users page: the Trust column shows each Muxxy dev's level and is empty for others, and moves when Muxxy adds
  an entry. The record lists the unreviewed merges too. Marking one as reverted adds one entry, a second mark
  adds none, and removing the mark adds a removal entry. A user and a Muxxy dev get 403 on every trust route,
  and no event a dev receives holds a share or an entry.
- User activity: a dev with no score has no line. A regular user and a Muxxy dev get 403 on the trust figure.
- View as: viewing as a Muxxy dev shows that role's pages and the level New, and Back to sysadmin view ends it.
- Celebration: reaching Trusted plays it once. Reaching it again plays nothing.
- Help: a Muxxy dev and a sysadmin see the topic, and a regular user does not. No text in it holds a number.
- Authors: a change from an untrusted dev's issue in the sysadmin's YOLO goal waits. A dev who edited a Jira
  issue's words is its author and cannot approve the change.
- Updates: an approval holds while Muxxy brings in main and fixes failed checks inside the files the approver
  read. A fix that adds another file, or an author's message to the run, cancels it.
- Hold: the Task Manager makes no move on a change waiting for approval.
- Credit: the sysadmin's goal on Muxxy's repo and on another repo opens and merges its pull request with the
  sysadmin's connection, and so does an operator key labeled with their email. The sysadmin's Merge now or
  YOLO on a dev's change makes only the final merge call with their connection. A change from a trusted dev's
  issue in the sysadmin's YOLO goal waits for the sysadmin, and a trusted dev's approval of it answers 403.
- YOLO: the sysadmin's YOLO on a spot check runs one new review round and merges when it passes, with no other
  press, and adds an approved entry marked YOLO. One that needs a fix first merges and adds no entry. On a held
  path it merges only once the security review passes. When the fix rounds run out, the change waits for the
  sysadmin with the findings. A trusted dev's YOLO answers 403.
- Review again: one new review round runs at the same head, and nothing merges until a person presses. Neither
  press adds to the task's drives.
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
src/meta_harness/health/checks.py, src/meta_harness/owners.py, src/meta_harness/scheduler,
src/meta_harness/config, tests, console/src/features/settings, console/src/features/config,
console/src/features/admin, console/src/changes.ts, config, console/src/features/goals,
console/src/features/tasks, console/src/features/overview, console/src/features/help,
console/src/features/celebrate, console/src/components, src/meta_harness/edge, docs/technical-design.md
