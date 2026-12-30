# System Health asks for help only while a problem needs it

## What the operator sees

Open **Needs attention** to see current problems that require a decision. Each card answers:
What failed? How often? What still fails? Why do I need to act? What would remove this card?

Suppose a page took five seconds to load once. Over the next six hours all 20 reads took less than 500 ms.
Move the warning to **Expired** and say why. If nobody tried the page again, keep it in **Watching** for now.
If slow reads continue and a sysadmin must act, explain the decision in **Needs attention**.

This spec changes how Muxxy opens, ranks, expires and acts on System Health problems across all services.
It proposes one decision service inside the planner. The thresholds below are starting values for a trial.

## Why the current list grows

The edge warns on the first slow read of each route, then at most once an hour per process.
The planner counts warnings. It cannot tell one slow read in 1,000 from one in two.
It can show a Watching card under Needs attention for a day simply because the card offers File issue.
An old `unsure` verdict can also put it in Needs you.

In a production sample, slow reads accounted for most sightings. After six hours without a qualifying warning,
some routes had fast traffic, some still had slow responses and others had no traffic.
Many routes warned again the following day. A single age cutoff would both hide live problems and keep obsolete ones.

Cloud Run measures the whole response. The edge times the start of the answer.
Validate the rules against the edge's own measurements before switching. Use synthetic traffic in tests.

## One decision service

`src/meta_harness/health/` owns the decision. Move the health sweep out of the planner's goal turn into its own `passes.every`.
No new network service, database or polling loop. Every service reports observations through the event service.
Only the planner turns observations into problems. A producer never tells an operator to file a System Health issue.

- `health/policy.py` owns the registry of signal types and the pure function
  `decide(evidence, previous, policy, as_of) -> Decision`. Each type supplies its measurements and rules there.
  The function reads no clock, database, environment, model or network. Live decisions, replay and preview call it.
- `health/service.py` gathers facts, runs the policy, groups related decisions and commits the result.
  It reassesses on new evidence, operator choices, config changes, repair changes and elapsed deadlines.
  Check due decisions at least once a minute even when no events arrive. Never wait on goals, trackers or models in that pass.
  Run remote checks separately. Give each decision a validity deadline: the next rule boundary or coverage deadline, whichever comes first.
- `health/store.py` owns persistence. Save the decision, evidence position and pending change notification in one transaction.
  Serialize updates per key. Retry notification delivery with a stable event ID. Replaying the same input produces no second action.
- Producers may measure, batch and retry. Owners of tasks, settings, deployments and outages supply facts.
  They keep their operational duties. For example, `outside.py` still tells the scheduler when to wait.
  Only the health service decides whether that outage needs a System Health card.

A new signal must register its key, evidence source, expected reporting interval, rule, recovery test and action owner.
Reject an incomplete registration in tests. Unrecognized reportable logs enter the generic rule with their original signature.
An unknown event version cannot authorize work. Record a coverage gap for the affected source.

## What counts as evidence

An **observation** says what happened. A **problem** groups observations of the same cause and scope.
An **episode** starts with the first qualifying failure after expiry. A **decision** says where that episode stands now.
Only entry into Active opens a live problem. A raw warning, a new summary and an issue edit never open one by themselves.

Keep `problems.signature` and its aliases for tracker links and operator choices. Add a scope where a signature alone mixes causes:

- Slow read: installation, method and normalized route. A release does not change this key. Remove query strings, private values and resource IDs.
- Setup: service and setting, or installation, permission and required level.
- Outage: dependency and affected operation. A working operation cannot clear a different operation.
- Other logs: reporting service and signature. Link matching task failures across services by operation or failure ID.
  Count each final operation once across retries, reporters and batches. An uncorrelated batch counts at most once for recurrence.
  Count distinct affected tasks. Count a named goal once only if none of its affected tasks already counts.
  Require confirmed impact for spread. Names in a log alone do not qualify.

