# Accessibility, and running Muxxy by voice

Status: asked for by the owner on 2026-12-06 (VL-15293). Not built.

## Requirements

1. Every page meets WCAG 2.2 level AA in both themes, the sysadmin pages included.
2. By voice, a person can open every page, hear what it shows and what needs them, and press every button that
   acts on a goal, a plan, a task or a Needs you item. Settings, Configuration and the sysadmin pages open by
   voice, and the person sets their fields by hand.
3. Each answer is heard once. A spoken command's answer is spoken by the browser. A pressed or typed command's
   answer goes to a live region, which a screen reader reads.
4. A command does exactly what one press of its button does. A button that asks first asks the same question aloud.
5. A phrase that matches a command runs at once, with no model call. Any other phrase goes to a small model, which
   picks from the commands the person can run on the open page.
6. Voice, the command palette and the keyboard shortcuts read one list of commands.
7. CI fails a page that breaks a WCAG A or AA rule `axe` checks, or has no command, summary or `h1`. A VoiceOver
   test runs the main flows.

## What voice covers

| By voice | Opened by voice, then by hand |
|---|---|
| Opening every page, goal, plan and task | Settings and Configuration fields |
| Hearing a page's summary, a list, and what needs you | Text fields: they take dictation with their microphones, as they do now |
| Every button on a goal, a plan, a task and each Needs you item | Sysadmin page actions: Logs filters, Health decisions, Users (build step 5) |
| "Fix a setting" from Needs you, which opens the setting | Changing the setting itself |
| Yes, no, a number, stop, repeat | Dragging and resizing |

## Commands

"This goal" and "this task" mean the one on the open page. A goal or task can also be named: "the build goal".

**Ask and listen**

| Say | Muxxy | Reads |
|---|---|---|
| "What needs me?" | Reads Needs you, one item at a time | `GET /v1/needs` |
| "Where am I?", "Read this page" | Says the page's summary | the page's own data |
| "Read the list", "Next", "Stop" | Reads a list's rows, five at a time | the page's own data |
| "How is the build goal doing?" | Says the goal's summary without leaving the page | `GET /v1/goals/{id}` |

**Go to a page**

| Say | Opens |
|---|---|
| "Overview", "Goals", "Tasks", "Repos", "Performance", "Settings", "Help" | `/`, `/goals`, `/tasks`, `/repos`, `/performance`, `/settings`, `/help` |
| "Open the build goal" | `/goals/{id}`, found through `GET /v1/search` |
| "Open the plan" | `/goals/{id}/plan` |
| "Open the task that waits", "Open the login task" | `/tasks/{id}` |
| "Go back" | the page before |
| Admins: "Configuration", "Repositories", "Issue trackers" | `/config`, `/config?kind=repos`, `/config?kind=trackers` |
| Admins: "User statistics", "Users", "Privacy and terms", "Deploys" | `/sysadmin`, `/sysadmin/users`, `/sysadmin/pages`, `/sysadmin/deploys` |
| Admins: "Muxxy Health", "Logs", "Audit", "Reviewer findings", "Google Cloud" | `/sysadmin/health`, `/sysadmin/logs`, `/sysadmin/audit`, `/sysadmin/reviewers`, `/sysadmin/cloud` |

**Act on a goal or its plan**

| Say | Does | Calls |
|---|---|---|
| "New goal" | Opens New goal | `/goals/new` |
| "Approve the plan" | Approves it | `POST /v1/goals/{id}/approve` |
| "Plan again" | Asks for a new plan | `POST /v1/goals/{id}/replan` |
| "Pause the goal", "Resume the goal" | Pauses or resumes it | `POST /v1/goals/{id}/pause`, `/resume` |
| "Raise the budget to 50 dollars", "Add 20 dollars" | Raises it to, or by, the amount said, and resumes the goal | `POST /v1/goals/{id}/resume-budget` with `to_usd` or `add_usd` |
| "Cancel the goal" | Says what canceling does, then asks | `GET /v1/goals/{id}/cancel-effects`, `POST /v1/goals/{id}/cancel` |

**Act on a task**

| Say | Does | Calls |
|---|---|---|
| "Merge it" | Asks, then merges the task's pull request | `POST /v1/tasks/{id}/merge` |
| "Retry the task" | Starts it again | `POST /v1/tasks/{id}/restart` |
| "Cancel the task" | Asks, then cancels it | `POST /v1/tasks/{id}/cancel` |
| "Tell the task to keep the old API" | Sends the words after "tell the task", as said, to the running task | `POST /v1/tasks/{id}/messages` |
| "Approve the workflow change" | Approves it | `POST /v1/tasks/{id}/workflow-change/approve` |

