# Accessibility on every page

Status: asked for by the owner on 2026-12-06 (VL-15293). Not built. Muxxy builds this before the voice spec
(`docs/specs/voice.md`), which needs it.

## Requirements

1. Every page meets WCAG 2.2 level AA in both themes, the sysadmin pages included.
2. A screen reader user can move between pages, find each page's main content, and hear what changed.
3. CI fails a page that breaks a WCAG A or AA rule `axe` checks, or has no `h1`.

## Why

A blind person using a screen reader can read Muxxy today, but only control by control. Pages have no `h1`, no skip
link and no title of their own, and a new need or a finished task is silent. The voice spec builds on the
structure this one adds.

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
- **Checks.** No test or CI step checks accessibility.

## What changes

- **One `h1` per page**, naming the page or the goal or task it shows, with heading levels in order under it.
- **A title per page**: "Speed up the build · Goal · Muxxy", "Tasks · Muxxy".
- **A skip link** to the main content, first in the tab order.
- **On moving to another page** inside the console, focus moves to its `h1`, and the screen reader reads it. On a
  page's first load, focus stays at the top, so the skip link comes first.
- **One live region in the app shell** says each change in the planner's words: a new need, a task that ended, a
  goal that was met. It reads the change signal every page already follows (`useData`, `changed`).
- **Contrast of 4.5:1** for text in both themes. The light theme's primary blue changes in `theme.ts`, for every use
  at once.
- **Every chart has its numbers in words**: its label says what it shows and the latest value, and "Show as a table"
  opens the numbers as a table. A Health card's trend graph says its course in words.
- **Every state is said in words**, as state labels do today. A test keeps it that way.

## Keeping it

- **Automated checks.** The console's page tests run `axe-core` (through `vitest-axe`) on each page, in both themes,
  and fail on any WCAG A or AA rule it checks, target size (2.5.8) among them. A lint rule
  (`eslint-plugin-jsx-a11y`) fails an icon button with no label, an image with no text, and a clickable element that
  is not a button or link.
- **Every page has an `h1`.** A test renders each route and fails a page with none, or with two.
- **What `axe` leaves out.** A Playwright test tabs through each page and fails when the focused element is hidden
  under the header, a menu or a dialog (focus not obscured, 2.4.11). A section of `docs/technical-design.md` lists
  the WCAG 2.2 AA criteria neither test covers, and a person checks each one before this ships.

## Done when

- No page breaks a WCAG A or AA rule that `axe` checks, in either theme, and the focus test passes.
- Every page has one `h1` and its own title, and the skip link is first in the tab order.
- A new need, a task that ended and a goal that was met are each read by a screen reader without leaving the page.
- A pull request that adds a page without an `h1` fails its checks.