Use UTC occurrence time, a stable source ID, a unique observation ID, scope, outcome and count.
Keep receipt time separately. Deduplicate before counting. Accept final errors and non-retry warnings under `problems.reportable`.
Keep retry attempts, user refusals and duplicate library reports out. Log level alone sets no priority.

Change `problems.Reporter` to send bounded batches at least once a minute while it holds records.
Include actual first and last occurrence times, counts and affected IDs per interval. A shutdown flush adds no occurrence.
Never assign a batch's combined IDs to its newest failure. Reject invalid counts, timestamps or scope at intake.
Keep ambiguous legacy batches for history only when they cannot establish the time of a new failure.

Use `health/deploys.py` windows for every calculation, including last failure, successes, spread, duration and reopening.
Exclude restart-window observations on both sides of a rate. Keep them in history under Deploy.
Direct setup checks and confirmed blocked work still count. Never suppress monitoring failures, confirmed loss or reconciliation duties during deploys.
Split batches at window boundaries where possible.
If a batch straddles a boundary without separate counts, mark that interval incomplete.

Use half-open lookbacks `(as_of - window, as_of]`. Evaluate the newest complete interval after the event settling delay.
Apply thresholds before rounding. Break timestamp ties by source sequence. An unordered tie cannot prove recovery.
Late data can correct history. It cannot override a newer recovery or revive an episode with evidence from before its end.

## Decision order

Store freshness separately from kind, priority, dismissal, tracker status and fix progress.
Each evaluation follows this order:

1. Remove duplicates and ineligible evidence. Check the task owner's current status and cause.
   Maintain a linked impact decision while work remains blocked. A passing permission check cannot release blocked tasks.
   Only their owner can confirm release. A task ID in a message does not prove a block.
2. Apply a newer authoritative recovery to the matching symptom only. A later failure wins over an older pass.
   Individual fast reads contribute to the rate. They cannot clear a route by themselves.
3. Check coverage for the evidence the rule requires. Without coverage, use **Unknown** unless direct evidence already decides the case.
4. Apply the signal rule below. Evaluate recovery before promotion. Recompute priority on every pass.
   Expired, Unknown and Watching have no current priority. Keep the peak priority in history.
5. Apply operator choices, group active causes and decide the action. A button never makes its own card actionable.

Open or promote a symptom only when it fails again, first meets its entry rule on a failure, or an owner confirms current impact.
Time alone may lower priority or expire a symptom. Dropping fast samples from a window cannot raise priority or authorize work.
Missed reporting deadlines are evidence about monitoring only. Replay evaluates observations in time order with the same rule.

**Watching** means the evidence falls short of an active problem. Keep it searchable and out of the attention list.
**Active** means a rule still holds. It can be normal, high or critical.
**Expired** ends the episode. Record the time and one reason: recovered, quiet, no further traffic or superseded.
Only recovered claims a successful check. A new qualifying failure starts a new episode under the same key.
Reset priority, episode counts, assessment and pending actions. Retain the rolling traffic sample and shared-work history described below.
Neither can start an episode without a new failure. Preserve active impact, safety holds and repair history across episodes.

**Unknown** means Muxxy cannot tell. Each source reports how far its observations are complete, even during idle periods.
For continuous sources, use the earliest required source's complete time. A missing interval, failed read or lag over five minutes breaks coverage.
For scheduled checks, use the next expected run plus its declared timeout. The first miss means Unknown.
Two consecutive misses raise the monitoring problem to high. Persist the last run and failure streak beyond raw retention.
Show one monitoring problem per affected source, with the last good time and the number of affected problems.
Keep the last known status visible under Unknown. Never report a clean system while coverage is missing.
Pause quiet timers, expiry, verification and new automation for affected decisions. Replay missing intervals on recovery.
If data was lost, require a new complete observation window or a direct check. Do not count the gap as healthy time.
The monitoring problem uses the pass and cursor status directly. It requires no event from the failed source.
On every read and command the same service checks the decision deadline and the last successful health pass.
Reevaluate overdue decisions or return Unknown and deny new work. If the pass stalls for two minutes, report that failure on reads.
Cap Health and Needs caches at the earlier of their decision deadline and one minute.
Use a shared `useData` pace for this missing-event case. Show a failed read as stale, never as a current all-clear.
The planner records pass completion, event round-trip checks and reader progress outside the event stream.
Publish these health indicators to Cloud Monitoring every minute. Alert on missing reports, a stalled pass or failed event delivery.
Configure the sysadmin destination through the platform stack. Test delivery without the planner or event service before switching.
The monitor never classifies individual problems.

