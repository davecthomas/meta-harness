# Read-only access: a role can see a thing without changing it

## Why

Muxxy has three roles: admin (the sysadmin), Muxxy dev and user (`planner/users.py`). Access has two levels: a
person sees and changes a thing, or never sees it. One check, `owners.may_see`, means "may read or act". So a
Muxxy dev cannot see the goals Muxxy runs on itself (the Self-healing system goal and System health's goals,
`audience` sysadmin), though those goals change Muxxy's code and a Muxxy dev steers agents that change it. Later,
other roles should see the system's settings without changing them. Both need a third level: read.

## The flow

1. A sysadmin marks someone a Muxxy dev on the Users page, as now.
2. The Muxxy dev opens Goals and sees the system goals, marked as the system's.
3. On a system goal they see what a sysadmin sees: the plan, tasks, runs, spend and history. No button, pencil,
   menu or field that changes anything is drawn. One line on the page says only a sysadmin can change it.
4. A change they try another way (the API, Talk with Muxxy, a tab left open) gets a 403 that says who can make
   it.

Nothing changes for an admin or a user.

## Rules

1. **One table decides access.** A new module holds each role's level for each area: none, read or change. The
   areas are the ones that exist: a person's own goals, system goals, configuration (`/v1/config`, the kill
   switch) and the admin pages (`/v1/admin`). It starts as today, plus Muxxy dev: read on system goals. A new
   role, or read on configuration for a role, is one line.
2. **Read and change are two questions.** `may_see` becomes `may_read` and `may_change`, both answered from the
   table. Reads keep their one SQL rule (`owners.goal_clause`, `event_clause`, `row_rules.py`), so a Muxxy dev
   reads a system goal's tasks, events and costs through every existing reader. The edge's `ADMIN_WRITES` and its
   `/v1/admin` rule become the table's areas, with the method deciding read or change.
3. **Each request names the role.** The edge sends the signed-in person's role (`X-MH-Role`: admin,
   muxxy_dev or user), and `Work` holds it, where it now holds only whether the person is an admin.
4. **Every change asks `may_change`, in one place.** The stores' load of a goal or task for a change raises
   `inbound.NotAllowed` for a reader, with the remedy: who can make the change. A test sends every write route
   under a goal or task as a reader of a system goal and expects 403, so a new route that skips the check fails.
5. **The answer says what the asker may do.** Each goal and task row has its access for the asker, and
   `/v1/me` has the role and each area's level. The console reads these and never works access out from a
   role.
6. **The shared controls apply it, element by element.** Every change in the console already runs through
   `useAction`, from `ActionButton`, `ConfirmButton`, `ActionMenu`, `InlineField` or `CommandButton`, and the
   goal page's pencils and `NeedButton` sit on them. Each control knows the goal or task its send changes, from
   the send's `about`, or its area. On a thing the viewer can only read, the control is not drawn and a field
   shows its value. No page checks a role. The goal page's `open`, which hides pencils on an ended goal, reads
   the goal's access too.
7. **What a reader cannot do is never asked of them.** Needs you (`planner/needs.py`) lists only what the viewer
   may change, so a system goal's needs reach a sysadmin and never a Muxxy dev.

## Checks

- Access: the table answers each role, area and level. A Muxxy dev reads a system goal, its tasks, events and
  costs; a user still gets 404 for it.
- Writes: the route test above, and a Muxxy dev's change to a system goal answers 403 with its remedy.
- Edge: a user still gets 403 on configuration writes and every `/v1/admin` path, and an admin still passes.
- Console: on a goal the viewer can only read, no send control renders and the line shows. On their own goal,
  every control shows as now. A Muxxy dev's Needs you holds none of a system goal's needs.
- `docs/technical-design.md`, "Users", says the three levels and the table.

Paths: src/meta_harness/owners.py, src/meta_harness/row_rules.py, src/meta_harness/work.py,
src/meta_harness/inbound.py, src/meta_harness/edge, src/meta_harness/planner, src/meta_harness/tasks, tests,
console/src/action.ts, console/src/components, console/src/api.ts, console/src/features/goals,
console/src/features/overview, docs/technical-design.md
