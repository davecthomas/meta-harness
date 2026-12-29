# Connect an app and create goals: implementation plan (part 1)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or
> superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A person connects an app to Muxxy with their Google sign-in and creates goals from it.

**Architecture:** The edge serves `/mcp` and the OAuth routes, holds nothing in memory and signs what it hands out. The
planner keeps one row for each connection. The tools call the planner's existing routes as the person.

**Tech stack:** Python 3.12, FastAPI, Starlette, `mcp==2.4.1`, PyJWT, Postgres, React with Mantine.

**Spec:** [connect-apps.md](connect-apps.md). Read it whole first. This plan covers its Part 1 only.

## Global constraints

- `AGENTS.md` holds for every task: the guard tests, `errors.py` kinds, `remote.connect` for calls out, no `HTTPException`,
  no `os.environ`, US English, type hints on everything, docstrings that say what and why.
- Every string a person reads goes through the `speak-simply` and `no-ai-slop2` skills in `config/skills/`.
- No list of exceptions in a guard test grows (`NOT_MOVED` and the like).
- A migration only adds. Tests call no outside host.
- Leave `VERSION`, `pyproject.toml`'s version and the other version lines alone. Add the dependency, then run `uv lock`.
- Commit messages name no AI tool and have no co-author trailer. Prefix them `feat/connect-apps:`.
- Numbers: code 60 seconds, sealed request 10 minutes, access token 1 hour, refresh token 30 days since last use, reuse
  window 60 seconds, 10 goals in 24 hours, tool wait at most 40 seconds.
- Allowed redirects: `https://claude.ai/api/mcp/auth_callback`, `https://claude.com/api/mcp/auth_callback`, and
  `http://localhost` or `http://127.0.0.1` with any port and any path.
- Do not push, open a pull request, merge or deploy.

## Review focus

1. **The issuer's trailing slash.** A URL type can turn `https://muxxy.web.app` into `https://muxxy.web.app/`. The
   issuer in the metadata, `authorization_servers`, and the `iss` sent back must be one identical string (Task 3).
2. **The planner restarting.** `/mcp` answers 503 with `Retry-After`, never 401: a 401 makes an app throw its tokens away
   and sign in again (Task 4).
3. **An app on the older protocol revision.** `initialize` and then a tool call work with no session (Task 4).
4. **A person not signed in when `/connect` opens.** After Google sign-in the same page shows the same request (Task 5).
5. **A create that times out.** The goal may exist. The answer says so, the goal still counts toward the 10, and nothing is
   sent twice (Task 4).

---

### Task 1: The planner keeps connections

**Files:**
- Create: `src/meta_harness/planner/connections.py`, `src/meta_harness/planner/connections_api.py`,
  `src/meta_harness/planner/migrations/0142_app_connection.sql` (take the next free number)
- Modify: `src/meta_harness/row_rules.py` (`BY_OWNER`), `src/meta_harness/planner/users.py` (`deprovision`),
  `src/meta_harness/planner/service.py` (register only)
- Test: `tests/planner/test_connections.py`

**Table** `planner.app_connection`: `id text` key, `owner text`, `app text`, `created_at`, `redeemed_at` null, `last_used_at`
null, `ended_at` null, `refresh_hash text` null, `previous_hash text` null, `rotated_at` null,
`goals_made timestamptz[] NOT NULL DEFAULT '{}'`. Index on `lower(owner)`.

**Produces** in `connections.py`, each taking the connection first:
- `make(conn, owner: str, app: str) -> str`: the new id.
- `redeem(conn, id: str, refresh_hash: str) -> bool`: True once. A second call ends the connection and is False. False
  60 seconds after `created_at`, and for an ended one.
- `rotate(conn, id: str, old_hash: str, new_hash: str) -> str | None`: the owner, or None when refused.
- `stands(conn, id: str) -> str | None`: the owner of a redeemed connection not ended and used or rotated in the last 30
  days, recording the use at most once a minute.
- `take_goal(conn, id: str) -> datetime | None`, `give_back_goal(conn, id: str, place: datetime) -> None`: a place among the owner's 10 in 24 hours,
  counted over all their connections, ended ones too. Lock by owner, so two at once cannot both take the tenth.
- `of(conn, owner: str) -> list[dict]`: redeemed and standing ones, newest first: `id, app, created_at, last_used_at`.
- `end(conn, owner: str, id: str) -> bool`, `end_all(conn, owner: str) -> None`.

