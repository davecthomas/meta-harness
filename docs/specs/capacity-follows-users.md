# Muxxy sizes its VM to the sandboxes its work needs, by itself

## Why

Muxxy runs every task on one VM. Today a sysadmin decides when that VM is too small: they read the Scale and cost
page, pick a bigger size and press Restart with new settings. Nobody watches that page day to day, so the first sign
of a full VM is a person whose tasks wait in line.

Muxxy should grow when work keeps waiting for the VM and shrink when it stops, with no sysadmin in the loop. A
sysadmin should still see what fills the VM, what Muxxy will do about it and why, and be able to change that. First
Muxxy has to count what fills the VM. Production shows tasks waiting for hours while the VM stood almost empty. A
bigger VM bought on today's count would cost almost three times as much and hold the same idle tasks.

## What production shows

Read on December 22, 2026: the last 28 days of the scheduler's events and `costs.run_span`, Cloud Monitoring, and
the deploy runs.

| Fact | Value |
| --- | --- |
| People with a goal | 3. Two made their first goal on December 21 |
| VM | e2-highmem-16, 126 GiB as the kernel reports it, 12 slots. Parallel tasks is 12 |
| Sandboxes alive | None in 87% of minutes. The most at once was 10. The most that held 10 minutes was 9 |
| A task's slot against its sandboxes | Tasks held slots for 464 hours. Their sandboxes lived 132 hours, 28% |
| Days a task waited for a slot | 3 of 28: December 4 (49 tasks), December 6 (1 task), December 10 (16 tasks) |
| While tasks waited on December 4 | 687 minutes. On average 19 tasks waited and 0.9 sandboxes were alive |
| While tasks waited on December 10 | 204 minutes. On average 3.7 tasks waited and 2.5 sandboxes were alive |
| How long they waited | Half of December 4's tasks over 4.6 hours. Half of December 10's over 68 minutes |
| The two new people's tasks | The longest wait to start was 24 seconds |
| Attempts | Each of the 1,826 tasks made 1 attempt |
| Memory the VM used | At most 9 GiB of the 126, on the days with no balloon spell |
| Resizes | 3, each by a merge's deploy. About 4 minutes from stop to booted |
| The drain before a resize | Waited 17 minutes, 26 minutes and 9 seconds for running tasks |
| Asks from the Restart button | None, ever: `costs.size_ask` is empty |

- **The waits came from the count.** On December 4 tasks waited for a slot for more than 11 hours. For 262 of those
  minutes no sandbox was alive at all: the slots were held by tasks between their runs.
- **The waits are an upper figure.** The slot check runs first today, so its hold also lands on a task that could
  not have started anyway. Section 1 moves it last.
- **The balloon.** On 7 of the 28 days the VM's used memory climbed to between 47 and 101 GiB for a few minutes and
  fell back. The spell on December 22 was the E2 machine's memory balloon taking the VM's free memory and returning
  it: no process held more than 1 GiB, and `/proc/vmstat` counts 845 GiB taken and returned since the VM booted on
  December 9. So the VM's own memory figure cannot say how full an E2 machine is.
- **What the first version of this spec would have done.** Its rule counted tasks. On December 4, tasks in flight
  plus tasks held for a slot stayed at 43 for 10 minutes, and the two new people added 6. It would have asked for 49
  slots, more than the largest size in the list holds, while at most 4 sandboxes were alive.

## What Muxxy holds today

