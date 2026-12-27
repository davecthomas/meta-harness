# Every page says what it shows

Part of `docs/specs/voice-everywhere.md`. Needs `docs/specs/voice-find.md` built first. That build sends `open` and
`changed`. This one is the console's side of both.

## Why

A person moves around the console by voice: "show me the goals", "open the export goal's plan", "take me to
System health". Pages are the console's, not the API's, so each page and tab says what it shows where it is
declared, and the console handles the planner's `open` and `changed` frames.

## What we want

- **Each navigation entry** (`nav` in `features/types.ts`) fills `says` and gains `phrases`. `says` is already
  an optional field on `nav`. Do not add a second one. Require it: one sentence of what the page shows. `phrases`
  is three to six things a person would say to go there, by the rules in `voice-everywhere.md`.
- **Each tab of a page** gains `says` and `phrases` where the tabs are declared. The address is the page's real
  address, with `?tab=` set to the tab's id. Do not invent a path segment for the tab.
  - the goal page's tabs (`features/goals/tabs/index.ts`, the `GoalTab` type in `tabs/types.ts`): `overview`,
    `plan`, `work`, `spend`, `settings`. A goal's plan is `/goals/:goal?tab=plan`. Its Work tab is
    `/goals/:goal?tab=work`.
  - the Repos page's tabs (`features/repos/tabs.ts`): `health` at `/repos`, `activity` at `/repos?tab=activity`,
    `settings` at `/repos?tab=settings`.
  - the task page's tabs, declared inline in `features/tasks/TaskPage.tsx`: `timeline`, `terminal`, `attempts`,
    `changes`, `checks`, `reviews`, `spend`. A task's Changes tab is `/tasks/:task?tab=changes`.
- **A goal's page and a task's page** are page entries that take a goal or a task: "open {goal}", "show {goal}'s
  plan", "show {task}".
- **The pages frame.** `features/speech/pages.ts` builds the list a conversation is sent:
  - each navigation entry, tab and goal or task page, as its id, label, `says`, phrases, what it takes, whether
    only an admin may open it, and its address. `:goal` or `:task` is where the id goes. A tab keeps its `?tab=`.
  - an admin's pages only for an admin, as the navigation shows them.

  The console sends it as the socket opens, right after `commands`, which stays until `voice-run-retired.md`.
- **`open`.** The console opens the address the planner sends, as a navigation link does, and answers
  `opened`. An address that isn't one of the console's routes is not opened, and the answer says so.
- **`changed`.** The console calls `changed` in `data.ts` with the goal or the task the frame names, the same
  call `changes.ts` makes after `changeOf`. Every list and read that shows that goal or task reads again.
- **Switching views ends a conversation.** A conversation runs under the view it opened with. When a sysadmin
  switches between the sysadmin and user views while one is on, the console ends it and says: "You switched
  views, so the conversation ended. Start it again to go on."
- **Running commands stays for now.** The `commands` frame and the handling of `run` and `ran` stay until
  `voice-run-retired.md` removes them.
- **The test.** `features/speech/pages.test.ts` fails:
  - a navigation entry or a tab with no `says`;
  - one with fewer than three phrases or more than six;
  - a phrase two pages share;
  - a phrase that names an id, a path or a link.
- Help's Talk with Muxxy topic (`features/help/topics.ts`) says a person can ask for any page by name.

Paths: console/src/features/types.ts, console/src/features/speech, console/src/data.ts,
console/src/features/goals/tabs, console/src/features/goals/index.tsx, console/src/features/repos,
console/src/features/tasks/TaskPage.tsx, console/src/features/tasks/index.tsx,
console/src/features/admin, console/src/features/config, console/src/features/settings,
console/src/features/overview, console/src/features/performance, console/src/features/help

## Tests

- The pages frame holds every navigation entry and tab with its phrases, and an admin's pages only for an admin.
- The console sends it right after the `commands` frame, as the socket opens.
- `open` with `/goals/{id}?tab=plan` opens the goal page on its Plan tab, and the console answers `opened`.
  `/goals/{id}?tab=work` opens the Work tab.
- An address that isn't a console route is not opened, and the answer says so.
- `changed` for a goal makes the goal's page and the goal list read again.
- Switching views during a conversation ends it with the sentence above.
- The pages test fails a tab with two phrases, and a phrase two pages share.