## Slow reads

Replace the page and many-page warnings in `edge/slow.py` as inputs to this decision.
Measure every eligible `GET /v1/` response below status 400 until its answer starts, streams included.
Count final timeouts and 5xx responses separately as availability failures, even if the handler returns without logging.
Exclude user refusals. Feed service failures into the matching outage or defect rule once per request.
Link availability to latency. Never call a route recovered while availability fails or remains unknown.
Group by normalized route and UTC minute. Keep the existing route bound.
Treat overflow as missing attribution. Its pooled counts are diagnostic only. Exclude them from decisions, grouping, filing and verification.
Each edge instance sends total eligible reads, slow reads, slowest duration, first and last slow times and measurement version.
Send coverage separately so zero reads differs from missing data. Merge counts across instances before computing rates.
Do not log one event per request. Old warnings and new measurements must never count the same read twice.

Track each producer by instance and boot ID. Register it before accepting traffic. Number batches and acknowledge the final sequence on shutdown.
Compare with an independent inventory of serving revisions and request totals. A missing registration, sequence gap or unclean exit makes affected intervals incomplete.
Retire a missing producer at its last confirmed boundary. Require a fresh complete window after the gap.
If the platform cannot establish coverage, return Unknown. Do not treat scale-to-zero as idle without independent confirmation.

Use all eligible reads in the last six hours, including fast traffic before the episode.
After expiry keep the denominator but count only new slow reads toward the new episode.
A read is slow only when it exceeds 500 ms. For each minute ending `age` minutes ago:

```text
weight = 2 ^ (-age / 120)
slow share = sum(weight * slow reads) / sum(weight * total reads)
```

An empty denominator gives no rate. Show raw counts alongside the weighted share.
Count distinct five-minute UTC intervals containing a slow read. Require at least five minutes between first and last slow reads for either entry test.
Include only completed minutes. Incomplete minutes cannot satisfy the test.

- **Watching:** the first slow read starts observation. Fast traffic alone creates no episode.
- **Active, six-hour test:** at least five reads, slow reads in at least two intervals, a slow read within the last hour
  and a weighted slow share of at least 10%. All conditions must hold.
- **Active, short test:** in the last 15 minutes, at least ten reads, at least 50% slow by count and two affected intervals.
  Either entry test suffices. This catches a sustained slowdown after hours of fast traffic.
- **High:** the short test passes, or the six-hour test passes with at least ten reads, 25% weighted slow share and three affected intervals.
  A single extreme duration stays visible in the details. It cannot prove persistence.
- **Demotion:** if the high test fails, return to normal while Active. If the active test fails, return to Watching.
  Decay alone cannot reduce a ratio when traffic stops. The one-hour condition bounds that case.
- **Expired:** six hours without a slow read or availability failure and at least ten eligible reads in that window means recovered.
  After 24 hours without a slow read, expire even with fewer reads. Say quiet for sparse traffic or no further traffic for zero reads.
  Count only covered time. Keep observing the route after expiry.

When three or more active routes have slow reads in the same five-minute interval within the last hour,
show one slowdown card with the contributing routes and their individual evidence. Use the highest member priority.
Merge groups that share any member until none overlap. Grouping changes presentation only.
Do not count the summary as another failure, open another issue or verify one route from another.
Keep existing issue links and distinct required actions visible. Split the card when the condition ends.

## Other signals

These rules use the same decision order. A direct check must identify what it tested and when.
Reading an old settings report again does not advance the check time.