**Routes.** For services only, by the pattern of `lessons_api._service_only`: `POST /v1/connections` `{owner, app}`,
`POST /v1/connections/{id}/redeem`, `/rotate`, `/stands`, `/goal`, and `DELETE /v1/connections/{id}/goal`. Do not add
`/v1/connections` to the edge's `ROUTES`. For the person: `GET /v1/me/connections`, `DELETE /v1/me/connections/{id}`.
Each declares its `spoken` entry.

- [ ] **Step 1: Write the failing tests**, with a clock moved by updating the row's times in the database:
  - `test_a_code_is_redeemed_once_and_a_second_try_ends_the_connection`
  - `test_a_code_is_refused_after_a_minute`
  - `test_a_refresh_token_rotates_and_the_one_before_it_works_for_a_minute`: the repeat returns the owner and changes no hash
  - `test_the_one_before_used_late_ends_the_connection`: `stands` is then None
  - `test_an_unknown_refresh_token_is_refused_and_ends_nothing`
  - `test_a_connection_ends_after_30_days_unused`
  - `test_the_eleventh_goal_in_a_day_is_refused_across_connections`, and one given back frees a place
  - `test_two_requests_at_once_do_not_both_take_the_tenth_goal` (mark `overlapping`)
  - `test_a_person_sees_and_ends_only_their_own`: the other person's DELETE is 404
  - `test_ending_a_persons_access_ends_their_connections`: after they are invited again, `stands` is still None
  - `test_a_console_user_cannot_call_the_service_routes`: 403 with an `X-MH-Role`
- [ ] **Step 2:** `uv run pytest -q tests/planner/test_connections.py`. Expected: they fail on the missing module.
- [ ] **Step 3: Implement.** Hashes arrive already hashed; the planner never sees a token.
- [ ] **Step 4:** Run them again with `tests/test_table_owners.py tests/test_db_session.py tests/test_migrations.py
  tests/test_migrations_only_add.py tests/test_inbound.py` and the row rule and spoken route tests. Expected: pass.
- [ ] **Step 5: Commit.**

### Task 2: What the planner needs to take these goals

**Files:**
- Modify: `src/meta_harness/planner/service.py` (`GoalIn`, `my_defaults`), `src/meta_harness/planner/watch.py` or
  `pull_request_goal.py` for the words
- Test: add to the existing tests of goal creation and of `/v1/me/defaults`

**Produces:**
- A watching goal and a pull request goal may leave `statement` out. The planner fills it with the sentences New goal sends
  today: `watch.statement(label)`, and `Review pull request #N.` for a stop after comment, else
  `Review and fix pull request #N.` A sent statement works as before.
- `GET /v1/me/defaults` also answers `budget_policy`: `block` or `track`.

- [ ] **Step 1: Write the failing tests:** `test_a_watch_may_leave_its_statement_out`,
  `test_a_pull_request_goal_may_leave_its_statement_out` (both stops), `test_a_described_goal_still_needs_a_statement` (422),
  `test_defaults_say_whether_budgets_stop_work`.
- [ ] **Step 2:** Run them. Expected: 422s, and a missing key.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run them with the rest of their files. Expected: pass.
- [ ] **Step 5: Commit.**

### Task 3: Sign-in for an app

**Files:**
- Create: `src/meta_harness/edge/connect_tokens.py`, `src/meta_harness/edge/connect_oauth.py`
- Modify: `src/meta_harness/edge/app.py` (register only, before the catch-all route), `pyproject.toml`, `uv.lock`
- Test: `tests/edge/test_connect.py`

**Consumes:** Task 1's service routes.

**Produces** in `connect_tokens.py`:
- `class Signer(session_key: str)` with `sign(kind: str, claims: dict[str, Any], seconds: int | None) -> str` and
  `read(kind: str, token: str) -> dict[str, Any] | None`. HS256 with
  `hmac.new(session_key, b"connect:" + kind, sha256)` as the key, so each kind has its own. The claims also hold
  `scope: "connect:<kind>"`, which `read` requires. Kinds: `client`, `request`, `code`, `access`.
- `new_refresh(connection_id: str) -> str`: `<connection_id>.<32 random bytes, urlsafe>`.
- `next_refresh(signer, token: str) -> str`: the same id with an HMAC of the old token, so a repeat gives the same one.
- `hashed(token: str) -> str`: SHA-256 hex.

**Produces** in `connect_oauth.py`:
- `addresses(console_origins: list[str]) -> Addresses` with `issuer` and `resource` (`<issuer>/mcp`). This is the one place
  the public address is decided, so moving it to the edge's Cloud Run address is a change here alone.
