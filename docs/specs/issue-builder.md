# One issue builder: every issue Muxxy writes or takes in is ready to pick up

## Why

Muxxy's job is to get issues ready to pick up, so it can write the code. An issue that is not ready to pick up is
not worth writing. Today that is not how the code works:

- Six code paths create issues. All of them write through the issue builder (`planner/issue_builder.py`), which files
  each issue once, moves it to its project's pick-up status and assigns it (`docs/technical-design.md`). Each one
  still decides on its own whether to complete the issue, size it and split it. Most skip some of those steps.
- With the Jira project VL's Pick-up status empty, every issue Muxxy filed on its own stayed in Draft, and the
  Self-healing system goal took System health's issues straight from Draft. The planner logged it at 7:29 AM on
  Dec 17: "The Jira project VL has no pick-up status, so issues Muxxy files there on its own stay where Jira first
  puts them."
- Picking up has its own exceptions. `planner/ready.py` lets an issue that is not in its pick-up status through when
  a person picked it by hand, pressed Run as written, or chose Include, and for parts of a split issue.

## The rules

These are system-wide, with no exception for any goal kind, autonomy level, System health or the Self-healing system
goal:

1. **Ready to pick up** means all three: the issue is complete (it says what to change, the outcome a reviewer
   checks, its acceptance checks and its `Paths:` line), it is right-sized (one coding run can finish it and one review
   can check it, by `split_rule`), and it is in its project's pick-up status.
2. **Muxxy writes only issues that are ready to pick up.** If it cannot make one ready, it writes nothing and says why.
3. **Muxxy picks up only issues that are ready to pick up.** A Jira project with no pick-up status chosen means
   nothing in it is ready. It does not mean "any open issue".

### A project's pick-up state: three answers, never one empty string

The code today uses an empty string for two different things, and the spec must not:

- **No statuses** (`NO_STATUS` in `trackers/base.py`): the tracker has no statuses at all. GitHub issues and Muxxy's
  own tracker are like this. Open is the pick-up state, so an open issue is in it.
- **Not chosen** (`UNSET`): a Jira project has statuses, and nobody chose its pick-up status. Nothing in it is ready
  until one is chosen.
- **A status:** the project's pick-up status, by name.

The trackers already return these three from `make_ready` (`MOVED`/`THERE`, `NO_STATUS`, `UNSET`). The same three
answers come from one read, used by writing, picking up and starting a goal alike: the tracker's `ready_status()`
returns which of the three it is, not a string that is empty for two of them. An issue's `awaits_status` gets a value
of its own for "not chosen", so `ready.waits` holds it. Today it is empty, which `ready.waits` reads as ready: that is
how the Self-healing goal took the Draft issues.

## What already exists, and is reused

The planner already has every piece. Each is used in one or two places, and the rest of the issue-creating code skips
it.

| Step | Existing code | Used today by |
|---|---|---|
| Complete an issue | Fix with AI (`planner/fix_issue.py`): one model call drafts the missing outcome, acceptance checks and `Paths:` line. The planning prompt (`plan-goal-issues`) fills the same gaps for issues it keeps. | A person pressing Fix with AI; the planning run |
| Check completeness | `sizing.known_missing`, `splits.lacking` | The sweep's sizing; splits |
| Size an issue | `planner/sizing.py` `size_issue` (one model call, `Sized`: size, reasons, missing, split, doubts) | The sweep, when it takes in an issue |
| Size a plan's new tasks | `planner/draft_sizes.py` (`findings`, `with_sizes`, resize rounds) | Planning |
| The rule for too large | `planner/split_rule.py` (`max_parts`, the split prompts) | Planner, sizer, Split draft |
| Split a too-large issue | `planner/splits.py` (draft, compose, order), `planner/split_issue.py`, `planner/auto_split.py` | A person's Split; the planner's own split of a held issue |
| File once, move to the pick-up status, assign | The issue builder, over `filings.once` and `filings.settle` | Every creator |
| Text written to a tracker | `outbound.prepare` | Every writer |

### The same step written more than once

Each of these becomes one function the builder owns, and the copies go:

- **What an issue lacks** is read by `sizing.known_missing`, `splits.lacking` and `ready.incomplete`, each with its own
  words for the same two gaps. `plans.CHECKS_HEADING` knows one of the seven headings `issue_text.CHECK_HEADINGS` does.
- **The `Acceptance checks` section and the `Paths:` line** are put together by hand in `splits.compose`,
  `fix_issue.draft_text` and `section_text`, `follow_ups.ending`, `base_fix.body`, `check_limits` and
  `health/filing.body`.
- **What a plan adds to an issue** is worked out twice in `fix_issue.py`: `planned_parts` and `Fixer.add_planned`.
- **A parent the tracker refused** is recorded by two functions named `parent_refused`, in `planning.py` and
  `split_issue.py`.
