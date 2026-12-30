# One sentence for each fact, wherever a person reads it

## Why

`src/meta_harness/said.py` holds the sentence for each thing that can stop a task or hold an issue. A few places still
write their own, so one fact reads two ways:

- **A missing GitHub permission has no name.** The task page says the App "lacks a permission the task needs". It
  never says which one, though the error names it. A sysadmin has to look it up in the logs.
- **The tracker and the page disagree.** The comment on a held issue posts the reason Muxxy recorded
  (`src/meta_harness/planner/tracker_replies.py`). The issue's card shows the hold's sentence from `said.HELD`.
- **The console writes two of its own.** A task's path adds "Muxxy ran it again", and `blockedWait` says what a
  blocked task waits for in words the planner doesn't use.

## What we want

- **The sentence names the permission.** `GrantMissing` already sends `permissions` with the task's facts.
  `needs_github_app_permission` in `said.KINDS` reads them: "Muxxy's GitHub App reaches this task's repository but
  lacks a permission the task needs: contents (write)." With several, it lists them with commas. A record with no
  names keeps today's sentence. The step after it doesn't change.
- **The tracker comment gives the card's sentence.** `tracker_replies` builds it with `said.held_text`, from the same
  link the card reads. A step only a person can take keeps its own comment (`person_steps.told`), and so does an
  issue Muxxy refused. The comment is still posted once for each reason, so no issue gets a second comment when this
  ships.
- **The server writes the console's two sentences.** The status event that starts a task again carries the words for
  its earlier try, and `path.ts` shows them. A blocked task's row carries what it waits for, from the function the
  Board uses (`board.waits_said`). `WaitLine` still links each issue's name. An event or a row from before this
  shows what it recorded, with nothing added.
- **The guard covers the rest.** `tests/supervisor/test_one_wording.py` also fails:
  - a string that ends "then retry the task" anywhere in `src/meta_harness` outside `said.py`, except in an error's
    own remedy;
  - a console file that writes "Muxxy ran it again" or "Waiting for other issues".
- **Unused code goes:**
  - `Said.as_dict` in `said.py`, which nothing calls.
  - `said.DECISION_KINDS` and `needs.forget_watch`, which only tests use. They move into the tests.
  - The empty `NOT_MOVED` lists in `tests/test_ai.py`, `tests/test_errors.py`, `tests/test_passes.py` and
    `tests/test_prompts.py`. Each check stays, with no list.
  - The four copies of the step that marks an issue closed and records it: `undo_split.py`, `close_removed.py`,
    `cancel_issues.py` and `sizing_api.py` in `src/meta_harness/planner`. They become one function in
    `src/meta_harness/planner/store.py`.

`docs/specs/actions-that-fix-the-cause.md` settles the label of each step that lifts a stop. This spec changes none.

Paths: src/meta_harness/said.py, src/meta_harness/supervisor, src/meta_harness/planner, src/meta_harness/tasks,
console/src/features/tasks, tests/supervisor/test_one_wording.py, tests/planner, tests/test_ai.py,
tests/test_errors.py, tests/test_passes.py, tests/test_prompts.py

## Tests

- A task stopped by `GrantMissing` with `contents: write` names it on the task page, in the needs list and in the
  tracker comment. One with no permission in its facts reads as it does now.
- For each kind in `said.HELD`, the tracker comment holds the sentence the card shows. An issue whose reason was
  already posted gets no second comment.
- A task that ran again shows the server's words for its earlier try, and an old event shows no added sentence.
- A blocked task reads the same on the Board, the task list and its own page.
- The guard fails a new second wording in a planner module and in a console file.