**Needs you**

Each item in Needs you is a command named by its button (`ASKS` in `planner/actions.py`), such as "Approve the plan",
"Fix the plan", "Merge", "Decide on the review", "Retry or fix", "Raise the budget" and "Fix a setting". It runs that
item's `NeedButton`. When two items share a button, Muxxy asks which: "The plan for 'Speed up the build', or for
'Fix login'?"

**Answers to Muxxy**

"Yes", "No", "One", "Two", "Three", "Stop", "Repeat".

**Commands that carry words or numbers.** A command can end in a slot: an amount ("to 50 dollars", "20 dollars")
or the words for a task. The console cuts the slot from the phrase itself. When the model picks the command, it
picks only the command, and never writes or changes a slot's words.

## How it works

1. The person presses the header's microphone, labeled "Talk to Muxxy", or presses ⌘. or Ctrl+.
2. The browser records until two seconds of quiet, or a second press.
3. Muxxy turns the recording into text with the person's speech key, as the field microphones do now
   (`POST /v1/me/speech`).
4. The console compares the text with the label and example phrases of each command the person can run. A match
   runs at once.
5. Any other text goes to `POST /v1/me/navigate`, with the open page and the commands the person can run. A small
   model picks one and fills its arguments. The planner checks the pick (below).
6. The console runs the command's handler, the same one its button runs. A button that asks first asks aloud, and
   "yes" or a press answers.
7. Muxxy says what happened through the browser's own voice, and shows it under the microphone. It sends nothing to
   the live region for a spoken command, so a screen reader does not read the answer a second time.

When Muxxy is unsure, it says the three closest commands, numbered, and the person says a number. When it hears
nothing it can run, it says what it heard and what they can say instead.

## Why

A blind person using a screen reader can read Muxxy today, but only control by control. With voice they ask what
needs them, say "approve the plan", and hear what happened. The same commands help anyone away from the keyboard or
on a phone.

Voice needs what a screen reader needs: every page and action named, a clear structure, and a spoken answer. So
the two are one piece of work.

## Today

Measured on production on 2026-12-06, on Overview, a goal's page, Tasks and Performance:

- **Names.** Every button, link and field has a name a screen reader can say.
- **Landmarks.** Each page has `main` and `nav`.
- **Charts** carry a label. Nothing needs dragging with a mouse.
- **Contrast.** Dark theme passes everywhere checked. In light theme, the primary blue on links and filled buttons
  is 4.32:1 against white, short of 4.5:1, on 19 elements of Performance alone.
- **Headings.** No page has an `h1`, and levels skip from `h2` to `h4`.
- **Titles.** Every tab says only "Muxxy", except a goal's page.
- **Moving between pages.** There is no skip link. Opening a page leaves focus where it was and announces nothing.
- **Changes.** Overview and Tasks have no live region, so a new need or a finished task is silent.
- **Speech.** Muxxy turns speech into text in a goal's fields and the task steer box, and never speaks.
- **Checks.** No test or CI step checks accessibility.

## Accessibility on every page

- **One `h1` per page**, naming the page or the goal or task it shows, with heading levels in order under it.
- **A title per page**: "Speed up the build · Goal · Muxxy", "Tasks · Muxxy".
- **A skip link** to the main content, first in the tab order.
- **On moving to another page** inside the console, focus moves to its `h1`, and the screen reader reads it. The
  summary waits until the person asks ("Where am I?"), so the two never speak at once. On a page's first load,
  focus stays at the top, so the skip link comes first.
- **One live region in the app shell** says each change in the planner's words: a new need, a task that ended, a
  goal that was met. It reads the change signal every page already follows (`useData`, `changed`).
- **Contrast of 4.5:1** for text in both themes. The light theme's primary blue changes in `theme.ts`, for every use
  at once.
- **Every chart has its numbers in words**: its label says what it shows and the latest value, and "Show as a table"
  opens the numbers as a table. A Health card's trend graph says its course in words.
- **Every state is said in words**, as state labels do today. A test keeps it that way.

## Voice in detail

**The microphone** sits in the header beside Needs you. It dims for a person with no speech key, and says which
keys turn it on, as the field microphones do (`GET /v1/me/speech`).

**One command list.** The palette (`console/src/components/CommandPalette.tsx`) holds a short fixed list today. It
becomes one registry that the palette, the shortcuts and voice read.