- **Sizing an issue and saving the answer** is in `sweep._size` and `Fixer.size_again`, nearly line for line.

## Who creates issues today

| Creator | Complete it? | Size it? | Split if too big? |
|---|---|---|---|
| Plan approval (`planner/planning.py`) | yes, the planning run | yes, `draft_sizes` | yes, resize rounds |
| Splits (`planner/split_issue.py`, `auto_split.py`) | yes, `splits.lacking` | no | no |
| System health (`health/filing.py`) | the check drafts it (`health/assess.py`) | no | no |
| Review follow-ups (`planner/follow_ups.py`) | no | no | no |
| Security alerts (`planner/security_alerts.py`) | no | no | no |
| A goal's own issues (`planner/goal_issue.py`: base fix, check limits) | no | no | no |

Plan approval also creates the goal's epic. No goal takes an epic in as a task, so the builder files it once and never
completes, sizes, splits, moves or assigns it.

## What we want: one issue builder

The issue builder is the only code that writes an issue to a tracker. Every creator above hands it a draft (title,
body, repo, labels, where it goes, who it is for) and gets back the issue it wrote. It gains the steps below, and then
gives back either the ready issue, or the parts it was split into, or why it could not make one ready. It runs the
same steps for every draft:

1. **Complete.** It checks what the draft lacks (`sizing.known_missing` and `splits.lacking`, one function), and
   drafts what is missing with Fix with AI's drafting, moved into the builder (or a shared module both use). A draft
   that comes complete (a plan's task, a split's part, System health's checked bug) skips the call.
2. **Size.** It sizes the draft with `sizing.size_issue`. A plan's task that `draft_sizes` already sized carries its
   size, and is not sized again. A draft that is too large goes to step 3.
3. **Split if too large.** It splits with `splits.py`, at most `split_rule.max_parts` parts, and sends each part
   back through steps 1 and 2. A part is not split again: one that is still too large is not written, and the builder
   says why.
4. **Write and make ready.** The step it has: it files the issue once (`filings.once`), creates it, moves it to the
   project's pick-up status and assigns it. A move that fails goes on the one retry list (`filings.recheck`) for every
   creator.

It writes nothing, and says why, when:

- the project's pick-up state is "not chosen" (a Jira project with statuses and no pick-up status), checked before
  anything is created or paid for. "No statuses" (GitHub, Muxxy's own tracker) writes the issue open, which is ready,
  so a goal's base fix on Muxxy's own tracker is still filed;
- a step's model call failed after its retries (the creator tries again on its next pass, as filings do now);
- a draft is still incomplete or too large after completing and splitting.

Jira cannot create an issue in a chosen status, so step 4 is two calls, and only the first may raise:

- **Create** raises only when it made no issue. Otherwise it returns the new issue's ref, which `filings.once`
  records under the filing key at once. A create whose answer was lost, after the tracker may have made the issue, is
  the case `once` already covers: the key and the issue's filing mark let the next try find that issue and file
  nothing new.
- **Move** never raises once the issue exists. It answers with the tracker's `make_ready` outcome (moved, already
  there, no statuses, not chosen), or with the reason the workflow refused or the call failed after its retries. An
  issue it leaves short of the pick-up status goes on the retry list under its ref.

Three rules keep the move safe, and the new steps must not break them:

- **The goal's link to the issue is recorded before the move.** Once an issue is in its pick-up status, another goal
  that watches its label may take it in.
- **The retry list leaves an issue alone once its task exists.** Jira's move works from any status, so a retry would
  pull an issue at work back to the pick-up status.
- **A failed move is asked of whoever can act on it.** The goal's page shows it for an issue an open goal holds. The
  sysadmin's list shows it for the rest.

A planner stopped between recording the issue and moving it leaves the issue unmoved and off the retry list. Plan
approval does not go back to one, since the plan has the issue recorded. The pick-up rule below must not leave such an
issue waiting.

GitHub issues and Muxxy's own tracker have no statuses, so open is the pick-up state there, and the move answers "no
statuses".

Costs: every model call goes through `ai.ask` with the creator's `Work`, as now. The sweep sizes an issue when a goal
takes it in, so an issue the builder sized would be paid for twice. The builder therefore keeps the sizing with the
issue's filing record and the hash of the text it read, and the sweep uses it while the text is the same. A retry finds
it there too, so it pays for nothing twice. Completing is a new call only for a draft that lacks something.

## The same builder for issues people write

When a goal takes in an issue a person wrote, the builder's steps 1 to 3 run on it too, in place:

- Complete: it fills in what the issue lacks and writes it into the issue (as Fix with AI does when a person accepts
  it), at every autonomy level, with no button to press. The planning run does this for the issues a plan covers
  (VL-16279, done): it adds checks and paths, and approval writes them. This covers the issues no plan does, such as
  one that joins a watching goal. No one approves the filling in. Where a person approves the plan, the plan shows
  what Muxxy added (VL-16279).
- Size: as the sweep's sizing does now.
- Split: as `auto_split` does now, into parts the builder writes.

Then rule 3 applies: Muxxy takes it in only once it is in the pick-up status.

This replaces today's separate paths for people's issues: the sweep's hold for size or for what is missing, the Fix
with AI button for an issue no plan covers, and the automatic split as a later pass.

## Picking up: one rule, no exceptions

- **One test**, `ready.waits`, for every goal. A Jira project whose pick-up status is "not chosen" makes every issue
  wait for one (its `awaits_status` says "not chosen", a value of its own), and Needs you asks a sysadmin to choose
  one, through the entry `filings` already has for that. "No statuses" (GitHub, Muxxy's own tracker) waits for
  nothing: open is ready.
- **No exceptions.** Picked by hand, Run as written and Include stop letting an issue through. Each one moves the issue
  to the pick-up status first (the tracker's `make_ready`), then Muxxy takes it in. The person's choice still counts,
  and the issue is ready before Muxxy works on it. The Include button on the waiting-issues list stays; only what it
  does changes.
- Issues Muxxy already works on (`task_id`, `planned_at`) stay as they are: Muxxy moves their status itself as it
  works. Parts Muxxy split are written ready by the builder.

## Starting a goal

New goal, Change goal (tracker or project) and the Self-healing system card refuse a project whose pick-up state is
"not chosen", with a link to the setting, through one check that reads the tracker's `ready_status()` and its three
answers. A GitHub goal, or one on Muxxy's own tracker ("no statuses"), is never refused for this. A goal already open
on such a project takes in nothing until one is set, and Needs you says why.

The setting's "Any open issue" choice goes away for a project a goal can use.

## What is removed

- Each creator's own completing, sizing and splitting code, where the builder now does it.
- The three exceptions in `ready.py` (`picked`, `run_anyway`, `status_choice == include` as a bypass).
- The "Any open issue" choice.
- Fix with AI's separate drafting path, once the builder holds it (its button can stay as "fill in again").

## Issues already in Draft

Issues Muxxy filed before this (review follow-ups, System health issues) and left in Draft are not picked up under
rule 3. They need moving once. The "Move follow-ups to pickup" task (VL-16367) lists them; the builder's steps 1 to 3
can run on each before it is moved.

## Build plan

Each part is its own pull request, merged in order. Each refactors first, so behavior changes only where the part
says.

1. **Completing and sizing.** Add steps 1 and 2 to the builder, moving Fix with AI's drafting and the sizer's call
   into it. Creators that were not completing or sizing now are.
2. **Splitting.** Add step 3, moving the split drafting from `splits`/`auto_split` behind the builder.
3. **The pick-up rule.** Rules 2 and 3: a "not chosen" pick-up status means nothing is ready and nothing is written
   ("no statuses" is unchanged); the
   exceptions in `ready.py` go; Include, picked and Run as written move the issue first; New goal, Change goal and
   the Self-healing system card refuse a project with no pick-up status; the "Any open issue" choice goes.
4. **People's issues.** The builder's steps 1 to 3 run on issues a goal takes in, replacing the sweep's holds and the
   automatic split pass.

## Tests

No test calls a model or a tracker.

- A "not chosen" pick-up status: the builder writes nothing and pays for nothing; a goal takes in nothing; New goal,
  Change goal and the Self-healing system card refuse the project; Needs you asks for one.
- "No statuses" (GitHub, Muxxy's own tracker): the builder writes the issue open, a goal takes it in, and nothing is
  refused. A goal's base fix on Muxxy's own tracker is still filed.
- `ready_status()` and `awaits_status` never use one empty string for both "no statuses" and "not chosen".
- A draft missing its checks or paths is completed before it is written; a complete one makes no call.
- A plan's task sized by `draft_sizes` is not sized again.
- A too-large draft is split into at most `max_parts` parts, each complete and sized; a part still too large is not
  written.
- Picked, Include and Run as written move an issue to the pick-up status before it is taken in; nothing is taken in
  from Draft.
- A retry pays for no step twice, and the sweep does not size again an issue whose text the builder sized.
- One function says what an issue lacks, for a tracker's issue, a plan's task and a split's part alike.

## Open questions

- Where Fix with AI's drafting lives: in the builder, or a shared module the builder and the Fix with AI route both
  call.
- Where a draft the builder could not make ready shows, when no goal holds it: on the sysadmin's list beside the failed
  moves, or on each creator's page.
