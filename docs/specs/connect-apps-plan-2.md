# Read, change and approve a plan from an app: implementation plan (part 2)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or
> superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** From a connected app, a person reads a goal's plan, changes it, plans it again and approves it.

**Architecture:** The planner's edit, replan and approve routes take an optional `version` and refuse when a newer plan
exists. Four new tools at `/mcp` call those routes as the person and always send it. Part 1's sign-in does not change.

**Tech stack:** Python 3.12, FastAPI, `mcp==2.4.1`, Postgres, React with Mantine.

**Spec:** [connect-apps.md](connect-apps.md). Read it whole first. This plan covers its Part 2. It ships in one pull
request with part 1, which is already on this branch.

## Global constraints

- `AGENTS.md` holds for every task: the guard tests, `errors.py` kinds, no `HTTPException`, type hints on everything, US
  English, docstrings that say what and why, no exception list grows.
- Every string a person reads goes through the `speak-simply` and `no-ai-slop2` skills in `config/skills/`.
- No new migration is expected. If one is needed, it only adds and takes the next free number.
- Commit messages name no AI tool and have no co-author trailer. Prefix them `feat/connect-apps:`.
- A tool answers within 40 seconds. Tool descriptions hold no text from a plan, an issue or a goal.
- A caller that sends no `version` and no flag gets exactly what it gets today: the console, YOLO, the Task Manager, voice.
- Do not push, open a pull request, merge or deploy.

## Review focus

1. **A plan saved while an approval is claimed.** `plans.save` locks the goal's row. An `UPDATE ... WHERE` with a subquery on
   `planner.plan` that waited for that lock still reads the plans as they were before it waited. So the claim locks the
   goal's row first and reads the newest version in a second statement (Task 1).
2. **A plan saved after the claim.** `planning.approve` reads the newest plan again. Held to a version, it stops there
   before it writes any issue (Task 1).
3. **A goal id is part of an address.** The tools send it in a path, so only text shaped as a goal's id is sent. `../` or a
   slash never reaches the planner (Task 2).
4. **A Muxxy dev reads and changes their team's goals.** Each tool checks the goal's owner before anything else, and says the
   same for a goal that is someone else's as for one that does not exist (Task 2).
5. **An approval that got no answer.** It may be running. The tool reads the plan and says how far it got. It never says
   that nothing happened, unless the planner said so (Task 4).

---

### Task 1: The planner holds a change to the version it was made on

**Files:**
- Modify: `src/meta_harness/planner/plan_api.py`, `plans.py` (`save`, `claim_approval`, `resumable_approvals`), `planning.py`
  (`edit`, `approve`)
- Test: `tests/planner/test_plan_version.py`

**Produces:**
- `PlanIn.version`, `ApproveIn.version`, `ReplanIn.version`: `int | None = None`.
- `ReplanIn.from_app: bool = False`. When true, the note never answers a question, and the goal is refused unless it is
  still waiting for its plan's approval (`plan_pass.planning`) with no approval running.
- One error of the `NotNow` kind for a version that is no longer the newest, with a code of its own, which names both
  versions. It is not `ApprovalRunning`: YOLO waits on that class.

**Rules:**
- **Edit:** checked in `plans.save`, after its lock on the goal's row, so two edits of one version never both save.
- **Approve:** the claim locks the goal's row, reads the newest version, then claims. A claim refused for its version
  leaves no claim and says so, apart from one refused because another approval runs. The version then goes through
  `carry_out` to `planning.approve`, which refuses before it writes to the tracker. That stop ends the claim and keeps
  its reason, as any other does.
- **Resumed after a restart:** the approval is held to the version its claim names.
- **Replan:** checked in `before_start`, before the note is saved.

- [ ] **Step 1: Write the failing tests:**
  - each of the three with an old version is refused and changes nothing: no version, no claim, no note, no task
  - each with the newest version works, and each with none works while a newer version exists
  - two edits of one version at the same time: one saves
  - a version saved between the claim and `planning.approve`: refused, no issue made, the claim let go, the reason kept
  - a version saved while the claim waits for the row's lock: refused (two real connections, no sleep)
  - `from_app` with a note `About Loosens a guard: ...: Fine as planned` leaves the question open, on the new version too,
    and approval is still refused. The same note without the flag answers it, as today
  - `from_app` on a goal at work, on one that only planned, and while an approval runs: refused, and nothing is planned
- [ ] **Step 2:** Run them. Expected: fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run them with `tests/planner/test_plan*.py tests/planner/test_planning.py`. Expected: pass.
- [ ] **Step 5: Commit.**

### Task 2: `get_plan`

**Files:**
- Create: `src/meta_harness/edge/connect_plans.py`
- Modify: `src/meta_harness/edge/connect_goals.py` (move what both files of tools share, such as `run`, `Said` and `page`, to
  one place, and change none of what it does), `src/meta_harness/edge/app.py` (register only)
- Test: `tests/edge/test_connect_plans.py`

