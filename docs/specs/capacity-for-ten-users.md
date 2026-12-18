# Capacity and cost for up to ten users

## The answer

1. **One more person costs about $40 to $155 a month in model calls** (light to medium use), billed to their own
   model keys unless they are an admin. On Google Cloud they cost nothing extra until the VM is full.
2. **The VM fills first with tasks waiting on people**, not with memory. Fix how Muxxy counts what fills it (Part 1)
   before buying a bigger VM.
3. **When it does fill, the next VM adds about $750 a month.** A sysadmin picks a quiet time and presses Restart,
   once Part 0 has made a resize safe.

What a month costs, by how many people use Muxxy. Each row counts today's one heavy user (about 70 merged pull
requests a week) and the rest at light use (5 a week) or medium use (20 a week).

| People | The rest use it | Runs at once, rough | VM | Google Cloud a month | Model calls a month |
|---|---|---|---|---|---|
| 3 | light | 6 | today's (e2-highmem-16) | about $590 | about $620 |
| 3 | medium | 8 | today's | about $590 | about $855 |
| 5 | light | 7 | today's | about $590 | about $700 |
| 5 | medium | 11 | today's, just | about $590 | about $1,165 |
| 10 | light | 8 | today's | about $590 | about $895 |
| 10 | medium | 18 | n2-highmem-32 | about $1,350 | about $1,945 |

- **Whose keys pay for model calls:** each person who is not an admin, on their own model provider keys. An
  admin's work may use the deployment's keys.
- **Runs at once** comes from one week of one person: about 1 run at once for every 14 pull requests merged that
  week. Treat it as a guide that could be off by half or double. Part 2 measures the real number.
- **Today's VM holds 12 runs at once**, so "today's" holds through about 11 only once Part 1 counts runs, not tasks
  in flight. Until then it fills sooner, by an amount we have not measured.

## Words used here

- **A run:** one agent working in one sandbox on the VM: writing a change, fixing it, or reviewing it. It uses
  memory, disk and CPU while it lasts.
- **A task in flight:** a task Muxxy has started and not finished. Much of its life it has no run: it waits for a
  person's review, for checks, or for budget.
- **A slot:** what the scheduler counts against Parallel tasks. Today every task in flight holds one, run or not.
- **To drain:** to stop starting new tasks and let the running ones finish, before the VM restarts.
- **The payer:** whose model keys a call is billed to.

## What we measured

Production, December 11 to 17, 2026, read on December 18 from the Scale and cost page (`GET /v1/costs/scale`), the
Users page (`GET /v1/sysadmin/users`), the supervisor's pass list (`GET /v1/supervisor`), Cloud Monitoring and
`gcloud`.

| Fact | Value |
|---|---|
| People | 1 active (an admin), 2 invited, neither signed in yet |
| VM | e2-highmem-16: 16 vCPU, 128 GiB |
| Disks | 50 GB boot disk, 100 GB data disk (Postgres, Temporal, run workspaces) |
| Slots | 12 (`capacity.slots`). Parallel tasks was 10, and was raised to 12 on December 18 |
| Most runs at once | 5 (December 15, 5 PM CST). This counts runs, not tasks in flight (`costs/scale.py`) |
| Pull requests merged | 69, on Muxxy's own repo |
| Model calls | $123.35 |
| Google Cloud bill | $135.05, of which Compute Engine $109.28 |
| VM CPU, hourly peak | median 7%, 95th percentile 21%, highest 42% |
| VM memory used, hourly peak | median 4%, 95th percentile 5%, highest 75% |
| N2 quota in us-central1 | 5,000 vCPU, none used |

**Memory.** Normal use is about 5%. Three hours reached 71% to 75%: December 10, 6 PM to 9 PM UTC; December 16,
midnight to 1 AM UTC; and December 17, 1 PM to 2 PM UTC. Each was during a burst of 3 to 6 deploys within the hour.
What used the memory is not known. Five runs at their caps would use at most 56 GiB, 45% of the VM, so the peaks
came from something else: image builds during deploys, the services, or parallel attempts (below). Finding out is
the first step of Part 0, and Parallel tasks stays at 12 only if the answer is not runs.

## How capacity works now

- **The edge** runs on Cloud Run, from 0 to 2 copies, 1 vCPU and 1 GiB each. It scales by itself.
- **Everything else** runs on one VM: the planner, task and event services, the scheduler, the worker, Postgres,
  Temporal, Redis, the HTTP Gateway, the egress proxy, and every run's sandbox.
- **How many runs fit.** At boot the VM works out how many runs fit in its memory (`src/meta_harness/capacity.py`):
  16 GiB kept for the services, then 8 GiB a run (a 6 GiB sandbox and a 2 GiB database), less one for a deploy's smoke
  task. That gives 12 on this VM. Parallel tasks is capped at that number (`config/store.py` `max_parallel`).
