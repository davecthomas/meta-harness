# What Muxxy says

Everything a person reads or can press in Muxxy comes from one text the server writes from recorded facts. Every screen
draws that one text and changes with it. One set of tests holds all of it to one rule and fails any new text that
breaks the rule.

## Problem

The console says things that are untrue, repeated, raw or contradictory. Each fix landed on the screen that
showed the report, and the same defect came back on another screen. The causes, read from the code on 2026-12-03:

- **One fact has several writers.** `supervisor/rules.py` (its `reason` and `ask`), `said.py` `KINDS`,
  `supervisor/explain.py` `RULES`, `supervisor/remedies` (`next`), `outside.py` and the console's own tables
  (`components/status.ts`, `TaskManagerPanel.tsx`, `summaries.ts`, `hold.ts`, `StepList.tsx`, `path.ts`) each describe a
  stopped task, and they disagree. The server sends one sentence for each of its 135 kinds at every voice, and no page
  draws it: only tests call `sayServed` in `console/src/said.ts`. `TaskManagerPanel.tsx`, `Standing.tsx` and
  `GoalStanding.tsx` clean the log's reason again with `say`.
- **Muxxy reads its own prose to decide.** `supervisor/failures.py` sorts failures by regular expressions over the
  recorded reason, and `explain.py` picks a diagnosis with 11 more. `planner/aside.py`, `planner/board.py`,
  `planner/splits.py` and `supervisor/loop.py` match words in reasons. `planner/actions.py` asks "split or run" for
  every held issue, whatever holds it. A cause none of them expects gets a default, and the sentence and the action
  built on it are wrong.
- **Tests hold the rule on one channel.** `tests/test_principles.py` walks the task kinds for length, leaks and
  buttons. Needs, holds, board lines, diagnoses, error messages, model-written text and the console's own strings are
  outside it. No test looks for predictions, time promises, repeats or links. `said.leaks` has no caller outside
  the tests, so only its prompt checks model-written text.
- **Log text and text for people share fields.** Workflows write `status_reason`, `held_reason`, `refused_reason` and
  `last_error` for the log, and pages show them, cut at a character count and with exception class names.
- **Each page refreshes itself.** `WORK_EVENTS` in `console/src/features/goals/goalSync.ts` is a list kept by
  hand. It lacks `task_standing`, `task_retried`, `task_driven`, `task_recovered` and `remedy_applied`, so
  pages disagree after a retry.

## The rule

Every sentence and control a person sees is:

1. true now. It predicts nothing, and a wait names the time Muxxy acts.
2. said once on a page.
3. the server's one verdict, the same on every page.
4. at the length and technical level of the reader's voice setting.
5. scaled to the goal's autonomy, with no button for a step Muxxy takes itself.
6. free of internals outside Details: no hash, model id, API path, JSON, field name or exception name.
7. linked to what it names. An ask also says why it is the person's and which choice fits.

## Design

### One served sentence for each subject

A subject is a task, an issue on a goal, a goal or a plan. The server serves one `said` for each, built by `said.py`
from the record's kind and facts. It grows from today's `said.served`:

| Field | Holds |
| --- | --- |
| `kind` | The stable id in `said.KINDS`. |
| `text`, `voices` | What happened, why, and what comes next, at the default voice and at every voice. As today, with `why` added to each `Kind`. |
| `until`, `late` | When Muxxy next acts, as a time, and the sentence shown once that time has passed with nothing done. |
| `owner` | Whose move it is: Muxxy, the person, or an outside system by its id. |
| `why`, `suggested` | For an ask: why it is the person's, and the choice that fits, or none. |
| `refs` | Each issue, task, pull request or goal the sentence names: its type, label and address. |
| `raw` | The reason as recorded, whole. Shown only under Details. |

`said.KINDS` is the only place such sentences live. A decision's `reason` and `ask`, a hold's reason and an error's text
stay as log text and reach a page only as `raw`. The sentence and the moves scale to the goal's autonomy on the server.

A failure's diagnosis stays, and its words move into `said.py`. `FailureGroups` groups failures by a diagnosis's `kind`.
`Remedies.tsx` picks its buttons from `remedies` and its Configuration tab from the kind. Both keep working: the
diagnosis kinds, their remedies and the `retry_more` of a used-up spend limit stay as they are. What changes is how
`explain` picks the kind: from the recorded cause, where today it matches the reason's words.

### Record each cause where the stop happens

The code that records a stop records its cause as a fact beside the reason: `cause` in a task's `reason_facts`, from
one fixed list, and `held_kind` on an issue's link. It also records any fact the words carried, such as what a
second model found missing after a run changed nothing.

One table, `CAUSES`, gives two things for each cause. The first is whose it is: the task's own, Muxxy's systems, an
outside system, or a permission only a person gives. `failures.py` decides from that. The second is its diagnosis kind
and remedies, which `explain` serves. Every decision and every sentence reads the cause.

A record with no cause goes through one function that matches words as today. Records from before the change have
none, and so do records the earlier code writes while a deploy restarts the services. A cause missing from the table
is `unknown`, and its sentence says Muxxy could not tell why.

`RunTask` already passes `reason_facts` to `set_task_status`, so a `cause` in it changes no workflow command and needs
no `workflow.patched`. A new activity or timer would need one. The time in `until` comes from the Task Manager's own
wait (`RETRY_WAITS`), which is outside the workflow. The Task Manager and the planner record their stops outside
`RunTask` too. The migration for `held_kind` only adds a nullable column.

### One rule function, on every channel