**The answer**, as text and as data: the goal's title, status, budget, autonomy and link; the plan's version; its summary; the
tasks in order, each with its id, title, repo, size, what it may spend, what it waits for and its text cut to 300
characters; the decision and reason for each existing issue; open questions; why it cannot be approved (`invalid_said`); open
review findings; the most the plan may spend (`glance`); the limit of one more planning run (`planning_usd`); and what the
plan asks now (`decision`). `task` names one task and gives all its text.

With no plan yet it says what the goal is doing or waiting for. While an approval runs it says how many tasks exist of how
many. When the last approval stopped it says why. A question about loosening a guard says to answer it in Muxxy, with
the link.

- [ ] **Step 1: Write the failing tests:** each case above; another person's goal and a missing one answer the same, for a
  user and for a Muxxy dev; ids such as `../me/settings`, `g-1/approve` and `g-1?x=1` send the planner nothing; plan text
  that reads as an instruction arrives as data; a task that does not exist is refused.
- [ ] **Step 2:** Run them. Expected: fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run them with `tests/edge`. Expected: pass.
- [ ] **Step 5: Commit.**

### Task 3: `edit_plan` and `plan_again`

**Files:**
- Modify: `src/meta_harness/edge/connect_plans.py`
- Test: `tests/edge/test_connect_plans.py`

**`edit_plan(goal, version, change, add, remove, issues)`** reads the plan, refuses when its version is not the one named,
applies the changes and saves the whole plan with that version.
- `change`: tasks by id, with only the fields that change. `add`: new tasks, each with an optional id so another task can wait
  for it. `remove`: ids. `issues`: the decision for an existing issue, with its reason and what it waits for.
- A task or an issue it does not mention is sent back exactly as it was read, every field `DraftIn` and `ItemIn` hold.
- An unknown id or ref, an id both changed and removed, a second task with an id in use, and a call with no change are
  refused before anything is saved. For a removed task that others wait for, do what the Plan tab does.
- The answer gives the new version, what changed, and why it cannot be approved when it cannot.

**`plan_again(goal, version, note)`** sends `from_app`. Its description says that it costs money, up to the limit `get_plan`
gives, and to tell the person that before calling it. The answer says that planning started and to call `get_plan` later.
Check that a goal which has spent its budget starts no planning run from here, and test it. If nothing stops it today, say
so in your report and do not invent a limit.

- [ ] **Step 1: Write the failing tests:** each rule above, and an old version refused with the newest one named, so the app
  reads the plan again.
- [ ] **Step 2:** Run them. Expected: fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run them with `tests/edge`. Expected: pass.
- [ ] **Step 5: Commit.**

### Task 4: `approve_plan`

**Files:**
- Modify: `src/meta_harness/edge/connect_plans.py`
- Test: `tests/edge/test_connect_plans.py`

**`approve_plan(goal, version)`**, with `destructive_hint=True`. Its description says to call it only after the person has seen
this version and clearly said to approve it.

The spec accepts that an app may approve by itself because the budget caps the goal and a person merges each pull request.
So the tool refuses, with a link to approve in Muxxy, where either is not so: a goal with no budget, a deployment whose
`budget_policy` is not `block`, and a goal that merges by itself (`auto_merge`, or autonomy `full` or `yolo`).

It waits 30 seconds for the approval, then reads the plan and says how far it got. It does the same when an approval is already
running and when the planner gave no answer. A finished one says what starts now, the budget and the autonomy.

- [ ] **Step 1: Write the failing tests:** approved; the four refusals above; an old version; an approval slower than the wait
  answers with its progress, is sent once and still finishes; one already running; no answer from the planner; an open
  guard question passes on the planner's words with the link.
- [ ] **Step 2:** Run them. Expected: fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run them with `tests/edge`. Expected: pass.
- [ ] **Step 5: Commit.**

### Task 5: Say what an app can do now

**Files:**
- Modify: `console/src/features/connect/ConnectPage.tsx`, `ConnectedApps.tsx` and their tests, `INSTRUCTIONS` in
  `src/meta_harness/edge/connect_mcp.py`, the module docstrings that list the tools, `docs/technical-design.md`
  ("Connected apps")

The Allow page says that the app can also read, change and approve the person's plans, and that approving starts work that
spends the goal's budget. No one has connected an app yet, so nobody has allowed less.

`list_goals` reads the newest 100 goals and then leaves out the finished ones. If `GET /v1/goals` already takes a filter for
open goals, use it. If not, leave it.

- [ ] **Step 1:** Change the tests, run them, see them fail, implement, see them pass, commit.

### Task 6: The whole thing

- [ ] **Step 1:** In `tests/edge/test_connect_planner.py`, which runs the real edge over the real planner, add: an app reads a
  plan, edits one task, is refused with the old version, and approves the new one, whose tasks become issues. Save the
  plan with the planner's own code, so no planning run is needed.
- [ ] **Step 2:** `uv run ruff check .`, `uv run ruff format --check src tests`, CI's type ratchet, the whole Python suite and
  the whole console suite (`npm run lint`, `npm run build`, `npm test`).
- [ ] **Step 3:** Read the whole diff against the spec's Part 2 checks and list any not covered.
- [ ] **Step 4: Commit** what that found.