- **Slots.** `capacity.slots` gives the sandboxes a machine holds: its memory less 16 GB for the services, divided
  by 8 GB a run (the largest profile's 6 GB sandbox and a 2 GB database), less one for a deploy's smoke task.
- **The limit.** The most tasks that run at once is `store.max_parallel()`: the task policy's `max_parallel`, or
  the VM's slots when that is less. The planner refuses a goal limit above this number, and `GET /v1/limits` serves
  it to the goal forms.
- **What takes a slot.** Every task that holds a lock row, from its start until it ends or stops at its pull
  request (`admission.py`, `_release_and_renew`). A sandbox lives for one run (`run_service/sandbox.py`). Between
  its runs a task waits for checks, a review, an approval or a person, and keeps its slot.
- **Taking turns.** When every slot is in use, the next slot goes to the person with the fewest tasks running
  (`admission.fair_order`). A new person with nothing running gets the next free slot.
- **Waiting.** Admission runs every 3 seconds. A task that finds every slot in use gets the hold `system_parallel`
  at once, before the goal, budget, goal limit and path checks.
- **Several attempts.** A task can run up to 4 attempts at once, each in its own sandbox (`tasks/store.py`
  `MAX_ATTEMPTS`). The scheduler counts it as one task.
- **Resizing.** `costs/restart.py` keeps an ask for a size in `costs.size_ask` and starts a deploy. Every deploy
  applies the open ask, a merge's deploy too. Google Cloud resizes a stopped VM only, so the deploy turns on the
  drain, waits for running tasks up to the longest profile's `max_minutes` plus ten (130 minutes as shipped), then
  stops, resizes and starts the VM.
- **The drain.** One flag, `scheduler.kill_switch.draining`. The deploy turns it on, the new VM's boot turns it off
  (`deploy/vm/boot.sh`), and an admin can set either (`POST /v1/kill-switch`). Nothing turns it off when a deploy
  fails or is canceled before the VM restarts. While it is on, no queued task starts, but a task already started
  still starts sandboxes for its later runs. So the deploy waits for every task whose status is running
  (`deploy/vm/drain.sh running`), sandbox or not.

- **What a sysadmin sees.** The Scale and cost page models each size's cost from the last 7 days. One figure
  speaks of load: the most runs at once in those days, against each size's slots. The Users page counts the tasks
  that hold a lock as sandboxes in use. No page shows the sandboxes alive now, the work waiting for one, a day's
  demand, a past resize or how much memory a sandbox used.
- **What a sysadmin can change.** The size, with Restart with new settings. Parallel tasks. The prices and the
  profiles' memory, in Configuration.

## What other systems do

- **They count the work waiting for a worker.** Buildkite's scaler adds agents for the jobs waiting plus the jobs
  running. GitHub's runner scale sets size the pool to the jobs assigned to it. KEDA starts one worker for each
  item in a queue. Each counts what uses a machine.
- **They keep spare workers ready.** GitHub's runner scale sets hold a set number of idle runners (`minRunners`).
  Muxxy keeps none: a new person gets the next free slot, and production shows that takes seconds.
- **They add machines, and give them back in minutes.** None of them changes the size of a running machine.

Muxxy cannot add machines yet. A resize stops it for about 4 minutes, and a size is paid for by the month. So Muxxy
counts sandboxes as they count workers, and moves only for demand that comes back, at a quiet moment.

Sources: [GitHub runner scale sets](https://docs.github.com/en/actions/how-tos/manage-runners/use-actions-runner-controller/deploy-runner-scale-sets),
[Buildkite Elastic CI Stack](https://buildkite.com/docs/agent/self-hosted/aws/elastic-ci-stack/architecture),
[KEDA scaling jobs](https://keda.sh/docs/2.13/concepts/scaling-jobs),
[Changing a Compute Engine machine type](https://docs.cloud.google.com/compute/docs/instances/changing-machine-type-of-stopped-instance).

## What the sizes cost

From `config/machine_prices.json` and `capacity.slots`, at 24 hours a day for 30.4 days:

| Machine type | Slots | VM per month |
| --- | --- | --- |
| e2-highmem-8 | 4 | $264 |
| e2-standard-16 | 4 | $391 |
| e2-highmem-16 | 12 | $528 |
| n2-highmem-16 | 12 | $765 |
| e2-standard-32 | 12 | $782 |
| n2-highmem-32 | 28 | $1,529 |
| n2-standard-48 | 20 | $1,701 |
| n2-highmem-48 | 44 | $2,294 |

The list jumps from 12 slots to 28, and the VM's cost almost triples. n2-standard-48 holds fewer sandboxes than
n2-highmem-32 and costs more, so the rule never picks it. Before turning auto-scaling on, a sysadmin adds a size
between 12 and 28 slots to Machine prices, with its price from Google Cloud's price list. A custom type such as
`n2-custom-24-196608` (24 vCPU, 192 GB) holds 20 and passes the name check (`machine.MACHINE_TYPE`). This spec does
not guess its price.

## What changes

### 1. A slot is a sandbox

- **A sandbox holds a slot** from the moment it is asked for until it is removed. The VM's slots stay
  `capacity.slots`, unchanged.
- **A run asks the scheduler for a slot before it starts its sandbox** (`POST /v1/slots`, from the Lease step in
  `run_service/activities.py`): a task's first run, a fix run, a review run, each parallel attempt. With none free
  the run waits. Its task shows "Waiting for a free sandbox" (`waiting_on` `sandbox`, one sentence in `said.py`).
  The wait is not part of the run's time limit.
- **The scheduler gives out every slot, in one place.** A new table, `scheduler.sandbox_slot`, holds a row for
  each sandbox: its run, its task, and when it was asked for, given and given back. Each admission pass gives the
  free slots out one at a time to the person with the fewest sandboxes (`fair_order`): their longest-waiting run
  first, else their next queued task that nothing else holds. So a new person still gets the next free slot.
- **A queued task starts only when a slot is free**, and that slot is kept for its first run. The pass frees a kept
  slot when the task ends or starts waiting on something else. A smoke task always gets a slot, since
  `capacity.slots` keeps one for it.
- **A slot comes back** when the run removes its sandbox (`POST /v1/slots/{run_id}/release`). A release that never
  reaches the scheduler must not keep the slot, since a kept slot is a sandbox the VM can no longer start. So the
  slot also comes back three other ways: the run's workflow gives it back once the run is over, the pass frees the
  slot of a task that no longer runs, and the pass frees any slot older than the longest a run may take since its
  sandbox last started. So a worker that died never keeps one.
- **The slot check moves last** in `Admission`, after the goal, budget, goal limit and path checks. The hold keeps
  its kind, `system_parallel`, and now means a sandbox is the only thing the task waits for. Its sentence becomes
  "All 12 sandboxes are in use. This task starts when one is free." A task that also waits on its goal or a path
  shows that hold.
- **A drain stops every new sandbox.** While the drain is on the scheduler gives no slot, to a queued task or to a
  waiting run. So the sandboxes alive only finish, and a task between runs waits through the restart: its slot ask
  is in Postgres and its workflow in Temporal.
- **The limit.** `store.max_parallel()` is the most sandboxes alive at once. The task policy's field is labeled
  "Sandboxes at once".
- **A goal's Parallel tasks** still counts that goal's tasks in flight. A goal with none set is limited by free
  sandboxes and its paths. The save stops comparing a goal's number with the system's (`parallel_reason`), since
  they count different things. The goal forms read "No limit" where they read "the system setting"
  (`console/src/features/goals/parallel.ts`), and the field loses its maximum.
- **With auto-scaling on, the limit follows the VM.** `store.max_parallel()` returns the VM's slots, and the task
  policy's `max_parallel` stays stored and is not used. The task policy save skips the check that `max_parallel`
  fits the VM (`fits_vm=False`), so a shrink never blocks a save, and `_more_than_the_vm` reports nothing. The
  field shows the VM's slots, read-only, with "Set by auto-scaling. Turn it off on Scale and cost to set it here."

### 2. Muxxy records the sandboxes wanted

- **Each minute's demand.** A new table, `scheduler.demand_minute`: the minute, the most sandboxes alive in it, the
  most waiting in it, the most tasks in flight, the limit then, and whether section 1's rule was in force. Waiting
  counts the runs waiting for a slot and the sandboxes of queued tasks held only for one. Smoke tasks are left out.
  Each admission pass updates the minute's row with the larger values, in the same transaction as its holds. Once a
  day the same pass deletes rows older than 90 days.
- **Wanted** is alive plus waiting. It can go above the limit, so the history shows demand the VM could not serve.
- **Each sandbox's memory.** As a run gives its slot back it sends the peak memory of its sandbox and of its
  database, read from each container's `memory.peak`, which production's kernel keeps. The slot's row holds both.
  The pass deletes slot rows older than 90 days.
- **Every page reads the same record.** The Scale and cost page (section 7) reads `scheduler.demand_minute` and the
  slot table. The Users page's capacity line (`sysadmin.capacity`) reads the slot table.

### 3. A resize that cannot leave Muxxy stopped

- **The drain ends by itself.** `scheduler.kill_switch` gains `drain_until`. A deploy's drain carries the time it
  must be over by: its wait and the time a VM takes to restart. Past that time admission ends the drain and logs an
  error. An admin's drain has no end time.
- **A deploy that did not restart the VM turns its drain off**, in a step that runs when the job fails or is
  canceled.
- **The drain waits for sandboxes.** `drain.sh running` lists the sandboxes alive, from the slot table. A task
  between runs no longer holds a deploy for up to 130 minutes.
- **An ask can wait for a quiet moment.** `costs.size_ask` gains `when_quiet`. A deploy given no size reads the open
  ask from the VM before it plans (`mh deploy size`). For such an ask that read turns the drain on and looks for a
  sandbox alive. With one alive it turns the drain off and answers nothing: the deploy keeps the size the VM runs,
  and the ask stays open and counts no try. With none alive the drain stays on and the VM moves. A merge's deploy
  reads the ask the same way.
- **The planner sets no drain.** Only a deploy turns it on, and only the boot, that deploy's own step or its end
  time turn it off.

### 4. Muxxy works out the size

`costs/sizing.py` works out the size. A pass in the planner, `costs/autoscale.py`, runs it every 5 minutes
(`passes.every("autoscale", ...)`) as the deployment's own work, with auto-scaling on or off. It sends
`vm_size_planned` when the pick changes, and asks only when auto-scaling is on.

- **A day's demand:** the most sandboxes wanted that held for 10 minutes in a row. For each run of 10 minutes, take
  its lowest minute. The day's demand is the highest of those.
- **Slots needed:** the highest level that work reached on 2 days of the last 28, no two of them next to each
  other. Days next to each other that reached a level count as one for every two, rounded up, so a burst that runs
  across midnight counts once. A day is a UTC day.
- **Why these numbers.** A resize stops Muxxy for about 4 minutes, so a wait shorter than 10 costs less than its
  fix. By today's records December 4's burst wanted 33 sandboxes for 10 minutes and December 10's wanted 9: a rule
  that read one day would have moved the VM for a burst that did not come back. That burst ran from 9:25 PM to
  8:19 AM Central. By UTC days it falls in one day, and by Central days in two, at 33 and 28: a rule that counted
  two days next to each other would have grown the VM for it, depending only on where a day starts. Four weeks
  count every weekday four times.
- **The size:** the cheapest machine type in Machine prices whose slots (`capacity.slots` at `KERNEL_SHARE`) are at
  least the slots needed. It holds at least as many as the smallest size a sysadmin set, and at most as many as
  the largest.
- **Above the largest size:** Muxxy picks the cheapest size that holds as many as the largest. Every sysadmin gets
  the need `vm_ceiling_low`.
- **The three numbers** (10 minutes, 2 days, 28 days) are Advanced settings with those defaults (section 6).
- **It reads only minutes recorded under section 1's rule.** It shrinks only once it has every day it reads.

### 5. When Muxxy resizes

- **At a quiet moment.** When the size picked is another than the VM runs, Muxxy waits for a pass where no sandbox
  is alive. It writes an ask with `when_quiet`, asked by `auto-scaling`, and starts the deploy with no size of its
  own, so the deploy reads the ask. That read checks again (section 3), so a sandbox that started in between is
  never stopped. In 28 days the longest spell with a sandbox alive the whole time was 2.3 hours.
- **A grow with no quiet moment.** When a grow has waited 24 hours, Muxxy clears `when_quiet` on its ask and
  starts the deploy. Its drain stops new sandboxes and waits for the ones alive, the longest profile's
  `max_minutes` plus ten at most.
- **A shrink only at a quiet moment.** Its ask keeps `when_quiet` until a deploy applies it or the pick changes.
- **Move now.** While an ask of Muxxy's waits for a quiet moment, the Scale and cost page offers Move now. It
  clears `when_quiet` and starts the deploy, as the 24-hour rule does.
- **One start per day.** By itself Muxxy starts at most one deploy in 24 hours. A merge's deploy may still apply
  its open ask.
- **A failed ask.** An ask fails once 3 deploys have tried it (`restart.MAX_TRIES`). When one of Muxxy's fails,
  every sysadmin gets the need `vm_resize_failed`, and Muxxy asks for that size again only when a sysadmin presses
  the need's Try again. Muxxy logs a new error for its own asks, "auto-scaling could not move the VM to %s in %s
  deploys", since the admin's line keeps its words.
- **An ask that is no longer wanted.** When the pick goes back to the size the VM runs, or auto-scaling is turned
  off, Muxxy cancels its open ask.
- **A sysadmin's choice wins.** Restart with new settings turns auto-scaling off in the same request, and its
  note says so. A Restart that cancels Muxxy's open ask does too. The size a person picked holds until a
  sysadmin turns auto-scaling on again.
- **A deploy run by hand with a `machine_type`** is not an ask. With auto-scaling on, Muxxy's next pick moves the
  VM again, and the workflow's input says so.

### 6. What a sysadmin can change

| Setting | Name | Type | Default | Edited on |
| --- | --- | --- | --- | --- |
| Resize the VM by itself | `autoscale` | switch | off | Scale and cost, Advanced |
| Largest size Muxxy may grow to | `autoscale_ceiling` | `CHOICE`, from Machine prices | none | Scale and cost, Advanced |
| Smallest size Muxxy may shrink to | `autoscale_floor` | `CHOICE`, from Machine prices | none | Scale and cost, Advanced |
| Minutes work must want a sandbox to count | `autoscale_minutes` | whole number, 1 to 60 | 10 | Advanced |
| Days a level must be reached | `autoscale_repeat_days` | whole number, 1 to 7 | 2 | Advanced |
| Days of demand Muxxy reads | `autoscale_days` | days, 7 to 90 | 28 | Advanced |

- All six are declared in `config/advanced.py`, under Tasks and runs, with the matching list in
  `console/src/features/config/advanced.ts` that `tests/config/test_advanced.py` checks. The Scale and cost page
  shows the first three as fields of its own and saves them through the same save.
- **The smallest size** is how a sysadmin keeps room for work they know is coming. Muxxy still grows above it by
  itself. With the smallest and largest the same, the VM stays at that size.
- **Off until a sysadmin turns it on**, since it changes what Muxxy costs. A stored switch the check refuses reads
  as off. A bad number falls back to its default (`fallback.py`).
- The save refuses auto-scaling on without a largest size: "Pick the largest size Muxxy may grow to." It refuses a
  smallest size that holds more than the largest: "Pick a smallest size that holds no more than the largest."
- A saved size that is no longer in Machine prices stops Muxxy moving past it: without the largest it does not
  grow, and without the smallest it does not shrink. The need `vm_ceiling_low` says which to pick again.
- **Actions.** Move now, on an ask that waits for a quiet moment. Stay on the size the VM runs, which cancels an
  open ask. Restart with new settings. Try again, on a failed ask. End the drain.
- **What a slot keeps** is the profiles' memory, in Configuration. The page's memory line (section 7) is what a
  sysadmin reads before changing it. The VM's slots are worked out again when it next boots.

### 7. What a sysadmin sees

The Scale and cost page gains four parts above the sizes it shows today, and one below. It comes from
`GET /v1/costs/scale`, read through `useData`, and the figures that move with each sandbox from a read of their
own.

- **Now.** Three figures from the slot table: sandboxes in use of the VM's slots ("3 of 12"), work waiting for a
  sandbox with the longest wait ("2, the longest 4 min"), and tasks in flight. While Muxxy drains, a line says who
  set it and when it ends ("Muxxy starts no sandbox until 3:40 PM: a deploy moves the VM to another size"). The
  banner on every page already ends a drain (`KillSwitch.tsx`), so the page adds no second button. These figures
  are a read of their own, `GET /v1/costs/scale/now`, so a task that starts or ends reads only them again.
- **Auto-scaling.** The switch and the smallest and largest sizes, as fields. Under them one sentence says what
  Muxxy does next and why, from the answer's new `autoscale` field, with the action that state has:
  - Nothing to do: "Work wanted at most 9 sandboxes on 2 days of the last 28. The VM holds 12."
  - A move that waits: "Work wanted 14 sandboxes for 10 minutes on Dec 4 and Dec 10. The VM holds 12. Muxxy moves it
    to n2-highmem-32 when no sandbox is alive, or on Dec 23 at 4:10 PM." Move now.
  - A shrink that waits for its days: "Muxxy shrinks once it has 28 days of records. It has 19."
  - A deploy under way: "A deploy is moving the VM to n2-highmem-32." Deploys on GitHub.
  - A failed ask: "Muxxy could not move the VM to n2-highmem-32 in 3 deploys." Try again.
  - Off: "Auto-scaling is off. Muxxy would move the VM to n2-highmem-32." or "Muxxy would keep e2-highmem-16."
- **Demand.** A chart of the days Muxxy reads, drawn with `SeriesChart`. Each day has one bar: the most sandboxes
  wanted that held 10 minutes, split into alive and waiting. A stepped line is the slots the VM held that day, and
  a second line the slots needed. The days the rule sizes on are labeled. A day's hover gives its figures and the
  minutes any work waited. A resize is marked on its day, as the Costs chart marks one.
- **Sandbox memory.** One line: "A run used at most 2.9 GB of the 8 GB kept for it, in 2,400 runs over 28 days.
  None reached its limit." It links Configuration, Harness profiles.
- **The sizes.** The slider, the tiles, the rows and Restart stay. The tile "At the week's busiest hour" becomes
  "At the demand Muxxy sizes for" and reads the slots needed: "All run" or "12 run, 2 wait". A row says which size
  is Muxxy's pick. With auto-scaling on, Restart's note says "This turns auto-scaling off."
- **Resizes**, below the sizes: every ask and size change of the last 90 days, newest first. Each row has when,
  the size before and after, who asked (Auto-scaling or the person), how it went (done, waits for a quiet moment,
  failed in 3 deploys, canceled, replaced) and how long no sandbox could start, from the drain's two
  `kill_switch_changed` events.

Away from the page:

- **Needs** (`planner/actions.py` with a `said` sentence and an `ASKS` label, served by `GET /v1/needs`, tested in
  `tests/planner/test_needs.py`), for sysadmins only:
  - `vm_resize_due`, with auto-scaling off and a pick other than the size the VM runs: "Work wanted 14 sandboxes on
    2 days and the VM holds 12. n2-highmem-32 holds 28, for $1,001 more per month." Or, with every day recorded:
    "Work wanted at most 3 sandboxes and the VM holds 12. e2-highmem-8 holds 4, for $264 less per month." Its
    button opens Scale and cost with that size picked. So a full VM reaches the sysadmins with auto-scaling off too.
  - `vm_ceiling_low`: "Work wanted 30 sandboxes on 2 days, and the largest size Muxxy may grow to holds 28." Also
    shown when a saved smallest or largest size is not in Machine prices. Its button opens the fields.
  - `vm_resize_failed`: "Muxxy could not move the VM to n2-highmem-32 in 3 deploys." Its button, Try again, makes
    the ask again. The sentence links the deploys on GitHub.
- **An event** `vm_size_planned`, version 1, each time the pick changes: the slots needed, the days it came from,
  the size the VM runs, the size picked, and why Muxxy waits. Registered in
  `tests/events/registered_schemas.json`, and in the change map in `events/types.py` as changing `config` and
  `needs`.
- **System health** lists the two errors this spec logs: a drain ended past its time, and a failed ask of Muxxy's.
- **The Users page's** capacity line reads the slot table, so its sandboxes in use are sandboxes.

### 8. Where the code goes

- `src/meta_harness/scheduler/slots.py`: the slot table and the order slots are given in. New file.
- `src/meta_harness/scheduler/migrations/`: `sandbox_slot`, `demand_minute`, `kill_switch.drain_until`.
  `src/meta_harness/row_rules.py`: `sandbox_slot` names a task.
- `src/meta_harness/scheduler/service.py`: the slot routes. `src/meta_harness/clients.py`: `clients.scheduler()`,
  which the worker calls.
- `src/meta_harness/scheduler/admission.py`: the slot check moves last, the pass counts and gives slots, records
  the minute's demand and ends a drain past its time.
- `src/meta_harness/run_service/activities.py`: the Lease step asks for a slot and the release gives it back. A
  wait that is its own activity goes behind `workflow.patched`, with a recorded history
  (`tests/run_service/test_replay.py`).
- `src/meta_harness/shown.py` and `said.py`: `waiting_on` `sandbox`, and the hold's sentence.
- `src/meta_harness/planner/sysadmin.py`: the Users page's capacity line reads the slot table.
- `src/meta_harness/costs/scale.py`: the answer's new fields, `now`, `demand`, `memory`, `resizes` and `autoscale`.
- `src/meta_harness/costs/sizing.py`: the slots needed and the pick, which the page, the need and the pass all
  call. New file.
- `.github/workflows/deploy.yml`, `deploy/vm/drain.sh`, `deploy/vm/size.sh` and `src/meta_harness/cli.py`: the
  drain's end time, the step that turns it off, the sandboxes it waits for, and the quiet check.
- `src/meta_harness/costs/restart.py` and `costs/migrations/`: `when_quiet`, the quiet check in `for_deploy`, the
  deploy start as a function the route and the pass both use, the route turning auto-scaling off, and the failure
  line of Muxxy's own asks.
- `src/meta_harness/planner/service.py`, `planner/goal_save.py` and `console/src/features/goals/`: a goal's limit
  is no longer compared with the system's.
- `src/meta_harness/costs/autoscale.py`: the pass and its timing. New file.
- `src/meta_harness/config/store.py` and `config/kinds.py`: the limit follows the VM, and the save skips the fit
  check, when `autoscale` is on.
- `src/meta_harness/config/advanced.py` and `console/src/features/config/advanced.ts`: the six settings.
- `src/meta_harness/planner/actions.py` and `planner/needs.py`: the three needs.
- `src/meta_harness/events/types.py`: `vm_size_planned`.
- `console/src/features/admin/`: the page's new parts, each a file of its own beside `ScalePage.tsx`, with the
  reads and sends described in `api.ts` and run through `useData` and `useAction`.
- `console/src/features/config/ConfigViews.tsx`: the field's label, and read-only under auto-scaling.
- `docs/technical-design.md`: the scheduler's limit (which still describes `system_parallel`), the drain, Scale
  and cost, and the VM's size under Deployment. Each pull request updates what it changes.

## Build order

Five pull requests, one open at a time. Each merges when its checks pass, deploys, and is checked on production
before the next one merges. The next one is written while the last is in its checks. Pull requests 3 and 4 touch
neither each other's files nor pull request 2's, so both are written during the waits.

### Pull request 1: record slots, demand and memory

It changes what Muxxy records and nothing it starts, so a mistake in it costs no one a task.

- **Holds:** `scheduler.sandbox_slot`, the slot routes and `clients.scheduler()`. The Lease step asks and the
  release gives back with the peak memory, and the scheduler gives every slot at once. A worker that finds a
  scheduler without the route starts its sandbox and logs a warning, since old and new code run side by side
  during the deploy. The slot check moves last. `scheduler.demand_minute` is written each pass.
- **Tests:** a run's slot is recorded from its ask to its removal, with its peak memory. A run that ended frees its
  slot at the next pass. A task in a paused goal gets the goal's hold. The minute's row keeps the larger values.
- **After it deploys:** for a day, the slots given match the sandbox containers on the VM at every check, and no
  slot outlives its run. A read of the slot table gives each run's peak memory.

### Pull request 2: a slot is a sandbox

It changes what starts. It is the part people feel, so it stands alone and follows a day of pull request 1's
records.

- **Holds:** the scheduler gives slots in `fair_order`. A run waits when none is free, with its sentence on the
  task. Admission counts slots, and a drain gives none. The hold's sentence, the field's label and the goal forms
  change. The Users page's line reads the slot table, now that its count and its limit are the same thing.
- **Tests:** a fix run of a task in flight waits when every slot is in use and starts when one frees. A task with
  3 attempts takes 3 slots. A new person's first task gets the next free slot ahead of another person's waiting
  runs. A slot whose worker died comes back. During a drain no waiting run gets a slot. A recorded history replays
  when the workflow changed.
- **After it deploys:** tasks in flight pass 12 while sandboxes alive stay at or under 12. No task waits for a
  slot while one is free. System health shows no new warning from the code host with more tasks on their checks
  at once.

### Pull request 3: a resize that cannot leave Muxxy stopped

It changes the deploy workflow that every merge runs, so it carries nothing else.

- **Holds:** `drain_until` and the pass that ends a drain past it. The deploy step that turns the drain off when
  the job fails or is canceled. `drain.sh running` lists sandboxes. `when_quiet` on an ask, and the quiet check in
  `mh deploy size`. The deploy start as a function in `costs/restart.py`.
- **Tests:** a drain past its end time ends, with an error logged. `tests/test_deploy.py` holds the new steps to
  the workflow. A quiet ask with a sandbox alive keeps the size and counts no try. The zero-cost end-to-end check
  gains a step: the whole stack stops and starts while a task waits on its checks, and the task ends as it would
  have.
- **After it deploys:** a sysadmin presses Restart once, at a quiet moment. It is the first ask production has
  ever applied, and a person watches it before Muxxy makes one by itself.

### Pull request 4: what a sysadmin sees

Muxxy works out the size and tells the sysadmins, and moves nothing. So the rule is checked against production's
own demand before it may act.

- **Holds:** `costs/sizing.py` and the pass that runs it, with the three number settings. The page's Now, Demand,
  Sandbox memory and Resizes, and its line of what Muxxy would do. The need `vm_resize_due`. The event
  `vm_size_planned`.
- **Tests:** the size rule's cases in the Done when list. The answer's `now` matches the slot table. A day's bar is
  the day's demand the rule reads. `vm_resize_due` shows with a pick above the VM and goes when the VM runs it. The
  page's tests draw each state of the sentence.
- **After it deploys:** the page is read in Chrome on production, dark and light. Its pick is the size a person
  works out from the chart. The drain line and the Resizes list show pull request 3's restart.

### Pull request 5: Muxxy resizes by itself

The part that acts, small because the rule and the view already run. It ships off.

- **Holds:** the switch and the smallest and largest sizes, in Advanced and on the page. The limit following the
  VM. The pass asking, at a quiet moment. Move now. Restart turning auto-scaling off. The needs `vm_ceiling_low` and
  `vm_resize_failed`. It deletes this spec, since `docs/technical-design.md` then describes the code.
- **Tests:** the rest of the Done when list.
- **After it deploys:** a sysadmin adds the size between 12 and 28 slots, picks the largest size and turns
  auto-scaling on. The page's sentence then says what Muxxy waits for.

## Done when

- A fix run of a task in flight waits when every slot is in use, and starts when one frees.
- A run whose release never reached the scheduler frees its slot while its task is still in flight.
- A task with 3 attempts takes 3 slots, so the VM never runs more sandboxes than it holds.
- A new person's first task gets the next free slot.
- A task in a paused goal gets the goal's hold, not `system_parallel`, and does not count as waiting.
- A drain past its end time ends by itself. A deploy that fails before the VM restarts turns its drain off.
- A deploy's drain waits for a sandbox alive, and does not wait for a task between runs.
- A sandbox's peak memory is on its slot's row once its run gives the slot back.
- With daily demands of 14 on two days and 9 or fewer on the rest, a 12-slot VM and a largest size of
  n2-highmem-32, Muxxy picks n2-highmem-32.
- With a daily demand of 33 on one day and 9 or fewer on the rest, Muxxy keeps the 12-slot VM. With
  `autoscale_repeat_days` at 1 it picks a size that holds 33.
- With a daily demand of 33 on two days next to each other and 9 or fewer on the rest, Muxxy keeps the 12-slot VM.
  With 14 on two days and a day between them, it picks a size that holds 14.
- Muxxy never picks a size that holds no run.
- Muxxy never picks a size that holds fewer than the smallest size a sysadmin set.
- With auto-scaling off and a pick above the VM, every sysadmin gets `vm_resize_due`. It goes when the VM runs the
  pick.
- The page's Now figures are the slot table's counts, and a day's bar is the demand the rule reads for that day.
- The Resizes list shows an ask of Muxxy's and an admin's, each with who asked and how it went.
- Move now clears `when_quiet` on Muxxy's open ask and starts a deploy.
- Muxxy asks at the first pass with no sandbox alive. A deploy that finds a sandbox alive keeps the size, turns
  the drain off and counts no try.
- With no quiet moment, Muxxy clears `when_quiet` after 24 hours and not before.
- After a grow, the scheduler gives as many slots as the new VM holds, and `GET /v1/limits` says the same number.
- A smaller pick, with 28 days recorded and a quiet deploy, makes Muxxy ask for the smaller size. With 27 days it
  does not. A shrink ask never loses `when_quiet`.
- A failed ask of Muxxy's shows `vm_resize_failed`, and Muxxy asks for that size again only after Try again.
- Muxxy starts no second deploy within 24 hours of its last.
- A sysadmin's Restart turns auto-scaling off, and Muxxy makes no ask until it is turned on again.
- A goal saves a Parallel tasks above Sandboxes at once.
- The save refuses auto-scaling on with no largest size, and a smallest size that holds more than the largest.
- Turning auto-scaling off cancels Muxxy's open ask, and Sandboxes at once limits the sandboxes again.
- No test calls Google Cloud or GitHub: tests replace `start_workflow` on `code_hosts.GitHub`.

## Out of scope

- **Running tasks on more than one machine.** That is the lasting fix: a pool of machines that grows and shrinks
  with the sandboxes wanted, so scaling never stops Muxxy. The slot table and the demand record are what a pool
  would read. It is a separate spec.
- **Changing what a slot keeps, by itself.** `capacity.slots` keeps 8 GB for each run. Muxxy records each run's peak
  memory and shows it, and a sysadmin lowers the profiles' memory from that. A limit set too low stops a run, so a
  person decides it.
- **CPU in the slot rule.** Each sandbox may use 2 vCPU, and nothing reads the VM's CPU today.
- **Room kept for new people.** The first version kept 3 slots for each new person. The two people who started on
  December 21 waited 24 seconds at most, and `fair_order` gives a new person the next free slot.
- **A cap on one person's tasks in flight.** The next free slot already goes to the person with the fewest
  sandboxes.
- **Reading a plan's task count as demand.** With one VM, Muxxy cannot resize fast enough for one plan's tasks to
  matter. It matters once tasks run on a pool.
- **Adding sizes to Machine prices by itself.**