`said.breaks(text)` returns what `said.leaks` returns, plus each prediction and each time promise with no time in
it. `tests/test_principles.py` gets `CHANNELS`: every channel that serves text for people, each with a function that
yields every text it can serve. Every text passes `breaks` at every voice and every autonomy level. The channels:

- a task's `said`, and its standing and diagnosis
- a need's `what` and its ask
- an issue's hold, refusal, set-aside reason and board line
- a goal's moves and budget alert, and the plan's decision
- an outside system's sentence
- a remedy's `next`
- text a model writes: updates, Overview reports and answers, narratives, next steps, plan findings and gaps, sizing
  reasons
- text posted to a tracker or a code host

Two channels cannot be walked from the code, so each gets its check where the text passes.

- **Model-written text.** `said.checked(text, voice)` runs `breaks` inside the writing pass (`writing.check` in
  `run_service/writing.py`), which `outbound.prepare` already calls for every post. Some channels the console shows
  give their model the writing rules in the prompt and never call the pass. Each model-written channel calls it, and a
  test fails one that does not, so no caller can forget the check as callers forgot `said.leaks`. A text that breaks
  the rule goes back for one rewrite, within the channel's daily limit. What still breaks is left out, with the text as
  written under Details.
- **An API error's `detail`.** The services raise `HTTPException` in over 270 places, and most details are f-strings or
  other expressions that change with the request. A test checks the literal parts of each detail with `breaks`. The
  API tests build their own clients in 55 files, so one fixture in `tests/conftest.py` wraps `TestClient` for all of
  them. It fails a test whose error answer breaks the rule, which checks each error a test reaches as served.

### Tests whose counts only fall

Two tests land before any fix, so no parallel work adds a case while the other issues fix the rest. Each holds an
allowlist whose counts may only fall, as `tests/test_type_ratchet.py` does.

- **Server** (`src/meta_harness`): a slice under 4,000 characters on a reason; `type(err).__name__` in text that is
  not a log call; a regular expression, `startswith` or `in` test on a reason field; a string literal `breaks`
  refuses.
- **Console** (`console/src`, by the `typescript` AST): a raw field drawn outside `Said`, `Details`, `ErrorAlert`,
  `errorText` or `ReadFailed`; a name drawn outside `IssueLink`, `TaskName`, `PrLink` or Details; a string with a
  time promise or a first-person future; a read of an error's `message` outside `ErrorAlert` and `errorText`.

Each test computes its own starting counts on the day it lands, from the definitions above, and records them in its
allowlist. `breaks` and the console test read the refused phrases from one list. "As soon as" is off that list: it
states a condition and promises no time.

### The console only draws

One component, `Said`, draws a served sentence at the reader's voice, its `refs` as links, and its `raw` under one
shared `Details` fold. `ErrorAlert` and `errorText` draw errors. The console holds labels, headings and Help. It holds
no sentence about the state of a task, an issue, a goal or a plan.

### One event list, one store

Each event type in `events/types.py` declares what it changes: a task's sentence, an issue's, a goal's, the plan's, or
the needs. The console keeps one store of served sentences, counts and needs. It listens to the event stream once,
reloads what an event's type declares, and every page reads from the store. The console builds `WORK_EVENTS` from the
server's declarations, and a test fails an event type with none. The server serves a standing older than its task's last
change as "Checking it" with no moves.

## Issues

Label `muxxy-voice`. Jira Blocks links hold the order. As of 2026-12-03 the rewrites below exist as drafts, Jira still
holds the earlier texts, and nobody has filed the new issues.

| Order | Issue | What it does |
| --- | --- | --- |
| 1 | New: the rule and the server's tests | The rule in the design doc, `said.breaks`, `CHANNELS`, and the server's counting tests. Blocks every server issue. |
| 1 | New: the console's test | The console counting test. Blocks VL-15039. |
| 2 | New: record causes | `cause`, `held_kind` and `CAUSES`, with `explain` picking its diagnosis kind from the cause. Blocks VL-15038, VL-15051 and VL-15053. |
| 2 | New: log text stays in the log | Whole reasons, no character cuts, no exception names in text for people. |
| 3 | VL-15038 | A stopped task has one writer: what stopped it, what would let it go on, what Muxxy does now and when. Blocks VL-15039, VL-15041 and VL-15044. |
| 3 | VL-15053 | A run the sandbox blocks says so through a `blocked` tool, and is neither retried on a stronger model nor split. |
| 3 | VL-15051 | Each kind of hold has the one ask that lifts it. |
| 4 | VL-15052 | Every served sentence has `refs`, and every ask has `why` and `suggested`. |
| 4 | VL-15041 | Sentences and controls scale to the goal's autonomy. Relates to VL-14650, which covers what Muxxy does. |
| 4 | New: check model-written text | `said.checked` inside the writing pass, and the test-client check of API errors. Covers VL-14421. |
| 5 | VL-15039 | `Said` and `Details`, and the task page says each thing once. Blocks VL-15040 and VL-15044. |
| 6 | VL-15040 | Every other page draws through `Said`, and the console test's counts reach zero. |
| 6 | VL-15044 | Event declarations, the one store, one owner table, and counts that count each task once. |

Two issues leave the label, since they are about what Muxxy does:

- **VL-15042**, rewritten: Muxxy finds what it cannot do before work starts. The planner makes no task for a step
  only a person can do, and Muxxy asks for a missing GitHub permission when the console loads and in New goal. It takes
  the two permission steps out of VL-15051.
- **VL-15043**: a deploy's worker restart ends a running review as if it failed.
