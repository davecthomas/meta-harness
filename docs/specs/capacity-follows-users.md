# Muxxy sizes its VM for the people using it, before their work arrives

## Why

Muxxy runs every task on one VM. Today a sysadmin decides when that VM is too small: they read the Scale and cost
page, pick a bigger size and press Restart with new settings. Nobody watches that page day to day, so the first sign
of a full VM is a person whose tasks wait in line.

People come to Muxxy in a way Muxxy can see. A new person makes a first goal, and its plan lists tasks before any of
them runs. Muxxy should grow when a new person starts and when the work waiting outgrows the VM, and shrink when
people go quiet, with no sysadmin in the loop.

## What Muxxy holds today

- **Slots.** `capacity.slots` gives the runs a machine holds: its memory less 16 GB for the services, divided by
  8 GB a run (the largest profile's 6 GB sandbox and a 2 GB database), less one for a deploy's smoke task. The
  e2-highmem-16 the VM runs holds 12.
- **The limit.** The most tasks that run at once is `store.max_parallel()`: the task policy's `max_parallel` (10 as
  shipped), or the VM's slots when that is less. Every task shares it, System health's too, since
  `feat/system-lane-removal` (PR #1770) removed `system_parallel`. So 2 of the VM's 12 slots sit idle today. The
  planner refuses a goal limit above this number, and `GET /v1/limits` serves it to the goal forms.
- **Taking turns.** When every slot is in use, the next slot goes to the person with the fewest tasks running
  (`admission.fair_order`). A new person with nothing running gets the next free slot.
- **Waiting.** Admission runs every 3 seconds. A task that finds every slot in use gets the hold `system_parallel`
  at once, before the goal, budget, goal limit and path checks (`admission.py`). So that hold also lands on a task
  that could not start anyway.
- **History.** `costs.run_span` holds each run's first and last moment. It records only runs that started, so it can
  never show more runs than the limit allowed.
- **Several attempts.** A task can run several attempts at once (`request.attempts`), each in its own sandbox. The
  scheduler counts it as one task.
- **Resizing.** `costs/restart.py` keeps an ask for a size in `costs.size_ask` and starts a deploy. Every deploy
  applies the open ask, a merge's deploy too. Google Cloud resizes a stopped VM only, so the deploy turns on the drain
  (no new task starts), waits for running tasks up to the longest profile's `max_minutes` plus ten (130 minutes as
  shipped), then stops, resizes and starts the VM. The new VM's boot turns the drain off (`deploy/vm/drain.sh`). A
  deploy that stops no VM stops no task.

## What other systems do

- **They count the work waiting.** Buildkite's scaler adds agents for the jobs
  waiting plus the jobs running. GitHub's runner scale sets size the pool to the jobs assigned to it. KEDA starts one
  worker for each item in a queue.
- **They keep room free above the current work.** GitHub's runner scale sets run the assigned jobs plus a set number
  of spare runners (`minRunners`). Kubernetes clusters run placeholder pods that real work pushes out, so new work
  never waits for a machine to start.
- **They pair a planned floor with a reactive rule and take the higher.** AWS predictive scaling sets a floor from
  what it expects, and target tracking reacts to what happens. When the two disagree, the larger wins. Buildkite
  pairs scheduled minimums with its demand scaler the same way.
- **They add machines.** None of them change the size of a running machine.

Muxxy cannot add machines yet. So it takes the first three ideas, and pays for a resize seldom and at a quiet moment.

