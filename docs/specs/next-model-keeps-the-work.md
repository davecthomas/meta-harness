# The next model goes on from the kept work when a provider fails

## Why

A run can start from work an earlier run did. A run still going at its turn checkpoint hands its work to a stronger
model. A paused goal's run and a retried task go on from their kept work too.

If that run then fails because its model's provider failed, the route's next model starts from the base. The kept work
is thrown away, and the task pays for the same turns twice. The provider failed, so nothing was wrong with the work.

A handover also looks like a failure in two places, though the run did nothing wrong.

## What we want

- **The next model starts where the failed one did.** In the run loop (`RunTask._run_loop` in
  `src/meta_harness/run_service/workflows.py`), a run that started from kept work (`_GoOn`) and ended with the step
  `next_candidate` (`failures.of_run`) leaves that kept work for the next pair. The next run gets the same work and is
  told the same thing first. This holds for a handover, a resumed run and a retried task. It also holds when the route
  runs out of pairs and moves up a tier.
- **Work the failed run added is not kept.** The next run starts from the commit the failed run started from.
- **A run that started from the base changes nothing.** The next model starts from the base, as it does now.
- **It sits behind a patch.** Use `workflow.patched("next-model-keeps-work")`, since the next run starts with other
  arguments. Record a history of the new path and keep the old ones.
- **A handover never shows as an error.** Both places ask `handedOver` (`console/src/features/tasks/handover.ts`):
  - The terminal (`console/src/terminal.ts`) prints a run that handed its work over as a status line, "run handed over
    to a stronger model", where it now prints an error line.
  - The task's attempts (`console/src/features/tasks/Attempts.tsx`) show why it was handed over in the dimmed color,
    where they now show it in red.

Paths: src/meta_harness/run_service/workflows.py, tests/run_service, console/src/terminal.ts,
console/src/features/tasks/Attempts.tsx, images/harness-pi/test/server.test.ts

## Tests

- A task steps up, and the stronger model's provider fails. The tier's second model starts from the kept commit, with
  the same handover brief.
- The same for a resumed run and for a retried task.
- A first run that started from the base and met a provider failure is followed by a run from the base.
- The old histories still replay (`tests/run_service/test_replay.py`).
- In the harness, a run that an operator stops during the turn that reaches its checkpoint ends as stopped, not as
  handed over (`images/harness-pi/test/server.test.ts`).
- The terminal and the attempts show a handover without the error color, and a failed run with it.

## Out of scope

- A retry a person or Muxxy asks to run on a stronger model. It starts from the base on purpose.
- When a run hands its work over, and to which model.
