# One issue builder: every issue Muxxy writes or takes in is ready to pick up

## Why

Muxxy's job is to get issues ready to pick up, so it can write the code. An issue that is not ready to pick up is
not worth writing. Today that is not how the code works:

- A goal takes in an issue a person wrote as it is. The sweep holds one that is too large, or one with gaps when the
  goal sets `strict_issues`, and a later pass splits it. The issues Muxxy writes are completed, sized and split before
  they are written, and Muxxy picks up only issues in their pick-up status (`docs/technical-design.md`, "Filing an
  issue" and "Picking up").

## The rules

These are system-wide, with no exception for any goal kind, autonomy level, System health or the Self-healing system
goal:

1. **Ready to pick up** means all three: the issue is complete (it says what to change, the outcome a reviewer
   checks, its acceptance checks and its `Paths:` line), it is right-sized (one coding run can finish it and one review
   can check it, by `split_rule`), and it is in its project's pick-up status.
2. **Muxxy writes only issues that are ready to pick up.** If it cannot make one ready, it writes nothing and says why.
3. **Muxxy picks up only issues that are ready to pick up.** A Jira project with no pick-up status chosen means
   nothing in it is ready. It does not mean "any open issue".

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

## Issues already in Draft

Issues Muxxy filed before this (review follow-ups, System health issues) and left in Draft are not picked up under
rule 3. They need moving once. The "Move follow-ups to pickup" task (VL-16367) lists them; the builder's complete,
size and split steps can run on each before it is moved.

## Build plan

One pull request, **people's issues**: the builder's complete, size and split steps run on issues a goal takes in,
replacing the sweep's holds and the automatic split pass. It refactors first, so behavior changes only where it says.

## Tests

No test calls a model or a tracker.

- An issue a person wrote that lacks its checks or paths is filled in and written back before a goal takes it in, at
  every autonomy level.
- An issue a person wrote that is too large is split into parts the builder writes, and the goal takes in the parts.
- One function says what an issue lacks, for a tracker's issue, a plan's task and a split's part alike.

## Open questions

- Where a draft the builder could not make ready shows, when no goal holds it: on the sysadmin's list beside the failed
  moves, or on each creator's page.
