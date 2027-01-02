# Repository guidelines

The meta-harness is the control plane in `docs/technical-design.md`: it turns
goals into pull requests on its registered repos, this one included. Read the
design's diagram, component table and the component's own section before
changing it. They say what each one does, why it is there and where its code
is. Its Classes section lists the main classes.

## Build and test

- Install: `uv sync`.
- Test: `uv run pytest -q`. Tests marked `db` need Postgres at
  `MH_DATABASE_URL` and skip without it. No test calls a model provider.
  `uv run pytest -q -n auto` runs them across cores, as CI does: each worker
  of each checkout has a database of its own (`tests/conftest.py`), so a
  test may empty or read a whole table.
- A test's client answers each request only once the work the request
  started with `passes.once` has ended, and a WebSocket session closes only
  once its work has (`tests/settling.py`). So a test reads what a request
  promised and never sleeps or polls for it. A test whose requests overlap on
  purpose, such as a read while a write is held, has the `overlapping` mark.
- While you work, run the tests of what you changed, such as
  `uv run pytest -q tests/planner/test_plans.py`. A Muxxy task's run stops
  there, since this repo's own checks run the whole suite on its pull
  request. In a task's sandbox the whole suite takes minutes, and each minute
  is paid for. Anyone else runs the whole suite once, at the end, with
  `-n auto`.
- A test run that stops with "The test database cannot be reached" has lost
  its database. Do not run tests again in that run: say so in your answer.
- Lint and format: `uv run ruff check .` and `uv run ruff format --check src tests`.
  Run `uv run ruff format src tests` to fix formatting.
- The harness image, `images/harness-pi`, has its own tests: `npm ci`, then
  `npm test` and `npm run typecheck`. They need Node 22.19 or later.
- The console, `console/`, builds with `npm ci` and `npm run build`, and
  tests with `npm test`.
- CI also runs the zero-cost end-to-end check, which builds the images and
  runs whole tasks against a fake HTTP Gateway. A change to the run service,
  the harness image or the sandbox must keep it green.
- CI runs this repo's own checks inside the sandbox too (`make image-checks`
  in `samples/temporal-run-task`): what a task's agent meets when it runs
  them. A check that passes on a developer's machine and fails there is a
  sandbox or image problem to fix, not a check to weaken.
- `deploy/checks_scope.py` says which checks a pull request runs:
  - Only `AGENTS.md`, `README.md` or `docs/` changed: none. So no test reads
    those files, and `tests/test_deploy.py` fails one that does.
  - Only the console's source (`console/src`) changed, with or without those
    files: the console check alone. It then also runs every Python test that
    reads the console's source. Each such file has the `console_source` mark
    (`tests/test_console_source_mark.py`) and needs no database, and a skip
    fails the check.
  - Anything else changed: every check. The sandbox's run of this repo's checks
    is the exception: it runs only for a change to the image, the sandbox, or
    what installs or runs the repo's tools.
- A push to main skips each check that passed on the pull request, when the
  merged files are the ones it passed on. It also skips what a pull request
  would for the same change, once the commit before has passed it. So a check
  skipped on main is one main passes, and the deploy waits only for the rest
  (`deploy/main_checks.py`).

## Tests

- Before you add a test, search for one that already checks the behavior. Add to it when the setup, the action and
  the expected behavior are the same. A new row in a table-driven test is the cheapest way.
- Write a separate test for a different behavior, failure, connection between two parts, or past bug.
- A rule needs two tests: one for the rule, and one that fails when the code stops applying it.
- Do not join unrelated checks in one test to keep the count down.
- When you remove a test, name the test that still checks its behavior.

## Rules

- Never call a model provider, the real HTTP Gateway, GitHub or Google Cloud
  from a test.
- A merge to main deploys itself (`.github/workflows/deploy.yml`): it applies
  the platform Terraform stack when that changed, then the release stack. It
  deploys nothing when only `docs/`, `README.md` and `AGENTS.md` changed since
  the commit production runs (`deploy/production_needs.py`). So
  an infrastructure change is a pull request like any other, and no one
  applies it by hand. `deploy/platform_guard.py` refuses a plan that deletes
  or replaces what the deployment cannot lose; write the change so it keeps
  those. A new Google Cloud role the deploy needs goes in the platform stack
  in a pull request before the one that uses it.
