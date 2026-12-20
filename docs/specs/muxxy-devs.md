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
(`deploy/production_needs.py`). The services run as `mh` with `/etc/meta-harness/env`, which holds the GitHub
App's private key and the key that decrypts every stored GitHub token, the sysadmin's included. The edge runs
the same code with the session key. The console's code runs in the sysadmin's browser. So whoever merges to
Muxxy's repo alone can act as the sysadmin on GitHub. Each merge needs a second person.

## The flow

1. A sysadmin marks someone a Muxxy dev on the Users page, as now. One line on the page says what the role
   allows: start goals on Muxxy's repo, and approve another person's change, which then runs in production
   with Muxxy's keys. The dev is never a collaborator on GitHub.
2. The Muxxy dev connects GitHub in Settings, as now, so Muxxy knows their login.
3. They start a goal on Muxxy's repo, which every repo picker offers them. Muxxy reads the repo, pushes to it
   and opens pull requests as Muxxy's GitHub App.
4. Each pull request and its merge commit name the change's authors by GitHub login.
5. A finished pull request waits for a second person: the sysadmin or a Muxxy dev who is not one of its
   authors. That person finds it in Needs you, reads the change and presses Approve and merge or Send back.
   A pull request that touches a held path waits for the sysadmin.
6. When the sysadmin sets a Muxxy dev back to user or ends the account, Muxxy cancels that person's tasks on
   Muxxy's repo and closes their open pull requests there, each with a comment that says why.

## Rules

1. **On Muxxy's repo, Muxxy's GitHub App writes.** No goal on Muxxy's repo uses a person's GitHub access, the
   sysadmin's included.
   - One read rule, `acting.of(goal)`, answers "" for a goal on Muxxy's repo, and every reader of `acts_as`
     uses it. Stored values stay as they are, and no data moves. Act as me (`acts_as_api.py`) answers 422 on
     such a goal.
   - A goal has one `acts_as`, so a goal that names Muxxy's repo names no other repo. `goal_repos` and
     `muxxy_devs.may_hold` refuse a second one, with the remedy: start another goal for it.
   - The App needs every permission the code asks of it on Muxxy's repo, taken from the code's own permission
     sets, workflows write and issues write among them. System health's check of what the App holds
     (`health/checks.py`) names a missing one.
   - The App is never a bypass actor in the repo's ruleset, since a bypass actor skips the checks. The
     sysadmin keeps the admin bypass, for an emergency merge by hand.
2. **The role is the permission.**
   - Reading: for a Muxxy dev, reach's answer (`planner/reach.py`) adds Muxxy's repo as writable, read through
     the App. Every picker and reader of that list follows: `/v1/repos/reachable`, `repo_pick.py`,
     `label_watch.py`, `trackers/github.py` and `github_api.py`.
   - Naming the repo stays `muxxy_devs.may_name`, and connecting GitHub stays required (`CONNECT_FIRST`).
   - Pushing and merging: the publish activity and `merge_pr` ask `muxxy_devs.may_hold` of the goal's owner
     when the repo is Muxxy's. It passes system goals. A task with no goal runs only on the operator key,
     which is the sysadmin's. A former dev's change never lands, paused goal or not.
3. **Nobody merges their own change to Muxxy's repo.** A change that has a Muxxy dev among its authors merges
   only when someone who is not an author approves it, at every autonomy level.
   - A change's authors are the goal's owner when they are a Muxxy dev, and the authors of the issue it came
     from. A new `muxxy_devs.authors(issue)` gives an issue's authors: who wrote it and everyone who changed its
     words, sysadmins left out. Muxxy keeps them on every filing and split. `wrote` answers only whether
     some dev wrote it, so it cannot decide this.
   - So a dev's issue that the sysadmin's goal picks up waits for a second person, even at YOLO.
   - The sysadmin may approve, or any Muxxy dev who is not an author.
   - A pull request that touches a held path (`HELD_PATHS`, `run_service/activities.py`) needs the sysadmin.
     The list gains `samples/temporal-run-task/stack.sh`, which production builds the egress allow list
     from (`services.sh`), as the list holds the Makefile now. A workflow change's push needs the sysadmin too
     (`tasks/workflow_changes.py`).
   - A document goal's fix counts, though today it merges by itself when it changes only the document.
     `AGENTS.md` steers every agent on the repo.
   - For a change by a Muxxy dev, a model's security review never stands in for the approval. The sysadmin's
     own goals and the system goals keep it, as now.
4. **An approval is for one commit.**
   - The approval names the pull request's head commit, and records who approved, as a workflow change's
     approval does (`tasks/workflow_changes.py`). `merge_pr` reads it from the database, works out the
     authors itself, and merges only that commit.
   - A new head cancels the approval, unless the pull request's own diff is unchanged (`moved_files`).
   - On Muxxy's repo, `by_operator` skips the held-path check only when the approver is the sysadmin.
   - Send back returns the change with a comment only its authors read. It never reaches an agent's prompt, so
     the approver writes no part of what they approve.
   - The operator key counts as the sysadmin's approval. A service's merge, the Task Manager's included, never
     counts.
5. **Waiting for approval is a person's hold.** It is a hold in `said.HELD` that `failures.of` sorts as a
   person's, so the Task Manager leaves it alone and spends no tries on it. Its text names who may approve,
   and links the pull request. Needs you (`planner/needs.py`) lists it for each person who may approve. The
   author sees no Merge button on their own change. A task that waits for another person's pull request on the
   same files (`scheduler/admission.py`) links it the same way.
6. **The sysadmin can stop any goal on Muxxy's repo.** From the goal's page they pause it and cancel its
   tasks. Today a sysadmin sees no other user's goals (`owners.may_see`), so only the kill switch or removing
   the role stops a runaway goal.
7. **Taking the role away stops the work.** Setting a Muxxy dev to user (`users.set_role`) and deprovisioning
   both cancel the person's tasks on Muxxy's repo and close their open pull requests there. Making them a
   sysadmin stops nothing.
8. **The repo shows each author's login, never their email.** Muxxy stores the GitHub user id at connect,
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
- Own merge: the author's Merge answers 403 with the remedy, ask another Muxxy dev or the sysadmin. At YOLO the
  model's merge waits. A dev who is not an author presses Approve and merge, and it lands. On a held path,
  that dev's approval answers 403 and the sysadmin's lands it. The sysadmin's own changes and the system
  goals' changes merge as now.
- Authors: a change from a dev's issue in the sysadmin's YOLO goal waits. A dev who edited a Jira issue's words
  is its author and cannot approve the change.
- Commit: a push after approval cancels it, unless the pull request's diff is unchanged.
- Hold: the Task Manager makes no move on a change waiting for approval.
- Document: a dev's document fix on Muxxy's repo waits for a second person.
- Workflow: a Muxxy dev's workflow change waits for the sysadmin to approve its push, at every level.
- Role: with the role removed between approval and merge, the merge does not land. Muxxy cancels the person's
  tasks on Muxxy's repo and closes their pull requests, each with its comment.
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
src/meta_harness/health/checks.py, src/meta_harness/owners.py, src/meta_harness/scheduler, tests,
console/src/features/admin, console/src/features/goals, console/src/features/tasks,
console/src/features/overview, docs/technical-design.md