- **Setup.** A named invalid setting or missing permission opens Active immediately.
  A fresh failing check keeps it active regardless of age. A matching passing check expires it on that pass,
  even inside the first hour. Check permissions and report effective settings every five minutes and after changes.
  A source that stops reporting goes Unknown. For setup with no direct check, keep the first report active for 24 hours
  after the last failure, then expire as quiet. Show that no check exists.
- **Dependency outage.** Open Active when the dependency reports a matching outage or three final failures occur
  within five minutes without a later success. One or two failures stay Watching.
  A successful retry of the same operation clears the local symptom. A provider status change alone cannot clear a local failure.
  While a fresh outage check still fails, keep it active. With no such confirmation, move to Watching after five quiet minutes
  and expire after one covered hour. External outages that Muxxy can only wait out need no operator.
  Open a separate defect only if Muxxy's own handling failed.
- **Defect or unclassified failure.** Watch the first report. Open Active after two independent failures within an hour
  or failure in three distinct hourly intervals in the last six hours. Require a failure within the last hour.
  When neither test holds, return to Watching. Expire after 24 covered hours without a failure.
  A successful repeat of the exact failed operation clears that instance. Other failing instances still count.
- **Work.** Leave a task's own failure on the task. Ten distinct affected units in a rolling week across episodes qualify as a shared pattern.
  Apply the defect rule to current evidence before surfacing that pattern. Keep it for human review only.
  A confirmed Muxxy fault blocking work uses the impact rule below even on the first task.
- **Scheduled checks.** Register the expected interval and timeout. A failed run starts Watching. Two consecutive failed runs open Active.
  A successful run expires it. A missed run is missing coverage, never a pass.
  Do not expire a weekly check during the six days before it runs again.
- **Event delivery.** A failed arrival check, confirmed event loss or a missing announcement opens a monitoring problem immediately.
  A passing check clears arrival trouble. For loss or missed changes, require reconciliation or an explicit record of irrecoverable loss
  and a successful new check. Keep the historical loss count separate from current status.
- **Repair.** A filed issue, pending deploy, inconclusive assessment or previous regression never refreshes the symptom.
  Track a failed filing or repair that still needs a person as a separate active action.
  End that action on success, withdrawal or when its prerequisite ends. Preserve existing fix verification and tracker history.

## Criticality

Normal is the starting priority for an active problem. Use the highest matching level:

- **Critical:** a current owner check confirms a deployment-wide block on starting or completing work,
  or confirms at least three independent units currently blocked by the same Muxxy fault.
  Confirmed unreconciled event loss is also critical. Notify a sysadmin immediately.
- **High:** one confirmed blocked unit, a continuous coverage failure, two missed scheduled checks, a confirmed regression,
  or the slow-read high rule. For active generic defects and shared patterns, also use the existing `high.*` settings:
  20 independent failures or three affected units in 24 hours, or six hours of continuing failure.
  Measure the latest run from first to last qualifying failure with no gap over two hours. Silence cannot raise a defect's priority.
- **Normal:** any other active problem. A setup action can need a person at normal priority.

A direct block opens Active immediately at the matching level. A fresh owner check releases that override when the block ends.
Recompute from remaining evidence. Remove the extra day at high priority. Never promote from an old count alone.
Neither a severity change nor a config change grants permission to spend, merge, reopen or start a fix.

## What needs a person

The decision returns an action code or none, its owner, allowed commands, the recommendation and the reason.
An active, undismissed problem needs attention only for a current human action:

- Repair a setting, restore an internal service, reconcile missing evidence or address a critical block.
- Decide on a high defect when filing requires approval, a check cannot decide or automatic filing failed.
  A normal defect with no confirmed impact remains in Active without an ask.
- Resolve an outstanding repair step or a hold on a fix. Keep existing safety checks on who can send or start it.

