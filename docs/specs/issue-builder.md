# One issue builder: every issue Muxxy writes or takes in is ready to pick up

## Why

Muxxy's job is to get issues ready to pick up, so it can write the code. An issue that is not ready to pick up is
not worth writing. Today that is not how the code works:

- Six code paths create issues. Each one decides on its own whether to complete the issue, size it, split it and
  move it to its project's pick-up status. Most skip some of those steps.
- Two helpers move a new issue to the pick-up status, with different rules. `planner/ready.make_ready` (plan
  approval, splits) says an empty Pick-up status "is no problem here". `planner/filings.settle` (System health,
  review follow-ups, security alerts) treats it as a setup problem.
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
3. **Muxxy picks up only issues that are ready to pick up.** A project with no pick-up status set means nothing in it
   is ready. It does not mean "any open issue".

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
| File once | `planner/filings.py` `once` (the filing key, so a retry never files twice) | Follow-ups, security alerts, System health, goal issues |
| Move to pick-up status and assign | `filings.settle` (with `install`/`recheck` for a move the workflow refused); `ready.make_ready`; the tracker's `make_ready` | Split in two |
| Text written to a tracker | `outbound.prepare` | Every writer |

## Who creates issues today

| Creator | Complete it? | Size it? | Split if too big? | Move to pick-up status? |
|---|---|---|---|---|
| Plan approval (`planner/planning.py`) | yes, the planning run | yes, `draft_sizes` | yes, resize rounds | `ready.make_ready`; an empty status is "no problem" |
| Splits (`planner/split_issue.py`, `auto_split.py`) | yes, `splits.lacking` | no | no | `ready.make_ready` |
| System health (`health/filing.py`) | the check drafts it (`health/assess.py`) | no | no | `filings.settle` |
| Review follow-ups (`planner/follow_ups.py`) | no | no | no | `filings.settle` |
| Security alerts (`planner/security_alerts.py`) | no | no | no | `filings.settle` |
| A goal's own issues (`planner/goal_issue.py`: base fix, check limits) | no | no | no | never |

## What we want: one issue builder

A new component, the issue builder (for example `planner/issue_builder.py`), is the only code that writes an issue to
a tracker. Every creator above hands it a draft (title, body, repo, labels, where it goes, who it is for, why it is
written) and gets back either the ready issue, or the parts it was split into, or why it could not make one ready.
It runs the same steps for every draft:

