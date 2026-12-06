# Accessibility, and running Muxxy by voice

Status: asked for by the owner on 2026-12-06 (VL-15293). Not built.

## Why

Muxxy should work for a person who cannot see the screen. A blind person who uses a screen reader can read a page
today, but only by moving through it control by control. This spec goes further: a person can run Muxxy by voice
alone. They ask what needs them, hear the answer, say "approve the plan", and hear what happened. The same
voice commands help anyone away from the keyboard or on a phone.

Accessibility and voice are one piece of work here. Voice needs every page and action to have a name, a clear
structure and a spoken answer, and so does a screen reader. Building the names, the structure and the spoken
answers once serves both.

The target is WCAG 2.2 level AA on every page, and voice control of every page an operator uses. The sysadmin
pages (Logs, Configuration, Health, Users) meet the same automated checks, and voice covers them later.

## Where Muxxy stands today

Measured on production on 2026-12-06, on Overview, a goal's page, Tasks and Performance:

- **Names.** Every button, link and field on those pages has a name a screen reader can say.
- **Landmarks.** Each page has `main` and `nav`.
- **Charts** carry a label. Nothing needs dragging with a mouse.
- **Contrast.** Dark theme passes everywhere checked. In light theme the primary blue, on links and filled
  buttons, is 4.32:1 against white, short of 4.5:1, on 19 elements of Performance alone.
- **Headings.** No page has an `h1`, and levels skip from `h2` to `h4`, so a screen reader's heading list
  shows no page title and a broken outline.
- **Titles.** Every tab says only "Muxxy" except a goal's page, so a person moving between tabs by ear cannot
  tell them apart.
- **Moving between pages.** There is no skip link. Opening a page leaves focus where it was and announces nothing.
- **Changes.** Overview and Tasks have no live region, so a need that arrives, or a task that finishes, is
  silent for a screen reader.
- **Speech out.** Muxxy turns speech into text in a goal's fields and the task steer box, and never speaks.
- **Checks.** No test or CI step checks accessibility, so each of these can come back.

## The flow for a blind person

A person signs in with their screen reader on. The first thing their reader meets is a skip link, then the
header's microphone, labeled "Talk to Muxxy". They press it, or press ⌘. or Ctrl+., and say "what needs me?".

Muxxy answers in words on the screen, in a live region their screen reader reads: "Two things. The plan for
'Speed up the build' waits for your approval. A task on 'Fix login' stopped and needs a decision." They say
"approve the plan". Muxxy answers: "Approve the plan for 'Speed up the build'? It runs 4 tasks and may spend up to
$40." They say "yes". Muxxy approves it and answers: "Approved. 4 tasks are starting."

Opening a page by voice or by keyboard says where they are: "Goal 'Speed up the build'. Running. 2 of 4 tasks
done. 1 waits for you." From there they can say "read the tasks", "open the task that waits", "what did the task
manager say?" or "go back".

A person with no screen reader turns on **Read replies aloud** in Settings, and the browser's own voice reads
Muxxy's answers. It costs nothing, and nothing leaves the browser.

## Accessibility for everyone

These hold on every page, the sysadmin pages included:

- **One `h1` per page**, naming the page or the goal or task it shows, with heading levels in order under it.
- **A title per page**: "Speed up the build · Goal · Muxxy", "Tasks · Muxxy".
- **A skip link** to the page's main content, first in the tab order.
- **On opening a page**, focus moves to its `h1`, and a polite live region says the page's summary (below).
- **Muxxy announces changes.** One live region in the app shell says what changed, in the planner's words: a
  new need, a task that ended, a goal that was met. It reads the same change signal every page already
  follows (`useData`, `changed`), so it says nothing a page does not show.
- **Contrast at 4.5:1** for text in both themes. The light theme's primary blue moves to a shade that passes, in
  `theme.ts`, for every use at once.
- **Every chart has its numbers in words**: its label says what it shows and the latest value, and a "Show as
  a table" control opens the same numbers as a table. The trend graph on a Health card says its course
  in words.
- **Every state is said in words.** State labels have an icon and words today. A test keeps it that way.

## Voice control

### The microphone

The header gets a microphone beside Needs you, labeled "Talk to Muxxy", with ⌘. or Ctrl+. as its shortcut. One
press listens. Speech ends the recording after two seconds of quiet, or a second press does. The microphone is
dimmed for a person with no key for a provider that takes speech, and says which keys turn it on, as the field
microphones do now (`GET /v1/me/speech`).

### One command list

The command palette (`console/src/components/CommandPalette.tsx`) holds a short fixed list: five pages, four admin
pages and New goal. That list becomes one registry that the palette, the keyboard shortcuts and voice all read.

- **Each feature declares its commands** in a `commands.ts` beside its routes, and `Feature` gains a `commands`
  field (`console/src/features/types.ts`). `features/index.ts` registers them, as it registers routes now.
- **A command** has an id (`goals.new`), a label, a few example phrases, its arguments (a goal, a task, a repo),
  whether it changes anything, and what it runs. A page command opens the page. An action runs the same handler
  as its button, so voice and a press share one path and one confirmation.
- **What needs the person** comes from Needs you. Each need is a command, labeled by its sentence (`said`),
  running its `NeedButton`. Voice reads the list the planner serves (`GET /v1/needs`), as every page does.
