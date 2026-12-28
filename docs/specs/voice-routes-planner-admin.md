# The planner's people, keys and health routes say what they do

Part of `docs/specs/voice-everywhere.md`. A route declares its words with `src/meta_harness/spoken.py`.

## Why

A sysadmin runs Muxxy from System health, the users list, the costs pages and the settings. A person manages
their own keys and GitHub connection. These routes are in the planner's other modules, and each needs its words
before Muxxy can find it by voice. Most are a sysadmin's, so this is where the role matters most.

## What we want

- **Every route a person can call in these modules** gets a `Spoken` entry, or an `Unspoken` one with why:
  `github_api.py`, `health_api.py`, `invite_email.py`, `lessons_api.py`, `outside_api.py`, `public_pages.py`,
  `reach.py`, `repo_health.py`, `speech_api.py`, `sysadmin.py`, `user_keys_api.py` and `users.py` under
  `src/meta_harness/planner`, and `api.py`, `compare.py`, `restart.py` and `scale.py` under
  `src/meta_harness/costs`.
- **Configuration and pickup are included, not declared on the app.** `planner/service.py` adds them with
  `include_router`: `config/api.py` and `planner/pickup_api.py`. `spoken.api_routes` reads routes added with
  `include_router`, so `spoken.entries` and `tests/test_spoken_routes.py` already see them, and
  `tests/spoken_waiting/planner_admin.txt` lists them. This build gives each of those routes a `Spoken`
  entry or an `Unspoken` one with why. A route that saves a document holding a key, a token or a password is
  `Unspoken`, by the secrets rule below. The pickup route takes `scheme` as a `choice` of the tracker schemes and
  `project` as `words`. `tests/test_spoken_routes.py` adds `"scheme": "choice"` to `FILLERS`. A route with a path
  parameter that `FILLERS` does not fill (`{kind}` in `/v1/config/{kind}` and its versions and rollback routes,
  `{name}` in `/v1/admin/pages/{name}` and `/v1/pages/{name}`) is `Unspoken`, and its reason names the page to use.
- **A sysadmin's routes are marked.** `spoken.entries` marks a route `admin` when `access_levels` gives its area, at
  the level it needs, to the sysadmin alone. A route the table does not settle, and that checks for a sysadmin
  inside its code, sets `admin=True` on its entry. A reviewer checks each route of these modules for such a check.
- **A System health problem is said by its title**, as the Health page lists it (`summary` or `message`). The
  routes that file an issue for a problem and start a goal that fixes it take `signature` as `Input.words()`. `talk_actions` already finds the problem among the
  open ones (`_Lookups.signature`) and calls the route with its `signature`. A title that fits none or several
  is refused, with those that fit. "File an issue for the stuck task problem" is the test, and it is this
  build's key case.
- **Secrets are never spoken.** A route that takes a key, a token or a password is `Unspoken`: a person must not
  read a secret aloud, and the planner keeps no words of a conversation. Its reason names the page to use.
- **`GET /v1/payer`** (`user_keys_api.py`) is `Unspoken`: only Muxxy's services call it, to learn who pays for a task.
- **Sign-in and public pages** (`public_pages.py`) are `Unspoken`: a conversation needs a signed-in person.
- This spec empties `tests/spoken_waiting/planner_admin.txt` and deletes it.

Paths: src/meta_harness/config/api.py, src/meta_harness/planner/pickup_api.py,
src/meta_harness/planner/github_api.py, src/meta_harness/planner/health_api.py,
src/meta_harness/planner/invite_email.py, src/meta_harness/planner/lessons_api.py,
src/meta_harness/planner/outside_api.py, src/meta_harness/planner/public_pages.py, src/meta_harness/planner/reach.py,
src/meta_harness/planner/repo_health.py, src/meta_harness/planner/speech_api.py, src/meta_harness/planner/sysadmin.py,
src/meta_harness/planner/user_keys_api.py, src/meta_harness/planner/users.py, src/meta_harness/costs,
tests/spoken_waiting/planner_admin.txt, tests/test_spoken_routes.py, tests/planner, tests/costs

## Tests

- Every route in these modules that a person can call is spoken or `Unspoken`, once the list is gone. So is
  every route in `config/api.py` and `pickup_api.py`.
- "File an issue for the stuck task problem" calls `POST /v1/sysadmin/health/{signature}/file` with the
  signature of the problem whose summary or message matches those words.
- Every route the access table gives to the sysadmin alone, and every route that checks for a sysadmin inside
  its code, is marked as a sysadmin's in `GET /v1/spoken`. `GET /v1/sysadmin/health-brief` and
  `GET /v1/sysadmin/users`, which every role reads, are not.
- A route that takes a key or a token is `Unspoken`.
- Filing an issue for a System health problem by its title finds the problem, and a title that fits several is
  refused with their titles.
