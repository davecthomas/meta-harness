# One issue builder: every issue Muxxy writes or takes in is ready to pick up

## Why

Muxxy's job is to get issues ready to pick up, so it can write the code. An issue that is not ready to pick up is
not worth writing. Today that is not how the code works:

- While the Jira project VL's Pick-up status was empty, every issue Muxxy filed on its own stayed in Draft, and the
  Self-healing system goal took System health's issues straight from Draft. The planner logged it at 7:29 AM on
  Dec 17: "The Jira project VL has no pick-up status, so issues Muxxy files there on its own stay where Jira first
  puts them." VL has had a pick-up status since that morning, when the seven issues left in Draft moved to it.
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

The planner already has every piece. The builder completes, sizes and splits every issue it writes
(`docs/technical-design.md`, "Filing an issue").

| Step | Existing code | Used today by |
|---|---|---|
| Complete an issue | `completing.complete`: one model call drafts the missing outcome, acceptance checks and `Paths:` line | The issue builder; a person pressing Fix with AI |
| Size an issue | `planner/sizing.py` `size_issue` (`Sized`: size, reasons, missing, split, doubts) | The issue builder; the sweep, for an issue it has no sizing of; Fix with AI |
| The rule for too large | `planner/split_rule.py` (`max_parts`, the split prompts) | Planner, sizer, Split draft |
| Split a too-large issue | `planner/splits.py` (draft, compose, order), `planner/split_issue.py`, `planner/auto_split.py` | The issue builder; a person's Split; the planner's own split of a held issue |
| File once, move to the pick-up status, assign | The issue builder, over `filings.once` and `filings.settle` | Every creator |
| The `Acceptance checks` section and the `Paths:` line | `issue_text.checks_section`, `check_items`, `paths_line` | Every creator |
| Text written to a tracker | `outbound.prepare` | Every writer |

### The same step written more than once

- **A plan's new task must hold its checks under `## Acceptance checks`** (`plans.CHECKS_HEADING` in `plans.problems`),
  while `issue_text.lacking` reads checks under any of `issue_text.CHECK_HEADINGS`.

## When the builder writes nothing

The issue builder is the only code that writes an issue to a tracker. It writes nothing, and says why, when the
project's pick-up state is "not chosen" (a Jira project with statuses and no pick-up status), checked before anything
is created or paid for. "No statuses" (GitHub, Muxxy's own tracker) writes the issue open, which is ready, so a goal's
base fix on Muxxy's own tracker is still filed.

A planner stopped between recording the issue and moving it leaves the issue unmoved and off the retry list. Plan
approval does not go back to one, since the plan has the issue recorded. The pick-up rule below must not leave such an
issue waiting.

## The same builder for issues people write

When a goal takes in an issue a person wrote, the builder's complete, size and split steps run on it too, in place:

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

- The three exceptions in `ready.py` (`picked`, `run_anyway`, `status_choice == include` as a bypass).
- The "Any open issue" choice.

## Issues already in Draft

Issues Muxxy filed before this (review follow-ups, System health issues) and left in Draft are not picked up under
rule 3. They need moving once. The "Move follow-ups to pickup" task (VL-16367) lists them; the builder's complete,
size and split steps can run on each before it is moved.

## Build plan

Each part is its own pull request, merged in order. Each refactors first, so behavior changes only where the part
says.

1. **The pick-up rule.** Rules 2 and 3: a "not chosen" pick-up status means nothing is ready and nothing is written
   ("no statuses" is unchanged); the
   exceptions in `ready.py` go; Include, picked and Run as written move the issue first; New goal, Change goal and
   the Self-healing system card refuse a project with no pick-up status; the "Any open issue" choice goes.
2. **People's issues.** The builder's complete, size and split steps run on issues a goal takes in, replacing the
   sweep's holds and the automatic split pass.

## Tests

No test calls a model or a tracker.

- A "not chosen" pick-up status: the builder writes nothing and pays for nothing; a goal takes in nothing; New goal,
  Change goal and the Self-healing system card refuse the project; Needs you asks for one.
- "No statuses" (GitHub, Muxxy's own tracker): the builder writes the issue open, a goal takes it in, and nothing is
  refused. A goal's base fix on Muxxy's own tracker is still filed.
- `ready_status()` and `awaits_status` never use one empty string for both "no statuses" and "not chosen".
- Picked, Include and Run as written move an issue to the pick-up status before it is taken in; nothing is taken in
  from Draft.
- One function says what an issue lacks, for a tracker's issue, a plan's task and a split's part alike.

## Open questions

- Where a draft the builder could not make ready shows, when no goal holds it: on the sysadmin's list beside the failed
  moves, or on each creator's page.
