# Deploys disrupt no work

Status: asked for by the owner on 2026-12-07, as a first principle. Steps 1 to 5 are built.

## Requirements

1. A deploy disrupts no work. No task, run, review, plan, sweep, model call or person's request fails,
   restarts, loses progress or shows an error because of a deploy. Muxxy deploys itself on every merge while
   people's goals run.
2. Old and new code run side by side while a deploy restarts the services. A change removes nothing the old
   code still reads, such as a file, a column, an event field or an activity, until a later pull request.
3. A deploy that fails partway leaves the running release as it was.
4. A problem a deploy causes is never filed as a defect, and Muxxy asks nobody about it.

## What a deploy does today

`deploy.yml` applies the release stack, which swaps the edge, then updates the VM in place. On the VM,
`startup.sh` runs `git checkout -f` in `/opt/meta-harness`, and `boot.sh` runs `uv sync`, builds the images,
restarts the gateway and restarts the services one at a time, the worker last (`services.sh`).

Postgres, Temporal and Redis are not restarted. A running sandbox keeps its container, and `run_harness`
re-attaches to it after a worker restart. The scheduler is idempotent, and the console's event stream
reconnects.

## What a deploy disrupts

- **The egress proxy.** `mh-egress` requires `mh-images`, and `mh-worker` requires `mh-egress`, so restarting
  the images restarts both. `stack.sh` removes the proxy before its drain runs. The new proxy joins only the
  networks of sandboxes started after it, so every running sandbox loses the model and the worker.
- **Files under running processes.** The checkout and `uv sync` change the tree the old services run from.
  The worker restarts last, up to half an hour later. Until then it imports new modules into old code and reads
  files that may be gone (prompts, PR #1184). Temporal loads the new `workflows.py` for each new workflow.
- **Activities on a worker stop.** The worker has no graceful shutdown, so a stop cancels its activities, and
  each cancel spends a try. `wait_merge_checks` has five tries and `run_base_checks` one.
- **Requests on a service stop.** A service gives open requests 5 seconds. Approving a plan runs for minutes
  inside its request, and a sweep cut between filing an issue and saving its record files the issue twice.
- **The gateway.** It stops taking calls at once while it drains for up to ten minutes. A run's harness waits
  that out; `ai.ask` gives up after 45 seconds.
- **Order.** The edge and the console move to the new release before the VM does, so the console calls routes
  the old services lack.
- **Migrations.** They take locks with no time limit, and nothing checks that they only add.
- **A failed boot.** A failure before `boot.sh` sets its rollback leaves the new checkout with the old venv.
  The worker's health check passes a worker that crash-loops.
- **Health.** A deploy's interruptions reach System health as problems, and nothing knows a deploy ran.

## Design

- **A release per commit.** The VM checks out each commit in `/opt/meta-harness-releases/<commit>` with its own
  venv. `/opt/meta-harness-current` links to the running one, and each unit runs from that link. A process
  keeps the tree it started from until it restarts, so old code never reads new files. A boot that fails before
  the link moves leaves the running release as it was. The VM keeps the running release and the one it replaced.
- **Drain before stop.** The worker stops polling and gives its activities time to finish, under a longer
  `TimeoutStopSec`. An activity cut by a stop spends no try: one shared wrapper reads `WorkerShutdown` for
  every activity. A unit that only needs another one to have run says `Wants=`, so a restart of the images
  restarts nothing else.
- **A new egress proxy starts beside the old one.** It joins every run network before the old one
  leaves, and a sandbox's address for it does not change.
- **Long work leaves the request.** Approving a plan and drafting are jobs (`passes.once`) that outlive a
  restart. A sweep records what it is about to file before it files it, so a second try finds it.
- **A new gateway starts beside the old one,** on a second port, and the old one drains while the new one
  takes calls.
- **The VM moves first.** The edge and the console move once the VM runs the new commit.
- **Migrations wait briefly and try again.** A migration sets a lock timeout, and a test fails one that drops
  or renames.
- **Health knows a deploy.** The VM records the window of each deploy. A problem logged inside it has
  `deploy` as its owner, and is never a defect or an ask. The worker's health check waits until it polls.

## Checks

- An e2e check merges a change while a task runs, and the task finishes with no extra try.
- A test fails a migration that drops or renames.
- A test shows an activity stopped by a worker shutdown spends no try.
- A test shows a problem logged inside a deploy window is never a defect.

## Build order

1. The principle, in the design doc and the charter, and drain before stop.
2. The egress proxy replaced beside the old one.
3. A release per commit.
4. Long work out of requests, and the sweep's record before it files.
5. The gateway replaced beside the old one, and the VM before the edge.
6. Migrations, and health that knows a deploy.
