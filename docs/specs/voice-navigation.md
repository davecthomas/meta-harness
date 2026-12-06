# Run the console by voice

Status: asked for by the owner on 2026-12-06 (VL-15293). Not built.

## Why

A person working with Muxxy away from the keyboard, or on a phone, has to find each page and button by hand. Muxxy
already turns speech into text in a goal's fields and the task steer box. This spec lets the same microphone run
the console: open a page, start a goal, approve a plan, answer what needs them.

## The flow

A microphone sits in the header, beside Needs you. The person presses it and says what they want:

- "New goal."
- "Open the tasks of the goal I'm looking at."
- "Show me what needs me."
- "Approve the plan."
- "Go to the health page."

They press it again, or stop talking for two seconds, and the console does it. A page opens at once. An action
that changes something, such as approving a plan, starts a goal or merges a pull request, opens with its button
highlighted and a line saying what it does: "Approve the plan for 'Speed up the build'? It runs 4 tasks." The
person presses the button or says "yes". Voice never does more than a press of the same button would, and never
skips the question a press would ask.

When Muxxy is unsure, it shows the three closest commands as buttons under the microphone, and the person
picks one. When it hears nothing it can run, it says what it heard and offers to open the command palette with
that text typed in.

The microphone is dimmed for a person with no key for a provider that takes speech, and pressing it says which
keys turn it on, as the field microphones do now (`GET /v1/me/speech`).

## One command list

The command palette (`console/src/components/CommandPalette.tsx`) holds a short fixed list: five pages, four admin
pages and New goal. Voice needs every page and every action, so the list moves out of the palette and grows
into one registry that the palette, the keyboard shortcuts and voice all read.

- **Each feature declares its commands** in a `commands.ts` beside its routes, and `Feature` gains a `commands`
  field (`console/src/features/types.ts`). `features/index.ts` registers them, as it registers routes now.
- **A command** has an id (`goals.new`), a label, a few example phrases, the arguments it takes (a goal, a task, a
  repo), whether it changes anything, and what it runs. A page command runs `navigate(to)`. An action runs the
  same handler as its button, so voice and a press share one path and one confirmation.
- **What needs the person** comes from Needs you. Each need is a command, labeled by its sentence (`said`), and
  runs its `NeedButton`. Voice decides nothing about needs: it reads the list the planner serves
  (`GET /v1/needs`), as every page does.
- **Voice finds arguments by name.** "The build goal" or "task forty-two" goes through the search the palette
  already runs over goals and tasks. "This goal" means the goal of the page that is open.
- A test fails a route with no command that opens it, a command with no example phrase, and two commands with the
  same phrase.

## How a phrase becomes a command

Most phrases are short and match a command's label or an example phrase exactly ("new goal", "tasks"). The
console matches those itself, with no model call, and runs them at once.

Any other phrase goes to the planner, `POST /v1/me/navigate`, with:

- what was said
- the page that is open, and the goal or task it shows
- the ids of the commands the person can run now (an admin's list is longer)

The planner asks a model to pick one command and fill its arguments, through `ai.ask` with the person's
`Work.from_request`, so the person's key pays, as it does for speech to text. The planner checks the answer before
the console sees it: the command must be one the person sent, and each argument must name a goal, task or repo that
exists and that the person can see. A pick that fails the check comes back as "unsure", with the three closest
commands.

## A model job for navigation

Picking a command is a small, fast choice, and a person waits for it. So it gets its own job in
`config/planner.json`, `navigate`, with a small fast model, a short answer limit and a fallback, as `size` and
`write` have now. Muxxy records its spend under the `navigate` job. Code names no model: the job's entry in
`config/planner.json` does, as for every job.

## A navigation skill that follows the interface

The model needs to know what each command does, in words, to pick well. That text is a skill,
`config/skills/console-navigation/`, read by the `navigate` job as its instructions:

- `SKILL.md` says how to pick: prefer an exact command, ask when two fit, never invent a command or an argument.
- `commands.json` lists every command: its id, label, phrases, arguments, and whether it changes anything.

A generator (`npm run commands`) writes `commands.json` from the console's registry; no one edits it by hand. CI runs the
generator and fails a pull request whose `commands.json` differs from what it writes, so the skill changes in the
same pull request as the interface. The skill is locked (`config/skills/locked.json`): it is control-plane prompt
text, so only a pull request changes it, and the planner stops at startup if it is missing.

The planner reads `commands.json` to check the model's pick. The console and the planner then agree on one list,
whichever deploy is newer, since the planner refuses a command the console did not send.

## What this asks of the API

Voice runs commands the console already has, so it adds only `POST /v1/me/navigate`. It makes explicit a rule the
console mostly keeps already: **each action is one API call with named arguments.** An action whose button
runs several calls, or works out its arguments from the page's state, cannot be run by voice. The registry test
lists those, and each one moves to a single route as its feature changes. That rule also serves anything else that
drives Muxxy from outside the console, such as a chat client or another agent, since the command list and its
arguments describe the API in the person's words.

## Privacy and cost

The console sends the recording to be written as text, and Muxxy never stores it, as now. The planner logs what
was said, the page and the chosen command with the person's id, kept a week, so a sysadmin can look into a wrong
pick. A phrase that matches
exactly costs nothing. One that goes to the model costs one small call on the person's key.

## Build order

1. Move the palette's list into the command registry, with each feature's commands and the registry test. The
   palette and the shortcuts read it. No voice yet.
2. The header microphone, with exact matching only.
3. The `navigate` job, `POST /v1/me/navigate`, the generated skill and its CI check.
4. Needs you as commands, and confirmation by voice ("yes").

## Done when

- Every page in the navigation, and every button that changes a goal, task, plan or setting, opens or runs by
  voice.
- A phrase that names a command exactly runs with no model call.
- A pull request that adds a page without a command, or changes the commands without regenerating the skill,
  fails its checks.
- An action by voice asks the same question its button asks.
