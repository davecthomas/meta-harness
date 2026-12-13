# Every page says what it shows

Part of `docs/specs/voice-everywhere.md`. Needs `docs/specs/voice-ask-do-open.md` built first.

## Why

A person moves around the console by voice: "show me the goals", "open the export goal's plan", "take me to
System health". Pages are the console's, not the API's, so each page and tab says what it shows where it is
declared, and the console handles the planner's `open` and `changed` frames. The console's side of running
commands for a conversation is no longer used once `do` calls routes, so it goes.

## What we want

- **Each navigation entry** (`nav` in `features/types.ts`) gains `says`, one sentence of what the page shows,
  and `phrases`, three to six things a person would say to go there, by the rules in `voice-everywhere.md`.
- **Each tab of a page** gains the same where the tabs are declared:
  - the goal page's tabs (`features/goals/tabs/index.ts`);
  - the Repos page's tabs (`features/repos/tabs.ts`);
  - every other page whose tabs have an address.
- **A goal's page and a task's page** are page entries that take a goal or a task: "open {goal}", "show {goal}'s
  plan", "show {task}".
- **The pages frame.** `features/speech/pages.ts` builds the list a conversation is sent:
  - each navigation entry, tab and goal or task page, as its id, label, `says`, phrases, what it takes, whether
    only an admin may open it, and its address with `:goal` or `:task` where the goal's or the task's id goes;
  - an admin's pages only for an admin, as the navigation shows them.

  The console sends it as the socket opens, as the first frame, in place of `commands`.
- **`open`.** The console opens the address the planner sends, as a navigation link does, and answers
  `opened`. An address that isn't one of the console's routes is not opened, and the answer says so.
- **`changed`.** The console tells its store that the goal or the task changed, as `changes.ts` does for an
  event about it. Every list and read that shows it reads again.
- **Switching views ends a conversation.** A conversation runs under the view it opened with. When a sysadmin
  switches between the sysadmin and user views while one is on, the console ends it and says: "You switched
  views, so the conversation ended. Start it again to go on."
- **What goes:**
  - the `commands` frame and `spoken`, `AT_ONCE`, `commandFrame`, `givenIn` and `missing` in
    `features/speech/spoken.ts`;
  - the handling of `run` and `ran` in `features/speech/conversation.ts`.

  The command palette and the keyboard shortcuts keep the command list as it is.
- **The test.** `features/speech/pages.test.ts` fails:
  - a navigation entry or a tab with no `says`;
  - one with fewer than three phrases or more than six;
  - a phrase two pages share;
  - a phrase that names an id, a path or a link.
- Help's Talk with Muxxy topic (`features/help/topics.ts`) says a person can ask for any page by name.

Paths: console/src/features/types.ts, console/src/features/speech, console/src/features/goals/tabs/index.ts,
console/src/features/goals/index.tsx, console/src/features/repos, console/src/features/tasks/index.tsx,
console/src/features/admin, console/src/features/config, console/src/features/settings,
console/src/features/overview, console/src/features/performance, console/src/features/help

## Tests

- The pages frame holds every navigation entry and tab with its phrases, and an admin's pages only for an admin.
- It is the first frame the console sends, and the console sends no `commands` frame.
- `open` with a goal's plan address opens the goal page on its Plan tab, and the console answers `opened`.
- An address that isn't a console route is not opened, and the answer says so.
- `changed` for a goal makes the goal's page and the goal list read again.
- Switching views during a conversation ends it with the sentence above.
- The pages test fails a tab with two phrases, and a phrase two pages share.