- Code names no model and no harness profile: they live in `config/`.
- A service calls an AI model through `ai.ask` (`src/meta_harness/ai.py`) and nothing else. It takes the `Work`
  the call is for, refuses work that named nobody to pay, checks the spend limits (`src/meta_harness/spend.py`),
  makes the call under the payer's keys and records its cost. A feature builds no gateway request and holds no
  spend limit of its own: a limit is a rule registered with `spend.limit`. A feature that cannot use every finished
  answer passes its `check`, and `ai.ask` asks again with what was wrong. `tests/test_ai.py` fails code that
  calls one another way. A spoken conversation is `ai.converse`, under the same rules.
- A call that runs more than one skill gives their names, in the order they run, to `skill_chain.ask`
  (`src/meta_harness/skill_chain.py`), which composes them after the caller's prompt and calls `ai.ask`.
- A transient failure is retried before anything reports it. Every HTTP client
  is built with `retrying.transport()` or `retrying.async_transport()`
  (`src/meta_harness/retrying.py`): exponential backoff with jitter, a bounded
  deadline, `Retry-After` honored, each retry logged as a warning and each final
  failure as an error. A request that may have been acted on is repeated only
  when that is harmless. The console's `call` does the same. A test fails a
  client built without it. Never report a transient failure after one try.
- A call to another system over HTTP goes through `remote.connect` (`src/meta_harness/remote.py`): it returns the
  answer's data or raises `remote.Unreachable` or `remote.Refused`, which name the system. A status that is part
  of the answer comes from `answered`, and a streamed answer from `lines`. Code builds no `httpx` client and
  reads no status code: `tests/test_remote.py` fails one that does, and names the two clients that keep a loop
  of their own (the edge's streaming proxy and the sandbox's readiness check). A WebSocket to another system
  is `Remote.socket`, with the same two errors, and no other module imports a WebSocket client.
- One Muxxy service calls another through the client `src/meta_harness/clients.py` gives it: `clients.tasks()`,
  `clients.planner()`, `clients.events(source)`, and `clients.operator_tasks()` or `clients.operator_planner()`
  for the person at the command line. No other code builds a client, reads the service key or names a sibling
  service's address, except the edge, which forwards requests; `tests/test_clients.py` fails code that does.
- The environment is read in one module, `src/meta_harness/environment.py`, where each setting is declared once
  with its default. Code calls the declaration (`environment.GATEWAY_URL()`). `tests/test_environment.py` fails
  another module that reads `os.environ`.
- Every new or changed setting is checked at service startup. A bad one whose
  default is safe (how often a loop runs, a timeout) falls back to the default
  through `fallback.py`: the service logs an error naming it, and what needs
  the operator lists it until it is fixed. A bad one whose default could cost
  money, widen access, run another model or hide a mistake, and one with no
  default, stops the service with its name. When unsure, stop.
- Every error class derives from a kind in `src/meta_harness/errors.py`: `YoursToFix` (the person changes the
  request), `SettingError` (an admin or the user fixes a setting), `OutsideError` (another system failed) or
  `Fault` (Muxxy is wrong). The kind sets the API's status, whether an activity is retried and the mark for
  Muxxy Health, so no route, activity or log call decides those again. `tests/test_errors.py` fails a class
  outside the family.
- An issue leaves a goal only through `planner/membership.py` (`leave`, `end_task`, `left`), and code that reads a
  goal's current work takes its tasks through `membership.current`, which leaves out the tasks whose issue left.
  Spend and history read every task by `goal_id`; `tests/planner/test_membership_readers.py` names each such reader
  and fails any other.
- A failure's cause has one classifier (`supervisor/failures.py` `of`) and each fact one sentence in `said.py`: a
  diagnosis in `STOPS`, a decision's kind in `KINDS` (an operator's ask is its kind's step), a hold in `HELD`.
  `tests/supervisor/test_one_wording.py` fails a second wording.
- Who a piece of work is for, who pays for it and who it acts as on the code host are said with a `Work`
  (`src/meta_harness/work.py`): `Work.from_request`, `Work.for_goal`, `Work.for_task`, `Work.as_user` or
  `Work.for_deployment`, then `run()`. Nothing else sets those values; `tests/test_work.py` fails code that does.
