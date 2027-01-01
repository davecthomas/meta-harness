# System Health asks for help only while a problem needs it

## What the operator sees

Open **Needs attention** to see current problems that require a decision.
Use the existing card to say what failed, when it last happened and what the person needs to do.

Suppose a page took five seconds to load once. Over the next six hours all 20 reads took less than 500 ms.
Move the warning to **Expired** and say why. If nobody tried the page again, keep it in **Watching** for now.
If slow reads continue and a sysadmin must act, explain the decision in **Needs attention**.

This spec changes how Muxxy opens, ranks, expires and acts on System Health problems across all services.
One decision service inside the planner owns the rules. The new freshness rules need no sysadmin configuration.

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

`src/meta_harness/health/` owns the decision. Move the health sweep out of the planner's goal turn into its own pass (`passes.on`).
Use the existing database, service clients and pass scheduler. Observations reach the planner through the event service.
Only the planner turns observations into problems. A producer never tells an operator to file a System Health issue.

- `health/policy.py` owns the registry of signal types and the pure function
  `decide(evidence, previous, policy, as_of) -> Decision`. Each type supplies its measurements and rules there.
  The function reads no clock, database, environment, model or network. Live decisions, replay and the existing priority preview call it.
- `health/service.py` gathers facts, runs the policy, groups related decisions and commits the result.
  It reassesses on new evidence, operator choices, config changes, policy releases, repair changes and elapsed deadlines.
  Run remote checks separately, as feeds. A feed that stores new evidence records one event, `health_evidence_changed`, which starts the pass.
  A feed that read what it already had records nothing. Never wait on goals, trackers or models in the pass.
  A decision stands until its evidence changes or time alone can change it. Time alone counts at the next rule boundary,
  at the end of a dismissal and when a check is late.
  Store the earliest of these times with each pass and run the pass again then.
- `health/store.py` owns persistence. Save the decision, evidence position and pending change notification in one transaction.
  Serialize updates per key. Send the queued notifications at the end of each pass, and run the pass again after a failed send.
  Use a stable event ID for each. Replaying the same input produces no second action.
- Producers may measure, batch and retry. Owners of tasks, settings, deployments and outages supply facts.
  They keep their operational duties. For example, `outside.py` still tells the scheduler when to wait.
  Only the health service decides whether that outage needs a System Health card.

A new signal must register its key, evidence source, expected reporting interval, rule, recovery test and action owner.
Reject an incomplete registration in tests. Unrecognized reportable logs enter the generic rule with their original signature.
An unknown event version cannot authorize work.

## What counts as evidence

An **observation** says what happened. A **problem** groups observations of the same cause and scope.
An **episode** starts with the first qualifying failure after expiry. A **decision** says where that episode stands now.
Only entry into Active opens a live problem. A raw warning, a new summary and an issue edit never open one by themselves.

Keep `problems.signature` and its aliases for tracker links and operator choices. Add a scope where a signature alone mixes causes:

- Slow read: installation, method and normalized route. A release does not change this key. Remove query strings, private values and resource IDs.
- Setup: service and setting, or installation, permission and required level.
- Outage: dependency and affected operation. A working operation cannot clear a different operation.
- Other logs: reporting service and signature. Link matching task failures across services by operation or failure ID.
  Count each final operation once across retries, reporters and batches. A batch without operation IDs cannot prove independent repeats.
  Count distinct affected tasks. Count a named goal once only if none of its affected tasks already counts.
  Require confirmed impact for spread. Names in a log alone do not qualify.

Use UTC occurrence time, a stable source ID, a unique observation ID, scope, outcome and count.
Keep receipt time separately. Deduplicate before counting. Accept final errors and non-retry warnings under `problems.reportable`.
Keep retry attempts, user refusals and duplicate library reports out. Log level alone sets no priority.