Apply the code verdict to filing only. `unsure` cannot create a need on its own.
`not_a_bug` prevents automatic defect filing. Neither verdict can clear a live operational failure.
An automatic fix still requires a current high or critical defect, a qualifying code check and all existing permissions.
Keep the post-deploy evidence requirement, budgets, holds and limits on repeated attempts.

Keep dismissal separate from expiry. A timed dismissal lifts at its deadline or a rise to high or critical.
A permanent dismissal lasts until undone. Preserve chosen kinds. Choices cannot invent evidence or force an expired card back into Active.
Dismissal suppresses routine asks and automation. A rise to critical still sends one safety alert.
Keep a dismissed critical condition visible in system status with its dismissal reason.
Send one notification per episode and action on entry, or on escalation to a new peak.
Use an explicit notification ID per recipient, episode, action and peak. Keep delivery receipts across switches.
`Inbox.tsx` must not infer health notifications from newly visible list keys. Refreshing or regrouping never notifies.
Remove an obsolete ask everywhere. A later episode may notify again.

## Commands and queued work

Every command names the selection the caller saw: generation, scoped key, episode, decision revision and action.
Group commands include every selected member and revision. Lock the keys in stable order and compare the entire membership.
Reject the whole command if any identity, permission or allowed action is missing or stale. Return the current reason.
This includes old clients, voice confirmations, Dismiss, Undo and Change kind. Never silently resolve an old signature to the latest episode.
Keep the revision stable while only display counts change. Change it whenever eligibility, membership or required confirmation changes.

Record which episode and decision authorized each health-created issue, split part, task and retry.
The service checks current evidence and existing permissions at each claim, before paid preparation and before each external step.
This includes `issue_builder`, move retries in `filings`, assignment, labels, reopening and returning excluded issues.
Record each successful step under an idempotency key. If an external call races expiry, reconcile its result without authorizing the next step.
Never undo a person's tracker edits. Do not start work from a label alone.

Check again on self-healing intake, scheduler admission and every run start or retry, including a direct task API call.
Use the planner client. The planner serializes expiry with a one-use start claim for the exact task and attempt.
Before dispatch, store the intent and stable Temporal workflow ID with the claim. Consume the claim once at dispatch.
If authorization fails before dispatch, release reservations and hold the queued work without spending.
If the dispatcher crashes or loses the answer, reconcile that workflow ID with Temporal before retry, release or retirement.
An accepted start belongs to the original attempt. If no start occurred, require fresh authorization and reuse the same workflow ID.
Reject duplicate starts. While the outcome is unknown, keep the reservation and flag overdue reconciliation for an operator.
Retire unstarted work when its episode expires. Do not let a held child keep a goal open indefinitely.
An already running attempt may finish. Expiry never closes a ticket, cancels running work or verifies a fix.

## Verify a fix

Begin a separate check at the actual deploy time. Exclude deploy noise. Track the same operation and scope as the fix.
Require 24 consecutive covered hours without a qualifying failure **and** a successful test after the deploy:

- For latency, require ten eligible reads, no slow read or availability failure during the quiet day and a passing recovery test.
- For a scheduled job, require a successful scheduled execution. For setup or an outage, require its matching passing check.
- For a defect, require a successful repeat of the affected operation or a targeted regression test against the deployed version.
  If no direct test exists, leave verification pending for a person. A quiet log cannot verify a fix.

Start the quiet day again after any relevant failure or unrecoverable coverage gap. Require success after that boundary too.
An isolated slow read delays verification. Confirm regression only when post-deploy evidence alone meets Active for that symptom.
Count a confirmed regression once per deployment. Reopen only for a current regression with a matching `bug` verdict and tracker permission.
Keep the existing human hold before any new fix. A pre-deploy sample, a single watch signal and an old verdict cannot reopen an issue.

## Configuration and explanations

Extend the versioned `system_health` document and **Configuration > System health**. Keep the existing filing settings
and `high.*` keys. One typed schema supplies shipped defaults, allowed ranges, units, descriptions and validation to all readers.
The policy registry links each rule ID to its fields. No client keeps a second default.