- Background work is started with `passes.on` (a service's repeating work, which only events wake), `passes.once`
  (work behind a request) or `passes.awaited` (work whose answer the caller waits for), and a part of a turn that must
  not stop the rest runs in `passes.part` (`src/meta_harness/passes.py`). Each is named, runs as the deployment's own
  work or the request's, and a failure is recorded under its name. A `passes.on` turn that fails, or has a part that
  fails, runs again after a growing wait, so no pass writes a retry. One whose records hold a deadline gives the
  seconds until it (`wait`). No service writes its own loop or calls `asyncio.create_task`: `tests/test_passes.py`
  fails one that does. An event says only when to look: the turn decides from the records.
- A timer is the exception. `passes.every` is for work that no event can wake, such as reading a tracker, and says so
  (`why`), or names the events that wake it sooner (`on`). Each one is on the `ON_A_TIMER` list in
  `tests/test_passes.py`, which never grows.
- A route returns data or raises an error of the family; `inbound.found(row, what)` raises the one for a row that
  is not there (`src/meta_harness/inbound.py`), which also holds the refusals a route may need: `NotAllowed`,
  `Refused` (a list of reasons), `TooLarge`, `TooMany` and `NotReady`. No code builds an `HTTPException`:
  `tests/test_inbound.py` fails a file that does. A WebSocket a caller opens is taken with `inbound.accept`,
  which gives a `Socket`: a caller who has gone is a value it returns. The same test fails a file that reads
  one another way.
- A GET closed to voice (`spoken.Unspoken`) says what answers in its place, `answered_by`: a kind in `things.ROWS`
  (`src/meta_harness/planner/things.py`) or a `Spoken` route. When nothing can, it says why with `never`, one of the
  reasons in `spoken.Never`. That a page shows it is no reason. `tests/test_spoken_routes.py` fails a closed GET of the
  planner or the task service that gives neither. A new kind of thing on a goal's page or a task's page comes with its
  row in `things.ROWS` and its question in `tests/planner/talk_questions.json`.
- A list of files still to move (`NOT_MOVED` in a test) never grows, and no count in one rises.
  New code uses the interface the list waits on. When the interface lacks what the code needs, the same pull
  request adds it to the interface. Every coding run and review loads the `design-and-scope` skill
  (`config/skills/design-and-scope/`), whose scan reports an entry a change added, and a review blocks on it.
- A connection comes from `db.session(work)`, or from a service's `db.pool`: both tell the database who is asking
  and work as the role the row rules hold (`src/meta_harness/row_rules.py`), so a user reads only their own goals
  and what belongs to them, whatever the query says. `db.session()` with no work uses the work in effect. A page
  that counts every user's work reads as `Work.for_deployment`. A new table that names a goal or a task goes in
  `row_rules.py`. Only `mh migrate` works as the tables' owner (`db.as_owner`). Connections are reused, and
  leaving the `with` block gives one back. `tests/test_db_session.py` fails code that opens one another way.
- Each table has one owner: the package its schema is named after. `OWNER_EXCEPTIONS` in
  `tests/test_table_owners.py` names the few other owners. Only the owner's files hold SQL that names the table,
  besides migrations and the access checks (`owners.py`, `row_rules.py`). Other code calls a function of the owner's
  and gives it the connection. The function goes in the owner's module that holds that table's queries, or in the
  owner's `rows.py` when the caller cannot import that module without a loop. A join across owners uses a piece: a
  constant of the owner's that selects one table's columns. The same test lists each piece and fails code that names
  another owner's table.
- Every text written for people to a tracker or the code host goes through
  `outbound.prepare` (`src/meta_harness/outbound/`): it redacts credentials
  when the task policy turns that on, runs
  the writing pass on model-written text, keeps a mention or a closing
  reference from acting on GitHub, cuts to the destination's limit and adds
  provenance. The adapters refuse a plain string, so a new write names
  its `Context` (destination, kind, and whether a model, this code or a person
  wrote it) and posts what `prepare` returns.
- Every string the code writes for people (console text, help, an error and
  its remedy, a `said.py` sentence, a tracker or pull request template) goes
  through the speak-simply and no-ai-slop2 skills (`config/skills/`) before
  it is committed: run both on it and use the rewrite. In CI,
  `tests/outbound/test_fixed_strings.py` runs the scanner over every such
  string; the reading a scanner cannot do is the author's, and a review blocks
  on a string that breaks either skill. A warning or error log message keeps
  its words once merged, since System health knows a problem by them
  (`problems.signature`).
- Every pull request description goes through the speak-simply skill
  (`config/skills/speak-simply/`) before the pull request opens, and again
  each time the description changes: run the skill on it and use the rewrite.
  Keep the file, function and setting names a reviewer needs.
- A call to the code host goes through `code_hosts.of(work)` (`src/meta_harness/code_hosts/`): one interface,
  `CodeHost`, and its GitHub adapter, which reads whose access to use from `Work.acts_as`. A test replaces a
  method on `code_hosts.GitHub`. No other code calls GitHub's API except the GitHub tracker and the two token
  modules; `tests/test_code_host_callers.py` fails code that does.
- Every issue Muxxy files goes through the issue builder, `issue_builder.write`
  (`src/meta_harness/planner/issue_builder.py`). It signs the issue, files it once for its key, moves it to its
  project's pick-up status and assigns it. A move that did not happen goes on one retry list (`filings.move`).
  Outside the tracker adapters, no other code asks a tracker to create an issue or an epic, and only
  `planner/filings.py` asks one to move an issue; `tests/test_issue_writers.py` fails code that does.
- Only the control plane writes to a code host. Nothing in a per-run sandbox
  may hold a code-host credential or write where the host will run it. A
  change to a workflow file is pushed only by `GitHub.publish`, and only
  once exactly that change has passed: a person's approval
  (`src/meta_harness/tasks/workflow_changes.py`), or at Assertive and YOLO a
  security review by a model other than the author
  (`src/meta_harness/run_service/security_review.py`).
- A pull request sets no version. The version of a commit is worked out
  from main's history (`src/meta_harness/versioning.py`): the base in the
  `VERSION` file, bumped once for each commit on main since `VERSION` last
  changed, a minor bump for a feature, a patch bump for a fix, none for a
  change that ships nothing. Leave `VERSION`, `pyproject.toml`,
  `src/meta_harness/__init__.py`, `console/package.json` and the version
  lines of the lock files as main has them, whatever an issue's `Paths:` say;
  CI fails a pull request that changes one. A pull request says its kind in its title, which becomes the
  merge commit's subject: `feat/<name>: ...` for a feature, `fix/<name>: ...`
  for a fix, `chore`, `docs`, `test` or `ci` for a change that ships nothing.
  The ticket goes before it: `[VL-12] feat/<name>: ...`, or `[no ticket]`.
  A task's pull request needs no kind: the run service puts the ticket in
  its title (`run_provenance.titled`) and writes a
  `Version:` line into its merge commit from the task's type. Lock files are
  still regenerated by their tool (`uv lock`, `npm install
  --package-lock-only`) when dependencies change, never edited by hand.
- A deploy restarts the services one at a time on the running VM, so old
  and new code run side by side for a few seconds. A migration only adds:
  a new column is nullable or has a default, and a column, table or event
  field is removed in a later pull request, once no running code reads it.
  An event type's schema never changes once it has merged: register a new
  version beside it (`tests/events/registered_schemas.json` holds them).
  A prompt's values never change once it has merged, since the old code
  fills the new files: new text that takes other values is a new prompt
  beside it (`tests/prompt_values.json` holds them).
- A deploy replays every running workflow against the new code. A change to
  which activities, timers, signals or child workflows a workflow runs, or
  their order, goes behind `workflow.patched("<change-id>")`; a later pull
  request removes the old branch with `workflow.deprecate_patch` once no
  workflow from before the change is running. `tests/run_service/test_replay.py`
  replays recorded histories and fails a change that skips this. Record a
  history of the new path too (its docstring says how) and keep the old ones.

## Parallel tasks

Several tasks change this repo at once, each on its own branch. Keep them
from colliding:

- A new feature is new files. Add to a central list (a route table, an event
  registry, an API module, `console/src/features/index.ts`) only to register
  the new files, never to put logic there.
- Touch a file the task is not about only when the task cannot be done
  without it, and say so in the pull request's summary.
- An issue's `Paths:` line names the paths its task changes, such as
  `Paths: console/src/features/goals, src/meta_harness/planner`. Keep to them;
  a change outside them with no reason in the summary is a review finding.
  Two issues whose paths overlap run one at a time.

## Design and scope

- A change reaches every place that does or shows what it changes: search for
  its name, its labels and the fields it reads, and update each copy. Merge
  the copies when that is small; otherwise the summary names them as a
  follow-up.
- Numbers, money and dates read the same everywhere. The console writes
  every number, amount, percentage, date, time and duration with
  `console/src/display.ts`, and the services with
  `src/meta_harness/display.py`. A new way to write one goes there. The
  guard tests fail a file that formats one itself
  (`console/src/display.copies.test.ts` for the console).

## Style

- US English in code, comments and docs.
- Type hints on every parameter and return value.
- Docstrings say what a function does and why, not how.

## Console

- A value that must match something a service can list (a status, an issue
  type, a project, a label, a profile, a model, a repo) is picked from that
  list, never only typed. The field offers the list as the operator types,
  refuses a name the list lacks, and marks a saved one that no longer
  matches. When the list cannot be read, the field says why and still takes
  a typed value. A new such setting comes with the call that lists its
  choices (for a tracker, the adapter's `choices`).
- A read is described once, in its feature's `api.ts`, with `read(path, about)` (`console/src/client.ts`): `about`
  names the kinds of change that make its answer out of date, the goal or task it is about, and whether it is a
  task's or a goal's row or a list of them. An answer that goes out of date at a time it names is read once then
  (`until`). A pace (`every`) is only for what no event says, with why, and the list of reads that keep one never grows
  (`ON_A_PACE` in `console/src/data.test.tsx`). A change that Muxxy makes and no event says gets an event. A page
  shows it with `useData(api.member())` (`console/src/data.ts`): every part showing a path shares one copy and
  one read, and a failed read keeps what was shown and gives the reason. A part whose range or filter is in the
  path asks for `useData(read, { keep: true })`: the store shows its last answer until the new one lands, and no
  page keeps a copy of an answer to do that itself. The console's one stream of changes
  (`console/src/changes.ts`) tells the store what each event changes, and the store reads again only what that
  touches. A row that arrives shows in every list that holds it. A line that counts time uses `useNow`
  (`console/src/clock.ts`). No page calls `setInterval`, runs a described read outside the store, reads again when the
  tab comes back into view, or tells other pages of a change with an event on `window`:
  `console/src/data.test.tsx` fails a file that does.
- A send is described once, in its feature's `api.ts`, with `send(path, init, about)` (`console/src/client.ts`):
  `about` says whether the answer is a task's or a goal's row or the new state of what a read shows (`shows`),
  which row it deleted, and what else it changes.
  Only `useAction` (`console/src/action.ts`) runs one, through `ActionButton`, `ConfirmButton`, `ActionMenu` or
  `InlineField`: the control is busy from the press until the page shows the result, the answer shows at once
  in every list and read that holds it, with no second read of it, and a failure shows beside the control with
  what to do next. No page keeps a busy flag or a copy of the answer of its own, and `console/src/data.test.tsx`
  fails a file that runs a described send outside `useAction` or puts its answer in the store by hand.
- What needs the operator is decided in one place, `src/meta_harness/planner/needs.py`
  (through `planner/actions.py`), and served as `GET /v1/needs`. Every page that
  lists it, counts it or offers a button for it reads that list through
  `console/src/features/overview/needsYou.ts` and draws the shared `NeedButton`.
  No page, control or prompt works it out from a task's or a goal's fields.
  The goal's banner (`planner/goal_standing.py`), the Tasks page's
  Waits on you, Unstick and the Activity tab read it too. A new kind of need is a new action in `planner/actions.py`, with
  its sentence (`said`) and its label (`ASKS`). A send that can change the list
  names `needs` among the kinds it changes. The store reads the list again, and
  every page showing it changes together. `tests/planner/test_needs.py` fails a page that reads the
  list by itself or a copy that decides anything.
- Every notice is drawn by `Notice` (`console/src/components/Notice.tsx`), which takes what kind it is (`tone`), never a
  color. No other file draws a Mantine `Alert`. Each names what the reader can do about it (`action`): its buttons and
  links, the likeliest first, which `Notice` draws under the words; an X, for one that only informs (`close`); or why
  there is nothing to press (`none`). A call without `action` does not compile. The list of notices with none never
  grows (`NOTHING_TO_PRESS` in `console/src/components/Notice.test.tsx`). What is true for more than one page and ends by
  itself, such as an outage, is a condition: a finder in `src/meta_harness/planner/conditions.py` says it and names the
  tasks, goals and repos it affects. A page that shows work draws `<NoticesFor tasks={…} />`
  (`console/src/components/NoticesFor.tsx`) with what it shows, and gets each notice that affects any of it. A page never
  decides that itself, and a new notice changes no page. `console/src/components/Notice.test.tsx` fails a file that
  draws its own `Alert` or reads the conditions itself.
- Every list of tasks is drawn by `TaskList` (`console/src/features/tasks/TaskList.tsx`). A new column goes there, so it
  shows on every page. A page picks its optional columns and fills the select and actions slots; it keeps no table of
  tasks of its own. `console/src/data.test.tsx` fails a file that does.
- Every block of code and every diff is drawn by `console/src/code/Code.tsx` (`CodeBlock`, `Parts` for a text with code
  in it, `Hunk` for a diff's lines), which colors it. `console/src/code/Code.test.tsx` fails a file that draws one
  another way, and lists the files whose block shows words.