- **Voice finds arguments by name.** "The build goal" or "task forty-two" goes through the search the palette
  already runs. "This goal" means the goal on the open page.

### Reading a page

Each page declares a **summary**: a sentence or two from what it already shows, said on opening the page and
when the person says "where am I?" or "read this page". A goal's page says its title, state, task counts and what
waits. Tasks says how many run and how many wait. A list page says its count and offers "read the list", which
reads each row's name and state, five at a time ("next", "stop").

The summary is code, built from the page's data, and never a model's words. It is short, so a person hears it
whole.

### Answers

Every command answers in words: what it did, or what it asks. Answers go to the shell's live region, so a screen
reader reads them, and to the browser's speech when Read replies aloud is on. An action that changes something
(approve a plan, start a goal, merge, cancel) answers with the question its button asks, and waits for "yes" or
a press. Voice never does more than a press of the same button would.

When Muxxy is unsure, it says the three closest commands, numbered, and the person says the number. When it hears
nothing it can run, it says what it heard and what they can say instead.

### How a phrase becomes a command

Most phrases are short and match a command's label or an example phrase ("new goal", "tasks", "yes"). The console
matches those itself, with no model call, at once.

Any other phrase goes to the planner, `POST /v1/me/navigate`, with:

- what was said
- the page that is open, and the goal or task it shows
- the ids of the commands the person can run now (an admin's list is longer)

The planner asks a model to pick one command and fill its arguments, through `ai.ask` with the person's
`Work.from_request`, so the person's key pays, as it does for speech to text. The planner checks the answer before
the console sees it: the command must be one the person sent, and each argument must name a goal, task or repo
that exists and that the person can see. A pick that fails the check comes back as unsure, with the three closest
commands.

### A model job for navigation

Picking a command is a small, fast choice, and a person waits for it. It gets its own job in
`config/planner.json`, `navigate`, with a small fast model, a short answer limit and a fallback, as `size` and
`write` have now. Muxxy records its spend under the `navigate` job. Code names no model: the job's entry does.

### A navigation skill that follows the interface

The model needs to know what each command does, in words, to pick well. That text is a skill,
`config/skills/console-navigation/`, read by the `navigate` job as its instructions:

- `SKILL.md` says how to pick: prefer an exact command, ask when two fit, never invent a command or an argument.
- `commands.json` lists every command: its id, label, phrases, arguments, and whether it changes anything.

A generator (`npm run commands`) writes `commands.json` from the console's registry; no one edits it by hand. CI
runs the generator and fails a pull request whose `commands.json` differs from what it writes, so the skill changes
in the same pull request as the interface. The skill is locked (`config/skills/locked.json`), since it is
control-plane prompt text, and the planner stops at startup if it is missing. The planner checks each pick against
`commands.json`, and refuses a command the console did not send.

## What this asks of the API

Voice adds one route, `POST /v1/me/navigate`. It makes explicit a rule the console mostly keeps already: **each
action is one API call with named arguments.** An action whose button runs several calls, or works out its
arguments from the page's state, cannot run by voice. The registry test lists those, and each moves to a single
route as its feature changes. The same command list and arguments describe the API in a person's words, for
anything else that drives Muxxy from outside the console, such as a chat client or another agent.

## Keeping it

- **Automated checks.** The console's page tests run `axe-core` (through `vitest-axe`) on each page they draw, in
  both themes, and fail on any WCAG A or AA violation. A lint rule (`eslint-plugin-jsx-a11y`) fails an icon
  button with no label, an image with no text, and a clickable element that is not a button or link.
- **The registry test** fails a page with no command, no summary or no `h1`, a command with no example phrase,
  and two commands with the same phrase.
- **A person checks** each release's main flows with VoiceOver on a Mac and on an iPhone, eyes closed: sign in,
  hear what needs you, approve a plan, open a stopped task and decide it. This is the check that matters most,
  and no automated test replaces it.

## Privacy and cost

The console sends a recording to be written as text, and Muxxy never stores it, as now. The planner logs what was
said, the page and the chosen command with the person's id, kept a week, so a sysadmin can look into a wrong pick.
A phrase that matches a command exactly costs nothing. One that goes to the model costs one small call on the
person's key. Read replies aloud uses the browser's speech, which is free and stays on the device.

## Build order

1. **Accessibility for everyone**: headings, titles, skip link, focus on opening a page, the shell's live region,
   the light-theme blue, chart tables, and the `axe` and lint checks.
2. **The command registry**: each feature's commands and page summaries, read by the palette and the shortcuts.
3. **The header microphone** with exact matching, spoken answers, Read replies aloud, and "yes" to confirm.
4. **The `navigate` job**, `POST /v1/me/navigate`, and the generated skill with its CI check.
5. **Voice on the sysadmin pages.**

## Done when

- `axe` finds no WCAG A or AA violation on any page, in either theme.
- A person using VoiceOver with their eyes closed can sign in, hear what needs them, approve a plan, and open and
  decide a stopped task, by voice alone.
- Every operator page and every button that changes a goal, task, plan or setting opens or runs by voice, and
  answers in words.
- A phrase that names a command exactly runs with no model call.
- A pull request that adds a page without a command, summary or `h1`, or changes the commands without
  regenerating the skill, fails its checks.