- **What the scheduler counts against it.** Every task in flight that holds a lock: from its start until it ends,
  including while it waits for a person's review, for checks, or for budget, with no sandbox
  (`scheduler/admission.py`, lines 5 to 13). So the 12 can fill with tasks that use no memory at all.
- **What it does not count.** A task can run up to 4 attempts at once, each with its own sandbox and database
  (`tasks/store.py` `MAX_ATTEMPTS`; docs/technical-design.md, Parallel attempts). The scheduler counts the task
  once. So 12 tasks could ask for more than 12 sandboxes.
- **Turns.** When tasks wait, the scheduler starts the next one from whoever has the fewest in flight
  (`fair_order`). It never stops a task in flight. One person who approves a large plan while others are idle can
  take every slot, and those tasks can hold them for hours while they wait on reviews.
- **Resizing.** An admin picks a size on the Scale and cost page and presses Restart (`costs/restart.py`). A deploy
  drains the VM, waits for running tasks up to the longest harness profile's time limit plus ten minutes (130
  minutes), then stops the VM, changes its type and boots it. Part 0 explains why this is not safe yet.

## What runs out first

1. **Slots, from tasks waiting on people.** With ten people, many tasks will wait on reviews at once. They hold
   slots and use no memory. A bigger VM is an expensive fix for slow reviewers.
2. **Memory, from what is not counted.** Parallel attempts, and whatever caused the 75% peaks.
3. **The shared limit on Muxxy's own model calls.** `MH_MODEL_CALLS_DAY_USD` caps every model call Muxxy makes outside
   a run (the writing pass, titles, goal updates, sizing and splitting issues, drafts, repo picks, the Overview, talk:
   every caller of `ai.ask` and `ai.converse`) at $100 in 24 hours, summed over every payer (`spend.py`). A run's
   calls are not under it: the gateway holds each run to its own spend limit. With ten people, one person's busy day
   can reach the $100, and then Muxxy refuses everyone's calls, including calls billed to other people's own keys.
4. **Disk.** Each run may use up to 10 GB of disk (`run_service/disk_watch.py`). Twelve runs could use 120 GB, on a
   100 GB data disk that also holds Postgres and Temporal. Nothing warns when it runs low. At 28 runs the worst case
   is 280 GB.
5. **CPU.** Each sandbox may use 2 vCPU, so 12 runs could ask for 24 of the 16. Runs mostly wait on their model, and
   the hourly peak was 42%, so this is not binding yet. It would show first as slow tests when many runs test at
   once.
6. **The planner and the edge.** Not a concern at ten people. A sweep takes a quarter of a second each minute. The
   planner's slowest page is the needs list (`GET /v1/needs`), which Part 2 adds to.

## Cost model

### What we pay for now

| Part | How it is charged | A month at today's use |
|---|---|---|
| Compute Engine | The VM by the hour, its two disks, the data disk's daily snapshots | $475 on the bill |
| The rest of Google Cloud | Logging, Cloud NAT, the edge, network | about $112 |
| Model calls | By the call, on the payer's keys | about $536 |

Monthly figures are a week's cost × 30.4 ÷ 7, as `costs/scale.py` turns days into months.

- **The VM's list price** is $528 a month (`config/machine_prices.json`). The bill's whole Compute Engine line,
  disks included, runs about 10% under it. E2 machines get no sustained-use discount, so that gap is not explained
  yet.
- **The Scale page's $3.92 per merged pull request** is model calls, plus the bill without Compute Engine, plus the
  VM at list price, over the 69. On the actual bill it is $3.74.
- **Not all of the cloud part is fixed.** Logging, Cloud NAT (clones and package installs), snapshots and the edge
  grow with use. The edge keeps a copy billed while any console has its live stream open, which could be about $70
  a month if one copy stays busy (not verified).
- **Not every model call is a person's.** The deployment's keys pay for System health's checks and the self-healing
  goal's tasks, for finding similar goals, and for embeddings, whose cost Muxxy does not record. We have not split
  how much of the $123.35 a week those were.
- **GitHub Actions minutes** are free on Muxxy's own repo, which is public. A new person's private repos pay for the
  checks on every pull request and fix run Muxxy opens there, on their own GitHub organization.

### What one more person costs

**In model calls: about $1.79 per merged pull request** ($123.35 over 69 last week). That was on Muxxy's own repo,
and other repos will differ.

| Use | Merged pull requests a week | Model calls a month |
|---|---|---|
| Light | 5 | about $39 |
| Medium | 20 | about $155 |
| Heavy, like today's user | 70 | about $543 |