- Expose the latency cutoff, both windows, half-life, recent interval, minimum reads, affected intervals, elapsed spread,
  slow shares, recovery sample, quiet limits and grouping count. Seed the cutoff from the existing `MH_EDGE_SLOW_READ_SECONDS` value once.
  A cutoff change starts a new measurement version. Never compare counts gathered under different cutoffs.
- Expose recurrence, spread, duration, quiet limits and check deadlines by signal family.
  Show fixed safety rules read-only with their reasons. No editable formula, raw query or model prompt.
- Require finite positive durations, positive whole counts and percentages in `(0, 100]`.
  Require the recent interval and half-life to fit the observation window. High thresholds cannot be lower than entry thresholds.
  Recovery cannot precede the end of the recent interval. The idle limit cannot precede recovery.
  Reject impossible interval counts, unknown keys and windows longer than retained evidence.
- Validate on save and startup. Older documents inherit new defaults. Reject invalid edits with field-level reasons.
  On unreadable policy, keep the last valid version visible, flag the setting and suspend new automated work.
  Without a valid version, serve Unknown and the settings remedy. Never silently widen automation.

Extend the current health preview to compare the saved and draft policies against the same frozen evidence and clock.
Show which episodes would open, escalate, lose priority, expire or change their ask. Include before and after values,
missing samples and the reason for each difference. If a changed cutoff cannot be replayed, say which measurements are missing.
Preview saves nothing, calls no model and starts no work. A sysadmin can save or roll back through normal config history.
Record who changed what and when. Reevaluate on activation. Require fresh qualifying evidence before a policy change starts automatic work.

Each card explains the winning rule, its inputs and the next condition that can change it. For example:

> 12 of 30 reads exceeded 500 ms in six hours. Recent reads count more. The weighted share is 42%.
> High starts at 25% with at least ten reads and three affected intervals. Four intervals had slow reads.
> After an hour without a slow read, this moves to Watching.

Show the policy version, last valid failure, latest check, coverage time, excluded observations and next evaluation.
Link to the matching field for a sysadmin. Use shared display helpers. Keep raw messages, task details and settings behind current access rules.

## Replace the other decision paths

- `health/rules.py`, `store.py`, `moves.py`, `causes.py`, `checks.py`, `trend.py` and `event_checks.py` contribute facts
  or use the one decision. Remove independent age gates, priority holds, recommendations and attention tests.
  Retire the duplicate age rule in `problems.recent`. Keep trend graphs descriptive.
- `planner/actions.py` and `needs.py` map the decision's action to the shared Needs you list.
  Route matching `for_settings` reports through the same setup decision. Keep one fix link and preserve unrelated settings actions.
  Group only eligible members before counting. Expired or dismissed members cannot hide a current one.
  `health/brief.py`, `planner/informs.py`, Inbox, browser notifications, voice and goal links use the same episode and action IDs.
  Keep historical notices as history. Suppress obsolete action buttons.
- `health/filing.py`, `assess.py`, `summary.py`, `verifying.py`, `goals.py` and the planner's self-healing paths
  consume the service's permission for new work. They report outcomes. They never infer freshness from issue state.
- `planner/health_api.py` serves the decision on existing reads. Add episode ID, revision, freshness, current and peak severity,
  reason code, evidence summary, policy version, timestamps and permitted actions. Keep legacy fields as projections during rollout.
  `applies` means Active. Never map Unknown to a verified recovery.
- `HealthPage`, `HealthFilters`, `healthQuery`, `HealthCard`, `HealthBrief`, `HealthEvents` and `SystemHealthView` render server answers.
  Offer Needs attention, Active, Watching, Unknown, Expired, Dismissed and All. Preserve links and search.
  Replace All open's current test for absence of dismissal. Expired includes time, reason, history and any later episode.
  Remove stale priority badges. Keep repair progress and operator choices accessible after expiry.

Register new event versions beside old ones. Publish changes to `health` and `needs` when a decision changes,
including timer-only transitions. A raw observation never triggers a notification by itself.
Use the console's shared reads and actions. A cached tab must update without a reload.

