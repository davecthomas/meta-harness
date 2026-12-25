# Settings that moved to Advanced leave Task policy and Planning

## Why

Sixteen settings live on the Advanced tab, and Muxxy reads them only there. The stored Task policy and Planning
documents still hold a copy of each. A sysadmin who edits a copy in the JSON sees the save succeed, and nothing
changes. The copies also keep checks and a startup step alive that serve no one.

## What we want

- **The stored documents drop the copies.** The keys are the ones `MOVED` names in
  `src/meta_harness/config/advanced.py`. As the planner starts, it saves one new version of Task policy and one of
  Planning without them, with the origin `shipped` and the note "removed the settings that moved to Advanced". A
  document with none of them gets no new version. This runs after `advanced.add_moved`, so a deployment whose
  Advanced document lacks a setting still gets its old value first.
- **A save drops them too.** A document that names one still loads, and a rollback to an older version still works.
  The version saved leaves the key out, as Advanced does with the keys in `REMOVED`.
- **Their checks go.** The task policy's and the planning document's type checks for these keys go, in
  `src/meta_harness/config/kinds.py` and in `overview.py`, `narratives.py`, `split_rule.py` and `later_work.py` under
  `src/meta_harness/planner`. Advanced checks the values.
- **`raise_shipped_size_limits` goes** (`src/meta_harness/config/store.py`), with `SIZE_LIMITS_BEFORE`,
  `SIZE_LIMITS_RAISED`, its call in `add_shipped_configuration` and its two tests. It raises spend limits in a copy
  that nothing reads.
- **The shipped files keep the keys.** `config/task_policy.json` and `config/planner.json` stay as they are, since
  Advanced takes its first values from them.
- **The Chatroom service checks its Advanced setting as it starts.** It reads `model_calls_day_usd` through the spend
  limits. `create_app` in `src/meta_harness/chatroom/service.py` calls
  `advanced.check_settings(("model_calls_day_usd",))`, as the planner and the worker do for theirs. A bad value then
  shows as soon as the service starts.

Paths: src/meta_harness/config, src/meta_harness/planner/service.py, src/meta_harness/planner/overview.py,
src/meta_harness/planner/narratives.py, src/meta_harness/planner/split_rule.py, src/meta_harness/planner/later_work.py,
src/meta_harness/chatroom/service.py, tests/config, tests/planner, tests/chatroom

## Tests

- A stored Task policy and Planning with the old keys each get one new version without them, and a second start adds
  none.
- A deployment whose Advanced document lacks a moved setting gets the old value there before the copy is dropped.
- Rolling Task policy back to a version that holds an old key works, and the active document leaves the key out.
- Every value `advanced.value` answers is the same before and after.
- A bad stored `model_calls_day_usd` is logged and listed in what needs the operator as Chatroom starts.