- Each feature declares its commands in a `commands.ts` beside its routes. `Feature` gains a `commands` field
  (`console/src/features/types.ts`), and `features/index.ts` registers them as it registers routes.
- A command has an id (`goals.new`), a label, example phrases, its arguments (a goal, a task, a repo), whether it
  changes anything, and what it runs.
- Voice finds a named goal or task through the search the palette runs now.

**Page summaries.** The server writes each page's summary of a sentence or two from recorded facts, with the rest
of the text it serves (`docs/specs/what-muxxy-says.md`), never through a model. The console reads it and writes no
summary of its own. A goal's page says its title, state, task counts and what waits. Tasks says how many run and how
many wait. A list page says its count.

**The check on a model's pick.** The planner calls the model through `ai.ask` with `Work.from_request`, so the
person's key pays, as for speech. Before the console sees the pick, the planner checks that the command is one the
person sent, and that each argument names a goal, task or repo that exists and the person can see. A pick that
fails comes back as unsure, with the three closest commands.

**The `navigate` job.** Picking a command is small and fast, and a person waits for it. It gets its own job in
`config/planner.json`, with a small fast model, a short answer limit and a fallback, as `size` and `write` have.
Muxxy records its spend under `navigate`. Code names no model.

**Its instructions.** The console sends its commands with each request, so the list always matches the console the
person has open, and no file has to keep up with it. The job's instructions say how to pick: prefer an exact
command, ask when two fit, and never invent a command or an argument. They are a locked skill,
`config/skills/console-navigation/SKILL.md` (`config/skills/locked.json`), and the planner stops at startup without
it.

## What this asks of the API

Voice adds one route, `POST /v1/me/navigate`. It also needs each action to be one API call with named arguments. An
action whose button runs several calls, or works out its arguments from the page, cannot run by voice. Cancel goal
is one today: it reads `cancel-effects`, then calls `cancel`. The registry test lists these, and each moves to one
route when its feature next changes. The same list describes the API in a person's words for anything else that
drives Muxxy, such as a chat client or another agent.

## Keeping it

- **Automated checks.** The console's page tests run `axe-core` (through `vitest-axe`) on each page, in both themes,
  and fail on any WCAG A or AA rule it checks, target size (2.5.8) among them. A lint rule
  (`eslint-plugin-jsx-a11y`) fails an icon button with no label, an image with no text, and a clickable element that
  is not a button or link.
- **What `axe` leaves out.** A Playwright test tabs through each page and fails when the focused element is hidden
  under the header, a menu or a dialog (focus not obscured, 2.4.11). Build step 1 adds a section to
  `docs/technical-design.md` listing the WCAG 2.2 AA criteria neither test covers, and a person checks each one
  before a build step ships.
- **The registry test** fails a page with no command, summary or `h1`, a command with no example phrase, and two
  commands with the same phrase.
- **Commands in CI.** On the Ubuntu runners every check uses today, a Playwright test sends each command's phrase
  into the command path, against the console with a fake planner. It checks the command chosen, the call made, the
  answer, and what the live region holds.
- **VoiceOver in CI.** One job runs on a GitHub macOS runner, since Guidepup (`@guidepup/playwright`) drives
  VoiceOver only on a Mac. It signs in, hears what needs the person, approves a plan, and opens and decides a stopped
  task. A runner has no microphone, so it types each command. Speech to text keeps its own tests.

## Privacy and cost

Muxxy never stores a recording, as now. The planner logs what was said, the page and the chosen command with the
person's id, for a week, so a sysadmin can look into a wrong pick. A phrase that matches a command costs nothing.
One that goes to the model costs one small call on the person's key. Spoken answers use the browser's speech, which
is free and stays on the device.

## Build order

1. **Accessibility on every page**: headings, titles, skip link, focus on opening a page, the shell's live region,
   the light-theme blue, chart tables, and the `axe` and lint checks.
2. **The command registry**: each feature's commands and page summaries, read by the palette and the shortcuts.
3. **The header microphone** with exact matching, spoken answers, and "yes" for a button that asks.
4. **The `navigate` job**, `POST /v1/me/navigate`, and its skill.
5. **Voice on the sysadmin pages.**

## Done when

- No page breaks a WCAG A or AA rule that `axe` checks, in either theme, and the focus test
  passes.
- The VoiceOver test signs in, hears what needs the person, approves a plan, and opens and decides a stopped task,
  with each command typed into the command path, since a runner has no microphone.
- Every command in the tables above runs by voice and answers in words.
- A phrase that names a command exactly runs with no model call.
- A pull request that adds a page without a command, summary or `h1` fails its checks.
