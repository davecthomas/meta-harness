# Coding runs can search the web

Needs an HTTP Gateway (ai-api-unified-http) release that:
- passes built-in tools through `POST /v1/conversations/turn`;
- takes `builtin_tools` on a run grant, refuses a turn that offers a tool the grant doesn't hold, and counts each
  tool's fee against the grant's spend limit;
- ships its own models config (`completions.builtin_tools`, which the gateway reads, not Muxxy's
  `config/models.json`) allowing only `web_search`.

Until `deploy/vm/gateway.ref` names that release, nothing here can be built.

## Why

A coding run's model knows only what it was trained on. A task that uses a library, an API or a tool newer than
that guesses at it, and its checks fail, or worse, pass on code that is wrong. ai-api-unified 4.15.0 lets a model
use the tools its provider runs, and `web_search` is one of them: the provider searches and gives the model the
results and their sources.

Today a run can't reach the web. The egress proxy lets a sandbox reach only named hosts, such as the gateway and
package registries (`docs/technical-design.md`, "Sandbox and egress proxy"). A search the provider runs goes
around that proxy, so it needs limits of its own.

## What we want

- **Off unless a sysadmin turns it on for a repo.** A repo's entry in the `repos` configuration document gains
  `web_search`:
  - `on`: false unless set;
  - `domains`: the sites results may come from, such as `docs.python.org`, `pypi.org`, `npmjs.com` and
    `github.com`. Empty means any site the provider searches;
  - `most`: searches allowed in one run, 20 unless set.

  `check_repos` (`config/kinds.py`) refuses a bad value. A client's repo stays off until a sysadmin decides that
  its search queries may leave Muxxy (see Security).
- **Search only.** The run service names the kinds a grant may hold in one constant, `BUILTIN_TOOLS =
  ("web_search",)` in `run_service/run_grants.py`, and a test fails another kind there. Not `web_fetch`,
  `code_execution`, `mcp`, `file_search`, `shell` or the rest. The gateway's own allow list holds the same one
  kind, so a grant can't widen it. A later spec can allow more, one kind at a time.
- **The grant holds the limit.** The run service asks for a run's grant with `builtin_tools` when the repo has
  search on: `web_search`, its domains and its most uses. Without it, the grant allows no built-in tool. The
  gateway refuses a turn whose tools the grant doesn't allow, and counts each search's fee against the grant's
  spend limit. The harness can't be the only check: code the agent runs in its sandbox can reach the gateway with
  the same grant key.
- **The harness offers it.** `images/harness-pi/extension/model-client.ts` adds `web_search`, with the grant's
  domains and most uses, to each turn's tools when the run's settings say search is on. The run service passes
  that with the run, as it passes the output limit. A turn's answer keeps its `sources` and its
  `builtin_tool_uses`.
- **Sources are kept and shown.** Each run records the pages its turns cited, by address and title, beside its
  cost. The pull request's body lists them under "Pages the agent read", so a reviewer can see what the change
  relied on, and a reviewer model reads them too. A run that searched nothing adds no section.
- **The cost is counted.** A search's fee is part of the turn's `usd_cost`, which the harness already adds to the
  run's cost. The run's record says how many searches it made.
- **The task's instructions say when to search:** to check a library's or an API's current use, when the
  repository and its dependencies don't show it. Never to send the repository's code, names or data in a query.

Paths: src/meta_harness/config/kinds.py, src/meta_harness/run_service, images/harness-pi,
config/skills, tests/run_service, tests/config, docs/technical-design.md

## Security

| Risk | What limits it |
|---|---|
| A page carries instructions that mislead the agent into a harmful change | Search only, with no fetch of a page the model picks. A domain list where the repo sets one. The run still has no credentials and no way to publish. Its pull request lists the pages it read and goes through the same review, checks and merge rules as any other. |
| A query carries the repository's code, a secret or a client's name out of Muxxy | Off by default, and on only by a sysadmin's choice per repo. The instructions forbid it. The sandbox holds no long-lived secret to send. The provider already sees the code as the model provider; a search also sends the query to the provider's search service. |
| The agent turns search on itself, or widens it | The grant decides, at the gateway. The sandbox can't change its grant, and a turn that offers more than the grant allows is refused. |
| Searches run up the cost | A most-uses limit in the grant, and each fee counted against the run's spend limit. |
| A later change allows a riskier kind without notice | `BUILTIN_TOOLS` is the one place in Muxxy that names a kind, and a test fails any kind but `web_search` there. The gateway's own allow list holds the same kind. |

## Tests

The gateway and the provider are fakes. No test calls a model.

- A repo without `web_search`, or with `on: false`, gets a grant with no built-in tools, and its turns offer none.
- A repo with search on gets a grant with `web_search`, its domains and its most uses, and each turn offers them.
- The fake gateway refuses a turn that offers a tool its grant doesn't hold, and the run reports the refusal.
- `check_repos` refuses a `most` below one, and a domain that isn't a host name.
- A run whose turns cited pages records them, and its pull request's body lists them. A run with no searches adds
  no section.
- `BUILTIN_TOOLS` holds `web_search` alone, and a test fails another kind added to it.
- A search's fee in a turn's `usd_cost` is in the run's cost.