Sources: [GitHub runner scale sets](https://docs.github.com/en/actions/how-tos/manage-runners/use-actions-runner-controller/deploy-runner-scale-sets),
[Buildkite Elastic CI Stack](https://buildkite.com/docs/agent/self-hosted/aws/elastic-ci-stack/architecture),
[KEDA scaling jobs](https://keda.sh/docs/2.13/concepts/scaling-jobs),
[Kubernetes node overprovisioning](https://kubernetes.io/docs/tasks/administer-cluster/node-overprovisioning),
[AWS predictive scaling](https://docs.aws.amazon.com/autoscaling/ec2/userguide/predictive-scaling-policy-overview.html),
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

The list jumps from 12 slots to 28, and the VM's cost almost triples. n2-standard-48 holds fewer runs than
n2-highmem-32 and costs more, so the rule never picks it. Before turning auto-scaling on, a sysadmin adds a size
between 12 and 28 slots to Machine prices, with its price from Google Cloud's price list. A machine with about 176 to
192 GB holds 18 to 20 runs. This spec does not guess its price.

## What changes

### 1. The limit follows the VM

With auto-scaling on:

- `store.max_parallel()` returns the VM's slots. The task policy's `max_parallel` stays stored and is not used. The
  planner's goal limits and `GET /v1/limits` read the same function, so they follow.
- The task policy save skips the check that `max_parallel` fits the VM (`fits_vm=False`), so a shrink never blocks
  a save of the reviewers or spend limits. `_more_than_the_vm` reports nothing, so its need does not show.
- The Parallel tasks field in Configuration shows the VM's slots, read-only, with "Set by auto-scaling. Turn it off
  in Advanced to set it here."
- The scheduler counts a running task as the sandboxes it uses: its `attempts`, at least 1. A task with 3 attempts
  takes 3 of the limit, so the VM never runs more sandboxes than it holds.

With auto-scaling off, all of this works as it does now.

### 2. Muxxy measures the work that wants to run

- **The slot check moves last.** In `Admission`, the check for a free slot runs after the goal, budget,
  goal limit and path checks. The hold keeps its kind, `system_parallel`, and its sentence. It now means a slot is
  the only thing the task waits for. A task that also waits on its goal or a path shows that hold instead, which is
  more accurate.
- **The scheduler records each minute's demand.** A new table, `scheduler.demand_minute`: the minute, the most
  sandboxes running in it, the most wanted in it, and the limit then. Wanted is the sandboxes running plus the
  sandboxes of tasks held only for a slot. Smoke tasks are left out, since `capacity.slots` already keeps one slot
  for them. Each admission pass updates the minute's row with the larger values, in the same transaction as its
  holds. Once a day the same pass deletes rows older than 90 days.

Wanted can go above the limit, so the history now shows demand the VM could not serve.

### 3. Muxxy works out the slots it needs

A pass in the planner, `costs/autoscale.py`, runs every 5 minutes (`passes.every("autoscale", ...)`) as the
deployment's own work.

**Slots needed = the busy-hour demand + room for new people.**

- **The busy-hour demand:** over the last 28 days, the most sandboxes wanted that held for 10 minutes in a row. For
  each run of 10 minutes, take its lowest minute; the busy-hour demand is the highest of those. This keeps one short
  spike from tripling the bill.
- **Room for new people:** the slots kept for a new person (a setting, below), for each person whose first goal is
  in the last 14 days. A person's first goal is the oldest goal they own (`goal.owner`, else `created_by`), System
  health's goals left out. A deprovisioned person gets no room. Their own tasks also show in the demand, so for 14
  days they count twice. That is the headroom, and it ends as their history takes over.

### 4. Muxxy picks a size

- The size is the cheapest machine type in Machine prices whose slots (`capacity.slots` at `KERNEL_SHARE`) are at
  least the slots needed, from those whose price is at most the largest size Muxxy may grow to.
- When none of those holds enough, Muxxy picks the one with the most slots, the cheapest when two tie. Every
  sysadmin gets the need `vm_ceiling_low`.
- When the picked size is the one the VM runs, nothing happens.

### 5. When Muxxy resizes

A resize stops new tasks until the VM is back. Muxxy picks a moment when that stops nothing.

- **Growing.** Muxxy grows at the first pass where no task is running. In that pass it turns the drain on
  (`POST /v1/kill-switch` with `{"mode": "drain"}`, as `operator` `auto-scaling`), then counts the running tasks
  again, since admission may have started one in between. If one started, it turns the drain off and waits for the
  next quiet pass. Otherwise it writes the ask and starts the deploy, and nothing is caught. The new VM's boot turns
  the drain off. When the deploy cannot be started, Muxxy cancels its ask and turns the drain off in the same pass. A
  merge's deploy that runs first applies the ask, which is fine, since the drain is already on.
- **No quiet moment.** When a grow has waited 24 hours, Muxxy grows at the first pass with 2 or fewer tasks running.
  The deploy's drain waits for those. This never comes sooner than 24 hours, so it never stops a new person's first
  tasks. Until the grow, a new person still gets the next free slot (`fair_order`).
- **Shrinking.** Muxxy shrinks only when the smaller size has been the pick at every pass for 7 days, and only at a
  pass where no task is running, in the same steps as a grow. It never shrinks without a quiet moment.
- **Not too often.** Muxxy makes no ask in the 24 hours after the VM's size last changed.
- **A failed ask.** When an ask of Muxxy's fails (`restart._fail`, or a deploy that brings the VM back at its old
  size), Muxxy makes no ask for 3 days. Every sysadmin gets the need `vm_resize_failed`. Muxxy logs a new error for
  its own asks, "auto-scaling could not move the VM to %s in %s deploys", since the admin's line keeps its words.
- **An admin's choice wins.** Muxxy makes no ask while an admin's ask is open, nor for 7 days after an admin's ask,
  an admin's cancel, or a size change Muxxy did not ask for (such as a manual Run workflow with a `machine_type`).
  `restart.cancel` writes a row with `asked_by` set to the admin and the outcome `canceled`, so a cancel is
  recorded. The Scale and cost page says when Muxxy may ask again.

### 6. Muxxy's plan outlives a restart

Deploys restart the planner, so the pass keeps its state in a new table, `costs.autoscale_plan`, one row: the size
picked, since when it has been the pick (the 7-day shrink streak), the slots needed and each part, when a grow first
became due, and the time before which Muxxy may not ask (after a failure or an admin's choice). The migration only
adds.

### 7. Settings

On Advanced, Tasks and runs (`config/advanced.py`, and the matching list in `console/src/features/config/advanced.ts`
that `tests/config/test_advanced.py` checks):

| Setting | Name | Type | Default |
| --- | --- | --- | --- |
| Resize the VM by itself | `autoscale` | switch | off |
| Largest size Muxxy may grow to | `autoscale_ceiling` | `CHOICE`, from Machine prices | none |
| Slots kept for a new person | `autoscale_new_person_slots` | whole number, 0 to 20 | 3 |

- Auto-scaling is off until a sysadmin turns it on, since it changes what Muxxy costs. A stored value the check
  refuses reads as off.
- The save refuses auto-scaling on without a largest size: "Pick the largest size Muxxy may grow to."
- A saved largest size that is no longer in Machine prices stops Muxxy growing. It still shrinks. The need
  `vm_ceiling_low` says why.
- 3 slots for a new person is a starting value. Section 10 says how to check it.

### 8. Telling the sysadmins

- **The Scale and cost page** shows a line above the sizes, from `GET /v1/costs/scale`'s new `autoscale` field.
  When a change is due: "Auto-scaling: Muxxy needs 14 slots: 11 at the busy hour and 3 for a new person. It moves to
  n2-highmem-32 at the next moment with no task running." When none is: "Auto-scaling: Muxxy needs 9 slots. The VM
  holds 12." When off: "Auto-scaling is off. Turn it on in Advanced." Hovering the new people's part lists them. The
  page keeps its Restart button.
- **An event** `vm_size_planned`, version 1, each time the pick changes: the slots needed and each part, the size the
  VM runs, the size picked, and why Muxxy waits. Registered in `tests/events/registered_schemas.json`, and in the
  change map in `events/types.py` as changing `config` and `needs`.
- **Needs** (`planner/actions.py` with a `said` sentence and an `ASKS` label, served by `GET /v1/needs`, tested in
  `tests/planner/test_needs.py`), for sysadmins only:
  - `vm_ceiling_low`: "Muxxy needs 30 slots, and the largest size it may grow to holds 28." Also shown when the
    saved largest size is not in Machine prices.
  - `vm_resize_failed`: "Muxxy could not move the VM to n2-highmem-32. It will try again on Dec 25." Its button
    opens the deploys on GitHub.

### 9. Where the code goes

- `src/meta_harness/costs/autoscale.py`: the pass, the slots needed, the pick and the timing. New file.
- `src/meta_harness/costs/migrations/`: `costs.autoscale_plan`. `src/meta_harness/scheduler/migrations/`:
  `scheduler.demand_minute`.
- `src/meta_harness/costs/restart.py`: the deploy start moves out of the route into a function both use. `cancel`
  records who canceled. Auto asks log their own failure line.
- `src/meta_harness/costs/scale.py`: `GET /v1/costs/scale` adds `autoscale`.
- `src/meta_harness/config/store.py` and `config/kinds.py`: the limit follows the VM, and the save skips the fit
  check, when `autoscale` is on.
- `src/meta_harness/scheduler/admission.py`: the slot check moves last, a task counts its attempts, and each pass
  records the minute's demand.
- `src/meta_harness/config/advanced.py` and `console/src/features/config/advanced.ts`: the three settings.
- `src/meta_harness/planner/actions.py` and `planner/needs.py`: the two needs.
- `src/meta_harness/events/types.py`: `vm_size_planned`.
- `console/src/features/admin/ScalePage.tsx`: the auto-scaling line. `console/src/features/config/ConfigViews.tsx`:
  the read-only Parallel tasks field.
- `docs/technical-design.md`: Scale and cost, the scheduler's limit (which still describes `system_parallel`), and
  the VM's size under Deployment.

### 10. Check before building

Production data was not read for this spec. Before building, read from production:

- The busiest moment in `costs.run_span` over the last 28 days, and the hours tasks held `system_parallel`. If tasks
  already wait at 10, raising Parallel tasks to 12 is the first step, and needs no new code.
- How often a task runs more than one attempt, and with how many. That says how much counting attempts lowers the
  tasks that run at once.
- Each person's busiest moment in the 14 days after their first goal. Their median sets the slots kept for a new
  person in place of 3.
- How long the VM took to stop, resize and start on the resizes in `costs.machine_size`.

## Done when

- With auto-scaling on, a 12-slot VM, a busy-hour demand of 11 and a largest size of n2-highmem-32, a new person's
  first goal makes Muxxy pick n2-highmem-32 (11 + 3 = 14 slots needed).
- Muxxy asks at the first pass with no task running, and in that pass Muxxy turns the drain on before it writes the ask.
  When a task starts between the first count and the drain, Muxxy writes no ask and turns the drain off.
- When `start_workflow` fails, Muxxy cancels the ask and turns the drain off in the same pass.
- With no quiet moment, Muxxy asks after 24 hours at the first pass with 2 or fewer tasks running, and not before.
- After a grow, the scheduler runs as many sandboxes as the new VM's slots, and `GET /v1/limits` says the same
  number.
- A task held for a slot only, with wanted above the limit for 10 minutes in a row, raises the busy-hour demand
  above the VM's slots, and Muxxy picks a bigger size with no new person.
- A task in a paused goal gets the goal's hold, not `system_parallel`, and does not count as wanted.
- A smaller pick that holds for 7 days, with a quiet pass, makes Muxxy ask for the smaller size. One that holds for 6
  does not. The 7 days survive a planner restart.
- A failed ask of Muxxy's makes it wait 3 days and shows `vm_resize_failed`.
- Muxxy makes no ask while an admin's ask is open, nor in the 7 days after an admin's ask, cancel, or a resize Muxxy
  did not ask for.
- The save refuses auto-scaling on with no largest size.
- Turning auto-scaling off stops every ask, and Parallel tasks limits the tasks again.
- No test calls Google Cloud or GitHub: tests replace `start_workflow` on `code_hosts.GitHub`.

## Out of scope

- Running tasks on more than one machine. That is the lasting fix: a pool of machines that grows and shrinks with
  the tasks waiting and planned, so scaling never stops Muxxy. It is a separate spec.
- Reading a plan's task count as demand. With one VM, Muxxy cannot resize fast enough for one plan's tasks to
  matter. It matters once tasks run on a pool.
- Counting a person from an invite or a sign-in. An invite records a button press, and many people sign in without
  starting work.
- Changing how the deploy drains or how the VM resizes.
- Adding sizes to Machine prices by itself.