- `class Provider`, the library's `OAuthAuthorizationServerProvider`. `authorize` seals the request and returns
  `/connect?request=<sealed>` on the console's origin. A code is a signed value holding the connection id, the
  challenge, the redirect, the person and a SHA-256 of the client id. `exchange_authorization_code` calls `redeem`, and
  `exchange_refresh_token` calls `rotate`; a refusal is `TokenError("invalid_grant")`.
- `POST /register` of our own in place of the library's: refuses any `token_endpoint_auth_method` but `none`, refuses a
  redirect off the list, cuts the app's name to 80 characters, and answers a signed client id. The client class it reads back
  compares loopback redirects with the port ignored.
- `POST /auth/connect/details`, `/allow`, `/cancel`, each `{request}`. All three need a session. `allow` and `cancel` also
  need the console's origin (`foreign`). `details` answers `{app, host, this_computer, who}`. The others answer
  `{redirect}`: with `code`, `state` and `iss`, or with `error=access_denied`, `state` and `iss`.
- The authorization server metadata has `code_challenge_methods_supported: ["S256"]`,
  `token_endpoint_auth_methods_supported: ["none"]`, and says it sends `iss`.

- [ ] **Step 1: Write the failing tests.** Stand in for the planner with an `httpx.MockTransport` that keeps connections in
  a dict, as `tests/edge/test_talk.py` does:
  - `test_an_app_signs_in_from_the_first_401_to_a_refresh`: register, authorize, details, allow, token, refresh
  - `test_every_address_an_app_reads_names_one_issuer`: the exact string in the three places
  - `test_a_redirect_off_the_list_is_refused` for `https://evil.example`, `http://localhost.evil.example`,
    `https://claude.ai.evil.example/api/mcp/auth_callback`, `http://user@evil.example`, `javascript:alert(1)`
  - `test_a_loopback_redirect_may_change_its_port`
  - `test_a_client_with_a_secret_is_refused`
  - `test_a_wrong_verifier_a_second_use_and_a_late_code_are_refused`: `invalid_grant` each
  - `test_two_refreshes_with_one_token_give_the_same_next_one`
  - `test_allow_takes_only_a_request_the_edge_sealed`: edited, expired, and a client id sent in its place
  - `test_allow_from_another_origin_or_with_no_session_is_refused`, and no connection is made
  - `test_nothing_handed_to_an_app_opens_the_console`: the access token, client id, sealed request and code, each as a bearer
    header, as the `__session` cookie and as `?ticket=` on `/v1/goals` and `/v1/events/tail`, are 401
  - `test_no_token_or_code_is_logged` (`caplog`)
- [ ] **Step 2:** `uv run pytest -q tests/edge/test_connect.py`. Expected: fail on the missing module.
- [ ] **Step 3: Add `mcp==2.4.1`, run `uv lock`, and implement.** Every answer has `Cache-Control: no-store`.
- [ ] **Step 4:** Run them with `tests/test_edge.py tests/edge tests/test_remote.py tests/test_clients.py
  tests/test_imports.py`. Expected: pass.
- [ ] **Step 5: Commit.**

### Task 4: `/mcp` and its tools