Keep raw evidence for seven days and compact episode history for 30 days after expiry.
Retain open episodes, tracker links, pending verification and lasting operator choices independently.
Cleanup never decides freshness. Add columns and tables through compatible migrations. Apply the existing ownership and row-access rules.

## Clear the existing notices

The switch includes a one-time cleanup of the live System Health log, Needs you and Inbox.
Do not wait for old records to age out. Keep the event log and original service logs intact.
Expired holds the history. Nobody has to dismiss old warnings one at a time.

1. **Preview.** A sysadmin runs a read-only replay at a settled cutoff and policy version.
   Capture source sequences, the evidence clock and the versions of operator choices and repair records.
   Check for missing or late commits, including lower event positions. A maximum event position alone does not prove completeness.
   Include every retained problem, old signature alias, pending health action and health notice still visible to any reader.
   Include rows outside the usual seven-day list. Resolve historical notices by event position and episode.
   Page through the source records. The most recent page of the Inbox is not the inventory.
   Trace every existing filing, split part, task, queued start and retry through filing records, tracker links and goal membership.
   The last issue reference alone misses earlier parts. Backfill their episode links in the candidate generation.
   Hold ambiguous health work for explicit review. Let a sysadmin link it or confirm it belongs to unrelated work.
   Never infer permission from a missing link. Keep confirmed unrelated work outside these checks.
2. **Classify.** Run the same service on the evidence available for each key. A current blocker or failing setup check stays active.
   Move confirmed recoveries and quiet episodes to Expired with their reasons. Move weak signals to Watching.
   Retire a redundant summary as superseded only after linking its members and preserving any separate repair obligation.
   A legacy slow warning has no request denominator. Use complete new measurements or mark it Unknown until enough data arrives.
   Keep ambiguous mappings for review. Never manufacture successful requests, dismissals or checks.
3. **Review.** Show counts before and after, each affected key, old and new action, reason, protected links and exceptions.
   Every source record must have one disposition. Block the switch on missing records or a lost confirmed blocker.
   Require explicit sysadmin approval of this preview. A policy change invalidates it.
4. **Apply.** Build a new generation in bounded, restartable batches. Key each result by run and source record.
   Catch up on events, choices, work changes and elapsed deadlines since preview.
   Pause new health action claims briefly. Reconcile in-flight writes and compare both generations at the same settled cutoff.
   Under the switch lock, recompute changed decisions. Abort for missing coverage, a changed policy or new unapproved removals.
   Release the lock and show the differences for another review. Never copy a stale permission to preserve a preview.
   In one transaction switch readers and action checks, invalidate old commands and record the settled cutoff for each source.
   In that same transaction seed notification receipts for historical items, even those outside the first page.
   Mark replayed decisions ineligible for automatic work. Commit before resuming claims or refreshing readers.
   Require a new qualifying failure after the cutoff or a fresh explicit operator command under all current checks.
   Enforce this on the first live sweep and after rollback. New evidence beyond the cutoff follows normal notification rules.
   Preserve undelivered live alerts from the old generation when their action still applies. Never suppress a new confirmed block.
5. **Verify.** Remove stale asks, pending sends, notification badges and obsolete cards from current views.
   Filter old `health_issue_filed` events in `planner/informs.py` before limiting results, including after cache rebuild.
   Never mark another person's Inbox read. Keep unrelated notices, issue links, existing work and operator choices intact.
   Emit no historical alerts, model calls, tracker writes or fixes from replay.
6. **Undo.** Record the operator, policy, cutoffs, counts and per-key dispositions for 30 days.
   On failure before the switch, discard the incomplete generation. For seven days after switching, continue collecting both inputs.
   Run the previous evaluator without side effects during that period.
   Maintain a current fallback generation. Both generations share durable choices, repair outcomes, action receipts and notification history.
   Roll back through the same reconciliation and switch checks with a new generation ID. Never restore an old command's authority.
   After seven days retire the fallback. Later corrections use a new policy version.