1. **Complete.** It checks what the draft lacks (`sizing.known_missing` and `splits.lacking`, one function), and
   drafts what is missing with Fix with AI's drafting, moved into the builder (or a shared module both use). A draft
   that comes complete (a plan's task, a split's part, System health's checked bug) skips the call.
2. **Size.** It sizes the draft with `sizing.size_issue`. A plan's task that `draft_sizes` already sized carries its
   size, and is not sized again. A draft that is too large goes to step 3.
3. **Split if too large.** It splits with `splits.py`, at most `split_rule.max_parts` parts, and sends each part
   back through steps 1 and 2. A part is not split again: one that is still too large is not written, and the builder
   says why.
4. **Write and make ready.** It files the issue once (`filings.once`), creates it, moves it to the project's pick-up
   status and assigns it. A move the workflow refuses goes on the one retry list (`filings.install`/`recheck`) for
   every creator, not only three.

It writes nothing, and says why, when:

- the project has no pick-up status (checked before anything is created or paid for);
- a step's model call failed after its retries (the creator tries again on its next pass, as filings do now);
- a draft is still incomplete or too large after completing and splitting.

Where Jira cannot create an issue in a status, the builder creates it and moves it at once. The tracker interface's
create says this as its contract: what it returns is in the pick-up status, or it raised. GitHub issues and Muxxy's
own tracker have no statuses, so open is the pick-up state there.

Costs: every model call goes through `ai.ask` with the creator's `Work`, as now. Completing and sizing are the calls
the sweep already makes for people's issues, so this moves them earlier, not adds them. The builder keeps what it
paid for on the draft (as `filings` keeps its key), so a retry pays for nothing twice.

## The same builder for issues people write

When a goal takes in an issue a person wrote, the builder's steps 1 to 3 run on it too, in place:

- Complete: it fills in what the issue lacks and writes it into the issue (as Fix with AI does when a person accepts
  it), at every autonomy level, with no button to press. That is what VL-16279 asks for.
- Size: as the sweep's sizing does now.
- Split: as `auto_split` does now, into parts the builder writes.

Then rule 3 applies: Muxxy takes it in only once it is in the pick-up status.

This replaces today's separate paths for people's issues: the sweep's hold for size or for what is missing, the Fix
with AI button as the only way to fill gaps, and the automatic split as a later pass.

## Picking up: one rule, no exceptions

- **One test**, `ready.waits`, for every goal. A project with no pick-up status makes every issue wait for one (the
  tracker's `awaits_status` says so), and Needs you asks a sysadmin to choose one, through the entry `filings` already
  has for a project with no pick-up status.
- **No exceptions.** Picked by hand, Run as written and Include stop letting an issue through. Each one moves the issue
  to the pick-up status first (the tracker's `make_ready`), then Muxxy takes it in. The person's choice still counts,
  and the issue is ready before Muxxy works on it. The Include button on the waiting-issues list stays; only what it
  does changes.
- Issues Muxxy already works on (`task_id`, `planned_at`) stay as they are: Muxxy moves their status itself as it
  works. Parts Muxxy split are written ready by the builder.

## Starting a goal

New goal, Change goal (tracker or project) and the Self-healing system card refuse a Jira project with no pick-up
status, with a link to the setting, through one check that reads the tracker's `ready_status()`. A goal already open
on such a project takes in nothing until one is set, and Needs you says why.

The setting's "Any open issue" choice goes away for a project a goal can use.

## What is removed

- `ready.make_ready`, and each creator's own call to move or assign.
- The "no problem" case for an empty pick-up status.
- System health's own warning branch for an empty pick-up status (`health/filing._settle`).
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

1. **Consolidate writing (no behavior change).** Add the issue builder with step 4 only. Move every creator onto it:
   plan approval, splits, System health, follow-ups, security alerts, goal issues. Delete `ready.make_ready` and the
   creators' own move and assign calls. The retry list covers every creator.
2. **Completing and sizing.** Add steps 1 and 2 to the builder, moving Fix with AI's drafting and the sizer's call
   into it. Creators that were not completing or sizing now are.
3. **Splitting.** Add step 3, moving the split drafting from `splits`/`auto_split` behind the builder.
4. **The pick-up rule.** Rule 2 and 3: an empty pick-up status means nothing is ready and nothing is written; the
   exceptions in `ready.py` go; Include, picked and Run as written move the issue first; New goal, Change goal and
   the Self-healing system card refuse a project with no pick-up status; the "Any open issue" choice goes.
5. **People's issues.** The builder's steps 1 to 3 run on issues a goal takes in, replacing the sweep's holds and the
   automatic split pass.

## Tests

No test calls a model or a tracker.

- Every creator writes through the builder; a test fails a module that calls a tracker's create outside it.
- An empty pick-up status: the builder writes nothing and pays for nothing; a goal takes in nothing; New goal,
  Change goal and the Self-healing system card refuse the project; Needs you asks for one.
- A draft missing its checks or paths is completed before it is written; a complete one makes no call.
- A plan's task sized by `draft_sizes` is not sized again.
- A too-large draft is split into at most `max_parts` parts, each complete and sized; a part still too large is not
  written.
- A move the workflow refuses goes on the retry list, for any creator.
- Picked, Include and Run as written move an issue to the pick-up status before it is taken in; nothing is taken in
  from Draft.
- A retry pays for no step twice.

## Open questions

- Where Fix with AI's drafting lives: in the builder, or a shared module the builder and the Fix with AI route both
  call.
- Whether a person's issue the builder rewrites (step 1 in place) needs their approval at Chill and Standard, or
  whether filling gaps is always Muxxy's to do.
- How the builder reports "could not make it ready" to each creator's page: one Needs you entry for all, or each
  creator's own.