**Files:**
- Create: `src/meta_harness/edge/connect_mcp.py` (the gate and the server), `src/meta_harness/edge/connect_goals.py` (the tools)
- Modify: `src/meta_harness/edge/app.py` (register, and its lifespan runs the library's session manager)
- Test: `tests/edge/test_connect_goals.py`

**Consumes:** `Signer.read("access", ...)`; Task 1's `stands` and `goal` routes; Task 2's `budget_policy`.

**Produces:**
- `Caller(who: str, role: str, connection: str)`, put on the request's state by the gate. The tools read it from the
  library's request context, since the library may run a tool in another task where a context variable is lost. A sysadmin's
  role is sent as `muxxy_dev`.
- The gate's order: `Origin` (403), token (401 with `WWW-Authenticate: Bearer resource_metadata="..."`), the user list not
  read yet (503), not on it (403), `stands` (401 when ended, 503 when the planner cannot answer).
- With no Google sign-in, the caller is `MH_CONSOLE_DEV_IDENTITY` and there is no connection, so no count.
- `list_repos()`; `list_goals()`; `create_goal(start, statement?, document?, issues?, label?, pull_request?, repos?, tracker?,
  project?, title?, max_usd?, autonomy?, stop_after?)`. `start` is one of `issues`, `document`, `description`,
  `watch_label`, `pull_request`. `document` is `{name, text}`, `{repo, path}` or `{issue}`. `autonomy` is `chill` or
  `standard`. Each tool has a read-only or not hint and a description that says what it costs.

How `create_goal` works, in order: check the fields fit the start; read `/v1/me/settings` and `/v1/me/defaults`; refuse
under `track`; settle the budget and autonomy by the spec's rules; take a goal place; `POST /v1/goals`, with `start` false for
`watch_label` and `pull_request`; give the place back when the planner refused. A described goal is sent with the modality
New goal sends for one. The answer is plain text plus the same facts as structured content.

`list_goals` keeps only goals whose owner is the person.

- [ ] **Step 1: Write the failing tests**, calling `/mcp` over HTTP through the test client:
  - `test_no_token_says_where_to_sign_in`; `test_a_session_and_a_ticket_do_not_open_it`
  - `test_a_disconnected_app_a_removed_person_and_a_restarting_planner_are_told_apart`: 401, 403, 503
  - `test_a_request_from_another_site_is_refused`
  - `test_both_protocol_revisions_list_and_call_a_tool_with_no_session`
  - `test_each_start_sends_the_planner_the_right_goal`: one row for each of the five, on the whole body sent
  - `test_a_watched_label_and_a_pull_request_are_saved_not_started`
  - `test_the_budget`: saved; lower named; higher refused; none saved and none named refused with "ask"; none saved and one named
  - `test_no_goal_starts_where_budgets_only_track`
  - `test_autonomy`: `full` and `yolo` named are refused; a saved one of either sends `standard` and the answer says so
  - `test_merge_is_not_a_stop_a_chat_can_choose`
  - `test_the_eleventh_goal_is_refused_and_a_refused_goal_does_not_count`
  - `test_a_create_that_got_no_answer_is_sent_once_and_says_to_look`, and its place is kept
  - `test_a_sysadmin_is_sent_as_a_muxxy_dev`; `test_a_devs_list_leaves_out_the_teams_goals`
  - `test_the_planners_refusal_reaches_the_app_as_written`
- [ ] **Step 2:** Run them. Expected: fail with 404 on `/mcp`.
- [ ] **Step 3: Implement.** The planner is reached with `remote.connect` and a 40 second timeout.
- [ ] **Step 4:** Run them with `tests/test_edge.py tests/edge`. Expected: pass.
- [ ] **Step 5: Commit.**

### Task 5: The Allow page and connected apps

**Files:**
- Create: `console/src/features/connect/` with `index.tsx`, `api.ts`, `ConnectPage.tsx`, `ConnectedApps.tsx`,
  `ConnectPage.test.tsx`, `ConnectedApps.test.tsx`
- Modify: `console/src/features/index.ts` (one line), `console/src/features/settings/SettingsPage.tsx` (one section)

**Consumes:** Task 3's `/auth/connect/*` and Task 1's `/v1/me/connections`.

**The page** shows, in this order: "Connect {app} to Muxxy?"; who is signed in; the host it returns to; that the name is what
the app calls itself; for this computer, to go on only if they just started this; what the app can do (see your repos and
goals, and create goals that spend up to your saved budget); **Allow** and **Cancel**. An expired or changed request says to start
again from the app and offers neither button. **Connected apps** in Settings lists each app with when it connected and was
last used, a **Disconnect** button, and the MCP address to copy. With none, it says how to connect one.

- [ ] **Step 1: Write the failing tests:**
  - ConnectPage: shows the app, the host and who; Allow goes to the address in the answer; Cancel goes to its own; the
    this-computer warning shows only then; an expired request shows no Allow; signing in keeps the request in the address
  - ConnectedApps: lists; Disconnect takes the row away with no second read; a failure shows beside the button; none
- [ ] **Step 2:** `npm test -- connect` in `console/`. Expected: fail on the missing files.
- [ ] **Step 3: Implement** with `read`, `send`, `useData`, `ActionButton` and `ConfirmButton`, as `AGENTS.md` says.
- [ ] **Step 4:** `npm test` and `npm run build` in `console/`. Expected: pass.
- [ ] **Step 5: Commit.**

### Task 6: The whole thing

- [ ] **Step 1:** `uv run ruff check .`, `uv run ruff format --check src tests`, `uv run pytest -q -n auto`. Expected: pass. Say
  which tests skipped and why.
- [ ] **Step 2:** Run a local stack with no Google sign-in and use the library's own client against `/mcp`: list the tools and
  list the repos. Create no real goal.
- [ ] **Step 3:** Read the whole diff against the spec's Part 1 checks and list any not covered.
- [ ] **Step 4: Commit** what that found.

After a person merges and it deploys: connect Claude Code and Claude on the web by hand, and create one goal from each. If
the sign-in header does not come through Firebase Hosting, change `addresses`.