## Rollout and checks

1. Add the evidence contract, coverage records and versioned settings. Keep existing signatures and issue links.
2. Run both policies for four weeks without letting the new policy notify, file or start work.
   Record disagreements by signal type, service, reason and policy version. Mark missing history unknown.
3. Compare daily attention counts, hours in the queue, duplicate asks, confirmed blockers missed and time to detection.
   Measure returns within one, six and 24 hours and at the next scheduled run. Count only cases with complete follow-up.
   Compare against task-owner status, actual request outcomes and scheduled executions independently of either policy.
   Review early expirations against actual attempts. A recurrence alone does not establish a missed incident.
4. Require zero hidden confirmed blockers, zero actions on expired evidence and agreement across all readers before switching.
   Upgrade all command handlers before switching. Execute the cleanup above. Remove the old rules after the rollback period.

Use fixed clocks and fake event, task, tracker and check sources. Test each rule and a caller that must honor it.
Cover exact boundaries and both sides, including:

- One slow read, a burst in one interval, sustained slowness, ten clean reads, no traffic and missing coverage.
  At exactly 500 ms a read is fast. Equal weights at 10% meet the rate test.
- Two failures seconds apart across an interval boundary stay Watching. A sustained 15-minute slowdown after 9,000 fast reads opens Active.
  Ten fast reads plus 990 failures cannot establish recovery. A producer that dies before its final report leaves a gap.
- A held report flushed three days later, a duplicate, an out-of-order success, a mixed deploy window and two edge instances.
  Five hours of failures followed by silence never become six hours of failures.
  Age fast reads out of the window and check that no promotion follows. Overflow cannot trigger a fix.
  Confirmed event loss during a deploy stays critical until reconciliation.
- A permission still missing after eight days, a pass ten minutes after failure, an unavailable check and a weekly job between runs.
- A task mention versus an actual block. One blocked unit becomes three, then one, then none.
  A passing setup check leaves the matching task block visible. Recheck priority, asks and notification counts after each change.
- Stop the sweep and the event stream separately. Confirm independent alerts, stale displays and refusal of overdue actions.
  A Tuesday deploy cannot verify a Monday job on Wednesday. One slow read restarts verification without reopening an issue.
- Change group membership before a press. Expire a split issue after creation, before a move retry and between queueing and dispatch.
  Confirm that no new work starts, no partial command applies and the old run can finish.
  Lose the Temporal answer after acceptance. Recover the original attempt without starting a second one.
- A normal suggestion with an old `unsure` verdict, a dismissed recurrence, a failed repair and an expired issue with a live tracker label.
  Verify that stale presses, retries, voice and automatic work cannot start a fix.
- A policy preview and live evaluation at the same instant give identical decisions. Test rollback and invalid settings.
  Verify timer-only updates in every view, history retention and an expired member beside an active member of the same cause.
- Seed old alerts, a duplicate summary, a live setup fault, an unresolved repair, a permanent dismissal and unrelated Inbox entries.
  Interrupt cleanup, resume twice and rebuild caches. Introduce a new block and a user choice between preview and switch.
  Verify the exact surviving actions and history for two operators, then roll back without losing either change.
  Test a late commit below the cutoff, a newly visible older notice, rollback on day six and refusal after day seven.
  Replay a high defect and a legacy split with a missing link. Neither starts work on the next live sweep.
- Add a guard test that rejects a second health threshold, freshness decision or action gate outside the policy service.
  Exercise the guard with a failing example in Python and in the console.

Paths: src/meta_harness/health, src/meta_harness/problems.py, src/meta_harness/edge, src/meta_harness/events,
src/meta_harness/planner, src/meta_harness/tasks, src/meta_harness/scheduler, src/meta_harness/run_service, src/meta_harness/clients.py,
src/meta_harness/config, src/meta_harness/signals.py, src/meta_harness/row_rules.py, deploy,
src/meta_harness/environment.py, config/system_health.json, console/src, tests, docs/technical-design.md
