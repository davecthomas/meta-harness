# Overview: what needs me, what's running, what changed?

Status: implemented.

The Overview displays decisions made by the services that own the work. It
never infers status from activity, classifies a goal, or asks a model to
describe current state. Ask runs only when someone sends a question.

## Page

1. **Needs you** shows the Inbox's `/v1/needs` items, wording and actions.
   Show "All good here." only after a successful read. A past request for
   approval in Activity never puts work here.
2. **Open goals** lists each goal once, with the same standing as its detail
   page. The planner supplies “Watching for new issues” for an active watch
   with no work or blocker. Closing the last issue does not close the watch.
3. **Activity** shows only the 10 newest entries from the **last 24 hours**.
   Show local dates and times and an icon for each action, using the Board's
   icons where they match. Remember whether the reader folded the section.
   The window never resets at midnight or on a visit. The cutoff applies
   to history, not open goals or needs. Include issues picked up, tasks started
   or stopped, PRs opened or merged, watch changes and goals met. Leave out
   routine checks, model calls and unchanged status. Use past tense. A merge
   says what merged, not that the issue closed or that the goal finished.
4. **Spent today** shows task spend in USD from `/v1/overview/spend-today`,
   labeled with the UTC day. Never add monthly and lifetime budgets together.
5. **Active users · Last 24 hours** is for sysadmins only. Show the distinct
   count across Muxxy, one row per account, latest work first, and totals
   for those accounts. Link to [User activity](/sysadmin/users?tab=activity).

## Active users

Use the shared User activity rule in `planner/user_activity.py`. A goal
started or met, a task created, a document reviewed, a PR merged or spend
recorded counts as work. A known PR creation counts as work in both views.
Only the Overview shows how many PRs Muxxy created. The historical chart
omits that count because older PRs can lack creation records.
Exclude System. This measures work for an account, not sign-ins.

Beside each account and its latest work time, show:

- **Open goals now:** the owner's open goals, using the User statistics
  rule. An idle watch counts.
- **Open PRs now:** distinct PRs for the owner's tasks that are still open,
  including drafts and PRs opened before the window. Use the planner's PR
  state. Canceling a task need not close its PR.
- **PRs created in 24h:** distinct PRs Muxxy created for that owner in the
  rolling window, even if already merged or closed. A new PR that's still
  open counts in both columns. Reopening it never counts as creating it.

`GET /v1/sysadmin/users/activity?window=24h` runs one server-side summary
query over stored records. Use timestamped sources, including costs, not
calendar buckets. Return the cutoff, account rows and totals, never another
user's work details. Enforce `user_activity` access on the server. Other
roles neither request nor receive this data.

Record the code host's original creation time and creating task once per
host, repo and PR number at publication. Recover the same facts on retry.
`record_published` can emit `pull_request_opened` for an existing PR, so
neither that event's time nor the task's current PR URL proves creation.
The planner checks for missing records at startup and every five minutes.
It includes PRs that already merged or closed and ones a task no longer holds.
It checks the host's timestamp and the opening run in the description.
If it can't verify a PR, the row and total show how many remain unverified
alongside the confirmed count. Opening the Overview never queries the code host.

Events trigger a fresh query, never a counter update. The planner follows
`users`, `goal`, `task` and `spend` changes across the deployment. Goal
changes and PR opens, closes and merges already signal `goal` or `task`.
Ensure that recording a creation or detecting a reopen also signals a change
after the write. Notify sysadmins through `user_activity_changed` on the
existing stream, with no names or work IDs. The shared store refreshes the
summary on that signal and once a minute for quiet expirations and costs
posted without an event. The feed has no pace: the page drops each entry as
it turns a day old.

## Every mention is a link

The service supplies each activity entry as an event ID, time and ordered
text and link parts. Include the related issue, task, PR and goal whenever
known. Link each occurrence, including repeated names, secondary lines and
each issue in a group. A row-wide link or “Open the goal” cannot substitute
for individual links.

- A goal title opens `/goals/{id}`. A task name opens `/tasks/{id}`.
- An issue key opens that issue in its tracker. For an internal issue or a
  tracker without a URL, provide a Muxxy link that opens that exact issue.
- A PR opens its recorded code-host URL. Include the repo when numbers could
  be confused. Never guess a destination from a number or title.

Only include records the reader may see. If the service cannot resolve a
destination, omit that reference, or the entry if its subject is missing.
Keep links keyboard accessible and let them wrap on narrow screens.

## Updates and checks

Read current records and recent history on entry. Use the console's existing
change stream and shared store to refresh affected reads. The stream signals
what changed; it carries no display text. The server selects and words
Activity entries from recorded events. On reconnect, refresh current state
and recover missed entries once, by event ID. If a read fails, mark the last
answer as out of date rather than reporting zero.

Check that a resolved approval disappears from Needs you but stays in history;
an idle watch agrees with its goal page; and a merge with all four references
has four distinct, correct destinations. Repeat with two issues in one entry,
an internal issue, and a reconnect that delivers the same event twice.
Verify that another user's private task updates the sysadmin count without
exposing the task, and that a quiet account drops out after 24 hours even
when no new work arrives. Verify that retrying publication counts one PR,
merging it changes only the open count, and an older open PR counts only
as open.