On continuously running services, `problems.Reporter` sends a bounded batch within a minute of the first record it holds.
A service with no problem sends nothing.
The request-driven edge follows [Edge coverage](#edge-coverage) and cannot depend on a background flush.
Include actual first and last occurrence times, counts and affected IDs per interval. A shutdown flush adds no occurrence.
Never assign a batch's combined IDs to its newest failure. Reject invalid counts, timestamps or scope at intake.
Keep ambiguous legacy batches for history only when they cannot establish the time of a new failure.

Use `health/deploys.py` windows for every calculation, including last failure, successes, spread, duration and reopening.
Exclude restart-window observations on both sides of a rate. Keep them in history under Deploy.
Direct setup checks and confirmed blocked work still count. Never suppress monitoring failures, confirmed loss or reconciliation duties during deploys.
Split batches at window boundaries. If a batch cannot split, exclude its entire interval as deploy noise and show the lost time.
Deploys pause covered-time clocks, including verification. Subtract the union of excluded intervals once.
Never restart a clock for an unrelated deploy.
Use wall time for recency, rates and reporting deadlines. Use covered time for quiet expiry and verification.

Use half-open lookbacks `(as_of - window, as_of]`. Evaluate the newest complete interval after the event settling delay.
Apply thresholds before rounding. Break timestamp ties by source sequence. An unordered tie cannot prove recovery.
Late data can correct history. It cannot override a newer recovery or revive an episode with evidence from before its end.

### Who records blocked work

The task service owns the link. Add a `tasks.health_impact` record for each confirmed block:
`task_id`, task attempt, `failure_id`, scoped problem key, cause, `blocked_at`, optional `stop_id`, revision and `released_at`.
Deduplicate by task, attempt and failure ID. A task contributes at most once to current impact.

- The service that detects a final failure assigns its stable operation ID as `failure_id` and sends it with the scoped key
  on both the problem event and the service-only task status update. Never accept a link from user text.
- For activities, `run_service/errors_interceptor.py` uses the workflow execution run ID and activity ID across retries.
  Record the final attempt separately. A new execution after a restart gets a new ID.
  Pass both through structured error details, `workflows.py`, `task_activities.py` and `StatusIn`. Keep existing log signatures.
  A final workflow failure without an activity uses the workflow execution and failure step. Other producers use their durable operation ID.
- `tasks/store.py` writes or revises the impact in the transaction that changes status or records the stop in `stop_steps/stops.py`.
  Check the task attempt and status revision under the row lock. Reject a stale update even when the status name matches.
  Use `supervisor/failures.of` to distinguish a Muxxy fault that prevents progress from the work's own failure.
  Record a waiting task even when it has no `tasks.stop`. A budget hold, review request or person-initiated cancellation is not a Muxxy block.
  Release the link when work resumes, ends by choice, succeeds or changes cause. Cover retries and restarts outside `set_status` too.
- The task service publishes a versioned change and provides a batched current read through `clients.tasks()`.
  The planner reads it again on each change and reconciles by revision. A first confirmed block opens High even if the log arrives later.
  A late report cannot restore a released block. If a confirmed Muxxy block lacks a link, show one high problem for that task.
  Include waiting tasks without a stop record. Read current blocks independently of the link table so missing links remain visible.
  Have the task service reconcile it by operation ID. Keep it visible until linked or released. Never guess a fix.
  Keep the existing task-based high rule until this path covers every writer.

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

Open or promote a symptom only on a new qualifying failure or a fresh owner check that confirms current impact.
Time alone may lower priority or expire a symptom. Dropping fast samples from a window cannot raise priority or authorize work.
Missed reporting deadlines are evidence about monitoring only. Replay evaluates observations in time order with the same rule.

**Watching** means the evidence falls short of an active problem. Keep it searchable and out of the attention list.
**Active** means a rule still holds. It can be normal, high or critical.
**Expired** ends the episode. Record the time and one reason: recovered, quiet, no further traffic or superseded.
Only recovered claims a successful check. A new qualifying failure starts a new episode under the same key.
Reset priority, episode counts, assessment and pending actions. Retain rolling traffic, recurrence and shared-work history across episodes.
History alone cannot start an episode. Preserve active impact, safety holds and repair history across episodes.

**Unknown** means Muxxy cannot tell.
For the services' logs, coverage reaches as far as the planner has read the event log. Each report starts the reader.
So coverage is complete while the last read worked and the planner hears the event stream, however long ago that read was.
A service that reported no problem had none, and systemd restarts a service that stopped working.
For scheduled checks, use the next expected run plus its declared timeout. The first miss means Unknown.
Two consecutive misses raise the monitoring problem to high. Persist the last run and failure streak beyond raw retention.
Show one monitoring problem per affected source, with the last good time and the number of affected problems.
Keep the last known status visible under Unknown. Never report a clean system while coverage is missing.
Pause quiet timers, expiry, verification and new automation for affected decisions. Replay missing intervals on recovery.
If data was lost, require a new complete observation window or a direct check. Do not count the gap as healthy time.
The monitoring problem uses the pass and cursor status directly. It requires no event from the failed source.
On every read and command the same service checks the decision deadline and whether the planner hears the event stream.
Once the deadline has passed, or while the stream is not heard, return Unknown and deny new work. The age of the last pass says nothing:
a pass that did not run had nothing to do, and systemd restarts a planner that stopped.
Cap Health and Needs caches at the earlier of their decision deadline and one minute.
The console reads these on an event, never on a timer: every read works an overdue decision out from the clock,
and Cloud Monitoring emails a sysadmin. Show a failed read as stale, never as a current all-clear.
The planner records pass completion, whether it hears the event stream and reader progress outside the event stream.
Publish these health indicators to Cloud Monitoring every minute. Alert on missing reports, a late pass or failed event delivery.
A pass is late while a turn does not end, or once two turns in a row failed. A pass with nothing to do is not late.
Configure the sysadmin destination through the platform stack. Test delivery without the planner or event service before switching.
The monitor never classifies individual problems.

## Edge coverage

Cloud Run can scale the edge to zero and suspend its CPU between requests (`deploy/terraform/release/main.tf`).
Keep that configuration. Do not rely on an edge timer, idle heartbeat, minimum instance or shutdown flush.

While handling a request, the edge writes a structured measurement to standard output when the response starts.
Include a request correlation ID, revision, normalized route, timestamp, status, duration and measurement version.
Write an outcome for exceptions too. Do not wait for a network call or include user data, query strings or raw paths.
Emit reportable edge errors during the request and deduplicate by observation ID. Keep these records separate from ordinary warnings.

A named planner pass reads the edge's Cloud Logging measurements and Cloud Run request records for all serving revisions.
Grant the planner read access to the relevant log views through a platform PR first. Use `remote.connect` and redact before storing.
Read all pages with an overlap for late arrivals. Match by request identity and revision. Count a request once.
Keep minute totals and the coverage boundary in the planner's own tables. Never use whole-response latency for the edge's slow share.

- Have the planner probe the existing `/health` route every two minutes. Exclude probes from the traffic sample.
  Match a successful probe in both feeds. This proves the feeds work. It does not prove that nobody used the edge.
  Allow five minutes for delivery after each probe. Use the latest matched boundary for timely detection and demotion.
- Cloud Run can report a stream only after it closes. Recheck each interval after the longest serving request timeout
  (currently one hour) plus the delivery allowance. Read by request start time across all revisions, including those since retired.
  Only then can two matched probes and complete, matching records establish coverage for that interval.
  Zero user requests means covered idle time. It advances expiry but supplies no successful user test.
  Until reconciliation, show fresh symptoms but never use provisional minutes to prove recovery, expiry or verification.
  A newer failure always vetoes an earlier all-clear. For automatic work, run the policy at both boundaries with their own lookbacks.
  Require the same episode and permission at both. A provisional result can prevent a start but cannot authorize one alone.
- A failed feed read, missing probe past its allowance, sampling, exclusions or an unmatched completed request means incomplete coverage.
  Show one source problem, never an alert per quiet route. Reconcile delayed records and revise affected minutes.
  For long streams count the response start once. Match the platform record when the stream closes.
- Check the probe and reconciliation deadlines separately. Expected delay at either stage does not mean missing data.
  These deadlines replace the continuous-source lag rule for the edge. Record both boundaries for replay.
  Check log volume, read cost, probe cost and late arrivals. Do not switch if request matching is unreliable.

## Slow reads

Replace the page and many-page warnings in `edge/slow.py` as inputs to this decision.
Measure every eligible `GET /v1/` response below status 400 until its answer starts, streams included.
Count final timeouts and 5xx responses separately as availability failures, even if the handler returns without logging.
Exclude user refusals. Feed service failures into the matching outage or defect rule once per request.
Link availability to latency. Never call a route recovered while availability fails or remains unknown.
Group by normalized route and UTC minute. Keep the existing route bound.
Treat overflow as missing attribution. Its pooled counts are diagnostic only. Exclude them from decisions, grouping, filing and verification.
Merge eligible reads, slow reads, slowest duration and first and last slow times across instances by measurement version.
Keep one aggregate per route and minute in the planner's own tables. Old warnings and new measurements must never count the same read twice.

Use all eligible reads in the last six hours, including fast traffic before the episode.
For the two short-window tests after expiry, keep the denominator but count only new slow reads toward the new episode.
A read is slow only when it exceeds 500 ms. For each minute ending `age` minutes ago:

```text
weight = 2 ^ (-age / 120)
slow share = sum(weight * slow reads) / sum(weight * total reads)
```

An empty denominator gives no rate. Keep raw counts and the weighted share in the decision record.
Count distinct five-minute UTC intervals containing a slow read. Require five minutes between first and last slow reads within each test window.
Include only completed minutes. Incomplete minutes cannot satisfy the test.

- **Watching:** the first slow read starts observation. Fast traffic alone creates no episode.
- **Active, six-hour test:** at least five reads, slow reads in at least two intervals, a slow read within the last hour
  and a weighted slow share of at least 10%. All conditions must hold.
- **Active, short test:** in the last 15 minutes, at least ten reads, at least 50% slow by count and two affected intervals.
  Either test suffices. This catches a sustained slowdown after hours of fast traffic.
- **High:** the short test passes, or the six-hour test passes with at least ten reads, 25% weighted slow share and three affected intervals.
  Keep a single extreme duration in the evidence. It cannot prove persistence.
- **Demotion:** if no high rule holds, return to normal while Active. If no active rule holds, return to Watching.
  Decay alone cannot reduce a ratio when traffic stops. Only the weekly rule or direct impact can extend Active beyond one quiet hour.
- **Expired:** six hours without a slow read or availability failure and at least ten eligible reads in that window means recovered.
  After 24 hours without a slow read, expire even with fewer reads. Say quiet for sparse traffic or no further traffic for zero reads.
  Count only covered time. Keep observing the route after expiry.

When three or more active routes have slow reads in the same five-minute interval within the last hour,
show one slowdown card with the contributing routes and their individual evidence. Use the highest member priority.
Merge groups that share any member until none overlap. Grouping changes presentation only.
Do not count the summary as another failure, open another issue or verify one route from another.
Keep existing issue links and distinct required actions visible. Split the card when the condition ends.

## Slow, steady repeats

Use this additional entry rule for generic defects and slow reads that miss the short tests.
On a new failure, divide the preceding seven days into seven 24-hour windows ending at the close of that failure's minute.
Use the same scoped key and measurement version. Exclude deploy noise, retries and incomplete windows.
Count across quiet expirations and successful runs. Only a verified fix clears the earlier history of a pattern.

- A defect qualifies in a window with at least one independent final failure.
- A route qualifies in a window with at least one slow read and at least half its eligible reads slow, by count.
  Include fast reads. An empty window never qualifies.
- If the latest window and at least two earlier windows qualify, open **High** for investigation.
  A failure every four hours and a route with four slow reads out of four every six hours both qualify on the third day.
  Start one investigation per scoped pattern. First check recent changes, related work and the evidence for the affected operation.
  This rule alone never authorizes automatic filing, reopening or dispatch. Evaluate those permissions without this rule or its priority.
- Keep the investigation until a person decides, a fix passes verification or fewer than three qualifying days remain in the last seven.
  Count only evidence still inside the week. A source with missing coverage follows the Unknown rule. Reassess after the missing intervals arrive.
  Keep the same investigation across quiet periods. A repeat neither cancels a timed dismissal nor sends another notification.
  An unresolved decision from 2 a.m. must still be there at 9 a.m. Recompute the remaining rules when the investigation ends.
  Missing weekly history never stops the short tests from detecting a problem.

## Other signals

These rules use the same decision order. A direct check must identify what it tested and when.
Reading an old settings report again does not advance the check time.

- **Setup.** A named invalid setting or missing permission opens Active immediately.
  A fresh failing check keeps it active regardless of age. A matching passing check expires it on that pass,
  even inside the first hour. Each service reports its effective settings as it starts and after each change. Its newest
  report stands until it sends another. A service that has sent none goes Unknown. While a missing permission is open,
  ask GitHub for the permissions every five minutes and after changes. A permission goes Unknown when GitHub gives no
  answer for it. Once it recovers, it stays so until a new failure. For setup with no direct check, keep the first report
  active for 24 hours after the last failure, then expire as quiet. Show that no check exists.
- **Dependency outage.** Open Active when the dependency reports a matching outage or three final failures occur
  within five minutes without a later success. One or two failures stay Watching.
  A successful retry of the same operation clears the local symptom. A provider status change alone cannot clear a local failure.
  While a fresh outage check still fails, keep it active. With no such confirmation, move to Watching after five quiet minutes
  and expire after one covered hour. External outages that Muxxy can only wait out need no operator.
  Open a separate defect only if Muxxy's own handling failed.
- **Defect or unclassified failure.** Watch the first report. Open Active after two independent failures within an hour
  or failure in three distinct hourly intervals in the last six hours. Both tests require a failure within the last hour.
  Also apply the weekly repeat rule. When no test holds, return to Watching. Expire after 24 covered hours without a failure.
  A successful repeat of the exact failed operation clears that instance. Other failing instances still count.
- **Work.** Leave a task's own failure on the task. Ten distinct affected units in a rolling week across episodes qualify as a shared pattern.
  Apply the defect rule to current evidence before surfacing that pattern. Keep it for human review only.
  A confirmed Muxxy fault blocking work uses the impact rule below even on the first task.
- **Scheduled checks.** Register the expected interval and timeout. A failed run starts Watching. Two consecutive failed runs open Active.
  A successful run expires it. A missed run is missing coverage, never a pass.
  Do not expire a weekly check during the six days before it runs again.
- **Event delivery.** The event stream sends a line every five seconds. Once the planner has heard nothing for 30 seconds,
  the evidence is incomplete and Cloud Monitoring emails a sysadmin. It is complete again once the planner hears the stream.
  A confirmed event loss is over once the planner has read the event log to its end after the loss.
  Keep the historical loss count separate from current status.
- **Repair.** A filed issue, pending deploy, inconclusive assessment or previous regression never refreshes the symptom.
  Track a failed filing or repair that still needs a person as a separate active action.
  End that action on success, withdrawal or when its prerequisite ends. Preserve existing fix verification and tracker history.

## Criticality

Normal is the starting priority for an active problem. Use the highest matching level:

- **Critical:** a current owner check confirms a deployment-wide block on starting or completing work,
  or confirms at least three independent units currently blocked by the same Muxxy fault.
  Confirmed unreconciled event loss is also critical. Notify a sysadmin immediately.
- **High:** one confirmed blocked unit, a continuous coverage failure, two missed scheduled checks, a confirmed regression, the weekly repeat rule,
  or the slow-read high rule. For active generic defects and shared patterns, also use the existing `high.*` settings.
  Their defaults are 20 independent failures or three affected units in 24 hours, or six hours of continuing failure.
  Measure the latest run from first to last qualifying failure with no gap over two hours. Silence cannot raise a defect's priority.
- **Normal:** any other active problem. A setup action can need a person at normal priority.

A direct block opens Active immediately at the matching level. A fresh owner check releases that override when the block ends.
Recompute from remaining evidence. Remove the extra day at high priority. Never promote from an old count alone.
A change in severity, configuration or policy grants no permission to spend, merge, reopen or start a fix.

## What needs a person

**Needs you is the last step.** Keep a current fault visible in Health while Muxxy works on it.
Priority sets how soon the system responds. It never assigns the work to a sysadmin.
The decision returns who owns the next step, what they can do, why, and when to check again.

1. Recheck the affected operation. A successful retry clears that instance. Check for a matching issue, task, fix or deploy.
   Follow existing work through verification. Never ask to file another copy. A frequent optional suggestion cannot hide a repair decision.
2. Try the safe next step within existing permissions, retry limits and budgets. Record the attempt, outcome and next deadline.
   A queue limit, cooldown, pending check, external outage or deployment wait belongs to Muxxy. Do not ask someone to press Retry.
   On a lost reply, look up the original request before retrying. A missed retry deadline goes to the service that owns the pass.
3. If the code check was inconclusive, compare its inputs with the current episode. Never carry an old verdict into a new episode.
   Gather the current failure, affected work, matching version and previous attempts before checking again.
   Recheck once per changed set of material evidence, within the existing limits. A new timestamp alone changes nothing.
   If the result still cannot support a repair, keep watching unless a person can make a specific decision.
4. With automatic filing on, file a confirmed eligible defect once. Follow its issue through the existing Self-healing system goal.
   Reconcile a missing label or assignment before escalating. Do not create a goal, raise a budget, override a hold or change approval settings.
   With filing off, respect that choice. Never ask someone to file every high defect by hand because the feature is off.
5. Ask a person only when progress requires their authority or judgment. Examples include granting a missing permission,
   approving a confirmed fix under manual filing, or choosing between different repairs after a failed attempt.
   Group all issues that need the same permission into one request to grant it.
   Before asking to send a repair again, identify what changed since the last attempt. Keep safety holds intact.

For each request, state what remains broken, what Muxxy tried, why it stopped and the decision that would let it continue.
Record the action, owner, episode, evidence, attempts and reason no safe automatic step remains. Never show a generic request to investigate a log.
If Muxxy can proceed again, remove the request immediately and resume the work. Never wait for a person to dismiss it.
An urgent safety alert, including confirmed event loss or a critical block, goes out immediately even during recovery.
Keep unlinked blocks and lost coverage visible. A safety alert and a request for a decision are separate.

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

Start a separate clock when the fix deploys. Use only observations of the same scope on versions that contain the fix.
Require at least 24 covered hours. For an intermittent fault, also exceed its longest observed gap between qualifying failures.
Save that gap from the covered history before deployment. A failure every two days needs more than 48 covered hours.
Persist credited time, the last settled interval and test results across passes, restarts and retention windows.
Pause for deploys and recoverable gaps. Resume after deploys and replay recovered intervals once.
Restart after an irrecoverable gap or a qualifying failure. Discard test evidence through that boundary.
Never verify with outstanding impact, unresolved loss or missing coverage.

- **Latency.** Reuse the two entry tests and the weekly rule on post-fix samples. A new qualifying slowdown or availability failure restarts the clock.
  At verification, require at least ten eligible reads in the last six hours, a weighted slow share below 10% and no active slowdown.
  Require known, passing availability. A single slow read among thousands of fast reads leaves the clock running.
  A sparse or inconclusive sample waits for traffic without erasing credited time.
- **Scheduled job, setup or outage.** Require a successful execution or matching passing check. A new failed check restarts the clock.
- **Defect.** A matching final failure restarts the clock. Require a successful repeat or a passing registered test against the deployed version.
  For a log-only defect with no registered direct check, wait for the full covered period. Preserve the existing tracker close rules.
  Record `quiet_only` and the actual duration without a repeat separately from a tested fix.

A registered check that never ran or stopped answering cannot use the quiet fallback.
Pending verification alone asks nothing of a person. Expiry alone never verifies a fix.
Confirm regression only when post-deploy evidence alone meets Active for that symptom.
Count a confirmed regression once per deployment. Reopen only for a current regression with a matching `bug` verdict and tracker permission.
For a weekly repeat alone, require a person's decision even when it qualifies as a regression.
Keep the existing human hold before any new fix. A pre-deploy sample, a single watch signal and an old verdict cannot reopen an issue.

## Defaults for the new rules

Keep **Configuration > System health** as it is, including the priority preview, suggestions, filing and tracker settings.
Continue to honor saved `high.per_day`, `high.spread` and `high.hours` values. Keep their existing defaults, validation and edit history.

Ship only the new rules' defaults in `health/policy.py`. Keep them out of the sysadmin settings, preview, API and voice commands.
Reuse the same latency limits for detection and verification. Leave the edge's existing logging setting alone.

Change a new default through a pull request. Replay both versions against the same observations and clock without starting work or sending notices.
Report which problems the change would miss, how quickly it detects confirmed blocks and how often expired problems return.
Include the reason for the change and a regression test. If a new cutoff needs measurements the records lack, collect them before switching.
Never combine counts from different measurement versions.

Store the rule version, inputs, reason and next deadline with each decision for replay.
Reevaluate on release. Require fresh qualifying evidence before any newly eligible automatic work starts.
An operator sees the result in plain language, for example: "The task list is slow again. Decide whether to file an issue."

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
- `planner/health_api.py` serves the decision on existing reads. Return episode ID, revision, freshness, current severity,
  reason, observed facts, timestamps and permitted actions. Keep legacy fields as projections during rollout.
  `applies` means Active. Never map Unknown to a verified recovery.
- Keep the existing Health page, search and links. Add only **Expired** to its existing view filter.
  Exclude expired rows from All open. Keep the time and reason in history. Show missing evidence as Unknown on the existing card.
  Health, Needs you and Inbox use the same server decision. Remove stale badges and actions. Keep repair history accessible.

Register new event versions beside old ones. Publish changes to `health` and `needs` when a decision changes,
including a change that time alone brings. A raw observation never triggers a notification by itself.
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

## Build plan

### Ship the attention fix first

The first PR needs no new measurements. Start `health/policy.py` with the shared human-action rule.
Use today's `applies`, priority, dismissal, setup, filing and hold records. Have `health/store.attention` and
`planner/actions.for_health` consume that result. Keep `planner/needs.py` as the source for Needs you.
An optional File issue button or `unsure` verdict alone puts no suggestion on either list.
With automatic filing on, even a high suggestion can wait for evidence. Keep it visible with its priority and the File issue button.
Do not recommend filing or dismissal while the check remains inconclusive.
Test that a change to the code or a 50% rise in the weekly count can lead to one automatic filing without a person.
Preserve explicit filing approvals, setup and internal failures, Send holds, reopen decisions and failed repairs.
Leave the automatic filing queue to the next pass. An untried item needs no help.
Group matching decisions only after evaluating each report. Keep separate decisions on different issues.

Apply the rule to existing rows on rollout. Refresh Health and Needs caches and counts without waiting for another sighting.
Show rows with `applies=false` under Expired with their existing reason. Exclude them from All open.
Do not reclassify a quiet route from warning age, delete notices, change filing permissions or notify about a list refresh.
A repair decision previously hidden by a suggestion can notify once.
Before release, compare both lists on the same saved cases. Every removed ask must lack a current human action.

### Collect the evidence

1. Add compatible tables, versioned events, source coverage, observation IDs and the typed policy defaults.
   Test old and new writers together. Keep current readers live.
2. In parallel after the contract lands, ship separate PRs for continuous reporters, scheduled checks and task impact.
   Register task row rules. Test retries, restarts and Temporal replay before relying on new workflow facts.
   Keep the existing task priority rule until every confirmed block, including a wait without a stop, has a link or the unlinked-impact action.
3. Land the platform permissions and independent monitoring first for the edge work.
   Then ship request measurements and the planner collector. Prove idle, missing and partial traffic give distinct answers.

### Test the decisions alongside production

Build the pure rules and replay tests against the contract while producers roll out.
Then add the planner pass, durable decisions, notification receipts and verification clocks.
Check the proposed decisions against current evidence. Mark missing history Unknown. No waiting period applies.
Only the live policy may notify, file or start work. The attention fix stays live throughout.

Check for missed blockers against task records and early expirations against actual requests and scheduled runs.

### Move readers and commands

Move existing Health, Needs you and notification readers to the shared decision. Keep the current priority controls and preview intact.
Move command handlers in separate PRs for filing, tracker retries, scheduling and run starts.
Keep all changes behind the same generation switch. Test each handler with stale commands and duplicate deliveries.
Rehearse the cleanup and rollback against a frozen copy. Run an adversarial review before switching.

### Switch and clean up

Require zero hidden confirmed blockers, zero actions on expired evidence and agreement across all readers.
Resolve unexplained coverage gaps and upgrade every command handler. Get approval for the exact cleanup preview.
Follow [Clear the existing notices](#clear-the-existing-notices). Compare surviving asks with the approved list and later live changes.
Keep rollback available for seven days. Then remove old rules, duplicate readers and the temporary task priority rule.

## Acceptance checks

Use fixed clocks and fake event, task, tracker and check sources. Test each rule and a caller that must honor it.
Cover exact boundaries and both sides, including:

- One slow read, a burst in one interval, sustained slowness, ten clean reads, no traffic and missing coverage.
  At exactly 500 ms a read is fast. Equal weights at 10% meet the rate test.
- Two slow reads seconds apart across an interval boundary stay Watching. A sustained 15-minute slowdown after 9,000 fast reads opens Active.
  Ten fast reads plus 990 failures cannot establish recovery.
- A defect every four hours and four slow reads out of four every six hours each start one investigation on the third qualifying day.
  Check the overnight case, successful runs between failures, a timed dismissal, the oldest day dropping out and a verified fix.
  No repeat alone files or reopens an issue. A 48-hour gap prevents verification at 24 and 48 covered hours.
- When a pass can file only three of four issues, the next pass handles the fourth without asking. A temporary refusal succeeds on retry.
  A permanent permission problem affecting ten issues asks once. A prior inconclusive check cannot trigger a new request.
  A frequent optional suggestion cannot hide Send or a reopen decision. A matching fix in progress prevents duplicate filing.
  A failed repair with no new evidence never starts another paid attempt. A critical block alerts immediately during a retry.
- An idle edge scales to zero between probes. Compare complete empty reads with a missing last measurement, a failed page and an overdue probe.
  Drop a stream's start measurement. The interval stays provisional until the platform record exposes the gap.
  A slowdown at only one boundary cannot start automatic work. A sustained one at both still needs all other permissions.
  Cover overlapping revisions, late stream completion and duplicate log pages. No missing sample can prove recovery.
- A held report flushed three days later, a duplicate, an out-of-order success, a mixed deploy window and two edge instances.
  Five hours of failures followed by silence never become six hours of failures.
  Age fast reads out of the window and check that no promotion follows. Overflow cannot trigger a fix.
  Confirmed event loss during a deploy stays critical until reconciliation.
- A permission still missing after eight days, a pass ten minutes after failure, an unavailable check and a weekly job between runs.
- A task mention versus an actual block. One blocked unit becomes three, then one, then none.
  A passing setup check leaves the matching task block visible. Recheck priority, asks and notification counts after each change.
  Deliver the block before the log, lose a change event and retry a stale status after restart. Reconcile without reviving the block.
  A confirmed block with no link still reaches a person, with or without a stop record. A budget wait never counts.
- Make the health pass fail and stop the event stream, each alone. Confirm the alerts, the Unknown statuses and that no overdue action starts.
  Let the pass go without an event for a day. Confirm that it does not run, that its decisions stand and that no alert goes out.
- Deploy hourly with overlapping restart windows. A fix passes after 24 covered hours even without a full day between deploys.
  One slow read among thousands does not delay verification. A sustained slowdown resets it. An idle route waits for traffic.
  A Tuesday deploy cannot verify a Monday job on Wednesday. A log-only fix passes after a quiet day. An unavailable test cannot.
- Change group membership before a press. Expire a split issue after creation, before a move retry and between queueing and dispatch.
  Confirm that no new work starts, no partial command applies and the old run can finish.
  Lose the Temporal answer after acceptance. Recover the original attempt without starting a second one.
- A normal suggestion with an old `unsure` verdict, a dismissed recurrence, a failed repair and an expired issue with a live tracker label.
  Verify that stale presses, retries, voice and automatic work cannot start a fix.
- Offline replay and live evaluation at the same instant give identical decisions. Test a default change and rollback.
  Verify that the existing priority preview and saved `high.*` overrides still work. Preserve all existing settings on save and restore.
  Check that no sysadmin control exposes or overrides the new defaults.
  Verify in every view a change that time alone brings, history retention and an expired member beside an active member of the same cause.
- Seed old alerts, a duplicate summary, a live setup fault, an unresolved repair, a permanent dismissal and unrelated Inbox entries.
  Interrupt cleanup, resume twice and rebuild caches. Introduce a new block and a user choice between preview and switch.
  Verify the exact surviving actions and history for two operators, then roll back without losing either change.
  Test a late commit below the cutoff, a newly visible older notice, rollback on day six and refusal after day seven.
  Replay a high defect and a legacy split with a missing link. Neither starts work on the next live sweep.
- Add a guard test that rejects a second health threshold, freshness decision or action gate outside the policy service.
  Exercise the guard with a failing example in Python and in the console.

Paths: src/meta_harness/health, src/meta_harness/problems.py, src/meta_harness/edge, src/meta_harness/events,
src/meta_harness/stop_steps, src/meta_harness/supervisor,
src/meta_harness/planner, src/meta_harness/tasks, src/meta_harness/scheduler, src/meta_harness/run_service, src/meta_harness/clients.py,
src/meta_harness/config, src/meta_harness/signals.py, src/meta_harness/row_rules.py, deploy,
src/meta_harness/environment.py, console/src, tests, docs/technical-design.md