**On Google Cloud: nothing, until the VM is full.** Then it is a step:

| Size | Runs at once | List price a month | Expected on the bill | More than today |
|---|---|---|---|---|
| e2-highmem-16 (today) | 12 | $528 | about $475 with its disks | |
| n2-highmem-32 | 28 | $1,529 | about $1,225 | about $750 |
| n2-highmem-48 | 44 | $2,294 | about $1,835 | about $1,360 |

N2 machines get up to 20% off for running all month, which E2 machines do not
([general-purpose machines](https://docs.cloud.google.com/compute/docs/general-purpose-machines),
[VM instance pricing](https://cloud.google.com/poc/compute/vm-instance-pricing)). The Scale and cost page prices
every size at list, so it overstates the N2 sizes. The step to 28 runs also needs a bigger data disk (about $20 a
month more for 300 GB). Spread over ten people, it adds about $75 a person a month.

## The plan

The checklist works now. Each part after it is its own pull request, in this order. Each updates
docs/technical-design.md in the next batched docs pull request.

### Before each invite (now, no code)

1. **Keys.** A person who is not an admin needs their own model keys before Muxxy works for them. The team decides
   whose accounts those bill (see Decisions).
2. **Room.** Open Scale and cost and compare the most runs at once in the last 7 days with the VM's 12. Its "would
   have waited" column cannot say anything useful at today's size: runs never pass Parallel tasks. Watch the Tasks
   page instead for tasks waiting with "running tasks already fill" as the reason.
3. **A resize, when one is due.** Only after Part 0. Plan it for a quiet time, an evening or a weekend. N2 quota is
   not a limit today (5,000 vCPU, none used); check it again before the step.

### Part 0: make a resize safe, and find the memory peaks

- **The deploy can cancel itself mid-drain.** The deploy job has a 75-minute limit (`.github/workflows/deploy.yml`
  line 161), and the drain may wait 130 minutes. If GitHub cancels the job, nothing turns the drain off: only the
  new VM's boot does, and the VM never restarts. Muxxy then starts no task until someone runs `drain.sh off`. Fix:
  fit the drain's limit inside the job's, with time to spare, and add a step that turns the drain off when the job
  fails or is cancelled.
- **The drain waits on tasks with no run.** `drain.sh running` lists every task whose status is running, which
  includes tasks waiting on a person's review (for as long as it takes), on a workflow change's approval (up to a
  day) or on budget. With ten people, a drain will almost always reach its limit. Fix: list only tasks with a live
  run.
- **The 75% memory peaks.** Match each peak hour against the runs, their attempts, the image builds and the services'
  memory. If runs caused them, set Parallel tasks back to 10 until Part 1 counts attempts.
- **Today's use of the shared $100 a day.** One query on `planner.model_spend`, which already records each call's
  payer, by day and payer for the last 30 days. Part 3's default comes from it.

### Part 1: count what fills the VM

The cheap lever, before any bigger VM.

- **Runs against memory.** Each run, each parallel attempt included, takes a sandbox only when one is free: the run
  waits for a sandbox as it starts, wherever it starts from (a task's first run, a fix run, a review run). The most
  sandboxes at once is the VM's number from `capacity.slots`, the one rule, unchanged.
- **Tasks in flight, separately.** Parallel tasks becomes a cap on tasks in flight, and may be set above the number of
  sandboxes (for example 3 times it), since most tasks in flight have no run.
- **A cap for each person.** A new task policy setting: the most tasks one person may have in flight. Its default and
  whether it applies only while someone else waits are a decision (see Decisions).
- **Where it shows.** A run waiting for a sandbox says so on its task, in the one wording `said.py` keeps.

### Part 2: Muxxy says when to resize

Muxxy watches its own capacity and asks an admin, instead of a person remembering to look.

- **What it reads.** The scheduler records a `task_held` event when a task starts waiting, with why
  (`scheduler/holds.py`), and a `task_admitted` event when it starts. Today it records "running tasks already fill"
  before it checks a task's other holds, so a paused goal's task can read as waiting for a slot. Part 2 records that
  hold only when no other applies, using the look-only check admission already has.
- **What it measures, each day.** The minutes when every slot (after Part 1, every sandbox) was full and a task waited
  only for one. And the longest such wait of a task whose person had nothing in flight.
- **When it asks.** On 2 of the last 7 days, more than 30 minutes full with a task waiting. Or a person with nothing in
  flight waited more than 15 minutes.
- **What it recommends.** The smallest size whose runs at once cover the most, at any moment of the 7 days, of
  runs going on plus runs waiting only for a sandbox.
- **What it asks.** One admin-only need, like the deployment's settings and System health needs
  (`planner/needs.py`), from a new action in `planner/actions.py`. Its sentence names the waits and the size. Its
  button opens Scale and cost with that size picked. Pressing Restart stays the admin's decision.
- **The other way.** When the most runs at once in 14 days would fit a smaller size with 4 to spare, the same need
  suggests it and what it saves a month.
- **Where it keeps its result.** One row a day in a new table the planner owns, which the need and the Scale and cost
  page both read. The watch is a planner background pass, run in the one planner copy that leads, as the planner's
  other passes are.

### Part 3: a model-call limit for each person

- **The shared limit covers only the deployment's keys.** The $100 a day stays, for calls on the deployment's keys and
  for work no person pays for. A call billed to a person's own keys no longer counts against it.
- **Each person gets a limit of their own** on the calls outside a run that their work makes, from a new setting with
  a default taken from Part 0's query. An admin raises one person's limit on the Users page, which keeps it in the
  database: a setting in the environment would need a deploy and would raise it for everyone.
- **The interface gains what it needs.** `spend.Limit` gains whose calls it sums, and `Ledger.spent` sums one payer's
  calls when asked, in the same pull request, as AGENTS.md requires. Both limits are rules registered with
  `spend.limit`. The refusal says whose limit was reached and who can raise it.

### Part 4: what each person costs

The Scale and cost page gains a table for the last 30 days, one row a person: merged pull requests, model calls,
cost per merged pull request, and a share of the cloud bill by the hours their runs ran (`run_span`). Model calls come
from a new query on `daily_cost.operator`, which records the goal's creator, not the payer; the table says so. Under
it, one line: "One more person like the median costs about $X a month in model calls, and nothing on Google Cloud
until the VM is full."

### Part 5: CPU in the run limit

Only once CPU starts to bind: the hourly peak passes 70% on 3 days in a week.

- `capacity.slots` also caps runs by CPU, in the same one rule. A run counts its 2 vCPU divided by an overcommit factor
  of 2, after 2 vCPU kept for the services: today's VM gives 14 by CPU and 12 by memory, so 12 stands.
- Muxxy reads no CPU or memory figures today, and the VM's account may only write metrics. Either a platform-stack
  pull request first gives it `roles/monitoring.viewer`, or a small sampler on the VM records them. Scale and cost
  then shows the week's CPU and memory peaks beside the runs at once.

## What this leaves out

- **Automatic resizing.** A resize drains the VM and restarts everything. A person should choose when.
- **More than one VM.** Not needed at ten people. The step after 44 runs at once is a second VM for sandboxes, which
  is its own design.
- **More edge copies.** Raise them from 2 if the edge's latency or CPU says so.
- **A monthly budget for each person.** Goals have budgets, and Part 3 limits calls outside runs. A cap on a person's
  whole month is a decision (below).

## Decisions for the team

1. **Whose keys pay for each new person's model calls:** their own provider accounts, or the deployment's?
2. **What making someone an admin also grants:** the deployment's keys pay for their work, and they can resize the VM,
   use the kill switch and read everyone's costs. Is admin the right way to give someone the deployment's keys?
3. **Fix the counting before buying a bigger VM:** do Part 1 first, and what is each person's cap on tasks in flight?
4. **The roughly $750 a month step:** who approves it, and do we take it before onboarding or wait for Part 2 to ask?
5. **A monthly model budget for each person:** wanted, and at what amount?
6. **Part 3's default** for each person's calls outside runs, once Part 0's query shows today's use.

## Follow-ups for the docs pull request

docs/technical-design.md still describes slots kept for System health (`system_parallel`) that the code no longer
has, and says Scale and cost's busiest moment leaves out System health's goals, which it counts.

## Tests

- **Part 0:** a cancelled or failed deploy job turns the drain off. `drain.sh running` leaves out a task waiting on a
  review.
- **Part 1:** a fix run of a task in flight waits for a sandbox when every one is in use, and starts when one frees.
  A task with 3 attempts takes 3 sandboxes. A person at their cap gets no new task started while their next waits.
- **Part 2:** a week with 40 minutes full with a task waiting on 2 days raises the need, naming the size; 25 minutes
  does not. A person with nothing in flight who waited 16 minutes raises it. A paused goal's task is never recorded as
  waiting for a slot. 14 quiet days with 4 to spare on a smaller size suggest it. `tests/planner/test_needs.py` finds
  no second decider.
- **Part 3:** a person who reaches their own limit is refused; another person, on their own keys, is not. Calls on the
  deployment's keys still stop at $100. The refusal names whose limit it was.
- **Part 4:** the table's model calls add up to the Costs page's total for the same days, and the cloud shares add up
  to the bill.
- **Part 5:** with a CPU cap, `capacity.slots` gives the smaller of the two numbers, and the memory number alone when
  the cap is off.
