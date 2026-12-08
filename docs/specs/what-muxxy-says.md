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
  stopped task, and they disagree. The server sends one sentence for each of its 135 kinds at every tone and detail, and no page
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

1. true now. It predicts no outcome. A sentence about a wait names the clock time Muxxy next acts, and the server
   replaces it once that time passes.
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
| `text`, `wordings` | What happened, why, and what comes next, at the default setting and at every tone and detail. As today, with `why` added to each `Kind`. |
| `until` | For a wait: the clock time Muxxy next acts, which the sentence names. |
| `why`, `suggested` | For an ask outside a task, such as a need or an issue left open. Why it is the person's, and the choice that fits, or none. |
| `refs` | Each issue, task, pull request or goal the sentence names: its type, label and address. |
| `raw` | The reason as recorded, whole. Shown only under Details. |
| `raw_by` | Who wrote `raw`: Muxxy, an outside system or a person. |

**What Details holds.** Each fact is drawn once. When the full sentence (`details`) contains the shown sentence,
ignoring case, punctuation and refs, the console draws the full sentence in its place, with its refs as links, and folds
nothing for it. A fuller sentence that adds other words sits under Details. A `raw` that Muxxy wrote stays out of
Details once a sentence came from it, and is in the task's events. A `raw` an outside system or a person wrote stays
under Details. A value with no `raw_by` keeps `raw` under Details unless it repeats what is drawn. With nothing left to
fold, the page draws no Details control. `saysOnce` (`console/src/saysOnce.ts`) fails a page test that draws a sentence
or a named fact twice.

`said.KINDS` is the only place such sentences live. A decision's `reason` and `ask`, a hold's reason and an error's text
stay as log text and reach a page only as `raw`.

**Waits.** The Task Manager computes `until` as a clock time: when the task stopped, plus its rule's wait
(`RETRY_WAITS`). When that time passes, its next pass serves the sentence for what happened then, and the
`task_standing` event sends it. The console picks no sentence by the clock, so `said` has one sentence at a time.

**Buttons.** The modules that decide a task's buttons today keep deciding them: `moves` and `recommended` on its
standing (`supervisor/moves.py`), and a need's action in `planner/actions.py`. `said.py` decides no button. It scales a
sentence's length to the goal's autonomy.

**One verdict for a failure.** A failure's diagnosis stays. `FailureGroups` groups failures by a diagnosis's `kind`.
`Remedies.tsx` picks its buttons from `remedies` and its Configuration tab from the kind. The diagnosis kinds, their
remedies and the `retry_more` of a used-up spend limit stay as they are. `explain` builds its `summary`, `cause` and
`fix` from the same `Kind` as the served sentence, so both say one thing. A task's page draws the served sentence alone.
A list of failures across tasks draws the diagnosis.

### Record each cause where the stop happens

The code that records a stop records its cause as a fact beside the reason: `cause` in a task's `reason_facts`, from
one fixed list, and `held_kind` on an issue's link. It also records any fact the words carried, such as what a
second model found missing after a run changed nothing.

