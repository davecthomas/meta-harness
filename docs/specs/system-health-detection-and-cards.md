# System health: problems that are real, and cards that say what to do

## What production listed on 2026-12-10

`GET /v1/sysadmin/health` served 93 problems. 24 were marked as needing a sysadmin: 13 setup, 5 outages, 5 defects
and 1 a task's own. Each was read against the code that logged it.

How System health finds problems:

- **A task's own state is listed as Muxxy's fault.** `supervisor/stops.py` logs every task that stops stuck as a
  warning marked `defect`. One task's failed work was logged 80 times in a day. It became a high defect, was filed
  and was offered a fix, and the fix has nothing to change.
- **A problem never ends.** A problem is listed for a week after its last sighting (`store.listed`), and a setup
  problem needs a sysadmin for all of that week (`store.attention`). "System health is off: assignee is not set
  yet" was last logged on December 5 and still asked for a sysadmin on December 10.
- **One cause makes many cards.** A problem is one log line in one file (`problems.signature`). The GitHub App's
  missing access to Actions was five setup cards, and its missing access to code scanning alerts was three. The
  event service not answering was two outage cards and a defect card.
- **A filed issue names a cause the log does not show.** The `health_issue` prompt asks for "where the fault most
  likely is and what to change, from the code around the line that logged it". That line reports the failure, so
  the draft blames the log call. One filed issue asks for a new message template, for a request that timed out.
  Another asks for a fix to the format arguments of a log call that formats correctly.
- **A filed problem keeps Fix it once the sweep stops calling it a defect.** `rules.state` leaves a filed problem
  as it is. The request that timed out is an outage now, and its card still offers a fix.

What its cards tell the sysadmin:

- **The fix button says "File and fix it" on a problem that is filed.** `store.fix_label` reads `issue_ref`.
  `moves.rank` hands it the served problem, which holds its issue under `issue`.
- **Most setup cards have no button that fixes them.** 45 log calls are marked `setup`, and 5 name where the
  setting is fixed (`fix_at`). Seven of the 13 open setup cards offered Open logs alone.
- **A setup line the sysadmin cannot fix.** Filing a security alert in Jira failed 41 times in a day with "no Jira
  project is named ... Choose it when creating the goal". That filing is for no goal (`trackers/router.for_repo`),
  so the sysadmin has no setting to change.
- **Every setup card gives the same next step:** "It clears once the setting or permission it names is fixed,
  which a sysadmin does." Every outage card gives one too: "It clears once the system it depends on is back. A
  sysadmin may need to check that system."
- **Open the GitHub App opens the wrong page.** `github.com/settings/apps` lists the apps of the person signed in.
  An App that an organization owns is under that organization's settings.

## Change

### Only Muxxy's errors are problems

A task's state logs at INFO with no problem mark, keeping its words: a task that stops stuck
(`supervisor/stops.py`), the Task Manager's decision on a task (`supervisor/loop.py`), a run that ended unresolved
or with failed checks, and a task held for budget (`run_service/workflows.py`, `tasks/service.py`). The task's own
page and the list of what needs the operator already say those. A failed read or write for a task stays a warning.

Paths: src/meta_harness/supervisor, src/meta_harness/run_service/workflows.py, src/meta_harness/tasks/service.py,
src/meta_harness/health/rules.py, tests/supervisor, tests/health, docs/technical-design.md

### A card is a cause

`health/causes.py` says what a setup or outage problem is about, from what its record carries:

- A GitHub App permission that is missing (`code_hosts.GrantMissing.permissions`).
- A setting, by where it is fixed (`SettingError.fix_at`, or the log call's `fix_at`).
- A system that did not answer (`outside.classify`).

A problem with none of these is its own cause, as now. The Health page serves one card for each cause. The card
adds up the counts of its problems and lists the places that logged it, and dismissing it dismisses them together.
Code writes its title from the cause: "The GitHub App has no access to Actions".

Paths: src/meta_harness/health, src/meta_harness/planner/health_api.py, console/src/features/admin, tests/health,
docs/technical-design.md

### Each sweep decides whether a problem still applies

`rules.applies` is the one decision. The Health page and `GET /v1/needs` both read it.

- A cause Muxxy can check applies while the check fails. `github_app.may` reads what the App's installation
  grants. The settings check holds each bad setting until it is fixed (`fallback.py`).
- Any other problem applies while it was seen in the last hour, for an outage, or in the last day.

A problem that no longer applies stays listed until its week ends. Its card says "No longer applies" and the
reason, such as "The GitHub App has the permission now" or "Not seen since December 5". It has no buttons. It needs
no sysadmin, makes no need and starts no fix. A new sighting makes it apply again, with its buttons. A problem
whose fix is under way keeps the states it has (`health/verifying.py`).

The sweep records `health_problem_changed` when a problem's answer changes, so every open page follows.

Paths: src/meta_harness/health, src/meta_harness/planner/actions.py, src/meta_harness/github_app.py,
console/src/features/admin, tests/health, tests/planner, docs/technical-design.md

### An issue says what is known

- The `health_issue` draft gets the frames of the exception the record carries, and names a cause only from them.
  The report of a problem gains those frames in a new version of its event. For a record with no exception, code
  writes the Fix section: find why this happens, starting from the code that calls the line, since the line only
  reports it.
- File issue and Fix it are offered for a defect alone (`store._buttons`). When the sweep gives a filed problem
  another kind, `filing.follow` says so on its issue, once.

Paths: src/meta_harness/health, src/meta_harness/problems.py, src/meta_harness/events/types.py, config/prompts,
tests/health, tests/events, docs/technical-design.md

### A card says what to do

- `store.fix_label` reads the served problem, so a filed problem's button says "Fix it".
- Every setup problem names where it is fixed: its log call passes `fix_at`, or logs a `SettingError` that has
  one. A test fails a `setup` mark with neither, and the same pull request gives each one it fails its place. A
  line with no place a sysadmin can go is Muxxy's own fault and is marked `defect`, as the security alert filing is.
- `destination.button` opens the App's own permissions page, built from the App's owner and name (`GET /app`).
- `store.next_step` for a setup card is its cause's remedy, written by code: what to grant or set, and where.
  For an outage card it is since when the system did not answer and what that stopped.

Paths: src/meta_harness, console/src/features/admin, tests/health, tests/test_problems.py,
docs/technical-design.md

## Tests

- A task that stops stuck, a run that ends unresolved and a task held for budget log nothing at WARNING or above.
- Five problems that carry the same missing permission are served as one card with their counts added up, and
  dismissing the card dismisses all five.
- A setup problem whose permission the installation now grants is served as "No longer applies" with no buttons,
  and `store.attention` and `actions.for_health` both leave it out.
- An outage last seen 61 minutes ago no longer applies, and one seen 5 minutes ago does. A new sighting of the
  first brings its buttons back and records one `health_problem_changed`.
- A problem that is fixing or waits on its deploy is served as it is now, however long it has been quiet.
- A draft for a record with no exception has the Fix section code wrote, and the model's draft names no cause.
- A filed problem the sweep now calls an outage offers no Fix it, and its issue gets one comment that says so.
- A served problem that is filed has the fix label "Fix it".
- A log call marked `setup` with no `fix_at` and no `SettingError` fails the test.
- A setup card's next step names the permission or setting and where it is changed.