`failures.py`, `rules.py` and `explain.py` read the cause itself. A worker restart and a missing model key are two
causes with two decisions, whoever owns them. One table, `CAUSES`, gives each cause its decision (retry outside the
task's tries, retry within them, wait for an outside system, ask a person, or none) and its diagnosis kind and
remedies. The cause's owner only labels the sentence.

A record with no cause goes through one function, `failures.from_words`, that matches words as today. Records from
before the change have none, and so do records the earlier code writes while a deploy restarts the services. A cause
missing from the table is `unknown`: it decides as a permanent failure does today, and its sentence says Muxxy could
not tell why.

`RunTask` already passes `reason_facts` to `set_task_status`, so a `cause` in it changes no workflow command and needs
no `workflow.patched`. This design adds no activity and no timer to a workflow. The Task Manager and the planner record
their stops outside `RunTask`. The migration for `held_kind` only adds a nullable column.

### One rule function, on every channel

`said.breaks(text)` returns what `said.leaks` returns, plus each sentence that predicts an outcome or promises a time
without naming one. It runs on the sentence as served, with its facts filled in.

`tests/test_principles.py` gets `CHANNELS`: each channel whose texts the code can list. Each has a function that
yields every text it can serve. Every text passes `breaks` at every tone, detail and autonomy level. The channels:

- a task's `said`, and its standing and diagnosis
- a need's `what` and its ask
- an issue's hold, refusal, set-aside reason and board line
- a goal's moves and budget alert, and the plan's decision
- an outside system's sentence
- a remedy's `next`

The test lists each text that breaks the rule on the day it lands, by channel and kind. The kind `failure_unread`
is one, for "shortly". The issue that fixes it removes the entry.

Two more channels cannot be listed from the code. Each gets its check where the text passes.

**Model-written text.** Updates, Overview reports and answers, narratives, next steps, plan findings and gaps, sizing
reasons, and model-written posts to a tracker or a code host. The writing pass (`run_service/writing.py`) gains a
last step, `said.checked`, after its rewrite. `outbound.prepare` reaches the pass through `writing.check_all`. Every
model-written channel the console shows calls the pass too, and a test fails one that skips it, as the sizing reasons
do today. Today the pass sends on the original text when a rewrite fails or runs out of time. With `checked`:

- A sentence that still breaks the rule is left out of the text.
- On a console channel, a text with nothing left shows "Muxxy wrote this, and it did not come out plain." The text as
  written is under Details.
- On a tracker or a code host, a post with nothing left is withheld. The pass records that as an event admins see,
  with the text as written.
- When the channel's daily limit is spent, the pass calls no rewrite, and leaves out the same sentences.

**An API error's `detail`.** The services raise `HTTPException` in over 270 places, and most details are f-strings
whose interpolated error is the raw part. Each service's app installs one handler for `HTTPException`. It takes the
internals out of the `detail` with `said.py`'s `_SCRUB` patterns, keeps its remedy sentence whole, and logs the
detail as raised. A test fails an app without the handler. In tests, an autouse fixture in `tests/conftest.py`
replaces `TestClient`, which 55 test files construct themselves. It fails a test whose error answer breaks the rule.

### Tests that fail each new case

Two tests land before any fix, so no parallel work adds a case while the other issues fix the rest. Each finds cases by
kind and keeps a list of the cases that exist on the day it lands. The test matches a case by its file, its kind and its
code, never its line, as `deploy/type_ratchet.py` matches a type error. A case missing from the list fails the test,
even when the same change removes another. A listed case that is gone fails until the change deletes its entry, so the
list only shrinks.

**Server** (`src/meta_harness`):

- a slice `[:N]` of any length on a reason or a detail that goes to a task's status, a standing, an event or an API
  answer. One named constant holds the only cap, for Temporal's payload size.
- `type(err).__name__` in text that does not go to a log call.
- a regular expression, `startswith` or `in` test on a reason field. `failures.from_words` is exempt by name for
  good.
- a string literal `breaks` refuses.

**Console** (`console/src`, by the `typescript` AST):

- a raw field drawn outside `Said`, `Details`, `ErrorAlert`, `errorText` or `ReadFailed`. A call to `say` or
  `sayInline` on a raw field outside `Said` is such a case.
- a name drawn outside `IssueLink`, `TaskName`, `PrLink` or Details.
- a string with a promise of a time or a first-person future. `breaks` and this test read the refused phrases from one
  list. "As soon as" is off that list: it states a condition and promises no time.
- a read of an error's `message` outside `ErrorAlert` and `errorText`.

### The console only draws

One component, `Said`, draws a served sentence at the reader's voice, its `refs` as links, and its `raw` under one
shared `Details` fold. `ErrorAlert` and `errorText` draw errors. The console holds labels, headings and Help. It holds
no sentence about the state of a task, an issue, a goal or a plan.

`Said` lands first, drawing the sentence the server sends today. The server changes a sentence only after a page
draws it.

### One event list, one store

Each `EventType` in `events/types.py` declares, in code, what it changes: a task's sentence, an issue's, a goal's, the
plan's, the needs, or nothing. No payload changes. A test fails a type that declares none of these. A cost event or
a settings event declares nothing, and the console reloads nothing for it.

The console keeps one store of served sentences, counts and needs. It listens to the event stream once, reloads what
an event's type declares, and every page reads from the store. The console builds `WORK_EVENTS` from the server's
declarations. The store keeps the slower timed read `goalSync.ts` has today, since the stream can drop an event.

A task can change before the Task Manager's next pass. `moves.served` already keeps a move only while the task's
current status allows it, for the moves of a wait and for cancel. One table gives every move the statuses it applies
in, so a retried task offers no Retry and its other buttons stay.

## Issues

Label `muxxy-voice`. Jira Blocks links hold the order. As of 2026-12-03 the rewrites below exist as drafts, Jira still
holds the earlier texts, and nobody has filed the new issues.

| Order | Issue | What it does |
| --- | --- | --- |
| 1 | New: the rule and the server's tests | The rule in the design doc, `said.breaks`, `CHANNELS`, and the server test of new cases. Blocks every server issue. |
| 1 | New: the console's test and `Said` | The console test of new cases. `Said` and `Details`, with the Task Manager panel drawing today's served sentence. Blocks VL-15038 and VL-15039. |
| 2 | New: record causes | `cause`, `held_kind` and `CAUSES`, with `failures.py`, `rules.py` and `explain.py` reading the cause. Blocks VL-15038, VL-15051 and VL-15053. |
| 2 | New: log text stays in the log | Whole reasons, no character cuts, no exception names in text for people, and the API error handler. Blocks VL-15040. |
| 3 | VL-15038 | A stopped task has one writer: what stopped it, what would let it go on, what Muxxy does now and when. Blocks VL-15039, VL-15041 and VL-15044. |
| 3 | VL-15053 | A run the sandbox blocks says so through a `blocked` tool, and is neither retried on a stronger model nor split. |
| 3 | VL-15051 | Each kind of hold has the one ask that lifts it. |
| 4 | VL-15052 | Every served sentence has `refs`, and every ask has `why` and `suggested`. |
| 4 | VL-15041 | Sentences and controls scale to the goal's autonomy. Relates to VL-14650, which covers what Muxxy does. |
| 4 | New: check model-written text | `said.checked` as the writing pass's last step, on every model-written channel. Covers VL-14421. |
| 5 | VL-15039 | The task page says each thing once, through `Said`. Blocks VL-15040 and VL-15044. |
| 6 | VL-15040 | Every other page draws through `Said`, and the console test's list is empty but for its permanent entries. |
| 6 | VL-15044 | Event declarations, the one store, one owner table, and counts that count each task once. |

VL-15053 and VL-15044 change what Muxxy does as well as what it says: which failures Muxxy retries, and how it counts
tasks. Each keeps a test of today's behavior for the cases it leaves alone.

Two issues leave the label, since they are about what Muxxy does:

- **VL-15042**, rewritten: Muxxy finds what it cannot do before work starts. The planner makes no task for a step
  only a person can do, and Muxxy asks for a missing GitHub permission when the console loads and in New goal. It takes
  the two permission steps out of VL-15051.
- **VL-15043**: a deploy's worker restart ends a running review as if it failed.
