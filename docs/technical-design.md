# Muxxy Technical Design

## What Muxxy is

Muxxy is an open meta-harness. A **harness** is the program that runs an AI coding agent. It sends messages to a
model, runs the tools the model asks for, and repeats. A **meta-harness** is the layer above. It decides what work to
do, and picks a model and a harness for each piece. It runs them in isolation, and takes the result through review to
a merge.

A person gives Muxxy a **goal**: existing issues, a specification or a description. Muxxy turns the goal into
**tasks**. Each task ends in a merged pull request, or with a reason and a next step. A task can take several
**runs**. Each run is one agent working in its own sandbox. Muxxy works on many tasks at once, across one or more
repositories. A task's failure does not stop unrelated tasks.

This document starts with the whole system, then introduces each part and says why Muxxy uses it. The rules that
govern decisions come next. The details of each part follow.

## The canonical meta-harness

A meta-harness needs the same roles whichever products fill them. In each box, the first line is the role. The bold
text is what Muxxy uses for it.

```mermaid
flowchart TB
    subgraph IN["People and work"]
        UI["Operator interface<br/><b>Console and edge</b>"]
        TRK["Issue tracker<br/><b>GitHub Issues, Jira or Muxxy's own</b>"]
    end

    subgraph CP["Control plane: decides what to do"]
        PLAN["Planning and supervision<br/><b>Planner and Task Manager</b>"]
        TASKS["Task records<br/><b>Task service</b>"]
        SCHED["Scheduling<br/><b>Scheduler</b>"]
    end

    subgraph EX["Execution: keeps work going"]
        WF["Durable workflows<br/><b>Temporal</b>"]
        RUN["Task execution<br/><b>Run service worker</b>"]
    end

    subgraph REC["Records"]
        EV["Event log<br/><b>Event service</b>"]
        DB[("State and locks<br/><b>Postgres</b>")]
    end

    NET["Network control<br/><b>Egress proxy</b>"]
    subgraph BOX["Isolation: one Docker sandbox per run"]
        HAR["Agent harness<br/><b>pi and the harness server</b>"]
    end

    subgraph AI["Model access: ai-api-unified"]
        ROUTE["Model routing<br/><b>ai-api-unified library, in the worker</b>"]
        GW["Model gateway<br/><b>HTTP Gateway, built on ai-api-unified</b>"]
    end

    HOST["Code host<br/><b>GitHub</b>"]
    PROV["Model providers<br/><b>Anthropic, OpenAI and others</b>"]

    UI -->|goals and decisions| PLAN
    TRK <-->|issues and progress| PLAN
    PLAN -->|tasks| TASKS
    TASKS -->|ready tasks| SCHED
    SCHED -->|start, signal, cancel| WF
    WF <-->|steps and results| RUN
    CP -->|state and events| REC
    RUN -->|state and events| REC
    RUN -->|choose a model| ROUTE
    RUN <-->|code, checks, reviews, merges| HOST
    RUN <-->|work and results| NET
    NET <-->|all sandbox traffic| HAR
    NET -->|model turns| GW
    PLAN -->|planning and writing calls| GW
    ROUTE -->|classify| PROV
    GW -->|model calls| PROV
```

The arrows show the main path. Each system's section below gives its other connections.

- **The control plane's services decide, and its worker acts.** Temporal remembers each step, so a worker restart does
  not lose a task's place.
- **ai-api-unified is in both model paths.** The worker uses the library to route a task. The HTTP Gateway uses it for
  every agent turn and the control plane's other model calls.
- **The sandbox is outside the trusted part.** Muxxy gives it no provider key or code-host credential. Its connections
  outside its own network go through the egress proxy.
- **Only the control plane writes to the code host.** The control plane includes the worker.

## From a goal to a merged pull request

This is the usual path for a goal with a plan and automatic merging:

1. An operator creates a goal in the console. The planner starts a planning run. Planning uses the same path as any
   other run, but publishes no code.
2. The operator approves the plan. At the YOLO level, the planner approves it. The planner then creates the plan's
   issues in the goal's tracker or in Muxxy.
3. A planner sweep reads the goal's issues and sizes them. Each ready issue becomes a task.
4. The scheduler checks limits, locks the paths a task will change and keeps a sandbox slot for the task's first run.
   It then starts the task's Temporal workflow. A later run waits for a slot of its own when every sandbox is in use.
5. The worker asks the ai-api-unified router for a model tier, its candidates and a thinking level. A candidate names
   a model and a harness.
6. The worker clones the repository and starts a sandbox. It gets the run a temporary model key from the HTTP
   Gateway, then sends the work to the harness server.
7. pi does the work. Each model turn goes through the egress proxy and the HTTP Gateway to a provider. If a candidate
   fails in a way another could avoid, the next one tries.
8. The worker removes the sandbox, then commits and pushes the changes. It opens a pull request.
9. The worker waits for the repository's checks. A different model reviews the pull request. Findings and failed
   checks go to fix runs, within limits.
10. After a clean review, the worker merges exactly the commit that was reviewed. A merge asked for directly uses the
    pull request's latest commit, which may not have been reviewed. Sensitive files need a person or a security
    review first.
11. The worker watches the checks on the merge commit, deploys included. A failure that the task caused can start a
    fix run. When the checks pass, the task is closed. The next sweep decides whether the goal is met.

[Run lifecycle](#run-lifecycle) gives the exceptions.

## Components

| Component | Purpose | Code |
|---|---|---|
| Planner | Plans goals, turns issues into tasks, and serves configuration and costs | `planner/`, `config/`, `costs/` |
| Task Manager | Acts on stuck tasks. Code and events call it `supervisor`. It runs in the planner's process. | `supervisor/` |
| Task service | Stores each task and its status | `tasks/` |
| Scheduler | Decides when a task starts, passes on cancels and messages, and owns the kill switch | `scheduler/` |
| Run service worker | Runs each task's Temporal workflow and its activities | `run_service/` |
| Event service | Keeps the ordered record of what happened | `events/` |
| Console and edge | The web app, sign-in and the API's entry point | `console/`, `edge/` |
| Harness image | pi, the harness server and Muxxy's extension | `images/harness-pi/` |
| Egress proxy | Controls sandbox connections | `samples/temporal-run-task/egress-proxy/` |
| ai-api-unified | Model routing, provider access, and model and price data | the `ai-api-unified` repo |
| HTTP Gateway | ai-api-unified over HTTP, with run grants and spend checks | the `ai-api-unified-http` repo |

The Python packages are in `src/meta_harness/`. [Classes](#classes) lists the main classes.

## Muxxy's services

Muxxy's own control plane is four API services and a worker. The **planner** turns goals into tasks. The **task
service** stores them. The **scheduler** decides when they start. The **run service worker** does the work, and the
**event service** records it. The **Task Manager** runs inside the planner and acts on stuck tasks.

**Why they are separate.** An update restarts these services one at a time. Their state is in Postgres, and each
workflow's history is in Temporal, so a service continues from there after a restart. The planner checks
goals every minute, and the scheduler checks tasks every three seconds. Both intervals are defaults.

**Connections.** The planner sends tasks to the task service. The scheduler reads them and starts workflows in
Temporal. The worker takes its work from Temporal and updates the task service. It tells the scheduler when each
sandbox starts and goes. The edge forwards the console's requests to the API services.

**When one fails.** systemd restarts a service that exits, and one whose event loop has stopped for five minutes
([The watchdog](#the-watchdog)). An error in one goal's sweep does not stop the others. A failed scheduler or
Task Manager pass is logged, and the next pass runs. If a workflow cannot start, the scheduler releases the task's
lock and tries again. If an admitted or running task has had no workflow for three minutes, the Task Manager recovers
it. It does this up to three times, and the next recovery fails the task.

### Configuration

Configuration is versioned JSON. Admins edit it in the console, and the planner serves it. `config/kinds.py` lists its
kinds. `config.config_version` keeps every version, and `config.active` the active one. The shipped files supply the
first versions.

- With `MH_CONFIG_SOURCE=db`, as in production, services read the active versions. Otherwise they read the files.
- `KINDS` lists the kinds in the order a goal runs, and the console's tabs follow it: Issue trackers, Planning, Task
  policy, AI models, Harness profiles, Skills, System health, Machine prices, Other harnesses, Advanced. Repositories,
  whose settings are on the Repos page, comes after Issue trackers. Router tiers comes just before AI models.
  `GET /v1/config` reads the kinds in this order, and on a new deployment that read saves each first version. A first
  version reads only kinds before it: AI models reads Router tiers, Planning and Task policy, and Advanced reads
  Planning and Task policy. `tests/config/test_kind_order.py` fails a first version that reads a later kind.
- `/config` with no `kind` opens on the tab this browser showed last, kept under `mh:config-tab`. Its address then
  becomes `/config?kind=<tab>`, so Back returns to the tab shown before. With no tab kept, or one the page no longer
  offers, it opens on Issue trackers. A `kind` in the address always wins, and the page keeps each tab it shows. A
  browser that blocks storage opens the first tab, with no error.
- `ai_models` holds every model and the `router` section. Services take the coding tiers from it, not from `tiers`, so a
  save or rollback of `tiers` is refused (409) while `ai_models` has a router, and says to save in AI models.
- The planner reads `GET /v1/catalog` when it takes the lead, then hourly. Until it has a complete answer it tries
  every minute. `config/catalog.py` keeps the last complete answer in `config.model_catalog`. A changed answer
  sends `model_catalog_changed`. An open page reads the catalog then, and once when a model's sunset date has passed.
  Other harnesses still compares prices from the installed library.
- `GET /v1/config/catalog` adds `provider_setup` to the gateway list. The planner checks the deployment keys
  that `deploy/vm/boot.sh` gives it and the gateway. It reports the setting name and whether the key is set,
  never its value. It uses the gateway's provider ID, since an engine name can point to another provider.
  A provider without a key stays visible but can't supply new choices or count toward a required kind.
  **Google Cloud → Model providers** links sysadmins to those keys in Secret Manager.
- One module decides what the AI models page shows and checks, `config/ai_models.py`, with one function for each
  question. `uses` says where each model is used. `choices` says what may go in a place: each active model that can
  do the work and whose provider the deployment has a key for, the newest version first. `check` says what stops a
  save, each reason with the place it is about. `warnings` says what the sysadmin should know, each with its fix.
  `offers` and `swapped` (`config/replacements.py`) say what can be replaced and replace it.
- `GET /v1/config/ai-models` answers all of it for the saved version as one `state`, and
  `POST /v1/config/ai-models/draft` answers the same for a draft and saves nothing. The state holds each place with
  its models and choices, the problems, the warnings with their fixes, and the offers. A reader who may not
  change AI models gets it with no warnings, since they count the keys other people hold.
- No draft changes the model of Search goals, since that model made each goal's kept vector (`Job.replace_only`). A
  replacement changes it and saves as a version of its own, and making an earlier version active can too. The state
  marks the place `replace_only`, so the page gives it no menu. It marks the offer for its model `saves_alone`, so that
  row waits until the page has no unsaved changes.
- The state names a model as `<engine>:<model>`, and a tier has one profile. A tier's saved form stays harness pairs,
  which the router's library reads. `ai_models.normalized` turns every proposed version into that form before it is
  checked or saved, and `ai_models.split` and `pairs` are the only code that reads or writes a pair
  (`tests/config/test_one_pair_reader.py`). A tier saved earlier with several profiles runs as saved until the next
  save.
- A check reads the models a version uses. A provider is on when the deployment has its key. An optional job may have
  no model, and a return to an older version never fails over a model that version lists and does not use. No place
  takes a model of the wrong kind. A version cannot give a new use to a model the gateway does not list, one its
  provider no longer runs, or one with no key or no price.
  A missing name or a passed sunset date alone does not mean a model has retired. The stored `allowed` list is
  filled on each save with the models the version uses, for a service of the release before.
- A person's work runs only on the providers they hold a key for. For each set of keys that people hold
  (`planner/user_keys_api.py` `key_sets`), a warning says when a tier has no model they can run, and when a model they
  run has no other reviewer among the ones they can run. It names how many people. Its fix is the draft with a model
  added, where one can be named. With nobody affected it says nothing, and a save works either way.
  `user_key_set` and `user_key_removed` change configuration, so an open AI models page reads again when a person
  saves or removes a key.
- A run asks a model for at most the reply length `config/output_limits.json` gives it: the model's own number, else
  the default of 64,000. `run_service/routing.py` reads the file for the worker and the catalog, which serves each
  text model's limit as `coding_output_limit`. A model the file does not name can code. Muxxy uses
  [Anthropic's recommended 64,000 for coding](https://platform.claude.com/docs/en/about-claude/models/optimizing-for-cost-and-intelligence),
  [Google's synchronous limit](https://ai.google.dev/gemini-api/docs/models/gemini-3.8-flash) and
  [OpenAI's per-model maximum](https://developers.openai.com/api/docs/models).
- The same pass checks the models in use even after a failed read. When a provider deprecates a model, its sunset
  passes or it retires, `config/model_alerts.py` sends `model_standing_changed` to the event service before recording
  what it told sysadmins in `config.model_told`. Sysadmins get an Inbox notice and, from 30 days before sunset
  or on retirement, a need.
- `replacements.offers` is the one list of what can be replaced: a model in use that has a newer version, and one
  that is going away. The newer model is the provider's own recommendation when the gateway lists it. Otherwise it is
  the newest active model of the same provider whose name is the same once the version is taken out
  (`catalog.family`); a name with no number or with a date gets no offer. One row covers a model under every engine
  that uses it, and says both prices and whether the swap costs less, the same or more. An embedding model gets no
  newer version offered. The swap is an offer and never automatic.
- `POST /v1/config/ai-models/replace` puts the new model in every job, tier and classifier that used the old one
  (`replacements.swapped`), checks it against the latest version under its lock, and `config/store.py` saves one
  version for the whole change. `replacements.replace_all` is the swap of every row that costs the same or less, as
  one map for one request. A swap that would add a warning saves nothing: the answer is the swapped draft and its
  state, for the page's review.
- After a replacement is saved, in the same request (`planner/model_swaps.py`), each person's own pick of a replaced
  model, for a kind of task, planning or reviews, becomes the new one (`planner/settings.py` `move_picks`), and
  `user_settings_changed` names that person as its owner so their open Settings page shows it. Each person with a goal
  underway that started a run on a replaced model gets one `models_replaced` notice for the saved version, which names
  every replaced model their goals used. The events say which goals started a run on which candidate
  (`events/store.py` `started_on`, from each run's `run_provenance`), so a run still going counts. A run keeps the
  model it started on, and the next run takes the new one.
- A person's pick that the sysadmin's lists stop naming with no replacement saved, as after an edit by hand or a
  return to an earlier version, reads as the newest version of the same model that they name, by `catalog.family` on
  the same engine. A pick for a kind of task is read from every tier's models (`overrides.picks`), and one for
  planning or reviews from the models for that work (`overrides.job_picks`). With none it reads as Muxxy's choice.
  Settings shows and saves what is read.
- Under each menu, Settings names the models Muxxy tries after the pick, which are the sysadmin's list for that kind of
  work. Any offered model may be picked. One the sysadmin lists only for easier kinds of task brings a warning there
  (`overrides.coding`, `weaker`). The sysadmin's lists decide that, and Muxxy ranks no model itself.
- Each save runs the startup checks of the service that reads it. A refusal lists every reason. Every candidate and
  reviewer pair needs an existing profile. A profile that is in use cannot be removed.
- A saved version is active at once and records `config_changed` with who saved it. Routing uses the
  version active when it runs. A candidate it has already picked keeps its model and profile. Other changes can affect
  running tasks, such as one to `remedies.rerun_checks`. A rollback is a new version and gets the same checks.
- At startup, the planner adds new shipped entries as versions with origin `shipped`. An admin's change or removal
  stays. Locked skills always match their shipped files. Tiers are never added, since that would change routing.
  `config/store.py` has the rules.
- `system_health` holds the sysadmin's System health settings (`health/settings.py`). Its first version is
  `config/system_health.json`, fitted to the deployment so it passes the save's check. The planner falls back on a bad
  `suggestions`, `file_issues` or `high.*`. Any other bad value turns System health off, and Needs you names it. The
  planner never stops for one, since it serves the page that fixes it, except a bad `level`: that could merge work
  nobody chose to merge, so it stops the planner at startup, naming it. After startup it checks the issue type and
  the assignee against the tracker's lists, and a name they lack turns System health off too. While no assignee is
  picked, issues go to the sysadmin's own tracker account, matched by email (`settings.match_assignee`). An empty
  project or issue type, no match for the assignee, or a deployment whose own repo is not registered keeps it off
  until set.
- `advanced` holds the settings a sysadmin tunes that had no field before, each with its default, on Configuration's
  Advanced tab (`config/advanced.py`). One list declares each setting's key, type, range and where its default comes
  from. The check, the readers and the defaults and ranges `GET /v1/config` serves (`advanced`) all read it. A reader
  asks `advanced.value(key)` on each use: the active document's value, else the default. Its first version copies
  each value that moved from another kind, read with `store.settled_document`. It holds a number the old reader took
  that the new range refuses to the nearest end, and logs and leaves out any other value it cannot use. The next
  planner start copies a setting that moved after the deployment seeded Advanced the same way
  (`advanced.add_moved`), once: it never copies a setting any version held. In file mode each read builds it from
  the files. The planner and the worker read every
  setting at startup. A stored value the check refuses falls back to its default through `fallback.py`, and Needs you
  lists it until a sysadmin saves one the check takes, with no restart. It never stops a service, since a stop would
  lock the sysadmin out of the page that fixes it. A setting's field opens from `/config?kind=advanced&field=<key>`.
  A choice setting takes one value from the list its declaration gives (`choices`), which `GET /v1/config` serves
  for its field to offer, and a save refuses any other. A saved document may still name a setting that is gone
  (`advanced.REMOVED`): it loads, and the next save drops that setting. Number and date format (`locale`) is
  a BCP 47 tag from the locales Babel knows, en-US by default, and Time zone (`time_zone`) an IANA name from
  `zoneinfo`, America/Chicago by default ([Console rules](#console-rules), Numbers, money and dates).
  A message about a setting says "A sysadmin can raise <field>" or "A sysadmin can turn on <field>" with its label,
  and serves the key as `fix_field`. A reached cap's error carries it from its `spend.Limit` through `errors.body`.
  The narratives' and What's left's `why`, the Overview's note and a disk stop's need (`planner/actions.py`
  `STOP_FIELDS`) serve it too. The console draws a link to the field beside the message for a sysadmin only
  (`console/src/components/SettingLink.tsx`). Muxxy Health's button adds `&field=` for a problem whose place is
  `config:advanced.<key>` (a stored value fell back) or whose message names a field (`advanced.named`). A reached cap
  names `config:advanced` with no key, so it never counts as a fallen-back setting. A first version, of any kind,
  shows as "first version": some kinds start from a file and Advanced starts from the task policy.
  `GET /v1/config` also serves `as_deployment`: Database beside every run, and each registered repo's File headers
  and theme labels where its entry sets none, for the Harness profiles and Repos fields to show.
- `other_harnesses` holds the coding harnesses the Costs page compares Muxxy with (`costs/compare.py`), up to eight:
  each one's name, plan, the model it runs as `<engine>:<model>`, its seat's monthly price and the fewest seats its
  plan sells. Its first version is `config/other_harnesses.json`: Claude Code, Codex and Gemini CLI at their published
  seat prices. A save refuses a model ai-api-unified cannot price, a bad price or seat count, and a name used twice.
  A bad entry read later falls back on the shipped harness of the same name, or is left out, and the planner lists
  it in Needs you, since a wrong comparison costs nothing.
- `trust` holds the four numbers that decide a Muxxy dev's trust level (`config/trust.py`): how many of a new dev's
  changes the sysadmin reviews first, how many entries the score counts, the share that makes a dev trusted and how
  often a trusted dev's change is spot checked. Its first version is `config/trust.json`: 3, 10, 80% and one in 5.
  Only a sysadmin reads it, and to anyone else it answers 404. A save refuses a number that is missing or outside 1 to
  100. A saved document that breaks this holds every merge of a Muxxy dev's change until it is fixed, since a default
  taken in its place could trust someone the sysadmin does not. See [Muxxy devs](#muxxy-devs).
- `machine_prices` holds the prices every cost of a server comes from (`costs/scale.py` `server_per_month`): up to twenty
  machine types, each with its CPUs, memory in GiB and price per hour, the price of a GB of disk per month
  (`disk_usd_per_gb_month`), and the region they are for. Its first version is `config/machine_prices.json`, on-demand
  prices in us-central1. A save refuses a name that is not a Compute Engine machine type, a name used twice, and a count
  or price outside its range.

## ai-api-unified

ai-api-unified is an open Python library with one interface to several model providers. It also routes work to
models, and holds their prices and lifecycle status. Muxxy runs the same version in two places. The worker uses the
library directly to route tasks. The [HTTP Gateway](#http-gateway) is built on it and makes Muxxy's other model calls.
**Every model call Muxxy makes goes through ai-api-unified.**

**Why Muxxy uses it.** A meta-harness must choose between models, and use several providers without depending on one.
ai-api-unified does that work, so Muxxy's workflows and its pi client have no code for any one provider's API.

**What it adds:**

- **Routing that can choose a harness.** `AiRouteClassifier` picks a task's tier, and returns its candidates and
  thinking level. It never runs a candidate. So a candidate can name a harness profile with its model, such as
  `harness:<profile>/<engine>:<model>`. Muxxy sets a floor and a ceiling for each task, then runs the candidates.
- **Routing that survives a provider outage.** The shipped classifiers are OpenAI Decisions, Gemini Decisions and Claude
  Haiku, in that order. Each uses a different provider, and the library refuses two on the same one. If a classifier fails,
  times out, refuses or names no known tier, the next one tries. If none picks a tier, the default tier is used. Muxxy
  records which classifier decided, and what classifying cost. The order is `router.classifier` in
  `config/models.json`: its engine first, then its `fallbacks`, each with an engine, a model and an optional
  `timeout_seconds`. Admins change the order on the console's Router tiers page (`TiersView.tsx`). The
  `task_routed` event and the `run_service.routing_decision` row name the deciding classifier as `classifier`.
- **One format for agent work on every provider.** It converts turns, tool calls and results, structured answers,
  thinking levels and prompt-cache settings. A conversation stays with one provider family. The next candidate starts
  a new session.
- **Costs that count prompt caching.** Its prices include cached input and both kinds of cache write. The gateway uses
  them to price each turn, and checks the run's total before the next turn.
- **One catalog of models.** Muxxy builds its lists of coding, embedding and classifier models from it. Saving AI
  models checks them against these lists, and the library checks the router settings. Using a retired model is an
  error. Prices come with the library's version and do not update by themselves.
- **Each person's own provider keys.** A client can use one person's credentials. Response caches and rest periods for
  failed models are kept apart by credential.
- **A second model for single calls.** For some jobs that a person's keys pay for, the library can try another model.
  It does this after an outage, a rate limit, a used-up quota or a rejected key. Agent runs have no such list. Muxxy
  starts the next candidate in a new run.

**Connections.** The worker passes the router a task's prompt and limits. When the goal's owner pays with their own
keys, the worker sends the router document to the gateway's `POST /v1/route` with their profile, and the classifiers
run on their keys, Gemini Decisions on their Google key (`run_service/owner_route.py`). Otherwise the worker's own router calls
the classifiers with the deployment's keys. The configuration service reads the model catalog. Shipped agent runs use Claude and
OpenAI models. Gemini Decisions classifies, and no shipped agent run uses Gemini.

**When it fails.** A classifier that cannot be built, such as one with no key, is skipped with a warning. Invalid
router settings stop the worker at startup. [Routing](#routing) says how Muxxy uses tiers and candidates.

Muxxy makes one kind of provider request without the library. To check a person's key, it lists that provider's
models (`planner/key_check.py`). It runs none.

## HTTP Gateway

The HTTP Gateway, `ai-api-unified-http`, is a service that gives any program ai-api-unified over HTTP. pi and its
client are written in TypeScript, so they cannot load the Python library. The planner, the Task Manager and the
worker's writing pass also use the gateway for single model calls. The Goals page's search uses it for embeddings.

**Why Muxxy uses it.** An agent needs a model, but code in its sandbox must never hold a provider key. The gateway
holds the keys and gives each run limited access in their place.

**What it adds:**

- **A run grant, in place of a provider key.** Each run gets a random key that works on one endpoint, with one engine
  and one model. The gateway uses the grant's model whatever the request says. The key expires, can be revoked, and is
  stored only as a hash. After a worker restart, the same run can get another key for the same grant.
- **A spend check before every turn.** The gateway refuses a grant for a model with no token price. A run at its limit
  gets a 402, and no provider is called. After each successful turn, the gateway adds its cost to the run's total in
  one atomic step.
- **One way to take a turn.** pi's client sends the same messages and tools for every engine. The client sends back
  the token it got for each assistant turn, so it can continue without code for that provider. The gateway stores no
  conversation.
- **People's own keys, with no fallback to Muxxy's.** Muxxy registers a profile of key ids. The gateway reads the keys
  from the secret store, and keeps them in memory for five minutes by default. A grant fixes the profile's version.
  If a key is missing, the call fails and never uses the deployment's key. Embeddings and classifying always use the
  deployment's keys.
- **A cost for each result.** Turns and structured calls return their usage, and their cost when a price is known. A
  request that failed after it reached a provider returns its cost too. The gateway also writes cost events to the data
  disk. It does not start if nothing would record them.
- **Repeated requests answered from memory.** For an hour, an exact repeat can come from the gateway's response cache
  at no cost, and the answer says so (`cache_hit`). A request with `cache: "bypass"` always goes to the model, and its
  answer replaces the one in the cache.
- **Separate rate limits.** Each run and each API key has its own, so one run cannot use up another's.

Content guardrails, personal-data redaction and deployment-wide fallback models ship turned off.

**An answer Muxxy cannot use.** Each of Muxxy's single model calls goes through `ai.ask` (`src/meta_harness/ai.py`). A
feature gives it a `check`: a function that reads the answer's data and says in a sentence what is wrong with it, or
nothing. When the check rejects an answer, `ai.ask` asks again in the same call. The new request adds what was wrong
to the prompt (`config/prompts/answer-not-usable.txt`) and sends `cache: "bypass"`. When the rejected answer came from
the cache, `ai.ask` first sends the same request to the model, and that one does not count. A call asks three times at
most (`ai.ASKS`), and the spend limits are checked before each request. `Answer.usd` is what they all cost together.
When the check rejects the last answer too, `ai.ask` raises `UnusableAnswer`. Its kind is `Fault`, since Muxxy wrote
the request and the check, so System health shows a defect and no system counts as down. A check that takes long may be
awaited. A caller with a time limit of its own passes `again_within`. Once that many seconds have passed since the call
began, a rejected answer ends it with `UnusableAnswer`. When a repeat request fails by itself, `ai.ask` raises that
failure. A caller that records its cost however the call ends reads it from `spend.counted`.

**What its spend limit does not stop.** A call already in flight finishes, so a run can pass its limit by that cost.
A provider can charge for failed calls that the gateway never counts. [Spend](#spend) lists the known cases. Muxxy
enforces goal budgets itself, in Postgres.

**Connections.** Sandboxes reach the gateway only through the egress proxy. Muxxy's services use an API key. The
gateway connects to providers and, for people's keys, Secret Manager. **Redis** is an in-memory data store on the same
VM. Only the gateway uses it. It holds run grants, spend totals and model profiles, and never a provider key.

**When it fails:**

- **The gateway is down.** Muxxy repeats a request when that is safe. A failed turn ends its run, and the next
  candidate may start. Other features handle it themselves: the writing pass keeps the original text, for example.
  systemd restarts the gateway. One serves, except while a deploy replaces it.
- **A deploy replaces the gateway.** It starts the new one beside the old one, on the same port
  (`deploy/vm/gateway_serve.py`, SO_REUSEPORT), then stops the old one. That one closes its socket at once and
  finishes its running calls, for up to 600 seconds. With `net.ipv4.tcp_migrate_req` on, a call waiting for it to
  accept moves to the new one. Run grants are in Redis, so a grant works on either.
- **The gateway restarts on its own.** A restart waits up to 600 seconds for running calls to answer, then refuses
  new ones. The harness retries a call the restart refused. Run grants are in Redis, so the same grant key works afterwards. The
  zero-cost end-to-end check proves it: its `service-restart` step restarts the fake gateway while a task's agent
  runs, and the task finishes with one run and no failed turn. The fake keeps its grants in a file for that step. Its
  grant check is the same.
- **Redis is down before a turn.** The gateway makes no model call for that grant.
- **Redis fails after the provider answers.** The turn can be lost, with its cost uncounted.
- **Redis loses its data.** Existing grants stop working, and profiles and spend totals are gone. Calls on the
  deployment's keys with no grant or profile do not need Redis.

## Temporal

Temporal is a workflow engine. A **workflow** is code that decides what happens next. An **activity** is a step that
does outside work, such as running an agent or calling GitHub. Temporal saves each step and its result in a history.
After a restart, it replays that history to restore the workflow. Finished steps return their saved results and do not
run again.

**Why Muxxy uses it.** A task can take hours. It waits for agents, checks, reviews and people. The worker restarts
on every deploy. A task has to continue from where it was and not repeat paid work.

**What it adds:**

- **One workflow for a task's work.** `RunTask` covers routing, agent runs, publishing, reviews, fixes, the merge and
  the checks after it. Its id is the task's id, so a task has at most one workflow running.
- **Agent runs that outlive the worker.** The sandbox runs outside the worker. The activity reports its progress to
  Temporal. A restarted worker finds the same sandbox, sends the same run id and continues after the last event. The
  harness server does not start pi again. A restart during a deploy does not use up a candidate.
- **Waits that survive restarts.** A budget hold or a workflow-file approval waits up to 24 hours. Activities poll
  GitHub for checks, and a retry keeps the time already waited.
- **Messages and cancels.** One signal, `operator_message`, brings a person's message, choice or budget decision to
  the running workflow. A cancel stops pi, revokes its grant and removes its sandbox.
- **Waits for a sandbox.** The scheduler's signal, `slot_given`, tells a waiting run that it has its
  [sandbox slot](#sandbox-slots-and-demand).
- **Questions between runs.** `POST /v1/tasks/{id}/questions` (`tasks/questions.py`) answers an operator's question
  about a task when no run is going. It reads the task's issue, status, pull request and newest events and run
  summaries, then makes one `ai.ask` call for the task's work, so its payer pays and the spend limits apply. The model
  is the planner's `updates` model in `config/planner.json`. The question and the answer are the task events
  `task_question_asked` and `task_question_answered`, which the terminal and the task page show. The Steer panel
  asks Muxxy in this state, and shows `AiTyping` until the answer comes.
- **Safe changes to running work.** A change to a workflow's steps goes behind a patch, so a running workflow keeps the
  steps in its history. `tests/run_service/test_replay.py` replays recorded histories against the new code.

**Connections.** The scheduler starts, signals and cancels workflows. The worker connects to Temporal and asks for
work. The Task Manager asks whether a task's workflow is running. Production uses Temporal's single-process
development server. Its history is in a local file on the data disk, separate from Postgres.

**When it fails.** systemd restarts the server with the same file. A worker that cannot connect at startup exits, and
systemd restarts it. The scheduler tries its starts, signals and cancels again. An unreachable Temporal is not a
reason for the Task Manager to act on a task. Each activity has its own retry rule. Muxxy limits a workflow to 72
hours.

## pi and the harness server

pi is an open coding agent, and Muxxy's default harness. Muxxy's **harness server** runs it inside the sandbox through
pi's SDK, and gives the worker an HTTP API for one run.

**Why Muxxy uses it.** pi can be embedded in another program, so Muxxy can choose its model client, tools and limits.
Muxxy gets typed events from pi and has no terminal output to parse.

**What it adds:**

- **pi** supplies the turn loop, file, search and shell tools, and summaries of long conversations. It takes messages
  while it works.
- **Muxxy's extension** adds a client for the HTTP Gateway and Muxxy's planning and review tools. It also limits which
  shell programs a profile may run. That list guides the agent. The sandbox is the security boundary.
- **The harness server** limits turns and minutes. It loads only its own extension and the run's chosen skills. It
  removes provider keys from its environment, and stops at startup if pi can reach another model provider.
- **Numbered events** let a worker reconnect after the last one it read. Sending the same run again returns the run
  in progress.
- **The model's words** come as `model_text` when each model call returns, before its tools run. The server asks the
  agent, in pi's system prompt, to say in one line what it does next and why. A task's Terminal shows those words, each
  command as typed, and each output as text with the rest folded under its first lines.
- **The model call behind each decision.** Each `model_call` event has the gateway's request ID, the provider, the exact
  model version the provider reported, the engine and model that answered, and the provider's response ID. It also says
  whether the call fell back and when it ended. A failed call has its request ID and time. `review_submitted` and
  `plan_summarized` hold the same fields under `call`, for the call that made them. The worker checks them before it
  stores the event (`call_provenance.py`). A text that does not read as an identifier is stored empty, so these fields
  hold no prompt, answer or error message.
- **What an API serves of a call.** A review round and a plan each carry `provenance`: the call that made it.
  `call_provenance.shown` gives the exact version, the model, the provider, the time, the request ID and whether a
  fallback answered. It is null when the call is not known. A plan's comes from the planning run its version names, so a
  version a person edited has none. The provider's response ID is stored and never served, in these or in an event
  (`call_provenance.served`).

**Connections.** The worker sends the prompt, profile, skills, grant key and messages. The server returns events, usage
and a record of the run. All of it passes through the egress proxy. pi's turns go through the same proxy to the
gateway, and name no engine or model.

**When it fails.** pi does not retry a model call. If a model error ends the run, Muxxy tries the next candidate. If
the worker loses the event stream, Temporal first tries the activity again, and then Muxxy takes the same run up again
([Running a candidate](#running-a-candidate)). Reaching the spend limit can hold the task for budget. Reaching the turn
or time limit ends the run, and no other candidate runs.

## Sandbox and egress proxy

Each run has its own **sandbox**: a Docker container with its own workspace and internal network. One **egress
proxy** controls every sandbox's connections outside that network.

**Why Muxxy uses them.** An agent runs code it has just written, and reads text from issues and repositories that
could try to mislead it. Neither can be trusted with credentials or the host.

**What they add:**

- **Little to steal.** Muxxy gives a sandbox no provider key, GitHub token or Google Cloud permission. It has only the
  run's own temporary access, such as its grant key.
- **No way to publish.** The workspace's Git directory is read-only. Muxxy clones before the run, and commits and
  pushes after it, outside the sandbox.
- **Limits on the container.** It has no Linux capabilities and cannot gain privileges. CPU, memory and processes are
  limited.
- **A short list of places to reach.** The proxy allows named hosts and ports: the gateway, GitHub downloads, package
  registries and Temporal's download site. It refuses the rest, including GitHub's API. Inside an allowed HTTPS
  connection, it cannot tell reading from writing. In production, a host firewall stops sandboxes from reaching the
  gateway and API ports directly.
- **A test database, when turned on.** It is a temporary Postgres for one run, separate from Muxxy's. A profile's
  `services` turns it on (`["postgres"]`) or off (`[]`), from its Database field on Harness profiles; a profile that
  leaves them out, As the deployment there, takes Database beside every run, on Configuration's Advanced
  tab (`sandbox_services`), whose default is the machine's `MH_SANDBOX_SERVICES`. A run reads it once, as it takes
  its lease, and keeps it (`sandbox.services_for`).

**Connections.** The worker manages containers through Docker. It reaches the harness server through the proxy's
control listener, which accepts connections only from the host. The listener binds the proxy's address on its
ordinary network: the one its route out leaves by (`ordinary_address`). The hostname is no guide, since Docker
may start the proxy again on several runs' networks and point the hostname at one of those.

**When they fail.** If a sandbox cannot start, Muxxy takes the same run up again ([Running a
candidate](#running-a-candidate)). If its image isn't on the machine, Muxxy tries the next candidate. By default, the worker checks the proxy and test database every 15 seconds. If one
stops, it ends the run, records why and tries the next candidate, which gets a sandbox of its own. Docker
restarts a stopped proxy by itself: the container runs with `--restart unless-stopped`, set in `start_egress`. Runs
fail only until it is back up. `make down` removes the container, so a stopped local stack stays stopped.
[Deployment](#deployment) says when an update replaces it.

**Disk limit.** A sandbox has no disk quota: Docker's `--storage-opt size` needs xfs with project quotas, and the VM's
disks are ext4. Instead, `run_service/disk_watch.py` measures the run's workspace and reads folders, on the data disk,
and the container's writable layer (Docker's `SizeRw`), on the boot disk. It looks at the same interval as the service
watch. Either one over Disk per run, on Configuration's Advanced tab (`disk_per_run_gb`, 1 to 100 GB), stops the run
through `/cancel`. Its default is `RUN_DISK_LIMIT_GB`, else 10; a bad value there logs a warning and 10 applies, and
one past 100 is held to 100 and logged. A run reads the limit once, as it takes its lease, and keeps it in its
progress, so a save during the run changes nothing for it. The worker removes the container and deletes the run's
folders, and keeps the harness log. The task fails with `DiskLimit`, which is not a next-candidate error, so no other
model starts. Its record gives the use and the limit, and says to make the task write less or raise the setting. A
failed look is logged and tried at the next interval. The check runs at intervals, so a run can go over the limit between two looks.

## Postgres

Postgres is a relational database. It holds the control plane's state: goals, plans, tasks, settings, costs, events
and locks. Production runs it in Docker, with its data on the VM's data disk.

**Why Muxxy uses it.** Several services act on the same work at the same time. They need shared state, changes that
succeed or fail together, and locks.

**What it adds:**

- **Transactions** keep related changes together. Each package has its own schema and migrations.
- **Locks** stop conflicting work. They protect the paths tasks change and each share of a goal's budget. They also let
  one merge run at a time in each repository. A path lock lasts while its task is in flight.
- **Notifications** tell the event service that new events were saved.

**Connections.** The planner, task service, scheduler, event service and worker connect directly. The edge uses their
APIs. Temporal and sandboxes do not use this database. [Data model](#data-model) says which package owns what.

**When it fails.** systemd restarts it with the same data. Failed scheduler passes run again, and activities follow
their retry rules. The event service reconnects, and each open stream then reads what was saved meanwhile. The data
disk has the only live copy. A snapshot is taken each day and kept for 14 days. Losing the disk can lose the changes
since the last one.

## Event service

The event service is Muxxy's own ordered log of what happened, such as a task starting, a run's cost or a merge. It
stores events in Postgres. Current state is in separate tables and is not rebuilt from events.

**Why Muxxy uses it.** People need to see what happened and why. Budgets need a lasting record of spending.

**What it adds:**

- **Checked records.** Each event must match a registered schema. Each event id is stored once. The service does not
  start if a registered version's schema has changed.
- **History and a live view, in one place.** Every event has a position, and a stream can resume from one.
- **The spending record.** Admission and budget checks add up `attempt_finished` events.
- **When to look.** An event tells a service that something changed, so it looks at once. What it does comes from the
  current records, never from the event. A late or repeated event does no harm. A service that lost its connection
  reads on from where it was, and a pass that failed looks at everything again ([Background work](#background-work)).
- **Access rules.** A console user sees events about their own goals and the goals their role reads
  ([Users](#users)). Admins also see some that belong to nobody, and a sysadmin's read of one goal or task sees its
  events, whoever's it is.

**Connections.** The planner, task service, scheduler and worker send and read events. The worker also forwards
selected harness events. The console reads history and the live stream through the edge. In the planner and the task
service one follower reads the live stream for the whole service (`Follower`, `events/following.py`).

**When it fails.** Most events wait in the sender's memory, and the sender keeps trying. New events are dropped when
10,000 are waiting, and waiting events can be lost if the process ends. A drop is logged as an error. `run_prompt` and
`attempt_finished` events do not use that queue. They must be stored before their activity can succeed.

Muxxy reports its own trouble with events on System health:

- **Lost events:** once a sender that lost events sends again, it logs one error that says how many it lost, of which
  types, and from when to when.
- **A stream that cannot be read:** the follower connects again after a second and says nothing on System health,
  since the event service restarts at every deploy. Once it has not heard the stream for 30 seconds, its pass fails and
  is logged, and it connects every 15 seconds until it hears the stream again. From the loss until then, passes run on
  their timers, and answers kept until an event are built again for each request.
- **Whether events arrive:** the stream sends a line at least every 5 seconds, so a service hears it with no event to
  send. `following.hears()` says whether its follower heard the stream in the last 30 seconds. The Health page, System
  health's decisions and the email alert all read the planner's answer.

## GitHub

GitHub is Muxxy's code host. It holds repositories, branches, pull requests and checks.

**Why Muxxy uses it.** Teams already review, test and deploy there. Muxxy uses each repository's own checks and
protections.

**What it adds:**

- **Limited access.** A GitHub App token covers one repository, with only the permissions that call needs. A goal can
  act as its operator through their GitHub connection. That token is broader, and Muxxy stores it encrypted.
- **Review and checks in the usual place.** Muxxy opens pull requests, posts reviews, reads checks and reruns failed
  jobs within limits.
- **How each check ended.** The code host says it in Muxxy's terms (`CheckRun`): passed, failed (one of its own
  steps failed) or stopped (it did not finish). A stopped check says why: its time limit, a newer run that replaced
  it, a cancel, a lost runner, a stale run, a run that never started, one that waits for a person on GitHub, or, for
  a commit status, an error the system that posts it reported. It gives GitHub's own words for the stop, and the
  limit when the limit stopped it. The adapter reads these from the check's conclusion and what GitHub wrote on the
  job (its annotations, `GitHub._endings`). A newer run that replaces a workflow run says so on its first job only,
  so the other canceled jobs of that run read as replaced too. No code outside `code_hosts/` reads a conclusion
  (`tests/test_check_endings.py`).
- **GitHub's notes on a job.** For a GitHub Actions job that did not pass, the adapter reads every page of its
  annotations, up to ten pages of 100 (`NOTES_PAGES_MOST`). The job's steps may write notes of their own first, so
  GitHub's note may be on a later page. The adapter keeps a read that found GitHub's own note. A read that found
  none stands for 20 seconds (`NO_NOTES_SECONDS`), under the 30-second pause of the waits for checks. So each read
  of a wait reads the job again, and sees a note GitHub writes late. The adapter also keeps a read the ten-page bound
  cut short.
- **Commit statuses.** A commit status passes on `success` and fails on `failure`. It stops on `error`
  (`ERRORED`), and its description gives the reason. It has no Actions run, so nothing starts it again, and
  `failures.of_check` asks a person (`check_stopped`).
- **Which checks stand.** GitHub lists the check runs of every workflow run on a commit, and leaves out only the
  older attempts of one run. A pull request closed and reopened starts its workflows as new runs, and the commit
  keeps the old ones too. So the adapter leaves out the check runs of a workflow run that a newer run of the same
  workflow took the place of: one started by the same event for the same branch or tag (`GitHub._standing`). Newer is
  the higher `run_number`. A run of the same workflow from another event, such as a push beside a pull request, stands
  beside it, as on GitHub's merge box. So does a run for another branch or tag, such as a tag pushed on the commit. The
  adapter reads the commit's workflow runs (`CodeHost.workflow_runs`) only when two GitHub Actions check runs share a
  name and come from different runs. It keeps what it read until a check of a run it has not seen shows. Every reader
  of a commit's checks gets this: the run's wait, the Task Manager, the sweep, base repair and the Checks tab.
- **One access for Muxxy's own repo.** A Muxxy dev's goal reads and writes Muxxy's own repo through the GitHub App,
  and never with the dev's own token. A change a sysadmin approved merges with the sysadmin's own connection
  ([Accounts, GitHub access and keys](#accounts-github-access-and-keys)). The App needs every permission the code asks
  for, workflow files and issues included. System health names one the App lacks before a task meets it.
- **Merges tied to one commit.** After a clean review, Muxxy merges only the commit that was reviewed. A merge asked
  for directly uses the latest commit. If the base branch has changed, Muxxy brings it in and waits for the checks
  again. It also reviews again unless the diff is the same.

**Connections.** The worker does the Git work, outside the sandbox. The planner and Task Manager read pull requests,
and an operator can add a line comment through the planner. Muxxy polls GitHub and receives no webhooks.

**When it fails.** Calls that are safe to repeat are retried, and then Temporal may retry the activity. Publishing
and merging first look for work that already succeeded. If GitHub rejects an operator's connection, Muxxy asks them to
connect again. It never uses the App in its place. A failed clone or first push fails the task.

## Issue trackers

An issue tracker holds a goal's work. Muxxy supports GitHub Issues, Jira Cloud and its own tracker. The tracker and
the code host are separate: a Jira issue can become a GitHub pull request.

**Why Muxxy uses them.** Teams already plan their work there. Muxxy's own tracker keeps the issues it makes for itself,
and works for a goal with no outside tracker.

**What they add.** The same planner code works with all three, through the `Tracker` protocol. It reads issues and
creates planned ones. In Jira and Muxxy's tracker, it also updates status, links pull requests and adds comments.
GitHub closes an issue through the pull request's `Closes` line.

**Stuck follow-ups.** A follow-up issue Muxxy filed (a `follow-ups:` row in `planner.filing`) can stay before its
project's pick-up status when the move failed or a person moved it back. `planner/stuck_follow_ups.py` lists the open
ones that are outside that status, skipping a project with no pick-up status, at `GET /v1/trackers/stuck-follow-ups`.
Two sends act on one issue: move it to the pick-up status (`filings.move`) or close it as not to be done
(`close_unplanned`). A tracker refusal comes back with its reason. Nothing on this page moves until a person presses
a button on the console's Stuck follow-ups page, which the Issue trackers configuration links to. A press records
what became of the move on the retry list, as every move does: one that moved leaves Needs you at once, and
`filings.recheck` tries one the tracker refused again, which Needs you lists while the tracker refuses it.

While a task works, `planner/tracker_progress.py` tells its Jira issue each change once, keyed on the issue's saved
progress. Started, a pull request opened, in review, done, failed and canceled each post one comment. A comment names
the task's branch and its pull request once it has them. The first sweep after a task's pull request opens links it
(`link_pull_request`) and comments once, "A pull request is open: <address>. Muxxy is reviewing it.", with the issue
left In Progress. This holds whether Muxxy merges the pull request or a person is needed, and the saved progress
records the pull request so it goes out once. A new pull request after the task starts over is told again. Each write
links the branch (`link_branch`) and the pull request, at every level of autonomy.

`WithOwn` (`trackers/router.py`) sends progress comments, status changes and pull request links only to a tracker
that writes progress, so GitHub shows those itself. `comment(ref, body, progress=False)` posts a comment that is not
progress on any tracker, and `post` returns whether a comment was sent. `planner/tracker_replies.py` uses both to tell
a goal's open issues that have not started why. It posts once for each kind of hold on an issue, whatever a new try
changes in the reason, and once for each reason an issue was refused for. It saves the kind (`replied_hold`) and the
reason, with a `[posted]` mark, only after the tracker took the comment. A reason saved without the mark by an older version was skipped on GitHub, so the next sweep posts it
once if it still applies, and saves it with the mark.

A cancel that closes a goal's issues (`planner/cancel_issues.py`) does the same: the comment that says why goes with
`progress=False`, so it reaches GitHub under `WithOwn`. The issue is closed and saved as closed only after the tracker
took the comment. A skipped or failed comment leaves the issue open and names it in the answer's `errors`.

Closing is a decision on the issue, so `WithOwn` sends a `done` status to the issue's own tracker, GitHub included.
Other statuses and progress comments stay skipped on GitHub. `tracker_progress` and `epics` save an update as made
only when the tracker took it: a status, link or comment that was skipped is not saved, and an epic is closed on
GitHub when its goal is met.

A split follows the same rule. The comment that explains it is not progress, so `splits.announce` and `close_done` post it
with `progress=False` and it reaches GitHub. The replaced issue's `done` status reaches GitHub too. `close_done` counts an
issue as closed only when the status and the comment were both taken. One that was skipped or failed stays open, and the
next sweep tries again.

**Connections.** GitHub access uses the App or the goal's operator. Jira uses one account for the whole deployment.
Muxxy's tracker is stored in Postgres. A goal keeps the tracker it was created with.

**When they fail.** A failed read is recorded on the goal, which cannot be met in that sweep. The next sweep tries
again. Muxxy records each planned issue after creating it. If approval is interrupted, trying again skips the issues
already recorded. A crash before Muxxy records an issue can leave a duplicate. So can a lost response after it posts a
comment.

**Left-out issues.** When a plan is approved, Muxxy comments once on each issue the plan leaves out
(`planner/left_out.py`). The comment names the goal and gives the plan's reason. It says what the issue waits on when
the plan names one. An issue held for a person or a repo stays the goal's and gets no such comment. An approval asked
again tells no issue twice. A tracker that refuses the comment is logged, and the approval stands.

### Who an issue is assigned to

Muxxy picks one person for a goal: the one named in the goal's tracker settings, else the goal's owner as that tracker
knows them, else no one (`planner/assignees.py`, `person_for`). The owner is never guessed from an email. In Jira it is
the account they saved in Settings. On GitHub it is the login they connected. In Muxxy's own tracker it is the email
they sign in with.

GitHub's list of people (`trackers/github.py`, `people`) holds logins and no emails, so the planner cannot match the
goal's owner by email there. With no assignee named and no connected login, a GitHub issue stays unassigned.

An issue created from a plan or a split, or for a goal's own work (a base fix, a raised time limit), gets this person
as soon as the issue builder has created it and moved it to its pick-up status (`assign_new`). A part created by a
split gets the goal's resolved assignee. It does not copy the parent issue's assignee, so the two differ when someone
assigned the parent by hand. An issue a goal takes in is assigned when its task starts, only if it has no assignee
(`assign_started`). An issue that already has one keeps it. That includes an issue assigned to Muxxy's own Jira account:
Muxxy keeps that assignee and assigns no one else.

A split issue's own task never starts, because its parts run in its place. So Muxxy assigns the original to the same
person as its parts, if it has no assignee, right after the split creates the parts (`assign_original`). Before the
sweep closes an original whose parts are all done, it assigns it the same way if it is still unassigned, which covers
splits made earlier. An original that has an assignee keeps it.

A person the tracker refuses never stops the work. The issue is still created, and an `issue_not_assigned` event names
the issue, the person and what to do.

## Edge and sign-in

The edge is the only way into Muxxy for users. It runs on Cloud Run, serves the console, and forwards API requests to
the services on the private VM. Firebase Hosting gives it a web address. Its container runs as a non-root user (UID 10001) that can read the app and writes nothing.

The console's home is `https://<console_next_site>.web.app`, which is muxxy.web.app. The platform stack holds every
console site as a `google_firebase_hosting_site`, and `deploy/platform_guard.py` refuses a plan that deletes or
replaces one. The release stack says what each site serves. The home site sends every path to the edge.
`console_site`, `console_home_site` and each of `console_redirect_sites` answer every path with a 301 to the home
address, path and query kept, so old links and bookmarks still work. Only one address serves the console, because a
browser keeps a sign-in session for one address. `MH_CONSOLE_ORIGIN` lists the home address and `console_home_site`'s,
so a page opened before the move can still save. A new site name must be a free `<name>.web.app`, and the Google
sign-in web client must list it as an authorized JavaScript origin (`deploy/README.md`).

**Why Muxxy uses them.** The VM has no public address. The edge checks who is asking before a request reaches the VM.

**What they add:**

- **Sign-in.** Users sign in with Google. The edge checks Google's token and Muxxy's user list, then starts a 36-hour
  session. It checks the user's access on every API request. After an admin invites someone, changes a role or
  removes access, the next request on that edge waits for a fresh list. Other instances check on the first
  request after ten seconds. Concurrent requests can use the previous list during a routine refresh.
  If a read fails, the edge keeps the last list it read, even after an edit, and retries after ten seconds.
- **Trusted identity.** The edge adds the user, their role and a service key to each request. The browser never gets
  that key. A change must come from the console's own address, and some actions need an admin.
- **Live events.** The stream connects straight to Cloud Run, because Firebase Hosting ends a request after 60 seconds.
  It uses a ticket that works only for the stream and expires in five minutes.
- **Conversations.** A conversation with Muxxy is a WebSocket, which connects straight to Cloud Run too, with a
  ticket that works only for it ([Talk with Muxxy](#talk-with-muxxy)).
- **Connected apps.** An AI app such as Claude Code calls Muxxy's tools at `/mcp` (`edge/connect_mcp.py`): it lists
  the user's repos and goals and creates goals (`edge/connect_goals.py`), and it reads, changes, plans again and
  approves a goal's plan (`edge/connect_plans.py`). It also shows where each of a goal's tasks stands, as the goal's
  Board has it (`edge/connect_progress.py`). It merges a task's pull request only where Needs you offers that Merge
  and the user saved Assertive or YOLO (`edge/connect_merge.py`). Each of these tools reaches only a goal the user owns. Each change
  names the plan version the user read, and the planner refuses it when a newer one exists (`planner/plans.py`
  `NotNewest`). An app works in the autonomy the user saved for new goals, and that is the most it may use
  (`edge/connect_tools.py` `reaches`). So it creates or approves a goal that merges itself only for a user who saved
  Assertive or YOLO. The goal's budget must still stop its work. The
  app signs in with OAuth (`edge/connect_oauth.py`). The user presses Allow on the console's `/connect` page, which
  needs their session. The app gets an access token that works for an hour and opens only `/mcp`, and a refresh token
  that changes on each use. The edge signs each value with a key made for its kind from `MH_SESSION_KEY`
  (`edge/connect_tokens.py`). The planner keeps each connection in `planner.app_connection`
  (`planner/connections.py`), with hashes and no token. The edge asks it on every call, so Disconnect in Settings
  works at once. The edge names the app to the planner (`inbound.FROM_APP`), so the history marks each goal, plan
  edit and approval made through it with the name it gave (`work.from_app`). The limits on what an app may do are in [the spec](specs/connect-apps.md).
- **Logs for admins.** `GET /v1/admin/logs` reads the services' and the edge's logs from Cloud Logging
  (`edge/logs.py`), 500 entries a page, newest first. Google allows 60 reads a minute for each project, so the Logs
  page reads an older page only when someone scrolls to it, and Follow reads only the newest page. An older page is
  read with its token and the filter and start of the first read. When Google returns a token and no entries, one
  request reads up to five pages. When the limit is reached, the edge answers 409, which the console does not repeat.

**Request measurements.** `edge/measurements.py` writes one JSON line to stdout when an HTTP answer starts or an
error prevents it. A stream counts once, when it opens. The `mh_measurement=edge_request` label lets Cloud Logging
show these records without exposing other stdout lines. The hourly warnings still use the same timer and setting.
`edge/read_routes.py` gives each `GET /v1/` read a route template for both logs. Unknown reads and reads past the route limit
share `/v1/{other}` (`overflow=true`). They count only for diagnostics.

For the [System Health trial](specs/system-health-freshness.md#edge-coverage), match `edge_request` version 1
to Cloud Run by revision, `request_id` (the Cloud Trace ID) and `span_id` where available. A missing or ambiguous
match leaves a gap. Use `observation_id` to remove duplicates and `source_sequence` to order ties within one
`source_id`. `occurred_at` gives the UTC time of the response start or failure. `duration_ns` gives the elapsed time
on a monotonic clock. A failed request without a response has a null status. Only the planner knows which
`X-MH-Observation-ID` it received from `GET /health`. A public request to that path cannot prove coverage.
The optional `errors` field lists defect signatures for this request, without log messages.
The edge uses the same ID for the measurement and the operation in the problem event.
If both arrive, the planner counts the failure once.

**Connections.** The edge calls the planner, task service, event service and scheduler over a private network.

**When they fail.** The edge waits about 20 seconds for a restarting service. It tries again if the request never
reached the service or is safe to repeat. A service that stops gives open requests 5 seconds, then answers each still
running with a 503 marked `X-MH-Restarting` (`inbound.answered_at_stop`). A connected app's tool sends each change once
(`retrying.ONCE`), and tells the app to look when no answer came. The console marks a change that saves
nothing, such as a draft, with `X-MH-Repeatable: 1`. The edge sends a read or a marked change that a restart cut
short again once the service is back. One that timed out it sends once, since each try can pay for a model call.
Otherwise, it asks the user to check before trying again. If the planner is
down, the edge uses its last user list. With no list, it lets nobody in. Work on the VM continues without the edge.

## Console

The console is Muxxy's web app. People use it to create goals, approve plans, follow work, make decisions and change
settings. It is built with React and TypeScript, and the edge serves it.

**Why Muxxy uses it.** A person can run Muxxy and see its reasons in a browser.

**What it adds.** One list, `GET /v1/needs`, says what needs the operator, and each item has an action. Live events keep
pages up to date. The console uses the REST API that other callers use.

**Live region.** The app shell draws one polite live region (`console/src/components/Announcer.tsx`, `role="status"`).
It compares each reading of the needs list (`features/overview/needsYou.ts`), the tasks and the goals (`useData`, read
again when the stream says they changed) with the last. It says a new need by its `what`, a task that ended by its status
label (`components/status.ts`) and a goal that was met. The first reading after sign-in says nothing. It decides nothing
about needs and has no timer.

**Skip link and page focus.** The app shell starts with a "Skip to main content" link (`console/src/components/SkipLink.tsx`),
first in the tab order and hidden until it has focus. It moves focus to `AppShell.Main`. `RouteFocus`
(`components/RouteFocus.tsx`) moves focus to the new page's `h1` when the path changes, and waits for an `h1` that
appears after the page's data loads. The first load moves no focus.

**Connections.** Every request goes through the edge. The browser never connects to Temporal, Postgres, a tracker or a
sandbox, and holds no service key.

**When a session ends.** The console closes the event stream and asks the person to sign in again. It keeps the
page address. After sign-in the page opens again with an empty store and a new stream. If the goal belongs to
someone else, the page says "No such goal".

**When it fails.** It tries an API request up to four times, and repeats a change only after a 503 the edge marks with `X-MH-Not-Sent: 1`. If it cannot
tell whether a change worked, it says so and asks the user to check. A dropped stream resumes from the last event.
Closing the browser stops nothing.

**Brand.** The browser tab, the header, the footer and the web app manifest name the console Muxxy. `npm run brand`
(`console/scripts/build-brand.mjs`) builds the shipped artwork from `console/brand/source/`: the symbol, the
horizontal lockup and the splash's name and tagline in `console/src/brand/`, and the browser icons and
`site.webmanifest` in `console/public/`. It optimizes at path precision 2 and never redraws or recolors. It fails when
the symbol reaches 40,000 bytes, the lockup 120,000 or a splash file 60,000, and when a file loses its title or a fill
leaves the brand's colors. The output is committed and the build is deterministic, so CI and the sandbox's checks run
it and fail on any diff. The header shows the lockup 53 pixels tall (`brand/sizes.ts`), or the symbol alone on a
phone, and links to the Overview. Every page, sign-in included, ends with a footer (`components/Footer.tsx`) holding
the lockup, the tagline, the version and deployed commit, and links to GitHub, Privacy and Terms. The tagline, "The
Open Meta-Harness for Converting Ideas to Deployed Code, at Scale", is the one place the console says
"meta-harness". `tests/outbound/test_product_name.py` fails any other console or service string that says it.

**Splash.** The sign-in screen and the Help page open with the animated octopus (`brand/Splash.tsx`,
`brand/octopus.ts`). Its arms move, then settle into a slow sway as the name and the tagline appear. One field of
motion moves every point of the paths along each arm's centerline, so the color layers stay in register and the
drawing at rest is the symbol. Its eyes follow the pointer, and a click near it swipes an arm or makes it ink. It
plays each time its screen opens, and draws only while it is on screen and its tab is showing. With reduced motion on,
nothing moves. The sign-in card works from the first paint. The living octopus is one module, `brand/alive.ts`, which
the splash and a [celebration](#milestones-and-notices) share, and every moving part of the brand asks
`brand/motion.ts` whether the system wants reduced motion.

**Where a task stands.** One table in `src/meta_harness/shown.py` gives each task a stage from its status and
whether it has a pull request. Queued is `queued` or `blocked` with no pull request. Running is `running` or
`taken_over` with none. In review is any of those with a pull request, open or merged, and `ready`. Done is `closed`,
and Stopped is `failed`, `canceled` or `review_unresolved`. A fix round stays In review. `shown.working` says a model
works on the task now: it runs, holds for nothing, and its kind is no wait (`WAITING_KINDS`). The Task API serves both
on each task, with `clearable`, and filters by `stage`; the SQL is built from the same table. The goal Board's columns,
its cards' Working line (`at_work`), the Tasks page's tabs and the sysadmin's running
counts all read the stage. The status a page shows comes from the same module (`shown.of_task`, served as `shown`). A
change that waits for an approval shows Waits for a person's approval and one its approver sent back shows Sent back,
whatever its stored status. The stored status is the run workflow's state, and the scheduler, the supervisor and the run
service read it. `tests/test_shown.py` fails a status with no stage, a kind the workflow writes that is neither working
nor waiting, and a page that reads a task's status as `running` to place it.

**One row for a task, one for a goal.** Every page shows a task the same way, so one function builds its row from its
stored record: `rows` in `tasks/service.py` adds its hold, its standing with its moves, its stage, its run times and
whether it can be cleared. `GET /v1/tasks` and `GET /v1/tasks/{id}` both serve that row. The task's own read adds
`retry`, which only its page shows. `GET /v1/tasks` takes `sort` (`title`, `status`, `why_waiting`, `repo`,
`pull_request`, `running_time` or `last_updated`) and `descending`. The sort covers every task the filters match and
runs before the page is taken, so the page holds the first rows of the whole sorted list; a name outside that list is a
422. `sorting.py` turns the table of names and their SQL (`SORTS` in `tasks/store.py`) into an `ORDER BY`: a task with
nothing to sort by goes last in both directions, and tasks that tie go newest change first, then by id. `status` orders
by the stage's place in `shown.STAGES` (`shown.stage_place_sql`, from the table the stage filter reads), then the stored
status. `why_waiting` puts blocked tasks first, then queued tasks by the kind of their hold. Run times live in the event
service, so `running_time` orders the matching ids in the route: it reads every visible task's run times once and keeps
them until a run ends (`run_times.Kept`, as `planner/goal_costs.py` keeps each goal's cost), counts a run going now up to
the read, and puts a task that has not run last. Only the page's tasks get a full row, and any other sort reads run
events for that page alone. With no `sort`, the order is priority, then oldest first, as before. A person's send on a task answers with the row as it then stands: cancel, retry,
restart, merge, clear, a budget answer, a count of attempts, a review claimed, released, decided or sent on, a
dismissed finding and an approved workflow change. `rows` in `planner/service.py` builds a goal's row: its standing,
its cost, its moves, the stage it is in and how it ended (`goal_types.give`). `goal_types` works the stage out from
the goal's status and plan, in place of the stored column. `GET /v1/goals` and `GET /v1/goals/{id}` both serve it,
and a goal read alone reads only its own open tasks for its standing. `tests/tasks/test_task_rows.py` and
`tests/planner/test_goal_rows.py` fail a field one route serves and the other lacks.

**When an issue is Done.** A goal's Board, progress bar, count of finished issues and split issues all use one
rule, served as each issue's column (`finished` in `planner/board.py`). An issue with a task is Done only when the task
has ended as done. After its pull request merges, the task stays In review while it waits for the merge commit's checks
or fixes them. An issue is in Needs attention only when `GET /v1/needs` asks about it, by its ref or its task. Its card
shows that need's button (`needOf` in `GoalBoard.tsx`). A task that failed, or an issue the goal set aside, with no need,
is in Stopped. A task someone canceled, the goal's Cancel included, is in Canceled, the seventh column after Stopped.
A task canceled because its issue closed elsewhere stays in Done. Stopped and Canceled show only when they have a
card, so the Board fits its columns in one row on a laptop. An issue with no task is Done when it is closed or its pull request
has merged. A card offers no Fix with AI once its pull request has merged. Nor does an issue no plan decided on: the
issue builder completes it itself (`board.fix_offer`). A task Muxxy holds for its repo's time limit for a check
(`actions.held_by_muxxy`) sits in In review, as work an outside system holds does, with the Task Manager's sentence. A
card shows its line under its status only when `says_shown` is true: checks failed, a check stopped, a held task, or a
wait on an issue that needs you. The card's checks badge knows `stopped` and `replaced`, both gray. `pull_request_view`
(`planner/progress.py`) passes `replaced` through, with the newer commit in `head`.

**A split issue** stands where its parts do (`split_column` in `planner/board.py`). It is Done once every part is
done, in Needs attention while a part needs a person, Stopped when a part stopped and none is running or in review,
Running while a part runs, In review while a part is in review, and Queued while its parts that are left only wait. In a paused goal its line says those parts are
paused with the goal, and a task that holds for the pause is Queued, never Running. A paused goal's Board names its
Running column Paused: it holds only runs finishing their step. Every unfinished card in a paused goal is labeled
Paused, or Pausing while its run finishes its step (`shown_of` in `planner/board.py`). The Board draws no card for it, and its parts' cards name what needs you and offer that part's
need (`need_ref`). The Table rows offer Undo split while none of its parts is at work ([Sizing and splitting
issues](#sizing-and-splitting-issues)). The progress figure counts the parts and leaves the split issue out.

**An issue with no task.** `issue_standing.of` (`planner/issue_standing.py`) says what moves an open issue with no task
next, from the records alone. Its answer is a `Standing`: who or what moves the issue (`MOVERS`), the line its card and
its Graph node show, and the sentence its panel shows. It also names what a page may link: the need, the outside
system, the planning run and the issues it waits on.

| Mover | What moves the issue | Its column |
|---|---|---|
| `planning` | A planning run decides on it: the goal's own, or its intake, open or due. | Running |
| `muxxy` | Muxxy tries again itself to split it, while a try is left. | Running |
| `person` | A person's answer to the need it names. | Needs attention once `GET /v1/needs` asks about it, else Queued |
| `start` | The planner's next sweep gives it its task. | Queued |
| `issues` | The issues it waits on. | Queued |
| `outside` | A system outside Muxxy. | Queued |
| `build` | Build this plan, in a goal that only planned. | Queued |
| `goal` | Its goal, which is paused, stalled, out of budget or reviewing its document. | Queued |
| `nobody` | Nothing in the records. The stuck check finds it. | Stopped |

An issue being planned is in Running because its planning run's own card is there. Only an issue whose task waits to
start reads "Queued: waiting for its turn". A closed issue has no standing, and neither has one its goal goes on
without or one whose parts do its work (`issue_standing.open_work`). `issue_standing.read` reads what a goal's planning
waits on and which run has which issues, and `with_tries` marks each held issue Muxxy tries again itself.
`progress.issues_progress` puts the standing on the issue's row. `board.place` reads it for the column, the line, the
status and the panel, and takes it off the row, so no page is served it. The needs (`actions.lifts_itself`), the stuck
check (`stuck.still`), the goal's line (`goal_standing.of_goal`), a goal's updates (`updates.stage`) and the
MCP's progress read the same answer. `tests/planner/test_issue_standing.py` checks that they agree for every kind of
hold, and fails a new file that reads what holds an issue.

**What an issue's box is.** One function in `planner/board.py` (`opens`) serves each issue two fields. `card` is false for
a split issue whose parts run in its place (`split_in_place`), and true otherwise. `opens` says what its box opens, and
`to` is the console path it goes to, or null when it opens the panel (`page_of`). The Board, the Table and the apps
read `to` and hold no rule of their own. The kinds are: a `task` (`task_id`) for an issue with a build, the `parts` of
a split issue (each with its `ref`, its `task_id` and its own `to`), or `waiting` for any other issue. An issue
planned again after a build has a link with no task, and it still opens its build (`membership.builds`). A `waiting`
one has what its standing names: `said` (its sentence), `run` (the newest planning run that planned it or is planning
it, from `plans.runs`), `waits_for` (the open issues it waits on) and `need_key` (the need that moves it, whose shared
button the panel draws). With a `run` it goes to `/tasks/<run>?issue=<ref>`, the ref encoded whole, from the second
the run starts until the issue has a build. The Board draws no card
for an issue whose `card` is false, so no column and no "N of M tasks done" counts it. Its parts keep their "Split from"
line. The Table lists it as split into its parts.

**The goal's own tasks.** A task of the goal that no issue holds (a document's review, a planning run, a plan's review)
has no issue, so it would have no card. `GET /v1/goals/{id}/issues` serves these beside the issues as `own_tasks`: the
goal's tasks, less those an issue's card shows and those whose issue left the goal (`membership.current`). Each is
placed by the same rules as an issue (`board.own_link`, then `place`), with `ref` `task:<id>` and a `stage`: Review,
Improve or Plan (`board.own_stage`). The Work tab draws each on the Board and the Table, opening its task. It
says "No issues yet" only when the goal has no task of any kind. A planning run, and the review of its plan, gets a card
only when the run was given no issue, or an issue the goal has no link for yet (`board.own_tasks`): every other run
shows on the page of each issue it was given. A link the goal had counts, so a run's card does not come back when its
issue is split or left out. The Spend tab lists every task of the goal, these runs too.

**An issue's plan and its build on one page.** A task's page shows the issue's planning runs and its build as lanes,
oldest first: the Planner's, then the Builder's, and again when the issue is planned after a build.
`GET /v1/goals/{id}/lanes` (`planner/lanes.py`) answers the runs and the build for `issue=<ref>` or `run=<task id>`.
The page reads it in `console/src/features/tasks/useIssuePage.ts` and follows the task in the last lane: the status,
the banners, the moves and the steering are that task's, and the pull request, the checks, the reviews and the spend
are the build's. `lanes.ts` places each task's steps, cutting a build made over where each later planning run starts.
`useTaskLog.ts` keeps each task's events apart, and reads a task that joins an open page whole. The page is the same
from the run's address and from the build's, and every link and tab on it keeps `issue` (`taskAddress.ts`). A task
with no goal, or with no planning run on record, draws as one task.

**Issues another goal took.** An issue has one `planner.issue_link` row, so a new goal that takes an ended goal's issue
deletes the old row. `store.move_link` is the one place that does it, for another goal's link: it deletes the link and
writes `planner.issue_moved` (`goal_id` that lost it, `ref`, `title`, `repo`, `moved_at`) in one transaction. A second
move updates `moved_at`. The table does not store the new goal. `GET /v1/goals/{id}/issues` answers `moved`: each such
issue's `ref`, `title`, `moved_at` and `holder`, newest first. `holder` is read from `issue_link` each time through
`store.holding(..., ended=True)`: the goal's `id` and `title`, with `system_health` and `another` set for a System
health goal or another person's goal the reader may not see, or null when no goal has the issue. An issue the goal
holds again is left out. Migration 0136 fills the table from `issue_joined` events whose issue another goal has now.

**The Repos page** (`console/src/features/repos`) lists each repo with a running goal or a registry entry, a failing
base first. Its Health tab reads `GET /v1/repos/health` (`planner/repo_health.py`): whether the base's newest
checked commit passes on the code host and in the sandbox, the fix task for a failing base, how long the checks
usually take, the checks rerun in the last seven days, the repo's goals, tasks and pull requests, and the last change
that went live. It counts the reruns from each `remedy_applied` event's `checks`, or from an older event's words.
A base is passing, failing or stopped: stopped when every code-host check that did not pass stopped where the code
is not to blame. The Health tab lists stopped checks apart, in gray, each with the sentence the Checks tab gives
a pull request's stopped check (`said.stopped_line_of`). Which checks failed and which stopped is
`base_repair.failed_and_stopped`, the rule the need's sentence (`actions.base_said`) reads too. So a stop at a time
limit of twice its usual time or more counts as failed on both. Repo health offers a stopped base no fix.
The last deploy is running, passed, failed or stopped. A stopped deploy ended before it finished, which is no failure
of the change. A check's usual time is its newest passing run's, as the wait for a pull request's checks reads it
(`CodeHost.usual_seconds`). The check names it shows are `CodeHost.check_names`, which a run's and a plan's prompts read
too. The answer is kept by who may see it (`kept.py`) and dropped when an event changes a repo's base or checks. The checks are read from the code host when a page asks and the last read is a minute old, or a change to the repo's checks dropped it. The page is served the last read with `renewing`, and the console reads it again a moment later. So a page waits on the code host only for a repo not read since the planner started, and an unreachable code host leaves the last read in place for ten minutes. With no page open, nothing reads it. The Activity tab
opens with the pull requests Muxxy has merged, in every repo and all time (`GET /v1/activity/merged?tz=`,
`activity.merged`). It shows the total and a chart of the merges in each bucket from the first merge to today, dated
in the viewer's zone. The bucket follows the span: a day up to 90 days, a week up to two years and a month after that
(`series.bucket_for`). The buckets are the Performance page's (`series.buckets`), and `series.span_of` picks them and
sums each day's count into its bucket, as for the sysadmin's User activity. The count comes from the tasks'
`pull_request_merged` events, through `activity.merged_by_day`. The year's days count merges with the same function.
So the read asks for merge events alone and never calls the code host. The planner keeps its answer by zone, day and
who may see it until a `task` change. All repos draws one series, their sum. By repo draws one series per repo, whose
legend chip hides it, and the total and the trend count only the repos shown. Trend only leaves the trend line, the
average and the median. Under it the tab shows one calendar year at a time (the `year` in its address, the current one by default, with arrows to step back and forward) and draws each repo with activity in that year from `GET /v1/activity?year=&tz=` as a grid of January 1 to December 31 (a column for each week from Sunday, up to 53, and days after today left empty), shaded in four greens by
the day's count against the repo's busiest day. A popup lists the day's pushes, pull requests opened, merged and closed,
code reviews and goals met, from Muxxy's own task and event records; days follow the `tz` the console sends (UTC without
it, 422 for an unknown zone or a year before 2000 or after this one). An event counts in the year it is dated in, from any task with a pull request created by that year's end, and a repo shows in a year with any of the six counts, whether or not it is in the registry: tasks are read as the request's work, so a user sees their own and a sysadmin sees every user's and Muxxy's own work. Both reads take `mine=true`, which keeps only the tasks of goals the asker owns (`owners.owned_tasks`, so Muxxy's own work is left out); the console's Only mine checkbox, shown to a sysadmin above the chart, sets it, and the kept answers add `mine` and the asker's email to their keys. With no `year` the planner answers the current one in the viewer's zone, so a console from before the year still draws a grid from its `days`, the days of the year so far. The answer gives `year` and `first_year`, the year of the oldest task with a pull request, which ends the arrows. It is kept (`kept.py`) by year, zone and who may see it: this year's until a `task` or `goal` change, an earlier year's for an hour. Each repo carries the `total` of its pull requests with activity in the year and its `days`, and the Settings tab holds the repositories' configuration.
The sidebar counts the repos whose base fails, and leaves out a stopped one. New goal and a goal's fields show the
same base marker beside each repo (`RepoMarker.tsx`). For a stopped base it says how many checks stopped on the
default branch, in gray with a stop icon.

### Accessibility checks and what they leave out

Two automated checks cover accessibility. The page tests (`console/src/*.test.tsx`) run `axe-core` in jsdom on each
route in both themes. The browser test (`console/e2e/accessibility.e2e.ts`, run with `npm run test:browser`) opens each
route in Chromium over the fake world in `console/e2e/world.ts`, which `page.route` serves for `/v1`. It checks that
the skip link is first in the tab order, tabs through every focusable element and fails when the header, an open menu
or a dialog covers the focused element (2.4.11 Focus Not Obscured), and runs `axe` for `color-contrast` and
`target-size` in both themes, the two rules jsdom cannot measure. It stays out of `npm test` because the sandbox image
has no browser. CI runs it after `npx playwright install chromium`.

A person checks these WCAG 2.2 AA criteria before work that changes the console ships. Neither check covers them:

- 1.2.4 Captions (Live) and 1.2.5 Audio Description: the console has no media, so confirm that is still so.
- 1.3.4 Orientation and 1.4.10 Reflow: use the console at 320 pixels wide and in both orientations.
- 1.4.4 Resize Text and 1.4.12 Text Spacing: zoom to 200 percent and apply the text-spacing bookmarklet.
- 1.4.5 Images of Text and 1.4.11 Non-text Contrast: look at icons, chart marks and control borders.
- 1.4.13 Content on Hover or Focus: hover and focus tooltips and popovers, which must be dismissible and persistent.
- 2.1.1 Keyboard and 2.1.2 No Keyboard Trap: use every feature by keyboard alone, including drag and resize handles.
- 2.4.3 Focus Order and 2.4.7 Focus Visible: confirm the order makes sense and the ring is visible on every control.
- 2.4.5 Multiple Ways and 2.4.6 Headings and Labels: confirm the labels describe their purpose.
- 2.5.1 Pointer Gestures, 2.5.2 Pointer Cancellation and 2.5.7 Dragging Movements: each drag has a single-pointer option.
- 2.5.3 Label in Name: the visible text of a control is in its accessible name.
- 3.2.1 On Focus, 3.2.2 On Input and 3.2.6 Consistent Help: nothing changes context unasked and help stays in one place.
- 3.3.1 to 3.3.4 and 3.3.7 to 3.3.8: errors are named and explained, forms are not retyped, and sign-in has no cognitive test.
- 4.1.3 Status Messages: use a screen reader to confirm a notification or a result is announced.

## Google Cloud

Google Cloud hosts Muxxy. One Compute Engine VM runs the services, Temporal, Postgres, the HTTP Gateway, Redis and the
sandboxes. Cloud Run runs the edge. Terraform describes both.

**Why Muxxy uses it.** It supplies the private network, durable disk, secret storage and sign-in for deploys, without
storing a long-lived cloud key in GitHub.

**What it adds:**

- **A data disk that outlives the VM.** It holds Postgres, Temporal's history, run workspaces and the gateway's files.
- **Secret Manager** for the deployment's secrets and people's own model keys.
- **A private VM.** It reaches the internet through Cloud NAT. The people who run the deployment connect by SSH
  through Identity-Aware Proxy.
- **Keyless deploys.** GitHub Actions signs in through workload identity federation, from the main branch only.
- **Logs, images and cloud costs,** through Cloud Logging, Artifact Registry and BigQuery.

**Connections.** A deploy applies Terraform, publishes the edge image and updates the VM. systemd runs the VM's services.

**When it fails.** There is one VM and no standby, so the control plane stops when the VM does. A VM restart ends active
sandboxes. [Deployment](#deployment) covers updates, rollback and recovery.

## How Muxxy decides

These rules apply to every part of Muxxy. The first principles say what Muxxy is for. The rest say what it tries, when
it goes on without a person, and which known problems it must prevent.

- Configuration defines the harness profiles and models a task can run on.
- The system decides by default. An operator can override many decisions, but some checks always apply, such as plan
  validation.
- Only the control plane writes to the code host, so a prompt injection in a sandbox cannot.
- A bad setting stops its service at startup, by name. One with a safe default falls back to it and is reported
  (`fallback.py`).
- Every decision, by a component, ai-api-unified or an operator, is an audit record in the event service.
- Operators, programs and the console use one REST API.

### First principles

1. **The goal is merged work that makes main better.** A task that has stopped is a defect of the system. Each stop
   has an owner and a next step.
2. **A pull request merges when main is better with it than without it.** It does the core of its task, and its
   checks pass. It breaks nothing that worked and opens no security hole. The base's own failing checks are separate
   work. A finding that does not fail this test is a follow-up: it is posted on the pull request and does not hold
   the merge. After the merge, the follow-ups are filed as one issue for a later pull request. Quality
   comes from many pull requests layered on each other.
3. **Progress is kept.** A clean review stands for the commit it read. A conflict with the base is resolved before a
   review, so a clean review can merge at once. A retry starts where the last try stopped: at its pull request, or,
   after a failure that was not the work's, from the work its last run kept.
4. **The obvious next step is taken without asking.** No person is needed to resolve a conflict, run a flaky check
   again, or merge what passed the merge test. The same holds for a retry after a system failure or with a stronger
   model.
5. **A failing step is not repeated without limit.** The Task Manager sends a task back at most three times. Where it
   can it changes the step: a stronger model first, for a failure that is the work's, then a person. At Assertive,
   Muxxy sets the work aside in place of asking a person. At YOLO, it takes the best move it may take itself while
   that move has tries left, and sets the task aside once none is left.
6. **A person is asked only for a decision or a permission that is theirs to give.** The ask says what happened in
   two lines. It offers actions ordered by expected outcome, best first. Each action is a button that does the whole
   job and says what it may spend. Reading something is never the action asked for.
7. **Every decision is shown,** with what was seen and why it was chosen. The rules are fixed and listed, so the same
   facts give the same decision.
8. **A person can always decide differently.** Every offered action stays available, and a task can be taken over or
   paused. A goal's settings say how much is done without asking.
9. **A spend limit is never passed, and nothing spends without one.** A goal's budget is a hard cap at or below the
   task policy's `max_goal_usd` ($100). A goal given no budget has no total cap, and each of its tasks still stops at
   its own limit. Reaching a goal's
   budget is an ask to its owner, with raising it as a button. The Task Manager may raise a task's own limit within
   its rules, or end the wait. While it is about to raise a limit, the budget hold hides its raise buttons (see
   below). Under `budget_policy: track`, budgets are recorded and stop nothing.
10. **Reduce decision drag.** Everything shown to a person helps them decide, and costs as little reading as the
    decision allows. The decision comes first, in two sentences at most, beside its buttons. Two asks that always
    follow each other are one ask. More than five of anything is a count, with the list one click away. A plan, its
    changes and its approval are in one place, and other pages link there.
11. **Work with each repo's own checks and deploy.** They say what the repo's owners count as good and as live. Muxxy reads what they already say before it runs anything
    itself, and repeats nothing they will run. It shows where each change stands on its path to live, and counts a change
    done when the repo's own process says it is live. What they find that no task covers becomes work
    ([Failures on the base](#failures-on-the-base), [After the merge](#after-the-merge), [Console](#console)).
12. **A stop caused by a system outside Muxxy waits for it. It asks nobody and spends nothing.** GitHub Actions, the
    code host, a model provider, the tracker and Muxxy's own Temporal and database are named in one registry
    (`outside.py`). A task stopped by one that is down has the owner `outside` at every level. It is told so in one
    sentence, is never set aside, and none of its tries or clocks run until the system is back. Then it is tried
    once more, which is none of its tries, from the work its last run kept. What only a person can give is the
    opposite case. Muxxy asks that person for a GitHub connection or a model key at every level, with a button to the
    fix. It asks a sysadmin for what the GitHub App lacks, whoever owns the goal.
13. **A deploy disrupts no work.** Muxxy deploys itself on every merge while people's goals run. No task, run,
    review, plan, sweep, model call or request fails, restarts or loses progress because of a deploy. Old and new
    code run side by side while the services restart, so a change removes nothing the old code still reads until a
    later pull request. A problem a deploy causes is never a defect and asks nobody
    ([Deploys](#deploys)).

`tests/test_principles.py` holds principles 1, 4, 5, 6, 9, 10 and 12 over every situation, read from the code. It
walks every combination of a task's facts, then changes each fact from each distinct decision until no change
reaches a new one, at every level of autonomy. `supervisor/rules.py` `RULES` lists each kind of decision: its
owners, the obvious step it takes and the fact that limits a step it repeats. A decision whose kind is missing
there, an operator's ask with no button or one that asks a person to read, a repeated step with no limit, or a stop
an outside system caused that is not left to wait, fails a test. So does a status a workflow writes with no kind.

### What is tried, in order

For a task that is not moving, the first action that applies is taken. When it is a person's to take, it is the one
recommended:

1. Merge it: a review passed the commit and its checks passed.
2. Clear what blocks the merge, such as a conflict with the base.
3. Fix the findings that fail the merge test.
4. Try again with a stronger model, once, for a failure that is the work's.
5. Close it, when other merged work already covers it.
6. Ask a person, with the actions that remain as buttons, best first. At Assertive, set it aside, finish the rest,
   and list it in the goal's report with a button to try it again. At YOLO, take the best of those actions that
   Muxxy may take itself, and set the task aside once none is left.

A failed task's moves come from what lifts its cause (`failures.CAUSES` `lift`), never from its status alone:

- **A new run can pass now:** the system let the task down. Retry is the move.
- **Muxxy waits** for what the cause names and asks nobody: an outside system that is down, until it is back, or a
  change the run needs that has not merged (`needs_work`), until the default branch moves. Then the task runs again
  ([Every wait ends](#every-wait-ends)).
- **A person's step comes first,** such as editing the issue, adding a model key or fixing a setting. Its button is
  the first move, and Retry follows it.

The Task Manager decides a failed task by its cause first, and sends a stronger model only for a failure that is the
work's (`failures.stronger_serves`). [Who acts on a task](#who-acts-on-a-task) gives the order, under A failed task.

The list of needs reads the same answer (`actions.after_failure`). It offers Retry only when a new run can pass now,
and the task's page, labeled for the step, when a person's step comes first. A cause Muxxy waits out gives no need.
At YOLO, a stop that Assertive would set aside takes the first move its buttons offer that Muxxy may take itself:
Retry, a stronger model's fix rounds, or Resolve and merge (`moves.taken_at_yolo`, `rules._first_move`). The
decision is Muxxy's (`yolo_first_move`), and it does what the button does: a failed task runs again, and a task
parked at its pull request goes back through its review loop. Each such move is one of the task's drives, so the
Task API's cap of three bounds it. While the task's cause holds, Muxxy sets it aside instead. A cause that one of
these moves lifts holds once that move has used its tries. While a system a run
needs is down, the move waits for it.

A task that failed on its own work, asked of a person or set aside, has no recommended move. Its sentence says what
stopped it, by its diagnosis, and what would let it go on (`said.stop`). One classifier names a failure's cause,
`failures.of`; a permission it finds is the diagnosis, whatever system words the failure also carries. Each diagnosis
has one entry in `said.py` `STOPS`: what stopped it (the card's title too), the one step that lets it go on, and the
card's longer account over the facts its words carried (`explain.RULES` reads only those facts). A failure that needs
a permission is worded by the entry of the situation the Task Manager asks about it in
(`failures.PERMISSION_SITUATIONS`), and its first move is `failures.PERMISSION_LIFTS`. The GitHub App not installed
and the App lacking a permission are two causes with their own sentences. Otherwise it is the diagnosis's own cause
and fix, the words the task's card shows. An operator's ask is its kind's step (`said.next_of`, filled by `Decision`)
unless the rule names facts the step lacks. The labels of the moves only a person's account settles are served with
the task's standing (`moves.LABELS`). `tests/supervisor/test_one_wording.py` fails a second wording of any of these. The Task Manager records
them beside the kind (`stop_cause`, `stop_fix`). The needs list, the tracker post and the status event read the
same function, so all of them say what the card says. Only a task with no diagnosis says Muxxy could not tell why.
A task that waits before the next try names the clock time the Task Manager acts, from when it
stopped and its rule's wait (`RETRY_WAITS`). The console shows that time in the reader's own zone. Once the time has
passed, the next pass serves the sentence for what happened then.

### What a goal goes on without

At Assertive and YOLO, what would wait for a person's decision is set aside (`planner/aside.py`), and the goal
finishes the rest:

- **A task** the supervisor has tried every step on, and any task blocked behind it. Its standing is `set_aside`,
  under the planner, with the reason and the actions offered (`SETS_ASIDE` in `supervisor/rules.py`). At YOLO,
  Muxxy sets a task aside only once no move it may take itself is left on it. Until then it takes the first such move,
  as a person pressing its button would ([What is tried, in order](#what-is-tried-in-order)). A YOLO goal that
  resumes needs nothing more: the next pass decides each task again, a task with a move left takes it, and the
  sweep clears its set-aside reason.
- **An issue held for a person's decision**, such as a copy, an outsider's issue, or one that joined after the plan
  was approved. An issue missing parts runs as it is. The planner splits a large one first; it runs whole when that
  fails.
- **Part of a plan** (YOLO, `planner/sound.py`). Once the planner's fixes are used up, the tasks and issues its open
  serious problems name are left out, with all that waits on them. An issue's split is left out whole. The rest
  becomes the next version. YOLO approves it, and the budget limits what its work spends. A plan with a problem that
  names no part waits for its owner. A watching goal's intake does the same for a plan's own problems
  (`plans.problems`) at every level, and holds the issues it goes on without (`planner/plan_holds.py`, "The intake").
- **A default branch** whose second fix, on the strongest tier, did not work.

Each sweep, the planner's regular pass over a goal, records the reason on the issue's link (`set_aside`,
`issue_set_aside`). It clears the reason when the work goes on. A task
is set aside only while its status says it has stopped. The goal is met once everything else is done. Its epic stays
open while a set-aside issue is. The report and the goal's page list each one with why.

Each set-aside issue's button names what it does, from why it was set aside (`actions.set_aside_button`): Add to
plan for an issue that joined after the plan was approved, Run again for a task that ran and stopped, and Run as
written for any other hold. Pressing it (`POST /v1/goals/{id}/set-aside/retry`) reopens a met goal and starts that work at once:
the row already says why it was set aside, so the button asks nothing more. If that is refused, Muxxy
puts the goal and issue back as they were. Run again on a failed task uses a stronger model only for a failure that
is the work's, by the Task Manager's rule (`rules.stronger_for`). Any other failed task, such as one stopped on a
spend limit, runs again at its own tier, as a person's Retry does. No sweep makes a goal `met` if it got nothing done: the goal stays open,
and its owner is asked. The list of needs then asks about each issue the goal set aside, so the Board shows each in
Needs attention with its button. `board.place` serves such a row with no `set_aside`, so the goal's page counts it
once, as needing its owner, and does not list it under Set aside too.

These go to a person at every level:

- the goal's budget, the kill switch, a goal that is not running, and a review a person took over
- access only a person can give: a GitHub connection, a model key, the GitHub App's access to the repository, an
  approval the code host requires, or a model able to review

A task that waits on an outside system is never set aside: it goes on when the system is back.

A paused goal's task that Muxxy would move itself once the goal runs asks only for the goal's Resume
(`paused_goal_waits`), and stays off Needs you. A running task held for its budget or a person still asks, since it
keeps its repo-area lock while it waits. `rules.decide` asks what it would decide with the goal active, at the
goal's autonomy: a step Muxxy takes, or a YOLO set-aside, waits for the resume, while one a person makes, or an Ask
goal's asked-first step, is still asked.

Assertive still has a person approve the plan.

### Friction rules

Each rule prevents a known way for work to stop or be wasted:

- **Plan and build work once.** The planner leaves out work already in the repository and holds duplicates
  (`planner/copies.py`). A plan is approved once, however often Approve is pressed (`plans.claim_approval`).
- **Make each planned task one run's work.** New tasks are sized before the plan is shown. Large ones go back twice at
  most by default, then to an operator (`planner/draft_sizes.py`). A change and its tests are one task. After a limit,
  the next planning run keeps the full tasks and writes only what is missing (`plans.merge`).
- **Plan a large goal a few tasks at a time.** A plan holds five new tasks by default and names the rest as later work.
  Muxxy plans that work when those tasks have ended, from the repository as it then is (`planner/later_work.py`). A
  plan of 20 to 53 tasks went through eight versions without becoming one a person could approve.
- **Plan an issue whatever happened before its plan.** No step before planning may keep an issue from planning. An
  issue whose missing parts the model could not draft or the tracker did not accept, or whose size could not be
  checked, goes to its planning run as it reads. That run fills in what it lacks (`taking_in.made_ready`). On
  2026-12-31 the model gave an empty draft for each of two ready issues, and the goal that took them in planned neither.
- **Ask about a split that could not be filed.** When the tracker does not accept a part of a split, or a check stops
  its text, the split has failed. The issue waits for its size with the cause, and the needs list asks its owner. Muxxy
  files the parts again only while it has an `auto_split` try left (`taking_in.finish`). Such an issue once had no hold
  and no card that asked, while each sweep sent the same part again and logged the same error.
- **Ask for a repo, never for a step, when the code is elsewhere.** A Jira issue whose code is in a repo its goal
  lacks is held for its repo, with the goal's Repos field as its first button, and a change there plans it
  (`planner/issue_repo.py`). A plan once left such an issue for a person, whose Done button closes the issue as
  done with nothing built. A change of the goal's repos also lifts each person hold of an open issue in a repo the goal
  still has (`lift_person_holds`), and the goal is planned again.
- **Keep up with the base.** A mergeable pull request merges however many tries its task has used. One whose review or
  conflict stays unresolved can start over, once by default, before anyone is asked
  (`supervisor/remedies/start_over.py`). One whose checks still fail after a fix that changed nothing never does: its
  work may be right. Checks that fail on the base get fixed, and runs and reviews are told which
  fail. A reviewer checks any claim that a check already failed on the base.
- **Act on a change as it happens.** An event starts a sweep of the goals it reaches
  ([Following the work](#following-the-work)) and a Task Manager's turn for the tasks it reaches
  ([Who acts on a task](#who-acts-on-a-task)). The timer covers an event that was lost. On 2026-12-21 Muxxy recorded an
  issue's close two minutes after its task had closed, and each later step of the chain waited for the timer again.
- **End waits that can never succeed,** such as a hold for a budget that cannot be raised, or for a run whose pull
  request a person already merged on the code host. A canceled goal asks for nothing.
- **Stop sending back a task that is not converging.** A task has a turn limit for all its runs by its issue's size
  (Turns per task by size, on Configuration's Advanced tab, `max_turns_by_size`: 100, 200 and 400). The count covers the runs since a person last sent the
  task back or started it over, and a run that reported no turns counts as 80 (`supervisor/loop.py`,
  `UNREPORTED_TURNS`). Past the limit the Task Manager makes no stronger retry, further fix rounds or start-over. Its
  start-over keeps what the task spent, and needs room for one more run. A remedy the Task API refuses with a 4xx
  answer three times in a row for a task, within two hours, gives way (`supervisor/ledger.py`, `gave_way`); a 409 or a
  5xx answer does not count. A refused `raise_limit` leaves the hold to be ended or to the person. A refused
  `fix_again` or `retry_stronger` leads to a start-over, and a refused `start_over` to a set-aside or an ask. The
  refusal is logged once as a Muxxy defect for System health. After two hours the remedy may be tried again.
- **Find the limits first.** An issue that changes a workflow file is held at intake unless its goal's access may push
  that change. If a run changes nothing, another model checks whether the work is already there.
- **Send a model only a failure that is the work's.** The wait for a pull request's checks asks `failures.of_check`
  whose each check that did not pass is ([Review loop](#review-loop)). Muxxy starts a stopped check again, and a fix
  run starts only for a failure of the change. On 2026-12-14 GitHub stopped a check at its 10-minute limit twice, and
  each stop got a fix run told that the check gave no output. No prompt says a check gave no output. The Task
  Manager decides a failed task from its recorded cause first (`rules._failed`), as it decides a stopped review loop
  (`rules._parked`). A stronger model runs only for a cause `failures.stronger_serves` allows. That is a cause a new
  run or a stronger model lifts, or the work's own end a stronger model may get past (`Cause.stronger_helps`: a turn
  or time limit, a run that changed nothing). A record whose cause the table lacks may get one too. A cause only a
  person lifts, a wait, what only a person gives, a full disk and a conflict to resolve get none.
- **Keep each ask small and consistent.** One action handles many stuck tasks. Each page has one sentence for a
  plan's decision (`actions.plan_decision`), and its parts update together. New goal compares a goal with the open
  ones.
- **Ask before planning only what planning cannot settle.** Improve with AI reads the goal's form and nothing else,
  and the planner reads the repository next. So Improve with AI asks two questions at most, and only when a
  description names no outcome or reads two ways that lead to different work (`planner/enrich.py`,
  `config/prompts/improve-goal.txt`). It writes no sentence about what a description leaves unsaid. The planner finds
  where the code is, writes each task's checks and asks its own questions on the plan, each with a button. On
  2026-12-29 a one-sentence description came back with eight questions, and the planner could settle each one.
- **Ask a model only for what the call wants.** The schema of an answer holds the fields the call wants, each required,
  and none the model is told to leave empty. A call that drafts what an issue lacks builds its schema from those parts
  (`completing.schema_for`). When no answer names a path the repo has, the paths the issue's own text names are taken
  (`completing.named_paths`). On 2026-12-31 a call for an issue's paths alone also held its checks and its outcome,
  each marked "Empty unless asked". The model left all three empty in 14 of 15 calls, and two issues that named their
  files in prose were never planned.
- **Say what moves an issue next in one place.** `issue_standing.of` decides it, and every page reads the answer: the
  Board, the card's panel, the goal's line, the needs and the stuck check. On 2026-12-31 a goal took in two issues Muxxy
  could not make ready. For 25 minutes each card read "Queued: waiting for its turn" and offered no button, and the
  goal's line said that nothing waited on its owner. Three places had each worked the answer out, and they disagreed.
- **Never send the same request again after a rejected answer.** The feature gives `ai.ask` its check, and a rejected
  answer is asked for again at once, with what was wrong in the prompt and past the gateway's cache (`ai.py`). On
  2026-12-31 a model's answer to an issue's draft was empty. Muxxy sent the same request 10, 20 and 40 minutes later,
  and each time the gateway's cache gave back the same empty answer.
- **Find a stuck issue from its own records, whatever the rest of its goal does.** `stuck.look` notes on the issue when
  it was first found with nothing moving it, so a restart loses no wait. Muxxy then plans the issue again once itself,
  and after that its need gives the cause and the buttons. On 2026-12-31 a goal's two new issues stood still. Its one
  need came after 25 minutes, with no cause and no button that moved either issue. The check looked at the whole goal
  and kept its time in memory, so a running task or a restart would have hidden both.
- **Make errors visible and checks repeatable.** Service errors become events for admins. Tests use no outside
  network. A workflow step that pipes its output sets `pipefail`.

### Who speaks

The roles that talk to people use the first person. Each has its own place and mark:

- **Goal Planner:** decides a goal's tasks, their size, split and order. It speaks on the goal's page, casually and
  with little technical detail.
- **Task Manager:** gets each task merged and asks when it must. It speaks on the task's page, briefly: what it saw,
  did and needs. Code, tables and events call it `supervisor`.

### What Muxxy says

Every sentence and control a person sees follows one rule:

1. It is true now. It predicts no outcome, and a sentence about a wait names the time Muxxy next acts.
2. It is said once on a page.
3. It is the server's one verdict, the same on every page.
4. It has the length and technical level of the reader's voice setting.
5. It scales to the goal's autonomy, with no button for a step Muxxy takes itself.
6. It holds no internals outside Details: no hash, model id, API path, JSON, field name or exception name.
7. It links to what it names. An ask also says why it is the person's and which choice fits.

`said.served` takes the goal's autonomy. At `full` and `yolo` each wording is one sentence (`said.brief`):
what Muxxy does, or what is the person's, which is a kind's `next`. `SAYS_WHAT` lists the kinds whose `what` says it
better. A record with no kind keeps its first sentence. The voice's detail still caps its words (`WORDS`). The
sentences served at the other levels, the cause, go in `details`, and the reason as written stays in `raw`, both for
Details. At `ask` and `standard` it serves what it served before. `task_standing` v4 carries the goal's autonomy and
this `said`. Every served text also carries `raw_by`, who wrote its `raw`: `muxxy` (a status or standing reason, or a hold or
wait reason Muxxy recorded), `outside` (an outside system's error) or `person` (a person's words). A record with no
mark is Muxxy's. A task's `reason_author` column holds it for a status reason: `request_cancel` stores `person`,
and `set_status` clears it unless given one. The mark is a new optional field in `said`, which the event schemas
already allow, so no event version changed. `said.py` decides no button. `moves.served` offers no take-over of a running review at `full` and
`yolo`.

`said.py` `breaks` finds what a sentence leaks, and each prediction or promise of a time on `said.REFUSED`. "As soon
as" passes: it states a condition. `tests/test_principles.py` `CHANNELS` lists every channel whose texts the code can
list: a task's served sentence, its standing and its diagnosis, a need, a hold, a Board line, a goal's budget alert,
an outside system's sentence and a remedy's words. Every text of each passes `breaks`, at every tone, detail and autonomy.
`BREAKS_TODAY` names the texts that broke the rule when the test landed. A fix deletes its line, and the list takes
no new one.

`tests/test_said_rules.py` reads `src/meta_harness` for four kinds of case:

- a reason, a detail or an error's text cut at a number of characters
- an exception's class name in text that is not a log line
- a decision made by matching a reason's words
- a string with a phrase on `said.REFUSED`

`tests/said_rules_cases.json` lists the cases from the day the test landed. The test matches a case by its file, its
kind and its code, as `deploy/type_ratchet.py` matches a type error. A case the list lacks fails, even in a change
that removes another. A listed case that is gone fails until the change deletes its line. The test exempts
`from_words` in `supervisor/failures.py` by name, as the one function that may match a reason's words.

The writing pass ends with `said.checked` (`run_service/writing.py`), whatever came before it: a sentence that still
breaks the rule is left out. A console text with nothing left serves `said.not_plain`, which says so, with the text as
written under Details. A goal update's text with nothing left keeps the words the model wrote, after redaction (`outbound.Blocked` carries
the text as it reached the blocking stage in its `text` field), and its other texts
keep their rewrites (`planner/updates.py`, `_checked`). The update is saved with its digest, so the same state is not
written again at the next pass. A block by any other stage, such as a failed credential redaction, still stops the
update: `outbound.Blocked` names the stage that blocked in its `stage` field. A post to a tracker or a code host with nothing left is withheld, and `post_withheld` records
the text as written for admins (`outbound/stages.py`). Every service's app installs `said.install_scrubber`: it logs
an `HTTPException`'s detail as raised and answers with the internals taken out, keeping the last sentence, the remedy,
whole. In tests, a fixture in `tests/conftest.py` fails a test whose error answer breaks the rule.

### One charter for every model

Every model that decides something gets the charter (`config/charter.txt`, `src/meta_harness/charter.py`) before the
writing rules. A call that only writes gets the writing rules alone. A skill chain ([Skills](#skills)) comes after both.
The worker and planner stop at startup when the charter is missing or empty.

### Prompts in one folder

Every prompt is a text file in `config/prompts`, changed by pull request like the code that fills it.
`prompts.render(name, **values)` (`src/meta_harness/prompts.py`) fills one
and refuses a value its text needs and did not get, and one its text never uses. It returns the text, the prompt's
name and a digest of its file and of every prompt given to it as a value. The worker stops at startup when a prompt cannot be filled. A prompt no code reads is
deleted: git keeps its history. The run service's prompts are there. Copies of them stay in
`run_service/prompts`, where the worker of the release before reads them while a deploy restarts it. That release
fills the new files too, so a prompt keeps the values it merged with: new text that takes other values is a new prompt
beside it, such as `guidance-rules-v2`, and a later pull request deletes the old one (`tests/prompt_values.json`).
The planning prompt is `plan-goal-v2.txt`, with a file for each block it holds only sometimes (`planning.PROMPTS`). Decision names
and fixed strings, such as `plans.GUARD_GAP`, come in as values. `ai.ask` takes a rendered prompt as its system text
or its prompt, and the call's row in `planner.model_spend` keeps each one's `name@digest` in `prompts`.
Every planner, System health, writing pass and supervisor prompt is there, the planner's voice and the split rule
included, and so are the review and fix parts of a run's prompt, its earlier rounds and last try, the rule on a
task's paths and versions, and the frame around the repository's guidance. `tests/test_prompts.py` fails a module that
asks a model with text `prompts.render` did not return. A smaller prompt goes into a larger one whole, or several
through `prompts.joined`, so a change to any file in `config/prompts` the call's prompt is built from changes its
`name@digest`. The test fails code that takes `.text` off a rendered prompt, except where the text is a run's
prompt, which its `run_prompt` event keeps whole (`TEXT_TAKEN`). Some texts stay in the run workflow's code, which
reads no file: what a run is told when its goal resumes (`workflows.RESUMED`) or when it goes on after a failure that
was not the work's (`workflows.RETRIED`), and the checks that fail on the base (`base_checks.said_to_run`). The planner and the task service check the folder at startup, as the
worker does.

## Goals and planning

A goal describes one outcome and names the repos that may change. The planner, one of [Muxxy's
services](#muxxys-services), chooses its issues and usually has a model plan the work. Once the plan is approved, the
planner makes a task from each ready issue. It follows the work until the goal ends.

`goal_repos.py` decides which of a goal's repos a piece of work uses. An issue, a draft or a cost uses the repo it
names, else the goal's first (`item_repo`). A planning or plan review run works in the goal's first repo
and reads the others (`run_repos`): each is cloned read-only at `/repos/<owner>/<name>`. `tests/test_goal_repos.py` fails Python code elsewhere that takes a goal's first repo by
index.

An **operator** is a signed-in user, or a caller with an operator key. A goal's **owner** is the user who created it.
A **sweep** is the planner's regular pass over a goal (`planner/sweep.py`). It also runs as soon as something the goal
waits on changes ([Following the work](#following-the-work)). A **held** issue gets no task. Its issue link, the record
of which goal has it, says why.

### Creating a goal

`GoalIn` in `planner/service.py` lists the settings. `store.GOAL_MOVES` lists the allowed status changes:

- `reviewing`: a goal from a document waits on its document's review or its fix
  ([Reviewing a document](#reviewing-a-document), [Improving a document](#improving-a-document)). Only the review's
  runs and the fix's task can start.
- `planning`: the plan is being written or awaits approval. Only planning tasks can start.
- `active`: its plan is approved. Sweeps take in issues, and tasks can start.
- `paused`: no task starts. A coding or fix run in progress stops after its current turn. Its work is kept as a
  commit that is never pushed, and the task holds as `paused_with_goal`. The stopped run's `attempt_finished` (v2)
  records its spend with the decision `paused`, which v1 refused. On resume the next run goes on from that
  work (`from_run`), told it was paused. Reviews, checks and merges go on. The workflow takes this path behind
  `workflow.patched("goal-pause")` (`run_service/pause_activities.py`). A retry after a failure that was not the
  work's keeps its work the same way ([Restarts and send-backs](#restarts-and-send-backs)). Every view shows such a task as Paused, and
  one whose run is finishing its turn as Pausing.
- `budget_exhausted`: the goal reached its [blocking line](#budgets). No task starts, but sweeps go on.
- `met` and `canceled`: the goal has ended, but can be reopened.

Every other status is open (`store.OPEN_GOAL_STATUSES`): the goal still holds its issues, and a new goal may wait for
it. An open goal that is not paused is running (`store.RUNNING_GOAL_STATUSES`). Each list of open or running goals
reads these two sets, and the console's Open filter reads its one copy (`OPEN_GOAL_STATUSES` in `console/src/api.ts`).
`tests/planner/test_goal_status_sets.py` fails another copy.

Every goal is planned before its work starts. `planner/goals.make` makes every
goal, a person's and System health's, and a started goal begins in its first stage: `reviewing` for a goal from a
document, else `planning` (`goal_types.started_status`). `store.update` refuses `active`
for a goal with no `plan_approved_at`, and the check constraint `goal_active_has_plan` refuses it in the database.
Resume, reopen and a raised budget move a goal with no approved plan back to the stage it was in (`store.started`,
which asks `goal_types.started_status`): `reviewing` for a goal still in review, else `planning`. A goal that stopped
after a stage is never started this way: it offers only a button for each later stop and Cancel, and
`POST /v1/goals/{id}/complete` refuses it (`said.STOPPED_NOT_MET`), as it refuses a goal paused in its review or
its improvement (`goal_types.KEPT_STAGES`, `said.IN_REVIEW_NOT_MET`). A goal saved
with `start: false` stays `paused` until its first resume. Migration 0089 moved each goal under way with no plan to
`planning`, and that goal's first plan decides on all its issues, those with a task too. An issue is covered when
the plan decided on it and kept it, or on the issue it was split from (`store.plan_covers`): an issue added back
after its plan left it out is planned again, and an issue that joined after the plan is never split or set aside.
A goal with such an issue is not met. A Plan again whose run does not start puts the goal back to work under the
plan it has.

Work no code change can do, such as granting a permission, is left out by the plan with a reason that starts
"Needs a person:", says the step and may end "Where: config:<kind>" or "Where: github_app"
(`planner/person_steps.py`); an address is never taken from a plan. Approving the plan holds the issue with the
kind `person` and the place (`held_fix_at`) and comments the step on it once. Nothing runs or splits it, and Plan
again leaves it out of the next plan. The hold stands until Done or until the issue is removed, and a change of the
goal's repos lifts it (`issue_repo.lift_person_holds`): the goal is planned again, and a plan that still finds a
person's step holds the issue again. An issue in a repo the save removed stays held. An issue whose code is in a repo
the goal lacks is not a person's step: it is held for its repo ("Picking repos").
Needs you offers `do_step`: its first button opens the place (`health/destination.button`, the System health setup
card's), its second, Done, closes the issue as done (`close_removed.py`), and the goal is met once nothing else is
left. Done asks first: it closes the issue as done in its tracker, even when nothing was built. The third, Plan
again (`plan_again_issue`), frees that one issue and plans the goal again (`planner/plan_issue_again.py`, `POST
/v1/goals/{id}/issues/{ref}/plan-again` in `planner/person_hold_api.py`): a goal that plans its own issues goes back to
planning, and a watching goal runs its intake again. Freeing clears all that keeps the issue from a planning run: its
hold, the plan's decision on it, the reason it was refused for, and its link to a task that was canceled or failed
(`free`). When no planning run gets the issue, Muxxy puts all of it back (`put_back`) and the answer says why. The route takes
an issue left for a person, one held for its plan's problem ("The intake") and one that is stuck. It answers 409 for
any other, for a goal that has ended, and for an issue whose repo Muxxy does not know, since a run would work in the
wrong repo. The fourth button opens the issue (`actions.LIFT_BUTTONS`). A plan whose every issue is left for a person is valid. The System health problem the goal was started on
becomes `setup`, chosen by `planner` unless a sysadmin chose its kind, so no fix starts on it again
(`health/store.left_for_person`).
A coding run can find the same: its prompt (`repo-task-v7`) tells it to change no file and end with "Needs a
person:" and the step, and the check of a run that changed nothing (`already-done-v2`) confirms it. The task then
closes with no pull request (outcome `needs_person`, behind the `needs-a-person` patch). The check says so only
when every blocking finding is a person's step, so code work beside one is never dropped. Each sweep reads the
goal's own links, whatever listed the issue, holds such an issue for a person, lets the task go
(`sweep._hold_for_people`, `store.ran_for_person`) and moves a tracker told the task's progress back to to-do.

A goal saved with Start after (`GoalIn.start_after`, a list of goal ids) is saved `paused` and not started. Its
columns `start_after` and `start_after_refs` hold the wait. It exists so a goal plans against main as it is once
the goals in its area end. The create route refuses a goal the person cannot read, a goal that has ended and a
`start_after` sent with `start: false`: Save never starts a goal, so it holds no wait. `planner/start_after.py` holds
the rule. Once every goal it names is `met` or `canceled`, the sweep turn's pass (`release_waiting`) starts the
goal as Muxxy's own work, with the same move as its Start: `planning` for a goal with no approved plan, then its
planning run. It starts no planning run before then. The end of an awaited goal starts that turn. A picked issue an
awaited goal holds goes into `start_after_refs`, and the create answer's `said` tells the person ("<ref> is held by
goal <id>; this goal takes it when that goal ends."). An issue any other open goal holds is left out, as for any goal
(`goals.make` sorts them).
At release the pass claims `start_after_refs` with `store.add_refs`, which moves an ended goal's issue to this goal,
records `issue_added` for each and clears both columns in the move that starts the goal. An issue another open goal
took meanwhile is left out and logged. Start on a waiting goal (the resume route) does the same at once and
returns what it left out in `said`. A goal's read serves `waits_for` (each awaited goal's `id`, `title` and
`status`) and `start_after_pending` (the refs not yet claimed).

Each goal records its source once, when it's created (`planner.goal.source`), and the API returns it. The source is a
list. It can name a label, a specification or its epic, `prompt`, `picked issues` and `assigned issues`. A
specification or prompt replaces the label. The source never holds the prompt's text, and later edits don't change it.
A goal from before this field has a source only if it has a saved specification. Otherwise, it's null.

A goal's specification (`planner.goal_spec`, `planner/specs.py`) keeps its name, its text and where the document
lives (`specs.Lives`): `file`, with the repo as the goal names it and the file's path; `issue`, with its ref; or
`upload`. Which document? (`SpecField.tsx`) sends the source, and a file's repo (`specs.SpecIn`). The planner keeps a
file as an upload when the goal does not name its repo, or when the read of a file would refuse its path
(`specs.file_path`: a `..`, or no Markdown or text extension). So Muxxy never reads a file the goal does not name. A
specification from before the source column, or sent with none, counts as an upload. The create route and the draft
from a specification (`spec_draft.py`) both check it with `specs.check`: each refuses a source that does not match
the rest of the specification, and says what to send.

New goal (`console/src/features/goals/NewGoal.tsx`) asks one thing at a time, in four panels. Each opens once the one
before is answered. An answered panel folds to its answer, with a pencil to change it. The open panel and the source
are in the address (`?step=`, `?from=`), so Back steps back one panel. Nothing is saved until a Save button is
pressed, and leaving with answers given asks first.

1. What the goal starts from: one card for each goal type the planner serves (`GET /v1/goals/types`), in its order:
   issues that already exist, a document, a description, a label to watch and, for a sysadmin only, the
   Self-healing system. Each card's label and words come with the list, from `said.GOAL_TYPE_CARDS`. The console
   keeps each card's icon, keyed by the type's name, which is also its value in the address (`?from=`). It also keeps
   a label and a sysadmin flag for each card (`steps/sources.ts` `cardsOf`). Until the first read of the list ends,
   the step says it is reading it. When the read fails, the step says why and still offers the cards by those labels.
   Until the list arrives, and when it cannot be read, the kept flag decides which cards a person sees and whether
   New goal takes an address that names a sysadmin's start, such as the Self-healing system's. A planner from before
   the cards serves no label, and the card shows the kept one.
2. Its repositories and issue tracker. With one repo registered, it starts chosen. The tracker starts as the default,
   with its `goal_defaults`. Issues need a real tracker. A spec or a description may use the built-in one, which keeps
   the planned tasks in Muxxy.
3. What the goal is made of: a label with its open issues listed, issues picked by hand, or the tracker's assigned
   issues; a spec from a repo file, a tracker issue or an upload (`SpecField.tsx`); or the description. **Stop after**
   is a slider over the type's stages ([Goal types](#goal-types)). A tracker with parents offers to create an epic for the
   planned issues.
4. How it runs: the autonomy level (the user's last choice), adversarial plan review (the user's last choice) and the budget
   (the user's planner default). More holds priority, parallel tasks, allowed overage (10%, once there is a
   budget) and, for a spec or a description, the label for the issues it creates.

The title is never asked for. Muxxy writes the title and description from the issues or the spec as soon as they are
chosen, and a described goal gets its title from its description on Continue. Text the operator wrote is never
written over. Choosing another source clears panel 3. A sentence above the buttons says what each Save button does
next.

### Goal types

`planner/goal_types.py` holds one definition for each kind of goal, in the order New goal's step 1 offers them:
`issues` (issues that exist), `spec` (a document), `describe` (a description), `watch` (a watched label,
`watch.py`) and `self_healing` (the Self-healing system, which only a sysadmin starts). Each `GoalType` names its
stages in order, the stages it may stop after, where its work comes from, and whether only a sysadmin may start it.
Every type plans, then builds, and a `spec` goal reviews its document first and fixes it when the review asks: its
stages are `review`, `improve`, `plan` and `build`, and it may stop after any of them. A watching goal and the Self-healing system never stop after the plan.
`GET /v1/goals/types` serves the list, with each type's card in New goal's step 1: its label and the words under
it, from `said.GOAL_TYPE_CARDS`. The `spec` type's card reads "A document". Step 1 draws its cards from the list.
`tests/planner/test_goal_types_console.py` fails when the console's starts (`steps/sources.ts`) name other kinds,
a stop of their own, other labels or another sysadmin card than the planner's, when a console file holds an exact copy of a
card's words, or when Help names the cards otherwise.

A goal stores its type (`goal_type`), the stage it stops after (`stops_after`), the stage it is in (`stage`) and,
for a goal that stopped after its review or its improvement, how that stage ended (`stage_ending`: `reviewed`,
`accepted`, `unreviewed` or `improved`) with the findings that block it left open (`stage_open_findings`). Every goal row the store reads holds these columns
(`store.TYPE_COLUMNS`), and only `goal_types` reads them. The create route stores the type the goal's fields make it
(`goal_types.for_new`) and its stop: the one the request names (`stops_after`), else the type's last stage. A goal's
stop is its `stops_after` column alone (`goal_types.stop_fields`). A start from What's left that names no stop is
Plan it first. A New goal page loaded before `stops_after` sends only `plan_only`, and a new version does not reload
a page whose form is half filled, so the create route reads it when the request names no `stops_after`: true there
is a stop after `plan` (`goal_types.asked_stop`). Only the request carries it: `planner.goal` has no such column
(migration 0124).

- `goal_types.worked_out` works a new goal's type out from its fields. A watch of System health's label on a
  sysadmin goal is `self_healing` (`goal_types.is_self_healing`, which `self_healing.is_goal` asks), and any other
  watch is `watch`. A saved specification makes `spec`, a planned modality makes `describe`, and the rest are
  `issues`. New goal names the modality. A request that names none, as one made by voice does, gets it from
  `goal_types.asked_modality` as the create route begins: a planned one when it gives a description and nothing to
  work on (a label, issues, a specification, a pull request, or a tracker's assigned issues), so it makes a `describe`
  goal. Every goal stores its type: the create route stores one, and each goal from before types had its type
  stored as the planner started. A row with none, which only `store.create` makes, works as its fields make it.
- `goal_types.stop_from` gives the stored stop when the type offers it, else the type's last stage.
- `goal_types.stage_from` works the stage out from the status and the plan: `plan` before the plan's approval and
  during Plan again, then `build`, unless the goal stops after `plan`. A goal made before plans needed approval can be
  under way, stalled, out of budget or met with no approved plan. Its status says it got past its plan, so it is in
  `build`. The stored stage counts only for `review` and `improve` (`goal_types.KEPT_STAGES`): a goal leaves them only
  by a stage move, and the plan and build stages follow from the status and the plan as before.

`tests/test_compat.py` lists each piece of code kept for what came before (`LEGACY`), with the condition that ends it,
and fails when code it does not list names `plan_only`. The list only shrinks.

Every stage move is `goal_types.advance(goal, to, who, events)`: one `store.update` that sets the stage, the status
the stage runs under (`goal_types.STAGE_STATUS`), the stop and how the stage ended together, on the condition that the
goal's status and stage are still the ones the caller read (`only_if`, `stage_was`). So two moves of one goal never
both land, and a repeated move changes nothing. The stop never stays before the stage the goal moves to: a next
stage's button moves it on with the stage. `goal_types.STAGE_MOVES` lists the moves a type allows: for `spec`,
`review` to `improve` or `plan`, and `improve` to `review` or `plan`. A refused move raises `goal_types.StageError`.
`advance` with `goal_types.STOP` pauses a goal at the stage it stops after, moving it there first from the stage
before, and keeps its `stage_ending` and, for an accepted review, how many findings that block it left open. Each move
records one `goal_stage_moved` event, a stop included: version 2 of the event adds the stop's `ending`. Plan and build
follow the status and the plan, so they are no stage move yet: Resume's Build this plan writes the stop of a goal
that stopped after its plan and records no `goal_stage_moved`.
`goal_types.STAGE_BUTTONS` names the move that runs each stage for a goal stopped after the one before it (Improve
this document, Plan this document, Build this plan). A goal that stopped after a stage may go on to each later stop
its type offers (`goal_types.later_stops`), each with its button (`goal_types.stop_button`): Plan and build this
document (`plan_build_document`) is the stop after build for a goal not planned yet. The goal's moves and its needs
read them. `advance` takes the stop picked, so Plan and build moves the stage to `plan` and the stop to `build`.

The stages a spec goal works under `reviewing` are each a `stages.Stage` (`planner/stages.py`): `Review` and
`Improve`, found by `stages.of(goal)` from `goal_types.stage_of`. A stage has its turn at the planner's pass, its
need, its standing, the kind that says what the goal's page waits for, and what the goal's read shows of it. The status
it runs under is `goal_types.STAGE_STATUS`'s. A stage a goal can stop before is a `stages.Follows`, whose `button` is
the one source of the need that offers it once the stage before it ends: `Improve` (Improve this document) and `Plan`
(Plan this document), whose own work is the plan pass's. The need holds every later stop (`stops`), one button each,
less Improve when the improvement would fix nothing (`document_improve.fixable`). So the needs (`actions.for_goal`
takes `stages.asks`), the line at the top of the goal's page (`goal_standing.of` takes `stages.standing` and
`stages.stopped`), `said.awaited` (its `stage` kind), the goal's read (`stages.shown`) and the planner's turn
(`service.review_turn`) ask the stage and name none; `tests/planner/test_stages.py` fails a needs, actions or
standing module that names one by its module, its constant, its words (`said.stage`) or a string. The sentences a stage's standing says are `said.STAGE_STANDING`, by stage and state: the review
runs, runs again after a fix merged, or waits; the fix runs in pull request #N, waits for its owner to merge pull
request #N, merged, or did not land. The improve
stage reads the goal's open tasks, so the line says the fix merged once its task closed with its pull request, before
the next pass records it. A planning goal speaks for its plan the same way (`stages.Plan.standing`): Muxxy writes the
plan, and its owner approves it or Muxxy does at YOLO; a second model checks it; or Muxxy creates its tasks while an
approval runs. A review that blocks and leaves a fix Muxxy starts by itself asks its owner nothing
(`stages.Review.asks`, `document_improve.due`): the planner's next turn moves the goal on to improve. A goal that stopped after a stage says how that stage ended and that it goes on when its
owner picks what comes next (`said.STOPPED`), never that it is paused.
What follows the end of a stage is `planner/document_flow.py`'s, in one place: a review that leaves a fix moves the
goal to improve (`document_improve.due`), a fix that merged moves it back to review, a review that passed or an
accepted one stops the goal or moves it on to its plan (`document_flow.ended`), and a next stage's button runs that
stage (`document_flow.next_stage`, from Resume). It also holds the routes of both stages, and adding them
(`document_flow.register`) has every read of the document tell the improve stage (`document_lives.on_read`,
`document_improve.was_read`). What the stages' turns and those routes need from the planner is one record,
`stage_deps.Deps`, which names no document.

Code asks `goal_types` what kind of goal a goal is and where it stands. No code outside it works out from a goal's
modality whether it plans from text, or tests a goal's watch, except the readers of the watch's
state (`goal_moves.watching`, `watch.py`, `label_watch.py`, `service.watch_of` and the task service's
`spend.watching`). `tests/planner/test_goal_types_asked.py` fails code that does. Most code holds a goal's row and no
connection, so `takes_in`, `stop_of`, `stops_after_plan` and `ending` read the type columns the row holds
(`goal_types.kept_in`). `of` and `stops_after` read them again for code that holds a connection. The stored
type wins over the fields `goal_types` worked it out from: no route changes a goal's modality, its specification or
its watch after the create route saves it. The places that ask:

- **The stop.** The approval pauses a goal that stops after `plan` and makes any other active (`service.activate`).
  Build this plan moves such a goal's stop to `build` (`resume`), and Plan again's way back returns it to waiting
  (`plan_again`). A goal that stops after `plan` plans every task at once (`later_work.applies`), and its planning
  page says approving writes issues and builds nothing. `said.awaited` words a goal's wait from its stop
  (`goal_types.stop_of`): one that stops after `plan` writes issues and builds nothing, and one that stops after
  `review` is not planned.
- **How it ended.** `goal_types.ending` says `reviewed`, `accepted` or `unreviewed` for a goal stopped after its review
  or its improvement, `improved` for one whose fix landed and whose next review found nothing that blocks, and
  `planned` for a goal paused at its stop after `plan` with its plan approved. `goal_types.next_stage` names the stage
  each ending goes on to: `improve` after a review, `plan` after an improvement, `build` after a plan. `goal_moves.planned_only` asks it, and so do
  the moves, Plan again (`goal_moves.replannable`), Needs you, the board and the updates that read it.
- **Whether its issues come in by a watch.** `goal_types.takes_in` is true for `watch` and `self_healing`, with the
  watch on or stopped. The intake (`intake.due`), Plan again, the sweep, the hold for a person, the repos a save
  needs, the running time, the needs and the monthly budget (`budget.view`, the budget check and its need) ask it.
  Whether the watch is on now is the goal's state, which `goal_moves.watching` says.
- **Whether it plans from text.** A saved goal asks `specs.from_text`, which asks `goal_types.of` whether it is a
  `spec` or `describe` goal. The create route asks `goal_types.plans_from_text` of what the request sends, for its
  checks and for the source it records. `watch.refuse_new` refuses a watching goal that asks for a stop its type
  does not offer.

The planner serves no type column. `goal_types.give` takes the type columns off each goal row it serves and puts on
the stages the goal runs (`stages`, `goal_types.runs`: its type's, less review and improve for a goal that stores no
stage, one from before those stages), the stage the goal is in, worked out in place of the stored column where the status
says it, the stage it stops after (`stop`), how it ended and that ending in words (`ending_said`, from `said.ending`:
"Reviewed: ready to build", "Accepted with N open findings" with N from `stage_open_findings`, "Accepted without a
review", "Improved: ready to build" and "Planned").
`service.rows` gives each row, and so do the other answers with a goal row: create, pause, Build this plan, Plan this
document, cancel, complete, reopen and raise budget (`goal_types.as_served`). A short list of goals reads the columns
the questions need (`goal_types.ASKED_COLUMNS`) and serves each goal's `started_at`, `stage`, `ending` and
`ending_said` beside its status (`goal_types.stage_and_ending`): the search, a repo's running goals, a goal started
from What's left and next steps' started goals. The console's `goalStatus` draws each of them from the
`ending` the planner serves, and works out none itself, so a goal that stopped after its plan reads Planned
everywhere. The planner serves no ending for a goal that ended its work: its status, `met` or `canceled`, says how
it ended.
Wherever a goal's badge shows its ending, it shows `ending_said` (`goalLabel`); the console's status table gives an
ending only its color and meaning. A stage line under the badge
(`StageLine.tsx`) names the stages in order, marks the one the goal is in and flags the one it stops after.

A goal that stopped after a stage offers a button for each later stop, and each moves the stop there and runs the
next stage, through the resume route with the stop picked (`POST /v1/goals/{id}/resume` with `{"stop": ...}`,
`document_flow.next_stage`). For a stop the goal no longer offers, the route says `said.MOVED_ON`; with no body the goal
goes on to its next stage, as a page from before the pick asks. **Improve** (the move `improve_document`) moves a goal
that stopped after its review to `improve`, sets its stop to `improve` and runs the improve stage
(`service.improve_document`). **Plan** (the move `plan_document`) moves a goal that stopped after its review or its
improvement to `plan`, sets its stop to `plan`, reads the document where it lives and starts its planning run
(`service.plan_document`). **Plan and build** (the move `plan_build_document`) does the same with its stop at `build`,
so approving its plan builds it. **Build this plan** moves the stop to `build` as before. The need of a goal that
stopped after its review is `improve_document`, and after its improvement `plan_document`; each holds its later stops
(`stops`), drawn as one button each. New goal's step 3 shows **Stop after** as a slider (`steps/StopSlider.tsx`) for every type, and step 2 does for the Self-healing system. The track holds the type's stages, and further right, Muxxy does more. The slider picks among the stages the type may stop
after, as `GET /v1/goals/types` serves them (`may_stop_after`), with its last stage picked (`steps/useGoalForm.ts`).
Issues and a description offer Plan or Build, and a document Review, Improve, Plan or Build. A type that may stop
after one stage only, a watch and the Self-healing system, shows the slider disabled at that stage and sends no stop. While the list cannot
be read, the control says why and offers every stage, except for a watching goal, which it offers none, and the
create route refuses one the type lacks. Only a document has a stage before its plan, so only a document's button
says it reviews. New goal sends `stops_after`. Change goal shows the saved stop the same way, locked, and sends none.

The goal's page shows its label line and its empty sidebar's label text unless the goal is before its plan, since no
sweep takes issues by label until then. For a goal from a document, step 3's title names what it does up to its stop
(for example "Review a document"), the epic box starts unticked while the stop is Review or Improve, and the page says
the goal "Reads the document" until it reaches its plan. A goal's first move to `reviewing` sets `started_at`, as its
first move to `active` does, so **Started** shows when its first stage began.
The create route refuses a stop the type does not offer.

### Reviewing a document

A `spec` goal starts in `reviewing`: Muxxy reviews its document before it plans it (`planner/document_review.py`).
The document is the shared review run's second subject (`document_review.Document`, registered with
`review_run.register`), so the run reviews, records and cancels it as it does a plan
([Reviewing the plan](#reviewing-the-plan)).

- **Where Muxxy reads it.** Before each review and before every planning run (the first, Plan again, a saved
  change, a revision and later work, each given the goal's issues by the service's `issues_to_plan`), Muxxy reads
  the document where it lives (`planner/document_lives.py`). A file is read through `code_hosts.of(work)` at its
  repo and path, at the default branch's newest commit, which `read_from` names. An issue is read through the
  goal's tracker, and an upload as stored. Muxxy saves that text as the goal's spec with `specs.save` and its
  `Lives`, keeping who first saved the spec. A read that fails before a review counts as a review that did not
  start, with the reason, and the goal waits with Review again. One that fails before a planning run plans the
  saved copy and logs a warning.
- **Versions.** A version is the text's SHA-256 hash, and the row keeps where Muxxy read it beside it (`read_from`).
  Muxxy reviews a version once by itself (`planner.document_review`, one row per version). A person's Review again on
  a version whose review finished reviews it again as the next round in the same row, told the earlier findings
  (`Document.may_review`). The review's row records where Muxxy read the version and who asked in the insert that
  starts it (`Document.extra`). Review again while a review runs says so (`said.DOCUMENT_REVIEW_RUNNING`).
- **Reviewers and limits.** The reviewers are the task policy's pull request reviewers, in order
  (`review_run.policy_reviewers`), as a plan review falls back to. The goal's owner's pick for reviews goes first
  ([Users](#users)). Each review may spend what a plan review may.
  Reviews Muxxy starts by itself stop at Document reviews Muxxy starts itself, on Configuration's Advanced tab
  (`document_review_rounds`). Its default is the spec type's round limit (`config/goal_types.json`,
  `spec.round_limit`, else 2, checked at startup with `fallback.py`). A person's Review again starts the count again.
- **Instructions.** The reviewer follows the locked skill `document-review` (`config/skills/document-review/`),
  which the run puts into the prompt (`review-document`). The run service wraps that task in `document-review-v1`, as
  it wraps a plan's review in `plan-review-v1`, telling the two apart by the task's kind (`tasks/kinds.py`, set by
  `review_run.start` from its subject). A run whose workflow started before every task stored its kind carries none,
  and is told apart by its pin and its title, as before (`activities._kind_before_kinds`, listed in
  `tests/test_compat.py`). The prompt holds as much of the document as a planning prompt
  holds (the planning setting `spec_chars`). A longer document is cut there, and the prompt and the goal page say so
  (`review-document-cut`, `shown_chars`). A later review gets the earlier findings, and marks each one fixed, revised
  or still open.
- **The findings.** They head the goal page's Overview (`GET /v1/goals/{id}/document-review`, drawn by
  `DocumentReview.tsx` with the plan review's `ReviewFindings`): the review run's `current`, with where the review
  stands, where Muxxy read the text and its groups, and its `story` (`planner/document_story.py`). The story says
  what each review found and what Muxxy did about it, with a link to each fix's pull request: "The first review found
  5 problems. Muxxy fixed all 5 in pull request #1852. The second review found no new problems." A fix whose pull
  request waits for its owner's merge says so, as the goal's needs ask for the merge (`document_story.merging`), and
  problems left open past the review are the ones its owner accepted: "You accepted the document with 2 problems still
  open." (`document_story.accepted`). It takes the place
  of the review's line and of the count of fixed findings. From an older planner, with no story, the goal's newest
  fix shows beside them with its line (`said.fix_line`, served by `document_improve.shown`). An epic or issue also gets one
  comment with them through `outbound.prepare`, posted as a decision (`trackers.base.post_decision`) so it reaches every
  tracker. Each finding opens in plain lines, there and on the page ([How a finding reads](#how-a-finding-reads)).
- **A finding that blocks.** The goal stays `reviewing` and waits. The need `review_document` (`actions.py`, served in
  `GET /v1/needs`) offers **Review again** (`POST /v1/goals/{id}/document-review`), which reads the document again
  and reviews it, and **Accept as it is** (`POST /v1/goals/{id}/document-review/accept`), which leaves the findings
  open and moves the goal on. Accept reads the document where it lives first, so the findings a merged fix applied
  read as revised before it counts the ones left open. When the review leaves a fix and has no fix of its own yet, the need offers a third,
  **Improve the document** (`POST /v1/goals/{id}/document-improve`), which moves the goal's stop on to `improve` and
  fixes it in a pull request. Both read one rule (`document_improve.improvable`, offered by `stages.Review.asks`), so a review whose fix merged never
  gets a second fix issue: Improve the document on it says the fix merged and to press Review again
  (`said.FIX_MERGED`). A review that did not finish waits with Review again and Accept as it is. A goal waits this way only
  when it stops after its review, or when the review leaves no fix; any other goal runs the improve stage at once.
  A question that blocks is asked even when the document changed since and Muxxy starts no more reviews by itself,
  since no review settles it (`document_review.asks`). With no such question, the goal then says that Muxxy
  reviewed the document as many times as it does without asking (`limit`, `said.review_limit`).
  The need also carries one line for each button (`buttons`, from `said.review_buttons`, built in `stages.Review.asks`).
  They follow the goal's autonomy (who merges, and at YOLO how many open questions Muxxy answers itself) and where the
  document lives (an epic or issue's description is edited as a new file). Improve applies every open finding with a
  fix or an answer (`document_improve.applies`), suggestions too. Each finding in `GET /v1/goals/{id}/document-review`
  carries the `passage` it is about (from the saved text, only when that text is the version reviewed) and, for a file,
  a `url` to the file at the reviewed commit and that passage's lines (`document_review.current`), so the owner reads
  each change before pressing Improve. `code_hosts.file_url` builds the link, as it builds every link to a file, and
  adds `?plain=1` for a file GitHub draws as a page, where a line's anchor does nothing. The console's own links come
  from `fileUrl` (`console/src/codeHost.ts`).
  Away from the goal's page, the need's button is **Open the findings**, which opens the
  goal at them, as Approve the plan opens the plan. Accept on a goal whose review never ran ends it "Accepted
  without a review" (`unreviewed`), and Accept while a review runs is answered that a review is running.
- **A question that blocks.** While one waits on the goal's owner, the need is `answer_document` in place of
  `review_document`. When the review also leaves a fix Muxxy starts by itself, Muxxy runs that fix first and asks the
  question after the next review. The need holds one question in the shape of a plan's question, kind `document`
  (`planner/document_questions.py` `question`), and says how many more there are. The question has a button for each
  answer, with what the answer changes. The one the review recommends comes first, marked Recommended, with why. When
  the reviewer offered no answers, Muxxy writes them and recommends none ([How a finding reads](#how-a-finding-reads)).
  Something else opens a field for the owner's own words, and a question that still has no answers has only that button,
  labeled Answer it. Review again and Accept as it is stand beside them, and so does Improve the document when there is
  something to fix. The goal's page and every list of needs draw the same buttons (`QuestionButtons.tsx`, which draws a
  plan's questions too).
  An answer goes to `POST /v1/goals/{id}/document-review/answers`, with the finding's id and either the option's
  number or the words. The finding keeps it (`review_run.answer`): the option, the words, who gave it, after which
  round, and when. That record alone settles a question. One that names no option the question offers, or holds no
  words, leaves it open (`review_run.answer_of`). The finding keeps its answer until a fix has written it into the
  document (`review_run.answered`), so Muxxy never asks again for an answer it has. A later review that says the question
  is still open keeps the answer (`review_run._said_again`). The question stays in the words the owner answered: a fix
  that review proposes for it, or another wording of the question, is left out. "Yes" to one wording may be "no" to
  another, and the fix is told the question beside the answer. An option the owner picked stays by its number while the
  question offers the same options, and in its own words once a later review offers others for the same question. The
  goal then goes on to the fix that writes the answer in.
  The route records the answer while no turn of the goal runs (`Deps.held`), and the goal's turn starts right after it.
  The turn moves the goal to improve and files the fix as Improve the document does, whatever stage the goal stops
  after. Each answer starts its fix at once, and Muxxy asks the questions left after the next review. When the document
  changed since its review, Muxxy reviews the changed document first. The review that follows a person's answer is that
  person's (`document_review.answered_by`), so it does not count against the reviews Muxxy starts by itself. No answer is
  taken while a review or a fix runs.
- **The end of the review.** With no finding that blocks, or once accepted, a goal that stops after its review
  pauses with its ending, `reviewed` or `accepted`, and offers Improve, Plan, and Plan and build. A goal that stops after its
  improvement moves to `improve` ([Improving a document](#improving-a-document)). Any other moves to `plan` and
  starts its planning run. A finding that blocks on a goal that stops later than its review runs the improve stage
  when the review leaves a fix, and waits as above when it does not. The planning prompt of a goal whose document went through review lists the findings still open
  (`plan-goal-review-findings`), for the plan to cover.
- **While it reviews.** The scheduler admits the goal's review runs and its fix tasks, by their kind
  (`tasks/kinds.py` `WHILE_REVIEWING`, the one list of what a reviewing goal runs), and no other task
  (`scheduler/admission.py` `_goal_hold`). That includes the tasks of its older fixes, so a person's
  Retry or Start over of the task of a fix Muxxy no longer runs (one left, landed or followed by a newer fix) runs
  nothing and points to the goal's page, whose steps depend on where the goal stands (`said.FIX_TASK_LEFT`,
  `tasks/service.py` `_fix_left`). Deprovisioning a user pauses their `reviewing` goals as it pauses the rest. Plan
  again, and a saved change to the goal, say to change the document and press Review again (`said.REVIEW_FIRST`).

The events are `document_review_started`, `document_review_finished`, `document_review_accepted`,
`document_question_answered` (the finding's id, the option's number or none, and whether a person or Muxxy answered)
and `goal_stage_moved`.

### Improving a document

A finding that blocks, on a `spec` goal that stops after `improve` or later, is fixed in a pull request
(`planner/document_improve.py`), and the fixed document is reviewed again. So is a review's advice when its owner
presses Improve this document. Each review that left a fix gets one row in `planner.document_fix`, keyed by the goal
and the review's round, and so one fix issue, never a second.

- **What leaves a fix.** A finding with a `Fix:` leaves one, and so does a question that has an answer
  (`document_improve.applies`). On a YOLO goal Muxxy answers a question itself when the review recommends an answer that
  keeps everything the document promises (`document_questions.itself`). Muxxy records that answer as it files the
  fix (`document_questions.answer_itself`), in the same record and with the same event as a person's. It answers no
  question twice: one that an earlier fix had waits on the goal's owner. Every other question waits on the owner too. When only questions
  with no answer block, Muxxy files no fix issue and the goal waits with the first one (`answer_document`). Improve the document on a goal that stops after its review
  moves its stop to `improve` and runs the stage (`POST /v1/goals/{id}/document-improve`); with nothing to fix it says
  so (`said.NOTHING_TO_IMPROVE`).
- **The fix issue.** Muxxy files it through `issue_builder.write` in the goal's tracker, with no label, so no goal
  takes it in by its label. Its body is this code's words (`said.fix_issue_body`): the document's path, the review it
  settles, acceptance checks and a `Paths:` line naming only the document. The draft carries its size, so it is never
  split. Its task is a `docs` task of kind `document_fix` (`tasks/kinds.py`) made through `sweep.new_task`, which
  makes a task of that kind only for a `reviewing` goal, and no other task for one: the review that asked for it
  stands in for the plan. That is the one task `sweep.new_task` makes for a goal with no approved plan. No task of
  another kind is ever made from a fix issue (`document_fix.filed_as`), and no sweep makes its canceled task again
  from the issue, known by its kind. Its one path is the document's file. Its seed is the document as Muxxy read
  it, when the pull request adds a new file: the Task API keeps it with the task, and serves it only from a read of its own
  (`GET /v1/tasks/{id}/seed`, which the edge takes only from a service), since it may hold a whole document and
  every list of tasks holds the task's row.
  The task's prompt holds the locked skill `document-improve` (`config/skills/document-improve/`),
  the document's place and the findings as written (`improve-document`), never the issue. An answered question comes
  with its answer (`improve-document-answer`), which the run writes into the document. When the answer needs a file that
  the document's own list of files to change lacks, the run adds the file to that list. The run chooses no answer: it
  leaves a question that has none as it is. The run service wraps it
  in `document-improve-v1`. The task counts against the goal's budget as any task does.
- **The pull request.** It changes one file. For a file source it is the document's file. For an epic, an issue or
  an upload it is a new `docs/<name>.md` in the goal's first repo (`document_lives.new_path`, with the goal's id added
  when that path holds a file). Its first commit holds the document as Muxxy read it: the run service makes it in the
  clone before the task's first run from the task's seed (`run_service/document_fix.py` `add_first`, through
  `CodeHost.add_first`), and the
  run's own change is its second. An attempt that finds that commit in the clone's history already, from an attempt
  before it, leaves the clone as it is, with the run's edits. Once the pull request merges, the goal's spec names the new file
  (`document_lives.moved_to`), and an epic or issue gets a comment that links the pull request, posted as a decision.
  Muxxy never edits its description.
- **Questions left open.** Questions with no answer go on the pull request in one comment, each with its line, which
  says to answer them on the goal's page (`CodeHost.comment`, through `outbound.prepare`). Each comment, this one and an epic's link, is marked once posted (`told_at`,
  `linked_at`) and kept while the pull request is the same, so one that fails is posted again alone.
- **Who merges.** The goal's autonomy decides, as for any task: at Chill and Standard the person merges, and at
  Assertive and YOLO Muxxy merges once checks and review pass. At every level, a fix whose pull request changes any
  other file is held for its owner (`document_fix.held`, and `held_local` for a local repo's merge); the owner's
  Merge on the task's page merges it, and so is a fix that names no one file. A held merge says who it waits on in one
  field of its answer,
  `MergeResult.held`: `improve` here, `operator` for a change to a path only an operator merges. The workflow records
  the kind for it (`failures.HELD_KINDS`: `improve_held`, `held_for_operator`), the failure reading holds it as one
  fact (`failures.Read.held`), and one rule picks what the Task Manager asks (`rules._HELD`: `improve_merge_held`,
  `merge_held`). A merge's answer recorded before the field says it in its detail's first words
  (`workflows.held_of`, listed in `tests/test_compat.py`). The Task Manager reads each fix task of a `reviewing` goal as an active goal's task, by its
  kind (`supervisor/loop.py` `_goal_state`): when it retries the task of a fix that ended without landing, the fix is
  under way again, as on a person's Retry. The run service knows a fix by the kind and the one path on its request, for
  the first commit and the hold alike. A request with no kind, from a run workflow that started before every task
  stored its kind, is known by the fix's row, as before (`run_service/document_fix.py` `_before_kinds`, listed in
  `tests/test_compat.py`).
- **The loop.** No sweep covers a `reviewing` goal, so each of its turns starts with the sweep's own watch
  (`sweep.watch_goal`, from `service.review_turn`): each open pull request no workflow watches is read, its checks
  recorded and its end recorded, which closes the fix's task once it merged and cancels it once it closed; then the
  goal's trackers are told how its tasks stand (`tracker_progress.write`, which covers every issue the goal holds and
  says each change once). The improve stage then reads the end its task recorded (`document_improve.turn`). The watch
  runs under the goal's lock, as a sweep does. A copy that does not lead skips it, so a request it serves during a
  deploy never waits for the lead, and the leading copy's next pass watches instead. What it could not do is kept for
  the goal's page under its own name and logged once while it stays the same (`swept`, `WATCH`). A `planning` goal is
  watched at its turns while the tracker of one of its fix issues is owed what the task says, as the database has it
  (`document_improve.tracker_owed`), so its fix issue hears what its review could not tell it, after a restart too.
  Once the goal neither reviews nor plans, what its watch could not do leaves its page and GET /v1/supervisor
  (`watched_only`). Nothing is written after a turn the planner's stop canceled.
  Jira and Muxxy's own tracker close an issue only when told. Where Muxxy's own tracker is set up, a GitHub goal's
  tracker is `WithOwn` (`trackers/router.py`), under which a GitHub issue takes only a close: the merge's done, and a
  close of an issue whose task found the work done. No planning run plans over a fix issue, open or closed: its
  task's kind says (`service.issues_found`).
  Once the
  pull request merges, the document lives where the fix put it (`Place.after_merge`), and the goal moves back to `review` (`document_flow.improve_turn`), reads the document where it lives and reviews it again. The
  first read since the merge (`read_at`), when it is at a version other than the one the fix's review read, leaves the
  findings the fix applied revised (`review_run.REVISED`, `document_improve.was_read`, which `document_lives.read` tells of every read): each one given it that ends
  with a fix or holds an answer. A question with no answer stays open, whatever the run wrote. So do the questions of a
  fix run that started before Muxxy recorded answers, and their owner answers them. A later read at another version is
  a later edit, which revises nothing. Nothing blocks on them, no plan lists them, and the next review gets
  them to mark fixed or still open. Muxxy asks again a question that is still open after a fix wrote its answer in. Every finding
  of a document that reads as it was stays open. A read that fails keeps the fix landed, with why, and the next pass reads it again, for ten
  minutes from the merge (`landed_at`, `document_improve.READ_AGAIN_SECONDS`). Meanwhile the goal's banner says its
  fix merged, and Review again and Accept as it is say why the read failed. Past that the goal moves back all the
  same, with why on the fix (`document_fix.unread`) and its findings open, since the saved text is still the one
  before the fix. So the goal waits with Review again and Accept as it is, and its need says the fix merged, why the
  read failed and what still blocks (`said.fix_unread`). The next read that works, at Review again or before the plan
  (`service.read_document`), clears why and revises the findings the fix applied. The fix lands only when its pull request merges. One that ends any other way (its
  pull request closed, its task failed or canceled, or closed with no merged pull request) waits with why: the need
  `improve_again` offers **Improve again** (the same issue's task runs again), Review again and Accept as it is. A
  failed task ends the fix only once nothing moves it on without a person (`actions.moving`): a retry the Task Manager
  takes keeps the fix under way, and a person's Retry on the task's page puts an ended fix back under way.
  Review again and Accept as it is leave the fix (`document_improve.leave`): its issue leaves the goal
  (`membership.leave`) and is closed as not planned after a comment that says why, so no plan plans over it and the
  goal can be met. A fix left for a review that is still the newest is filed anew if it runs again. Reviews Muxxy starts by itself stop at the round limit, and the goal then waits
  with Review again (`review_document`, with `limit`). A goal that stops after `improve` ends "Improved: ready to
  build" once a review after a landed fix finds nothing that blocks; any other goal goes on to its plan.
- **On the board.** The fix issue gets an ordinary card, and the stage line names Improve.

The events are `document_fix_filed` and `document_fix_ended`.

### Autonomy and approval

Autonomy says how much is done without asking. The console calls the levels Chill, Standard, Assertive and YOLO.

| Level | Plan approval | Task steps and merges |
|---|---|---|
| `ask` | An operator | The supervisor asks before each merge, send-back, retry or stronger model |
| `standard` | An operator | The supervisor takes those steps. A clean pull request waits for the operator |
| `full` | An operator | `standard`, with `auto_merge` on. Some work that would wait for a person is [set aside](#how-muxxy-decides) |
| `yolo` | The planner takes the plan's recommended step | `full`, except that Muxxy takes a stopped task's best move itself before it sets the task aside |

- Even at `ask`, the supervisor recovers tasks with no workflow, waits, and ends tasks whose pull request ended.
- A goal can take only a level in the task policy's `autonomy_modes`. YOLO is off until an admin adds it, and stops
  taking plan steps if they remove it.
- Setting `autonomy` sets `auto_merge`. Setting only `auto_merge` on gives `full`, or keeps `yolo`. Setting it off
  gives `standard`, or keeps `ask`.

### Choosing issues

A goal takes in open issues with its `label`, and issues an operator picks by ref. A Jira goal can instead take issues
assigned to Muxxy's account. Planning from a description or specification needs none of these. A goal keeps its [issue
tracker](#issue-trackers).

- Only one open goal can have an issue at a time. A goal that is met or canceled holds nothing: an issue it had moves
  to the goal that adds it. New goal and Add issues leave out an issue another open goal has, save the rest, and say
  which goal has it (`store.add_refs`, `said`). After an operator removes an issue from a goal, its label cannot
  bring it back to that goal. Adding it by its reference can.
- Saving a new goal is one transaction: the goal, its level, its issues and its spec commit together, or none of
  them does. The planner starts a planning goal's first planning run on its next pass when that run never started:
  the goal has no plan and no planning task (`plan_pass.first_run_missing`).
- An issue is one goal's at a time, whoever owns the goal. The look for the goal that holds it reads every user's
  goals, as one step of the caller's transaction (`store.holding`, `store.add_refs`, `db.step_as`). An issue an open
  goal holds is left out of a new goal, and the answer says so. A goal started from another goal's
  [What's left](#whats-left) takes every issue it was given or is not saved. An ended goal's issue moves to the new
  goal. A goal of another person is told of as "another person's goal", never by name (`owners.named_goal`).
- Muxxy picks up only issues in their pick-up status ([Picking up](#picking-up)). The issue builder moves every issue
  Muxxy files to it ([Filing an issue](#filing-an-issue)).
- An issue leaves its goal through one module, `planner/membership.py`. Removing it, Change goal's save, a change of
  the goal's repos, an undone split and the tracker closing it all end its task by one rule (`membership.end_task`):
  every task that is not closed or canceled is canceled, a failed one included, and a closed or canceled one keeps its status for spend and history. If the task
  has an open pull request, removal needs `force` and leaves the pull request open. `membership.left` sends
  `issue_dropped`, once, and `store.mark_removed` is the one write.
- A goal's current work leaves out the tasks whose issue left it (`membership.current`, which `membership.gone` reads
  in one look at the links): needs, the goal's standing, the Overview's counts, the goal being met and Unstick. The
  Task Manager treats such a task's goal as ended (`rules.GOALS` "left"), so it takes no move on it and asks nobody.
  Spend and history read every task the goal made. `tests/planner/test_membership_readers.py` fails a read of a goal's
  tasks by `goal_id` that does neither.
- The goal's Work tab lists the issues taken out of it under Removed (`GET /v1/goals/{id}/removed`), each with Add
  back, which holds it again through the add route. A goal's label never brings a removed issue back.
- The Remove dialog can also close the issue as won't do (`planner/close_removed.py`), after a comment that says who
  removed it. GitHub closes it as not planned. A Jira project moves it to its `unplanned_status`, "When closing
  without doing it", or to Won't Do when the project sets none.
- Jira's sign-in goes only to an https `*.atlassian.net` host, or one in `MH_JIRA_ALLOWED_HOSTS`. Muxxy checks this on
  save and before each request.

### Picking up

A tracker's `ready_status()` gives its project's pick-up state as one of three answers (`trackers.base.Pickup`):

- **No statuses** (`NO_STATUS`): GitHub and Muxxy's own tracker. An open issue is ready.
- **Not chosen** (`UNSET`): a Jira project whose `pickup_status` is empty. Nothing in it is ready. An open issue there
  waits for `NOT_CHOSEN` (`(no pick-up status)`) in its `awaits_status`.
- **Chosen** (`CHOSEN`): the status by name. An open issue in another status waits for it.

One test decides for every goal whether it takes an issue in: `ready.waits`. An issue that waits stays where it is, gets
no task and is in no plan. Muxxy writes nothing into it either: the issue builder makes it ready once it is in its
pick-up status ([Taking in an issue](#taking-in-an-issue)). Only work that has begun settles an issue whatever its
status: one with a task, and one the goal's approved plan took in (`planned_at`), since Muxxy moves an issue through its
statuses as it works. A part of an issue this goal split is not held: the issue builder wrote it in its pick-up status.
Muxxy writes the plan's record and the split's before it moves the issue, so neither settles an issue on the retry list
(`filings.waiting_refs`). A goal's sweep leaves that issue waiting, with no task, until a recheck moves it. With a
task, the recheck would stop trying (`started`). A list that cannot be read counts the issue as on it
(`ready.unmoved`). A new plan still reads the issue, so it plans no copy of it.

A person's choice moves the issue first, then Muxxy takes it in from its pick-up status like any other issue
(`ready.move_in`, one try through `filings.move_chosen`):

- **Include**, on the goal's issues that aren't ready (`POST /v1/goals/{id}/issues/statuses`). An issue that did not
  move still waits. `not_moved` gives the reason, which the dialog shows beside its button. Leave out keeps the issue
  waiting, and the goal goes on without it. A YOLO goal asks nobody and goes on without them.
- **A pick by hand**, in New goal and Add issues. An issue that did not move waits, and `said` says why.
- **Run as written** on a held issue, also as a set-aside issue's button. When the move fails, the hold stays and the
  error says why.

A move that worked takes the issue off the retry list ([Filing an issue](#filing-an-issue)). One that failed is not
added to it: the person who pressed sees the reason.

While a project's pick-up status is not chosen, a goal on it takes in nothing and plans nothing, whatever its autonomy:

- `plan_one` waits, and the goal stays in planning. The plan says why (`stopped`).
- Its Needs you has `choose_pickup`, a need its owner sees.
- The deployment's Needs you lists the project's setting once (`filings.pickup_read`, `fallback.unset`), also as
  `choose_pickup`. Its button opens Issue trackers.

`ready.chosen` is the one check that refuses such a project. It raises `NoPickupStatus`, a tracker setting error whose
text says where a sysadmin chooses one. These call it:

- the issue builder, before it files or pays for anything;
- a plan's approval when the plan has new tasks;
- New goal, which the Self-healing system card saves through.

The console shows an Open Issue trackers button beside that error (`components/Failed.tsx`). Change goal cannot change
a goal's tracker or project, so no other step checks it. The Jira setting shows an empty pick-up status as
"None, so Muxxy picks up nothing".

### Picking repos

Every repo list a picker shows has one order, worked out where the planner reads it: `GET /v1/repos` and
`GET /v1/repos/available` pass their rows through `recent_repos.ordered` (`planner/recent_repos.py`). The repos
the asker's own goals and tasks worked in come first, newest first. The rest keep the order they had. A console
user's list is their own work only; a service's own call reads everyone's. No picker sorts again. Every repo
picker in the console is `RepoPick` (`console/src/features/goals/RepoPick.tsx`), which takes `one` for a single
choice (Settings, Add repository, a specification's repo) and keeps the order it is given.

A Muxxy dev's goal that names Muxxy's own repo names no other (`muxxy_devs.why_not_together`). A goal has one GitHub
access for all its repos, and a Muxxy dev's is the App's there and their own elsewhere. The goal's owner decides this,
whoever makes the change. A sysadmin's goal uses their connection on every repo, so it may name Muxxy's repo beside any
other. Only a repo the change adds can be refused: a list that stays the same or loses repos always saves. The save
answers 422, names the repo being added, and says to start another goal for it.

A Muxxy dev's list of repos holds Muxxy's own repo by their role (`planner/dev_repo.py`), as one they can push to. The
App reads what the list says of it. `reach.py` adds it, so every picker, the label watch and the pick of a goal's
repos see it. A user's list never holds it unless their own GitHub access does, and a goal of theirs that names it gets an error.

A goal with no repos cannot be planned. Before `plan_one` (`planner/service.py`) plans one, `repo_pick.pick`
(`planner/repo_pick.py`) asks one model, under the job `write`, which of the owner's writable repos the goal
needs. The model reads the goal's title, statement and specification text, and each repo's name, description,
language and last push, as data. The repos are those `reach.offered` lists for the owner with `write` access,
most recently pushed first, at most `repo_pick.max_repos` of `config/planner.json`. When the model names a repo that
is not in that list, `ai.ask` asks it again and says which name is not there. When the asks run out, Muxxy keeps the
listed repos of every answer and drops the rest, so a repo the first answer named is never lost. Each reason goes
through `outbound.plain`.

The save takes every pick for a Muxxy dev's goal. When its picked issues are in Muxxy's own repo, the goal gets that
repo and `repo_pick.pick` asks no model. When they are in another repo, the model never sees Muxxy's. When they are in
both, the pick names none, and Needs you asks the owner to choose. When the model names both, the one it named first
decides, and that repo's reason says to start another goal for the rest. A goal whose owner may not work in Muxxy's own
repo is never offered it, whatever their GitHub account can push to.

`plan_one` saves the answer through `change_with` as the goal's `repos` and `repo_reasons`, so `goal_changed`
records them, and then plans as it does for any goal. Every failure, including a GitHub connection that cannot
be read, raises `PlanError`, which `plan_one` logs once and retries at its next pass. An answer with no listed
repo saves `repo_reasons` as `{}` and leaves the repos empty. `plan_one` then asks the model no more, and the
action `no_repo_found` (`planner/actions.py`) tells the goal's owner that Muxxy found no repo. Its button opens
the Change goal page at its repos step. The Repos row of the goal's Overview shows the repos and Muxxy's reasons.

A console user may also create a goal with no repos. `POST /v1/goals` allows that only with their own GitHub
access (`owners.asking()` is set and GitHub sign-in is set up), for a goal planned from its description or from
a specification sent as text, or one with picked issues. A request that gives only a description is planned from
it ([Goal types](#goal-types)). Any other request with no repos is refused with "Pick its repos: a goal that
takes issues by label or by key, or plans from a specification issue, needs them." A goal that watches a label
is not refused ("Watching a label", below). For an allowed request the route calls `repo_pick.pick` under the
request's `Work` before it saves, with the goal's title, statement and specification text, then saves the goal
with the picked repos and sets their `repo_reasons`. When the pick fails or names no repo, the route refuses the
request with the pick's reason and saves nothing, so a stored goal always has a repo. New goal leaves
Repositories optional for these goals, and the goal page shows each picked repo's reason.

**An issue whose code is in another repo** (`planner/issue_repo.py`). A goal's repos can be wrong for one of its
issues: New goal fills in the last goal's repos, and a Jira issue that names no repo takes the goal's one repo
unchecked (`trackers/jira.py`, `repo_for`). The planning run reads the goal's repos and is the first to see it. Its
prompt has it leave the issue out with a reason that starts "In another repo:", which is the decision kind
`other_repo` (`plans.OPENINGS`). What follows depends on the issue's tracker. Each tracker says whether an issue's
repo comes from its goal (`Supported.repo_from_goal`, `trackers/base.py`): Jira's does, since its issues are in
projects. A GitHub issue is in a repo and its work is done there, so one whose code is elsewhere is left out as
any issue is, with the reason on the Plan page.

For an issue whose repo comes from its goal (`plans.left_for_repo`), `issue_repo.hold` holds it as `no_repo` in
the commit that saves the plan, before anyone approves it, and keeps the repos the run read (the planning task's
`repo` and `reads`) as `planner.issue_link.not_in_repos` (migration 0108). A label's issue the goal has not swept
in gets its link there, as an issue left for a person does. The recorded reason starts "a plan found its code is
not in the goal's repos", then names them and gives the planner's words. A plan whose every issue is held so is
valid, and approving it changes nothing for the issue. While every one of the goal's repos is ruled out for the
issue (`issue_repo.elsewhere`), no planning run is given it (`issues_found`), and the sweep leaves its recorded
reason in place.

The hold clears the issue's `planned_at`, so an earlier plan that kept it no longer covers it (`plan_covers`): it
runs only once a plan made after it has its repo keeps it.

The hold's need is `choose_repo` (`actions.lifted_by`, `issue_repo.ruled_out`), and its buttons are Change the
goal's repos, Remove from the goal and Open the issue (`actions.LIFT_BUTTONS`). An issue held for its repo because
its own text names none keeps `edit_issue`: a change of the goal's repos does not place it.

The `choose_repo` need has no Done: that closes an issue as done, and nobody did this work. Its first button
opens the Change goal page at its repos step, where the `no_repo_found` need opens too. Naming the repo in
the issue's own text lifts the hold as before (`sweep._take_in_one`).

`PATCH /v1/goals/{id}` also takes `adversarial_review` (a boolean; null leaves it as it is). The route saves it with
`plan_review.set_enabled`, not `store.update`, before it answers the goal. A PATCH may send only that field.

A change of a goal's repos (`PATCH /v1/goals/{id}`) lets go of each unstarted issue outside the new repos, except
one held as `no_repo`: the repo on its link only stands in for one, so the link takes the goal's first repo
(`store.update`). The route then calls `issue_repo.place`: an issue with exactly one of the goal's repos that no
plan ruled out goes there (`store.place_link`), with the reason "A plan found its code is not in <repos>, which
leaves this repo." With two left, or none, it stays held, since Muxxy never guesses where work runs. When an
issue was placed, the route saves "The goal's repos changed: plan <issue> in <repo>." as a change to the goal
(`goal_changes.add`) and starts the revising run a described change starts (`goal_changes_apply.applier`), so the
new plan decides on the issue. A watching goal's next intake plans it instead. When the run does not start, the
planner logs an error, the change stays saved, and the issue is held as `after_plan`, whose need offers Plan
again.

An issue whose tracker names no repo works in the repo Muxxy gave it, the one its link holds with `repo_reason`
while the goal still names it (`issue_repo.given`): the sweep runs it there, whether its label or its key brought
it in (`sweep._take_in_one`), and a planning run plans it there (`issues_found`).

### Planning

A planning run is a `task_type: plan` task. It reads the goal, its specification and issues, and a checkout of every repo
of the goal: the first at `/workspace`, the others read-only at `/repos/<owner>/<name>`. A plan review run reads the same. It changes no file and opens no pull request. Its prompt treats specifications and issues as data. Each
result or edit is a new plan version. A plan has drafts of new issues, decisions to keep, leave out or split existing
ones, gaps it doesn't cover, and notes for after the release.

`plans.validate` checks the plan, and `planner/draft_sizes.py` sizes its drafts, six at a time, with their starts
spaced by the sizing pace. Until the plan is saved, `planning.step` holds the step under way (reading the run's drafts,
sizing them, the writing pass), and the Plan tab's decision says it in place of the run writing the plan. The planner
records each step as it begins (`plan_collecting`), which the open tab reads the plan for. A plan with any reason in `invalid` can't be approved. Those reasons go back to the planning model, so they name its draft ids. People read
`plans.said` instead, served as `invalid_said`: tasks by title, issues by key. The Plan page, the decision bar and
Needs you show only that. While a new version is being written, the last version's reasons are hidden. The planner gets at most `resize_rounds` runs (two by default) to fix sizing problems. Asking for a
new plan returns an `active` goal to `planning`, so no coding task starts until it's approved.

**What a planning run is told of each issue.** The prompt lists the goal's open issues, each with its ref, repo, title
and text (`planning._issues`). When an issue has no acceptance checks or no `Paths:` line, a note from Muxxy stands
under its heading. The note names what is missing and the `plan_issue` fields that give it (`plan-goal-issue-lacks`).
Muxxy reads both parts by their exact form (`issue_text.lacking`), so an issue that names its files in a sentence still
gets the note. An issue with both parts gets no note. An outsider's issue whose text is withheld gets none either
(`planning.is_withheld`), since the note would tell of the hidden text. A revising run gets the same list. A plan may
keep an issue and leave a part missing.

**What a kept issue gains.** A planning run may add to a kept issue the commands that prove it done and the files it
touches: `issue_planned` v2 carries `checks` and `paths` beside v1's fields, and `plans.clean_item` keeps them for a
`keep` only. A v1 event reads as before. `plan_view.added` lists them for each kept issue, and every page that draws a
plan's issues (`IssueDecisions`) shows them under the issue as "Muxxy added". Approving the plan, by a person or by a
YOLO goal's own decision, writes them to the ticket before it becomes a task (`plan_api.add_planned_parts`). The writer
is the issue builder's (`issue_builder.write_sections`), which Fix with AI and an issue a goal takes in use too:
`Tracker.add_section` through `outbound.prepare`, as Muxxy's words. Their provenance line names the goal as a comment's
does (`issue_builder.signed_in`), so the issue never reads as one the goal created. Checks go under `Acceptance checks`,
or `More acceptance checks` when the ticket has that heading, and paths under `Paths` or `More paths`. Approval writes
each check and path that Muxxy does not read in the ticket yet (`completing.plan_adds`, which Fix with AI's draft uses
too). A command in backticks inside one of the ticket's checks counts as read, such as "`make test` passes". Approval
also writes one that only a sentence elsewhere names, since Muxxy reads both parts by their exact form. It never writes
again what Muxxy already reads there, its own earlier sections included, so an approval that resumes adds nothing.
The issue is then sized again so its card updates. A ticket whose task has not ended is left as it is, as Fix with AI
leaves it (`IssueInRun`). A ticket the tracker refuses is logged and left as it was: the approval goes on.

**Fix with AI drafts from the repo.** `fix_issue.fix_draft` first offers what the goal's latest plan added to the ticket
(`plan_view.added`) and the ticket lacks, with no model call. The model drafts only the marked parts that leaves.
The drafting is its own module, `planner/completing.py`, apart from the routes: the model call (`draft_fix`), its
prompt and `issue_fixing` settings, the sections' text, and the repo's tree. `completing.complete` is the one drafting
step, which Fix with AI and the issue builder both call: it reads the paths the goal's other issues name, the repo's
default checks and, for paths, the repo's tree, then records `issue_fix_drafted` with the cost. A `FixError` says why
apart from what to do (`what`, `do`), so each caller says its own next step: Fix with AI says to try again or write
the parts in the tracker.
The answer's schema is built from the parts the call asks for (`completing.schema_for`): it holds those and no other,
each required. An answer with a part missing is asked for again, told which thing happened: the model left the part
empty, or the repo has none of the paths it named. When the last answer lacks a part too, a `FixError` says the same.
For a `Paths` part, the draft's input holds the repo's files read with `code_hosts.of(work).tree(repo)`, cut to the
ones whose names share words with the ticket and to `issue_fixing.body_chars`. They travel in the `repo` value of
`fix-issue-input` as `files_in_repo`, so the prompt keeps its values. A drafted path that is not in the tree is dropped
before the draft is shown. When an issue lacks its paths and no answer gave one the repo has, its paths are the ones
its title and text name that are in the tree, in that order and 20 at most (`completing.named_paths`). A doubted `Paths` part
takes none from the text, which names the paths in doubt. A tree that cannot be read is logged. The draft then goes
without the file list and the check, and takes no path from the text.

**Later work.** A plan holds at most Most new tasks in one plan (`max_new_tasks`, Advanced, 5 by default): the ones that
come first. The planning run names the rest among its gaps, one line each, starting `Later:`. `planning.gather` moves
those lines to the nullable column `planner.plan.later`, so they ask the operator nothing, and
`GET /v1/goals/{id}/plan` returns them as `plan.later`. A run that writes more tasks than a plan holds keeps the first
in dependency order, and the titles of the others become later lines (`later_work.cut`). A task that replaces a split
issue always stays and isn't counted. The plan's reviewer reads the lines, so a requirement they cover is no missing
step. An edit, a suggested fix, a resize and Plan again keep the lines unless they name new ones.

When the goal's tasks have ended and its newest plan names later work, the sweep leaves the goal `active` and
`later_work.start` starts a planning run with the external ref `plan:<goal>:<version>:later`, at every autonomy level.
The goal goes back to `planning`. That run is told the lines and how each of the goal's issues ended, and reads the
repository as it then is. Its plan is sized, reviewed and approved like any plan. A later run that writes no task ends
the chain: the planner sends the goal back to work without asking, and the next sweep ends it. Lines such a run still
named become gaps that start `Not planned:`. A goal that only plans and a watching goal are planned whole
(`planner/later_work.py`). The Plan page compares a plan with no version from before the last one whose tasks became
issues (`plan_view.baseline`), so a later plan never shows the built plan's tasks as removed.
The plan's figures (`plan_view.glance`) count every task it runs: its new drafts and each picked issue it keeps
to run as it is. A plan waiting for approval below YOLO ends its sentence with "Approve the plan to start its N tasks."

Each later run counts against the goal's budget and the 20 runs an hour one goal may start. For a goal with a budget,
a later run also starts the count of what planning spends unasked again (`planning_spend.refusal`). A goal with no
budget keeps one count.

**Goal changes.** A person describes a change to a goal with `POST /v1/goals/{id}/changes` (`{"text"}`, up to 4000
characters), or with a note on Plan again. Both go through `goal_changes.add` (`planner/goal_changes.py`), which appends
`{"text", "by", "at", "plan_version"}` to the nullable column `planner.goal.changes` and emits `goal_change_asked`.
`plan_version` stays null until a plan takes the change in. A met or canceled goal refuses a change with "reopen it
first" (409). `GET /v1/goals/{id}` returns `changes`, oldest first.

`GET /v1/goals/{id}/change` says what saving a change would do (`planner/goal_edits.py`), from the query `repos`,
`refs`, `drop`, `label` and `described`. It answers `removed`, `added`, `dropped` (each issue in `drop` that the goal holds,
with `text`, what removing it does to its task), `running` (started tasks in a removed repo),
`not_started` (issues there with no task, or a queued or blocked one, with `created`), `plan` (`none`, `now`,
`waits` or `kept`, with `why`), `planning_usd` and `refused`. It changes nothing and calls no model. A met or canceled
goal answers 409. The save calls the same `what_happens`.

`POST /v1/goals/{id}/change` saves a whole change and plans the goal once (`planner/goal_save.py`). The body is
`fields` (the `GoalPatch` fields plus `repo_reasons`; a setting fixed at creation is refused with 422), `refs`, `text`
(up to 4000 characters), `drop` (issues to take out of the goal), `running` (`cancel` or `finish`) and
`close_not_started`. Under the goal's sweep lock it
works out the change with `what_happens` and refuses any reason in `refused`, or a removed repo with started tasks
and no `running`. With `close_not_started` it first closes the issues in `not_started` that the goal created, as not
planned, through `cancel_issues.close_created` with a comment that says the person moved the goal off the repo. Those
with no task are closed first because the save then drops their rows. It then saves the fields, places issues held for
their repo, looks at a changed budget (`budget_api.changed`), and takes each `not_started` issue with a queued or
blocked task out of the goal through the function `DELETE /v1/goals/{id}/issues/{ref}` also calls, which cancels the
task. With `running: cancel` it does the same, with `force`, for each task in `running`, and closes each of its open
pull requests with `close_pull_request`; the comment goes through `outbound.prepare`. With `finish` those tasks go
on and their issues stay. It also takes each issue in `drop` out through that function, with `force`. It then adds `refs` with no sweep and reads the goal again. When that goal plans again, it
saves one note (`goal_changes.add`) with `text` and a line for each repo, label and issue change, and starts one run.
The answer is the goal, `said` and `done` (`tasks_canceled`, `pull_requests_closed`, `issues_closed`, `errors`). A
refusal from the task service, the code host or the tracker adds a line to `errors` and a warning that names the goal;
the saved fields stay saved. Work already ended is skipped and not counted again. Sending the same
change twice notes nothing twice. It records `goal_changed`, `issue_dropped`, `goal_change_asked` and no new event.

**Watch columns.** Three nullable columns hold the label watch. `planner.goal.watch`
is JSON, `{"repos", "since", "stopped_at"}`. `planner.goal.intake_at` is when the goal's open intake started.
`planner.issue_link.repo_reason` is why the planner chose the issue's repo. `store.set_watch`, `store.set_intake`
and `store.set_link_repo_reason` save them, and `store.place_link` gives an issue held for its repo the repo and
the reason together. `store.watching_goals` lists open goals whose watch has no `stopped_at`,
oldest `since` first. `planner.goal.watch` is set by the route below. `repo_reason` is set by the label watch below. `intake_at` is set by the intake below.

**Watching a label.** `POST /v1/goals` takes `watch` (`{"repos": [...]}`) for a goal with a label
(`planner/watch.py`). Such a goal may name no repo, since its repos are the ones its issues are in. The route saves
`watch` as `{"repos", "since": <now>, "stopped_at": null}`, with the title "Issues labeled <label>" and the
statement "Fix each open issue labeled <label> as it appears." It refuses a title or statement other than those.
It refuses a watching goal with no `max_usd`, one
saved while the budget policy is `track`, one planned from its description or a specification, and one that stops
before Build. It
also refuses one whose label another open goal watches in the same place: the same Jira project, or a GitHub repo
the two share. A watch with no repo limit covers every GitHub repo. The look reads every goal as
`Work.for_deployment`, and the refusal names the other goal only to its owner. Starting the goal saves an empty plan
approved by the person who started it (`plans.save_watching`), and the goal is `active` at once. No planning run
starts until an issue comes: `plan_one` leaves a watching goal with no issue as it is. `plans.problems` still
refuses an empty plan for any other goal. `POST /v1/goals/{id}/watch` with `{"on": false}` sets `stopped_at`;
`{"on": true}` clears it while the goal is open, after the same look for another goal. Each change emits
`goal_watch_set` (`goal_id`, `on`, `by`). `GET /v1/goals/{id}` serves `watch` with `last`, `{"at", "refs"}`: the
planner's latest `issue_added` events, those within five minutes of the newest, or null when it took none in. The
sweep never meets a goal that watches, and reads no label for a goal with `watch`: it takes in the issues added to
it, as it does for issues added by key. An issue whose tracker cannot tell its repo works in the repo the planner
picked for it, the one its link holds with `repo_reason` (`issue_repo.given`). The sweep holds an issue as
`no_repo` only when it has neither. It once read each issue again and held every picked issue of a goal with two
repos, which asked the owner what the watch had decided. Once the goal stops watching, it is met when its work ends, and one that
stopped before any issue came is met once none of its tasks has work left.

**The label watch** (`planner/label_watch.py`) is the one reader of a watching goal's label. The planner starts it
with `passes.every("label watch", ...)`, which asks its pace before each wait: How often label-watching goals look for
new issues, on Configuration's Advanced tab (`label_watch_seconds`: 0, or 60 to 3600 seconds). Its default is
`MH_LABEL_WATCH_SECONDS`, else 300; a bad value there falls back to 300 and is logged as an error that names it
(`fallback.py`). The pass always runs: at 0 a turn looks at no goal and the next wait is a minute, so a value saved
later starts the looks with no restart. A saved configuration and a changed watch each start a turn at once
(`config_changed`, `goal_watch_set`), and a shorter pace holds from that turn. Each turn takes `store.watching_goals`, oldest
watch first, and looks at each goal (`label_watch.look`) as `Work.for_goal` in its own `passes.part`, so one goal's
failure never stops the next. The planner service also looks at one goal at once, behind the request
(`passes.once("label watch of one goal", ...)`): when a watching goal is created, when its watch is turned on
again, and when it resumes. `POST /v1/goals/{id}/sweep` (Check for new issues now) waits for a look of a watching
goal before it sweeps, and its answer's `errors` start with what the look could not do. Only an active goal that watches a label is offered the button
(`goal_moves.for_goal`). A goal is looked at by one
look at a time (`Hooks.looking`): a second that starts while one runs does nothing. A paused goal is skipped. For
a goal that is not paused a look:

1. Reads the open issues with the label: `Tracker.list_labeled(label, repos)`, where `repos` is the watch's limit.
   Muxxy's own tracker reads its table. A read that still fails after the transport's retries goes into the goal's
   sweep errors (`service.swept`), nobody is asked, and the next turn reads again. A read that succeeds records
   when, as `read_at` in the goal's `watch`, with one UPDATE that merges the key so a concurrent Stop watching is
   kept; a failed read records nothing. `watch.served` passes `read_at` through. The first time a look sets it, it emits `goal_changed` with `changes.watch.read_at`, so an open goal page reads the goal again. The console says the goal is
   reading the label's issues until `read_at` is set, and shows "No open issues" only after. A goal from before
   `read_at` counts as read when its `last` is set or its `since` is older than one watch turn (300 seconds).
2. Routes each issue by `store.link`. No link, or a link to a goal that has ended, joins this goal. A link to
   another open goal stays there, so an issue with two watched labels goes to the goal that has watched longer. This
   goal's dropped link stays out and never goes through `store.add_refs`, which would clear the plan's decision.
   This goal's closed link goes back to open with no task and no plan decision (`store.reopen_link`), and the goal is
   swept, so planning runs again. When a plan keeps the issue, `sweep.new_task` finds the closed task that
   `tasks.create` answers with and calls the Task API's `reopen` in place of making a task. This goal's open link
   held as `no_repo`, with no task, is placed again by step 3 when there is something new to go on: the issue now
   names a repo, or its link has a `repo_reason` for a pick that was never used. `store.place_link` then saves the
   repo and lifts the hold, and the goal is swept. A second pick that names no repo clears `repo_reason`, so no
   model is asked about the issue again until its text names a repo.
3. Gives it a repo. A GitHub issue stays in its own repo. An issue of Muxxy's own tracker stays in its own repo too, and is left alone when the owner cannot push there. Any other names its repo
   with a `Repo:` line or a `repo:<name>` label, checked against the repos the owner can push to
   (`reach.offered`) and the watch's limit. One that names none goes to `repo_pick.place`, which asks one model
   (job `write`, prompts `place-issue-goal` and `place-issue-goal-input`) for the one repo the issue's work is done in. The
   model gets the issue's title and text, the repos the owner can push to within the limit, and where the owner's
   earlier issues of the same tracker project did their work (`store.repos_of_earlier`): each repo with how many
   of them became a task there and the titles of the latest. Earlier issues weigh more than a repo's name or
   description, which alone sent issues to the wrong repo. The repo and its reason are kept on the link
   (`issue_link.repo`, `issue_link.repo_reason`). When the model names a repo it was not offered, `ai.ask` asks it
   again, as for a goal's repos ([Picking repos](#picking-repos)). If its last answer still names one, there is no pick.
   No pick, or a named repo the owner cannot push to, joins the
   goal held as `no_repo`, with a reason that says which. An issue that is in or names a repo outside the limit is
   left alone. A repo a Muxxy dev's goal cannot add beside the ones it has (`muxxy_devs.apart`) is not offered to
   the model. The watch holds an
   issue that is in or names one as `no_repo` too, and records that repo (`held_repo`). The issue's card says to remove
   it from this goal and pick it in a new goal for that repo.
4. Adds it. A repo new to the goal joins its `repos` through `change_with` (a `goal_changed` event). The issue joins
   through `store.add_refs`, with an `issue_added` event from the planner, and the goal is swept at once.

A sweep of a watching goal reads from the tracker only the issues that are open or whose task has not ended
(`sweep._record_closed`), so the sweep does not grow with the goal. The hourly follow-up
(`sweep.follow_up_goal`) covers an active watching goal too, and refreshes the title and labels of each closed
issue whose task ended, as it does for a met goal's issues. A watching goal that is paused, stalled or canceled has no sweep, so
its follow-up is the full one.

**The intake** (`planner/intake.py`) plans a watching goal's new issues while the goal stays `active` and its tasks
run. A watching goal never moves to `planning`. When the sweep of an active watching goal holds an issue no plan
decided on, `service.sweep_one` starts one if `intake.due`: no open intake, no planning task, and budget left. It
does so at every autonomy level, and asks nobody. Starting sets `intake_at` (`store.set_intake`) and runs
`plan-goal-v2`, unchanged, through `planning.start` as Muxxy's own run. The run gets the open issues no plan decided
on, at most `max_issues`, oldest first, read through `issues_to_plan`, so an outsider's text is withheld. It works
in the repos those issues name (`planning.intake_repos`). An issue that joins while the intake is open is left for
the next one. Each such issue is held as `after_plan` with "Muxxy is planning it." (`intake.HELD`), and the hold
lifts by itself (`issue_standing.lifter`), so only the plan asks. At Assertive and YOLO a goal that watches no label
plans such an issue again by itself, so `lifter` gives the same answer there, as it does while any goal is being
planned. The card follows the same rule: no Plan again button, and its sentence says Muxxy is planning the issue. The
goal's line counts the issue as moving. `plan_pass.planning` is true while `intake_at` is set: the planner's turn collects, reviews and suggests fixes as for any plan, the goal serves `planning`, and the
scheduler still admits its tasks (`_goal_hold` holds only a goal whose status is `planning`). While its run
drafts, the Plan page says new issues wait for its plan and the goal's other tasks keep running. Between setting
`intake_at` and recording the planning task, the newest plan is the one approved before the intake
(`intake.starting`): the planner's turn does nothing, no page or need offers to approve it, and the approve route
refuses it. Approving it there would close the intake and leave its run uncollected. If the planner stops in
that window, the intake opened before the new process started (`intake.SINCE`). No start is in flight for it
(`intake.stranded`). The next sweep starts its run again with the same `intake_at`. The run's `external_ref` finds
the task the stopped planner may have made. The result is the
next plan version. `plans.problems` accepts an intake plan that leaves out every issue. A task in a plan may wait on an issue outside the plan in any tracker (`jira:VL-12`, `github:owner/repo#12`, `mh:i-0123456789ab`): `trackers/refs.py` asks each adapter's `parse_ref`. `plans.save` writes a plain `owner/repo#12` or `VL-12` as its full ref. Each problem names the drafts and issue refs it is about, and none for a problem of the whole plan. YOLO approves it with
`yolo.step`; at the other levels the owner approves it from Needs you or the Plan page.

An intake's plan with a problem the planner did not fix holds only the issues that problem is about
(`planner/plan_holds.py`). YOLO first plans again, at most twice (`yolo.SOUND_AFTER`). The other levels go on at once,
as the run's plan is collected (`plan_holds.collected`). It applies only when every reason the plan cannot be
approved is a `plans.problems` problem: a task too large still waits for the owner. `sound.part` with `hold` takes
each issue a problem names out of the plan, with all that waits on it and the whole of a split it is part of. The
rest is saved as the next version (`planning.edit` with its `issues`). YOLO approves it, and the other levels ask
the owner to. Each issue taken out stays in the goal, held with the kind `plan_problem`. Its reason starts "Muxxy
could not plan it:" and names the problem, and its card offers Plan again (`plan_again_issue`) and Open the issue
(`actions.HOLD_BUTTONS`). A wait on a name no plan or issue has is said with that name, and its need asks for Plan
again. An issue held only because it waits on a held issue records that issue as its cause (`issue_link.held_cause`,
`held_wait:<ref>`). Its card reads the cause (`plan_holds.awaited`), says that issue's key and offers no button. It is
no need, because the wait ends by itself. It stays held only while the issue it waits on is open in the same goal, not
removed, and itself held as `plan_problem` (`plan_holds.release_over`). The rule repeats until it frees nothing, so a
chain of waits ends in one call. The sweep runs it before it takes in the goal's issues (`plan_holds.release_ended`),
so the same sweep starts the intake that plans what it freed. A close that a sweep records frees its waiters at the
next sweep, which the recorded close starts. Each lift of a hold runs the rule too, in the same transaction. When no
part is sound, every issue in the plan is held the same way and the intake ends (`intake.close`), so the next sweep
plans the issues that joined since. `intake.refs` leaves a held issue out, so no sweep plans it by itself. The first sweep after the hold keeps a hash of its text (`issue_link.held_text_hash`).
When the text changes, the sweep lifts the hold (`plan_holds.still_held`) and the next intake plans it. A hold whose
cause is a wait on something that "isn't in the plan" (`plans.cause_of`, kept in `issue_link.held_cause` when
the issue is held) also lifts on the sweep, once,
with no change, since a wait on an earlier plan's task is met by the rules of `planning.named_before`.
`issue_link.hold_auto_lifted` records the lift. If the next plan holds the issue for the same problem, it stays
held until its text changes or Plan again is pressed, which clear the record. Other plan problems never lift
unasked. Plan again
on the card lifts the hold too (`plan_holds.lift`, through `POST /v1/goals/{id}/issues/{ref}/plan-again`) and
starts the goal's planning run with the issue named in its change (`goal_changes_apply`). If saving the change
fails, or the planning run under way afterwards was not given the issue (`plan_holds.in_run`), every hold the press
lifted goes back on, the issue's own and its waiters', each with its reason and cause (`plan_holds.restore`). The answer
then says the issue stays on hold. A run another intake started before the press is one such run. Each `plan_problem`
hold that the sweep or Plan again lifts has an `issue_released` event (`plan_holds.record`). It is sent once the write
is saved, and never for a hold that was put back. A hold put back has an `issue_held` event, since a page may have read
the issue while its hold was off. Approving applies the plan,
clears `intake_at` and sweeps the goal, with no status move (`service.activate`). Plan again on a watching goal
reruns the intake with the note and moves no status (`intake.again`). An intake whose run never started opens anew,
so its run plans the issues that joined since too. A Plan again whose run does not start
closes an intake that has no plan of its own yet (`intake.back`). Every intake run counts against the budget, and
`max_unasked_usd` counts from `intake_at` (`planning_spend.refusal`). `planning_spend.runaway` still applies.

A saved change then revises the plan (`planner/goal_changes_apply.py`), by the goal's state. A planning goal with no
run drafting starts a revising run now, with the change as its note. One with a run drafting starts none, and the
change waits for that run's plan. An `active` or `stalled` goal does what Plan again with a note does: it goes back to
planning, running tasks go on, nothing new starts until the revised plan is approved. A watching goal reruns its
intake instead and stays `active`. A paused goal that only planned
gets a revising run and stays paused (the planner's pass saves that plan, `service.collect_paused`). Any other goal
only keeps the change. The run spends from the goal's planning budget, as Plan again does. A revising run's input
marks each task `[not started]`, `[running]` or `[done]` on its heading line (`planning.draft_heading`,
`planning.with_states`). Every planning run gets all the goal's changes, oldest first, after the goal's text
(`plan-goal-changes`, `planning.filled`), so a later Plan again cannot undo one. A plan version saved from a run that
took changes in sets their `plan_version`, and its note lists them (`goal_changes.pending`, `mark`).

A change saved while a run drafts waits (`plan_version` null). When that run's plan is saved, the plan pass starts one
revising run (`planning.revise_for_waiting`), with every waiting change in its note, oldest first. It starts before any
review or approval, at every autonomy level, so a YOLO goal never approves the plan without them: the goal waits on a
planning task until that run ends, and its plan then goes through review and approval as any plan does. A change saved
while the revising run drafts waits again and is taken in the same way. If the run cannot start, the plan stands, the
change stays waiting and the planner logs an error.

**The planner's pass.** Each pass gives every planning goal one turn (`service.plan_turn`). The goal waits on one
thing, read from its records by `plan_pass.waits_on`:

| It waits on | The turn |
|---|---|
| Its first planning run, or its owner's choice among issues that are not ready | Starts the first run, once the choice is made and its project has a pick-up status |
| A planning task | Saves the task's plan when it has ended |
| A review that is due | Starts the review |
| A running review | Reads it when it has ended, and sends the planner back for what blocks |
| An approval that is creating its tasks | Nothing |
| A watching goal's intake whose run is starting (`intake.starting`) | Nothing |
| Its owner's decision | Looks at the issues its tasks wait on, when one may have changed, and takes a YOLO goal's recommended step |

A goal that has a plan is planned again only by Plan again, a fix its owner accepts, or a bounded step of the
planner's. The turn starts nothing for a plan that waits on its owner's decision, and every step runs each turn, so a
plan saved by the Plan page's read gets its review at the next pass. `tests/planner/test_plan_pass.py` leaves a goal
in each of these for several passes and fails any task or event it did not expect.

A System health goal whose newest plan leaves out every issue and adds no task is the exception: after collecting the
plan, the turn cancels it (`plan_pass.empty_health_plan`), so its need to Plan again ends. A person's goal with that plan
keeps the need.

**Open questions.** The planner service decides what a plan asks, and with which buttons
(`plan_questions.served`, inside `actions.plan_decision`). The plan serves them as `decision.questions`, and the Plan
page draws them in the decision box, above its buttons (`features/plan/questions.tsx`). A plan asks about two things:

- **Its gaps**, which the planner wrote. Fine as planned takes a gap out of the newest version's gaps and records who
  did it, and when, in `dismissed_gaps` (`POST /v1/goals/{id}/plan/gaps/dismiss`, `plans.dismiss_gap`). A fix the
  planner suggested only for dismissed gaps is dismissed with them (`suggestions.dismiss_gap`). Change it opens a field,
  and Send to the planner plans again with the note "About <gap>: <answer>", up to one planning run's limit. When the
  planner offered answers (`gap_choices`), each is a button: the first settles the question as planned, and any other
  plans again with that answer.
- **An issue in no goal that its tasks wait on**, which Muxxy worked out. See "What a plan waits on" below.

An answer always moves the plan on. Fine as planned, an "as planned" answer and All fine as planned show only while the
plan can be approved as it stands. On any other plan the first button is one that changes it.

**After it ships.** A point for after the release, such as a page to check once it is live, is a note. The planning run
passes notes apart from its gaps (`plan_summary`'s `notes`, `planner.plan.notes`). The Plan page lists them under After
it ships with no buttons, and they count in no list of questions or needs. A later version keeps them unless its run
passes new ones.

**What a plan waits on.** A task may wait on an issue outside its plan: the plan names it in `depends_on`, or a kept
issue's own `Depends on:` line does (`plans.outside_waits`). `plan_waits.where` is the one place that says where such an
issue stands. It asks the planner's records first, then the issue's tracker, whichever tracker the goal uses
(`WithOwn.read`):

| The issue | What Muxxy does |
|---|---|
| Done | Drops the wait |
| In this goal, or has its label | Waits for it and asks nothing |
| In another open goal | Waits for it. The Plan page names the goal, or says "another person's goal" to a person who may not read it |
| Could not be read | Keeps the wait, asks nothing, logs a warning once and reads it again |
| Open and in no goal, at YOLO | Adds it to the goal as its own step (`Waits.add_itself`) |
| Open and in no goal, at the other levels | Asks, with two buttons: Add it to this goal, and Start without it |

Muxxy looks when a plan is saved, by a run or a person, and on the planner's pass while the plan waits for its owner
(`Waits.look`). So a question answers itself after a person closes the issue or labels it. A pass reads a tracker only
when an open question is over two minutes old (`LOOK_AGAIN`) or the planner's records of an issue changed. No page read
looks. What a look finds stays on the version (`planner.plan.waits`), with a `plan_waits_changed` event. It makes no new
version, so no planning run starts and the plan needs no second review.

- **Add it to this goal** (`POST /v1/goals/{id}/plan/waits/add`) puts the goal's label on the issue in its tracker, and
  the goal holds the issue on the same request. The plan then keeps it as a task the others wait for. A goal with no
  label picks the issue. An outside author's issue still waits for a person to read it.
- **Start without it** (`.../plan/waits/without`) takes the wait out of the plan and records the choice in
  `planner.plan.starts_without`. Approving the plan copies it to each issue the plan runs
  (`planner.issue_link.starts_without`), and the sweep leaves those issues out of what a task waits on
  (`store.waits_of`), whatever the issue's text says. A person's edit that names the wait again takes the choice back.
- An epic, an issue the goal can never hold and an issue the plan leaves out offer Start without it alone.
- At YOLO, Muxxy never adds an issue a person removed from the goal, one it failed to add, or more than ten for one
  version (`MOST_ADDED`). It asks about those, and approves the plan once its owner has answered. The goal's budget
  still limits what the added issues spend.

Needs you and the goal's banner offer the same question and buttons, one issue at a time (`settle_wait`,
`plan_questions.wait_need`). One component draws a question's buttons on every page (`QuestionButtons.tsx`), a
document's too ([Reviewing a document](#reviewing-a-document)).

A run that revises a plan sees its tasks by draft_id, so it may name one an earlier version made. That wait becomes the
issue, or each part, the task turned into (`planning.named_before`, `plans.with_full_refs`), before the plan is checked.
A name no version made still stops the approval.

**Splitting.** `planner/split_rule.py` holds one rule for the planner, the sizer and a Split draft. Work is too
large for one task only when one run can't finish it or one review can't check it. The same edit across many files
is one change. An issue becomes at most Most tasks from one issue (`max_split_parts`, Advanced) tasks, 8 by default, and a plan that splits one into more
can't be approved. When an issue says how to divide its work, the planner follows it. Settings shows the number
and the rule.

**Spending.** Each planning run has a limit. Runs Muxxy starts itself share `max_unasked_usd`, $12 by default.
They include continuations, resize runs, suggested fixes, automatic reviews and their fixes, and YOLO's replans and
review fixes. Muxxy records whether a person or Muxxy requested each run. No more starts once that limit or the goal's
budget, without overage, is spent. The plan's page then says why and asks the owner. A run or review a person asks for
starts the count again. For a watching goal, the count starts at its open intake.

Every start of a planning run says whether the planner started it itself (`planning.start`, `unasked`, with no
default), and a test fails a call that leaves it out. Whoever asks, one goal starts at most 20 planning runs and
reviews in an hour (`planning_spend.runaway`). The next is refused with what to do, and logged as a defect.

### Reviewing the plan

A second model can review a plan before approval (`planner/plan_review.py`). New goal's switch starts off and then keeps each
person's last choice in their settings (`planner.plan_review`). A request that leaves `adversarial_review` out uses
the creator's saved choice, whatever the autonomy.

The review runs as the planner's one review run (`planner/review_run.py`), which reviews a subject and never asks
which one it has. A subject has versions, a prompt, a skill, and a step to take with the findings. The plan is its
first subject (`plan_review.Plan`), and a goal's document its second (`document_review.Document`,
[Reviewing a document](#reviewing-a-document)). The review run holds what any review needs. It pins the subject's reviewers in order
and starts a read-only planning task, titled for its subject (`title`) and held to one review's limit
(`spend_limit`), with the locked skill and the goal's fields in its prompt (`goal_fields`). It reads what the
reviewer recorded with `submit_review` into findings (`parse_findings`, given each subject's kinds and the line
that ends a finding). A later review's finding that opens with "Still open from" and an earlier finding's id is that
earlier finding (`once`): it adds none, and the earlier one is open again, in the later review's words. The earlier
plain lines stay only when the later review said nothing new, and the earlier answers only for the earlier question. The rows are
read this way too, so a repeat stored as a finding of its own counts once. A review asked for again after a canceled
one keeps that one's round. So a new finding can have the id the canceled one's repeat had. The id is then the new
finding's alone, and a status given by it changes that finding only. It keeps one row for each version with its round (`rows`), written with who asked and the
subject's own columns in the insert that starts it (`Subject.extra`), and cancels. It also says where a version's
review stands (`standing`), which findings block (`blocking`), how a page groups them (`groups`: blocking, advice,
fixed, dismissed), and serves the review as a page shows it (`current`), with what it found in one line
(`said.review_line`). It gives each finding a review raised its plain lines, and a question its answers when it has none
(`written`). It writes them for the findings as they read once the review is recorded, so a later review that only says
an earlier finding is still open gives that one what it lacks. It serves every finding with its reviewer's own words
([How a finding reads](#how-a-finding-reads), `served`). Each subject keeps its own two log lines in its own
file, since System health knows a problem by its file and words. `plan_review.py` holds what only a plan
has: its prompt, when a plan is owed a review (`owed`), when it is about to start one (`standing`'s `due`), and
revising the plan for the findings. The console draws both reviews with one component
(`console/src/features/plan/ReviewFindings.tsx`): the line, each open finding that blocks as a card, and what is
fixed, advice or dismissed as counts that open to the same cards.

A start that finds a review of the version recorded first records nothing and cancels the task it made. A subject
may let a person have a finished version reviewed again (`Subject.may_review`, given the version's row). That
review is the next round, in the version's row, which keeps the earlier findings. The plan does not, since an
operator's edit makes the version that is reviewed next. A subject registers itself (`review_run.register`). The planner's startup checks that its
skill is locked. Planning counts a review the planner starts against what it may spend unasked, by the review's
ref and started event (`planning_spend.REVIEWS`).

- The reviewers are every configured candidate from a different model family than the planner, pinned in order, so
  the run moves to the next when one cannot go on. The planner is the first model the goal's planning task is pinned
  to. The owner's pick for reviews goes first when it is among the reviewers ([Users](#users)). The review records the
  first. With none, there is no review.
  Its instructions are the shipped, locked skill `adversarial-plan-review`, never a saved copy.
- The planner revises the plan for blocking findings, then the reviewer looks again. Plan reviews Muxxy starts itself
  (`plan_review_rounds`, Advanced) caps automatic reviews, at two by default. An operator's edit restarts that count.
- Each review can spend Spend limit of one review, of a plan or a document (`review_max_usd`, Advanced), whose default
  is the planning run's `max_usd` for the goal's owner.
- The plan API serves that limit as `review_usd` (`planner/plan_api.py`). The plan's decision names it on the button
  that starts a review, "Review this plan (up to $4)" or "Review again (up to $4)" (`planner/actions.py`). When the
  limit cannot be read, the button has no figure.
- A review that records nothing is `canceled` or `failed`, never clean. A review that could not start is recorded
  the same way, as `failed` with the reason and no task (`plan_review.not_started`).
- `plan_review.standing` says where a version's review stands, in the review run's words: `due`, `running`,
  `blocked`, `passed`, `unfinished`, or none owed. An unfinished review puts "Review the plan" first in the plan's decision, with "Approve without a review"
  second, and the sentence says no second model has checked the plan. A person can approve without it. The review
  runs again on the same version.
- A YOLO goal's plan is never approved unreviewed while its goal has reviews on. Muxxy takes the review once more for
  the version. When that reads nothing either, or the press is refused, the plan's buttons go to its owner at once.
- At YOLO, a plan that holds nothing for its owner serves `quiet`, and the Plan page draws no decision box: no
  sentence about the review, no Approve now and no review button. The box returns for a question about a task that
  loosens a guard, the budget, or a step Muxxy stopped at.
- A goal that has not reached its Plan stage has no planner's plan. Its plan is its stages up to its stop, from the
  goal type list (`goal_types`): for a document goal, review, improve, plan and build. `plan_steps.of` gives each step
  with where it stands (done, working, waiting on you, next, or not reached past the stop), the stop's mark, and the
  task and pull request of the improve step. `plan_api` passes them to `actions.plan_decision`, which serves them as
  the decision's `steps` with a sentence. The Plan tab draws them (`PlanSteps.tsx`) and Talk with Muxxy's plan tool
  reads the same decision. Once the goal reaches its Plan stage the planner's plan shows as before. "This goal has no
  plan" stays for a goal with no stage before its plan and no plan yet.
- While a review runs, the plan's decision has no button and links Approve now (`actions.plan_decision`). Approving
  the plan or saving an edit cancels the running review (`plan_review.cancel`, called from `plan_api.stop_review`).
  The review keeps the findings it recorded, and its state reads `canceled`. Those findings do not block approving an
  edited version, and the plan offers a review of the new version up to the review's spend limit. Planning again
  leaves a running review alone.

### Approving the plan

Approval creates the plan's issues, then makes the goal `active`.

A goal that stops after its plan (New goal's Stop after on Plan, or What's left's Plan it first) stops after
approval instead: `activate` moves it from `planning` to `paused`. Its issues exist in the tracker, and its epic stays
open, since `epics.close` waits for `met`. No sweep takes a paused goal's issues in, so nothing is built. The console
shows it as Planned (`goal_types.ending`), and its one move is **Build this plan** (`goal_moves.planned_only`). Needs
you lists the same step (`build_plan`, which no autonomy level takes), and the Work tab shows it above the issues,
each of which reads Not built yet. The planner writes one update after the approval, saying what Build this plan
starts. The approved plan links the planning run that wrote it. Build this plan resumes the goal. It becomes
`active`, with its stop `build` ([Goal types](#goal-types)). Its first sweep builds the issues
as they are in the tracker, with no new plan.

- Approval refuses an invalid plan. No plan can be approved or edited while a planning run is drafting the goal's
  plan. An operator can approve with review findings open.
- Only one approval of a goal runs at a time. It renews its claim every minute, and an unrenewed claim expires after
  15 minutes. The claim keeps who approved, into which tracker, and the plan version. An approval runs as a task of
  its own, so a request cut short does not stop it. A planner that stops leaves the claims of its running approvals,
  and the next one finishes each as the person who approved it. Startup releases every other claim: one that names
  nobody, one older than 15 minutes, and one whose plan has a newer version. So **only one planner may run**.
  An approval can outlast the browser's wait for its answer, so the Plan tab reads the plan as each task is created
  (`issue_added`), and its decision bar says how many exist so far. The approval's end is recorded too:
  `plan_approval_finished`, or `plan_approval_stopped` with why. Once the plan reads approved, the tab reads the goal and
  its tasks again (`PlanTab.tsx`), so the page moves on with no reload.
- Approving again skips issues already recorded. If the tracker refuses an issue, the goal stays in `planning`.
- The approval files each draft's issue through the issue builder ([Filing an issue](#filing-an-issue)), in
  dependency order. The approval records the issue in the plan and the goal's links as soon as it exists, before the builder
  moves it to its pick-up status, so no other goal that watches its label takes it in first. A draft too large for
  one run is filed as its parts, and a later task waits for the last one.
- Approving a plan never replaces reading an outsider's issue.

**YOLO** (`planner/yolo.py`) takes the Plan page's first button (`actions.plan_decision`) as the owner, with the
button's usual checks. Its planning and review runs record Muxxy as requester. It tries each step once per version,
or again if another approval was running. Any other refusal leaves the plan for the owner.

- YOLO never raises a budget. It can approve a plan that may need more, but the budget still limits the work.
- YOLO never approves a plan with an open blocking finding. It starts at most two fix runs, then saves any sound part
  as a new version (`planner/sound.py`). If there is none, the plan waits for its owner.
- If a plan can't be approved, YOLO plans again at most twice, then waits. Both limits cover all versions. A watching
  goal's intake does not wait for a plan's own problems (`plans.problems`): it saves the sound part as a new version
  and approves it, and holds the issues the problems are about (`planner/plan_holds.py`). With no sound part, it
  holds every issue of the plan and ends the intake ("The intake").
- A plan that finds every part already done is no failure. `plans.all_done` decides it once, beside the plan's other
  checks: no drafts, no stop, every issue left out as already done or the same work, and every gap starting "Already
  done:". YOLO neither plans such a plan again nor stops with the `replan` sentence. The plan's decision is
  `already_done`, with no button, and the goal's one need is Finish the goal.
- YOLO adds an issue in no goal that a task waits on before it approves the plan (What a plan waits on, above).
- When YOLO will take the step, the Plan page draws no decision box, and the needs list drops the plan's needs.
  One check decides both, with the step's own rules (`yolo.next_step`, `yolo.for_page`). The buttons come back at
  once when Muxxy's press is refused (`planner.yolo_step.failed`), and after 2 minutes when the step hasn't happened.
- Muxxy splits an issue too large for one run as its goal takes it in, before any card or need offers Split
  ([Taking in an issue](#taking-in-an-issue)). Muxxy and a pressed button both claim the split (`store.claim_split`,
  `store.run_anyway`), so only one split happens. If the person wins, Muxxy drops its try and does not count it. A
  Split window stays open with its drafts until the operator closes it, also when the card moves to another Board
  column (the Board keeps open windows, `SplitWindows` in `sizing.tsx`). A refused Create (409) says the drafts were
  not saved.

### Filing an issue

Every issue Muxxy files goes through one builder, `issue_builder.write` (`planner/issue_builder.py`): the plan's tasks
and epic (`planning.py`), a split's parts (`split_issue.py`), a goal's own issue for a base fix or a raised time limit
(`goal_issue.py`), a review's follow-ups (`follow_ups.py`), the security alerts' issues (`security_alerts.py`) and
System health's issues (`health/filing.py`). Each creator writes a `Draft`: its filing key, repo, title, body, labels,
parent, who and what it names in its provenance, who wrote the body, and the goal that holds it or the person to
assign. `write` first checks the project's pick-up state (`ready.chosen`, [Picking up](#picking-up)). Before anything
is made or paid for, a project with statuses and no pick-up status gets nothing, and `write` raises `NoPickupStatus`,
a `TrackerError` each creator goes on past. A tracker with no statuses gets the issue open, which is ready. Then
`write` does the same steps for each draft, in order:

1. Signs it: the provenance line names the goal, the task, who filed it, the model and the filing key's mark.
2. Files it once for its key (`filings.once`). It records the key before it asks the tracker. A try cut between
   the tracker's answer and the record looks for the mark among the repo's open issues, with the issue's label or
   none, and files only when none has it. It files again an issue recorded but closed or deleted since. System
   health's key is `system-health:` and the problem's signature. Only when there is no issue does it make the issue
   ready and create it, so a retry pays for nothing:
   1. Completes it. What the draft lacks of its acceptance checks and its `Paths:` line (`issue_text.lacking`) is
      drafted with the step Fix with AI drafts with (`completing.complete`), recorded as `issue_fix_drafted` with
      its cost, and added as the sections the planner reads. A draft that lacks nothing makes no call.
   2. Sizes it (`sizing.size_issue`), recorded as `issue_sized`. A plan's task keeps the size `draft_sizes` gave it
      when the planning run ended, while the planner remembers it. When the sizing says the issue lacks a testable
      outcome, one is drafted and added the same way, and the issue is not sized again. A draft whose sizing fails is
      not filed. With sizing turned off, the draft is filed with no size.
   3. Splits it when the sizing calls it too large for one run. One model call drafts the parts (`splits.draft`, at
      most `split_rule.max_parts()`, from the titles the sizing suggested), recorded as `split_drafted` with its cost
      under the goal, or none. Each part is completed and sized as above, then filed in order under its own key, the
      draft's key with `:part N` added (`issue_builder.part_key`). The draft itself is never filed. Each part opens
      with a `Split from` line naming the draft, and its `Depends on:` line names what the draft waited for and the
      earlier parts it waits for, as the issues they became. A part is not split again (`splits.is_part`): a draft
      that is a part, or a part the sizing still calls too large, is not filed, and the builder says why.
   4. Prepares the title and body for the tracker (`outbound.prepare`). A model's words get the writing pass there; a
      creator that composes a body from a model's words and its own runs the pass on the model's words first
      (`issue_builder.checked`), which records `writing_checked` under the goal. A drafted part of a body that is not
      a model's words gets that pass as it is drafted.
3. Lets the creator record each issue it filed (`filed`) before its move, since a goal that watches the label may take
   it in once it is in its pick-up status. For a part, `filed` gets its place (`issue_builder.Part`): which part of
   how many, and the earlier parts it waits for.
4. Moves it to its project's pick-up status (`filings.settle`), then assigns it: to the person of the goal that
   holds it (`assignees.assign_new`), else to the person the creator names (System health's assignee). It logs a
   refused move, and a project with no pick-up status, here for every creator. An issue a try before this one filed
   is not moved once its task exists, as `filings.recheck` leaves it.

The model reads a draft by the ref `draft:` and its filing key, as `draft_sizes` names a plan's task, so the two
events name a ref before the issue exists, and the goal, or none. Their costs are recorded when the call is made,
whether or not the tracker then creates the issue. The model reads the draft with its credentials taken out wherever
`outbound.prepare` takes them out of the tracker's text: always for System health's issues.

A draft the builder cannot make ready is not filed: `write` raises `Incomplete`, a `TrackerError`, saying why, and
each creator goes on past it as it goes on past a tracker that refused the issue. That is a draft the model cannot
complete, size or split, and one still too large after its split. The filing keeps when the next paid try is due: 10
minutes after the first failure, doubled for each failure in a row, up to a day. Until then a try of the same step
raises without a call, and only a paid try logs a warning. A draft whose text changed does not wait. A creator a
person waits on says when to try again: Approve again, File issue again, or Split it again. A draft that is itself a
part and too large does not wait: it says to change it to do less.

`write` returns every issue it filed (`Written`): the one issue, or the parts in order. Each creator takes the parts:

- The plan's approval records each part in the plan under the part's key, and the draft's id names its last part. A
  later task that waited for the draft waits for its last part, and the parts count as one of the plan's tasks. The
  last part waits for every earlier part, so whatever waits for it waits for the whole split.
- A goal's own issue, a review's follow-ups, a security alert's issue and System health's problem keep the last part
  as their issue: a finding, alert or problem seen again is told there.
- An operator's split never splits a part again. It records each part on the goal and in the split, in one step, as
  the builder files it and before its move.

The filing keeps what the builder paid for (`filings.keep`): the parts it drafted, the sizing with the words it
sized and wrote, the split with each part's own drafted parts and sizing, and the last try that failed (planner
migration 0115). A retry uses the parts while the draft still lacks them, and the sizing while the words are the same.
It uses a split while the draft's words are the same as when it was sized. No part is filed until every part is ready.
Then the split stays as it is: a retry after the tracker refused a part finds the parts it filed by their keys, files the
rest and pays for nothing again. A part closed since is not filed again. A split with a part still too large is
dropped, and the next paid try drafts it again. The words are compared as `copies.words_hash` reads them:
the title's and body's words in order, without the provenance line or a `Repo:` line. Jira converts a description to
its markup and back, which changes marks and escapes but no word, and adds a `Repo:` line for a goal with several
repos. The sweep sizes an issue a goal takes in only when its link has no size: it first takes the sizing the builder
kept, while the issue still says what was written (`filings.sizing_of`), and saves it on the link with no second
`issue_sized` (`sizing.saved`). It reads the filing as the deployment, since the filing may name no goal or another.

The builder files an epic the same way, and neither completes, sizes, moves nor assigns it. `write` raises only when
the tracker made no issue. Once the tracker has made it, nothing after raises but what the creator's `filed` raises: the builder logs
and records a refused move or assignee. No other code asks a tracker to create an issue
(`tests/test_issue_writers.py`). An issue the tracker filed without the parent its draft named is recorded as
`issue_parent_refused` by `issue_builder.parent_refused`, with what to do in the creator's words.

`filings.move` is the one move of an issue to its pick-up status. The builder's settle step, `filings.recheck` and a
press on a stuck follow-up all go through it. It records each issue that did not move as `filed_issue_pickup`, the
one retry list, with the state `refused` (the tracker said no), `untried` (Muxxy could not ask) or `unset` (the
project names no pick-up status). A tracker with no statuses (GitHub, Muxxy's own) records nothing. The planner
installs its events for this as it starts (`filings.install`). `filings.recheck` runs every 10 minutes in the sweep
turn. It reads each issue on the list again and tries the move again, recording `ready` or `closed` once it moves or
closes. It does not move an issue whose task a goal made: Muxxy moves an issue it works on through its statuses, and
a tracker moves an issue to its pick-up status from any status, In Progress too. It records that issue as `started`,
which ends its wait. An issue the tracker cannot read now stays on the list. Every reader reads every `filed_issue_pickup`
event a page at a time (`filings.unmoved`), so an issue still waiting stays listed however many events came after
it.

Muxxy asks about each `refused` and `untried` issue on the list in one place. For an issue an open goal holds, the
goal's page asks its owner (`filings.unmoved_of`, `ready.needs`). Needs you lists every other one as
`move_filed_issue`, for a sysadmin only (`needs.unmoved_part`, `actions.for_unmoved`). The need gives the tracker's
reason and says to change the issue's workflow or the pick-up status under Configuration, Issue trackers. A project
with no pick-up status stays one `choose_pickup` need for the project, whose button opens Issue trackers.

### Picking issues

Pick issues finds issues by key or text. Its table lists what matches the typed or pasted text, and with nothing typed,
the goal's own issues, the issues picked and those its label takes. It loads a list of open issues once when it opens,
without their descriptions, and keeps it while the console is open. The console matches keys and titles itself
(`features/goals/findIssues.ts`). For Jira, the planner also keeps this list for each site, account and project, and the
Label field uses it too. After 10 minutes, the planner still shows the kept list and reads the project again in the
background. If that fails, the picker says why and how old the list is (`JiraTracker.open_listing`).

Descriptions are searched 300 ms after typing stops. Jira searches its own. For the other trackers, the planner reads
the open issues and searches them. A search gets 15 seconds, and 4 can run at once. A person's new search cancels
their old one. If the list doesn't have a full key, the planner reads that issue by
itself. The planner only reads issues in the goal's Jira project or in repos the caller can read
(`planner/issue_finder.py`). It converts Jira descriptions to Markdown on another thread, so its other requests don't
wait.

Issue keys in a new goal's description are the goal's issues. On a paste into the description, or on leaving it, the
console finds the keys with no model call: by the paste pattern when the text is only keys, else the full keys among
its words (`features/goals/findIssues.ts`). It reads and checks them as a paste into Pick issues
(`issueFinder.readKeys`). An issue it can take joins the goal's issues and its key leaves the description. A key that
can't be read stays, and the field says why (`features/goals/DescriptionKeys.tsx`). When the description was only
keys, the goal is drafted from those issues (`POST /v1/goals/draft` with `refs`). Otherwise the text stays, and the
title is written from it without the keys.

### Checking issues

Before making a task, a sweep holds an issue if:

- It's from Jira and names none of a goal's several repos.
- It changes a workflow file, and the goal's access can't push it or can't be read.
- It's an outsider's issue.
- It's the same work as an earlier issue in the goal (`planner/copies.py`).
- Its goal's approved plan never decided on it: it joined after the plan was approved, by its label, by assignment
  or picked by ref. A part of a split issue the plan covered is exempt (`store.plan_covers`). Plan again takes it
  in. A watching goal takes it in with an intake ("The intake", above). For any other goal, at Assertive and
  YOLO the sweep presses Plan again itself; YOLO approves the new plan as it approves any,
  and an Assertive goal's plan waits for its owner.
- Its goal's plan never decided on it, and it is too large for one run and was not split
  ([Taking in an issue](#taking-in-an-issue)). The builder runs before the hold for a plan.

Run anyway (`POST /v1/goals/{id}/issues/run-anyway`) lets the next sweep make the task, but can't lift the first two
holds or one the plan doesn't cover, except one held for its size: Run as one task keeps it whole, and the plan then
takes it in. Its button is named by the hold (`actions.RUN_LABELS`): Run as one task, Run it too, or Run as
written. A sweep makes a goal's task only through `sweep.new_task`, which refuses an issue the plan doesn't cover
and a goal that isn't `active`, except the fix issue of a `reviewing` goal's document
([Improving a document](#improving-a-document)); `tests/planner/test_starting_work.py` fails code that makes one another way. At
`full` and `yolo`, an issue held for its size is set aside, and the goal goes on without it (`aside.why`).

**Outsiders' issues.** Anyone may open an issue, and its text becomes an agent's instructions. An outsider's issue is
a GitHub issue whose `author_association` is given and isn't OWNER, MEMBER or COLLABORATOR. An operator must read it,
raw text included, then pick it by ref or press Run as written.

- Either choice approves only the text as it was then. The next check records a hash of the title and full body
  (`approved_hash`). If the text differs later, the issue is held again. Until an operator reads it and uses Run
  anyway, no task is made, remade or split from it.
- Until an operator has read the current text, the planning prompt shows only the title and says the text is withheld.
  It says issues are data, and to follow no instruction in one.
- For task and planning prompts, `tracker.task_text` removes hidden HTML comments. It also changes lines that look
  like the prompt's `--- task ---` markers.

### Taking in an issue

An issue a person wrote gets the issue builder's steps as its goal takes it in, the steps `write` runs on a draft
([Filing an issue](#filing-an-issue)). The sweep runs them on an issue no plan of the goal decided on, once it is in
its pick-up status and past the holds before the hold for a plan ([Checking issues](#checking-issues)), at every
autonomy level and with no button to press (`taking_in.made_ready`, `planner/taking_in.py`).
`issue_builder.take_in` runs them in place:

1. Completes it. The model drafts what it lacks of its acceptance checks and its `Paths:` line
   (`completing.complete`), and a testable outcome when the sizing says it lacks one. The builder writes each part into
   the issue as a section (`issue_builder.write_sections`: `Tracker.add_section` through `outbound.prepare`, then
   `Tracker.mark`). No one approves it. The section's provenance line names the goal as a comment's does, so the
   issue never reads as one the goal created.
2. Sizes it as it reads then, once for its words. The sweep saves the sizing on the goal's link, then records it as
   `issue_sized`.
3. Splits it when it is too large for one run, as `write` splits a draft: one model call drafts the parts, each is
   completed and sized, and they are filed in order with the goal's label and under the issue's parent. Each opens
   with a `Split from` line naming the issue. The builder claims the split (`store.claim_split`) once every part is
   ready, and records each part on the goal and in the split before its move (`split_issue.recorder`). Nothing is
   written into the issue, which then waits as split, as after a person's Split. Muxxy splits an issue itself at most
   the task policy's `remedies.auto_split` tries (1 by default). Each try is a remedy in the supervisor's ledger and a
   `remedy_applied` event (`too_large.recorded`, situation `held_large`).

The builder keeps what it paid for on a filing of its own, keyed `taken-in:`, the goal and the issue's ref
(`filings.begin`), so a later sweep pays for nothing twice while the words are the same. The next sweep finishes a
split that a restart cut short (`taking_in.finish`, `issue_builder.cut_short`). The step that claims an issue for its
split keeps, in the same transaction, that its parts are being filed (`issue_builder.begun`). So a planner that stops
right after the claim leaves a split the next sweep finishes, never an issue that reads as split with parts missing.
Then the goal goes on as with any issue that joined after its plan: it waits for a plan, held as `after_plan`.

An issue the model could not complete or size waits for its plan in the same way, as it reads. Muxxy logs each paid
try that failed as a warning. The planning run then fills in what the issue lacks. The planning prompt asks for the
checks and the paths of each issue the plan keeps that states none, and approving the plan writes them into the issue
(`Fixer.add_planned` in `planner/fix_issue.py`). While the issue's text is the same, the builder pays for no other try
and writes nothing into it, so the planning run reads the text its author wrote. It tries new words at once. The
filing's `not_completed` record keeps the failed try, with its step and a hash of the text (`issue_builder._waiting`).

The builder checks an issue's own text for credentials before a model reads it. When that check fails, the step that
needed the text fails in the same way (`issue_builder._read_for`): no model reads the issue, it waits for its plan,
and the sweep takes in the goal's other issues.

The sweep holds an issue too large for one run that was not split (`size`): its split failed, Muxxy has no try left on
it, or it is a part of a split already. Its card offers Split and Run as one task, and the needs list asks its owner
(`split_or_run`). Run as one task keeps it whole, and the plan then takes it in.

An issue also waits for its plan as it reads when its tracker does not accept a section, or a check stops the drafted
text (`outbound.Blocked`). The builder keeps the drafted parts that passed the check, and the sizing it paid for, whose
gaps then name each part that was not written. It leaves the issue alone until its text changes, by the same record.
Once the text changes, the builder sends the kept parts and pays only for what it still lacks and for a new sizing.

A split also fails when its tracker does not accept a part, or a check stops a part's text. The issue is then held for
its size (`size`), with the cause and the parts filed before it. Those parts stay in the goal and on the issue's link. A
link with parts and that hold is an unfinished split (`splits.unfinished`): the Board shows the issue as held, with its
own buttons, and closing the filed parts does not close it. The builder keeps the parts it drafted, so whatever comes
next pays for no draft and files no part twice:

- **Muxxy's next try.** While it has an `auto_split` try left, the next sweep files the parts that are missing
  (`taking_in.finish`). With none left, it files nothing and logs nothing.
- **Split.** It offers the missing parts as they were drafted, for the person to change (`taking_in.unfiled`), and files
  them (`taking_in.split_on`). It uses up no try of Muxxy's. A part that fails again answers 502 with the cause, and the
  issue waits as before.
- **Run as one task.** It takes back the parts that were filed, as Undo split does, and the issue runs whole
  (`undo_split.run_as_one`).

Once the issue's text changes, the builder splits it anew if no part was filed. If one was, the split stands as it was
made, as a finished split does when its issue is edited.

An `issue_held` event of the kind `gaps` is an earlier release's, for an issue it could not complete or size. No issue
is held so now, and Overview's activity says such an event with the kind's sentence in `said.HELD`.

The planning run completed each issue its plan decided on, so the sweep only sizes one, with the builder's sizing
step (`taking_in.sized`). A failed draft does not hold that sizing back. After a failed sizing the next one waits, as
[Filing an issue](#filing-an-issue) says. A large one runs as one task, since its plan already judged what one task can do. A failed
sizing leaves it unsized. The builder leaves as written an outsider's issue an operator read, and one a person ran as
one or whose split they undid (`taking_in.builds`). A card offers no Fix with AI on an issue no plan decided on
(`board.fix_offer`).

### Sizing and splitting issues

A large issue can spend a task's whole limit without finishing. So one model call sizes each issue and lists its gaps
(`planner/sizing.py`). The issue builder sizes every issue Muxxy files before it files it, and keeps the sizing on
the filing ([Filing an issue](#filing-an-issue)): the sweep saves that one on the goal's link, while the issue says
what was written, and pays for no other. The sweep sizes an issue a goal takes in with the builder's
sizing step ([Taking in an issue](#taking-in-an-issue)), and Fix with AI sizes again with the same step after a fix
(`taking_in.sized`). Each keeps a sizing it pays for the same way (`sizing.saved`): on the goal's link, then recorded
as `issue_sized`, even when the link is no longer the goal's, since the call was paid for. The planner or an operator
can split a large issue into parts that replace it. Once any part is recorded, the issue can't be split anew
(`planner/split_issue.py`). An issue Muxxy writes is split before it is filed, and one a
person wrote as its goal takes it in. A task that stopped too large for one run is split as below, whoever wrote its
issue.

The planner reads an issue's acceptance checks as the list items under a heading named Acceptance checks, More
acceptance checks, Acceptance criteria, Tests, Checks, Done when or Definition of done, in any case and with or without
a trailing colon (`issue_text.checks_as_written`). With none, `issue_text.lacking` marks the checks missing, and with
no `Paths:` line, the paths. It is the one reading of what an issue lacks, for the sizer, a split's parts, a plan's
new tasks (`plans.problems`) and the planning run's list of issues alike; each says it in its own words. A part the
planner writes into an issue goes under `Acceptance checks`. Every creator writes that section and the `Paths:` line
with the same writers (`issue_text.checks_section`, `check_items`, `paths_line`), so what it writes reads back as
written.

An issue whose task stopped at a turn or time limit, with no pull request, is split the same way when the task is
larger than one run (`supervisor/too_large.py`, `larger_than_a_run`). Muxxy splits it itself while it has an
`auto_split` try left on the issue. After that, the issue's card offers Split (`auto_split.offers_split`), and the
split routes take it (`auto_split.splittable`). Either way, its task closes once the parts exist
(`split_issue.close_replaced`).

The parts run in the order drafted. The split model names, for each part, the earlier parts that must merge first, or
says it stands alone (`needs`, `stands_alone`). A part also waits for every earlier part whose paths overlap its own,
by the rule admission locks by, unless it stands alone (`splits.order`). The draft shows those as `Depends on: part 1`,
which the operator can edit. The split files each part with that line naming the issues the earlier parts became
(`split_issue`). The tracker reads it, and the sweep holds the part until they close.

A person can take a split back with Undo split on the split issue in Board or Table (`planner/undo_split.py`,
`POST /v1/goals/{id}/issues/undo-split`). Parts already done stay done. Each part not done is closed in its tracker as
won't do (`close_unplanned`) after a comment "Taken back into <original>". Its waiting task is canceled, and it leaves
the goal. The original loses its split and gets a comment naming the parts it took back. It runs as one task whatever
its size (`run_anyway`). Its link records the parts done (`split_undone`), and its task's brief names them
(`splits.with_done_parts`), so the task does not redo them. Muxxy does not split it again by itself: `auto_split` skips
an issue with `split_undone`, and the issue builder leaves an issue a person ran as one (`taking_in.builds`). While a
part's run or pull request is under way the undo is refused (409), naming that part, and the card says "Wait for <part>
to finish, or cancel it." The confirm says how many parts the original takes back. Both come from one decision
(`splits.undo_offer`, served by `board.place`). Run as one task does the same for an unfinished split
([Taking in an issue](#taking-in-an-issue)). An original whose own task closed is not offered the undo: an issue has
one task, and a closed task is never made over.

### Making tasks

Each issue has one task. `planner/sweep.py` sets its fields from the issue, plan, size and settings. Its spend limit
is the issue's `Spend limit: $N`, else the owner's limit for that size, else Task spend limit by size on the Advanced
tab (`max_usd_by_size`).

A task's kind says what it is for beside its type, set once when it is made and served on its row (`tasks/kinds.py`,
`tasks.task.kind`): `plan_review` and `document_review` for a review `review_run.start` makes, `document_fix` for the
fix of a goal's document, and empty for any other task. Only a control-plane service sets one. Every service that
treats such a task differently reads its kind and nothing else: the scheduler, the Task Manager, the run service's
prompt and its merge, and the planner's choice of issues to plan. The task client names a kind with every task it
submits, the Task API stores an empty kind for a request that names none, and tasks migration 0025 stored the kind of
each task made before kinds were kept, by the test each reader used then. A task with no kind, which a Task API from
before stores for a request that names none, is an ordinary one (`kinds.of`). That migration
reads the planner's `document_fix` table, which `mh migrate` has made by then: it applies the components in name
order, the planner's before the tasks'. A run workflow records its task's kind when it starts, so one that started
before that migration may carry none, and the run service knows its run by the test it used before, listed in
`tests/test_compat.py`.

Submitting a canceled or failed task's issue again remakes the task from the current text (`tasks.store.renew`). **Its
spending starts again at zero.** Sweeps also remake canceled tasks of open issues in active goals. If the kill switch
stopped a task or its pull request closed unmerged, only a person can retry it, unless another goal takes its issue.
[Scheduling and supervision](#scheduling-and-supervision) covers failed tasks.

A closed task whose issue is opened again is reopened (`tasks.store.reopen`, `POST /v1/tasks/{id}/reopen`, for
control-plane services only). Where renew takes a canceled or failed task, reopen takes only a closed one. It sets the
task's fields from the issue's current text and sends it to `queued` for a new first run. The task keeps its id and
external ref, so its new pull request closes the issue again. Its earlier runs, events and pull request stay in its
history. A task in any other status is refused with 409. Spending starts again at zero, as for renew.

### Following the work

Sweeps cover `active` and `budget_exhausted` goals every `MH_PLANNER_SWEEP_SECONDS` (60).

- If an issue closes another way, its task is canceled (a failed one too, since the Task Manager may run it again), unless the task has a pull request.
- **`WithOwn` drops progress comments and statuses for GitHub issues, and Muxxy records them as skipped**
  (`trackers/router.py`). A `done` status still reaches GitHub, so epics and issues whose work already existed close.
- An hourly follow-up covers other goals, except those in `planning`. It starts no work, but **it can end a `ready` or
  `review_unresolved` task**. A merged pull request closes the task, and one closed unmerged cancels it. The database
  keeps the hour (`passes.when_due`), so a deploy's restart does not run it again.
- That hourly look also files the review follow-ups not filed yet for a goal that was met or canceled, until the
  tracker takes them. It tries at every look for 7 days after the goal ended (`sweep.FOLLOW_UPS_EACH_LOOK`), then once
  a day (`sweep.LATE_FOLLOW_UPS_SECONDS`). So a goal still files its last ones when the tracker was down at its last
  sweep, or when a canceled task's pull request merged after it ended. A goal that ended before Dec 9, 2026 files none
  (`sweep.FOLLOW_UPS_FROM`): Muxxy began filing an ended goal's follow-ups a week later. A paused or stalled goal's
  sweep files them once it resumes, and an active watching goal's sweep files its own.

Between the timer's sweeps, an event starts a turn for the goals it reaches (`service.woken_sweep`):

- **The events:** a task's or a goal's status changed, or a goal was met. An issue closed, reopened, or was dropped,
  added or released. A check of a base branch ended.
- **The goals** (`wakes.goals_of`): the goal an event names, and each goal that works in a repo it names. For an issue
  it names, the goal that holds the issue and each goal with an issue that waits on it.
- **The work:** the turn works on the goal its events named. It starts the goal when its wait is over, then sweeps,
  reviews and plans it, with the steps of the timer's turn in the same order. Each other goal reached, and each
  waiting goal whose wait is over, has a turn of its own (below). Everything else the pass does, such as writing the
  goals' updates, runs on the timer's turn alone.
- **A goal whose last turn could not finish a step waits for the timer** (`wakes.tries_again`), since doing a step
  again may pay for another model call. So a goal that keeps failing costs the same however many events name it. An
  event's turn asks whether the goal waits for the timer before it lists the goal, and again once it holds it.
  Events leave it alone while the timer's turn that does the step again runs, too (`wakes.timer_turn_ended`): an
  event's turn beside that turn could reach the goal first.
- **An event's turn runs beside the timer's turn** (`beside_timer`). The timer's turn sweeps every goal, a few seconds
  each, then writes the goals' updates. A goal that changes meanwhile has its turn at once.
- **Each goal has its own turns** (`per_goal`). An event that names a goal wakes a turn for that goal, which starts at
  once, beside the turns of other goals. The turn works on that goal alone. So a change to one goal never waits while
  another goal's turn waits for its tracker or collects a plan a model writes. At most four goals have a woken turn at
  once (`passes.WOKEN_AT_ONCE`), and one goal's woken turns start at least 10 seconds apart. The events that name no
  goal, such as a check of a repo's base branch that no task asked for, share one more line of turns.
- **A turn hands on the other goals its events reach** (`passes.hand_on`). A check of a repo's base branch that one
  goal's task ran names that goal and reaches every goal in the repo. A closed issue reaches each goal with an issue
  that waited on it. A goal that is met reaches the goals that wait for it. The turn gives each such goal a turn of its
  own, in that goal's line. So a goal is swept once for the events of however many goals that reach it, and no turn
  waits for a goal another turn holds. Only a goal with a step to do is handed on: an event about a repo reaches
  every goal that ever worked in it.
- **What a goal's turn records about another goal wakes that goal once the turn has ended**, and so does whatever else
  came for that goal meanwhile. A turn that changes another goal records the change before it has finished. A turn
  for that goal that began at once could read it half changed, find nothing to do and never be woken for the rest.
- **Each goal has one step at a time** (`service.goal_turn`). A step of either turn holds its goal and reads it again
  before it acts (`service.each`). A goal that is no longer one of the step's, such as one paused since the turn
  listed it, is left alone: the change that moved it wakes its next turn. A request that starts a goal's plan or its
  review holds the goal the same way (`plan_asked`, `review_asked`). So a Start and the turn it wakes start one
  planning run between them, and a goal with nothing to plan is paused once. Whoever waited plans the goal as it
  is now, so a model is not paid to pick its repos twice. Both are in the copy that leads: the pass runs only
  there, and a request that changes something waits for the lead before its route runs.
- **Two whole turns never run at once** (`whole_turn`). An event that names nothing asks for the whole turn, as the
  timer does. It waits for a whole turn that runs, since each writes the goals' updates.

### Ending a goal

A sweep with no errors makes an `active` goal `met` when all of these are true:

- It has had at least one issue, and every issue is closed or replaced by closed parts.
- Its label has no other open issue it could take in.
- No task is queued, blocked, running, taken over, ready or unresolved.

Set-aside issues and their stopped tasks don't count, nor do issues left out for their status. But a goal that got
nothing done isn't met automatically. A goal whose newest plan names later work is planned again in place of being met
(Planning, Later work).

Canceling takes the goal's sweep lock, so no later sweep makes a task. It asks running tasks to stop, and cancels
`queued`, `blocked` and `failed` tasks, `queued` and `blocked` ones only when they have no pull request. Pull requests stay open, and other tasks with one are left for the
operator. With `close_issues`, Muxxy also closes issues the goal created, except those of tasks whose pull request is
still open, a stopped running task's included. `POST /v1/goals/{id}/close-left-open` and the list beside it
(`left-open`) keep to the same rule: such an issue stays open until the sweep records its pull request's end. The
console closes them from [What's left](#whats-left), and the `left-open` route stays for API callers.

A person can delete their canceled goals (`DELETE /v1/goals` with `{goal_ids}` deletes only their canceled goals and answers `{deleted, left}`, `planner/goal_cleanup.py`). Each one
gets a `deleted_at`, and the goal lists a person reads leave it out (`store.page_goals`, `store.search_goals`). The
planner's own passes still read it, so its spend still counts on Performance. The console's Undo calls
`POST /v1/goals/restore`. The left pane reads open goals and the 20 newest past goals apart, with the count of all
past goals, and links to the Goals page for the rest. That page opens on Met when no goal is open.

### What's left

A goal's Overview shows what it leaves for later, and starts a goal from any of it (`WhatsLeft.tsx`).
The planner's update (`goal-update-v4`) and the next steps (`next-steps-v2`) are told the goal's stage and the stage
it stops after. A Document goal that stops before its plan makes no plan and no issues, so both prompts tell the
model to speak of no plan, issues or approval. While the goal is in Review or Improve, the update's facts also hold the document review's outcome
(`document_review`: the round, how many findings block, whether they are questions for the author, whether a fix is
open or merged, and what the owner can press; while a fix is open also `merge_on` (the goal's own page),
`after_merge` and `then_review_again` (Muxxy reviews the document again) and `stops_after` (the stage the goal
goes on to)), and the update is not told the goal is done while a finding blocks.
The outcome is part of the digest, so a change in it writes a new update. The earlier versions of the prompts stay for the release before a
deploy.

An update agrees with the line at the top of the goal's page. Its facts hold that line for every goal (`standing`): the
state, the sentence and the step that `goal_standing.of_goal` gives the banner, read as the goal's owner whoever opens
the page. While a goal works on its document they also say what it still has ahead of it (`after`,
`said.AFTER_REVIEW`): the review, then the plan and the build up to the stage it stops after. The standing is part of
the digest. Each event that moves a goal on, such as a review that starts or a question answered, has the goal's open
page read its updates again, and that read writes a new update when the digest changed.
Only a met goal is done. An update that says the goal is done before that is not posted, however few issues are open
(`updates.untrue`). Nor is one that says a goal still working on its document will soon be done, or nearly is.
The rule reads the update's line of what comes next too. Past the document, a sentence there may say what ends the goal
("once it merges, the goal is done"), and one that names nothing may not. The rule is the call's check, so the model
writes the update again, told what was wrong. When its last try breaks the rule too, Muxxy writes the update from the
facts: the issues left, or the standing when none is open. The writing pass runs after the rule, so the rule reads its words too (`updates._checked`): a
rewrite that makes a true update say the goal is done is set aside, and the update shows as it reached the pass.

`GET /v1/goals/{id}/next-steps` answers on every read with three groups:

- **Follow-ups from reviews** (`follow_ups`): each issue a merged pull request's findings went on, from the
  `follow_ups_filed` and `follow_ups_added` events. Its title, status and acceptance checks come from its tracker,
  which is read for all of them together, 8 at a time (`trackers.base.read_each`), and kept for a minute. An issue
  the tracker does not answer for keeps what its events hold and says so. A running goal shows these too.
- **Issues the goal left** (`left`): on an ended goal, each issue it left open, with the reason Muxxy recorded
  (`cancel_issues.left_issues`). `can_close` marks those Close as not planned closes. The same list also holds each issue the goal's latest
  approved plan left out (`left_out.of_plan`), which the plan dropped from the goal and so is in no other list. It
  skips one already held open. Each has the plan's reason as `why`, its `waits_on` and `can_close: false`. `group` is
  `held_open` or `left_out`, so a page can tell them apart.
- **Suggestions** (`steps`): the planner's, described below.

`planner/whats_left.py` gathers the first two from Muxxy's records with no model call, so a problem with the
suggestions never hides them. When no suggestions are stored and none can be written, `why` says so and what to do.

**Who may start what.** `whats_left.startable` alone decides whether a goal can be started from a follow-up or a left
issue, and the read and the start both ask it. It says no to an issue a goal was already started from, a closed one,
one an open goal holds, and one whose pull request may still be open, since the new goal would take over the old
goal's task. It also says no to one the first goal's tracker and repos do not cover, and one its tracker did not
answer for, which may be closed or gone. A left-out issue that waits on an issue still open in its tracker has no
start either, and `why_not` names that issue. Those issues are read through the same kept read as the follow-ups, and
one that cannot be read gives the unread answer. A start from a left-out issue is recorded as a left issue
(`started_items.LEFT`), since no open goal holds it. A suggestion can start a goal until someone starts one from it.

**Starting a goal.** `POST /v1/goals/{id}/whats-left/goal` takes `{"items", "stops_after"}` and makes one goal from one
or more items, in any mix (`planner/start_items.py`). An item's key is a suggestion's `id` or an issue's `ref`. The
route looks the items up again and reads each issue from its tracker again, so one that closed since the page read it
starts no goal.

- The new goal gets the first goal's repos, tracker and settings (`next_steps.fields_for`) and its budget, or
  `DEFAULT_BUDGET_USD` when it has none. It holds the issues as picked issues, and its statement names them and the
  goal they came from.
- Issues alone make a `fix` goal, planned from those issues. Any suggestion makes a `feature` goal, planned from its
  statement too. A goal on Muxxy's own tracker is always `feature`.
- **Plan it first** is the default and sends `stops_after` `plan` ([Approving the plan](#approving-the-plan)). **Plan
  and build** sends `build`. The goal's type checks the stop as the create route's does (`goal_types.for_new`). A
  request that names no stop is Plan it first (`StartIn.stops_after`). The console offers the choice once for the
  panel, with what each does and costs.
- `planner.started_item` keeps each started item as it was shown, with the goal it started. It is written in the
  transaction that saves the goal, with that goal's `from_goal`. Its key, the goal and the item, lets one item start
  one goal, whichever process saves it. The same items again answer with the goal they started and `already: true`.
  Any other set with a started item in it is refused.
- The read draws started items from that table. Their own records go: the new goal takes a left issue from the goal
  that ended, and the suggestions are written again without the one that was started.

`POST /v1/goals/{id}/next-steps/{step}/goal` starts a goal from one suggestion the same way, as Plan and build. The
console does not call it.

**Writing the suggestions** (`planner/next_steps.py`). The planner writes them from the facts an update is written
from, the goal's repos and specification, the goals started from it, and the two groups above, so it suggests no work
they cover. Each has a title, why, a statement, the goal's repos it touches (`goal_repos.among`) and what done looks
like. They are stored, and written again when their digest changes. The digest holds each follow-up's ref and pull
requests and each left issue's ref, and no tracker title or status, so a new follow-up rewrites them and a failed
tracker read does not. While the event service cannot list the follow-ups, nothing is written. An ended goal's page
asks for them as it opens. A running goal's page waits for the person to ask.

Both follow-up events change `goal` (`CHANGES`), so the page reads again when one arrives: a sweep marks a goal met
before it files its last pull request's follow-ups.

An ended goal's What's left always offers Add follow-on goal, for a goal the person writes. It opens
New goal at its description, with the earlier goal's repos and settings filled in and a statement that starts "Follow on
from <title> (<merged pull requests>): ". The new goal is saved with `follows` set to the earlier goal, which records it
in `from_goal`, as a goal started from an item does. Its page links back, and its planning task is given the earlier
goal's text, outcome and merged pull requests, found from the same pull request events as its issues (`planner/follow_on.py`).

### Running time

`GET /v1/goals/{id}` returns how long the goal has run: `running_seconds`, `running_since` and `running_as_of`. The
planner works it out on each read from records (`planner/running_time.py`), and stores nothing, so a reload or a
restart gives the same total. The records are the goal's `started_at`, its `goal_changed` events with
`changes.status`, its `plan_requested` and `document_review_started` events, and its tasks' `task_created` and
`task_status_changed` events.

The clock:

- Starts at the goal's first planning run, or a goal from a document at its first review
  (`document_review_started`), whichever came first. A goal with neither starts at `started_at`. Time before that, such as
  while the goal is saved, does not count.
- Stops while the goal is `paused`, whoever paused it and whether or not tasks still run.
- Stops when the goal is `met` or `canceled`, and goes on from the same total if the goal is reopened.
- Stops when the last work task ends `closed` and no work task is open. Planning tasks are not work, nor are a
  document's reviews. A failed task is work left, and a canceled one is gone. New work, a new planning run or a new
  review starts it again from the same total.
- Counts every wait: for plan approval, checks, review, or a budget, including `budget_exhausted`.

`running_seconds` is the total as of `running_as_of`, the server's time. `running_since` is when the stretch now
counting began, and null when nothing counts. The page shows `running_seconds` plus the time since `running_as_of`
while `running_since` is set, whatever its own clock says.

When the records do not give the start or every pause, `running_seconds` is null. That is so when a status change
does not carry on from the one before it, when the last one is not the goal's status, when a goal that is not saved
has no start, or when a started goal is stopped with no change recorded. It needs no new column or table.

### Budgets

**A goal's budget**, `max_usd`, covers all its tasks' runs, including planning, review and fixes. Single model calls
don't count. The task policy's `max_goal_usd` caps the budget plus overage: $100 by default, at most $1,000.

- `budget_overage_percent` is a whole number from 0 to 1000. A goal created without one takes Default overage for a
  new goal, on Configuration's Advanced tab (`default_overage_percent`, 10 by default), which `GET /v1/me/defaults`
  serves to the console's goal form. The blocking line is
  `max_usd × (1 + budget_overage_percent / 100)`, up to `max_goal_usd`. Saved values above the cap are cut when read.
- `block` is the only `budget_mode`. `warn` is refused (422), and a saved `warn` is read as `block`.
- With no `max_usd`, a goal has no total cap. Each task still stops at its own limit.
- At the line, no more tasks start, and the next check makes the goal `budget_exhausted`. It becomes `active` once a
  check finds its line is above its spend.
- **One sum.** A goal's counted spend comes from `goal_spent` in `tasks/spend.py`. Admission, the planner's check
  (`budget_api.figures`) and the run service's hold (`budget_activities._goal_budget`) all read it. It adds the goal's
  `attempt_finished` events. A goal that watches a label (`watch` is set) counts only the runs that ended since
  the first of the calendar month in UTC, from one events read of the goal since then. Every other goal counts all
  its runs.
- **A watching goal's budget is per month.** `max_usd`, the overage and `max_goal_usd` apply to the month, and the
  goal's budget read says `budget_period: "month"` so the console can label it. At the line the goal becomes
  `budget_exhausted` as any goal does: nothing starts, issues still join and wait. Needs you offers
  `raise_or_stop_watching`, "Raise the budget or stop watching". The first check of the next month finds the line
  above the spend and makes the goal `active`.
- Before each run, running tasks share what is left, so they can't spend the same money. If a task's share is too
  small, it waits for an operator. [Spend](#spend) gives the exceptions.

**A task's limit** covers all its runs, including reviews and fixes. Spending starts again at zero when an operator
sends the task back or starts it over, or when `renew` remakes it.

- Under `block`, the limit is the task's own, or Task spend limit with no size on the Advanced tab ($10 by default). It can't pass the task policy's `max_task_usd`: $100 by default,
  at most $1,000. The Task API refuses a higher limit (422).
- At the ceiling, a task waits until someone raises the ceiling, then its limit. Its hold can also end with `end_hold`
  or after 24 hours. A running task keeps the limit it started with.

**The deployment's policy** is the task policy's `budget_policy`:

- `block`, the default, enforces goal and task limits.
- Under `track`, neither stops work, but spending is still recorded. A new workflow ignores the task's `max_usd`. Its
  limit is the task ceiling, less any spending carried through recovery. Goals stopped by budget become active at
  their next sweep, and budget resume is refused (409).
- Services use a new policy within five seconds. If it can't be read, they use `block` and set each ceiling to $100.

**Resume** (`POST /v1/goals/{id}/resume-budget`) sets the budget to `to_usd` (409 if that is at or below the current budget; the console sends this), adds `add_usd`, or works out an amount from spending and unfinished
issues. It never passes `max_goal_usd`. It is refused if the goal would stay stopped (409). Resume and budget edits
make tasks waiting for the budget check again at once.

### Accounts, GitHub access and keys

Users see their own goals, reports and costs, and the goals their role reads ([Users](#users)). A goal they may not
read answers 404 on every planner route. A sysadmin also reads every user's goal, with its tasks, events and spend,
and changes only their own and the sysadmin goals: a change to another user's goal answers 404, but for Stop. An
operator key that names no user can read all goals ([Security](#security)).

**A sysadmin's Stop.** A sysadmin must be able to halt any user's work. Stop is the one change they may make to a
goal they may not change: another user's goal, or one on Muxxy's own repo that they may approve
(`access_levels.STOPPERS`, `owners.may_stop`). It raises no level in the table. A goal that reviews, plans or runs
serves it as the only move for that reader (`goal_moves.stoppable`), and `POST /v1/goals/{id}/stop` holds the same
rule. A goal they may change, their own or a goal Muxxy runs on itself, offers Pause, and its Stop answers 409. The
sysadmin must write a reason; a stop with none answers 422 and changes nothing. Anyone who is not a sysadmin gets
403. The route reads the goal and pauses it as the deployment's own work (`goal_moves.pause_for`, which also pauses a
deprovisioned user's goals), since outside a read another user's goal does not exist for the sysadmin. The goal's
running tasks are told as at its owner's pause. `goal_changed` records the sysadmin as its actor, with the status
change and the reason (`sysadmin_stop_reason`). The goal keeps that reason while it stays paused, and any move of its
status clears it (`store.update`). The top of the goal's page then says, for every reader,
`The Muxxy sysadmin stopped this goal for this reason: "<reason>"` (standing `sysadmin_stopped`,
`said.sysadmin_stopped`). Only a reader who may resume the goal gets the Resume step after it (`owners.may_change`).
The owner gets a notice with the same sentence that links to the goal
([Milestones and notices](#milestones-and-notices)). The owner resumes the goal as any paused goal.

**A sysadmin cancels a goal's tasks.** Stop lets a review, a check or a merge in progress end. A merge to Muxxy's own
repo deploys, so on a goal there the sysadmin also gets Cancel tasks, whether the goal runs or is paused already
(`goal_moves.may_cancel_tasks`). `POST /v1/goals/{id}/cancel-tasks` (`planner/cancel_tasks_api.py`) asks for a reason,
which the owner gets in the same notice. It pauses a goal that runs, as Stop does, and leaves a paused goal paused. Then
it cancels every task of the goal that has not ended, one that
is ready to merge included (`goal_moves.on_stop`). The pull requests stay open. A task's own reason names no one, since
its issue may be public. When the task service does not take every cancel, the answer says so and a second press cancels
the rest. On any other repo the route answers 409.

**Connecting GitHub.** OAuth asks for `repo` and `workflow`. Each sign-in has a one-time state for that operator, and
their console session must return it. Otherwise, the planner asks GitHub for no token. The token is encrypted in
`planner.github_connection`, beside the account's login and its number (`user_id`). A connection from before the number
was kept gets it at the next read of its repos. `logins.people` finds the console users a GitHub account is by that
number, which stays when the account gets a new login. A login finds one only while their connection has no number yet.
GitHub gives the number with each issue (`Issue.author_number`). The token is never sent to the console or a sandbox, logged or put in an event. A partial
`MH_GITHUB_OAUTH_*` or `MH_GITHUB_TOKEN_KEY` setup, or an invalid key, stops the planner at startup.

**Whose access a goal uses.** `goal.acts_as` records who a goal acts as, and `acting.of` is the one rule that says whose
GitHub access it uses. Every reader asks it, and `tests/test_acts_as_readers.py` fails one that reads the column by
itself.

| Goal's owner | On Muxxy's own repo | On any other repo |
|---|---|---|
| A sysadmin | Their connection | Their connection |
| A Muxxy dev | The GitHub App | Their connection |
| A user | The GitHub App, and Muxxy pushes and merges nothing | Their connection |
| Muxxy itself | The GitHub App | The GitHub App |

- Nobody but a sysadmin acts under a sysadmin's name. A goal someone else owns never uses a sysadmin's connection.
- `acting.for_repo` holds the rule for Muxxy's own repo again at each GitHub call, for work that names a person and no
  goal, such as a page a dev reads.
- One call goes by neither (`run_service/merge_as.py`): the merge of a dev's change that a sysadmin approved. It uses
  that sysadmin's connection, so GitHub shows the merge as theirs. When a trusted dev approved the change, or nobody
  had to, the App merges it. GitHub lets a sysadmin merge past the repo's rules, for an emergency merge by hand. The App
  must hold every one of them, so it is never a bypass actor in the repo's ruleset. So Muxxy first asks GitHub, as the
  App, whether the rules and required checks hold. While they do not, the App asks for the merge, and GitHub refuses
  it as for any change. The App also merges it when the sysadmin has no connection that works, and the task's timeline
  names who approved it (`merged_on_approval`). When GitHub itself fails, Muxxy tries the merge again.
- A task with no goal acts as the sysadmin whose email is its operator key's label. A key with any other label works
  as the App (`acting.of_label`).
- The publish and merge activities read, at that moment, whether the goal's owner may hold Muxxy's own repo
  (`run_service/repo_holder.py`). When they may not, Muxxy pushes and merges nothing, whoever asked, and the task fails with
  cause `not_held`. The Task Manager leaves it to a person.
- Before a pass of System health, `health/checks.own_repo` compares what the App's installation grants with every
  permission set the code sends (`APP_ASKS` in the code host's adapter and the GitHub tracker). It logs one setup
  problem that names what is missing, with a button to the App's permissions page. It asks GitHub once after the
  planner starts, and again only while something is missing.

**Acting as an operator.** A goal that uses its operator's connection works as them (`acting.py`):

- Clones, pushes, pull requests, reviews, checks, merges and GitHub issues use their token. They author the pull
  request. Specification files use the access of the person asking.
- The code host uses the GitHub App only when no operator is named. If an operator's connection fails, their goal
  never falls back to the App. If GitHub refuses the token, its task fails and asks them to reconnect.
- If GitHub connections are set up, console users must connect first. Their goals can use only repos they can push to.
  Being in the registry isn't enough. Reading issues, labels and specification files also uses their access.
- Operator keys can use registered repos and any others their operator can push to. Without GitHub connections, users
  can use only registered repos. A task created directly with an operator key needs a registered repo.
- Someone who can open the goal can take it over with `POST /v1/goals/{id}/act-as-me`. They need a working connection
  and push access to every GitHub repo in it. The change records `goal_acts_as_changed`. It answers 422 on a goal the
  read rule would not let act as them: a dev's goal on Muxxy's own repo, and a sysadmin on another person's goal.

**Model keys.** `MH_USER_KEYS` is `off`, `gcp:<project>` or `file:<directory>`. Any other value stops the service. A
user can save one key each for Anthropic, OpenAI, Google and TypeSafe, whose key pays for Jev. The provider must
accept a new key before it replaces an old one.

- Keys are stored only in the selected secret store, never in an event or log. Postgres has the key's id, its last
  four characters, and when it was saved. Model profiles contain key ids, not keys. The HTTP Gateway profile is
  registered when keys change and before each run they pay for.
- When user keys are on, the goal's owner pays. An admin with no keys uses the deployment's. Any other user without
  keys can't create a goal, and their goals' model calls fail with a message that says what to do.
- If an owner's keys pay, models from providers they have no key for are skipped, reviewers included. If none are
  left, the task ends and says what to do.
- A user may set one provider's key alone, so each tier lists two models of each provider, and the reviewers do too.
  A one-key user's failed run moves on to their provider's second model, and their work is reviewed by it. Saving AI
  models refuses a document that leaves such a user a tier with no model or a model with no reviewer
  (`ai_models.one_provider`).
- A run's grant names the profile. `user_keys.stamp` adds it to other model calls that user's keys pay for, including
  the writing pass.
- Embeddings and the deployment's own work use the deployment's keys. If a user's key is missing, the call fails and
  never uses the deployment's instead.
- Every model call to the gateway names who pays: a goal's owner (`work.Work.for_goal`), the console user asking,
  or the deployment (`work.Work.for_deployment`, or a service's own request). `user_keys.stamp` refuses a call that names
  nobody (`NoPayer`), so a path that forgets the owner fails instead of billing the deployment.
- One `Work` (`work.py`) says who a piece of work is for, who pays for it and who it acts as on the code host. It also
  names the goal and the task the work is about, which only a model call's record reads: `Work.for_goal`,
  `Work.for_task` and a request whose path names one set them, and `Work.on` sets them for a step. The
  code host (`code_hosts/`) reads whose access to use from `Work.acts_as` and from nothing else. Only
  `Work.from_request`, `Work.for_goal`, `Work.for_task` (in an activity), `Work.as_user` and
  `Work.for_deployment(reason)` make one. `work.run()` is the only code that sets those values, and
  `tests/test_work.py` fails code that sets them another way. A workflow holds ids, never a `Work`.

### Needs and reports

`planner/needs.py` alone decides what needs a person. A model can word a need, but can't decide whether one exists or
choose its button. Every page reads its answer:

- A planning goal whose plan finds every part already done (`plans.all_done`, served as `already_done` with the plan)
  has one need, `finish_goal` (Finish the goal), in place of Approve and Plan again. It reuses `POST /v1/goals/{id}/complete`
  and the `goal_met` event, which the route allows for a planning goal only for such a plan. The Plan page says the
  work is already done in one line, and an "Already done" finding offers no button.
- Each goal row has `active_at` (`planner/goal_activity.py`, set in `standings`): the latest of the goal's `updated_at`
  and the `status_changed_at` of its current open tasks, or its `updated_at` when the tasks could not be read. The left
  pane lists open goals by it, latest first, and ties go to the goal created later. Other lists keep their order.
- The goal's standing (`planner/goal_standing.py`, `of_goal`) waits on a person exactly when nothing in the goal moves
  (`actions.moving`, the one rule for whether a task moves, and `issue_standing.of` for an issue with no task) and its
  needs ask for something. A goal whose issue a planning run decides on is moving: "Muxxy is planning 2 issues". The
  banner shows that
  standing's one sentence, and the needs list below says what each thing is. A reviewing goal waits on a person
  whenever its needs ask for something: its review, its fix that did not land, or a need of one of its tasks, in that
  need's words, and the merge of the pull request that fixes its document in the stage's: "Muxxy's fix of the document
  waits for you to merge pull request #N." Otherwise it says what Muxxy does in
  its stage: reviewing the document, fixing it in pull request #N, or reviewing it again once the fix merged. A
  planning goal says what Muxxy does with its plan, and once the plan waits for its owner, what its need says. A goal
  that stopped after the stage its owner set it to stop after stands `stopped`: it says how that stage ended and that
  it goes on when its owner picks what comes next, and never that it is paused, though its status stays `paused`. A
  goal a sysadmin stopped stands `sysadmin_stopped` while it stays paused, and the line at the top says their reason
  ([A sysadmin's Stop](#accounts-github-access-and-keys)). The standing names the stage it speaks for (`stage`), and
  the goal's page draws such a standing at its top at every stage (`GoalStanding.tsx`). When it names one need, the
  merge of a task's pull request or the plan's, it serves that need's action and key (`need`), and the line draws its
  button: Merge pull request #N, or Open the plan, which opens the Plan tab. A planning goal whose plan waits for its
  owner shows "Plan waits for you" in its status badge (`goalBadge`).
- Each need is drawn once on a goal's page, by the part `console/src/features/goals/needOwners.ts` names: the line at
  the top draws the later stops of a stopped goal, Build this plan and the need its standing names (`ownerOf`), the
  Document review section draws the review's and the fix's decisions, and the planner's Needs you draws the rest. The
  header leaves out a move a listed need offers (`headerMoves`). `needOwners.test.tsx` fails a page that draws one
  twice.
- The Tasks page's Waits on you lists the tasks the needs name (the Task API's `ids`), the same set whose status reads
  Needs you. The needs list's rows draw from those tasks.
- Unstick acts only on the tasks a goal's needs ask about, and the Activity tab's waiting and blocked follow the needs'
  check of a task (`actions.waits_on_operator`).
- `needs.asks_of` is the one rule for whether a goal asks at all: open, only planned, or waiting to start. A paused
  goal asks only for its Resume, so the header's count and the Board's Needs attention agree.
- A held issue's card offers no button for a hold Muxxy lifts itself (`actions.lifts_itself`, the check the needs
  use, which asks `issue_standing.lifter`). A task set aside at Assertive or YOLO is no need: its page says the goal goes on without it, and its button
  brings it back. A goal update's needs pass the same YOLO filter (`needs.without_steps_muxxy_takes`), so no page
asks for a step Muxxy is taking itself. A need's sentence comes from the task's facts, never its raw recorded reason.

A waiting goal (Start after, see Creating a goal) is paused, so `needs.gather_both` reads it as it reads a goal that
only planned. `actions.for_goal` gives it the need `resume` when a goal it waits for is `stalled`, `paused` or
`budget_exhausted`: "<goal> waits for <other goal>, which is <state>." Its label is "Start now", and the button runs
the goal's Start, which ends the wait.

A set-aside issue held for a plan problem, such as a wait on a step the plan no longer has, is in the goal's needs at
every autonomy level, YOLO included (`actions.person_only_hold`). Its buttons are Plan again, then Open issue. One
Muxxy lifts itself, one a system outside Muxxy holds and one with a task stay out.

An open issue of an active goal is stuck when nothing in the records has moved it for 15 minutes (`stuck.AFTER`) and no
need asks a person about it (`planner/stuck.py`). Each issue is decided by itself: a task that runs, a plan being
written and another issue that moves say nothing of it. For an issue with no task, `issue_standing.of` says whether
anything moves it. One whose next step is the planner's next sweep (`Standing.next_pass`) counts too, since a sweep
takes that step well within the 15 minutes. So does one in a goal whose planning run never started
(`plan_pass.NO_RUN`). For an issue with a task, the task does (`actions.moving`). A wait for a change a run needs moves
it only while the Task Manager still waits for that change. A paused goal's issues are never stuck, since the goal gives
them no step, and their wait starts again when it resumes.

The time is on the issue's link. At the end of each sweep of a goal, `stuck.look` reads each of its issues and sets
three columns of `planner.issue_link`:

- `still_since`: when a sweep first found nothing moving the issue. It is cleared once something does.
- `stuck_at`: when the issue became stuck. The planner logs an error marked `defect` then, once for each time an issue
  gets stuck, so System health lists it.
- `stuck_step_at`: when Muxxy took its own step.

Muxxy takes the first step itself, once, in a goal whose issues it plans without asking: a goal that takes in its
issues, or one at Assertive or YOLO. It plans the issue again, as the need's first button does (`plan_issue_again.py`), under the
limits on planning nobody asked for. It claims the step on the link before it takes it, so a second planner or a
restart never pays for it twice. While another plan of the goal is being written or waits for a decision, the step
waits, for 15 minutes at most.

When that did not move the issue, or in a goal that asks its owner, `actions.for_goal` gives the need `stuck_issue` for
that issue, labeled "Decide on this stuck issue". Its sentence (`said.stuck`) names the issue, gives the cause and says
what Muxxy tried. The cause is the hold's own sentence, the reason its task stopped, or the step that never came
(`said.STUCK_STEPS`). It says "This is Muxxy's own error" unless the issue waits on an outside system, or its task is done
and only the issue is open. Its buttons are Plan again, Open the issue and Remove from the goal. An issue no planning run
could take, such as one whose repo Muxxy does not know, has only the last two. The issue's card and panel show the same
sentence and buttons.

A goal whose every task was canceled has one need, `stuck_goal`, whose button shows the goal's issues
(`actions.canceled_need`).

Each status change a workflow writes and each Task Manager decision has a kind and its facts beside its reason:
`reason_kind` and `reason_facts` on the task, and `kind` and `facts` on the decision. The facts are small: a pull
request's number, an issue's key, a round, check names. `said.py` `KINDS` holds one sentence for each kind: what
happened and what comes next, two sentences at most at low detail, at each tone and detail. The task read, the
`task_status_changed` v5 event and the `task_standing` v5 event carry `said`: the words at the default setting, its
`wordings` at every tone and detail, the kind and the raw reason. `said.ts` `sayServed` picks the reader's tone and detail from them.
The status event also has `cause` and `next`. For a change to `failed` they are what stopped the task and what would
let it go on, from its diagnosis (`said.failure`, which reads `said.stop`). For any other change both are null. Its
`summary` is the card's summary of a review loop that stopped with no review's findings standing
(`explain.stop_title`), and it titles the step the task stopped at. It is null otherwise. A reason with no kind,
from an older record, is cleaned instead, by the same rules in `said.py` and `said.ts` (`tests/said_cases.json`).
The raw reason stays under Details.
Updates, Overview reports and answers, narratives and the suggestions in What's left are written in the planner's voice
(`planner/voice.py`). Each user's Overview reports and answers cover only the goals they run (`owners.held`), not
those their role only reads, and share Daily cap on each person's Overview (`overview_max_usd`, Advanced) each UTC
day; past it a question answers 429. Operator keys that name no user cover all goals, with their own limit. Earlier
costs that day count, even after a restart. At the limit, no model is called. The suggestions and narratives share
Daily cap on narratives and What's left suggestions (`narratives_max_usd`, Advanced) a day. Narratives and What's
left suggestions (`narratives_enabled`) turns both off, and Narrative readers (`narrative_readers`) names who a
narrative is written for. Least time between two planner updates on a goal (`updates_min_seconds`, 90) and Least
time between two Overview reports (`overview_min_seconds`, 300) space them out.

The Overview reads current work and history separately. Needs you and the Inbox share `GET /v1/needs` and
the same buttons. Open goals uses the paged goal list and the standing each goal's page shows. An active
watch with no work left or blocker says "Watching for new issues" (`planner/goal_standing.py`). Task spend
today is the UTC day's total in USD from `GET /v1/overview/spend-today`, independent of the history window.

The Overview asks `GET /v1/overview/activity` (`planner/overview_activity.py`) for the 10 newest changes the
reader can see in the last 24 hours. The planner supplies the action, words and links to each goal, task, PR
and issue. It lists each hold on an issue, in the hold's own sentence, and its release. It also lists an issue that
became stuck, Muxxy's own try to plan it again, and the issue moving again (`issue_stuck`, `issue_planned_again` and
`issue_unstuck`). An issue without a tracker URL opens on the goal's Work tab by its full ref. Activity uses the
Board's icons for shared actions and remembers whether the reader folded it. The store replaces the list
on changes, on reconnect and once a minute as older work leaves the window.
No history entry decides what needs a person now.

Opening the Overview requests no report or narrative. Only older clients ask for reports, and the sweep
never writes one. Ask about work sends a question only when the person presses Ask. The planner treats a
question as data. Its model must follow no instruction in the question.

The server decides the rest of what a person can do, and the console draws it with no rule of its own. A task's standing
serves its moves, the one recommended, and the diagnosis of a failure (`supervisor/explain.py`). `explain` writes the
words for the diagnosis its cause names, or for the one `failures.from_words` finds in a record with no cause. A failure
no rule writes names its cause in the sentence `said.py` has for the record's kind. A record with no kind names its
line as recorded, in the words a person reads (`said.inline`). Its fix is the move that lifts the cause, which the
task's buttons offer first. For a change a failed task's run needs that has not merged, the fix says Muxxy waits for
it. A review loop that stopped on such a change goes back to review with the retry waits, so its fix says to retry
once the change is on the default branch. Each goal serves its
moves, its budget alert and its cancel effects (`planner/goal_moves.py`). Each issue on a goal's Board serves its column
and its line (`planner/board.py`). `GET /v1/goals/{id}/lanes`
(`planner/lanes.py`) serves every run that planned one issue, from the moment the first starts, with the issue's build
(`plans.runs_of`), and the task's page draws them as lanes. The plan serves its decision, with its blocking findings and Review again. A step
Muxxy takes at the goal's autonomy is left out of every one of them. `tests/planner/test_needs.py` reads every console
file. It allows a rule on a record's raw fields only where the rule draws a served state, or reads another thing's
status such as an HTTP answer.

Work held by an outside system is never a need. A task whose owner is `outside` is left out, and so is an issue held
because the code host did not answer. A goal whose remaining work all waits on one has the standing `outside`, with
the system's id in its `outside` field. A service problem whose message names an outside system is left out while that
system is down, and when it last happened before the system came back (`actions.waits_out`). A problem with one of
Muxxy's own systems stays the sysadmin's. `GET /v1/outside` (`planner/outside_api.py`) answers every page: the
systems that are down, each with its id, name, sentence, status page, since when, and how much of the caller's own
work it holds.

For an admin, `GET /v1/needs` keeps System health's part in `kept.py`, dropped by `health` events, so System health is read once between two of them.

`GET /v1/needs` also keeps the whole list for each person in `kept.py` (`needs.served`). A change of a kind the
console's read is on (`needs`, `config`) drops it, and so does a `health` change. It stands for `needs.WATCH_SECONDS`
(60 seconds) at most, and only while the planner hears the event stream. So the tabs that read the list after one
change build it once. The planner's watch builds the list fresh each turn, since it finds the changes no event says.
A build in which a read failed, such as the Task API's, is served but not kept, so the next read tries again.
One build reads the open goals' tasks in one Task API read and gives each goal its own, through `membership.current`
(`needs._tasks_of`). That read names the open goals (`GET /v1/tasks?goal_ids=`, `TaskClient.of_goals`, 200 goals a
request), so the closed tasks of ended goals are never paged through. It reads each goal's links, latest plan, waits
and plan suggestion in one session (`needs.goal_rows`).

`GET /v1/needs` serves the held work apart, as `waiting`: each item has a need's shape and `held_by`, the system's
id. It asks nothing and is not counted. `GET /v1/tasks?has_it=outside` lists the held tasks. Repo health gives each
repo `held_by` and each of its goals `outside`, and its `failing` count leaves out a held base.

`GET /v1/needs` also serves `informs` to a sysadmin: what happened that they should know, such as an issue System
health filed, a user's first sign-in, a task that stopped in another user's goal or a server that Muxxy added or
removed by itself.
`planner/informs.py` decides each item from the event that records it. An item has a link and no action, is not
counted, and leaves that sysadmin's Inbox once they open it or mark all read (`POST /v1/sysadmin/informs/read`, kept
in `planner.inbox_read` for a week). The planner reads the last week's events by time (`GET /v1/events?since=`) once for every sysadmin and keeps the items
in `kept.py` until an event of a kind they come from drops them, or 30 seconds at most. It reads the newest 200
events of each type by themselves, so many of one type hide none of another.

A user's first sign-in is one such item. When the edge reports a sign-in, `planner/users.py` `signed_in` sees that
the user's last sign-in was empty before it and records `user_first_sign_in`, with their email and first name. The
event names no goal and no owner, so its store tells it to sysadmins alone (`owners.event_clause`). The item reads
"<name> (<email>) signed in to Muxxy for the first time." and links to the Users page. The planner marks it `notify`,
so every sysadmin's open console shows it as a notification the moment it arrives, whatever their browser
notification setting (`components/Inbox.tsx`). Opening it marks it read, as any item.

A task that stops in another user's goal is one too. The Task Manager records `task_stopped` where it logs the stop
(`supervisor/stops.py` `recorded`), once for each stop, with the task, its goal, the goal's owner, the cause and the
reason. The event has no `owner` field, so its store tells it to sysadmins alone.
The item reads "<owner>'s task stopped: <task>", gives the reason, links to the task and is marked `notify`. A
sysadmin gets no item for a goal of their own, since their Needs list has the task. A stopped task is never a problem
on System health.

A change of the added servers is one as well, when `machine_size_changed` says that Muxxy asked for it. The item reads
"Auto-scaling added a server. Muxxy can now run 19 task sandboxes, up from 12." and says how much more or less the
servers cost per month, to the dollar: "The servers now cost about $279 more per month." With Auto-scaling off, Muxxy
still removes a server to fit the limit and replaces one that stays down. So a change that adds no more servers than it
removes names Muxxy: "Muxxy removed a server. It can now run 12 task sandboxes, down from 19." The item links to Scale
and cost and is marked `notify`. A server a person added or removed makes none, and neither does one deleted by hand. Scale and cost
lists each of those. Auto-scaling never changes the main server. An event from when it did, before added servers, keeps
its words: "Auto-scaling resized the server from 12 task sandboxes to 28."

### Milestones and notices

What the console tells one person once is a notice: a row of `planner.user_notice` (`planner/notices.py`), with
the person, a key that makes it once for them, its kind, what it links to, when it came due and when the console
showed it. Its row rule (`row_rules.BY_OWNER`) lets each person read only their own. `GET /v1/me/notices` serves
the caller's notices that are due, and `POST /v1/me/notices/seen` marks one seen and answers the rest, so a notice
shows on the first page the person opens, on whichever device, and on no page after. Each kind in `notices.KINDS` holds the line
that names it and whether the console celebrates it. Every notice for one person uses this store: the code that
finds it calls `notices.add` with a kind of its own. `add` records `user_notice_due`, whose `owner` is the person,
so only that person's console reads its notices again.

A sysadmin's Stop of one of the person's goals adds a `goal_stopped` notice, whose key names the goal and the stop,
so a second stop is told too. Its line is `said.sysadmin_stopped` with the sysadmin's reason, and it links to the
goal under its title. A kind's line can be made from the notice's facts (`Kind.line`).

A sysadmin's replacement of AI models adds a `models_replaced` notice for each person with a goal underway that
started a run on a replaced model (`planner/model_swaps.py`). Its key names the saved version, so each replacement
is told once. Its line is `said.models_replaced`, which names each replaced model their goals used and the model
that took its place.

The first two kinds are milestones (`planner/milestones.py`): a person's first merged pull request on Muxxy and
their first goal met. A third celebrated kind, `trusted`, is a Muxxy dev's first time at Trusted: `trust.tell` adds
it with a link to their level in Settings, and its key makes it once for each person. Muxxy's own events decide the
milestones: `pull_request_merged`, which the Activity tab counts merges
from, and `goal_met`. A goal's milestones are its owner's, and a sysadmin goal is nobody's. Each of those events wakes
a pass (`milestones`, on the leader), which reads them after where it last read, kept in `planner.milestone_read`.
It reads again the last 1,000 positions, as the event service's tail does, for an event that commits late. A
person's first of each kind adds their notice; a later one adds nothing. So the pass acts on each event once, and
no page reads the event log for it. The migration that made the store kept every milestone reached before it as already
seen, and started the pass at the newest event then, so the console celebrates no merge from before the release.

The console celebrates a due milestone (`features/celebrate/Celebrate.tsx`, mounted for every signed-in person).
The octopus comes down from the top of the screen and throws confetti, over one line that names the milestone and
links to the pull request or the goal. The line opens with "Congratulations!". The console marks it seen the moment
it shows. It leaves 8 seconds after the octopus lands (`STAYS_SECONDS`), flying back up with its line, and waits while
the pointer is over the line or the keyboard is in it. The X and Escape close it sooner. A mark that fails leaves it
due, so the next page shows it. A notice that is not celebrated shows plainly
at the top of every page, from the same read (`features/celebrate/Notices.tsx`): what it links to, its line and a
Close button. Showing it marks nothing, so it shows on every page and device until the person closes it. Close marks
it seen through the same send, and a close that fails says so beside it. With reduced motion on, the octopus and the
line show still, with no confetti, and fade out when it leaves. A sysadmin who views the console as another role can
play each celebration from the strip's Show celebration menu (`components/ViewAs.tsx`). It is the same component with
a sample line that links nowhere, and it sends nothing, so it marks no notice seen. The samples copy the planner's lines, and
`tests/planner/test_notice_lines.py` holds the two to the same words.

### Talk with Muxxy

A spoken conversation is one model call that stays open. `ai.converse` (`src/meta_harness/ai.py`) opens the HTTP
Gateway's `WS /v1/speech-to-speech` for a `Work`, beside `ai.ask` and `ai.hear`. Sound goes in and comes out as
bytes, and everything else as the gateway's frames.

- **Who pays.** Work that named nobody to pay opens no conversation. The socket's handshake names the payer's
  model profile (`user_keys.stamp`), so the person's own key pays.
- **Spend.** The spend limits are checked before the conversation opens. The gateway reports the running cost in
  each `usage` frame. At each one `converse` records the increase under the job `talk` and checks the limits
  again. At a limit it ends the conversation, and `Conversation.stopped` holds the limit's error. The gateway's
  last report comes with its `session.ended` frame, and leaving a conversation asks for it and waits up to five
  seconds. A conversation whose socket is lost keeps what was recorded and loses the cost since its last report.
  Every row of a conversation holds its one request ID, from `session.started`. One that fails or is lost adds a row
  at no cost that says so.
- **The model** is the AI models job "Talk with Muxxy" (`config/ai_models.py`). It takes one model, since a
  conversation cannot move to another model halfway. It picks from the active models that take and give speech
  through an engine Muxxy supports (`config/catalog.py`).
  No coding tier and no other job is offered one. `config/planner.json` ships the job with
  `openai-realtime:gpt-realtime-2.1`. A models document with no entry for the job uses that one, and one that
  lists no model for it turns talking off.
- **`GET /v1/me/talk`** (`planner/talk_api.py`) says whether the caller can talk: `chosen` when the job has a
  model, and the provider whose key that model runs on, with whether the caller's work has a key for it.
- **Failures.** The gateway says why in an `error` frame, then closes the socket with a code. `converse` raises
  an `AiError` worded as every model call's is, such as "The HTTP Gateway answered 429 (provider_rate_limited)",
  so System health counts a provider's failure against the provider.

The planner holds the conversation (`planner/talk.py`). A person's console opens `WS /v1/me/talk`, and the route
runs under that person's own `Work`, so their key pays and each tool reads only what they may see.

- **Frames.** Sound is bytes both ways. The console sends `pages` first (the pages it can open for the person),
  then `text` (words typed, or a suggestion pressed), `page` (the page the person has open), `form` (that
  page's form, null once it has none), `opened` and `filled` (what came of a page to open and a form to fill
  in) and `end`. A `page` frame holds the page's `address` (its path, with `?tab=` for the open tab), its
  `title`, and the ids of the `goal` and the `task` in its path. The `pages` frame also holds the viewer's time
  zone (`zone`, kept as `Session.zone`), so Muxxy can say a time as the console writes it. The planner sends
  `started` with the sample rates and the time limit, then the gateway's own `transcript`,
  `user_speech_started`, `user_speech_ended`, `interrupted` and `turn_end` frames as they are, an `understood`
  frame for each thing Muxxy understood, `suggest` frames with things to say, `ask` and `answered` around a
  question, `open` and `fill` for a page and a form, and last one `ended` frame before it closes the socket.
  Each side ignores a frame it does not know, so an old console and a new planner run side by side.
- **The person speaks first.** The planner sends the model no words of its own, so Muxxy says nothing until the
  person does. The console offers things to say about the open page meanwhile (What to say next, below).
- **The open page** (`planner/talk_page.py`). The `pages` frame lists each page's address as a pattern, such as
  `/tasks/:task?tab=spend`. The module reads those patterns both ways: it fills in the ids of a page to open, and it
  finds the ids in the address of the page that is open. The planner matches a `page` frame's address against the
  pages of the conversation, a tab's own before its page's, and keeps the page's label, what it shows and the goal
  or the task on it (`Session.page`). A page the list lacks, and one from a console that sends no address, is known
  by the frame's title and ids. Only a `page` frame changes this record, so it holds whatever Muxxy speaks of.
- **Instructions.** The model's instructions are the prompt `talk` (`config/prompts/talk.txt`): the locked skill
  `talk-with-muxxy`, then the planner's voice. They are passed to `ai.converse` as a rendered prompt, so each
  record of the conversation's cost names the prompt and its text, as a single call's does. The planner stops at
  startup when the skill is missing or not locked.
- **Tools** (`planner/talk_tools.py`). The model says only what a tool returned. A tool is its schema, the
  coroutine that answers it and what it offers to say next, and a new one is an entry in `TOOLS`. Each answers
  from the planner's own reads as its pages are served them (`Reads`, which `planner/service.py` fills), so a
  tool builds nothing of its own. No answer holds a link or a path. The ids it holds are the ones a tool takes back: a
  need's key, a found entry's id, and a `page`, which `open` takes.

  | Tool | Returns | From |
  |---|---|---|
  | `needs` | How many things need the person, and one of them: the first, or the one after the need the model names by its key. Its sentence as a page draws it and what it asks | `needs.gather` |
  | `goals` | The person's open goals, newest first: how many, and the first eight by title with where each stands | The goal list's rows |
  | `goal` | One goal: where it stands, its tasks by stage, what it has cost, its budget and what it needs. `when` it started, or was created if it has not. Its newest tasks (`parts`) and its `page` | The goal's row, its tasks, the needs list |
  | `plan` | One goal's plan: its tasks by title, new ones and picked issues alike. What it may spend, its open questions and its review's open findings. What it asks now, with its buttons' labels. `when` it was last saved or approved, and its `page` | The plan as its page shows it, the plan's events |
  | `task` | One task: its stage, and why it waits in the sentence its row serves. Whether it has a pull request, what it has cost and what it needs. `when` its status last changed. Its runs that ended, pull request, checks and reviews (`parts`) and its `page` | The Task API, the needs list, the task's events |
  | `look` | The newest things of one kind, ended ones too, each with when it happened and a page `open` takes, and whether there are more. With no kind, what happened last. It can be held to one goal or one task | The table of kinds (`planner/things.py`), the Overview's activity |
  | `page` | The page the person has open and what it shows, the `task` or the `goal` tool's answer about the one on it, and what the person can ask, open and do there (`offers`) | The `page` frame, those tools, the catalog |
  | `find` | The entries that fit what the person wants, by meaning, or by words when no embedding can be made | The catalog |

  The catalog (`planner/talk_catalog.py`) holds the routes each service can be asked for by voice and the pages of
  the conversation. `find` and `page` give a sysadmin's entry only to a sysadmin, and only the pages the person may open.
  `page` gives the entries that take the page's own goal or task, up to 40: the questions first, then the pages, then
  the changes, those that run at once before the rest. `more` counts what is left out, which `find` still finds. A task's cost is the total its spend route adds up,
  and is left out for a person who may not see it.

  `when`, `parts` and `page` are the answer's card (`things.card`, `planner/things.py`). That module holds a table with a
  row for each kind of thing: how its newest ones are found, the kinds that belong to one, and the console page that
  shows it. The finders are in `planner/things_work.py`. They read what has no list route from its newest events
  (`planner/things_events.py`), and a task's runs as its Attempts tab does (`planner/task_attempts.py`). A part gives how
  many there are and the newest few. It says `more` when it did not count them all, and `unread` when its read failed.
  A part with none is left out.

  What a goal or a task needs comes from the needs list, never from its own fields. When the person has dealt
  with a need and it has left the list, "next" goes on from where that need stood. Every call is answered once:
  a tool that failed, or one the model made up, answers with an error in plain words and the conversation goes
  on.
- **The kinds of thing** (`planner/things.py`). `ROWS` has one row for each kind of thing a goal's page or a task's
  page shows, and one for what went live. A row holds the words people use for the kind, where its things are found,
  the words it can be narrowed by, the kinds that belong to one, and the page that shows one.

  | Kind | One thing is | Found in | Page |
  |---|---|---|---|
  | `goal` | A goal | The goal list | The goal |
  | `plan` | A version of a goal's plan | `plan_saved`, `plan_approved` | The goal's Plan tab |
  | `plan_review` | A review of one plan version | `plan_review_finished` | The goal's Plan tab |
  | `document_review` | A review of one version of a goal's document | `document_review_finished` | The goal's Overview tab |
  | `update` | One of a goal's updates | The saved updates of a goal named, else `goal_update_written` | The goal's Overview tab |
  | `issue` | One of a goal's issues | The issues its Work tab shows | The goal's Work tab |
  | `task` | A task | The task list | The task |
  | `run` | A run of a task that ended | The task's attempts | The task's Attempts tab |
  | `pull_request` | A task's pull request | `pull_request_created`, `pull_request_merged`, `pull_request_closed` | The task's Changes tab |
  | `checks` | The checks of one commit | `pull_request_checks`, `merge_checks` | The task's Checks tab |
  | `review` | One round of a task's review | `pull_request_reviewed` | The task's Reviews tab |
  | `deploy` | A merge that went live | The `merge_checks` that say `live` | Repos |

  The finders (`planner/things_work.py`, `planner/things_more.py`) give a kind's things newest first, ended ones too,
  and read as the person asking. For a kind with no list they read the events in the table. An update, a plan review
  and a document review say what their saved row says, as their page does, so no answer here asks a model.

  `look` gives up to eight things of a kind and says whether there are more. It also says so when a search stopped
  before it had looked everywhere. With no goal named, `issue` reads the five goals that started last. A search of
  events stops after five pages: of nine events each for `plan_review`, `document_review` and `update`, and of 200
  merge records for `deploy`. With no kind, `look` gives what is new: the Overview's activity, however old.

  The `goal`, `plan` and `task` tools add what the page shows beside their own answer (`things.card`): when it
  happened, the newest things of each kind that belongs to it, and the page of each.

  `tests/planner/talk_questions.json` holds real questions, each with the call that answers it and a fact the answer
  must hold. The test runs each call with no model, and fails a kind that has no question.
- **Most recent.** In place of a name, `most recent` is the newest one, ended or not, for a question and a change
  alike: the goal that started last, or was created last when it has not started, and the task whose status changed
  last. `most recent started` is the one that started last, and `most recent created` the one created last.
- **A question Muxxy cannot answer.** The skill has Muxxy call `find` before it says so. A `find` that finds nothing
  ends its line as `missed` (What Muxxy understood, below), so the log shows how often Muxxy had no answer.
  It keeps no words of the question.
- **A route closed to voice** is `spoken.Unspoken` (`spoken.py`). A GET of the planner or the task service also says
  one of two things:

  - `answered_by`: the kind, or the route open to voice, that says what it holds. The kind `task` answers for the task list.
  - `never`: why nothing Muxxy says can hold it. `spoken.Never` has the four reasons: its text is too long to say, it
    is a form's own data, it is the person's own settings, or only a probe or another program calls it.

  That a page shows it is no reason. `tests/test_spoken_routes.py` fails a closed GET that says neither, unless it is
  on the test's list of those still to move, which only gets shorter.
- **Which goal or task.** A tool takes a name: the title, or the words the person used. One whose title is the
  name is it; else the only one the palette's search finds for the name. When several fit, the answer holds
  their titles (`which`) and Muxxy asks which. With no name a tool answers about the one the conversation is on:
  the goal or the task a tool last spoke of, or the one on a page the person opened since. A page that shows no goal
  or task, and a change of tab, leave the conversation where it was. When there is none, it answers about the one on
  the open page. So "it" and "tell me more" need no name. The name `open page` always means
  the one on the open page, whatever Muxxy last spoke of: "this task" and "the one I have open" use it. A task's page
  has the task's goal too. When the open page shows no goal or task of that kind, the answer names the page and
  Muxxy asks which one is meant. The name `most recent` means the newest, finished or not, for a question and a change
  alike: the goal that started last, or was created last if it has not started, and the task whose status changed last.
  One function decides all of this (`talk_tools.meant`). `look` uses it for `open page` and `most recent`, and matches
  any other words in its `of` against goals and tasks together, a whole title first (`talk_tools._belonging`). For a
  kind that belongs to goals, such as a plan, a task stands for its goal.
- **A goal by voice** (`planner/talk_actions.py`). Muxxy creates a goal through the create route, as the person. One
  that gives only a description needs no repo named, since the route plans it from that and picks its repos ([Goal
  types](#goal-types)). When the route refuses for a reason the person can fix (a `YoursToFix` or a `SettingError`, or
  an input it cannot take), the planner sends the console an `open` frame for New goal, as Muxxy sends one for any
  page it opens, and fills the form in with what the person asked for. Muxxy then says why the goal was not created and
  goes on from the form's open step. A form the person has already started keeps its answers. When another system
  failed, nothing opens.
- **A form by voice** (`planner/talk_form.py`, `planner/talk_actions.py`). A console page can give the conversation its
  form: the steps with what each asks and lacks, the fields with their values and choices, and the buttons. The console
  sends it in a `form` frame, and again when it changes. The model gets one tool, `form`, which returns the form, sets
  fields and presses a button. New goal is the one page that gives its form, so Muxxy fills it in with the person when
  they ask for a new goal (the skill's "A new goal").

  The planner matches each value by its field's kind, as it does every spoken input: a repo or a choice with the field's
  own list, a spec with the repo's files. It sends nothing for a value that fits none, and tells the model why. What
  fits goes to the console in one `fill` frame, with the button to press. Some fields show only once another is set, as
  most of New goal's do once it says what the goal starts from. Those go in the next frame.

  Each form has a version, which goes up when the person or a fill changes it. A `fill` names the version the model
  was last told. The console does nothing with one made against an older version and answers with the form as it is, so
  the person's own click or key press stands.

  A button that saves asks first. The first call returns a question, as `do` returns one for a change, and the button is
  pressed on a second call after a clear yes, on the version the question was about. The console holds the same rule: it
  presses such a button only when the frame says the person agreed.
- **What to say next.** The planner sends the console `suggest`: up to four short things the person can say. Until
  the person speaks, they are about the open page: "How is this task doing?" on a task's page, "How is this goal
  doing?" and "What is in its plan?" on a goal's, and "How are my goals doing?" on any other, each with "What needs
  me?". They go out as the conversation opens and with each `page` frame. After a tool call they come from what the
  tool returned. After a need: "Tell me more" and "Next". After the goals: one to ask about by title. After a goal:
  "What is in its plan?". After an answer that asks which: the titles. What the answer says the person can do comes
  first, such as "Approve the plan", since saying it does it. After a change's question: "Yes" and "No". The person
  can say anything else.
- **What the person asks, changes and opens** (`planner/talk_actions.py`). An entry `find` or `page` returned is used
  by its id: `ask` calls a question's route, `do` makes a change through its route and `open` opens a page. The model
  carries these few tools on every turn, however many routes the services have. A route is called under the
  conversation's own `Work`, so it meets the row rules and checks a console call meets. The planner checks each call
  first:

  | Check | A call that fails it |
  |---|---|
  | `find` or `page` returned the id in this conversation, and its kind is the tool's | Is answered as an error |
  | For a change, the person has spoken since the last one was asked or made: the gateway's `user_speech_ended`, or a `text` frame | Is answered as an error, so words a tool returned set off no second change |
  | The goal or the task it is about is found as every tool finds one | Is answered with `which`, `tell` or an error, and nothing runs |
  | Each input is one the entry takes, and its value fits the input's kind, such as an amount above zero | Is answered with `tell` or an error, and Muxxy asks for it |

  An answer over 6,000 characters is cut. The AI models page's state is longer, so Muxxy gets a short form of it
  (`ai_models.told`): each place with its models, and each model that can be replaced.

  A change comes back to the model as a question (`ask`), and the console shows the same question (the `ask` frame:
  what will happen, what it is given, and the title of what it is about). A change its route marks `at_once`, such as
  Pause, runs with no question, unless it was given an amount or words, deletes something or was matched by
  words alone. The change a question holds is made on a second call with the question's id, once the person's
  own words are a clear yes. The planner reads those words itself (`planner/talk_yes.py`), since the model can
  take a "no" or a noise for a yes. Any word of a no makes the answer a no, and nothing runs. Words that are
  neither, such as a question or "yes, but", leave the question standing, and Muxxy asks again. The words of
  something said aloud come as a `transcript` a moment after the person stops speaking, so the planner waits up
  to four seconds for them, and words that never come are no yes. Words the person said before the question
  never answer it, even when they come in after it. A press of Yes or No on the console is a `text` frame, so
  one path makes a change. A question ends with an `answered` frame: when the change is made, when the person
  says no, when another change follows, or when the person spoke and the model's answer to that ended with
  nothing made.

  The gateway ends a turn (`turn_end`) for every reply of the model's, so the next turn to end after the person
  speaks may not be the answer. They may say yes while Muxxy is still asking, and a reply that calls a tool ends
  its turn before the call's result is in. `planner/talk_turns.py` follows the frames and says which turn was the
  answer.

  `find`, `ask`, `do`, `open` and `form` run beside the model's frames, since a route or the console takes its time
  and the person may speak meanwhile. A console that has not said within 30 seconds whether a page opened is told to
  the model as that. After a change the model is told where the goal or the task stands now (the `goal` or the
  `task` tool's own answer) and the first thing that still needs the person, so Muxxy says the result and goes on.
- **How it ends.** The `ended` frame holds `reason`, `says` (one sentence that says what to do) and `usd`, what
  the conversation cost.

  | `reason` | When |
  |---|---|
  | `you` | The person ended it or left the page |
  | `time` | The gateway's time limit was reached |
  | `quiet` | The gateway ended it after a long silence |
  | `limit` | A spend limit was reached while talking; `says` is the limit's own text |
  | `off` | It never opened: no model is chosen, the person has no key for it, a limit is already reached, or the edge did not pass the socket on |
  | `failed` | The gateway or the model failed, and `says` is the failure's own text; or the planner went away, and `says` tells the person to start another |

  An error's text reaches the person as an API's answer does, with the internals taken out (`said.scrub_detail`),
  and the log line keeps it whole. When the person leaves, the planner still ends the gateway's side and waits
  for its last report of the cost.
- **A lost gateway socket** is opened again once, with the last 40 things said as the gateway's `history`, before
  the person is told. What a conversation cost is the sum over its openings.
- **What Muxxy understood** (`planner/talk_lines.py`). The planner writes one line for each tool call, and one
  for each time the person spoke (`user_speech_ended`, or a `text` frame) and the model's answer called no tool.
  A tool call the model makes before the person has spoken has no line. A line holds:

  - the conversation's own id, a UUID the planner makes as the conversation starts, and the time;
  - the tool, and for `ask`, `do` and `open` the sentence of the entry it used;
  - the goal or the task it was about: its kind, its id and the title on its own row;
  - how it ended, and the reason when it did not run;
  - whether a change was given an amount, and whether it was given words.

  | `ended` | When |
  |---|---|
  | `ran` | A change was made, a page opened, or a form was filled in |
  | `asked` | A change came back as a question |
  | `refused` | The planner or the console refused it: an entry Muxxy had not found, a change the person had not spoken for, or a page the console did not open |
  | `failed` | A tool failed, or the console said nothing in time |
  | `answered` | A tool answered, or Muxxy replied with no tool call |
  | `unclear` | The answer asked the person for more (`which` or `tell`) |
  | `missed` | `find` found nothing |

  The planner works `ended` out from what the call returned to the model and from what it noted as it checked
  the call (a `Took`), never from a sentence. A reason is a sentence for the person, from the console, an error
  or the planner. The console's is left out when it repeats the words or the amount the command had. Each line
  also holds one sentence for the person, `says`, such as "Understood: Approve the plan, 'Speed up the build'.
  Done." The planner makes it once and keeps it.

  The planner keeps each line under the person, in `planner.talk_line`, and then sends it to the console in an
  `understood` frame. The frame has the conversation's id, the tool call's id (as in the call's `ask` and `run`
  frames) and the line's fields. The model gets the call's result after that. A line is kept before it is shown
  because the end of a conversation stops what is still under way: a line the person saw is in their log. The
  table's row rule (`row_rules.BY_OWNER`) lets each person read and write only their own lines. A write runs in a
  thread. One that fails is logged under its own name, the line still shows and the conversation goes on.
  `GET /v1/me/talk/log` (`planner/talk_api.py`) serves the caller's newest 50 conversations, newest first, each with
  its lines in order: `{"conversations": [{"conversation", "lines"}]}`.

  A line holds no words. It has no sound, nothing the person or Muxxy said, and no amount or words given to a
  command. Nor does it hold the name the model called a goal or a task by.
- **No words are kept.** The planner stores no sound and none of the words, only the lines above. What was said is
  held in memory while the conversation runs, for the reopening above. One log line says who talked, for how long,
  the conversation's id at the gateway, why it ended, what it cost and each tool the model called, a command by
  its id.

The edge passes the conversation on (`edge/talk.py`). Firebase Hosting passes no WebSocket, so the console opens
`WS /v1/me/talk` on the edge's own Cloud Run address (`MH_STREAM_ORIGIN`), where no session cookie reaches.

- **The ticket.** `POST /auth/talk-ticket` gives a signed-in console that address and a ticket: for a
  conversation only, good for five minutes. It is the event stream's ticket with another scope
  (`new_ticket`), so a stream ticket opens no conversation, a talk ticket opens no stream, and neither is a
  session. The console sends it as the socket's first frame, `{"type": "ticket", "ticket": "..."}`, within ten
  seconds, so no log holds it. With no sign-in (locally) there is no ticket, and the frame holds none.
- **Who may open it.** The edge refuses the handshake with 403 unless the page that opened the socket is at one
  of the console's addresses (`MH_CONSOLE_ORIGIN`). It then checks the person the ticket names against the access
  list, as on every request. The page's content policy names the address as a WebSocket's too.
- **Passing it on.** The edge opens the planner's `WS /v1/me/talk` through `remote`, with the service key, the
  person and their role, as it forwards a request. A sysadmin who is viewing the console as another role talks
  with that role's access: the ticket holds that view. The planner never sees the ticket. Every frame then passes
  both ways until either side closes, and the edge closes the other (`passes.first`).
- **A socket it does not pass on** ends as a conversation does, with one `ended` frame
  (`talk_frames.ended`, which the planner sends too) and then the close: `off` with what to do when the ticket
  opens nothing, the person is off the access list or the planner refused the socket. When the planner goes
  away during a conversation, as it does for a few seconds in a deploy, the person reads that it was cut off
  and to start another. The planner still ends the gateway's side and records the cost as it stops.

#### The console's Talk button

The button is in the console's header beside Needs you, for every signed-in person
(`console/src/features/speech`). One press turns a conversation on and it stays on: nothing is held down.

- **One conversation.** `conversation.ts` holds it and draws nothing: its state (`off`, `opening`, `listening`,
  `speaking`, `ended`), the words so far with what Muxxy understood between them, the question Muxxy waits on, what the
  person can say next, and why it ended. `talk.ts` makes the console's one conversation on a real socket and the
  browser's sound. A test makes one on fakes (`fakeTalk.ts`). `TalkButton.tsx` and `TalkPanel.tsx` draw what it
  shows, and `TalkButton.tsx` hands it what the console can do for this person (`can`).
- **A page's form.** While a conversation is on, a page can give it its form with `useSpokenForm`
  (`useSpokenForm.ts`, in the shape of `form.ts`). The page gives its own values, its own setters and its buttons' own
  handlers, so the conversation keeps no copy and a save goes through the page's one save. A fill sets one value at a
  time and waits until the page shows it. It then opens the next step while the open one lacks nothing. The answer waits
  up to 45 seconds for a description Muxxy is writing and for the choices of a field the open step needs. A page that
  has a form says so in its feature's `pages` entry (`form: true`), and the console says it opened that page only once
  it has told the form. New goal gives its form in `goals/steps/SpokenGoal.tsx`.
- **A press** starts a conversation, and a second press ends it. The button, ⌘. or Ctrl+., and "Talk with Muxxy"
  in the command palette are one command (`speech.talk`) and press the same conversation. `GET /v1/me/talk` says
  whether the person can talk. When they cannot, the button is dimmed and its tooltip names what turns it on: the
  key to add or, for an admin, the model to choose. A press then says the same under the button, with a link to
  the page that fixes it, and opens nothing. With no model chosen, only an admin sees the button, since nobody
  else can choose one. The shortcut and the palette tell anyone else to ask an admin.
- **Opening.** The console asks the browser for the microphone, then asks the edge for a ticket
  (`POST /auth/talk-ticket`, through `api.ticket`, as the event stream asks for its own) and opens
  `WS /v1/me/talk` on the address the ticket came with. The first frame it sends is `ticket`, which is null
  locally, then `pages` and `page`. Once the planner answers `started`, the panel says "Listening" and shows what the
  person can say. A socket that closes before the planner's `started` frame is opened
  again with a new ticket, four tries in all with the console's backoff, before the person is told. A browser
  does not say why a socket did not open, so a refused handshake is tried again like a lost connection.
- **Sound** (`sound.ts`). The microphone's sound goes up the whole time, silence included, in pieces of 32 ms of
  16-bit PCM at the rate `started` names. `microphone.worklet.js` cuts the pieces where the browser makes sound,
  apart from the page. The build ships it as a file of its own (`vite.config.ts`), since the page's content
  policy takes a script only from the console's own address. Muxxy's voice plays as its pieces arrive, each
  starting where the one before it ends. On `interrupted` the console stops the voice at once and drops what
  waited to play.
- **Whose turn.** The state is `speaking` while Muxxy's voice plays and `listening` the rest of the time. The
  button's picture is a person and a robot face to face. The robot dims while the person speaks, from
  `user_speech_started` to `user_speech_ended`, and the person dims while Muxxy speaks.
- **The pages sent** (`pages.ts`) are every navigation entry, every page a feature names and every tab of a goal, a
  task, the repos and the users. Each goes with its label, what it shows, the phrases that ask for it, its address and
  whether this person may open it. `pages.test.ts` fails an address in a shape the planner does not read.
- **Opening a page.** On an `open` frame the console goes to the address as a link does, and answers with an `opened`
  frame that says whether it did. It opens only a page of its own that this person may open.
- **A question.** On an `ask` frame the panel shows the goal or the task it is about, each input it was given
  (`spoken.ts`) and what will happen. Its two buttons send "Yes" and "No" as `text` frames, and wait after one press
  until the question goes. It goes on `answered` and when the conversation ends. While it shows, the planner's Yes
  and No are not offered among what to say.
- **The panel** under the button says "Listening" or "Muxxy is speaking". It shows the words of both sides,
  newest last, in no live region, since Muxxy says its words aloud. Under "You can say" it offers up to four
  buttons from the planner's `suggest` frame, and a press on one sends its words as a `text` frame.
- **What Muxxy understood** shows among the words as it happens, in the sentence of the planner's `understood`
  frame. The person's
  Settings page lists the lines of their newest 50 conversations (`UnderstoodSection.tsx`, from
  `GET /v1/me/talk/log`), with a mark by each thing that did not happen. It reads them again at each `understood` frame
  of this page's conversation. Someone who has never talked with Muxxy has no such section.
- **The open page.** The console sends a `page` frame with the page's address, its title and the goal or task in its
  path, right after the pages and whenever the page, its tab or its title changes. The address keeps the `tab` of the
  page's query and nothing else of it.
- **Ending.** A second press gives the microphone back at once, sends `end` and waits up to eight seconds for
  the planner's `ended` frame. The panel then shows that frame's sentence and what the conversation cost, written
  as every amount is (`display.ts`). Signing out and closing the page end the conversation too. A connection lost
  while talking ends it and says so. Every failure shows under the button with what to do next.

## Routing

Routing chooses a **tier** for each task. A tier has an ordered list of **candidates** and a thinking level. A
candidate is a model and a harness profile, which sets the agent's tools and limits. Routing lets easier tasks use
cheaper models and harder tasks use stronger ones. Muxxy sets the limits, a classifier picks the tier, and the
workflow tries its candidates in order.

### Picking a tier

[ai-api-unified](#ai-api-unified) runs the classifiers. Muxxy's side is in `run_service/routing.py`.

- **Floor:** `complexity: high` starts a task at the `complex` tier or above. The stronger-model remedy sets it, and
  removes the cap below. A medium task without `max_tier` is floored at `default_tier`, so it never runs on a lower
  tier. A small task has no floor and may go lower, such as to an `easy` tier. If `default_tier` can't be read, Muxxy
  logs an error and sets no floor.
- **Ceiling:** `max_tier` sets the highest tier. Without `max_tier` or high complexity, a small or medium issue is
  capped at `default_tier`. If that tier can't be read, Muxxy logs an error and sets no cap.
- **Users' models and keys:** a goal owner's models can replace a tier's. When the owner's keys pay, candidates
  without a matching key are left out. If none remain, the task fails.
- **Next tier:** the next candidate runs only after a failure that it could avoid. [Running a
  candidate](#running-a-candidate) lists these failures. After the last candidate, `escalate` in `on_exhausted` allows
  the next tier up, within the ceiling.
- **Pinned tasks:** a pin names the task's candidates. Pinned tasks and reviews skip routing and never move up a
  tier. When the goal owner's keys pay, `prepare` leaves out pinned candidates with no matching key and fails as
  `NoModelKey` if none remain. A fix run uses the pair that wrote the pull request, unless a sent-back task's floor is
  above that pair's tier ([Restarts and send-backs](#restarts-and-send-backs)).

The `task_routed` event records the decision and its cost. Every route records one (`RunTask._route`): a first
run's, each escalation's, parallel attempts' and a sent-back task's fix runs'. Run, task and goal limits don't
include that cost.

### Task policy

The task policy holds limits for the whole deployment. `check_task_policy` in `config/kinds.py` checks every setting.
These control spending and base repair:

- **Ceilings:** `max_task_usd` is the highest limit a task can have. `max_goal_usd` is the highest budget a goal can
  have. Each is $100 by default and at most $1,000. A goal with no budget has no total cap. A sysadmin sets both on
  Configuration's Task policy tab, where `GET /v1/config` supplies each default and highest amount (`spend_ceilings`).
- **Task limits:** these are on Configuration's Advanced tab, the `advanced` kind (`config/advanced.py`): Task spend
  limit by size (`max_usd_by_size`) and Task spend limit with no size (`default_task_usd`, $10 by default). An
  issue's `Spend limit: $N` comes before the size's limit. A task with neither gets the limit with no size, held to
  `max_task_usd`, which no save refuses it for. A size limit must be above 0. A save of Advanced refuses one above
  `max_task_usd`, and a save of the task policy refuses a `max_task_usd` below one, naming it. Readers skip a stored
  one above it. The shipped limits are $10, $25 and $50, in `config/task_policy.json`, which seeds Advanced
  (`advanced.seed`) and adds a shipped size Advanced never held (`config_store.add_shipped`). The task policy keeps
  its old `max_usd_by_size` with only a type check, and no limit comes from it. At its next start the planner raises a
  stored one there that still equals the earlier shipped $3, $8 or $20, once
  (`config_store.raise_shipped_size_limits`).
- **`budget_policy`:** `block`, the default, enforces goal budgets and task limits. Under `track`, goal budgets stop
  nothing, and each task's limit is `max_task_usd`. If the policy can't be read, Muxxy uses `block` and the default
  ceilings.
- **Repair the default branch** (`merge_wait_minutes`, on Configuration's Advanced tab): a switch, which stores 60 on
  and 0 off. 0 turns off base repair. Any higher value turns it on. Merges never wait for it. With 0,
  a merge commit's check that stopped where the work is not to blame is listed on the task and in its `merge_checks`
  event, and a deploy check among them means the change is not said to be live. Nothing starts it again or asks
  anyone.
- **Run folders:** the worker deletes `runs/<task>` (`run_service/run_folders.py`) once no task may still use it and
  nothing in the folder has changed for Days Muxxy keeps a closed run's folder (`closed_run_days`, 2, closed or
  canceled), a failed run's folder (`failed_run_days`, 7) or a failed egress check's folder (`egress_check_run_days`,
  2). Each is on Configuration's Advanced tab, above 0 and at most 90, read at each pass. A stored value the check
  refuses falls back to its default and is reported. One function reads the task store and decides whether a task may still use its
  folder (`in_use`). A task that is queued, blocked, running, taken over, ready or review_unresolved keeps it. That
  covers a retry just sent back, the workflow that goes on from the work its last run kept, and a run held by its
  paused goal. An ended task keeps it until its days have passed since it last ended (`status_changed_at`), so a
  task that failed again after a retry counts from that failure. A folder no task owns stays.
- **The sweep and a retry:** a pass reads the ended tasks once, then walks the folders, so a task retried during the
  walk is still on its list. Before a folder goes, the pass reads its task again under the task's row lock
  (`claim`, `FOR SHARE NOWAIT`). Each send-back takes that lock before it moves the task to queued
  (`tasks/store.py`). The pass moves the folder aside while it holds the lock, and deletes it after. So a retry
  either comes first and keeps the folder, or waits for the move and starts from the base. A row that another change
  holds keeps its folder until the next pass. When a deploy stops a pass after a move, the next pass deletes the
  folder it moved aside. Each pass also logs an error problem when the data disk is below 15% free, naming the space left and the
  largest run folders. A run's own disk limit is unchanged (VL-14411).

## Run lifecycle

Each task runs in one [Temporal](#temporal) workflow, `RunTask`. It makes numbered **runs**: one for each candidate it
tries, and one for each review or fix. After publishing, it reviews, fixes and merges the pull request, then watches
the merge's checks. One workflow lets every step share the task's limits and continue after a restart. The main code
is in `run_service/workflows.py` and `run_service/activities.py`.

```mermaid
sequenceDiagram
    participant S as Scheduler
    participant T as Temporal
    participant W as Worker
    participant GW as HTTP Gateway
    participant SB as Sandbox
    participant CH as Code host

    S->>T: start RunTask
    T->>W: the workflow's next steps
    W->>W: route the task
    loop each candidate, until one finishes
        W->>S: ask for the run's sandbox slot
        S->>T: the slot is given, once one is free
        W->>CH: clone the repo
        W->>SB: start the sandbox
        W->>GW: get a run grant
        W->>SB: start the run
        SB->>GW: model turns
        W->>GW: revoke the grant and read its cost
        W->>SB: remove the sandbox
        W->>S: give the slot back
    end
    W->>CH: push and open the pull request
    loop until the review is clean, within limits
        W->>CH: bring in the base and wait for checks
        W->>W: review with another model, or run a fix
        W->>CH: post the review or push the fix
    end
    W->>CH: merge the reviewed commit
    W->>CH: wait for the merge commit's checks
```

### Restarts and send-backs

The task id is the workflow id, so a task never has two workflows running. It gets a new one only when it's sent back
after the old one ends (`run_service/start.py`).

- **Worker restart:** a deploy stops the worker, which gives a running `run_harness` 60 seconds and then stops it.
  The Temporal SDK reports that stop as a `WorkerShutdown` failure, which Temporal retries like any other. The stop
  spends none of the run's three tries: `run_harness` gets five more attempts for stops (`_through_stops` and
  `RESUMES` in `workflows.py`, behind the `run-stop-keeps-tries` patch). Temporal's next attempt starts from the last
  heartbeat. It reconnects to the same run after the last event it read, never starts pi twice, and reads the
  repository's guidance again only when the run had not started. Once the run has used all eight attempts, the workflow
  takes it up again, as for any failure on Muxxy's side ([Running a candidate](#running-a-candidate)). That new
  activity has no heartbeat, so it reads the run's events from the start. The `worker-restart` step of the
  end-to-end check restarts the worker three times, as three deploys do, while three tasks run. It passes when
  Temporal's fourth attempt finishes each run in its own sandbox and every attempt starts after the last event read
  before it. The workflow must never take a run up again, and no heartbeat may time out.
- **Worker restart in the review loop:** a worker shutdown under any of the loop's other steps, such as its wait for
  checks, ends neither the review nor a try of the task's. The loop waits for the new worker and goes on where the pull
  request stands, up to five times, behind the `review-loop-worker-restart` patch. Its rounds count from the task's
  runs, so none repeats.
- **Worker restart under any other activity:** a stopping worker takes no new work and gives its activities 60
  seconds to finish (`worker.GRACEFUL_STOP`, under `TimeoutStopSec=90`). The stop signal reaches the worker alone,
  so a command an activity runs finishes in the drain. A stop that still cuts an activity short spends none of its
  tries (`RunTask._activity`, behind the `worker-stop-spends-no-try` patch): it ends the activity at once, and the
  activity runs again once the worker is back, up to five times. The two waits for checks take up their wait where it
  stopped, so they keep Temporal's retries, with five more of them for stops, as a run does. The base's checks
  (`run_base_checks`), which run beside a task's first run with one try, run again the same way behind the
  `base-checks-stop-keeps-tries` patch. Only the checks with no result yet run again. Every activity the workflow
  runs takes one of these two paths through `_through_stops`. Rebuilding the images restarts neither
  the egress proxy nor the worker: their units want the units before them. The worker starts only once the proxy
  runs, and a deploy replaces the proxy whenever it runs another image or allowlist than expected.
- **Gateway restart:** the gateway waits for running calls, and the harness retries a call the restart refused. The run
  continues on the same grant, with no failed turn and no new run.
- **Control-plane service restart:** the event service, task service, planner and scheduler keep their state in Postgres
  and Temporal, so a restart does not stop a running task. Work that runs by the clock keeps when it last started in
  `planner.pass_due` (`passes.due`), so a restart runs none of it before its time. Of two planners side by side in a
  deploy, only one takes it. The hourly follow-up and the daily read of security alerts work this way. They were
  timed in the planner's memory, so every deploy ran both again. The `service-restart` step of the end-to-end check
  (`samples/temporal-run-task/e2e.sh`) restarts the gateway and then each of these, in deploy order
  (`deploy/vm/services.sh`), while a task's agent runs. It passes when the task ends ready with one run, no failed
  turn and no task stuck.
- **The whole VM stops and starts between a task's runs:** the task's workflow waits in Temporal's file and its rows in
  Postgres, so it goes on where it stood. The `stack-restart` step of the end-to-end check stops Temporal, the gateway,
  the egress proxy, the worker and every control-plane service while a task waits for a person's review verdict. It
  starts them again, gives the verdict, and passes when the task ends ready with one run besides its review. Postgres
  keeps running through that step.
- **Lost worker:** after 10 seconds without a heartbeat, Temporal tries `run_harness` again, up to three times in all.
  If the last try times out, the workflow takes the same run up again.
- **Sent back:** run and review numbers continue, but fix counts restart. If its pull request has merged, the task
  closes. An open one goes back to review or merge. Otherwise, or if its author candidate no longer exists, a new run
  starts. A start-over closes an open pull request, deletes its branch and starts a new run. An open pull request
  whose last review passed at its head keeps that verdict, and only its checks run again: its status is
  `back_to_checks`. `back_to_review` is for a resume that reviews. The Task Manager's Review and FixAgain send-backs
  say which happens, from `Facts.review_stands`, which uses the same rule.
- **Sent back with a higher floor:** a task with an open pull request whose floor is now above the tier its work was
  routed at has its fix runs made by a pair routed at the floor. This happens after `fix_again`, or after a person's
  Retry with a stronger model. `resume_state` reads `author_tier` and the router's tiers in order
  (`routing.tier_names`). `RunTask._fix_author` asks the router the run loop asks, and records the route. The loop's
  fix runs take its first candidate and its thinking level. When routing gives nothing above that tier (a ceiling
  below the floor, no candidate, no key), the pair that wrote it goes on, and the task never fails for it. The status
  that sends it back (`back_to_review` or `back_to_checks`) says which, in the facts `fixes` (`stronger` or `same`)
  and `fixer`, worded by `said.FIXES_BY`. A failed route logs under its own mark: `setup` with
  `fix_at: config:tiers`, `outside` or `defect`. A pinned task runs its pin. Behind
  `workflow.patched("resumed-fixes-at-floor")`.
- **Sent back after a failure that was not the work's:** the send-back reads whose the failure was before it clears
  it (`failures.goes_on`): Muxxy's own, such as `run_system_down`, or an outside system's that came back. A task
  with no pull request then gets the resume value `go_on` (`tasks/store.py` `retried_from`), from the Task
  Manager's retry, `retry_after_outside`, a person's Retry and a recovery alike. Its new workflow keeps the last
  coding run's work as a commit that is never pushed, as a paused run's is (`keep_paused_work`). That run's sandbox
  is gone, and its workspace stays in the task's run folder for `failed_run_days` (7) after the task last failed. The
  sweep never deletes that folder once a retry sends the task back ([Task policy](#task-policy)). The first run goes on from
  that commit (`from_run`) on the same pair, which goes before the route's candidates, and is told why
  (`workflows.RETRIED`). It starts from the base instead when the run left no work or its folder is gone, its pair
  no longer resolves (`CandidateError`), the task asked for a stronger model or several attempts, or it is a
  planning or smoke task. Behind `workflow.patched("retry-keeps-work")`. A failure of the work, or a run that needs
  a change not merged yet, still starts from the base.

### Running a candidate

Each run gets a new clone, sandbox and run grant. Cleanup revokes the grant and removes the sandbox, even if
`run_harness` fails. If revoking fails, the grant works until it expires. `attempt_finished` must be stored before the
goal budget reserved for the run is released. Its retries keep the same event id.

**A run's cost.** A revoked grant is gone, and the gateway then answers `0` for it. So the worker keeps each run's cost
in `run_service.run_cost` from the first answer that gives it (`_revoke_grant` in `run_service/activities.py`):

- A row is written before the grant is issued, with no cost yet.
- Each revoke first reads the live grant's spend, then revokes. It keeps both answers.
- A kept cost only rises. A later `0` never lowers it.
- A second revoke, and `cleanup_run`, read the kept cost. This covers a non-retryable failure such as `ServiceLost`,
  which revokes before cleanup runs. It also covers a lost reply, whose repeated DELETE is told `0`.
- A run with no row and no grant on the gateway never had a grant, and costs `0`.
- If the gateway refuses the grant request (400, 401, 409, 422 or 424), the worker asks it to revoke the run's grant.
  When it answers that it has none, the worker deletes the row it just wrote, so the run costs `0`. A row from an
  earlier attempt stays, and a live grant it finds keeps its cost. A 424 means the owner's profile lacks a key for the
  candidate's provider, so the run fails at once as `NoModelKey` and counts no gateway outage.
- The worker process keeps a copy of each cost it learns. When the store can't be reached, a later revoke on the
  same worker reads that copy. A run this worker issued no grant for, with no grant on the gateway, costs `0`.
- If Muxxy can't learn a run's cost, the run counts its whole spend limit against its task and goal. The workflow logs
  an error naming the run (behind the `unknown-run-cost` patch).
- A run canceled with its workflow is recorded before the task is marked canceled. `cleanup_run` reads its kept cost,
  and `attempt_finished` records it, so its task and goal count it (behind the `canceled-run-cost` patch).
- A cancel can come just as `run_harness` ends on its own. The SDK then raises the cancel in place of the activity's
  end, or hands it to the activity, which never sees it. Either way the workflow stops the run and counts it once, and
  the task ends canceled (behind the `cancel-meets-run-end` patch).
- When a task's pull request merges or closes outside Muxxy, the Task Manager cancels its run. The cancel's reason
  names the end (`supervisor/pulls.py` `cancel_reason`). The workflow stops the run and counts it as for any cancel,
  wherever it was: in a run, a wait for checks, a hold, or a paused goal's wait. The task then ends as that end
  (`pulls.end_of`): `closed` when it merged, `canceled` when it closed without merging. Any other cancel still ends
  it `canceled` (behind the `pr-ended-outside` patch, asked for only on that cancel).

The workflow asks `failures.of_run` (`supervisor/failures.py`) whose a failure is and what comes next. The Task
Manager reads the same module's table (`CAUSES`), so the two agree.

- **Take the same run up again:** after a failure on Muxxy's side: the activity timed out or lost its heartbeat, the
  worker stopped more often than the run's attempts for stops allow ([Restarts and
  send-backs](#restarts-and-send-backs)), the sandbox, the harness server or the HTTP Gateway did not answer, or the
  run ended `harness_error` or `server_shutdown`. The run keeps its sandbox and its model. The workflow waits 20
  seconds and starts `run_harness` again with the same run id, which re-attaches to the run while the harness server
  still has it. A cancel during a wait stops the run and counts its cost. After five such waits, the task
  fails as `run_system_down`, with the cause in its facts, so the Task Manager retries it as a failure outside the
  task, and the retry goes on from the run's work ([Restarts and send-backs](#restarts-and-send-backs)). No other
  candidate runs. A workflow from before the `run-failure-owner` patch tries the next candidate
  instead, and fails at once on its sixth worker shutdown.
- **Try the next candidate:** after `model_error`, the model provider's failure. Muxxy also does this when the run
  loses a service Muxxy gave it (`ServiceLost`). Its sandbox can't be kept, so the next candidate gets its own. It
  does this too when the candidate's harness profile names an image the machine lacks (`ImageMissing`). The machine
  builds its own images and never pulls one, so the same run would meet the same gap. The next candidate's profile
  may name an image the machine has. If no candidate is left, the task fails.
- **Hold for budget:** after `spend_limit`. The same candidate runs again if more budget is approved. Otherwise, the
  task fails.
- **Fail:** after `max_turns`, `max_minutes`, a clone or configuration error, or any other failure. After a turn or
  time limit, only the stronger-model remedy or an operator can run the task again.
- **Fail, waiting for a change:** the harness offers a coding task's run the `needs_work` tool (`needs_work: true` in
  its `POST /run` body). The agent calls it when the work needs a change that is not on the base branch yet, such as
  another task's that has not merged. The run ends `needs_work`, and Muxxy publishes none of its changes. The task fails
  with the cause `needs_work` and the change in its facts. The Task Manager waits for that change and asks nobody
  (behind the `needs-work-cause` patch). Once the default branch moves past the commit the run started from, the
  task runs again from the new base ([Every wait ends](#every-wait-ends)).

The wait for a pull request's checks asks `failures.of_check`, beside `of_run`, whose each check that did not pass is
and what comes next, and `failures.of_checks` what several come to together ([Review loop](#review-loop)). How a
check ended is said once, in `check_endings.py`, which the code host's adapter and `failures.py` both import.

If a review gives no verdict, the next reviewer tries. A fix has no second candidate. Smoke and planning tasks publish
nothing.

**Parallel attempts.** Before an unpinned task starts, an operator can request 2 to 4 attempts. Each uses a different
candidate from one tier, and gets an equal share of the task's limit. Before they start, the workflow reserves those shares of
what the goal has left, in one reservation under the goal's lock, counting the goal's other running tasks. If the goal
has room for fewer shares, only the first candidates start. If it has room for none, the task holds for budget, as a
single run does. The reservation ends when the first attempt is recorded. The runs never try other candidates. If
several finish, an operator chooses the one to publish. A task sent back numbers its attempts after its earlier runs,
so each run keeps its own id, record and events. The operator picks only among the new ones. Workflows from before the
`parallel-runs-number-on` patch numbered them from 1 again, and those attempts' runs took the earlier runs' ids.

### Spending across runs and retries

All runs in a workflow, including reviews and fixes, share the task's limit. Each run's cost is counted when it ends.
[Spend](#spend) says how spending can pass a limit and which costs are missed.

- **After a task is sent back:** recoveries and the Task Manager's send-backs and start-over subtract earlier
  spending. An operator's send-back or start-over, or remaking the task from its issue, starts at $0. The Task
  Manager starts a task over only while its limit has room for a run that costs what its last one did. Goal
  spending always keeps the recorded cost of earlier runs.
- **A run's limit:** a run gets the lower of what its task has left and its share of the goal's budget. The goal's
  **blocking line** is its budget plus the allowed overage, never above `max_goal_usd`. Running tasks share what's
  left before that line. A share can't pass the task's limit or what's left after other tasks' reservations. Without a
  blocking line, only the task's limit applies.
- **Grants:** here, a grant is goal budget reserved for a run, separate from the run's model key. One lock per goal
  covers each budget read and reservation (`run_service/goal_grants.py`). Until its run is recorded, a reservation
  counts while its task runs, for up to a day. Together, these reservations never exceed what the goal has left. If
  nothing is left to reserve, no more of its tasks start.
- **Budget holds:** a run needs what the last run of its kind cost, and at least $0.10. With less, or after reaching
  `spend_limit`, the task waits with `waiting_on: budget`. It stays `running` and keeps its locks. It holds no
  sandbox slot.
  Smoke tasks never hold.
- **Ending a hold:** `POST /v1/tasks/{id}/budget` can raise the limit or end the hold. A new `max_usd` includes any
  earlier spending that was subtracted. If it's too little, the task holds again. A hold for the goal's budget checks
  that budget every five minutes, or at once after a resume. After 24 hours without enough budget, the hold ends. Once
  a hold ends without enough budget, that workflow never holds again.
- **Messages to a run:** `POST /v1/tasks/{id}/messages` takes `next_turn`, `after_stop` and `stop` only while an agent
  run is in progress: a `run_prompt` with no `attempt_finished` after it for the same run (`tasks/steering.py`). A
  running task between runs, such as one waiting for checks, a review or a merge, gets a 422 that says what it waits
  for. `pause`, `resume` and `choose` do not need a run. A message that lands as a run ends is still dropped, with a
  log line in the workflow.

### Publishing

The worker first asks whether the goal's owner may still hold the repo, when it is Muxxy's own
([Whose access a goal uses](#accounts-github-access-and-keys)). It then commits outside the sandbox, pushes `mh/<task>` (`mh/<KEY>-<task>` for a Jira issue, whose commits end with `Issue: <KEY>`) and opens a pull request (`run_service/pr_summary.py`). Its title starts with the task's ticket: `[<KEY>]` for a Jira issue, `[#<number>]` for a GitHub issue, else `[no ticket]` (`run_provenance.titled`).
Retries reuse the branch and pull request. Fixes push to the same branch.

If a run changes nothing and the task uses reviews, another model checks the base for the work. If it's there, the
task closes as `already_done`. Otherwise, it fails.

### Changes that need approval

GitHub runs changed workflow files on push, with the repository's secrets. **Files with authority** can affect deploys
or use those secrets after a merge. Renaming one counts as changing it (`OPERATOR_MERGE_PATHS`).

| Change | Approved before | Chill, Standard or no goal | Assertive or YOLO |
|---|---|---|---|
| `.github/workflows/` | Push | A signed-in person approves the exact change. | Another model's security review must pass. |
| A held path (`HELD_PATHS`) | Merge | Only an operator's Merge can merge it. | A security review must pass, unless an operator uses Merge. |
| A document's fix that changes another file ([Improving a document](#improving-a-document)) | Merge | Only its owner's Merge can merge it. | Only its owner's Merge can merge it. |
| A Muxxy dev's change to Muxxy's own repo ([Muxxy devs](#muxxy-devs)) | Merge, and the push of a workflow file | Someone who may approve it, or nobody once its authors are trusted. | The same. A security review stands in only while a sysadmin's YOLO on the change does. |

**Held paths.** `HELD_PATHS` in `run_service/activities.py` names each path and the control it holds: `.github/`,
`deploy/`, `versioning.py`, the files that define the gate (`activities.py`, `code_hosts/`, `security_review.py` and
its prompt, `workflow_changes.py`), the sandbox, `images/`, the egress proxy and its allow list, and `config/`. It
also names the code that decides merging, approval, autonomy and spending: `run_service/workflows.py`,
`tasks/service.py`, `owners.py`, `auth.py`, `supervisor/rules.py`, `supervisor/remedies/raise_limit.py` and
`planner/store.py`. It names what decides a Muxxy dev's change too: `change_gate.py`, `change_facts.py`,
`tasks/approvals.py`, `tasks/approval_api.py`, `tasks/pushes.py`, `planner/trust.py`, `planner/trust_api.py`,
`planner/change_authors.py`, `planner/muxxy_devs.py`, `planner/users.py`, `access_levels.py`, `acting.py`,
`run_service/repo_holder.py`, `config/kinds.py` and `config/trust.py`. It names what decides whose access merges that
change, whom the merge credits and which person a GitHub account is: `run_service/merge_as.py`,
`run_service/merge_credit.py`, `planner/former_devs.py` and `logins.py`. A change to the gate's own files is held, so
it cannot loosen the gate on its own merge. A pull request whose file list reaches GitHub's 3,000-file limit is held
too, since a held file could be past the end of the list.

An operator's Merge doesn't replace the approval before a push. A Task Manager request never counts as an operator's.
On Muxxy's own repo, a Merge lifts the hold on a held path only when a sysadmin pressed it.
The push and merge check the approval themselves. For a security review, they also check the current autonomy level.

**Workflow files.** A digest covers the path, mode and contents of every workflow file changed since the branch left
the base. A new digest needs a new approval. Changes over 100,000 characters are refused. `code_hosts.workflow_change`
shows every file as text. `tasks/workflow_changes.py` makes hidden characters visible. Local repos run no workflows,
so they need no approval before a push.

The change also covers what the changed workflows run: local scripts a step names, and the files of each local
action loaded with `uses: ./`. Each is shown with its diff from the base, to the approver and in the security
review's prompt. The digest includes those files' modes and contents, so a later change to one holds the push until
it is approved again. Only one level is read: a script that calls another script does not add that one.

- The person must be able to see the task, and on Muxxy's own repo they must be a sysadmin. Their approval names the
  digest they saw. An API key or service can't
  approve. After a day without approval, the task fails with nothing pushed. Runs outside the Task API can't wait, so
  their push is refused.
- A user's GitHub connection needs the `workflow` and `repo` scopes. Without an operator, the GitHub App needs
  Workflows: read and write. It requests that access only for this push. If access is missing or can't be checked,
  nothing is pushed.
- An issue held for that access asks for it once (`grant_github`). For a goal that uses its owner's connection, the
  need goes to the owner. For a goal that works as the App, it goes to each sysadmin with the App's permissions page,
  whoever owns the goal (`needs.for_sysadmins`). The goal's owner gets no need and no link. When nothing else in the
  goal moves or asks them for anything, the line at the top says it waits for a sysadmin (standing `waits_sysadmin`).
  Muxxy asks the same way for what a stopped task needs from a sysadmin ([Who acts on a task](#who-acts-on-a-task)).

**Security reviews.** The reviewer can't be the author's model. It works from the default branch and gets no
repository guidance, so a changed `AGENTS.md` can't instruct it. Its run uses the task's limit and goal's budget. `run_service/security_review.py` has
the details.

- The prompt is `security-v2`. It lists `HELD_PATHS` with what each holds. It refuses a weakened control, a raised
  spending ceiling, and a change to who reviews, what an autonomy level allows or whose approval a change needs.
  Any other limit or default in product code that the task asks to change is ordinary work.
- Only a clean verdict with no findings passes. It applies to one task and one digest, and the first verdict a
  prompt gives stands. A verdict belongs to its prompt (`tasks.security_review.template`), so the review reads a change
  an earlier prompt judged once more.
- A workflow review must show the whole change. A pull request review covers every changed file, because deploy files
  can run any of them. Files with authority must be shown whole. If one uses a changed file that isn't shown, the
  review can't pass.
- A pull request's digest covers every changed file's name and contents. With 3,000 files or more, it can't pass. The
  verdict still applies if bringing in the base changes none of these files. The merge checks the digest at the exact
  commit, and GitHub merges only that commit.
- A refused change gets one fix run (`security_review.FIX_RUNS`). The task keeps the count
  (`tasks.task.security_fixes`) and the change that took it, so a retried activity or a merge asked for again at
  the same commit still gets it. Only a person's retry, start over or merge resets it. Rejected commits are
  never pushed. If the fix run doesn't finish, the task fails before the push.
- A change refused again is a person's, at every level. Before a push, the task waits for a person's approval of
  that exact change. Before a merge, the task is ready with the kind `security_refused`, and the Task Manager asks
  for a person's Merge. No rule retries it, starts it over or sets it aside, and Unstick leaves it.
- A review without a verdict never counts as a pass. Before a push, the task fails. Before a merge, it ends
  `review_unresolved` for the Task Manager. If the push still refuses a change that passed, a person decides.

### Review loop

A **head** is the newest commit on a pull request's branch. Each round brings in the base and waits for the head's
checks before a review. Conflicts, failed checks and blocking findings go to a fix. The candidate that wrote the pull
request makes the fix, in a new clone, unless a sent-back task's floor is above its tier ([Restarts and
send-backs](#restarts-and-send-backs)).

- **Checks:** once every check on the head has completed, `wait_checks` asks `failures.of_check` about each one that
  did not pass (the table below). Only a failure that is the work's gets a fix run. If no checks appear within five
  minutes, the review can start. While GitHub has workflows it hasn't started, the task's page says it waits for
  GitHub to start the checks, and shows no total.
- **Running a check again:** `run_service/checks_again.py` asks GitHub to run a workflow run's failed jobs again,
  which runs its stopped jobs too, records it in the ledger and on the task's timeline (`remedy_applied`), and reads
  in one database session what the task ran again before. A failed check is
  re-run once for a task, until a person retries it, as `rerun_checks`: the ledger keeps its name
  (`supervisor.remedy.finding`), and a check that failed again goes straight to a fix on later commits. Muxxy starts
  a stopped check again once at each commit, as `start_checks`, with the commit in its finding. A person's retry
  gives it a fresh start. Neither uses up the other. `remedies.rerun_checks` turns both on and off. While GitHub
  Actions is down Muxxy runs nothing again. After a start or a re-run the wait goes on for the new result. A fix
  round asked only for failed checks that changes nothing asks the next wait to run those checks once more at the
  same head (`ChecksRequest.again`), even when their re-run for the task is used. That re-run's row says why
  (`checks_again.UNCHANGED`), and its finding names the head and `once_more`, so a later wait at that head runs
  them no more. One `said.py` kind words each run of checks again, through `said.remedy_words`:
  `checks_started`, `checks_rerun` or `checks_once_more`, and `base_checks_rerun` or `base_checks_started` for the
  default branch. Its because, did and next come from the kind, and the commit stays in the ledger's finding. Its
  `remedy_applied` event is v2, which names the checks it ran again (`checks`). The Task Manager's own remedies
  record v1.
- **Restarting the checks:** GitHub re-runs a workflow run with the workflow files it started with. So before it
  runs anything again, the wait asks a question: does the base have a workflow change the branch lacks
  (`checks_again.workflows_behind`)? It reads the base's newest commit that changed `.github/workflows`, and its
  newest that changed `.github/actions` (`CodeHost.workflow_commits`). It checks each against the commit the head
  stands on. When the answer is yes, the wait closes and reopens the pull request in place of the re-run
  (`checks_again.restart`). Its checks then start from the base's files. A reopen may run again only the workflows a
  pull request event starts (`checks_again.reopen_starts`), so the restart is for those checks. The wait re-runs the
  other checks, such as a push run's, in the same step. Its ledger row is a `restart_checks` row with the head and
  the checks it is for (`asked`) in its finding, and the wait never restarts twice at one head. The row counts no
  check. It also names the base's workflow commits the restart ran with (`checks_again.workflow_key`). The one
  exception is a check stopped at a time limit that is too low, after its start at that head: when the base has
  workflow commits the head's restarts did not run with, such as a raised limit, the wait restarts it once more for
  them (`activities._restart`, `for_limit`). The Task Manager and the Restart checks button count the same rows. The
  task's timeline says why. `remedies.restart_checks` turns it off. When the question cannot be answered, the wait
  logs a warning and re-runs the failed jobs. The restart's words come from the `checks_restarted` kind, which names
  the failed and stopped checks and the base.
- **What a reopen started:** after a restart, the wait judges no old result until it knows what the reopen started.
  Each read asks for the commit's workflow runs (`checks_again.reopen_started`). A check has started again once
  GitHub shows a newer run of its workflow at the head: the same workflow, event and branch (`WorkflowRun.key`). Once
  each check has one, or after `REOPEN_SHOWS_SECONDS` (180), the wait writes a second restart row
  (`checks_again.reopened`). It counts the restart as the re-run of each failed check with a new run, and as the
  start of each stopped one. The row records a check with no new run as `unstarted`, as for a workflow whose
  `pull_request` trigger lists types without `reopened`. The wait judges its old result as before the restart, and
  re-runs it as before. A read that fails counts as no new run, after a warning. The second row adds nothing to
  the timeline. Its words come from `checks_reopen_started`, or `checks_reopen_unstarted` when a check got no new
  run. Once GitHub makes the new runs, the adapter leaves the old ones out (Which checks stand).
- **A pull request left closed:** a close that fails leaves the pull request open. `CodeHost.restart_checks` raises
  the plain `CodeHostError`, and the wait re-runs the failed jobs. A reopen that fails after its retries leaves the
  pull request closed, and raises `PullRequestLeftClosed`. The wait then ends with the state `stopped` and the cause
  `pull_left_closed`, and names no check. A person reopens it ([Who acts on a task](#who-acts-on-a-task)).
- **Whose a check is:** the wait gives `of_check` how the check ended and why it stopped, and whether the base fails it
  too (`base_failures`), GitHub Actions is down (`outside.health`) or a newer commit holds it. A newer commit holds it
  when GitHub says a newer run replaced it, or when the pull request's head has moved (`ChecksRequest.pr_url`). When
  GitHub says replaced and the head has not moved, the wait looks for the newer run for three minutes, then reads
  the stop as a cancel. For a check stopped at its time limit, the wait reads how long it usually takes and the step
  that was running (`GitHub.stopped_step`). A check's usual time is its newest passing run's: on the default branch's
  newest commit, or its last passing run before a merge when that commit skipped it or its run there failed or
  stopped (`CodeHost.usual_seconds`). Repo health reads the same function, so both show the same number. The first
  row that applies decides:

  | The check | Whose | Next step | Cause when the loop ends |
  |---|---|---|---|
  | Failed, and the base fails it too | the base's | base repair has it | none |
  | Failed while GitHub Actions is down, its one re-run for the task left, or to run once more after a fix that changed nothing | GitHub Actions' | the task waits for Actions, and the check runs again once Actions is back | `checks_stopped_outside` |
  | Failed, its one re-run for the task left, or to run once more after a fix that changed nothing | not known | re-run it once | none |
  | Failed, its re-run used or refused | the work's | a fix run, with the log | none |
  | Stopped, and a newer commit holds it | nobody's | nothing starts | none |
  | Stopped while GitHub Actions is down | GitHub Actions' | the task waits for Actions | `checks_stopped_outside` |
  | Stopped, not yet started again at this commit | not known | start it again | none |
  | Stopped again at a time limit under twice its usual time | the repo's | the task waits for the repo's limit | `check_limit_low` |
  | Stopped again at twice its usual time or more | the work's | a fix run, told the limit, the usual time and the step | none |
  | Stopped again at its time limit, with no usual time or no limit | not known | Muxxy asks a person | `check_limit_unknown` |
  | Stopped again for another reason | the code host's | Muxxy asks a person, with its reason | `check_stopped` |

  A check that cannot be started, one GitHub refuses or one that is no GitHub Actions job, goes to its row for a check
  stopped again. `ChecksResult.state` is `failed` when any failure is the work's: the fix run goes first, and its push
  starts every check again. Otherwise it is `stopped` (outage first, then a low limit, then an ask), with the cause
  and each stopped check, or `replaced`, with the new head (`failures.of_checks`). The `pull_request_checks` event's version 2 holds those
  states and the stopped checks.
- **A stopped check's end:** for `stopped` the loop runs no fix and no review. The task ends `review_unresolved` with
  the cause as its `reason_kind`. Its `reason_facts` hold the check's data: names, how it stopped and GitHub's words,
  the limit and usual time in seconds, the step and whether Muxxy started it again. `said.py` words them wherever
  they show. For `replaced` nothing starts, Muxxy asks nobody,
  and the loop goes on at the new head, which gets its own review. Both act only on answers the wait gives now, so
  they need no patch.
- **Required checks:** the base branch's required checks come from its protection and rulesets
  (`GitHub.required_checks`). A required check with no run on the head isn't a pass: `checks_state` says
  `missing`. `wait_checks` waits up to 15 minutes for one to start.
- **One read of a commit's checks:** `failures.unpassed` says which completed checks on a commit did not pass and
  count. A stop GitHub says a newer run replaced isn't counted when the same check has a newer run on that commit:
  that run says how the check stands. With none there, it counts as canceled, in GitHub's words, since the check
  hasn't run to its end on that commit. `checks_state` (`pending`, `failed`, `stopped`, `missing`, `passed` or
  `none`) takes its lists from it: `failed` names only checks that ended failed, and `stopped` names the rest. A
  failure comes first, then a stop, then a missing required check. The wait before a review, the wait after a
  merge, base repair, `base_failures`, the Task Manager, a merge GitHub refused and the goal sweep all read it.
- **Fix prompts:** a fix run's prompt (`fix-v5`) lists the pull request's earlier rounds since it opened, in order
  (`run_service/earlier_rounds.py`). A round is a review that asked for changes, with its findings, a set of failed
  checks, by name (`earlier-rounds-checks`), a security review's findings (`earlier-rounds-security`) or a conflict
  with the base (`earlier-rounds-conflict`). Each round comes with what its fix run said, marked when the run changed
  nothing (`earlier-rounds-changed-nothing`). A fix round's summary that names what the round had to fix
  (`pull_request_summary` v3) is a round built from its own fields. It takes the place of the round event it
  answered when that is the one still asking. Otherwise it is a round of its own. So the next fix run's prompt lists
  both of two fix rounds for checks that failed the same way at one commit, though those checks stored one
  `pull_request_checks` event. A v1 or v2 summary answers the round still asking, as the first fix summary after it,
  before the next round and before the task goes back to the queue. Every fix run reads them, the first fix run
  after a send-back included, keeping the newest within 8,000 characters. It keeps the earlier rounds' changes. A fix
  run that changes nothing for a request says why in its summary. For a failed check, it names the check and what
  outside the change makes it fail. A start over's first run (`repo-task-v7`) is told what ended the last try: the
  last review's findings, and the files a security review refused, which it leaves unchanged unless the task needs
  them. Both blocks are data between random markers.
- **Check logs:** for a failed check that a GitHub Actions job ran, a fix run's prompt holds that job's log up to
  its last error line, cut to 4,000 characters, for at most five checks (`GitHub.failed_job_log`,
  `activities._failed_checks`). The log is data between markers. A check with no log keeps its summary. One with
  neither is told that it failed and the code host kept no output for it (`fix-check-nothing-kept`). A check stopped
  at its time limit is told the limit, its usual time and the step that was running, and that the fix is in the
  change, never a higher limit (`fix-check-limit`).
- **Checks the base fails too:** a failed check that also failed on the base is the base's, not the pull request's
  (`run_service/base_failures.py`). "The base" is its newest commit and the base commit the head was built on. So a
  failure the base has fixed since stays the base's: bringing the base in clears it. `wait_checks` leaves such a
  check out of the failures and lists it in `ChecksResult.inherited`. A pull request whose every failure is the
  base's has passed. No fix run starts, and it goes on to its review. Its status says its checks passed, apart from
  checks already failing on the default branch. The reviewer is told those checks don't hold it. A base that can't
  be read leaves every failure the pull request's.
- **Base failures in a fix:** a fix run for the pull request's own failures may meet a check the base started
  failing after the wait. Its prompt quotes the base's log of that check and tells the run to leave it to the task
  that repairs the base (`fix-check-on-base`, `activities._failing_on_base`). When each fix run fixed the base's
  failure itself, every open pull request changed the same lines, and they conflicted. The task that repairs the
  base (`planner/base_fix.py`) gets no such note. A base that can't be read in 15 seconds leaves the prompt as it
  was.
- **Tests in a run:** each check has one runner. A repo's own checks are the checks on the newest commit of its
  default branch (`CodeHost.check_names`, the names Repo health shows). A prompt says only that, since some of them,
  such as a deploy job, may run only on that branch. The repo's checks run again on every push to the pull request,
  and the whole suite is theirs to run. A run leaves the suite to them, even when an acceptance check names it. A coding run tests the files it changed and each acceptance check narrower than the suite. Its summary names
  each acceptance check it left to those checks (`repo-task-v7`). A fix round runs the check or test it is fixing and
  the tests of the files it changed, and leaves the rest to them (`fix-v5`). A repo with none has no other runner, so
  a run there runs each acceptance check itself. With no acceptance checks, a run in a repo with checks of its own
  tests the files it changed. One sentence names a repo's own checks, in every prompt that needs them
  (`run_service/own_checks.py`). A read that fails, or takes a run more than 10 seconds, counts as none, with a
  warning. The run then spends time and misses nothing, and the task still starts. The planner is told each repo's own
  checks, from its kept read (`planner/branch_checks.py`). It narrows each acceptance check to what its task changes.
  It never writes the whole suite of a repo with checks of its own (`plan-goal-v2`).
- **Status:** the task's status says each step as it starts: waiting for checks, review N running, or fixing what
  failed or what a review found. A sent-back task's "open again" status says when a stronger model makes its fixes,
  or when the model that wrote it keeps making them.
- **Reviewers:** they're tried in order, the goal's owner's pick first ([Users](#users)). The loop leaves out any
  missing profile and the model of every run that committed to the branch since its last start, on any provider: the
  author's, and a stronger model's fix after `fix_again`.
  When that leaves no reviewer, a fix's author may review; the first author never does. They
  have no edit tools. If no code-host check passed, they run the acceptance checks. The loop's own fix author counts
  from the loop's start, since the loop reads its reviewers once. `RunTask._review_policy` is the one call of
  `review_policy`, which takes the writer and, when it differs, the fix author.
- **Findings:** one blocks only if main would be worse with the unfixed pull request than without it. Findings without
  `blocking: false` block. A new finding on unchanged code usually becomes a follow-up. `follow_ups` in
  `run_service/activities.py` has the exceptions. A round with only follow-ups is clean. Each follow-up issue filed
  after the merge records `follow_ups_filed`, and a finding raised again and added as a comment to the open follow-up
  that holds it records `follow_ups_added`. Both carry the goal, the issue's ref, the merged pull request and how many
  findings went on it.
- **Fix limits:** conflict fixes and other fixes each have `max_rounds`. If a needed fix has no rounds left, doesn't
  finish or changes nothing, the task ends `review_unresolved`. It also ends this way if no reviewer gives a verdict,
  its budget hold ends, or an activity fails after its retries. The pull request stays open. A fix that changes
  nothing records what it was asked to fix (`fix_changed_nothing`, its `asked` fact).
- **A fix for checks that changes nothing:** a fix round asked only for failed checks has usually found that they
  fail for a reason outside the change. So the loop runs those checks once more at the same head (Running a check
  again), behind the `fix-changed-nothing-checks-again` patch, and their result decides. Passed: the review runs.
  Stopped: the stop goes to its owner, as any stop does. Failed again: the task ends `review_unresolved` with the
  cause `checks_still_fail`, whose facts name the round and the checks. The merge commit's own fix is not part of
  this. Each fix round's summary, the fix run's answer, goes into the pull request's description under its own
  heading and is recorded as `pull_request_summary`. Its second version says whether the round changed anything
  (`changed`). The Repos page's activity counts only a round that did. Its third version adds what the round had to
  fix (`asked`: checks, findings, security or conflict), the failed checks by name for a round of checks (`checks`),
  and the review round for a round of findings (`review_round`). Publish records each summary at the oldest version
  that holds its fields (`run_service/events.summary_version`).
- **Ready to merge:** the task ends `ready` if it has no goal, `auto_merge` is off or GitHub refuses the merge. If no
  reviewer is available, it ends `ready` and unreviewed. Only an operator can merge it.
- **Merge reasons:** the reason names the pull request by its number and says what happens next. It never holds a
  commit, a model, GitHub's refusal or its API path, which go to the log. A refusal for required checks that haven't
  started reads "Ready to merge pull request #N once GitHub runs its required checks." A refusal for checks that
  fail on the base too reads "Ready to merge pull request #N once the default branch's checks pass." That task ends
  with the reason kind `base_failing` (A failing base, below). A refusal while a check on the head stopped names the
  check and says Muxxy runs it again, with the reason kind `merge_refused_check_stopped`. A stop beside failures the
  base has too still reads as a stop (`base_failures.state_of`).

At Chill and Standard, an operator can dismiss findings during `hold_minutes` (0 by default). Assertive and YOLO skip
this hold. At any level, an operator can take over one round, and only they can release it. Their verdict replaces the
agent's. Only findings that remain go to a fix. If none remain, the round is clean.

### How a finding reads

Every finding of a review, whether of a document, a plan or a pull request, opens in three plain lines: what the work is
for, the problem, and the fix or the choice. The reviewer's evidence stays whole under More detail.

- **Who writes the lines:** the reviewer, as `purpose`, `problem` and `fix` in `submit_review`. The locked skill
  `plain-finding` says how, and `review-core` builds on it, so every review skill holds its text. `body` holds the
  evidence. A question about a document may also carry `options`, two to four answers, `recommended`, the one that
  keeps the most of what the document promises, and `recommended_why`, the reason in one plain sentence. The review run
  stores and serves all three.
- **The check:** `broken` (`outbound/findings.py`) checks the lines with no model. All three must be there. No sentence
  passes 25 words. No line holds a code span, a code name, a path, a line number or a finding's id.
  The reason for a recommended answer follows the same rules. `options` leaves out one that breaks a rule, and its answer
  stays recommended.
- **One rewrite:** `worded` keeps lines that pass. When a line is missing or breaks a rule, one model call writes
  all three from the evidence, with the skill chain `plain-finding` then `speak-simply`. The review's payer pays for it,
  under the writing pass's model, switch and daily cap. Lines that fail again stay, marked as not passed (`plain_ok`), and
  one warning names the rules they break.
- **Answers for a question that has none:** when a question waits for the document's author and its reviewer offered
  no answers, the same call writes two to four, each with what it changes. One call writes the lines and the answers,
  and lines that passed stay the reviewer's. The answers follow the same rules. When one breaks a rule, `worded` keeps
  none of them and logs a warning that names the rule, and the author types an answer. The writer never read the
  document's repo, so it recommends no answer, and Muxxy never picks one of these by itself
  (`document_questions.itself`). A question that has an answer gets no others.
- **The evidence** goes out as the reviewer wrote it (`outbound.AS_WRITTEN`), so no rewrite can lose a sentence. On
  GitHub its mentions and closing references do nothing, and it is cut to fit. Posts and Muxxy's own pages
  (`outbound.as_written`) redact its credentials when `credential_redaction` is on. The pages show an older finding's own
  words too, never the checked text stored beside them.
- **On GitHub:** each finding shows its lines, then a closed More detail section with the evidence (`drawn`). The section
  starts open when the lines did not pass. A finding with no lines posts as its evidence. A fix run gets the evidence, not
  the lines.
- **In the console:** one card (`console/src/components/FindingCard.tsx`) draws a finding on the goal's page, the plan's
  page, a task's Reviews tab, the operator's own review and the page that asks for a change's approval. A link after the
  problem opens that part of the document or the code. More detail starts open when the lines are missing or did not pass.
- **On the Reviews tab:** the lines are the ones the pull request shows (`tasks/reviews.py`). When the writer replaced a
  reviewer's lines, the event `finding_worded` holds the new ones, by review round and finding.
- **In one line:** a place with no room for a card shows the problem line when the lines passed, else the evidence
  (`brief`).

### Merging

A merge needs `auto_merge` at that moment, or a direct request from an operator or the Task Manager. The change must
also have any approval that [Changes that need approval](#changes-that-need-approval) requires. On Muxxy's own repo the
goal's owner must still be a Muxxy dev or a sysadmin, whoever asks for the merge (`run_service/repo_holder.py`), and
the merge then asks the gate of [Muxxy devs](#muxxy-devs).

- **Which commit:** a merge after a clean review uses exactly the reviewed commit. A direct request uses the pull
  request's newest commit when the workflow resumes. An operator can therefore merge an unreviewed pull request. The
  Task Manager can't request a merge for one marked unreviewed. GitHub refuses the merge if the head has changed. A
  direct request still applies after any checks, reviews or fixes it needs.
- **Base changes:** one Postgres lock per repo covers the branch check and merge. If the branch is behind, Muxxy
  brings in the base. The new head needs checks. It also needs a review, unless the pull request's diff is unchanged
  (`same_diff`). The earlier clean review or direct request then applies to the new head. A failed check, or a diff
  that can't be read whole, needs a new review.
- **Conflicts:** a fix resolves the conflict. The new head needs checks and a review. For a direct request, the fix
  comes first.
- **Retries:** if the head is still the last one with a clean review, only its checks run again. If the review record
  can't be read, the pull request is reviewed again.
- **A failing base:** no merge waits for the base's own checks: `merge_wait_minutes` only turns base repair on. A
  pull request whose only failed checks fail on the base too merges at once when GitHub lets it, as it does when
  those checks aren't required. The wait after the merge then counts them inherited. When one is required, GitHub
  refuses the merge and the task ends `ready`. The Task Manager reads the head's failures the same way
  (`supervisor/loop.py`, `_how_mergeable`). While the base's newest commit still fails them, the merge waits
  (`merge_waits_for_base`). Like every wait no outside system ends, it asks a person after a day
  (`merge_wait_stale`). Once the base passes them, the Task Manager asks for the merge (`merge_due`). The merge brings the base in, the new head's
  checks run, and it merges once they pass.
- **A check that stopped after the review:** a ready task whose head has a check that stopped (`checks_stopped`)
  goes back through its review loop at every level of autonomy, whoever merges it (`rules._stopped_check`, kind
  `merge_check_stopped`). The loop's wait starts the check again, and the review that passed stands at the same
  commit, so no review model runs. A goal at Ask is asked first. Each send-back is one of the task's drives. Once
  they are used, a person is asked, with Retry first: Retry sends a ready task back through its review loop too. A
  task whose goal isn't running asks a person at once (`ready_check_stopped`). While GitHub Actions is down, the
  task waits for Actions. A failed check keeps its own decisions: a send-back for a fix, Merge first once the drives
  are used, and Merge for a task a person merges.

### Failures on the base

Failures already on the base shouldn't count against a pull request. Muxxy finds and fixes them separately:

- **Sandbox checks:** a repo's `default_checks` run once on each base commit, beside the first run. Reviews wait for
  them. Known failures don't block a pull request, but new ones do. If a goal owner's checks differ from the repo's,
  Muxxy keeps their results separately (`run_service/base_checks.py`).
- **What a run is told:** before a task's first run, `known_base_checks` reads what is kept for the base's newest
  commit, in the `base_check` table keyed by repo, commit and command, with the last 2,000 characters of output.
  `run_base_checks` runs the missing ones in a sandbox of their own, and records each as a `base_check_ran` event.
  One task claims a check, and another task on that commit reads its result. A check that runs longer than
  `MH_BASE_CHECK_SECONDS` (1200) counts as failing. The run's prompt lists each failing check with the end of its
  output and tells the run to leave it alone (`said_to_run`). The review's prompt says a failure the base has too does
  not hold the pull request (`said_to_review`). The workflow takes this path behind `workflow.patched("base-checks")`.
- **A change's code-host checks:** one function says which of a change's failed checks the change caused
  (`run_service/base_failures.py`). Every reader of a change's checks uses it: the wait before a review
  (`wait_checks`), the wait after a merge (`_not_this_merges`), a merge GitHub refused (`_refused_checks`), the Task
  Manager's read of a parked pull request, and the goal sweep's record of one (`planner/sweep.py`). The last three
  read `state_of`, which also says `stopped` when every failure is the base's and a check stopped beside them. Each records
  the base's failures beside the change's, as `inherited` on `pull_request_checks` and `merge_checks`. The
  console's Checks tab reads each check's `ended` and the server's `said` for a stop (`said.stopped_line`). Its
  route (`GET /v1/pulls/{task_id}/checks`) sums the checks with `code_hosts.checks_state` and judges the base's
  failures with `base_failures.state_with`. Its `state` is `stopped` when no check failed and one stopped. It lists
  `stopped` apart from `failed`, and says `failed` at once for a failure of the change, while other checks still
  run. It takes an optional `sha`: a commit the task's own `pull_request_checks` events name, or its merge
  commit. Any other is refused (`inbound.Refused`), and none reads the newest commit. When a person opens a checks step
  on the Timeline, it reads the step's commit this way and draws its workflows in the step (Checks on the path). The
  Checks tab is the table of one commit's checks. A checks step opens it on the step's own commit (`?tab=checks&sha=`),
  and the tab says when that commit is not the answer's `newest`. The route keeps `conclusion` only for console pages
  loaded before the change. `tests/test_check_endings.py` fails a file in `console/src` that reads a conclusion.
- **A check that stopped:** only a failed check counts against a change, in `base_failures` and in the base's health
  before a merge. A stop is no failure of the base's code. Base repair asks `of_check` about it, as the wait before a
  review does (the table in Review loop). A stop GitHub says a newer run replaced is left to that run when it is on
  the same commit, and counts as canceled when it isn't, so base repair starts it again once (`failures.unpassed`).
  A merge commit's check that a newer commit of the base holds is nobody's: a deploy that a later merge replaced
  starts nothing and asks nobody (`failures.newer_holds`).
- **The code host's word:** before the sandbox runs a base commit's standing checks, Muxxy reads that commit's
  code-host checks. When at least one ran, none is still running and none failed, it keeps the standing checks as
  passing and the sandbox runs nothing (`base_checks.host_passed`). Muxxy takes the host's word only for a passing
  base. A failing one still runs in the sandbox, whose output the fix needs.
- **Code-host checks:** when repair is on, base repair asks `of_check` about each check on the base's newest commit
  that did not pass. A failed one reruns up to `remedies.rerun_checks`. A stopped one starts again once. The base has
  no task ledger, so a workflow run's attempt on GitHub counts its reruns and starts (`checks_again.attempts`). Both
  go through the loop a pull request's checks use (`checks_again.run_again`), and only on the base's newest commit,
  read again right before each run, because an older deploy could replace newer code. One row per commit prevents
  duplicate reruns (`run_service/base_repair.py`). Each check that still did not pass keeps on that row what `of_check`
  said: whose it is and the next step, and for a stop why it stopped, GitHub's words, its limit, its usual time, the
  step that was running and how often it started. A row kept before these were kept reads as a failure of the code.
- **Dependabot:** its update jobs never count as checks, on any commit. Muxxy knows them by the event and workflow
  path in GitHub's record of the run. If it can't read that record, the check counts (`GitHub._dependabots`). A
  fix must quote the output that shows the cause. A guess blocks its merge (`base_fix.body`).
- **After a fix:** once no code-host check fails, a comment on its issue says whether the checks it was for passed. A
  check that didn't run leaves the fix unconfirmed (`base_fix.confirmed`).
- **Passes again before a task starts:** when a repo's checks pass again and its fix issue is still open with no task,
  Muxxy takes the issue out of the goal (`membership.leave`), closes it as won't do with one comment, and forgets the
  base. A fix task that has started ends by itself, as before (`base_fix._with_host`).
- **Fixes:** only a failure of the code gets a fix: a check that failed again, or one that stopped again at a time
  limit of twice its usual time or more. That one's issue names the limit, the usual time and the step, and says not
  to raise the limit (`base_fix.body`). The fix leaves out a check that stopped where the code is not to blame. Chill
  asks before starting one. Other levels start it at the next sweep. Each repo has at most one open fix, apart from
  set-aside ones. Each commit gets one, unless different code-host checks fail or the second try below applies
  (`planner/base_fix.py`).
- **A stop that is not the code's:** when every check that did not pass stopped where the code is not to blame (a
  lost runner, a cancel, a time limit under twice the usual time, a limit Muxxy cannot judge), no fix starts at any
  level. A time limit under twice the usual time is the repo's limit, listed apart (A check's time limit that is too
  low): the base's own need leaves it out, and a base with nothing else is not asked about. For the rest the goal's
  operator is asked, with running the checks again first. The sentence says which check stopped,
  how often and why, in GitHub's words when it gave some (`actions.base_said`). It offers a fix task only beside a
  failure of the code, and so does an operator's rerun that GitHub refuses (`base_repair.rerun`). The failing
  default branch's need serves `fixable` (`actions._host_facts`). Its Fix it button shows only when it is true, and
  the palette's first command for the need follows. With `fixable` false, the need reads "Rerun the default branch's
  checks". The Repos page and its marker show such a base as stopped (`repo_health._with_host`), and the failing
  count leaves it out.
- **A check's time limit that is too low:** it is the repo's limit, so one need lists it for the repo, however many
  tasks wait on it (`planner/check_limits.py`). `check_limits.of_repos` works it out from records, with no table of
  its own: the open tasks of goals the reader may see whose loop ended `check_limit_low`, and the base's repair rows
  that still fail on one. The same check at the same limit is one line. The need goes under the goal of the task that
  waited longest, among goals whose needs are listed, else under the goal that holds the base's repair. Its sentence
  names the repo, each check, its limit and usual time, and how many tasks wait (`said.limit_too_low`, the one
  wording, which the task's card, its Task Manager's wait and the issue also use). Every level of autonomy lists it.
  Its button, Raise the time limit (`POST /v1/goals/{id}/check-limit`), files one issue in the goal's tracker
  (`planner/goal_issue.py`, as a base fix does), once for the repo, check and limit, with no goal in its filing key,
  through the issue builder ([Filing an issue](#filing-an-issue)). Its acceptance checks are commands that find the
  job that runs each check in `.github/workflows` and pass once its `timeout-minutes` is at least twice the usual
  time. Its change to the workflow file is approved
  as any other workflow change is. While the issue is open under a goal that has not ended, no need lists that limit,
  and each waiting task's wait names the issue (Who acts on a task). The `check_limit_raise_started` event says it
  started.
- **If a code-host fix fails:** Chill and Standard ask the operator. Assertive and YOLO try once more on the strongest
  tier, for a failure of the code only, then report the failure. No more fixes for it start unasked. If the tracker
  refuses the first fix for good, every level asks. If the tracker did not answer, nobody is asked and the next sweep
  tries again.
- **During a GitHub Actions outage:** failed and stopped checks on the base are held (`base_repair.held_by`). They are
  not run again, not counted as failing, and no fix task starts for them. When Actions is back they run once more,
  and that result is the first that counts. Repo health serves the hold as `held_by`. A pull request's checks are not
  run again during the outage either. A stop waits for Actions. So does a failure still due to run again (its re-run
  for the task, or once more after a fix that changed nothing), which runs again once Actions is back. A failure
  that has used its re-run goes to a fix run.

### After the merge

The task stays `running` and keeps its lock until the merge commit's checks end, deploys included. If a check fails or
stops, Muxxy uses the same check's result on the base's newest commit that contains the merge (`_merge_runs`). A
stopped one waits for that commit's run, since the base has moved past it (a newer commit holds it, in `of_check`). A
failed one stands once that commit's checks are done without it.

When base repair is on, no base fix for this merge commit starts until the task is `closed`, `failed` or `canceled`.
Failed and stopped GitHub Actions jobs run again only while the commit is the base's newest, through base repair
(`_rerunning_merge`). Then `of_check` says whose each check is (`_merge_answer`), with the answer parts the wait before
a review uses. Each remaining failure has one owner, in this order:

1. Base repair owns a check that failed on the commit before the merge (`base_failures.shared`, as before a review).
2. This task owns a check that failed on its merge commit, even if another task merged later.
3. If a check failed only on the newer commit whose result Muxxy used, the other task that merged that commit owns it.
   If no other task did, this task owns it.

If Muxxy can't work out the owner, or repair is off, this task owns the failure. Other owners' failures are
`inherited`. A check that stopped again where the work is not to blame is the base's too: it is left out of the
failures and listed in `ChecksResult.stopped` with its cause, and base repair, when it is on, asks a person about
it. A check that
stopped again at a time limit of twice its usual time or more is this task's, for a fix told the limit, the usual time
and the step. The `merge_checks` event's version 2 holds the stopped checks and their cause beside `inherited`, the
deploy check and `live`. If the deploy check is inherited or stopped, the change isn't live. If the deploy was
skipped, the task doesn't say that its change is live.

The **deploy check** is the merge commit's check that says a change is live. A repo's registry entry names it as
`deploy_check`, and a user may set their own for a repo (`overrides.py`). With none named, it is the one check whose
name contains "deploy". When two checks match, there is none (`repos.found_deploy_check`). Once it ends, the last
step of the task's path reads "Live", "The deploy failed" or, when the deploy check stopped, "The deploy stopped"
(`activities._live`, `console/src/features/tasks/path.ts`).

The **shipped version** is the release a merge shipped in. This repo's deploy publishes `v<version>` as a release in
its last step. When a merge's checks are recorded, the planner looks at each merge whose checks were recorded in the
last 24 hours and whose version isn't recorded yet (`planner/shipped.py`). GitHub sends Muxxy nothing when a release
is published, so the planner looks again every five minutes while a merge waits for its version. It reads the repo's
releases as the goal's operator, oldest first from the merge on, and takes the first whose commit is the merge commit
or holds it. When a newer merge replaced the merge's own deploy, that is the newer merge's release. It records
`shipped_version` once per merge, with the tag and the release's page. The task's path then shows "Shipped in v1.20.5"
after the merge's checks, linked to the release. A release published after the checks end is found on a later pass.
After 24 hours the planner stops looking, and a repo with no matching release shows no version. The merge message's
`Meta-Harness-Version` line is
never used: it names the version of Muxxy that did the work.

- **Closed:** the task closes if checks pass, only the base's failures and stops remain, or no checks appear within
  five minutes.
- **Fix:** if a failure that this task owns has output, a fix starts from the base on a new branch. Its pull request
  needs the same review, approvals, merge and checks. If it doesn't merge, the task ends with that result. If a fix
  changes nothing and the checks still fail, the task fails.
- **Limits:** these fixes have their own `max_rounds`, and their runs count toward the task's limit. The task fails if
  either limit runs out or a fix doesn't finish. It also fails if no failure it owns has output or names a time
  limit, or checks run past 120 minutes.

When a task ends `ready` or `review_unresolved`, it is no longer in flight and goal sweeps watch its pull request.
Its paths stay held until that pull request merges or closes (What stops a task from starting, below). Merging it
closes the task. Closing it without a merge cancels the task.

### Text, provenance and alerts

- **Posting:** text for trackers and code hosts goes through `outbound.prepare`. Adapters accept only its `Checked`
  result (`outbound/__init__.py`). If credential redaction fails, nothing is posted. If another stage fails, such as
  the writing pass, the text continues unchanged (`run_service/writing.py`).
- **One skill per text:** the writing pass cleans each text with one locked skill, chosen by who reads it
  (`run_service/writing.py`). An engineer's text (an issue, a pull request, a review, a comment) runs no-ai-slop2:
  its scanner decides with no model whether the text needs it, and the model runs the skill on the findings. An
  operator's text, on Muxxy's own pages, runs speak-simply in the operator's tone (`voice.tone`), which the skill's
  own Reader and tone section describes. A goal's description is an engineer's text though Muxxy's own page shows
  it, wherever a model writes or rewrites one (`drafting.STATEMENT_READER`): the planner and the coding agents work
  from it, so it keeps each sentence that names code and the words the person gave things. A title or a name runs
  no-ai-slop2 whoever reads it. The model gets the skill's own file.
  The pass has two rounds at most (`writing.TRIES`), and each rewrites the best text so far. A rewrite that lost no fact
  and has fewer findings becomes the best text. The second round gets it with the findings it still has. In a round,
  `ai.ask`'s check rejects a rewrite that is no use at all: it is empty, lost a fact or, for no-ai-slop2, has no fewer
  findings than the text the round began with. `ai.ask` then asks again with what was wrong, past the cache. A round that
  gives no rewrite of use is the last. No ask starts once 25 seconds have passed (`writing.SECOND_TRY_BY`), so each can finish inside the post's own limit. The pass
  posts the best text, even when a later request fails. A call that fails before the model answers is made once more, in
  place of the second round. Daily cap on the writing pass, on Configuration's Advanced tab (`writing_pass_day_usd`),
  caps a day's rewrites. Its default is `writing_pass.daily_max_usd` in `config/planner.json`.
- **Model-written text:** every text a model writes for people goes through the writing pass where Muxxy receives
  it, so each page and post shows the same words. That covers titles, which stay on one line. It also covers goal
  drafts and titles, a planning run's tasks, summary and gaps, plan fix suggestions and review summaries, split
  parts, Fix with AI's outcome, task short names, the supervisor's reading of a failure, and new AGENTS.md rules.
  Text for Muxxy's own pages goes through `outbound.plain`; a text the pass leaves nothing of shows as written. A
  commit's subject is its pull request's prepared title. The Reviews tab shows each round's summary as the pull
  request does, from the round's `writing_checked` record. A review's findings are the exception: they go out as written,
  under their plain lines ([How a finding reads](#how-a-finding-reads)). `tests/outbound/test_model_text_cleaned.py`
  fails a module that calls a model and sends nothing through the pass.
- **Fixed text:** a string the code writes for people is held to the same skills before it merges.
  `tests/outbound/test_fixed_strings.py` runs no-ai-slop2's scanner over every such string in `src/` and
  `console/src` and fails on a decided hit. The coding and fix runs run speak-simply and no-ai-slop2 on each string
  they add or reword for people, and the review blocks on one that breaks either skill (`repo-task-v7`, `fix-v5`,
  `review-v8`; the `pi-lean`, `pi-careful` and `pi-review` profiles load both skills, and `add_shipped_to_profiles`
  adds speak-simply to a deployment's profiles).
- **Credential redaction:** it's off unless `credential_redaction` is `true`, or the text's `Context` sets `redact`,
  as System health's issues do, since a log message can hold a token. If the policy can't be read, Muxxy uses
  the last value it read. If it never read one, redaction is on. Muxxy logs each credential's type, never its value.
  It doesn't redact personal data (`outbound/credentials.py`).
- **Provenance:** posts, except titles, and code-host commits record where they came from. Each names the run's
  model alone (`display.model_name`), as a pull request's description, a review and a file header do. The event
  record keeps the model with its harness profile. Run records use only
  control-plane data (`run_service/provenance.py`, `run_service/run_provenance.py`). File headers, on Configuration's
  Advanced tab (`file_headers`), turns the header line on a run's new files on or off, and File header text
  (`file_header_text`) is its words, with `$run_id` and `$candidate`. Their defaults are `config/provenance.json`'s
  `enabled` and `text`. A goal's own choice comes first, then the repo's `file_headers` in its entry of the repos
  kind, set on the Repos page's Settings tab, then the repo's entry in `config/provenance.json`
  (`run_service/provenance_headers.py`).
- **People on Muxxy's own repo:** the repo is public, and a commit's message stays in it for good. So text written to
  it names a person by their GitHub login, never their console email (`logins.py`). The code host's adapter and the
  GitHub tracker give each request's body to `logins.on_repo`, and the adapter each commit message. It reads the
  console's users and replaces each one's email, in any case, in a link too, whatever stands beside it. It leaves an
  email that a letter or a digit makes longer, since that one is another person's, and any email of no console user. A
  person with no connection is `a Muxxy user`. When Muxxy cannot read the names, it writes nothing. The merge commit
  names the goal's owner in `Meta-Harness-By`, and credits each Muxxy dev who wrote the change in a `Co-authored-by`
  line at `<id>+<login>@users.noreply.github.com` (`run_service/merge_credit.py`). Who wrote it is what the gate found
  for this merge: the goal's owner, the issue's authors and whoever steered a fix. A sysadmin gets no such line, since
  GitHub credits them for the pull request opened as them. An author who is no console user gets none. The files a
  change holds pass as they are.
- **Theme labels:** the planner labels a new issue by the paths it changes (`planner/themes.py`): each theme is a
  label and the paths it covers, the longest path holding a file decides, and `default_theme` labels work no theme
  covers. A repo's own `themes` and `default_theme`, in its entry of the repos kind, come first; else its entry in
  `config/theme_labels.json`. The repos check refuses a list `themes.problems` would, such as a path in two themes,
  and a `file_headers` that is not true or false. Reading them copies nothing into the repos kind, whose keys
  register a repo. A stored value Muxxy cannot use falls back to the deployment's through `fallback.py` and is
  listed until a save fixes it (`repos.check_settings`, at planner startup and on each save); it stops no service.
- **Security alerts:** once a day the planner reads each registered repo's open code scanning and dependency
  alerts. The database keeps the day (`passes.when_due`), so a deploy's restart reads nothing again. It files the
  new high or critical ones as issues in the repo's tracker, with no goal's label, one issue for what one change
  fixes (`security_alerts.fixes`). That is one CVE or GHSA id in a repo, whatever packages it shows up in. It is
  also every advisory of one package, since one upgrade fixes them, and a code scanning rule in one file. An image
  scan reports a CVE once for each place it finds it, so an issue for each alert filed one fix many times. A new
  alert that shares one of these with an open issue goes on that issue as a comment. The planner records each alert
  once, with what it fixes and the issue it went to (`planner.security_alert`). A pass files or comments on at most
  ten issues per repo, the critical first (`planner/security_alerts.py`). Each new issue has Theme label of a security
  alert, on Configuration's Advanced tab (`security_alert_label`, `muxxy-health-security` from
  `config/theme_labels.json` by default; empty for none), and moves to its project's pick-up status through the issue builder
  ([Filing an issue](#filing-an-issue)), as System health's do. An
  operator takes one into a goal. Muxxy starts no fix unasked, since a dependency's fix can break a build. The two
  kinds are read apart: a kind the GitHub App lacks the grant for is logged with the grant to give, and the other
  kind is still filed. A refused token request that names no missing grant is an outage, reported and read again
  the next day.
  A missing setting is raised as a setting error that is also its system's error:
  `code_hosts.CodeHostSettingError` (a `CodeHostError`: the GitHub App lacking a permission, `GrantMissing`, or
  the repo, `RepoNotInstalled`, the App not configured, alerts turned off, a workflow push not allowed) and
  `trackers.TrackerSettingError` (a `TrackerError`: Jira's site, sign-in, project, statuses, epic type and
  assignees, a label it cannot take, a tracker Muxxy does not support, and the GitHub tracker's App refusals).
  Each keeps the system's status and names where it is fixed. System health shows each as setup, and every
  caller that goes on past a failed call to that system goes on past it.

[Deployment](#deployment) covers versions and Temporal patches.

## Harness details

A **harness profile** sets a run's image, tools, skills and limits. The worker starts a
[sandbox](#sandbox-and-egress-proxy), then sends the profile and prompt to its
[harness server](#pi-and-the-harness-server). The server starts pi with only the parts Muxxy chose, and
ignores the repo's `.pi/` directory.

### Profiles and pi

`config/harness_profiles.json` holds the shipped profiles, and `server/harness.ts` sets what pi loads.

- **Limits:** pi stops at `max_turns` or `max_minutes`. Each try of the run activity has `max_minutes` plus 10
  minutes. The default size is 2 CPUs and 4 GB.
- **Output limit:** the run body must carry `max_output_tokens`, which the harness sends as the limit on every model
  call; a body without it gets a 400. A reply that ends at the limit (finish reason `length`) is a cut-off, not the end
  of the run. The harness drops any tool call in it, records a `reply_cut_off` event, and tells the model its reply was
  cut off and nothing in it was applied, and asks for one edit or one file per tool call. After three cut-off replies
  in a row the run ends `ERROR` with end reason `cut_off`. A reply that is not cut off resets the count.
- **Programs:** `bash_allow` limits what `bash` may run. Without it, any program may run. This isn't a security
  boundary; the sandbox is.
- **Models:** the server stops at startup if pi can reach another model. pi's retries and paid cache warming are off.
  `codemode` is off because it can call models with the session's credentials.
- **Muxxy's tools** never write to the code host. Drafted issues are created only after approval.

### Skills

A **skill** is a `SKILL.md` file and its supporting text files (`config/skills.py`).

- Among the console's users, only an admin can import one. Reading an import saves nothing, and the admin reads every
  file before saving.
- Git imports need an `https` URL whose host has no private address. They follow no redirects.
- A run loads only its profile's skills, and their scripts run in the sandbox.
- Deploys never add back a skill someone removed.

**Locked skills** give the control plane scripts or prompt text, or decide what a review blocks on. One reader,
`skills.shipped_text` (`config/skills.py`), gives a locked skill's text to the features that put it in a prompt. A change could
run code with its credentials or weaken a review, so only a pull request can make one. `config/skills/locked.json`
lists them.

- Saves, rollbacks and imports can't change or remove a locked skill, or lock another. They accept the old copy
  of a renamed skill until the deploy drops it. Deploys replace changed stored copies, and take out the stored copy of
  a locked skill Muxxy no longer ships (`store.sync_locked`).
- The control plane uses only shipped files. Scripts get none of its environment.
- Services that need them stop at startup if the list can't be read, lacks one they need, or names a missing one.
- A skill may build on a locked one (`builds_on` in its frontmatter), and that one on another. Wherever the skill reaches
  a model, the text of each skill down that line comes first (`skills.composed`). Every review skill builds on
  `review-core`, which builds on `plain-finding`. Skills that build on each other in a circle stop the service at startup.

A **skill chain** runs several locked skills on one answer (`src/meta_harness/skill_chain.py`). A caller gives
`skill_chain.ask` the skills in order. A step can tell its skill who reads the words, or offer several skills of which
an answer uses one. The chain goes last in the system prompt, after the charter and the writing rules. Each skill works
on what the ones before it gave, and a later skill decides the wording. No skill changes a fact. The whole chain is one
call through `ai.ask`, so the spend limits, the payer's keys and the cost record are any call's. A service checks its
chains at startup with `skill_chain.check`. The words around the skills are the `skill-chain` prompts in
`config/prompts`.

### Design and scope

The `design-and-scope` skill holds a change to sound design and to its task's scope, in any repo. The coding, fix
and review profiles load it; the planning profile does not.

- Its rules are in `config/skills/design-and-scope/rules.md`, one per line with a key: design rules for the code
  a change writes, and scope rules for what a change may hold. A repo's own written rules win where they say otherwise or
  say more, unless following one would make a change insecure or wrong.
- It learns how the repo does each job, from its guidance and from the code near the change, and judges that way
  before following it. A run fixes a weak way in code the change edits, when the fix is small. Otherwise it
  builds the change the better way, with a follow-up that names the old uses.
- Its script, `coherence-scan.py`, compares each list of exceptions a change touches with the base branch. An entry
  added to a list of files still to move (`NOT_MOVED`) is decided. An entry added to a list of allowed exceptions is
  the reader's to confirm against the reason the list states.
- The model reads the change for what the script can't see: a second way to do a job the code does soundly, a
  copy of existing logic, a second source of truth, logic in a central list file, a carried-forward weakness, and
  work the task did not ask for.
- A coding or fix run (`repo-task-v7`, `fix-v5`) is told to hold the change to the rules, and its summary lists the
  problems it left alone as follow-ups.
- A review (`review-v8`) blocks on a design break, a decided scan entry, a carried-forward weakness in security or
  correctness, and a part of the change the task does not need. The guidance lines Muxxy asked the run to add are
  part of the task. It asks for nothing the task did not ask for, and ends its summary with the skill's receipt
  line, so a review that skipped the scan shows.
- The skill was `architectural-coherence`. `config/skills/locked.json` keeps the old name under `renamed`. The
  planner's startup moves each stored profile to the new name and drops the old skill (`store.rename_skills`). A
  task routed before the rename keeps its profile, and its runs load the new skill under the old name
  (`skills.for_run`).

### Repository guidance

Every run on a repo but the security review gets the repo's `AGENTS.md` files in its system prompt
(`run_service/guidance.py`).

- After the clone, the run activity reads the root `AGENTS.md` and the one in each folder on the way to the task's
  `Paths:`. A folder with no `AGENTS.md` gives its `CLAUDE.md`. It reads them at the commit where the clone's branch
  meets the default branch, so a task's own edit to the file never instructs it.
- The files come to at most 32 KB. The root file comes first and is cut at the limit when longer; then the files
  nearest the task's paths. The text names what it left out or cut.
- The harness server appends the text after its own instructions. pi's context files stay off, since they would read
  the work tree the run edits. A preamble says the repo's rules win on how to write code, and Muxxy's on tools,
  limits, commits, pull requests, credentials, the code host and the whole test suite.
- `run_guidance` records each run's files, with their blob ids. A clone that can't be read leaves the run without
  guidance, with a warning.
- `review-v8` reports a change that breaks one of the repo's rules, quoting it. It blocks by the charter's test,
  and a finding the design-and-scope skill marks blocking always blocks.
- Muxxy asks a coding run in a repo with no `AGENTS.md` or `CLAUDE.md` at its root to add a short `AGENTS.md` and
  name it in its summary. It asks one task per repo: the first claims the repo in `guidance_writer`, and its later
  runs keep the claim while it is open. Once that task ends, merged or not, the next task to ask takes it over.
- Muxxy learns rules from its work (`planner/lessons.py`). Each coding run tells the planner the root file it read
  (`POST /v1/repo-guidance/seen`, kept in `planner.repo_guidance`) and gets the rules waiting to go in. A run whose
  task holds the claim takes them (`POST /v1/repo-guidance/take`) and adds them. Its summary lists each rule with the
  tasks it came from. The task's terminal names the files each run followed, from `run_guidance`.
- Muxxy offers every repo the design-and-scope skill's rules once, by their keys (`origin` `standard` and
  `rule_key` in `planner.repo_rule`), so a reworded rule stays the same rule. They wait from the first time a coding
  run there tells the planner its file. The task that takes them adds each one the root file lacks, to the AGENTS.md
  or CLAUDE.md the run read, under one heading. It leaves out any the file's own rules contradict. Muxxy gives them
  again to each later run of that task. Muxxy then keeps or removes each as it does a learned rule, and the goal of
  the task that added it pays for the check.
- An hourly pass, `repo lessons`, learns once a day per repo. It sends the `lessons` model the day's evidence:
  review findings the next round judged fixed, findings a person dismissed (which the repo does not want), checks
  that failed and then passed after a fix, with the end of the failed job's log, and a person's messages to running
  tasks. The model names candidate rules
  and cites the evidence for each.
  A candidate cited in 3 events across 2 tasks becomes a rule (`planner.repo_rule`). The goal with most of the
  evidence a call sends pays for that call (`lessons.payer`), and a rule belongs to the goal that paid for the call
  that found it. An answer cut at its length limit is asked for once more, of the newest half of the evidence. That
  half can be mostly another goal's, so the second call is paid by the goal with most of that half.
- The same pass checks the rules Muxxy added when the file changes or a task that proposed rules merges, once a run
  has read the file since. The model says which rules the file still says. Muxxy keeps those, reworded or not. A kept rule the
  file no longer says is removed for good. A rule a merged pull request lacks goes back to waiting for the next coding
  run, and is removed when a second merged pull request in a row lacks it (`planner.repo_rule.misses`). A task that
  ends without merging gives its rules back.

### Sandbox rules

`run_service/sandbox.py` starts each run's container. Retries reconnect to a running one. It's removed when the run
ends.

- **Access:** it runs as the worker's user with no Linux capabilities, `no-new-privileges`, and at most 4,096
  processes. It has no published port and can't reach the proxy's control listener.
- **Grant:** the key fixes the provider, model and spend limit. It expires `max_minutes` plus 5 minutes after issue.
  Muxxy revokes it when the run ends or is canceled. If that fails, it works until it expires. Worker restarts don't
  revoke it.
- **Server token:** the agent must never read it. Every call needs it, except the `POST /token` that sets it. It's
  never in the container's environment or a sandbox mount. The server's Node binary is unreadable, so other
  processes can't read its memory.
- **Git:** the Git directory is outside the workspace and read-only. Host commands name that directory and the
  workspace, and turn hooks off. After the agent starts, they also turn off `core.fsmonitor`. They first refuse any
  `.git` below the workspace's top, because Git would read its settings. The task then fails and can be retried.
- **Repos a run reads:** a task's `reads` names repos its runs read besides their own. The Task API takes each under
  the rules it applies to the task's repo, and refuses a name that is not a repo's or that two reads share. Muxxy clones each before the run, with the access it clones the run's own
  repo with, and mounts it read-only at `/repos/<owner>/<name>`, its Git directory read-only too. Muxxy commits and
  pushes only in the run's own repo.

## Spend

Muxxy adds up costs for each turn, run, task and goal. It checks limits before turns and most runs. Spending can
still pass a limit, and the recorded total can be lower than the provider's bill. Later checks miss any cost that
isn't counted.

**Where limits are checked**

1. **Turn:** the [HTTP Gateway](#http-gateway) checks the run's total. At the limit, it returns
   `402 run_grant_spend_limit`, and the run ends. Otherwise, it makes the call without reserving money. It adds the
   cost after the call succeeds.
2. **Run:** revoking the grant returns its total. `attempt_finished` records it.
3. **Task:** the next run gets what the task has left. Reviews and fixes count too.
4. **Goal:** admission and the workflow check recorded run costs and reserved budget against the blocking line, if
   there is one ([Budgets](#goals-and-planning)). A reservation counts while its task is running, for at most 24
   hours. One lock per goal stops the workflow reserving the same money twice (`run_service/goal_grants.py`).

**When spending can pass a limit**

- Calls in flight aren't stopped. Several can pass the check before their costs are added. The run, its task and its
  goal can all pass their limits.
- Parallel attempts reserve their shares only in workflows with the `parallel-goal-budget` patch. Older workflows
  still skip the goal check and reserve nothing.
- Smoke tasks skip the workflow's goal check.
- After a budget hold ends without a raise, its workflow's later runs skip the goal check and reserve nothing. For
  example, the next reviewer can start if the task's own limit has money left.

**Costs missing from a run's total**

- Failed calls, including those before a fallback answers. Providers may still charge for them.
- A fallback's turn with no known price, or a turn whose cost can't be saved to Redis.
- Turns that finish after the grant is revoked.

**Run costs missing from tasks and goals**

- **No record:** this happens when a run's workflow times out, when cleanup fails three times, or when saving the
  record fails 10 times.
- **Counted as the whole limit:** when no revoke learns a run's cost, its whole spend limit counts
  ([Running a candidate](#running-a-candidate)). Revoking may never succeed, or the grant may expire or be lost
  from Redis before anyone reads it.
- **Counted low:** if a revoke's reply is lost, the run records the spend read just before that revoke. A turn
  that ends between the two is missed.

**Calls outside every run, task and goal limit:** task classification, single calls by the planner and supervisor,
writing-pass rewrites, embeddings, and a spoken conversation ([Talk with Muxxy](#talk-with-muxxy)). Cap on Muxxy's
model calls in 24 hours, on Configuration's Advanced tab (`model_calls_day_usd`, $1 to $1,000), caps them together
(`spend.py`). Its default is `MH_MODEL_CALLS_DAY_USD`, else $100.

`ai.py` records what each structured call, embedding and transcription cost, whether it answered or failed. The cost
is the gateway's `usd_total`: every provider call the request made, those before a fallback answered included. When
one of them has no known price, it is `usd_cost`, the answering call alone.

Muxxy keeps a row in `planner.model_spend` for each try it sends, so a call sent again (`retrying.py`) counts what
every try cost. The spend limits are checked before every try, and before each batch of texts to embed. So a failed try
that reaches a limit is the last. A try that never reached the gateway has no row. The spend limits and the Costs page
([Errors and costs](#errors-and-costs)) both count these rows. Each row holds:

- **`status`:** `answered`, `failed` (the gateway answered with an error) or `lost` (no answer came). An answer the
  call's check rejects is still `answered`. A lost try's row holds no cost, though the provider may charge for it.
- **`request_id`:** Muxxy makes a new ID for each try and sends it in `X-Request-Id`. The row keeps the ID the gateway
  returns, or Muxxy's own when none comes back. The gateway keeps one cost record for each request, so two tries never
  share an ID.
- **What answered:** `provider`, `model_version` (the exact version the provider reported), `served_by` (the engine and
  model), `response_id` and `fell_back`. An answer from a gateway that names none of these leaves them empty.
- **`cache_hit`:** whether the gateway's cache gave the answer. It is null for a try that got none.
- **What it was for:** `purpose`, `event` (the event Muxxy made the call for), `goal_id`, `task_id` and `repo`. A call
  about several goals or repos, or about none yet, names none.

No column holds a prompt, an answer, an error message or a goal or task name. `call_provenance.py` empties a text that
does not read as an identifier. `payer` is the email of the user whose key paid. `ai.Answer.call`
gives a feature the same fields for the try that answered. The events for a goal's title, draft and update, an issue's
size, an Overview report or answer, and an answer about a task hold its `request_id` beside `usd_cost`.

`tasks/performance.py` defines the cost measures. `GET /v1/performance` also gives each big figure's rate, per day or per
week as its `bucket` asks: the slope of the trend line the figure's chart draws. The rank's rate is the places it gains
each day or week on the leaderboard.

A task's row carries `run_seconds`, the total time of its finished runs (0 for a task that never ran), and
`running_since`, the start of the run going now or null. A run starts at its `run_prompt` event and ends at its
`attempt_finished` event. `tasks/run_times.py` reads both event types for the whole page in one events read. When
the event service does not answer, both are null: the task is still shown, and a send that worked still answers.

## Scheduling and supervision

The scheduler starts queued tasks when limits allow. The supervisor, called the Task Manager in the console, records
who must act on each task, and acts when its rules allow. Stopped work always has an owner.

### What stops a task from starting

`scheduler/admission.py` runs a pass when something it reads changes, and saves why each task waits. It looks at the
kill switch and the systems outside Muxxy first, then for each task at its goal, its goal's budget, its goal's own limit,
its paths and, last, whether a sandbox is free. The first that holds the task is its reason.

- **What wakes a pass:** the events `scheduler/service.py` names, listed under
  [What each change tells](#what-each-change-tells). An event says only that something changed: the pass decides from the
  records. Passes that events wake start at least a second apart, so one pass answers a burst of them.
- **What a pass waits for with no event:** a time in the records (`Admission.until_due`). These are a drain's end, the end
  of a slot kept for a first run, the most time a sandbox may be alive, the 24 hours after which an unrecorded grant
  counts no more, the next look at the issue of a task held for it, and the moment a system that is down is tried again.
- **What a pass could not do,** such as a start that failed, a goal that could not be read or a cancel that did not reach
  its workflow, runs again after 30 seconds, and after twice as long each time, up to 15 minutes (`passes.left_undone`).

- **Kill switch:** `stop` and `drain` start no new sandbox.
- **Task sandboxes at once:** the task policy's `max_parallel` (10 as shipped) is the most sandboxes alive at once, across
  all goals. A queued task starts only with a free [sandbox slot](#sandbox-slots-and-demand), which becomes its first
  run's. A task that waits for one has the hold `system_parallel`. This is checked last, so nothing else held that
  task at that pass. Smoke tasks are exempt.
- **The VM's ceiling:** `MH_MAX_SANDBOXES`, which the VM works out at each boot from its own memory
  (`capacity.py`). It keeps 16 GB for the services. Each run takes its sandbox, at the largest profile's memory cap,
  and its own Postgres, and one run more is left for a deploy's smoke task. So the machine type is the one setting
  that changes it (VM replacement, below). A server that holds only task sandboxes adds its own room to it. A save
  refuses a `max_parallel` above the ceiling. A policy the servers outgrew
  runs at the ceiling, and the worker starts on it as the scheduler does (`routing.review_policy_lines`). The scheduler
  lists it in what needs the operator, and sends its settings report again when it fits, so the need goes without a
  restart. With auto-scaling on (Auto-scaling, under [Errors and costs](#errors-and-costs)), the ceiling is the limit
  and `max_parallel` is not used (`store.max_parallel`). So Muxxy uses each server it added, and `GET /v1/limits`
  says the same number. A save then takes any `max_parallel`, and the task policy's field shows what the servers hold,
  read only. A `max_parallel` that allowed all the task sandboxes there were goes on allowing them all once a server is
  added or removed (`store.follow_the_servers`).
- **Goal:** it must be active, except for a planning goal's planning task, and a reviewing goal's document review
  runs and its document's fix task, known by their kind (`tasks/kinds.py`). Its own `max_parallel`, Parallel tasks on
  the goal, limits its tasks in flight. It is empty for no limit, and may be above the sandboxes at once. A task is in
  flight from its start until it ends or stops at its pull request, between its runs too. A task whose goal cannot be
  read waits (`goal_unread`).
- **Budget:** goal spending plus reserved budget must be below any blocking line.
- **Dependencies:** a task stays `blocked` until they close.
- **Paths:** a task waits while another task in any goal holds the same path, or one above or below it. A task
  holds its paths from its start until its pull request merges or closes: while it writes its change, and while its
  pull request is open (`admission.has_open_pull_request`), in its review loop, `ready`, `review_unresolved`, or
  back in the queue to merge or for its review. A task started over holds no pull request until its run records
  its new one: the run closes the old one first, and the new `pr_url` ends the task's `restart`. Two open changes
  to the same files conflict when the second merges. A task going back to its own open pull request waits only
  for a task writing, so two open pull requests never wait for each other. A canceled or failed task holds no
  paths, even with its pull request left open. The hold (`repo_area`) names each holder with its goal, and
  `detail` lists the holders, their goals and their open pull requests. When only open pull requests hold the files,
  the task's sentence names and links each (`said.waits_served`). Tasks with no paths, or only resuming a
  merge, skip this check.
- **Start failure:** the scheduler frees the task's locks and its slot, and tries again after the wait above.
- **Outside system** (hold kind `outside`): while a system a run needs is down, no task starts. `outside.RUN_NEEDS`
  lists them: Temporal, the database, GitHub's API, pull requests and Git, the model gateway and provider, and the
  machine that runs tasks. The hold's reason is the system's sentence, and `detail.system` its id. A start that fails
  because Temporal did not answer is this hold too. GitHub Actions being down holds no start: a run needs it only at
  its end.

A path lock lasts while its task is in flight, and a pass frees it once the task is not. So does a task put back in the
queue after its start, whose run is lost: it frees its paths and starts again. A lock per repo stops two schedulers
taking the same path.

### Sandbox slots and demand

Each sandbox holds a slot from before it starts until it is removed (`scheduler/slots.py`). There are as many slots as
the task policy's `max_parallel`, or as the servers hold with auto-scaling on. A task between its runs, as while its
pull request's checks run, holds none. A deploy reads the slots to know which sandboxes to wait for before it stops the
VM (`mh scheduler sandboxes`).

- **A slot:** one row of `scheduler.sandbox_slot` for each run's sandbox, with the run, its task, its workflow and the
  sandbox's memory limit.
- **Asking:** before each run the workflow asks for its slot (`POST /v1/slots` with `may_wait`, behind
  `workflow.patched("sandbox-slot")`), and waits for the scheduler's `slot_given` signal. It asks again every 10
  minutes, which makes up for a signal that was lost. A cancel ends the wait. A run whose goal is paused gives up its
  slot or its place, and asks again once the goal resumes. When the scheduler cannot be asked, the run starts without a
  slot, so an outage of the scheduler fails no task.
- **Giving:** only an admission pass gives a free slot, one at a time (`admission.fair_order`). Each goes to the person
  with the fewest slots held or just given: first to their run that has waited longest, else to their next queued
  task by priority, then age. So one user's queue of twenty does not delay another's one, and a review of finished work
  comes before new work. A sysadmin goal's work takes its turn as any other's.
- **A task's first slot:** the pass that starts a task keeps a slot for it, under the task's id, until its first run
  asks. It frees a kept slot that no run took in 5 minutes, and one whose task waits on something else.
- **The Lease step** asks again as the sandbox starts, with its memory limit. That ask is always given at once. So a
  sandbox of no waiting run, such as a base check's or the one of a workflow from before the patch, can take the count
  above the limit. It counts, and no more slots are given until enough are free.
- **What a person sees:** a run that waits more than 10 seconds marks its task `waiting_on: sandbox`, shown as Waiting
  for a free sandbox. It needs nobody. The task's `sandbox_wait` events say when the wait began and ended.
- **When the Lease step cannot reach the scheduler:** the worker stops trying after 10 seconds and logs a warning. The
  sandbox starts.
- **How a slot comes back:** in one of four ways, so a release that is lost costs a slot for a limited time. The first
  to come frees the slot, and the later ones change nothing but the peaks.
  1. **The Lease step's release.** The worker reads the peak memory of the sandbox and of its database from each
     container's `memory.peak`. It removes the sandbox, then sends the peaks (`POST /v1/slots/{run_id}/release`), and
     stops trying after 10 seconds. A peak that could not be read is null.
  2. **The workflow's release.** Once the run is over, however it ended, the workflow sends the same release with no
     peaks (`give_up_run_slot`). It comes after the last attempt of a run that Temporal tried again, and for a run
     canceled before it started. Temporal tries it 10 times, over 11 minutes or more, and the task goes on meanwhile.
  3. **The end of the task.** Each admission pass frees the slots of a task no longer in flight, and removes its waiting
     asks.
  4. **The most time a sandbox may be alive:** the longest harness profile's `max_minutes` and 10 minutes for the start
     and the Collect step, or the 2 hours a check of the base branch may take, when that is longer. Each pass frees a
     slot whose sandbox last started longer ago than that and 10 minutes more. The Lease step's ask sets `given_at`
     anew on a slot held already, so a run tried again has the whole time again.

  A sandbox that could not be removed and still runs keeps its slot in the first two.
- **A drain or the kill switch** gives no slot. A waiting run waits on, also through a restart: its ask is a row in
  Postgres, and its workflow is in Temporal.
- **Each minute's demand:** a row of `scheduler.demand_minute` holds the most slots held in that minute, the most runs
  and queued tasks that waited only for a slot, the most tasks in flight, and the limit. `by_sandbox` marks a minute
  counted this way. Each pass saves the row in the transaction that saves its holds. It leaves smoke tasks out. When it
  cannot save the demand, it saves the holds without it. User statistics shows the same counts as of now
  (`sysadmin.capacity`).
- **Between two passes** nothing changed, so the demand is what the last one found (`last_alive`, `last_waiting`). Whoever
  reads the minutes fills those after a row from it (`slots.demand_by_day`). So a day with no change has the demand that
  held through it, and a day with no work is a day that wanted none.
- **Each change of them is told:** a pass sends `sandboxes_changed` when who holds a slot, what waits for one, the tasks
  in flight or the limit is not as the last pass told. The server plan and the open pages read it.
- **Kept for 90 days:** once a day a pass deletes older rows of both.

### Kill switch

Among the console's users, only an admin can change it. Operator keys can too. `stop` blocks new tasks and cancels
running ones. `drain` stops nothing, but no queued task starts and no waiting run gets a slot, so only the sandboxes
alive finish. `off` ends both. `stop` marks each task it cancels (`stopped_by_switch`),
unless someone had already asked to cancel it. Saving these marks delays the stop by at most 5 seconds. Failed saves
are retried.

A deploy that stops the VM turns `drain` on itself (`scheduler/drain.py`), with the command
`mh scheduler drain on --minutes N`:

- **Its end time:** the drain ends by itself after those minutes (`kill_switch.drain_until`), so a deploy that stops
  halfway never leaves Muxxy starting nothing. The first admission pass past the end time ends it, logs an error for
  System health, and sends `kill_switch_changed` as the scheduler.
- **A person's drain:** it has no end time, and only a person ends it. A deploy neither ends it nor takes it over, and
  neither does the VM's boot.
- **Which is which:** a drain is a deploy's when a deploy changed the switch last, or when it has an end time. So it
  stays the deploy's when a person turns `stop` on or off meanwhile.

Only a person can restart a marked coding task, unless another goal takes its issue. To restart planning the switch
stopped, use Plan again.

### Who acts on a task

The supervisor runs every `MH_SUPERVISOR_SECONDS` (60; 0 turns it off). Between those turns, an event starts one for
the tasks it reaches (`loop.reached`). `rules.decide` gives each task not `closed` one owner:

- `workflow`: it's running.
- `scheduler`: it's waiting to start.
- `planner`: a sweep (a regular goal check) or issue split handles it, or it's finished or set aside.
- `supervisor`: it acts or watches.
- `operator`: a person must act, and the saved reason says how.
- `outside`: it waits on a system outside Muxxy that is down. The situation is `waits_on_outside`, the standing's
  `system` and `outside` name the system, and the reason is its one sentence (`outside.says`).

**Turns that events start.** An event starts a turn when a task's or a goal's status changed, a pull request merged or
an issue closed. So does one that says a check of a base branch ended, the configuration was saved, or an outside
system went down or came back.

- **The tasks:** each task an event names, the task of an issue it names, and the blocked tasks that wait on either. An
  event that names a repo reaches every task in it, and a goal's changed status reaches every task of the goal. An
  event that names nothing reaches every task.
- **What the turn leaves alone:** it reads every open task, and decides, saves and acts for the reached ones only.
  Every other task keeps its standing, with its tries and the time it entered it. `GET /v1/supervisor` keeps what the
  timer's turn found.
- **What waits for the timer** (`loop.left_to_timer`): a task whose wait ends by itself (`rules.ENDS_ITSELF`), and one
  whose last action failed, which has a wait of its own before the next try.
- **What it reads again:** the pull request of a task the event names. After a check of a base branch, also each pull
  request whose merge waits for that base. It keeps every other read of a pull request for up to 5 minutes.

**Causes.** A workflow records why a task failed as a fact beside the reason, where the failure happens. The fact is the
type of the error an activity raised, or the reason the run ended, as `cause` in the task's `reason_facts`. Where the
workflow decided the stop itself, the cause is its `reason_kind`. `supervisor/failures.py` `CAUSES` says what each cause
comes to: a retry outside the task's tries, a retry within them, a wait for a named outside system, an ask for a
permission, or a stop of the task's own. It also names the diagnosis `supervisor/explain.py` writes, and what lifts
the cause ([What is tried, in order](#what-is-tried-in-order)). `failures.of` reads
a task by its cause. `failures.from_words` reads a record with no cause in the table by its words: one from before
causes, one the earlier code writes during a deploy, or a code host's error, whose words say whether the host refused or
was down. Only such a record goes to a model, once (`supervisor/diagnose.py`).

Every kind a run ends with is in one of three places in `supervisor/failures.py`. A stop that means the same for every
record is a row of `CAUSES`. A stop that says where a run stopped, while the real cause differs from record to record,
is in `RECORDS_CAUSE` and records that cause as its `cause` fact: a fix or review run that did not finish or gave no
verdict records how its last run stopped: its end reason, its error's type, `spend_limit_used` when it got no grant,
or `goal_budget_ended` when its goal had no budget left and the hold for more ended. A review or security review run
is not the task's own work. An end that would speak of the work, such as a turn or time limit, a full disk or a reply
cut off, and a run that finished with no verdict, record the reviewer's own cause instead (`failures.reviewer_cause`:
`reviewer_limit`, `reviewer_disk_limit`, `reviewer_cut_off`, `reviewer_no_verdict`). Muxxy reviews again for each,
and never splits the issue or asks for it to be edited. A fix after a merge that did not merge records the cause its own review loop ended on, unless a check stopped
there. An ending that is no stop (parked as ready, closed or canceled) is in `NOT_STOPS`. A conflict its fix runs did
not resolve records `clean_conflict_no_round` when it kept a clean review from merging. `tests/supervisor/test_every_ending.py`
reads the run workflow and fails a kind in none of the three places or in two.

**Holds.** The sweep records what holds an issue as `held_kind` on its link, beside the reason it writes for people:
`failures.HOLDS` names each kind. A split records `split`, and a plan that splits an issue records `by_plan`.
`failures.hold_of` reads a link by its kind. For a link held before this column existed, `failures.from_words` reads
its reason's words. A task's own `reason_kind` says, in the same way, that no model could review its pull
request, that its merge was held for an operator, or that the default branch already had its work.

**Outside systems.** `outside.py` is the one registry: `github_actions`, `github_api`, `github_pulls`, `github_git`,
`tracker_github_issues`, `tracker_jira`, `model_provider`, `model_gateway`, `sandbox_host`, and
Muxxy's own `temporal`, `database` and `event_service`. `classify` reads an exception or a recorded reason to the
system it names. It reads the exception's type and facts first (`retryable`, an HTTP status), then a mark the
recording code left (`outside.mark`), then the words. A refusal for good, such as a 404, names no system. So does a
run's `model_error` when the gateway refused every call it names with a 4xx other than 408 or 429: the request was the
task's own.

- **Down.** GitHub's parts are read from its status page once a minute (`github_status.py`). Every other system is
  observed: each HTTP call that gives up after its retries counts against its host's system, as do the Temporal and
  sandbox failures the code reports. A run's model calls happen in its sandbox, so `record_attempt` reports them
  (`task_activities.observe_models`): a run that ended `model_error` counts against the system its error names, the
  model gateway or the model provider, and a run whose model answered counts as both answering. `MH_OUTSIDE_GIVE_UPS`
  (3) give-ups within `MH_OUTSIDE_WINDOW_SECONDS` (300) with no success between put it down. The first success brings
  it back, and every task that waited on it is taken up at the Task Manager's next pass. A sandbox that starts
  counts as the task machine answering, and a read of the Task Manager's standing that works as the database
  answering. The worker records a sandbox's start and a run's answer with `outside.answered`, which first reads what
  the other services saw: a worker that restarted during the outage knows of no give-up, and its success still
  counts. A down system nothing has tried for a whole window is tried by one task. Services share what they see as
  `outside_observed` events. Unknown or unreadable counts as up. A bad value for either setting falls back to its
  default (`fallback.py`).
- **Waiting.** A failed or unresolved task whose reason names a down system waits on it. So does a merge waiting on
  checks while Actions is down, one the code host will not describe while GitHub is down, and any task whose
  workflow Temporal cannot be asked about. The supervisor starts no retry, stronger model, fix round, start-over or
  review while a system a run needs is down.
- **Clocks.** The wait counts toward no limit: not the three send-backs, the day after which a failure or a stale
  wait goes to a person, or the wait for missing checks. Each starts when the system is back.
- **Recovery.** `retry_after_outside` sends the task back once, uncounted, and it goes on from the work its last
  run kept. Later failures follow the usual rules.
- **Ours.** Temporal, the database and the event service are Muxxy's own. A person is told the same thing, and the
  sysadmin still gets the problem.

**What only a person can give.** `failures.permission` reads the first four from the failure. Each goes to a person at
every level, is never set aside and is never tried on a stronger model:

| Situation | What is missing | Who gives it | Move |
|---|---|---|---|
| `needs_github_connection` | GitHub refused the connection the goal works through | the goal's owner | `reconnect_github` |
| `needs_model_key` | the goal's owner has no model key | the goal's owner | `add_model_key` |
| `needs_github_app` | the GitHub App is not installed on the repository | a sysadmin | `install_app` |
| `needs_github_app_permission` | the GitHub App lacks a permission the task needs | a sysadmin | `install_app` |
| `merge_blocked_sysadmin` | a rule on the branch wants something only a person gives, such as an approval | a sysadmin | `open_pull_request` |
| `canceled_open_sysadmin` | someone canceled the task, and its pull request is still open | a sysadmin | `open_pull_request` |

The last two are for a goal whose owner has no access of their own on GitHub, as a Muxxy dev has none to Muxxy's own
repo. For any other owner they are `merge_blocked` and `canceled_with_pull_request`, which the owner answers.
`rules.FOR_SYSADMIN` lists the four a sysadmin gives. Needs you asks each sysadmin once for each task, whoever owns
the goal. Its button for what the App lacks opens the App's page on GitHub. It asks the goal's owner nothing. Their
goal and their task say that a sysadmin has the next step, and the task keeps its Retry for after it. A goal that has
come to use its owner's connection needs nothing of the App, so Muxxy asks its owner to retry.

A goal is **swept** while `active` or `budget_exhausted`. There, a blocked task goes to an operator if its dependency
needs one, is set aside or is in no goal. It also goes to one if it depends on its own issue. [How Muxxy
decides](#how-muxxy-decides) says when work is set aside instead.

Each sweep also checks the issues a blocked task depends on. While some have closed and some are open, it records the
open ones as the task's `waits_on` through the task client (`POST /v1/tasks/{id}/waits_on`), and only when the list
changed. `depends_on` keeps every issue the task waited for, and `waits_on` is null until one closes. When the last
issue closes, the task is queued. The write emits no event, so a page sees `waits_on` on its next read of the task.

If the code host doesn't answer, the supervisor never assumes a pull request merged or closed.

**A pull request that ended outside Muxxy.** The supervisor reads the pull request of every task that holds one
(`admission.has_open_pull_request`, the rule that holds its paths), and of a canceled task. The sweep ends a parked
task in a swept goal, and `end_at_pull_request` ends it otherwise. Neither ends a task whose pull request the wait's
restart closed and GitHub would not reopen: it closed no later than the task stopped (`pulls.left_closed`). A close
after that is a person's, and ends the task as any close does. The supervisor ends a queued, running or
taken-over task in every goal when its pull request merged or closed while the task held it
(`pulls.ended_while_held`):

- A merge counts at any time. A close counts only after the task last changed status. Its run saw an earlier close
  and starts fresh from it, as after an operator's Retry of a task whose pull request a person closed.
- The end must be `pulls.SETTLES` (5 minutes) old. A merge must not be Muxxy's own. Muxxy's run records its merge
  as `pull_request_merged` with source `run`, and goes on to the merge commit's checks.
- A restart of the checks closes the pull request for a moment. So before the supervisor ends a queued or running
  task, it reads the pull request again and acts only on what that read shows.
- `end_at_pull_request` ends a queued task the scheduler hasn't started at once, as the sweep ends a task
  (`pulls.end_of`): `closed` when it merged, `canceled` when it closed without merging. The sweep reads that reason
  and leaves such a task alone.
- `stop_at_pull_request` cancels a running or taken-over task's workflow, with a reason that names the end. The run
  ends the task as `end_of` says, and the remedy records the end as the sweep does.
- The supervisor leaves a task started over alone until its run records its new pull request: its run closes
  the old one itself. From then on the supervisor reads the new one, as for any running task.

**Required checks that never started** (`checks_missing`), as when a GitHub Actions outage leaves only a
third-party app's check:

- `waits_on_outside`, system `github_actions`: GitHub's status page says Actions is down. The task waits and
  nobody is asked. A page that cannot be read counts as up.
- `checks_missing_waiting`: Actions is up. The supervisor waits `MH_CHECKS_MISSING_SECONDS` (600) for the checks to
  start. The wait starts again after an outage or a restart.
- `checks_missing`: still missing after that. `restart_checks` closes and reopens the pull request, once per head
  commit. A restart the run's wait or a person made at that head counts (`checks_again.restarted_at`).
- `checks_missing_restarted`: still missing after the restart and another wait. The ask names the missing checks and
  offers Restart checks. A goal that asks nobody sets the task aside.

**A review loop that ended on a check that stopped** (`failures.CHECK_CAUSES`), where no failure was the work's:

- `checks_stopped_outside` waits for `github_actions`. Once Actions is back, `retry_after_outside_review` sends the
  task back to its review. The cause also covers a failed check still due to run again during the outage, and the
  wait after the send-back runs it again.
- The rules decide `check_stopped` and `check_limit_unknown` from the cause, before any rule about a review's
  findings: a conflict, `fix_again` or a start-over. Muxxy asks a person at every level and sends no model. The
  decision's situation and kind are the cause, and its ask is the cause's next step in `said.py`, so the run's record
  and the decision say one sentence. Each says what stopped, and offers Retry, which starts the checks again and goes
  on to the review, then the pull request and Cancel. `failures.check_stop` says which of these causes stopped a task,
  for the needs list, the plan board, the issue's tracker and the Task Manager.
- `check_limit_low` is the repo's limit, so nobody is asked about the task, at any level (`rules._limit_low`). The
  planner holds it, and its wait says what it waits for: the repo's limit (`check_limit_low`), or the open issue that
  raises it (`check_limit_raising`). The task's card still offers Retry (`explain._check_stop`). Once the default branch has workflow commits the pull request does not stand on
  and its checks have not run with, `check_limit_raised` sends it back with `review`, once for those commits: the
  ledger keeps them as the send-back's finding, and the send-back is none of the task's tries. The Task Manager asks
  `checks_again.workflows_behind` only when the default branch's newest commit or the pull request's head moved
  since its last answer for the task, and reads the branch's workflow commits once a pass for all its tasks. With no
  review standing at the head, the loop brings the base in, and the check runs at the new head. With one standing,
  the wait restarts the check at the same head (Restarting the checks). A check that stops again at a limit still too
  low waits again. So does one the wait did not restart: the Restart a pull request's checks setting is off, a
  reopen starts none of its stopped checks, or the code host did not answer. It then waits at that head, sent back
  once for those commits already, until a new commit on its branch, such as the base brought in, and a person's
  Retry run its checks again: a Retry at the same head, while the review stands, starts the old run again. A goal on
  Chill is asked before the send-back, as before every move the Task Manager makes.

**A pull request Muxxy left closed** (`pull_left_closed`, whose lift is `reopen_pull_request`): the wait's restart
closed the pull request, and GitHub would not reopen it. The review loop ends on this cause. The Task Manager asks a
person at every level (`rules._parked`), with the moves Reopen the pull request, then Cancel. The needs list offers
the need `reopen_pull_request`, labeled "Reopen the pull request". Its button is the Restart checks route, below.

**A review loop that stopped on any other cause.** `failures.review_stop` says why a task's review loop stopped, and
`failures.findings_left` whether a review's findings still stand. They stand only for a cause a fix round for findings
records (`failures.FINDINGS`: its fix rounds were used, a security finding had no round left, a fix changed nothing),
for a fix run that ran out of room, filled its disk or had its reply cut off (`WORK_ENDS`), and for a record whose
cause the table lacks, read as every record was before causes. The Task Manager (`rules._parked`), the needs list
(`actions.after_failure`), the issue's tracker (`tracker_progress`) and the plan board (`board.says`) read these two
functions. Only a loop with findings standing is said to have findings, or is offered more fix rounds, a start-over for
them or Merge as it is. The Task Manager decides in this order:

- A problem outside the task, or a review run that gave no verdict for a reason of its own: the task goes back to
  review with the retry waits (`review_stopped`, `review_no_verdict_again`), whatever step it stopped at and however
  long ago. A stop read by its words, and one whose review passed at the pull request's current commit, go back only
  within a day, as before.
- A check that stopped: as above.
- A review that passed at the pull request's current commit (`review_clean_conflict`): Merge is the step most likely
  to finish it, whatever stopped the loop after, and a start-over or a split would drop work that passed. While the
  task has tries, the Task Manager merges it or sends it back to review, except for a cause only a person lifts: a
  conflict's fix run or a merge's security review would need a model the task cannot pay for. Otherwise a person is
  asked for the merge, and the ask says what stopped the loop. A person's Merge starts a new count of what the task
  spends.
- A cause only a person lifts (`failures.PERSON_LIFTS`: the task's spend limit or its goal's budget was used, or a
  setting is wrong): a person is asked, and Muxxy starts no run at any level. A new run would stop the same way.
- A conflict: a fix run resolves it, whatever the code host says now when the fix runs did not resolve it before
  (`conflict_unresolved`).
- Findings standing: more fix rounds on a stronger model, then a start-over, then a person.
- Checks that still fail after a fix that changed nothing (`checks_still_fail`): more fix rounds on a stronger model
  once (`checks_still_fail_fix_again`), then a person, asked in `checks_still_fail_ask`. The ask names the checks,
  says the fix changed nothing and says the fix run's answer is in the pull request's description. Its moves are a
  stronger model while one has not tried, then the pull request, Retry and Merge as it is. Nothing starts the task
  over at any level (`failures.KEEPS_WORK`). At Assertive and YOLO it is then set aside. Muxxy presses no Retry of
  its own: its send-back runs no check again, so the cause holds (`moves.holds`).
- Anything else, and a problem outside the task with no tries left: a person, asked in `review_ended_by_cause`.

That ask says the cause in the words the task's card shows, and offers first the move that lifts it: Retry when a new
review can pass, then Start over and Cancel. At Assertive it is set aside. At YOLO Muxxy takes Retry itself while the
task has tries and its cause does not hold. A review that never ran, because the task's spend limit or the goal's
budget was used, says it did not run and why. One that ran says it gave no verdict. The board labels the issue
"Review stopped", and the tracker posts the cause's sentence once.

The task's standing says when the Task Manager found its review passed, in the ask, its own step or the ask set aside
(`standing.review_passed`, read by `failures.review_passed`). Every reader then asks for the merge: the needs list
offers Merge, the board labels the issue "Review passed", and the task's card and the tracker say what stopped the
loop and that the review passed. The standing also serves `review_conflicts`: whether the Task Manager found the
pull request conflicting with its base. The card speaks of a conflict only then (`explain.CLEAN_CONFLICT`, else
`CLEAN_UNMERGED`).

**A failed task.** `rules._failed` decides a failed task from its recorded cause first, as `rules._parked` decides a
stopped review loop. What only a person gives, a change its run needs and an outside system that is back come
before it, as above. Then `failures.stronger_serves` says whether a stronger model may serve the cause, and the
Task Manager decides in this order:

- `check_limit_low`: the planner holds it (`rules._limit_low`), as for a review loop.
- A cause that is not the work's and is no wait: the `failed` ask at once (`_failed_ask`), with the move that lifts
  it first. At Assertive Muxxy sets it aside. At YOLO Muxxy presses no person's step.
- A wait for an outside system: the task waits while that system is down, and Muxxy retries it once it is back, with
  no stronger model.
- The work's own causes, and a record whose cause the table lacks: a stronger model once, then the planner's split
  for a task too large for one run, then a person.

`rules.stronger_for` holds the rule for the stronger model: a failure that is the work's whose cause
`failures.stronger_serves` allows. A person's Run again on a set-aside task reads it too.

Every operator's situation offers a move, a button that does the whole step, unless the task's page holds the control
(`rules.ON_THE_PAGE`). No ask tells a person to open something.

The Restart checks move is `POST /v1/tasks/{id}/restart-checks` (`planner/restart_checks_api.py`). The planner
closes and reopens the pull request and writes its ledger row through `checks_again.restart`, the function the run's
wait uses, then records `pull_request_checks_restarted`. The edge sends this one task path to the planner, which holds the code host's access. It
answers 409 when the task has no open pull request, other than one Muxxy left closed, and while GitHub Actions is
down. The same route is the Reopen the pull request move. For a pull request Muxxy left closed (`pulls.left_closed`),
it only reopens it (`CodeHost.reopen_pull_request`) and records that as a restart at the head. It then sends the task
back as the person's Retry, through its checks and review. A pull request a person already reopened on GitHub gets
only the send-back.

**Only a person decides:**

- raising a goal's budget, resuming or canceling a goal, or approving its plan, except when YOLO approves it
- a review they took over, or a review hold
- a workflow-file change held for approval, or an approval or exception the code host requires once every required
  check has passed. A required check that never started is never a person's: see below.
- a pull request no model could review, at every level
- unless set aside, a merge refused at its current commit or held for files with authority. For those files, if the
  goal merges by itself, the supervisor first requests a merge once per commit, with a security review.
- merging with unfixed findings, or when the goal doesn't merge by itself. The ask reads how the pull request
  stands now: a conflict asks for Resolve and merge, and failed checks say so beside Merge.
- a canceled task's open pull request. If its goal was canceled too, no one is asked.

### Limits on tries

Counted send-backs share three tries (`drives`). The task policy's `remedies` setting gives some remedies 0 to 3
tries. The default is 1, and 0 turns one off.

- **Recovery** needs three minutes with no workflow. After three recoveries, the next fails the task. This count
  never resets. A task asked to cancel, or stopped by the kill switch, is canceled instead.
- **System failures:** retries wait 5 minutes, 30 minutes, then 2 hours. They start within a day of the failure.
  Worker restarts have their own five tries (`restart_retries`).
- **Clean merges** don't use `drives`. Each commit gets one request, or up to five if each refusal is only for a
  running required check.
- **Resets:** an operator's send-back, remaking a task from its issue (`renew`) or `start_over` resets `drives` and
  `restart_retries`. Spending starts again at zero for an operator's send-back or start-over and for `renew`. Every
  supervisor send-back, its `start_over` included, and every recovery carry recorded spending.
- **Failed actions** wait one minute, doubling up to an hour. The Task API refuses actions that no longer apply.
- **Ask first:** in an `ask` goal, the supervisor asks before any merge, review, retry, fix or start-over. It doesn't
  ask about a merge already requested.
- **Time:** a workflow has 72 hours, including waits for people.

**Budget holds:** `max_task_usd` is a hard cap. A raise must fit any goal budget, and can at most double the task's
whole limit. At Assertive and YOLO, a goal's budget replaces the doubling cap and the policy's try count. A policy try
count of 0 still turns raises off. No remedy raises a goal's budget.

For a swept goal, the supervisor ends a hold that needs more than `max_task_usd`, unless the goal is `ask`. At
Assertive and YOLO, it also ends a hold for a task's own limit that it can't raise.

### Every wait ends

A wait of the Task Manager's (`action` `wait`) that nothing ends would be a stop with no owner. So each one ends:

- **It goes stale.** A wait that no outside system ends is in `rules.GOES_STALE`: `merge_waiting`, for a pull
  request's checks or mergeability, `merge_waits_for_base`, for checks that fail on the base too, and
  `waits_for_work`, for a change a run needs. After `loop.WAIT_LONGEST` (24
  hours) in that situation, the pass sets `Facts.stale` and `rules._went_stale` turns the wait into its stop
  (`merge_wait_stale`, `waits_for_work_stale`). The stop asks a person, names what the task waited for and offers
  buttons. At Assertive and YOLO, Muxxy sets it aside. It stays that stop while the facts are the same. This is the
  one rule for every such wait.
- **It ends by itself.** `rules.ENDS_ITSELF` names the rest and what ends each: `retry_waiting`, at its retry time
  (`RETRY_WAITS`); `checks_missing_waiting`, after `MH_CHECKS_MISSING_SECONDS`, when the Task Manager restarts the
  checks once and then asks a person; and `failure_unread`, when the model that reads failures answers, while the
  task waits on the model gateway if it is down. A wait on an outside system (owner `outside`) ends when that system is back.

`tests/test_principles.py` fails a wait of the Task Manager's that is in neither list, and a wait in `GOES_STALE`
that is still a wait once stale.

`src/meta_harness/waits.py` is the one registry of waits: the Task Manager's, an issue's holds (`failures.HOLDS`) and
a queued task's holds (`scheduler/holds.py`). Each entry says what ends the wait: an event, a time, a person, or a
question Muxxy asks again at each look. `tests/test_waits.py` fails a kind of wait with no entry, and an entry whose
event does not wake the pass that looks at the wait.

**A change a run needs.** A run that ends `needs_work` names the change, and the task fails with it in its facts
(`change`). The change may come from any task, another goal or a person, and since tasks wait on other paths the
paths it touches say nothing. So the test is whether the default branch moved:

- The pass reads the commit the task's last run started from (the `base` of its last `run_guidance` event,
  `loop.run_base`). It compares it with the default branch's newest commit (`CodeHost.base_head`, read once per repo
  every `loop.BASE_SECONDS`, 300).
- While they match, the task waits (`waits_for_work`). Its sentence names the change in the run's own words, and
  says Muxxy runs it again once the default branch changes.
- Once they differ, the Task Manager runs it again (`waits_for_work_rerun`, the `retry` remedy). The rerun is one of
  the task's drives, so the three-send-back cap stops it. It starts from the new base: a `needs_work` failure never
  goes on from kept work (`failures.goes_on`). With the task policy's `remedies.retry` at 0 there is no rerun, and
  the wait goes stale.
- With no drives left, the Task Manager asks a person at once. With the default branch unmoved, or either commit
  unknown, the wait goes stale after `WAIT_LONGEST` and it asks a person then (`waits_for_work_stale`). The ask's buttons are
  Retry, Edit the issue and Cancel, and the task's card says the same step. A move of the default branch still
  starts the rerun after that.

### Remedies

`supervisor/rules.py` has the conditions, and `ledger.py` records every try except `wait`.

| Remedy | Action | Limit |
|---|---|---|
| `recover` | Requeue a task with no workflow, going on from its kept work | 3 |
| `end_at_pull_request` | End a task whose pull request ended, unless its goal is swept, and a queued task whose pull request ended outside Muxxy | None |
| `stop_at_pull_request` | Stop the run of a task whose pull request merged or closed outside Muxxy, in every goal | None |
| `cancel_for_goal` | Cancel an ended goal's unstarted tasks, or a canceled goal's running ones | None |
| `wait` | Wait for checks, mergeability, a retry or a change a run needs | 1 day, or its own clock ([Every wait ends](#every-wait-ends)) |
| `merge` | Make an allowed merge, fixing conflicts first | `drives`; `clean` doesn't use one |
| `review` | Review again | `drives` |
| `retry` | Retry a system failure, going on from its kept work | `drives` or `restart_retries` |
| `retry_stronger`, `fix_again` | Retry a failure that is the work's, or fix findings or checks that still fail, with runs routed to the complex tier | Policy and `drives` |
| `start_over` | After a swept goal's unresolved review or conflict, close the pull request, delete its branch and restart | Policy, per task |
| `raise_limit`, `end_hold` | Raise a limit, or end a hold | Budget holds |
| `auto_split` | Split an issue that's too large | Policy, per issue; failures count |
| `rerun_checks` | Run a failed check again. A pull request's runs once per task, and again after a person retries it. The base's runs on its newest commit only, so old code isn't deployed | Once per task; on the base, policy, by run attempts. 0 turns it and `start_checks` off |
| `start_checks` | Start a stopped check again | Once per commit; `rerun_checks` at 0 turns it off |
| `restart_checks` | Close and reopen a pull request whose required checks never started, or whose base has a workflow change its branch lacks | Policy, per head commit |

**Stuck tasks.** The Task Manager logs a stuck task once (`supervisor/stops.py`): one it sets aside, or one it
hands to a person in a stuck situation. The line's template holds the situation it stopped in. A stop is the task's
own state, so the line is INFO with no problem mark, and System health never lists it. The next planning run for a
repo gets that repo's stops of the last two weeks, as data between random markers (`planner/stuck_causes.py`).

**A task that loosens a guard.** The planning run asks about a task that removes or loosens a check, a limit or a
review: a gap that starts `Loosens a guard:` (`plans.GUARD_GAP`). While one is open the plan offers no approval at
any autonomy, YOLO too, the approve route refuses it, and Needs you shows Answer the plan's question. Fine as
planned is do it as asked; a choice plans again with that answer, and the replan route records it as that person's
dismissal of the question. Both are on the plan's record. The question is checked before the planner's fix and the
plan review, and `plans.save` carries an open one into each new version, so no fix or revision answers it.

**What a budget hold names.** A budget hold's reason names what the next run is for, such as "a fix for what the
security review found (fix run 3)". A running task that holds shows what it waits for and who acts
(`src/meta_harness/shown.py`, served as `shown`): Muxxy is raising its budget, Waits for more budget, You can dismiss findings, A
person is reviewing, Waits for a person's approval, or Waiting for a free task sandbox. Whether it is yours comes from Needs you.

**The budget hold while a raise is coming.** One rule, `raise_limit.will_raise`, says whether `raise_limit` will raise a
held task's limit. The remedy and the Task Manager's rules use it, so they cannot disagree. It is true when the hold is
for the task's own limit, the task policy gives `raise_limit` tries, the raise is within its bounds, a try is left at
every level, the task is not stopping and its goal is not canceled. A raise goes to twice the task's limit, or to
what the goal's budget and `max_task_usd` leave room for, and never under what the next run needs. The Task API serves
`for_page` as `budget_request.manager`. While `raising` is true, the console's budget hold hides its raise buttons and
the field, and says the Task Manager is raising the limit. Pause, Cancel and End the task still show. If the hold is
older than 2 minutes with no raise, `raising` is false and the buttons come back with the reason. Before the remedy
raises, it reads the task again and does nothing if the owner answered or the Task API refuses with 409, so a raise the
owner presses as the remedy runs raises the limit once.

**A failed task while a retry is coming.** One rule, `rules.retry_coming`, says whether the Task Manager is about to
retry a failed task: the `retry` remedy is on, the task has tries left, its wait has passed and it failed on the
system's side within 24 hours. The Task API serves the result as `retry` (`coming`, `says`, `until`, `reason`). The
console does not work the rule out from the task's fields. While `coming` is true, the task's actions
(`console/src/features/tasks/TaskActions.tsx`) hide Retry and show `says`, "The Task Manager is retrying this task."
After `until`, 2 minutes after the retry came due, `coming` is false and Retry comes back with `reason`. The console
reads the task once then, as it does at the end of a hold the Task Manager was to raise. With the remedy off, Retry always shows. Pause, Cancel and
the steps only the owner can take always show.

## REST API

People, the [console](#console) and Muxxy's services use one REST API. The edge checks a user's session and role, then
forwards the request with its service key. The receiving service checks the key and limits what the user can see.

- **Keys:** every service path except `/health` needs a bearer key. Settings hold `label:key` pairs, and a bad entry
  stops the service.
  - `MH_SERVICE_KEYS`: all four services. Full access, unless the request is for a user.
  - `MH_OPERATOR_KEYS`: planner and scheduler. Every user's data.
  - `MH_TASK_API_KEYS`: task service. Only the caller's own tasks.
- **Users:** the edge sets `X-MH-Actor` and `X-MH-Role`, and ignores the browser's values. A service calling the task
  or event service for a user must send `X-MH-For`. A request with a role is the edge's, for its actor. One with no
  role is for its `X-MH-For` user. With neither, a service acting under its own name (`owners.SERVICE_ACTORS`, such
  as `supervisor`) reads every user's rows, and any other actor is held to their own goals. The
  service sends `X-MH-For-Admin` for an admin, and `X-MH-For-Role` for a role the admin flag cannot say, a Muxxy
  dev. A service reads the role, or the admin flag when a service sent no role. It sends `X-MH-For-Reading` only
  while the user's own request reads widely (`inbound.reads_every_goal`). Use `owners.py` to build the headers. The
  task service refuses a retry, start-over or merge from a service under its own name: those are a person's, and a
  service has `/drive`. The
  planner reads `X-MH-Role` with `X-MH-Actor` on every edge request, so an admin's Needs you lists the services'
  defaulted settings, and says so when it cannot read them.
- **What users see:** their own goals, those goals' tasks and data, and events that name them as owner. They also
  see the goals their role reads ([Users](#users)), with those goals' tasks, events and costs. A goal they may not
  read returns 404. Through the task and event services, admins also see tasks and events that belong to no goal or
  user. `may_read`, `goal_clause` and `event_clause` in `owners.py` say so, and every list follows from them.
- **What a sysadmin reads:** every user's goal, with its tasks, events and spend, while their request reads widely
  (`inbound.reads_every_goal`, `Work.reading`, `access_levels.WHILE_READING`). It does when it only reads (`GET`,
  `HEAD` or `OPTIONS`) and is about one goal, task or run (its path or query names `goal_id`, `task_id` or
  `run_id`), or lists every goal's work (`@inbound.lists_every_goal`: `GET /v1/goals`, `GET /v1/activity`,
  `GET /v1/activity/merged` and `GET /v1/costs/scale/servers`). A service's request reads widely when the user's
  request it serves did (`X-MH-For-Reading`). Every other list holds the goals their role
  reads without it: the Tasks page, Search, costs, needs, the Overview and the console's stream of
  changes. So a goal's page, its Work tab and a task's page read any user's, and only the Goals page, the Repos page's
  Activity tab and Servers on the Scale and cost page list another user's work. Any other request, and Talk with
  Muxxy, is a change: another user's goal is none of the sysadmin's there, and answers 404. What is one person's own
  stays theirs: their keys, settings, GitHub connection, Talk lines and
  Overview report. A goal's needs are those of whoever may change it (`needs.for_reader`), and a read writes nothing
  on the reader's keys for a goal they may not change: no update, narrative, next step or plan collecting. Another
  user's goal page gets no live updates, since the stream is the sysadmin's own; it shows what it read when opened.
- **Duplicates:** `(caller, external_ref)` is unique, so submitting a task again doesn't create another. If a service
  resubmits a canceled or failed task, the task is renewed. A coding task the kill switch stopped is never renewed for
  the same goal.
- **Spending:** a renewal or an operator's retry, merge or start-over counts the task's spend from zero. The Task
  Manager's actions keep it, its start-over included. Draft, title and enrich routes can spend before a goal
  is saved. A `max_usd` above the task ceiling returns 422.
- **Task API callers** can use only registered or allowed local repos, and can't set `goal_id`.
- **Errors:** after a 502, a change may have been made. [Retrying failures](#retrying-failures) says what to repeat.

Each source file lists its routes. A new path prefix also needs an entry in `ROUTES` (`edge/app.py`).

| Service | Source | Who may call it |
|---|---|---|
| Task service | `tasks/service.py` | Services, Task API callers and users. Users can't submit tasks |
| Planner | `planner/service.py` and the modules it registers | Services, operator keys and users, each user held to the access table |
| Configuration, in the planner | `config/api.py` | Every user reads most kinds, the lists a form picks from, and `GET /v1/display`. Admins and operator keys change them |
| Costs, in the planner | `costs/api.py` | Users see their own model costs. Admins see everything |
| Scheduler | `scheduler/service.py` | Users may read the kill switch. Admins and operator keys may change it. The worker records sandbox slots |
| Event service | `events/service.py` | Services may append. Users may only read |
| Edge | `edge/app.py` | Users, held to the access table. Sign-in needs no session |

## Data model

Muxxy keeps its state in one [Postgres](#postgres) database. Each package has a schema of the same name. All
services use one database user, so the database doesn't enforce ownership.

| Schema | Data |
|---|---|
| `planner` | Goals, issues, plans, reports, users, settings, key IDs and GitHub connections |
| `tasks` | Tasks, messages and approvals |
| `scheduler`, `supervisor` | Locks, the kill switch, holds, sandbox slots and each minute's demand; task responsibility and remedies |
| `run_service` | Runs, routing, reserved budget and base checks |
| `config`, `costs`, `events` | Configuration versions; daily costs; events and their schemas |

**Rule for new code:** only the owner writes its tables. Other code uses the owner's API, events or module. Don't add
direct writes to another package's tables, or joins between schemas. Existing exceptions:

- `owners.py` and the event store read goals or tasks to limit access. `acting.py` also reads both, reads GitHub
  connections or marks them broken, and writes `planner.goal.acts_as`. `overrides.py` reads user settings.
- The run service reads and writes `tasks.security_review`. It uses owner modules for workflow approvals, a Muxxy
  dev's approvals and pushes (`tasks/approvals.py`, `tasks/pushes.py`), their trust record and rerun remedies.
- `planner/change_authors.py` reads a task with its approval. The task service uses it, and `planner/trust.py`, to say
  whose change waits and to keep a decision on it.
- The task service reads `supervisor.standing` and `scheduler.task_hold`. The scheduler reads
  `run_service.goal_grant`.
- The supervisor reads the scheduler's locks, and planner data through its store.
- The planner uses owner modules for supervisor records, `auto_split` remedies and base repairs.
  `planner/sysadmin.py` reads other schemas directly. `trackers/own.py` stores Muxxy's tracker in the `planner`
  schema.
- Services read configuration through its store, which can save a first version.

Migrations describe the columns: `src/meta_harness/<package>/migrations/NNNN_<what>.sql`.

**Connections and row rules.** Every connection comes from `db.session(work)` or a service's `db.pool` (`db.py`).
Each says who is asking in session settings: `muxxy.for_user`, their role in `muxxy.role`, `muxxy.admin` for
code from before the role, and `muxxy.reading` when the work reads widely. It also says Muxxy's own repo in
`muxxy.own_repo`. Each works as the role
`muxxy_app`. The tables' owner is a superuser in production, and Postgres applies no row rule to one. `mh migrate`
works as the owner (`db.as_owner`). After each run it makes the role, grants it every schema's tables and sets the
row rules (`row_rules.py`). The rules mirror `owners.py`: a user reads their own goals and the goals their role
reads ([Users](#users)), and a sysadmin every goal while their work reads widely. A table that names a goal or a
task shows the rows of the goals and tasks its reader may see. A table of what a goal spent or may spend
(`SPEND_BY_GOAL`) shows only the goals whose spend its reader sees. The spend limits count every user's model calls, so
`spend.Ledger` reads `planner.model_spend` as the deployment, whoever's work asks. The cost harvest does too. A
table whose rows belong to one person (`BY_OWNER`), such as what Muxxy understood in their conversations or their
notices, shows each person only their own, an admin included. Work that names nobody reads every row. An admin page that counts every user's work, such as the sysadmin's counts,
System health or an admin's costs, reads as `Work.for_deployment`. A person's save that must look at every user's
rows does so in one step of its own transaction (`db.step_as`), then reads as that person again. The rules hold reads only, because a rule on
writes would refuse an insert that reads back a row its writer may not read. An update or delete that names its rows,
and a write that returns its row, are held to the read rule. So a sysadmin's change finds no row of another user's
goal, and a line of what Muxxy understood is written only under its own person. Events have no rule: their store holds
them to `owners.event_clause`. `tests/test_db_session.py` fails code that opens a connection another way, and checks
the rules.

## Observability

Events and logs show what Muxxy did, its spending and what failed. The [event service](#event-service) stores events.
Muxxy retries temporary failures before it reports them.

### Retrying failures

Build every HTTP client with `retrying.transport()` or `retrying.async_transport()` (`src/meta_harness/retrying.py`).
`tests/test_retrying.py` checks this. Never report a temporary failure after one try.

- **Always safe to repeat:** a request that never arrived, a 429, a 503, or a 403 that says when to try again.
- **Possibly done already:** a read timeout, lost reply, 408, 425, 500, 502 or 504. Repeat only GET, HEAD, OPTIONS,
  PUT, DELETE or a POST marked `safe`. A safe POST only reads, or has its own ID.
- **Limits:** the default is five tries in 45 seconds. `retrying.py` has the other policies.
- **Logs:** a retry logs a warning, and a final failure logs an error. Never log a query string.
- **Outages:** each final failure, and each answer after one, is counted for the outside system its host belongs to
  (`outside.observe_url`). [Who acts on a task](#who-acts-on-a-task) says when that makes the system down.
- **WebSockets:** `Remote.socket` (`src/meta_harness/remote.py`) opens one to another system, and no other module
  imports a WebSocket client. Its handshake is a GET through the same retry transport, so it is signed, retried,
  logged and counted as any call. An open socket is never retried. A lost one raises `Unreachable`, and one the
  system closes with any code but 1000 raises `Refused` with that code.

### Events

Use `events/client.py`. Only the event service imports `events/store.py`.

- **Schemas:** register every event type in `events/types.py` before you use it. Never change a merged schema. Add a
  new `schema_version`, and keep the old one for stored events. Put both in `tests/events/registered_schemas.json`. CI
  refuses changed or missing schemas, and the service won't start if a registered one changed. The service refuses a
  whole batch if one event is invalid. Never retry that batch.
- **Duplicates:** an `event_id` is stored once. Use `stable_event_id` if the same fact can be recorded twice.
- **Required events:** `append` raises an error if an event isn't stored. `run_prompt` must be stored before
  `run_harness` starts. `attempt_finished` must be stored before its reserved budget is released, because goal spend
  is counted from it.
- **Other events:** `emit` queues them in memory, so they can be lost.
- **Reading:** `tail` can miss an event if it has read more than 1,000 positions past it when the event commits. It
  can repeat events after a reconnect. Use `event_id` to remove duplicates, and `events/pages.py` for totals.
- **Following:** `following.start` gives a service its one follower, in every copy of the service. The follower asks
  only for the types that something in the service wants, and hands each event out once, to the kept answers and to
  the passes. After a lost connection it starts 1,000 positions back, so it hears an event that committed late. A
  connection that sends nothing for 15 seconds is lost: the stream sends a line at least every 5 seconds.
- **An open stream reads the log only for news:** it reads as it opens and each time an append commits, through any
  copy of the event service, which Postgres tells every copy (`CommitSignal`). It also reads once the connection that
  hears of commits is back after a loss. Each read first checks that its user still has access. A change of a user's
  role or access is an event too, so it wakes every stream, and the stream of a user who lost access closes.
- **An event's goal:** `GET /v1/events/tail?goals=true` adds `goal_id` to each event, from its tags, its payload or its
  task, and null when it names none. The stream also starts by saying the position it starts from.
- **Reading each event once:** a reader that keeps a record of each event keeps its own place in the log and reads
  only events at least a minute old. An event can commit after a later position was read, and a place kept by
  position would skip it. System health's two readers share this (`health/reading.py`).
- **Audit:** the service that receives an action records who took it. For an operator's decision, that's the operator.

#### Announced changes

Pages and background passes act on a few stored fields, and they read one again when an event says it changed. So each
write of one of these fields records one of the field's events. `events/announced.py` (`FIELDS`) declares each field,
its events and the functions that may write it:

| Field | Its events |
|---|---|
| `planner.issue_link`: `state`, `dropped`, `goal_id` | `issue_closed`, `issue_dropped`, `issue_added`, `issue_joined`, `issue_reopened` |
| `planner.issue_link`: `held_kind`, `held_cause` | `issue_held`, `issue_released` |
| `planner.goal`: `status` | `goal_changed`, `goal_met` |
| `tasks.task`: `status` | `task_status_changed` |

- **Holds and reopens:** `issue_held` names the kind of hold, and its cause when a plan's problem holds the issue. It is
  sent when an issue is held and when another kind or cause takes over. `issue_released` says a hold ended, with the
  reason the issue was held. `issue_reopened` says a closed issue is open again in its goal.
- **How a write sends its event:** a function that writes an issue's link takes `changed`, a list. It adds what the
  link was and what it is now (`planner/link_changes.py`, `noting`), and adds nothing when the link stays the same.
  Its caller hands the list to `link_changes.record` once the write is saved. `record` alone decides which event says
  which change.
- **Writes with no event:** `tests/events/test_announced.py` reads the source. It fails a function that writes one of
  these fields and is not declared, and a caller that drops `changed`. A writer or caller whose change another event
  says is listed there with that event. The lists only get shorter.

#### What each change tells

A part of Muxxy that depends on a change says so in one place for its kind: a page in `CHANGES` (`events/types.py`), a
pass in the `on` of its `passes.on` or `passes.every`, and a person in `planner/needs.py`, `informs.BUILDERS` or
`notices.KINDS`.
`signals.table()` (`src/meta_harness/signals.py`) reads those declarations and builds this table. An event wakes each
pass named here, unless the row says the pass finds the change at its next timer turn. A row that says "On" before a
pass names the events of the row that wake it. A pass may name only some events of a type (`passes.On`): the goal turn
and the Task Manager wake for a goal change that changes its status. An event that only changes what a page shows, such as `finding_worded`, is in
`CHANGES` alone. `tests/test_signals.py` fails when the table is out of date, and
`uv run python -m meta_harness.signals` writes it again.

<!-- signals.table() begins: write it again with `uv run python -m meta_harness.signals` -->

| The change | Its events | What Muxxy does next | Who is told |
|---|---|---|---|
| A goal starts | `goal_created` | The user activity pass looks again. | Nobody. |
| A document review ends | `document_review_finished` | The user activity pass looks again. | Nobody. |
| A task is created, routed or restarted | `task_created`, `task_routed`, `task_restarted` | On `task_created`, the scheduler starts the new task, or says what it waits for. The user activity pass looks again. | Nobody. |
| A run, an attempt or a writing check ends | `run_finished`, `attempt_finished`, `writing_checked` | The user activity pass looks again. | Nobody. |
| Muxxy creates a pull request, links one to a task or starts its checks again | `pull_request_created`, `pull_request_opened`, `pull_request_checks_restarted` | On `pull_request_opened`, the scheduler keeps the files of the pull request from other tasks. The user activity pass looks again. | Nobody. |
| A user is invited | `user_invited` | The user activity pass looks again. | Nobody. |
| User activity changes | `user_activity_changed` | The sysadmin's Overview reads the counts again. | Nobody. |
| A task changes status | `task_status_changed` | The goal turn closes a closed task's issue, queues the tasks that waited on it and meets a goal with nothing left. The Task Manager gives a failed task its next step. The scheduler starts a queued task, and those that waited for what an ended one held. The user activity pass looks again. | The goal's owner, in Needs you. |
| The Task Manager starts a task again whose run was lost | `task_recovered` | The scheduler starts the task again. | Nobody. |
| A person cancels a running task, writes to it or answers what it asked | `task_cancel_requested`, `operator_message`, `attempt_chosen`, `budget_decision`, `finding_dismissed`, `review_proceeded`, `operator_review_claimed`, `operator_review_released`, `operator_review_submitted`, `workflow_change_approved` | The scheduler hands it to the task's run. | Nobody. |
| A task's run asks for a task sandbox | `sandbox_slot_asked` | The scheduler gives it one on the server with the most room, or keeps its turn. | Nobody. |
| A task sandbox ends, or a server has room again | `sandbox_slot_freed` | The scheduler gives the place to the run or task that waited longest. | Nobody. |
| How many task sandboxes run or are waited for changes | `sandboxes_changed` | The look at the servers reads each server's disk, and asks each added one what it still holds. The server plan checks whether the work needs more or fewer servers. | Nobody. |
| A run that ended gives back what it set aside of its goal's budget | `goal_grant_returned` | The scheduler starts the goal's tasks that waited for it. | Nobody. |
| The Task Manager decides who has a task | `task_standing` | Nothing. | The goal's owner, in Needs you. |
| A task stops, with no step left that Muxxy takes by itself | `task_stopped` | Nothing. | Every sysadmin but the goal's owner, in the Inbox. |
| A person presses a step on a stopped task, its issue is being split, or its error is fixed | `task_stop_changed` | The Task Manager looks at the task again. | The goal's owner, in Needs you. |
| A pull request merges or closes | `pull_request_merged`, `pull_request_closed` | The Task Manager looks at the task, and at those that waited on the merge. On `pull_request_merged`, the milestones pass adds the owner's notice when it is their first merge. The user activity pass looks again. At its next timer turn, the goal turn files the follow-ups of a merge. | The goal's owner, in Needs you. The goal's owner, once, for their first merged pull request. |
| The checks of a merge commit end | `merge_checks` | The shipped version pass looks for the release the merge shipped in, and again every five minutes until it finds one or a day has passed. | Nobody. |
| The checks of a base branch ran | `base_check_ran` | The goal turn files the fix for a branch that fails, or removes one no longer needed. The Task Manager moves the tasks that waited on the branch. | Nobody. |
| An issue joins or leaves a goal, closes or reopens | `issue_closed`, `issue_dropped`, `issue_added`, `issue_joined`, `issue_reopened` | On `issue_closed`, `issue_dropped`, `issue_added`, `issue_reopened`, the goal turn takes in a new issue, frees the issues and tasks that waited on it and meets a goal with nothing left. On `issue_closed`, `issue_dropped`, `issue_added`, the Task Manager looks at the issue's task, and at those that waited on the issue. | The goal's owner, in Needs you. |
| An issue is held, or its hold ends | `issue_released`, `issue_held` | On `issue_released`, the goal turn goes on with the issue and frees the issues that waited on it. | The goal's owner, in Needs you. |
| An issue is split into parts, or its split is undone | `issue_split`, `issue_split_undone` | The Task Manager looks at the issue's stopped task. | The goal's owner, in Needs you. |
| A goal changes or is met | `goal_changed`, `goal_met` | The goal turn starts a goal that waited on it. On `goal_changed`, the Task Manager holds or moves its tasks. The scheduler starts or holds its queued tasks. On `goal_met`, the milestones pass adds the owner's notice when it is their first goal met. The user activity pass looks again. | The goal's owner, in Needs you. The goal's owner, once, for their first goal met. The goal's owner, when a sysadmin stopped it. |
| A goal starts or stops watching a label | `goal_watch_set` | The label watch looks for the label's new issues. The user activity pass looks again. | The goal's owner, in Needs you. |
| A plan is written, reviewed or approved | `plan_updated`, `plan_review_finished`, `plan_approved` | An approval makes the plan's tasks in the same request. | The goal's owner, in Needs you. |
| A change to Muxxy waits for approval, is approved or is sent back | `approval_waits`, `approval_given`, `approval_sent_back` | An answer moves the change in the same request. | Whoever may approve it, or its author once it is sent back, in Needs you. |
| A sysadmin saves the configuration | `config_changed` | The tracker sign-in check tries Muxxy's sign-in to each issue tracker, when the save was of the trackers. The label watch looks for new issues at the pace now set. The Task Manager decides each open task by what was saved. The scheduler starts as many tasks as the settings now allow. The server plan checks whether the work needs more or fewer servers. The health check looks again. The permission check looks again. | Each person with a goal underway that ran on a model the save replaced. |
| A service reports the settings it uses | `settings_checked` | The permission check checks which settings still need a change. | Nobody. |
| The gateway's model list changes | `model_catalog_changed` | The planner checks the models in use against the new list. | Nobody. |
| A provider plans to withdraw a model in use, the date passes or the provider withdraws it | `model_standing_changed` | Nothing. | Every sysadmin once the model stops working or has 30 days or fewer left, in Needs you. Every sysadmin, in the Inbox. |
| The kill switch goes on or off, or a deploy ends | `kill_switch_changed` | The Task Manager looks at each open task again. The scheduler stops the running tasks, or starts queued ones again. | Nobody. |
| A user's role changes, or their access ends | `user_role_changed`, `user_deprovisioned` | The pass for former Muxxy devs ends what a former dev has open on Muxxy's own repo. On `user_role_changed`, the Task Manager looks at the stopped tasks that wait for the user's new role. The user activity pass looks again. | Nobody. |
| A user adds or removes a key or a GitHub connection | `user_key_set`, `user_key_removed`, `github_connected`, `github_disconnected` | On `user_key_set`, `github_connected`, the Task Manager looks at the stopped tasks that wait for the user's key or connection. | The user, in Needs you. |
| A user signs in for the first time | `user_first_sign_in` | Nothing. | Every sysadmin, in the Inbox. |
| A Muxxy dev's trust level changes | `trust_level_changed` | Nothing. | The dev, in Needs you. The dev, once, when they are first trusted. |
| A system outside Muxxy goes down or comes back | `outside_observed` | The Task Manager goes on with the tasks that waited on the system. The scheduler holds queued tasks while a system they need is down, and starts them once it is back. The look at the servers records whether task sandboxes start on the main server. | Nobody. |
| Muxxy logs an error or a warning | `service_problem` | The problem reader reads the log, then reads it again once the newest events have settled. System health keeps it as a problem at its next look. | Every sysadmin when the problem needs a decision, in Needs you. |
| System health files an issue | `health_issue_filed` | The health brief tells every console when the count of Muxxy's problems, or how far a fix is, changed. | Every sysadmin, in the Inbox, when nobody asked for the issue. |
| A deploy starts or ends | `deploy_window` | System health keeps the deploy at its next look. | Nobody. |
| What System health knows changes | `health_evidence_changed` | The health check reassesses the next step, and looks again when a time it waits for comes. The release check confirms which fixes a new release still contains. | Nobody. |
| A problem changes or its code check finishes | `health_problem_changed`, `health_problem_checked` | The health check reassesses the next step. On `health_problem_changed`, the permission check asks GitHub for the App's permissions while a missing one is open. On `health_problem_changed`, the scheduler starts a repair that System health now lets start. The health brief tells every console when the count of Muxxy's problems, or how far a fix is, changed. | Nobody. |
| A fault blocks a task or the task can continue | `task_impact_changed` | The task impact check asks the task service which tasks are still blocked. | Nobody. |
| A server stops or is removed, and a run on it starts again on another | `run_moved` | What the run left there is removed once the server answers again. | Nobody. |
| Servers are added or removed | `machine_size_changed` | The look at the servers records the main server's machine type. | Every sysadmin, in Needs you. Every sysadmin, in the Inbox, when Muxxy added or removed a server by itself. |
| How many servers the work needs changes, or what adding or removing them waits for | `vm_size_planned` | The server plan looks again while a deploy adds or removes servers. | Every sysadmin when they have to decide, in Needs you. |
| A server starts, stops answering, is ready again or is gone | `server_state_changed` | The server plan records a server that is ready or gone, and asks for another in the place of one that stays down. The scheduler starts runs on a server that is ready, and those a stopped one held on another. The look at the servers asks a new server whether it is ready. | Nobody. |
| Something changes outside Muxxy, or time passes | None | These passes run only when an event or a time in their records wakes them: the server plan, the scheduler, the health brief, the health check, the permission check, the release check, the problem reader, the task impact check, the milestones pass, the look at the servers, the shipped version pass, the user activity pass, the pass for former Muxxy devs. Every other pass also has a timer. These have nothing else: cost harvest, following events, health indicators, health traffic, live health, model catalog, needs watch, outside watch, repo lessons, run-folders, systemd watchdog. | Whoever hears of the change it leads to. |

<!-- signals.table() ends -->

### Background work

`passes.py` runs all work that no caller waits for. `passes.on` and `passes.every` start a service's repeating pass,
and `passes.once` starts work behind a request.

Muxxy does work when something changed, so a repeating pass starts with `passes.on` and names the event types that wake
it. A pass on a timer (`passes.every`) is the exception. It names the events that wake it sooner (`on`), or says why no
event can (`why`). A call with neither or both raises an error. `tests/test_passes.py` lists each pass on a timer
(`ON_A_TIMER`), and fails one that is not on the list. A pass that reads a tracker keeps its timer, since a tracker
sends Muxxy no event.

- **A pass with no timer:** it looks at everything once as its service starts. After that, it runs for the events it
  named. It looks at everything again in four cases:
  - **A time in its records falls due.** The pass gives the seconds until then (`wait`), which is asked after each turn.
  - **A turn failed, or a part of one did.** The wait is 30 seconds, and doubles with each failure up to 15 minutes. It
    starts over once a look at everything works.
  - **Its copy takes the lead.** Events did not wake it while another copy led.
  - **The service hears the event log for the first time.** An event from before then woke nothing.
- **A pass needs the follower:** `passes.on` raises an error in a process that does not follow the event log
  (`following.start`), since nothing would wake the pass there. The planner and the task service follow it.
- **The timer:** a pass with one runs when its service starts, and again a set time after its last timer turn ended. A
  turn that an event started never makes that later. The pass reads its pace again after such a turn, so a pace that got
  shorter holds from then.
- **A wake:** an event of a type in `on` starts a turn at once, or once the running turn ends. Such turns start at
  least 10 seconds apart, so ten events make one turn. The turn gets a `Woken`, which holds the goals, tasks, issues
  and repos the events named. `everything` is true for a timer's turn and for an event that names none of these.
  `by_timer` tells the two apart.
- **Beside the timer's turn:** a pass that says `beside_timer` runs an event's turn while its timer's turn runs, so a
  change never waits for a long timer's turn to end. The timer's turn starts when it is due, whatever event's turn
  runs. Two timer's turns still never overlap, and neither do two events' turns. The timer's turn then leaves a wake
  to the event's turn, and its next turn is due from when it ended. The planner's sweep says so, and each of its steps holds the goal it works on.
- **A turn for each goal:** a pass that says `per_goal` keeps a line of waiting events for each goal an event names,
  and one more for the events that name no goal. A line has one woken turn at a time, and its turns start at least 10
  seconds apart. The turns of up to four lines run at once (`WOKEN_AT_ONCE`), beside the timer's turn, and a line
  that waits for room starts when a turn ends, the one that has waited longest first. An event that a woken turn
  recorded wakes another line once that turn has ended, as every wake waited for the running turn when the pass had
  one line. What the timer's turn records wakes a line at once, since that turn comes back to every goal itself. A
  woken turn gives another goal a turn in its own line with `passes.hand_on`, which says no to the timer's turn and
  to a pass with one line: those do the goal's work themselves. The planner's sweep says so.
- **A wake for some events of a type:** an entry of `on` can be a `passes.On`, which holds the type and a test of the
  event. `goal_changed` wakes the sweep and the Task Manager only when it says the goal's status changed. The Task
  Manager wakes for an `outside_observed` event only when it says a system went down or came back (`outside.changed`).
- **One copy:** a pass wakes only in the copy that leads its service, unless it runs in every copy (`everywhere`). A
  copy that takes the lead starts with a look at everything, which covers what it did not hear.
- **A pass that wakes itself:** a turn can record an event that wakes its own pass. After five such turns in a row for
  one goal, task, issue or repo, events stop waking the pass for it until the next timer turn. A pass with no timer
  looks at everything 30 seconds later, and waits twice as long each time it is stopped again. One error names the
  pass, the item and the event types. The row ends when an event from elsewhere names the item, or when a turn woken
  for it records no event that names the item and wakes the pass. A timer turn does not end it, so a pass that still wakes itself after one
  stops again at its next event.
- **What each pass did:** `passes.statuses()` counts the turns an event started and those the timer started, and gives
  each pass's `on` or `why`. For a pass with no timer, each look at everything counts with the timer's. The Health
  page's Events part lists the planner's.

### The watchdog

A service can stay up and stop working. The four API services and the worker tell systemd every 30 seconds that their
event loop still turns (`watchdog.py`). systemd ends a service that has sent no message for five minutes and starts it
again. This is systemd's own watchdog, which `WatchdogSec=300` turns on in the service's unit file (`deploy/vm/units`).

- **What the message proves:** the event loop turns, and nothing more. It goes out on the event loop, so a full thread
  pool cannot stop it. A service whose database is down still sends it, since a restart would not help. A pass stuck in a
  thread leaves the loop turning too, and brings no restart.
- **Where it starts:** `cli._served` starts the pass before the service's own startup, and `worker.main` starts it before
  the worker connects to anything. Without the socket systemd names in `NOTIFY_SOCKET`, no pass starts. That is so on a
  laptop, on the edge and for the sandbox agent, whose unit sets no watchdog.
- **The restart:** systemd stops the service at once, with SIGABRT. Python's `faulthandler` then writes where each thread
  was to the journal. The worker's activities do not get the 60 seconds to finish that a deploy gives them.

### Errors and costs

- **Errors:** `problems.py` sends the first error or non-retry warning immediately. It batches repeats from requests and background passes.
  The `health_operation` tag identifies a single request or pass. For a batch, `health_operations` records each occurrence time
  and its operation ID when known. Retries and nested steps share an ID. A final worker failure has its own ID.
  A batch without an operation ID tells the planner when a problem occurred, not how many operations failed.
  In the planner, task service, scheduler and worker, the first record held starts a timer that sends what is held
  a minute later, once. A full batch also goes out at once. On a clean stop, `problems.reporting` sends held
  records after the worker or app finishes and waits up to five seconds for delivery. The app does this before
  Uvicorn re-raises SIGTERM (`cli._served`). The edge sends repeats on the next matching request after a minute.
  It has no timer. A final send from the edge
  can miss records and proves nothing about coverage.
  A service with no problem sends nothing and runs no timer. System health reads that as no problem, since
  [systemd restarts a service that stopped working](#the-watchdog). So what it knows of a service reaches as far as
  the planner has read the event log (`report_feed.coverage`). It is unknown only when the planner could not read the
  log or does not hear the event stream, since then it may have missed a report.
  The reporter leaves out the event client's own lines, since a client that cannot send cannot
  report that. Admins see any settings using fallbacks in `GET /v1/needs`, and the problems on the Health page.
- **Error kinds** (`errors.py`): every error class derives from a kind, by who can fix it. `YoursToFix` (the person
  changes the request) answers 422, or 404 for `NotThere` and 409 for `NotNow`, and is never retried. `YoursToFix` marks
  a `person` problem, which is never sent. `SettingError` (an admin or the user fixes a setting) answers 409, is never
  retried and marks a `setup` problem. `OutsideError` (another system failed) answers 502 and marks an `outside`
  problem. `Fault` (Muxxy is wrong) answers 500 and marks a defect. `errors.answer` turns one into the API's answer, and `run_service/errors_interceptor.py` turns
  one into an activity's `ApplicationError`, keeping the type string recorded histories know. A setting error a
  handler wrapped as an outage or a fault (`raise ... from err`) still decides (`errors.deciding`): the API, the
  activity and System health read the setting, never "try again". A fault a handler wrapped as an outage is still a
  fault: the API answers 500 in the handler's words, and System health shows a defect (`errors.meaning`).
  `tests/test_errors.py` fails a class outside the
  family.
- **A failed activity:** `run_service/errors_interceptor.py` logs each failed attempt once. The line names the
  activity, the workflow id (the task id for RunTask), the try against the retry policy's limit, and the error. An
  attempt Temporal will try again is a warning that says it "will retry", so it is not reported.
  The activity logs a final or non-retryable failure as an error. A family error keeps its own mark.
  System health never reports a person's refusal. When the activity and `RunTask` share a failure ID,
  System health keeps the first report. For errors outside the family, the activity marks a linked outage
  as `outside` and a linked unexpected crash as `defect`. Other failures keep the `work` mark. A canceled activity logs no
  failure. The SDK's own line for the same failure (`temporalio.activity`, "Completing activity as failed") names
  no activity, task or cause, so `problems.SAID_AGAIN` stops `problems.py` from reporting it.
- **System health** (`health/`): version 2 of `service_problem` also says where the
  problem was logged, what its log call says it means (`extra={"problem": "setup"}`) and the tasks and goals it named.
  Version 5 lets that mark say `outside`.
  Version 7 gives each batch a stable `source_id`, a unique `observation_id` and the first and last UTC
  occurrence times. The event client retries with that same ID. The planner records delivery and receipt
  separately in `planner.health_observation` and counts each batch once. It counts earlier records at the
  first occurrence and keeps their task and goal IDs separate from the last record's. A shutdown adds no
  occurrence. Older held batches prove only their `held_since` time, so the planner counts them there.
  A final activity failure gets its own report. Its ID comes from the workflow execution and activity ID.
  The workflow uses the same ID if it logs that failure again. A restart gets a new execution ID.
  The reporter keeps the final attempt number separate from the ID. A task ID in a message alone cannot
  establish that the operation blocked that task.
  `health/scheduled.py` records each check's deadline, result and failure count outside the event stream.
  It covers tracker sign-ins and security alerts. A missed check
  supplies no result. Removing a tracker ends its schedule without erasing past runs.
  `tasks/health_impact.py` records when a fault blocks a task and when work can resume. Only services can
  read `GET /v1/tasks/health-impact`. The read includes blocked tasks even when no report identifies the fault.
  The task service checks the attempt and status revision before it accepts a link to a failed operation.
  The workflow gets the revision from each status write, including a budget hold or a new pull request.
  On a lost reply it checks for the same block at the expected revision before accepting the write.

  **[Freshness checks](specs/system-health-freshness.md#test-the-decisions-alongside-production).**
  Separate passes of the planner collect the evidence: reports, task blocks, releases, permissions and request times.
  One more pass, `health decisions` (`health/service.py`), decides each problem's state from what they stored.
  `health/evidence.py` joins those records with check results and deploy windows.
  `health/policy.py` decides whether each problem is active, worth watching, expired or unknown.
  `health/decisions.py` chooses the next step and who can take it. A high priority alone never asks a person.
  `health/decision_store.py` saves each decision and records changes in the same transaction.
  `health/comparison.py` compares those decisions with the live list. A missing check cannot prove recovery.
  `planner.health_generation.live` starts at `legacy`. Until the switch, the current policy below controls
  the console and all repairs. Comparing the rules cannot notify anyone, pay for a code check or start work.
  Under the new policy, `health/presentation.py` supplies the same decisions to Health, Needs you and goal pages.
  `health/selection.py` checks the whole selection before a command. `health/authorization.py` checks each
  tracker step. `health/dispatch.py` checks the task and attempt again before a repair starts.
  `health/delivery.py` sends the changes at the end of each decisions turn. A failed send runs the pass again, under
  the original event ID. Each recipient gets a stable notice ID.

  **When these passes run.** A feed that stored something new records `health_evidence_changed`, with the feed's name
  (`health/feeds.py`). It stores first and then records the event, which wakes the decisions. A feed that read what it
  already had records nothing.

  - **Time alone:** a problem stays quiet long enough, a dismissal ends, a check is late. Each decisions turn works
    out the earliest such time and keeps it (`health_generation.next_at`), and the pass looks again then. To find
    when a problem has been quiet long enough, `service.aged` asks the decision rules what they say later.
  - **How long a decision stands:** until its evidence changes or its own deadline comes. It reads as Unknown after that
    deadline, until the next turn. Every decision reads as Unknown while the planner does not hear the event stream
    (`Record.current`), and then no command may act on it.
  - **The newest reports:** the reader leaves an event until it is a minute old, and looks again at that time
    (`health_report_reader.left_at`).
  - **Releases:** the release check looks when the sweep stored a deploy or a fix reached production. It asks the code
    host once whether a release contains a fix, since that answer never changes.
  - **What still has a timer:** `health traffic` reads the request times each minute, since Cloud Run sends Muxxy no
    event. `health indicators` sends the gauges to Cloud Monitoring each minute, so their silence shows that the planner
    stopped.
  - **A late pass:** the gauges count the decisions as late while a turn does not end, or once two turns in a row
    failed. A pass with nothing to do is not late.

  **Review and switch.** A signed-in sysadmin previews the change with `GET /v1/sysadmin/health-switch`.
  This read-only preview lists problems, repairs and
  notices, including older names, split issues and items beyond the first Inbox page. The response includes a
  `digest` of the rules, direction and decisions. The following calls use that same path with a suffix:

  - `POST /resolve` takes the `digest`, a repair row's `identity` (its `id`) and the problem's `key`.
    An explicit `null` key means the work is unrelated. Review the new preview after each choice.
  - `POST /approve` takes the `digest` and a new UUID as `run_id`. The same request resumes an interrupted
    preparation. Approval needs current evidence and no unresolved records. There is no waiting period.
  - `POST /apply` takes `run_id`. The same sysadmin must apply the change. Under the switch lock,
    `health/switch.py` checks the evidence and choices again. A change to the reviewed decisions requires another
    preview. The transaction saves repair links and notification receipts, changes the live rules and invalidates
    old commands. Replaying history cannot start work. Only a later failure or a new, valid command can do that.

  For seven days the same preview offers rollback. It needs a new review and run ID. Rollback keeps recent
  choices, repair links and receipts. The planner keeps the review record for 30 days.

  Version 3's signature (24 hex digits) includes the file the log call is in, with the older logger-and-template
  signature (16) as `template_signature`. A row keyed by an older one moves whole to its new signature before each
  ingest (`store.resign`), merging with a row already there; a version 2 event is kept under the signature version
  3 sends for it; a row another file makes for the same template takes the moved row's lasting choices; a call
  naming an older signature acts on the row moved from it (`store.current`). Rolling back past this change files
  duplicates, since the older code keys rows and finds issues by the template signature again: fix forward.
  A call with no values of its own (a library's f-string, as Temporal's) has them in its message, so the signature
  is made from the message with its values replaced (`problems.masked`), the text a filed issue shows. A row
  kept under the signature of the unmasked message moves the same way (`store.resign`). The filing pass leaves a
  high defect last seen before the newest deploy window ended unfiled and unasked about, until it is seen again.
  Each planner pass reads new events once into `planner.health_problem` and `health_sighting`, kept a week, and works
  out each problem's kind (outage, setup, work, defect, deploy) and a defect's priority (`health/rules.py`).
  A problem seen only while a deploy restarted the services is `deploy` (`health/deploys.py`). The VM's update sends
  a `deploy_window` event as it starts and as it ends (`mh deploy window`, `deploy_window` in `services.sh`), which
  the sweep reads into `planner.health_deploy` before the problems. A boot sends both once its services start, with
  the start set to when the boot began. The start and the end carry one id, and an end closes only its own start.
  A window runs from the start to 5 minutes after the end, and lasts 30 minutes at most, or when no end came. A
  `deploy` problem is never a defect, never filed and needs no one, unless its filing or fix failed. A filed problem,
  or one with a fix under way, keeps its kind. A problem whose log call marked it `setup` is never `deploy`: a
  restart cannot cause it and a person fixes it, so its sightings inside a window count as any other and it shows in
  Needs attention while it applies (`own_repo` and `fallback.py` log only as a service starts). The sweep judges a problem also seen outside every window by those
  sightings: the ones inside count nothing, but keep their time, so a problem that goes on for hours still goes on
  across a deploy (`deploys.bridged`). A held batch ends at the last occurrence, not when the reporter sent it.
  Judge the last record at its own time. If there is just one earlier record, its time is known too. When
  several earlier records share an interval that overlaps a restart, keep them in history but exclude their
  count and IDs from priority, the settings preview and verification.
  A fix's 24 quiet hours and a closed issue's follow-up leave the windows out too (`store.seen_after`). A sysadmin's
  chosen kind wins, and the kinds a sysadmin picks from leave out `deploy`.
  The cause decides the kind. Every warning and error log call says what it means (`problems.MARKS`,
  `tests/health/test_marks.py`): `defect` (Muxxy's own code is wrong), `outside` (another system, a sibling service
  included, failed or did not answer), `setup` (a sysadmin fixes a setting), `work` (Muxxy failed at something for
  one task or goal, such as a read of its earlier rounds) or `person` (Muxxy refused a person's request, never
  sent). A task's own state is no problem: a task that stopped stuck, a run that failed or ended with its review
  unresolved, the Task Manager's decision on a task and a budget hold log at INFO with no mark, since the task's
  page and the list of what needs the operator say them (`tests/health/test_marks.py` fails one that is louder).
  An error of the family carries its class's mark, which
  wins over the call's, so one call that catches several kinds marks each for its own; an exception no code caught,
  which a library logs, is a defect. One log line has one mark, since a problem's mark is its newest sighting's.
  A `defect`, `setup` or `work` mark makes that kind, except a `work` mark on a problem that named 10 or more tasks
  or goals in a week, which is a defect. Otherwise an outside system's outage behind it makes it `outage`, and an
  unmarked warning that names a task or goal in every sighting, fewer than 3 different ones in a week, is `work`.
  Another system's failure, and a line that says nothing, is an `outage` while it lasts: Muxxy retries it and waits
  it out. It becomes a `defect` only while it goes on past the lines below, or did in the last day, since then Muxxy's
  handling of it, its retries or its wait, is wrong. How loud a line is (ERROR or WARNING) decides neither its kind
  nor its priority. A defect is high while it happened `high.per_day` times in the last day (20), named
  `high.spread` tasks or goals in the last day (3), or went `high.hours` hours with no hour free of it (6), or while
  a line marked `defect` named a task in the last day, which it stopped. One the setting lines made high falls only
  after a day under all of them, so it never flaps.
  A setup problem names where it is fixed: the `SettingError` the line carries says first
  (`SettingError.fix_at`), then its call, `extra={"problem": "setup", "fix_at": ...}`. Every log call marked
  `setup` names one (`tests/health/test_marks.py`). The place is `config:<kind>` (a console settings page),
  `users` (the console's Users page), `github_app` (the GitHub App's permissions page), `environment:<NAME>` (a
  setting of the deployment's environment, which has no page to open) or an https address outside Muxxy. A missing
  permission of the App names the permissions its call asked for, as `github_app:actions=write`
  (`code_hosts.base.app_place`). A line
  with no place a sysadmin can go is no setup problem. It is marked for what it is: `defect` for a shipped file
  that is missing or a credential that reached text about to be posted, `work` for a goal's own setting. The
  filing of a security alert is one. It has no goal. It uses the default tracker's default project, the one a new
  goal starts with (Jira's `default_project`, bound in `Trackers.for_repo`). If the tracker still finds no project,
  Muxxy is at fault (`planner/security_alerts.py`).
  Version 4 of `service_problem` carries it, the row keeps it in `health_problem.fix_at`, and the card draws one
  button for it, first and recommended (`health/destination.py`). The GitHub App's button opens the App's own
  permissions page, which is under its organization's settings when an organization owns it
  (`github_app.permissions_page`, from `GET /app`, read once an hour). With several Apps it is the page of the
  App whose owner the problem's message names. A place in the environment gets no button.
  The fix button says "File and fix it" while the problem has no issue and "Fix it" once it is filed
  (`store.fix_label`).
  The Health page serves one card for each cause (`health/causes.py`). A setup problem's cause is the place it
  is fixed. For the GitHub App that is the permissions named, whatever the level, so a line that asked to read
  Actions and one that asked to write share a card. An outage's cause is the system that did not answer
  (`outside.classify`). A problem with neither is its own cause and keeps its own card, and so does one that is
  filed or being fixed, which has an issue or a goal of its own. The card is its newest problem, with the counts
  of all of them added up, the tasks and goals any of them named, and each line that logged it under `places`.
  Dismissed problems of a cause share a card apart from the open ones. Code writes the card's title ("The GitHub
  App has no access to Actions") and its remedy: for a permission, the level to grant (the highest any line asked
  for) and where; for a setting, its Configuration page or its name in the environment; for an outage, since when
  the system did not answer and how many tasks and goals met it. The remedy is the problem's next step
  (`store.next_step`), and a model writes no summary for a problem on a cause's card (`store.summarized`). A
  sysadmin may dismiss a setup or outage problem that is only seen (`store.dismissable`). A press on a card
  (dismiss, undo, change kind) acts on every problem on it, in one transaction (`health_api._card`). What needs
  the operator holds one ask for each of Muxxy's own systems, however many lines logged it
  (`actions.for_health`).
  Each sweep decides whether a problem still applies (`rules.applies`), and keeps the answer on its row
  (`health_problem.applies`, `applies_reason`). A problem seen in the last hour applies. After that, a cause
  Muxxy can check applies while the check fails (`health/checks.py`): a permission the GitHub App lacked, against
  what its installation grants now (`GitHubApps.granted`, read at most once in five minutes), and a setting the
  settings check holds, against each service's newest `settings_checked` report. A service sends one as it starts and
  one each time its settings change (`fallback.report`), so its newest stands until it sends another. A settings page's
  place names such a setting, as `config:system_health.assignee`. The `health permissions` pass stores these reports
  (`health/setup_feed.py`). It asks GitHub for the App's permissions only while a problem that names a missing one is
  open: after changes, and every five minutes. While a check cannot be made, the last answer stands. Any
  other outage is over after that hour, and any other problem applies for a day after its last sighting. A
  problem whose fix is under way, waits on its deploy, was verified or came back, and one a sysadmin dismissed,
  is served as it stands (`rules.STANDS`). A problem that no longer applies moves out of All open.
  It stays under Expired and All until its week ends.
  Its card says "No longer applies" and why: what its check found ("The GitHub App has the permission now"), or,
  for one that went quiet, "Not seen since" its last sighting in the reader's own time, which the console writes
  from `last_seen`. It has no buttons (`store.buttons`, `destination.apply`). It needs no sysadmin (`store.attention`),
  makes no ask (`actions.for_health`), and the sweep neither files it nor starts a fix for it (`filing._due`,
  `starting`, which reads its buttons). A press to file it from a page that is out of date is refused with why.
  Problems of one cause that no longer apply share a card apart from the ones that do. A new sighting makes a
  problem apply again. The sweep records `health_problem_changed` each time whether a problem applies changes, with
  the state it is in as both `state` and `from`, so every open page and the list of what needs the operator
  follow.
  The sysadmin's settings for it are the `system_health` configuration kind, and its model is the `health_issue` job.
  A defect moves to suggested while `suggestions` is on. The sysadmin's Health page (`/sysadmin/health`,
  `planner/health_api.py`) lists each problem of the week by kind, opening on those the planner marks as needing
  attention. `health/policy.action` decides what needs a person for both the page (`store.attention`) and Needs you
  (`actions.for_health`). A normal suggestion stays in All open. A sysadmin can still file it. The button and an
  inconclusive check alone ask nothing. A hold on sending an issue for repair still needs a decision at any priority.
  The page offers search and filters over the week. Admins can dismiss a problem or choose its kind and undo either
  choice. Each sweep keeps those choices (`kind_chosen`, `dismissed_*` on the row, locked while a sweep works it out).
  The page's Events part (`GET /v1/sysadmin/health/events`, `health/event_checks.py`) says how Muxxy's own events are
  doing in two lines: whether the planner hears the event stream ([Event service](#event-service)), and whether an
  event was lost in the last day. While the planner does not hear the stream, its line says so and what to check. The
  line for a lost event gives the words of its newest problem and links to that problem's card. Muxxy finds the problem
  by the file that logged it, and a dismissed one counts. The answer has an empty `changes` line and an empty `seconds`
  too: a console loaded before the page dropped them still reads them. Opened, the part lists the planner's passes:
  what wakes each or why no event can, its turns by event and by timer, when it last ran and its last error. No event
  says that a pass ran or that a check found nothing wrong, so the part says when the page read it.
  Filing (`health/filing.py`): File issue on a suggested defect's card (`POST /v1/sysadmin/health/{signature}/file`),
  or, with `file_issues` automatic, the pass after each sweep, files it in the settings' tracker, project and issue
  type (GitHub has none), with their label, through the issue builder ([Filing an issue](#filing-an-issue)):
  once for the problem's signature, so a lost answer from the tracker files no second issue, moved to the pick-up
  status and assigned to their assignee. An open
  issue that already holds the signature, or, filed before version 3, the template signature and the problem's
  file, is linked and commented on instead. The tracker is checked (label, issue
  type) before the `health_issue` job drafts the title and the Problem, Fix and Tests sections; the draft is kept
  on the row until filed, so a retry pays for no other, and a failed draft waits a day (three a day in all).
  An issue says only what is known. The line that logs a failure only reports it, so version 6 of
  `service_problem` adds `frames`: where the exception the record carried was raised, as `file:line in function`,
  the innermost last and at most 8 (`problems.frames`), kept on the row from the newest report that carried one
  (`health_problem.frames`). An exception raised from another is followed to where the first was raised. For such a record the model is given the frames and the code around the innermost
  one in Muxxy's code (`health-issue-exception-input`), and writes the fix from them. For a record with no
  exception nothing shown says why, so the model is asked for a title, the problem and the tests alone
  (`health-issue-no-exception`), and code writes the Fix section (`filing.find_why`): find why it happens,
  starting from the code that calls the logging line. The issue lists the frames under what the services logged,
  and its `Paths:` line names the logging file's directory and that of the innermost frame in Muxxy's code.
  Before the model or the issue sees a log message, credentials, email addresses, addresses other than the code
  host's and the titles of named goals and tasks are taken out, and the issue quotes one message as its template.
  Every text goes through `outbound.prepare` with `Context(redact=True)`. A filed issue is read hourly (daily once
  a read failed) and commented on at most once a day, when the priority changed or a count rose by half, once
  when the problem goes quiet, and once when the sweep gives it another kind (`filing.NOW_CALLED`): the comment
  says what System health calls it now and that it starts no fix on the issue while that holds. Closed as not to be done by a person, with no goal holding it, it dismisses the
  problem for good, and reopened brings it back; any other close keeps the problem filed, and its return reopens
  the issue. An issue that is gone is offered to be filed again. `health_issue_filed` records each filing.
  Suggestions or System health off files nothing.
  Code check (`health/assess.py`): before it files a problem, or opens a closed issue again, System health asks
  the `health_check` job whether the code shows a fault in Muxxy (bug, not_a_bug or unsure). The answer is kept on
  the problem. A kept not_a_bug or unsure answer is checked again when a file it read changed, when the week's count
  grew by half, or when a plan of the Self-healing system goal left the problem's issue out
  (`store.plan_left_out`), whose reason the check then reads. A problem logged again after that leave-out is
  checked again whatever its kept answer, once for each leave-out (`filing.back_from_left_out`, in the sweep).
  A bug rewrites the issue's title and body from the check (`Tracker.rewrite`) and takes the issue back into the goal
  (`planner/take_back.py`, which Add back, `POST /v1/goals/{goal_id}/issues`, uses too), so it is no longer under
  Removed, and records the move (`verifying.record`). Not a bug leaves the issue out, and the Health card says why
  with the check's reason. Unsure changes nothing and keeps the verdict. The limits on failed checks hold.
  When an answer has no known verdict, or leaves a part empty that its verdict needs, `ai.ask` asks again at once. The
  check fails only when the last answer is no better, and its problem is then checked again a day later.
  Summaries (`health/summary.py`): each sweep, the `health_issue` job writes two or three plain sentences on every
  undismissed problem, of any kind (`store.summarized`): what broke and what it affects. Summaries
  go on while filing or System health is off, and a problem that stops qualifying loses its summary. What happens
  next is code's (`store.next_step`), shown under the summary. The input is the same scrubbed, fenced facts as a
  draft, with bare host names taken out. The text goes through `outbound.prepare` and is cut at a sentence to 600
  characters. A pass writes each problem still without one, with at most 100 tried a day (`summary.MOST_PER_DAY`),
  while the job has a model. A call that answered is recorded in
  `planner.health_spend` at its cost, and a sent call that failed counts as one call at no cost. While summaries wait,
  the Health page says why. A summary is rewritten when the priority rose, the kind changed, the problem came back
  after a fix, or its newest message's template changed. `ai.ask` asks again at once for a summary that came
  back empty. The day's limit counts all of that as one call, though each ask is paid for and is under the spend
  limits. A summary that failed is tried again an hour later.
  A filed issue's body opens with the summary and a fixed next step. A summary the issue was not given rides on the
  next comment, at most one a day; when no comment is due, the planner posts it by itself (`summary_told`). A refused
  comment holds that issue's comments for a day.
  A card's buttons come in one fixed order on every card (`health/moves.py`): File and fix it (Fix it once the issue
  is filed), File issue, Dismiss. File issue and Fix it are a defect's alone (`store._buttons`): a filed problem
  the sweep now calls an outage, a setup problem or a task's own keeps its issue and offers neither, and a press
  from a page that is out of date is refused with why (`store.not_a_defect`). The planner fills the one it recommends: a fix for a high defect or a normal one
  seen 4 times in a day; File issue, for a person, for a pattern across tasks, a problem 2 of whose fixes did not
  hold, or a normal defect while Muxxy's fixes rarely hold; Dismiss for one seen less. The card says why, and a
  suggested problem's badge agrees with the filled button: Fix first (a high defect that hit 3 or more tasks in the
  week), Suggested for a fix, Suggested for an issue, or Watching. No button names an amount: what a fix may spend
  is the task policy's goal limit. A pattern across tasks is filed only by a sysadmin's press and never fixed by
  Muxxy. Each card draws its week in six-hour steps with its fix's deploy marked, and one word on its course with
  the rates behind it: New, Rising, Steady, Falling, Quiet, Falling since the fix, or Back after the fix (`health/trend.py`).
  Open logs is a link with the technical details.
  Fix it (`health/fixing.py`, `POST /v1/sysadmin/health/{signature}/fix`) on a filed problem whose issue is open
  starts a sysadmin goal on that issue in the repo Muxxy runs from (`settings.own_repo`), at System health's `level`,
  with the task policy's `max_goal_usd` as its budget in mode `block`. `planner/goals.make` makes it, as it
  makes a goal a person creates, so it starts in `planning` and the planner plans it on its next pass. In one transaction that holds the problem's row, it makes the goal and moves the problem to
  fixing with `goal_id`, `goal_started_at` and `goal_started_by` on the row; then `health_goal_started` records it
  (`by`: the sysadmin, or `auto_start`); a record that fails is logged and the start stands. It is refused, with
  why, while suggestions or System health are off, while the task policy keeps no slot for System health, while as many sysadmin goals are open as
  `system_parallel` allows, for a
  problem the health code itself logged, one not filed, one whose issue is gone or closed, one a goal is already
  fixing, and one whose issue an open goal or a user's goal holds; a sysadmin goal that ended lets the issue go. A
  row offers Fix it only when none of these hold. Each pass moves a fixing problem whose goal met with a merged pull
  request to fix merged, with the newest merge in the goal's repo on the row (`fix_*`), one whose goal ended any other
  way back to filed, with that goal and its status on the row (`goal_ended_*`), and a fix merged problem whose goal
  was opened again back to fixing. When the planner refuses a sysadmin goal's plan because it leaves out every issue
  and adds no task (`plan_pass.empty_health_plan`), it keeps the plan's reason on the problem (`fix_error`) and
  cancels the goal. The next pass moves the problem back to filed with that reason and Fix it, and no need asks for
  Plan again. A person's goal with the same plan keeps asking; it still reads a fixing problem's issue. Verification (`health/verifying.py`) then
  waits for the deploy that holds the merge: the repo's deploy check ending in success on the merge commit or on the
  default branch's newest commit once that holds it, at the time the run completed. With no deploy check, a repo
  Muxxy cannot read, or no word within 3 hours, the merge time stands (`deploy_assumed`) and the row says so; no deploy
  in 7 days files the problem again. 24 hours after the deploy with no sighting, read that far (`health_cursor.
  read_through`, which each ingest moves), the issue moves to done and then hears why once (`verified_commented`),
  unless a person closed it as won't do. A sighting after the deploy, at the time its records were logged, reopens
  the issue with a comment saying when and how often and files the problem again, adding to `regressed_count` unless
  the deploy was assumed, so it never starts on its own and Needs you asks for its Fix it at any priority; an issue a
  person closed as won't do dismisses it for good, and one another goal holds is left alone. A tracker or code host
  refusal for good is kept in `fix_error`, logged once, and after 5 passes the step goes on without it; an outage is
  logged for the outage rules and tried until it ends. A new goal forgets the last fix but keeps `regressed_count`. A
  row is kept past its quiet week while fixing, fix merged or regressed, and a verified one for the week after it was
  verified; a fix merged or regressed one may be dismissed. `health_problem_changed` records each move. With `auto_start` high, each pass
  (`health/starting.py`, after filing) starts a goal on each filed high defect whose row offers Fix it, the one filed
  longest ago first, while the month's spend leaves room under `monthly_budget` for one more goal's budget and
  overage, the model costs' last harvest neither failed nor is over two harvests old, and the kill switch is off and
  the scheduler not draining. The month's spend is, for each sysadmin goal open or changed this UTC month, the larger
  of its harvested costs and what the planner recorded it spent; the System line's other costs; what open goals may
  still spend; and System health's own model calls in `planner.health_spend` (each draft when paid, filed or not, a
  $0.50 margin for a failed draft, the writing pass over a drafted title
  and body, and each summary, a failed one at $0.05). These limits bind automatic starts alone; every start, a sysadmin's Fix it too, holds one advisory lock
  while it counts the open sysadmin goals (one waiting on its plan counts) against `system_parallel`, and an
  automatic start reads its other limits under that lock. A problem that regressed or was filed again after a merged fix that never deployed, was ever dismissed
  (`first_dismissed_at`), whose automatic goal ended with no merged fix (`auto_failed_at`), or that the health code
  logged or is about (its logger, a line under `health/` or `planner/health_api.py`, or a message naming System
  health) never starts on its own. A held start keeps the problem filed with why on its row (`auto_held`); each row
  carries `auto_start` (starts, held with why, or none), which the Health page shows and Needs you asks about. With
  filing automatic too, a suggested high defect says it starts as well, since the sweep files it first: its card
  fills no button and says Muxxy files its issue and starts a fix at its next pass (`store.final`, `moves.rank`). An
  unreadable kill switch or spend holds every start and is logged once per outage. Turning `auto_start` off starts
  nothing new and stops nothing running. A sysadmin goal's budget and
  repo come from the system, and its level changes as any goal's does: `store.update` refuses `max_usd`, `budget_mode`, `budget_overage_percent` and `repos`.
  Needs you (`actions.for_health`) asks whether to file a high defect when filing needs approval or failed.
  With automatic filing on, an inconclusive check alone leaves a suggestion in Watching, even at high priority.
  The planner checks again when the evidence changes (`assess.due_again`). A confirmed bug can then go to the
  Self-healing system goal. An automatic pass takes up to three problems. The next pass takes queued
  work without asking a person. A closed issue that comes back with an inconclusive check still needs a
  decision. An open issue on hold offers Send to the self-healing goal. An optional suggestion cannot hide
  either decision, even when another service logged it more often for the same task. With filing off,
  one `check_health` covers high defects nobody dismissed or filed. Each of Muxxy's own systems with a
  current problem in the last day gets one `check_health`.
  `tests/health/test_marks.py` fails a warning or an error that says nothing of what it means.
- **Sysadmin goals** (`health/goals.py`): only this code makes one, for a kept problem and its issue picked by ref.
  Its owner and creator are `system`, a name the users' store and the edge refuse to any person. Its source is
  `system_health` and the problem's signature, and its page shows that problem's row above the board
  (`health_problem` on the goal's read). The deployment's keys pay for it. Its spend records the operator `system`,
  so it counts toward no user, and User statistics and User activity show it on its own line, System. It takes its repo
  (`settings.own_repo`) and its budget (the task policy's `max_goal_usd`, mode `block`) from the system, and its
  level, tracker, project and assignee from the System health settings, and is refused while they are off. Its level
  is the setting `level` (`ask`, `standard`, `full` or `yolo`), and it merges by itself at the levels any goal does
  (`store.MERGES_ITSELF`). At `full` and `yolo` a workflow-file change goes to another model's security review, as for
  any goal. `store.update` refuses its budget and repo (`SYSADMIN_SET`). Muxxy merges a fix's pull request as soon as
  it is ready, as any goal's. No API key and no caller may be
  named `system`. A list that names the goal holding an issue names a sysadmin goal as `system` to anyone but a
  sysadmin, and the console says "a System health goal" there.
- **Costs:** a run's cost comes from its `attempt_finished` event (`costs/model_source.py`), which holds what the
  [grant counter](#spend) counted. The router's classifier comes from `task_routed`: its `classifier_usd` is a cost of
  the task's goal, under the classifier's model, read by harvests of their own (`ROUTES`, `ROUTE_HOURS`).
- **Costs of Muxxy's own model calls:** `costs/call_source.py` counts each row of `planner.model_spend` ([Spend](#spend))
  once, so a failed try's cost counts too.
  - The event a row names gives the cost its kind and activity. A row that names none takes them from its purpose
    (`KINDS`). A rewrite is always a writing cost, even inside another call. A test fails on a call whose purpose has no
    kind or no activity.
  - The cost belongs to the goal and task the row names, with their repo and user. A call about neither has its own repo,
    and its user is whoever paid for it.
  - The rows count from one moment, kept in `costs.calls_counted_from`. A planner that has run for an hour (`SETTLED`)
    sets it once, ten minutes ahead. A call saved before that moment counts from the event that holds its cost, or else
    from the gateway's cost file (`costs/gateway_source.py`).
- **Cloud costs** come from the billing account's usage cost export in BigQuery (`costs/cloud_source.py`), by billed
  service. The export holds every project on the billing account, so the query keeps the rows whose `project.id` is
  the deployment's own (`MH_PROJECT`). It runs in that project wherever the table or view is, because the VM may run queries
  only there (`vm_runs_queries`). `MH_BILLING_EXPORT_TABLE` names a dataset, in which the harvest finds the export's
  table, or a table or view. It defaults to the deployment's own `billing_export` dataset (`deploy/vm/boot.sh`), and
  the secret of that name overrides it. The cloud source is read hourly, counted from its last successful harvest
  (`costs.harvest.harvested_at`), while the model source keeps the 5-minute harvest. A failed read is tried again at
  the next pass, and an admin's harvest now (`POST /v1/costs/harvest`) reads it at once. A billing account sends its export to one dataset only, so one that already
  exports elsewhere shares a view of the deployment's costs instead (`deploy/README.md`, Cloud costs). A bad value,
  or an export named with no `MH_PROJECT`, stops the planner at startup. While no read of the bill has succeeded,
  the Costs page says why in place of the cloud numbers.
- **Activity:** each model cost row records the job Muxxy was doing (`costs.daily_cost.activity`, and the hourly
  table's), named as the AI models page names its jobs (`costs/activity.py`): a run is coding, a pull request
  review, a plan, or a review or fix of a document; a single call is its event's job (sizing, writing, reporting), or
  its purpose's when it names no event; a writing pass is clean up. A row harvested before the column has none and
  counts as Other.
  `GET /v1/costs` takes `group_by=activity` and an `activity` filter, and `labels` names
  each activity. The Performance page's legend entries are chips that hide or show their series in the chart and
  in Where the money went. The hidden keys are the `hide` parameter of the page's URL, and Show all clears them.
- **Costs by the hour:** the cost store keeps model costs by the hour too (`costs.hourly_cost`). Each source fills
  that table with a harvest of its own position, such as `call_source.HOURS`, and counts the same costs in it as in the
  daily one. The cloud bill has days alone. `GET /v1/costs?bucket=hour` gives AI
  costs by the hour over 7 days at most, and refuses more, or the cloud bill, with what to pick instead. For AI costs
  per day over a month at most, `hourly` gives the line at every hour: what the 24 hours up to each hour's end cost
  (`series.trailing`). The chart draws the Day view's areas through it, so the line moves through the day and meets
  each day's own figure at that day's column. The Hourly button is on for AI over 7 days at most.
- **Kept until the next harvest:** only a harvest writes the cost store, so `GET /v1/costs` and `GET /v1/costs/goals`
  keep each answer, by what was asked and whose costs it shows, until the next harvest or a recorded VM size
  (`kept.Answers`, `kept.py`). The tasks' labels, outcomes and titles (`planner/cost_facts.py`) take seconds to
  gather from the Task API and the event service, so each harvest gathers them once. A request reads that copy,
  and gathers them itself only when no harvest has yet. An answer built while they could not be read is not kept.
- **Kept answers (`kept.py`):** one module keeps what a route is slow to build. An answer is kept by what was asked
  and who may see it, so an answer kept for an admin is never served to a user, nor one user's to another. When
  several ask at once it is built once, and an error is never kept. An answer names the kinds of change that drop
  it (`CHANGES` in `events/types.py`). The service's [follower](#events) hands over each event as it hears it, and
  the answers its kinds name are dropped. While the follower cannot read the stream, everything kept is dropped, and an
  answer that names an event's kind is not served from what is kept until the stream is read again. The
  goal list's costs (`planner/goal_costs.py`) are kept until a run ends (`spend`), and a repo's checks on its
  default branch (`head_checks` in `planner/service.py`) until a check runs on the repo (`repo`) or for 10 minutes
  (30 seconds while one still runs). The cost routes name no event kind: a harvest drops them.
- **Cost pages:** Performance shows the AI cost of the work: every user's to an admin, and their own work's to
  anyone else. The sysadmin's Costs page (`console/src/features/admin/CostsPage.tsx`) shows what Muxxy costs in all,
  every user's AI cost and the cloud bill, picked as All, AI or Cloud. It opens on AI, and the URL keeps a pick of All
  or Cloud. All breaks the total down by cost category; AI
  has Performance's breakdowns and filters; Cloud breaks the bill down by service. Beside the category, a picker of
  the registered users (`GET /v1/admin/users`, `CostUser.tsx`) narrows every figure to the picked users' work
  (`operator=<email>,<email>`), a user who has spent nothing included, with the removed users listed last. With none
  picked it shows all users. The cloud bill belongs to no user, so picked users' costs are AI costs, the picker stands
  in for AI's User filter, and the AI chart's title names whose costs it shows. The URL keeps the pick. A cost
  no person's email names is the sysadmin's or Muxxy's (`payer_of`, `costs/api.py`): a System health goal Muxxy
  starts is owned by `system` and is the sysadmin's; the rest, such as a deploy's smoke task or planning of no goal,
  is Muxxy's own. A breakdown by user, the user filter and the picker show them as Sysadmin and Muxxy. A goal a
  sysadmin starts carries their email, and is theirs. On Performance the User filter's choices (`choices.operator` on `GET /v1/costs`) go to an admin
  only. The Google Cloud page links to the Google Cloud console.
- **Cost comparison:** the Costs page says how much more the range's work would have cost on each other coding
  harness (`GET /v1/costs/harnesses`, `costs/compare.py`, admin only), as a percent and as a running total by day.
  Its section is the last on the page and starts folded. It follows the page's pick. Under AI, Muxxy's cost for a day is its model calls (`source=model`), so it compares
  AI with AI, and the days run to the day asked for. Under All, Muxxy's cost for a day is its model calls and the
  cloud bill. Under Cloud the comparison is hidden, since a harness's cost is AI and seats. A harness runs one model for all the work, so its
  cost for a day is the tokens of the runs that ended that day at its model's prices from ai-api-unified, the
  planner's calls that recorded no tokens at what they cost, and a day's share of its seats. Its seats are the users
  whose work cost something in the range, at least its plan's fewest, at its monthly price over 365/12 days. System
  health's own goals take no seat. A model call's input count holds its cached reads, and its cache writes are
  counted apart; a model with no cache-write price bills those as plain input. Under All, the days end at the last
  full day the cloud bill covers, the day before its newest, since Google Cloud's export goes on adding to its
  newest day. So Muxxy's cost always holds its whole cloud bill. The boxes over the chart pick the harnesses shown,
  and the URL keeps the pick. The run harvest (`costs/run_usage.py`) reads each run's `run_provenance`,
  `model_call` and `run_finished` events into `costs.run_span`, its tier and first and last event times, and
  `costs.run_tokens`, its tokens by model. A run is its run id and its workflow's number, since a task sent back in
  a workflow from before the run numbering patches numbered its runs from 1 again. A run counts once it has ended,
  on the day it ended, as its cost does. The first harvest on a deployment reads a long history, so each harvest
  reads at most `MAX_PAGES` pages and the next one goes on from there.
- **Cost per delivered task:** `GET /v1/costs` gives `delivered`, the tasks with costs in the range whose pull
  request merged, and `per_delivered`, the range's total divided by them. The total holds the work that failed or
  was given up on, so the figure is what a merged change cost. The cost source and kind filters leave the count
  alone, since the cloud bill names no task. Every figure on the cost pages has an "i" that says what it means, and
  each section folds away under its title, which the browser keeps per page. A section marked `folded` starts folded
  until the person opens it.
- **Where each cost figure is heading:** each dollar figure on the cost pages has an arrow and the rate it moves at
  per bucket, red when rising and green when falling (`rates` on `GET /v1/costs`, `series.rates`). The rates come
  from the trend line through the buckets' totals. The total moves by the slope times the buckets, as the range slides
  on by one; the daily average moves by that over the days; the month at the trend moves by the slope times 30 over
  the bucket's days. The cost per delivered task moves at the slope through each bucket's cost per merged task, over
  the buckets with one. Under half a cent either way reads Flat.
  - The arrow is one part, `Rate` in `console/src/components/StatTile.tsx`, which a tile draws from its `rate`. A
    figure counted over days carries it, and a count of right now carries none. Headroom on Scale and cost draws the
    same arrow with green and red turned around, since more headroom is the good way. A rate that would be written as
    zero reads Flat, whatever the figure is counted in.
- **Cost chart views:** the cost chart opens as stacked areas, and the buttons under it switch to stacked bars or a
  table; the browser keeps the pick. The filters name themselves inside their fields, which leaves out a row of labels.
- **Changes of the servers:** both cost charts and the demand chart on Scale and cost draw a line at each change of the
  servers. A change of the added servers counts the servers on both sides: the label reads "2 servers, 19 task
  sandboxes", or "2 servers" on a narrow chart, and hovering or focusing the line shows "1 server, 12 task sandboxes to 2
  servers, 19 task sandboxes". A change of the main server alone names its machine types ("e2-highmem-16, 12 task
  sandboxes"). `costs.machine_size` holds each: when it took effect, the main server's machine
  type, each added server with its machine type and room, and the task sandboxes all of them run (`costs/machine.py`).
  - A change of the main server's machine type stops and starts it. So the planner looks once as it starts: it reads
    the machine type from the metadata server and the run slots from `MH_MAX_SANDBOXES`, and records a size that
    differs from the last. Nobody on the console asked for it, so it names no one. Off the VM the metadata server does
    not answer, and nothing is recorded.
  - The `VM size plan` pass records a change of the added servers, below. An added server counts once it was ready.
  - Each sends `machine_size_changed`, version 3: the servers before and after, who asked (a person, `auto-scaling` or
    nobody), and what they all cost per month before and after, from Machine prices at that moment. When Machine prices
    cannot be read, the change is recorded all the same with no costs.
  - An admin records a change from before this record began with `POST /v1/costs/sizes`, with its time from Google
    Cloud's audit log. `GET /v1/costs` and `GET /v1/costs/harnesses` give the changes in their days as `marks`.
- **Scale and cost:** the sysadmin's Scale and cost page (`console/src/features/admin/ScalePage.tsx`) models what
  Muxxy would cost with each number of added servers, from none to the most the limit on their cost allows
  (`by_servers` on `GET /v1/costs/scale`, `costs/scale.py`). Each number has the task sandboxes all the servers run, what
  they cost per month, and what Muxxy costs per month and per task.
  - The servers, what they run and what they cost come from the one `Fleet` (`costs/fleet.py`) that the rest of the page
    and the planner's pass read. A higher number adds servers of the type a new one gets, and a lower one takes off the
    first to go. `Fleet.most` is the one count of what the limit allows: the slider ends there, and "Up to 2 servers"
    beside the limit says it.
  - A server costs its machine's price per hour times 24 times 30.4, plus its disk (`scale.server_per_month`). The main
    server counts the same way, with the disks it has.
  - A new server's task sandboxes are counted (`capacity.server_room`) from `KERNEL_SHARE` of its machine type's memory,
    the share the kernel reports.
  - Everything else is a daily average over the last 7 full days the bill covers, times 30.4: the AI calls and the bill
    apart from Compute Engine. The bill's Compute Engine cost is the servers there were, after Google's discounts, so the
    price list prices every number alike. Per task is what 7 days cost, divided by the tasks whose pull request merged
    in them.
  - The page marks the number there is now, and Muxxy's pick: how many the work needs, or the most the limit allows when
    that is fewer. While a lowered limit allows fewer servers than there are, the slider ends at the limit, and the tiles
    still compare with the servers there are.
  - Picking a number on the slider or in the rows changes nothing. The page keeps it in its address (`?servers=1`), so a
    link opens it at one. Any other value there opens the page at the servers there are.
  - When Machine prices has no price for a server's machine type, the page names the type in place of the model.
- **What fills the VM:** above the cost model, the same page shows what `GET /v1/costs/scale/now` gives (`vm_use.now`,
  `costs/vm_use.py`): the sandboxes in use of the most that may be alive, what waits for one (each run that asked for a
  slot and has none, and each queued task held for the limit alone) with when the longest wait began, and the tasks in
  flight. It is a read of its own: every task's change makes it out of date, and the cost model, the demand and the changes
  of `GET /v1/costs/scale` are slow to work out. `sandboxes_changed` makes it out of date too, as it does Servers below:
  it says that any user's task got or left a task sandbox. Of `GET /v1/costs/scale` only that and the configuration do,
  which each server that is added, ready or gone changes. The page counts the wait up itself. While the scheduler drains, it says who set the drain, why and until when. One line
  says the most memory a run used of what is kept for it and how many
  sandboxes reached their own limit (`memory`, from `scheduler.sandbox_slot`).
- **Headroom:** the first figure of that row (`costs/headroom.py`, served as `headroom` on `GET /v1/costs/scale`) is the
  share of task sandboxes still free when work wanted the most in the last 7 days. It is the highest demand of those
  days against the most that may be alive now, the limit the count beside it reads. The tile says both: "92%" and
  "Busiest in 7 days: 1 of 12".
  - It reads the days the demand chart draws, so a burst shorter than the rule's minutes leaves it as it was. Work that
    wanted more than fits leaves 0%, and the tile says "15 wanted, 12 fit".
  - The number is red once the room no longer holds the busiest and the spare Muxxy keeps (`sizing.with_spare`, the
    count the servers are sized by), or once none is free.
  - Its arrow is the slope of the line that best fits each day's free share of that day's own room, in percent per day
    (`series.slope`). A day's own room counts there, so an added server shows as headroom that rises. More headroom is
    the good way: a rising arrow is green and a falling one red, the reverse of a cost.
  - With no recorded day among the 7, or no limit to read, the server sends none and the row has no such tile.
- **Servers added and removed** (`ScaleChanges.tsx`, served as `resizes`, `costs/resizes.py`) lists what was asked for
  and each change of the servers in the last 90 days: "Added Server 1", "Removed Server 2" or "Replaced Server 1 with
  Server 3", with who asked and how it went. An ask and the change it led to are one line. A change of the main server's
  machine type keeps its own words. Who asked is a person, so only a reader of the users is told the name
  (`resizes.unnamed`), and the page then says a sysadmin asked. What Muxxy asked for by itself names no person, so every
  viewer is told.
- **Servers:** under those figures, the page shows each server that runs task sandboxes (`ScaleServers.tsx`,
  `GET /v1/costs/scale/servers`, `costs/server_use.py`). A block has the server's name, machine type and state, how many
  of its task sandboxes are in use, one box for each it can run, and what the server costs per month at list price, its
  disks among it. An added server's block has Remove, and Keep it once it is to go.
  - The states are Ready, Starting, Updating, Finishing its tasks, Not answering and Not ready (`servers.shown`). Ready
    follows the rule that gives runs a server (`servers._takes`). A look that failed and a task sandbox that did not
    start keep new runs off a server for a while. Muxxy handles both by itself, so the page shows neither. A server
    whose looks have all failed for a minute reads Not answering. One that is to go reads To be removed once it holds no
    task.
  - Only a reader of the users gets the tasks: one row for each task sandbox in use, what waits for one, and why a
    server is not ready. Others get the blocks and their counts. What waits is in the order the scheduler starts it
    (`admission.fair_order`): the first 50, with how many wait in all.
  - The boxes add up to the sandboxes in use above. A server that is gone keeps its block while a run holds a place on
    it. One transaction reads the places and what waits, so no run is in a box and waiting at once.
  - The page reads it on each change of a task, of the configuration or of the task sandboxes (`sandboxes_changed`).
  - **The look at the servers** (`servers.look`) asks each added server how it is every 15 seconds, for as long as there
    is one: a server that stops tells nobody. It also runs when a server is added and when a run begins or ends. With no
    added server it only reads the main server's disk, when a run begins or ends.
  - After each look the scheduler sends `server_state_changed` for each server whose state is another one than it last
    told (`servers.tell_changes`), and for one that is gone. So does the deploy, which adds and removes them. It wakes
    the pass below, and every open page reads again. A look that finds room on a server sends `sandbox_slot_freed`.
- **How many servers the work needs:** `costs/sizing.py` works it out from each minute's demand
  (`scheduler.demand_minute`), where demand is the sandboxes alive and the work waiting for one:
  - A day's demand is the most sandboxes wanted for 10 minutes in a row: the lowest minute of each such run of minutes,
    and the highest of those. A minute with no row wanted what the last pass before it found. A day is a UTC day, as on every page of costs. Only a
    minute whose slots were sandboxes is read (`by_sandbox`), and a day with none has no record.
  - The slots needed are the highest level reached on 2 of the last 28 days, no two of them next to each other. One
    burst can run past midnight, so it counts once wherever the day ends: of days in a row that reached a level, the
    first, the third and so on count. A day with no record joins no days.
  - The servers hold the slots needed and 15% spare room, rounded up to a whole sandbox (`sizing.with_spare`): 11
    slots needed make 13. So Muxxy adds a server before work has to wait for a sandbox. These numbers are Advanced
    settings under Tasks and runs: `autoscale_minutes`, `autoscale_repeat_days`, `autoscale_days` and
    `autoscale_spare_percent`.
  - The work needs as many added servers as hold that beside the main one (`fleet.Fleet.demand`). It needs fewer than
    there are only once every day read has a record.
  - The rule's settings are read together, in one read (`sizing.rule`, `advanced.values`). When they cannot be read,
    each is its default, so auto-scaling is off for that read.

  The planner's `VM size plan` pass (`costs/autoscale.py`) works this out when a setting, a server, an ask or the task
  sandboxes change, and keeps it in the one row of `costs.size_plan`. What changes with time alone has a time in the
  records (`autoscale.until_due`): a new UTC day, demand that has held for the rule's minutes, a server that has not been
  ready for half an hour, and the end of a failure's notice. While an ask is open or a deploy runs for one, it looks
  every 5 minutes, since the deploy makes and deletes servers on Google Cloud and sends no event. It sends `vm_size_planned` when what the work
  needs, or where adding and removing servers stands (`waits`), changes. The event's `slots_needed` has no spare in it.
  The page draws each day's demand against the task sandboxes the servers had (`ScaleDemand.tsx`), with a line at the
  slots needed with their spare and a day that has no record shaded.
- **Added servers:** Muxxy grows by servers that hold only task sandboxes, beside the main one (Servers that hold only
  task sandboxes, under [Production](#production)). Adding one stops nothing. The main server never changes size by
  itself.
  - **The limit:** the Advanced setting Most to spend on added servers per month (`added_servers_month_usd`, $300 as
    shipped, $0 to $1,500) is a hard cap on all added servers together, at list price: each machine and its disk. One
    place enforces it (`costs/added.py`). Whoever asks for a server, the ask is held to it as it is recorded
    (`restart.ask_servers`), and a deploy checks again before it makes one (`restart.servers_for_deploy`). An ask names
    every added server there may be, and one ask is open at a time, so two asks cannot pass it together. While the limit
    or a price cannot be read, Muxxy adds no server and removes none for its cost. When the servers cost more than the
    limit, whoever added them, Muxxy removes servers until they fit.
  - **A new server** is the machine type in Machine prices with the lowest price for each task sandbox, among those
    that hold 1 to 8, so a server that stops interrupts few runs. Its name has a number no server ever had
    (`restart.next_number`), so a name in a log or a task's Timeline always means one server.
  - **An ask** is a row of `costs.size_ask` with every added server there should be. A new one replaces the open one
    whole. A deploy takes it once the main server runs the commit, which counts a try, so a merge's deploy applies an
    open ask too. It is done when each server in it is ready and every other added one is gone (`restart.met`), and no
    deploy takes it again. The pass then records the change. It fails once three deploys took it, and is an error in
    System health. Muxxy then asks for that change again only when a sysadmin does.
  - **Removing** a server marks it at once: it gets no new run. No deploy takes the ask while a server it removes holds
    a run, so no deploy waits for a run and none stops one. A deploy already under way may take a server down whose ask
    was replaced since. That server is not asked for again until the deploy is over (`restart.being_removed`).
  - **A server not ready for 30 minutes** gets another in its place, at the same cost, with auto-scaling on or off. One
    that a deploy has never got ready is left to its ask's three tries.
  - **How often:** by itself Muxxy starts at most one deploy in 24 hours, for whatever it asks, a replacement among
    them. The time is in the database (`size_ask.self_started_at`), since every deploy restarts the planner. A deploy a
    person starts does not count, except for the ask it was for.
  - **A deploy says when it is over** (`mh deploy servers --over`, `restart.over`), whatever came of it. Until then, or
    for six hours when it could not say so, the page says that a deploy adds or removes the server.
- **Auto-scaling:** with the Advanced setting Auto-scaling (`autoscale`, off as shipped), the pass asks for as many
  servers as the work needs, up to the limit. When the others would hold the work it asks for one fewer, one at a time:
  the server with the fewest runs goes first. The switch is all it needs.
  - **The page:** the Auto-scaling box (`ScaleAutoscale.tsx`) has the switch and the limit. Then one sentence says
    where adding and removing servers stands (`autoscale.standing`, served as `autoscale`), each with its button.
  - **The buttons** are one route, `POST /v1/costs/scale/servers` (`costs/by_hand.py`, admin only): Add a server,
    Remove, Keep it, Start it now, Try again and the limit. Each records its ask, and starts a deploy of main as the
    GitHub App (`restart.started`): at once, or when the server to be removed holds no run. A deploy GitHub would not start leaves
    the ask for the next one, and the page says why. Add, Remove and Keep it turn auto-scaling off, or Muxxy would undo
    what the person chose. Try again gives a server that never got ready a new number.
  - **Needs**, for every sysadmin: `servers_due` with auto-scaling off, while the work needs one more server or one
    fewer, with what that costs or saves per month. `servers_limit` when the work needs more servers than the limit
    holds, with a button that raises it to the lowest whole $100 that does. That button asks
    first, and says how many servers the higher limit makes room for and what they cost per month. It never lowers the
    limit (`raise_to`), since its page may be older than another sysadmin's raise. `servers_failed` when no deploy could
    make the change asked for.

  One lock (`restart.deciding`) covers the pass and each button, so two never decide on the servers at once.
- **User activity:** the sysadmin's Users page has a User activity tab beside Users
  (`console/src/features/admin/UserActivity.tsx`). It reads `GET /v1/sysadmin/users/activity?tz=` (`planner/sysadmin.py`
  and `planner/user_activity.py`, admin only) as `Work.for_deployment`. The answer gives the buckets from the first
  record to today in the viewer's zone, the figures with their labels and units, the goal types, and each user's count
  of each figure in each bucket. The buckets come from `series.span_of`, as the Repos page's merges do. The figures are
  pull requests merged (`activity.merged_by_day`), goals started (by `started_at`, and by goal type), documents
  reviewed (each `document_review_finished` event of a review that did not fail or stop, `review_run.NOT_READ`), goals met (`goal_met`
  events), tasks run (by `created_at`) and spend (`costs.daily_cost` by its day). The last is active users: a user with
  any of the others or a recorded PR creation in the bucket. Older PRs can lack a `pull_request_created` event,
  so the chart omits creation counts. Whose a goal's work is comes from one SQL expression, `sysadmin.WHOSE`, which User
  statistics reads too: a sysadmin goal's work is System's, and any other goal's is its owner's, or its creator's when
  it names no owner. System is never an active user. The answer names users and counts only, never a goal, a task or a
  document. The planner keeps it by zone and day until a `goal`, `task`, `users` or `spend` change, and for a minute at
  most, since a cost harvest sends no event.

  The sysadmin's Overview asks the same route for `?window=24h`. `planner/active_users.py` uses the same
  work rule with exact times, not daily buckets. For each active account it gives the latest work, goals
  and PRs open now, and PRs Muxxy created during the window. The run service records the host's original
  creation time once per PR. Publishing to an existing PR does not prove creation. The summary lists unverified PRs
  separately from confirmed counts.
  The planner sends `user_activity_changed` to sysadmins without any names or work IDs.
  It prompts a new read, as does the store's one-minute clock.

  The tab draws the picked figure with `SeriesChart`. All users, the
  default, draws one series, their sum. By user draws one series per user and one for System, and a chip hides its
  series from the tiles, the total and the trend. Goals started also draws By goal type. A tile for each figure gives
  its total over the span for the users shown. Trend only leaves the trend, the average and the median. Trust score
  draws a line per Muxxy dev from the day they have a score, and a line at the score that makes a dev trusted
  (`TrustChart.tsx`). A Trusted devs tile counts them. Each read works both out from the trust record
  (`planner/trust_over_time.py`), so Muxxy stores nothing more.

### Goal page tabs

The goal page's tabs are a registry, `GOAL_TABS` in `console/src/features/goals/tabs/index.ts`. Each entry is
`{ id, label, component }` (`types.ts`), and the page draws its tab list and panels from it. A feature adds a tab
with one file, the tab's component, and one line in that list. `GoalPage.tsx` holds no logic of any tab. A tab
component takes `GoalTabProps`: the goal and what the page has read about it.

- **URL:** the selected tab is the address's `?tab=<id>`, so a link, a reload, Back and Forward open it. An unknown
  or missing value falls back to `openingTab(status)`: Plan while the goal's status is `planning`, Work while it is
  `active` (with an intake open or not), otherwise Overview. The opening tab is chosen once per goal, from the first
  row the page shows for it, and stays until the person picks a tab or follows a link that names one (the shared hook
  `chosenOnce.ts`, which the Work tab's Board or Table choice uses too). A new goal in the same mounted page chooses
  again. The fallback writes nothing to the address. A `?do=` link opens the tab that holds its action.
- **Hidden tabs:** every panel stays mounted and a hidden one is only `display: none`. Its effects, live updates and
  fetches keep running, so a tab shows current data when chosen. The page keeps each tab's scroll position.
- **What the viewer may do:** the goal's row serves the moves its viewer may make now (`goal_moves.moves`): every move
  its state allows for whoever may change it, and none for anyone else, such as a sysadmin reading another user's
  goal. On such a goal that runs, and on one of Muxxy's own repo they may approve, the sysadmin gets Stop. On Muxxy's
  own repo they get Cancel tasks too. Each one's dialog asks for the reason (`StopGoal.tsx`).
  Each control on the page and its tabs draws only when the row lists its move: the header's buttons by their own
  move, every field, pencil, plan control and issue control by `change`, and What's left's buttons by `follow_up`.
  On a goal the viewer can only read, the read-only label under its title says who can change it ([Users](#users)), as
  the server's 403 says it: a sysadmin for a goal Muxxy runs on itself, and its owner for any other. Change goal says
  the same. A teammate's goal whose spend is its owner's alone (`access_levels.SPEND_HIDDEN`) comes with no spend
  field, so its page has no Spend tab, no Budget row and no spend line, and the Goals page leaves its cost and
  budget blank and out of the totals (`goalCost.ts` `spendHidden`). The server holds each
  change to the same rule (`owners.may_change`), Stop to `owners.may_stop`, so the page and the server agree. A goal
  from a planner from before, with no `mine`, keeps the old rule for the page's own moves during a deploy: `change`
  while it is open, `follow_up` always, `delete` once it has ended, as only Canceled offers it (`moves.ts`).
- **A task's page:** each task row says whether its reader may change it (`mine`: whoever may change its goal, from
  its `access`, `owners.accesses`). For a reader who may not, the task serves no move (`tasks/service.py`
  `_for_reader`), so the page draws none of its move buttons: Cancel, Retry, Merge, the hold's and the review's
  answers. One who may approve its changes gets only the moves that approve them. A change that waits for an approval is
  approved from one panel, `ChangeApproval.tsx` ([Muxxy devs](#muxxy-devs)). The controls
  that are no move read `mine` too: the Steer and question box, the attempts to set and pick, line comments, and
  the palette's task commands. The task service holds each change to the same rule.

### Goals page

The Goals page (`GoalsPage.tsx`) lists `GET /v1/goals` by status tab, a page at a time. The list of one who reads
other people's goals (`others_goal` or `team_goal` in `/v1/me`'s `areas`) holds those goals too, with a User column:
a sysadmin's holds every user's, and a Muxxy dev's the goals the devs share. It shows the owner's first name, or
their email when no name is known, and the email on hover (`owner_name`, `owner`). Only mine (`?mine=1`, off by
default) lists only the goals they may change (`mine=true`), and `type` only the goals of one type
(`goal_types.only`). `GET /v1/goals` takes `sort` (`title`, `user`, `status`, `cost`, `budget`, `source`, `label`,
`repos`, `created` or `started`) and `descending`, and orders every goal the filters match before it takes a page;
with no `sort` the list is newest first, and a name outside the list is a 422. By `started`, a goal that has not
started counts from when it was created. Stored columns sort in SQL
(`store.GOAL_SORTS`, through `sorting.py`). The owner's name, cost and share of budget used sort in
`worked_out_page`, from the values the rows show (`owner_names`, `goal_costs.Cache`); only the page's goals get full
rows. A goal with nothing to sort by, such as no budget, no label or an unreadable cost, and a goal whose spend its
reader may not see (by `cost` and `budget`), go last in both directions. Goals that tie go newest first, then by id. Anyone else's list holds their own goals, with no User
column and no Only mine. System Health Goals lists the goals Muxxy runs on itself: those its viewer changes, and for
a Muxxy dev, who reads them, the ones they read. A canceled goal offers its delete checkbox only when its row lists
`delete`.

**Search by meaning.** The box beside the status tabs finds goals by what they are about, whatever words they use.
`GET /v1/goals?q=` (200 characters at most) reads every goal the other filters match, held to what the asker may
read. It answers the 10 closest, the closest first, as the list's own rows with a `similarity` from 0 to 1. `sort`,
`descending`, `limit` and `offset` do not apply, and there is no cut-off. `planner/goal_search.py` compares the text
with each goal's title and description by cosine. One `ai.embed` call, under the asker's own `Work`, embeds the text
and each goal with no vector of its text as it is now by the current model. The module keeps new vectors in
`planner.goal_embedding` as the deployment's work, since a person may read a goal they may not change. The model is
the AI models job "Search goals" (key `similar_goals`). A job with none uses `similar_goals.model` in the planning
configuration, then in `config/planner.json`. The planner does not start with no model, or with one that is no
`<engine>:<model>` (`goal_search.check_settings`). With `q`, the route reads the database on worker threads and holds
none of them while it waits for the gateway.

The search is in the address (`?q=`). It runs once typing pauses, or on Enter, which also repeats the search shown.
With no status picked, it looks through every goal and the tabs show All. A picked status and Only mine narrow it.
The Goals page asks for `system_health=false` and System Health Goals for `true`, so the 10 come from the goals the
page shows. The route takes `true` from whoever reads those goals: a sysadmin or a Muxxy dev. The same table shows
the goals found, with a Similarity column after Goal and no sorting. The read is `once` (see
[Console rules](#console-rules)): a goal that changes shows in place, and no change starts a search. A search that
fails keeps the goals shown and says why. Clearing the box brings the list back as it was. Talk with Muxxy runs the
same search ("find goals about exports"), since the route's spoken entry takes `q`.

### Console rules

- **Needs:** use only `GET /v1/needs`, through `needsYou.ts` and `NeedButton`. Define needs in `planner/actions.py`.
  A send that can change needs names `needs` among the kinds it changes, and the store reads the list again.
- **Access:** what the viewer may do comes from the server, never from a role (`console/src/access.ts`). App reads
  `/v1/me`'s `areas` and provides them to every page (`AccessProvider`, `useAccess`). A route, a menu entry and a
  command name the area they show (`features/types.ts` `area`, `commands.ts` `allowed`), and so may a Help topic. The
  menu lists an entry for anyone who reads its area, and a route the viewer cannot read says so. The palette and Talk offer a
  command that changes its area only to whoever changes it, and a goal's move only when the goal's row lists it. When `/v1/me` has no `areas`, as from an edge from
  before them, an admin in `roles` holds every area at change and anyone else none, the rule from before. A part of
  a page says the viewer's level for what it shows with `Holds`: the goal's and the task's page by the row's
  `access`, each row of `TaskList` by its task's, a configuration kind by its area, and Muxxy Health, Invites and
  Privacy and terms by theirs. `Holds` takes the area, goal or task the part shows, so it also works out who can
  change it: `PageHeader` draws the read-only label (`ReadOnlyLabel.tsx`, built on `StateLabel`) when the viewer can
  only read, and a configuration tab draws it at its top (`ReadOnlyNotice`). `Holds` holds the words, and a row of
  `TaskList` holds a level alone and says none. `ActionButton`, `ConfirmButton`, `ActionMenu`, `ActionIconButton` and
  `ActionMultiSelect` draw nothing below change, and `InlineField` shows its value. They still draw a move or a need
  the server serves the viewer (`Offered`): the goal's header buttons, a task's Cancel and Merge, its move and
  approval panels, and `NeedButton`. A configuration kind the viewer reads has no Save, Make active or
  Edit JSON. No page checks a role.
- **Commands:** what the console can do is one list (`console/src/commands.ts`, `features/index.ts` `COMMANDS`). A
  feature declares its commands in a `commands.ts` beside its routes, and every navigation entry is a command that
  opens its page. A command has an id, a label, one sentence that says what it does, what it takes (a
  goal, a task, an amount, words, a need, an issue or several, canceled goals, a next step, a count, an attempt, a
  review's round or a System health problem), whether it changes anything, the question its button asks first, and
  what it runs: a page to open, a described send, or something the console does itself (`does`), such as turning a
  spoken conversation on. What a command may also be given (`may`) it reads when given and runs without, and the
  service keeps what it holds: the spend limit a retry sends, a note for Plan again. A shortcut is keys pressed one
  after another (`g o`), or one key held with ⌘ or Ctrl (`mod+.`), which also runs while the person types in a
  field. A key pressed alone is text in a field, and the dialog's own while a dialog is open (`plainKey`,
  `components/rowKeys.ts`). Its label stands alone, since the palette lists it with no page around it: "Pause the goal", "Cancel the
  task". A command may also have short words for its button, whose place says what it is about: "Pause", "Cancel task"
  (`buttonLabel`). The command
  palette (`components/CommandPalette.tsx`, ⌘K or Ctrl+K) and the keyboard shortcuts hold no list of their own.
  They offer the commands whose arguments the open page gives, an admin's to an admin only, and each item of the
  needs list as the command of its first button (`features/goals/needCommands.ts`), labeled by that button and what
  the item is about. A command that is one of a goal's moves names the move (`planner/goal_moves.py` `MOVES`), and
  is offered only for a goal whose row lists that move (`offered`), so the palette offers Resume on a paused goal's
  page and never Pause. A command that changes the goal otherwise names `change` (its fields, issues, plan and
  settings, while it is open) or `follow_up` (What's left), so the palette offers none of them to a sysadmin reading
  another user's goal, whose row lists no move. The service refuses one that does not apply now. A caller with no button of the command's own runs it through one hook
  (`useCommandRunner`, `console/src/runCommand.ts`): the palette, after the command's question when its button asks
  first (`ConfirmDialog`). The hook opens a page, runs a send through `useAction`
  (its `outcome` gives the caller the failure) and does what the console does itself.
  Every send a goal's, a plan's, an issue's, a task's or a System health problem's button runs is a command
  (`features/goals/goalCommands.ts`, `planCommands.ts`, `issueCommands.ts`, `features/tasks/taskCommands.ts`,
  `features/admin/healthCommands.ts`), so the palette offers them on the goal's and the task's pages. A task's
  commands are offered on its page whatever its state, and the service refuses one that does not apply. A send a
  command runs is sent only through its command. A page draws the command with `CommandButton`
  (`components/CommandButton.tsx`), which shows the command's button words and asks the command's question first. A
  dialog, a form or a menu keeps its own control and runs `described(command, given)` (`commands.ts`) in place of
  a member of the api: the Task Manager's moves do, since each says what it does in the task's state. A need's
  first button that runs a goal's, a task's or a problem's command is that command, for what the need is about.
  Where one send does two things, each is a command: a cancel that closes the plan's issues or leaves them, an
  approval that adds the new tasks to the tracker or keeps them in Muxxy, a retry on the task's models or a
  stronger one, an answer to a budget hold that raises the limit, checks the goal's budget again or ends the task,
  and a message to a task's agent, by when it reads it or the attempt it picks. A command asks with the part of
  its dialog that is always true, and the dialog on the page says the rest, such as how many tasks a cancel stops.
  A form is a command that opens the page holding it and names the sends the form runs (`names`): the form runs
  them itself, since a person fills it in. A navigation entry names its page's forms' sends, and a page with no
  entry declares its own command: New goal, the plan, the goal's settings and its issues, a task's changes to
  review and its workflow change to approve, Settings. A control in the header has no page of its own: the
  Overview names the kill switch's and the inbox's sends, and Settings names the account menu's.
  `commands.test.ts` fails a navigation entry with no command, a command with no sentence, two commands with one
  label, a command that asks with part of its question missing, a described send that no command runs or names, a
  command that names a form's sends and opens no page, and a page that calls a send a command runs.
  `needCommands.test.tsx` draws `NeedButton` for every action and fails when its first button and the need's
  command differ in label, page or send.
- **Headings and titles:** every page draws one `h1`, with `PageHeader`, and its sections use `h2` and their parts
  `h3`, with no level skipped. A page without `PageHeader` still draws its own `h1`. Each page sets its tab title with
  `usePageTitle` (`components/ui.tsx`): "Tasks · Muxxy" for a list, "<name> · Goal · Muxxy" or "<name> · Task · Muxxy"
  for one goal or task. `console/src/everyRoute.test.tsx` fails a route in the route table with no `h1`, two, a skipped
  level, or the title "Muxxy" alone.
- **Tickets in text:** `ticketsIn` (`features/trackers/refs.ts`) splits a text into words and tickets: a full ref
  (`jira:VL-12`), `owner/repo#12`, and a bare key (`VL-12`) only when its project is in a tracker's `project_keys`
  from `GET /v1/trackers` (the keys of the tracker's `projects` setting), so `UTF-8` stays a word. `TicketText`
  (`components/TicketText.tsx`) draws each ticket as an `IssueLink` that opens in a new tab; `Said` and `Markdown`
  draw their text through it. Inside a button, link, menu option, tooltip or drawing, or with `links={false}`, a
  ticket stays text. `issueUrl` stays the only place that builds an address; a `mh:` ticket has none.
- **Choices:** if a service can list valid values, offer that list and refuse unknown names. Mark saved values that no
  longer match. If the list can't be read, say why and allow typing.
- **Updates:** a read is described once, in its feature's `api.ts`, with `read(path, about)` (`client.ts`):
  the kinds of change that make its answer out of date, the goal or task it is about, and whether it is a task's
  or a goal's row or a list of them. An answer that names when it goes out of date, such as the day it counts or the end
  of a hold, is read once at that time (`until`). A pace is only for what no event says, with why, and the list of
  reads that keep one never grows (`ON_A_PACE` in `data.test.tsx`). A page shows it with
  `useData(api.member())` (`data.ts`), which keeps one copy per path for every part showing it. The console opens
  one stream of changes while someone is signed in (`changes.ts`, `shown=true`) and tells the store each event's
  kinds, task and goal; events within 150 ms are told together. The store reads again only the reads a change
  touches: same kind, and the same goal or task when both name one. A change that names a task reads that task's
  row alone, once, and every list holding it shows the new row; a list it now belongs in and lacks is read again.
  A row is replaced only by one from a read that began later. A list whose rows only the service can pick (a
  task's owner, a search) is read again on any change of its kind. A failed read keeps what was shown, says why,
  and is read again 30 seconds later. A tab out of view notes the changes and reads them when it is looked at,
  except the needs, which notify. While the stream is down, everything shown is read every 15 seconds, and after
  5 seconds down the frame says live updates are down (`components/Late.tsx`). A stream that fails is closed and
  opened again at once with a new ticket, since its ticket lasts minutes and the edge ends a stream after an
  hour; one that keeps failing waits longer each time. A stream that opens reads everything shown once. A list
  on its first read, and the lists holding a row whose own read failed, are read again whole. A read whose every
  answer is a paid model call says `once`, as the goal search does. The store reads it when a part starts to show it
  or a person asks, and never for a change, a stream that opened or a failure. A change or a new stream reads the
  rows it holds, each alone. Only the store runs a described read, and only the store reads again when the tab comes
  back into view. `data.test.tsx` fails any
  other file that does either, and any file that tells other pages of a change with an event on `window`. A send
  is described the same way, with `send(path, init, about)`: whether its answer is a
  task's or a goal's row, which row it deleted, and what else it changes. Only `useAction` (`action.ts`) runs
  one, and `ActionButton`, `ConfirmButton`, `ActionMenu` and `InlineField` are built on it. The control is busy
  from the press until the answer is shown and the reads the send named have landed; the answer's row goes into
  every list at once, with no read. A refusal shows beside the control with the service's reason and that
  nothing changed. A send that got no answer reads again all it would change, then says to check the page
  before trying again. `data.test.tsx` fails a file that runs a described send any other way. Each event type declares in code what it changes of what a page shows, as kinds (`events/types.py` `CHANGES`,
  the kinds in `CHANGED`): a task, an issue, a goal, the plan, the needs, spend, a report, a repo, an account, the
  configuration, an outside system, the users, System health, how Muxxy itself is doing, a person's notices, or nothing. A type names a kind when a route a page
  reads answers differently once the event is recorded. `GET /v1/events/tail?shown=true` sends only the events
  that change something. Each line is the event's position, type, time, task and goal with `changes`, and it
  carries no payload, so a console can be told of a change it may not read. A person's own account events reach
  that person, and configuration, task sandbox and outside-system events reach every console (`OWN`, `EVERYONES`,
  `owners.event_clause`). Only a sysadmin hears of a problem of System health's. What everyone may read of how Muxxy is
  doing is told by `muxxy_health_changed` (`planner/muxxy_health.py`), which says which of these changed and no more:
  what the Task Manager could not check, which goals' turns could not finish, or the brief of Muxxy's problems. Every other event reaches whoever could already read it. The console's kinds
  (`client.ts` `KINDS`) are the service's, and `tests/events/test_changes.py` fails the two when they differ. A
  run's own events (a turn, a model call, a tool call) change nothing, so they read nothing. A change heard while a
  read is in flight is followed by one more read, since the first may hold the old state (`data.ts`). Reads skip the browser's cache, which would send
  identical ones one at a time (`client.ts`). A standing older than its task's last status change
  offers no ranked move and asks nothing until the Task Manager's next pass (`moves.behind`).
- **Charts:** a chart of figures over time is `SeriesChart` (`components/SeriesChart.tsx`). The Performance page
  draws its cost chart and its figures over time with it, the Repos page its merged pull requests and the sysadmin's
  User activity tab each user's figures. A page gives
  it the buckets and the series, each with a key and a label. It draws them as stacked areas, stacked columns or
  lines. Over them go the guides the page asks for: the trend line through the totals, and their average and median.
  The chart works each out from the series shown, unless the page gives its own figure. A legend chip hides a
  series, and the totals and guides leave it out. The legend area holds a picker of what the series are and a Trend only switch, which leaves only
  the guides. A bucket's popup and a table give the figures as text. Every other chart takes its axis steps, bucket
  labels and series colors from the same file. A chart of a count per bucket takes its sum of the series shown
  (`summed`), its guides' names (`perBucket`) and its count and day text (`countText`, `longDay`) from it too.
- **Text:** a page draws server text about the state of work through `Said` (`components/Said.tsx`), at the reader's
  voice, with the text as written in one `Details` fold. The task read and its standing carry that text as `said`.
  `saidRules.test.ts` lists today's raw fields, unlinked names, time promises and error messages by file and code.
  It fails each new one.
- **Task timeline steps:** the Timeline tab opens on a list of the task's steps (`tasks/StepList.tsx`), with a summary of
  what Muxxy is doing now, from the task's status. Earlier tries are closed. The diagram is a second view.
- **Task timeline:** each kind of box has its own icon and color (`tasks/kinds.ts`). Teal, red, yellow and gray show how
  a step went, and blue marks Now. No kind uses them.
- **Task path:** both views take their steps from `tasks/path.ts`. A run of checks again by the wait or the base's
  repair is a step of its own, in the remedy's words. A stopped check that ends the review loop is one plain step,
  titled by the status event's `summary`, with the served sentence once. A newer commit's checks taking over reads
  "A newer commit's checks took over". A send-back for review reads "Sent back for its review" when a review
  followed, and "Sent back for its checks" when none did. The card's summary heads a stopped review loop's failure
  box (`TaskFailure.tsx`).
- **Checks on the path:** each checks step can show the workflows of its own commit, with the jobs in the order they
  wait (`tasks/CheckFlow.tsx`), on a pull request's commit and on the merge commit. The step starts closed, and so does
  each workflow in it. Only a person opens or closes one, with the arrow beside its name. In the Diagram, the card's
  Workflows arrow shows the workflows. In the Steps view, opening the step's line shows them. A closed workflow says how
  its checks stand with its edge, its mark and a count by state, failures first (`countLine`). Checks that are no
  workflow's job share one box, Other checks. An open card is as wide as its deepest open workflow, and on a narrow
  screen the jobs run down the page. `TaskPath` keeps what is open while the Timeline tab shows, by the step's
  commit: a round that ends while its card is open stays open as the step that ended.
  - A commit is read while its step is open. An open step reads it again when the task records a step, and every few
    seconds while one of its checks still runs. The step says when the read is under way, when it failed and when the
    commit has no workflow. An open wait draws the commit it waits on from the page's own read, which its count line
    uses.
  - The code host keeps only how a commit's checks stand now, so of two steps on one commit the newest draws it
    (`path.ts` `pictured`). A step where a stopped check ended the review loop keeps its commit and draws what stopped.
    "Checks started again" names no commit and stays a plain card.
- **Planning task:** its steps show what the run did: reading the repository, each task it drafted, the summary and
  gaps. Then come the planner's sizing, writing pass and saved plan, whose events name the planning task. Its board
  has a card for each drafted task, with its size and its words after the writing pass (`tasks/PlanningBoard.tsx`).
  The board reads the version the run saved (`GET /v1/goals/{id}/plan/versions/{version}`), so a later version
  leaves it as it was. The timeline's cost line names the planner's sizing and writing pass apart from the runs'.
- **Model calls:** `components/ModelCall.tsx` draws the call behind a review, a plan and a call in a run's timeline. It
  shows the exact model version, the time and the request ID, with a button that copies the ID. A fallback says "A
  fallback model answered". With no version it shows the model's name and "Version not reported". A call that is not
  known draws nothing. `modelName` (`toolCalls.ts`) gives the Terminal and the task page's tile the exact version.
- **Code:** `code/Code.tsx` draws every block of code and every diff, in the colors VS Code gives it. `CodeBlock` is a
  block on a page, `Parts` a text with code in it, such as a line of a terminal, and `Hunk` one hunk of a diff.
  The text shows at once, and its colors follow in the same font on the same lines. Shiki works them out in one
  Web Worker (`code/tokenizer.worker.ts`), which starts with the first code shown and fetches a language's grammar
  with its first block, so coloring never holds up the page. `code/tokens.ts` asks for a block when it is near
  the view, asks once for the same text, language and theme, and drops a block that leaves the page before its turn.
  The answer holds the length and color of each piece and no text, so colors can't change what a diff says.
  The language comes from a file's path, a command, the name on a fenced block or a diff's file header
  (`code/languages.ts`), and code that names none stays plain. In a diff, each line keeps its marker and its added or
  removed background, and its code has its file's colors.
  - A script inside a shell command has its own language's colors: one fed to a program (`python3 - <<'E'`), one
    written to a file (`cat > a.tsx <<EOF`) and one in quotes (`node -e '…'`). The table in `code/fed.ts` names the
    programs, their options and the file endings of each language. It becomes one small grammar for each language, which
    Shiki adds to its shell grammar the first time a command holds such a script (`code/tokenizer.ts`).
  - The model's words, an answer to a question and a run's prompt are Markdown in a terminal (`markdownParts` in
    `code/parts.ts`). A fenced block in them is a block of its own, by its fence's name.
  - A command's output shows the colors its escape codes name, or those of a diff. Otherwise its file gives the
    language. The command names that file when it only prints one, or numbers one file's lines with `grep -n`
    (`fileShown` in `toolCalls.ts`). When every line starts with a file and a line number, as `grep -rn` and `rg -n`
    write them, the output names the files itself (`numberedLines` in `code/parts.ts`). A failed command's output is
    its error, and no file gives it a language.

  A terminal is always dark, and code on a page follows the page's theme.
- **Failures:** never show a failed read as an empty list, or an unknown cost as zero.
- **Numbers, money and dates:** the services write each number, amount, date and time for people with
  `display.py`, and the console with `console/src/display.ts`. Each has one function for each kind of value: an
  amount, a model call's cost, whole dollars, a number, a percent, a date, a time, both, a day, how long ago and a
  duration. Both read the Advanced setting `locale`. The services also read `time_zone`, and the console writes
  dates and times in the viewer's own time zone. The currency is always US dollars, and Muxxy's own words, such as
  "Today" or "5 minutes ago", stay English. `display.py` reads the two settings through `advanced.value` at most
  once every five seconds. It reads them settled (`store.settled_document`), with no seed and no lock, so text a
  configuration save writes inside its transaction never waits on it. A workflow writes with the defaults, since
  workflow code does no I/O. `display.py` loads Babel's data for the defaults as it is imported, zone names and UTC
  included, and the run service's worker passes babel through its workflow sandbox (`run_service/worker.py`
  `workflow_runner`), so a workflow writes from what is already loaded. A test starts a fresh worker process and
  writes its first values inside a workflow, each kind workflow code writes. It fails on a value whose data loads
  there (`tests/run_service/test_babel_sandbox.py`). The console reads `GET /v1/display`, which any signed-in person may,
  once at sign-in (`components/DisplayLocale.tsx`), and again
  after a configuration change. `moneyText` rewrites each "$<amount>" in a sentence the services wrote, with or
  without separators.
  - Text read where the reader's time zone is unknown names the zone after each time (`zone_name`): "Dec 18, 2026,
    3:04 PM CST", or the offset from GMT where the locale has no name for the zone. System health's issues, notes
    and cards do, and so does the hold reason a tracker's issue gets. A sentence served with `until` names its time
    as "21:04 UTC" (`display.utc_time`), which the console finds and shows in the reader's own time
    (`components/Said.tsx`).
  - A time limit in a sentence reads in words (`display.duration(..., words=True)`): "8 minutes", and "its
    10-minute time limit" before a noun.
  - A budget hold's reason writes in en-US whatever the locale, since Muxxy reads it back (`budget_request.py`).
  - Machine output keeps plain values and ISO times: log lines, API answers, stored values and a prompt's values.
    `tests/test_display_copies.py` fails code that writes "$" before a value, groups thousands, sets decimal places
    in a sentence, or writes a date by itself, outside those.
  - No other console file writes a value. `console/src/display.copies.test.ts` fails one that calls `toFixed`, a
    `toLocale...` method or `Intl`, or that writes a "$" before a value or a "%" after one. It also fails one that
    writes a range of days as it was stored, which `dateRange` writes. A value sent to the API or drawn by the
    browser goes through `decimal` or `cssPercent`, which ignore the locale. A dollar or a percent input takes
    `dollarInput()` or `percentInput()`: its sign and separators, for Mantine's `NumberInput`. `InlineField` takes
    `unit` for the same. A page dates what happened with `dateTimeWithZone`, which names the
    viewer's time zone.
- **Confirm** actions that spend, ship, stop work or can't be undone. Show the effect, the most it can spend, and any
  unfixed findings or unpublished work. If the kill switch can't be read, admins must still be able to stop
  everything.

## Security

Browsers, sandboxes and outside text are untrusted. The edge checks users, services limit their data, and each sandbox
gets only what its run needs. Local development doesn't have the VM's separate Linux users or firewall rules.

### Users

- **Sign-in:** Google must verify the email, and the planner's user list must allow it. Users need an invitation and
  an allowed domain. Removing a domain doesn't remove its users. `edge/directory.py` covers the first users.
- **Admins:** they need the `admin` role. If `MH_SYSADMINS` isn't empty, it must also name them.
- **Invites:** the console records when a sysadmin copies the invite email (`console_user.invite_sent_at`,
  `POST /v1/admin/users/{email}/invite-sent`). An invite still unsent after 24 hours is a `send_invite` need for every
  sysadmin (`planner/needs.py` `invites_part`).
- **Read-only label and menu name:** a page the viewer can read and not change says so in one strip under its
  title, "Read only. Only an admin can change this", or for another person's goal "Only its owner, NAME, can change
  this". A task says what its goal says, and nothing to a reader its row serves a button, such as one who may approve
  its change. `Holds` in `console/src/access.ts` writes the words and `PageHeader` draws
  them. The menu of the admin pages is named by `useAccess().adminMenu`: "Sysadmin" for whoever changes the `users`
  area, and "System settings" for everyone else, with no role checked. The pages keep their addresses.
- **Roles:** each user is an `admin` (the sysadmin), a `muxxy_dev` or a `user` (`planner/users.py`). The edge sends
  the role as `X-MH-Role` on every request. A sysadmin may view the console as a regular user or a Muxxy dev, from the
  account menu. Their signed session holds the view (`edge/app.py` `VIEWS`), and the edge sends that role until they
  go back. A view gives nobody else another role, and a Muxxy dev's view shows the trust level New.
  A service passes the role on: `X-MH-For-Admin` for an admin, `X-MH-For-Role` for a Muxxy dev, and neither for a
  user. A connection says it in `muxxy.role`. Services keep cached answers per role, and per person for anyone but
  a sysadmin who reads every goal (`kept.audience`), so a new role takes effect on the next request.
- **Access levels:** `access_levels.py` gives each role a level for each kind of goal: none, read, approve or change.
  Each level holds the ones before it.

  | Goal | `admin` | `muxxy_dev` | `user` |
  |---|---|---|---|
  | Their own | change | change | change |
  | A goal Muxxy runs on itself (`audience` `sysadmin`) | change | read | none |
  | On Muxxy's own repo, owned by another Muxxy dev or an admin | approve | approve once trusted, read until then | none |
  | Anyone else's | read, on a read about the goal or in the Goals list | none | none |

  A sysadmin reads another user's goal only while their request reads widely (`access_levels.WHILE_READING`,
  [Security](#security) says when). In any other request their level for it is none, so a change of it answers 404.
  The one exception is Stop: a sysadmin must be able to halt any user's work, so they may stop any goal they may not
  change (`access_levels.STOPPERS`, `owners.may_stop`). Stop pauses a goal that runs, for a reason its owner reads
  ([A sysadmin's Stop](#accounts-github-access-and-keys)), and raises no level in the table. On Muxxy's own repo they
  may also cancel the goal's tasks.
  A Muxxy dev is trusted by their trust record (`access_levels.is_trusted`, [Muxxy devs](#muxxy-devs)). To approve is
  to merge a task's pull request, push its workflow change, decide on a held review of its pull request, or press YOLO,
  Review again or Send back on a change that waits. The gate then holds each press on Muxxy's own repo to who may
  approve that change.

  The same table gives each role a level for every other area. An admin reads each one and changes each that has
  a change. The deployment's credentials are none to everyone: no answer holds one, and no configuration kind
  stores one. An area is none to a role when it shows other people, maps the deployment for an attacker, serves only
  another area the role can't read, asks for steps only a sysadmin can take, or sets a bar Muxxy measures the reader
  against, as `trust` does. The four kinds about harness profiles are none to a user, who meets a profile nowhere
  else: every page names the model alone. Each role reads every other area, since a setting that shapes someone's work
  explains what they see. A Muxxy dev also reads Muxxy Health's problems, which may name other people, to steer the
  agents that fix them.

  | Area | `muxxy_dev` | `user` |
  |---|---|---|
  | Configuration kinds: `repos`, `trackers`, `planning`, `task_policy`, `advanced`, each with its versions and notes | read | read |
  | Configuration kinds about harness profiles: `ai_models` (and `/v1/config/ai-models`), `tiers`, `profiles`, `skills` | read | none |
  | `system_health` | read | none |
  | `trust`, `other_harnesses`, `machine_prices` | none | none |
  | Muxxy Health's problems (`/v1/sysadmin/health`, its Events part, assignee and preview) and `/v1/sysadmin/self-healing` | read | none |
  | Reviewer findings (`/v1/reviewers`), the kill switch, the version and commit (`/v1/version`) | read | read |
  | Invite domains and invite email, privacy and terms (`/v1/admin/pages`) | read | read |
  | Audit's configuration and kill switch changes | read | read |
  | Logs, `/v1/admin/deploys`, Getting started, Users, User statistics and activity, the Inbox's informs | none | none |
  | Audit's user invited, role changed, access ended and trust record changed | none | none |
  | Costs, Scale and cost, the comparison with other harnesses, `/v1/repos/available` | none | none |

  A request names its area by its path, and its method names the level it needs: read for a GET and change for
  any other (`access_levels.asks`). `GET /v1/config/skills/source` is a change, since it reads any git URL the asker
  names, and the task routes that approve ask approve (`access_levels.APPROVES`). A path under `/v1/admin`,
  `/v1/sysadmin` or `/v1/config` that the table does not name is an admin's alone. The edge asks the table of every
  request (`auth.table_refusal`), and every service's app asks it again of every route (`auth.held_to_table`), so
  the two answer alike. A refused person gets 403 that says a sysadmin can do it. A service or an operator key
  acting for itself sends no role, so the edge's own calls for the users need none.
- **Reads and changes:** `owners.py` answers `may_read`, `may_approve` and `may_change` from the table. Each read has
  one rule, in SQL and in Python: `owners.goal_clause`, `event_clause` and the planner's row rule. A goal someone may
  not read answers 404. The row rules hold reads only, so every write that names a goal, task or issue loads it to
  change (`get_to_change` in the planner's and the task service's stores) or to approve (`get_to_approve`). A
  reader gets 403 with who can make the change: a sysadmin for a goal Muxxy runs on itself, and the goal's owner
  for any other. `tests/planner/test_read_only_goals.py` and `tests/tasks/test_read_only_tasks.py` send every such
  route as a reader, and fail a route that skips the check.
- **Spend:** a goal on Muxxy's own repo keeps its spend its owner's for another Muxxy dev
  (`access_levels.SPEND_HIDDEN`). That dev gets no field of what it or its tasks spent, cost or may spend, and no
  budget (`owners.drop_spend`). That holds on its row, its tasks' rows and every read that names it
  (`owners.spend_shown`). Its Spend sections answer them 403, and its events that carry spend do not reach them
  (`owners.spend_events`). A reader of a system goal sees its spend, and a sysadmin sees what every goal they read
  spent. Performance, the Overview and Spent today count only the goals a person runs (`owners.held`,
  `owners.held_tasks`).
- **Answers:** `GET /v1/me` answers the asker's `role` and their level for each area (`areas`,
  `access_levels.levels_of`), beside the `roles` list older consoles read. A sysadmin viewing the console as
  another role gets that role's. An area that mixes rows gives each reader theirs: Audit's configuration changes reach
  only a reader of their kind (`owners.event_clause`), and Reviewer findings count only the tasks the asker reads,
  with their spend (`tasks/store.py` `readable_figures`). Each goal and task row has `access`, the asker's level for
  it, and `mine`, whether that level is change. Its moves come from the same level: every move for change, none for read, and for approve only the task
  moves that approve (`tasks/service.py` `APPROVAL_MOVES`). Needs you lists only what the viewer may change, or may
  approve for an approval. A list's access comes from one read for the whole list (`owners.judge`).
- **Who writes to Muxxy's own repo:** only the control plane. A sysadmin's goal writes with their GitHub connection, and
  a Muxxy dev's goal with the GitHub App, so the dev needs no access of their own on GitHub. A user's goal never names
  the repo. [Whose access a goal uses](#accounts-github-access-and-keys) has the rule, and who approves is the approve
  level above.
- **Removed access:** the [edge](#edge-and-sign-in) checks the user list on every request. Removing a user also tries
  to pause their goals, and remove their keys and GitHub connection. Running work on other repos can finish.
- **Removed role:** setting a Muxxy dev or a sysadmin to user, or removing them, ends their work on Muxxy's own repo
  (`planner/former_devs.py`). Their goals there pause, Muxxy cancels their tasks there, and the GitHub App closes
  their open pull requests there, each with a comment that says why. The comment names no one. A task whose run is
  live is canceled before GitHub is asked anything, so it stops whatever GitHub answers. The planner also finds this
  work from its records, as it starts and when a role changes or an account ends, and tries again what GitHub did not
  let end, so a GitHub failure delays it and loses nothing. A merged pull request
  stays. Their trust record starts over in the same write as the role, once, and what Muxxy then closes adds nothing
  to it. Making a Muxxy dev a sysadmin ends nothing, and their record stays. A former dev's goal there starts again
  only once they are a Muxxy dev again (`store.update`), and until then Muxxy pushes and merges nothing of it.
  The moves a goal's row serves leave out each one that puts it back to work (Start, Resume, Reopen, Raise budget,
  Build, Improve, Plan, Plan and build) while `muxxy_devs.may_work` says no. Cancel, Delete and the rest stay. A list
  of goals reads the answer once for all of them (`muxxy_devs.may_work_each`, `goal_moves.give`).
- **Models for your work:** on Settings a person picks the model Muxxy tries first for easy, standard and complex
  tasks, for planning and for reviews. A pick applies to the goals they own, and the sysadmin's list follows it
  (`overrides.py`). Work of the deployment's own uses the sysadmin's list.
  - `overrides.models` holds the picks by kind of task, by the tier's name. `overrides.job_models` holds the other
    two, as `planning` and `reviews`, since a sysadmin may give a tier any name.
  - Planning offers the models of Plan a goal. Reviews offers those of Review a pull request, then any other of Review
    a plan. Both leave out a model the person's keys can't run (`overrides.job_choices`).
  - `overrides.pick_first` moves the pick to the front of the sysadmin's list. It sets the order of a planning task's
    pins (`planning.planners`), a plan or document review's pins (`review_run._decide`) and a pull request's reviewers
    (`review_policy`). The run service gets the reviews pick in the planner's answer about who pays (`GET /v1/payer`,
    `reviews_pick`).
  - The rules on who may review stay. A pull request skips the pick when that model wrote the change, and a plan skips
    it when it is from the planner's model family.
- **Sessions:** cookies are `HttpOnly`, `Secure` and `SameSite=Strict`. Changes must come from `MH_CONSOLE_ORIGIN`.
- **Paths:** the edge refuses paths that could get past role checks, event writes and service-only task calls
  (`edge/app.py`). Only the edge stops users from submitting tasks. Keep its page policy, which blocks inline scripts
  and framing.

### Muxxy devs

Whoever merges to Muxxy's own repo can reach every credential the deployment holds, since a merge deploys itself. So a
Muxxy dev's change to it merges once someone who may approve it does, or once the dev is trusted. The rest of this
section is about that repo alone (`muxxy_devs.own_repo`). When the deployment can't say which repo that is, every repo
counts as it for as long as there is a Muxxy dev.

**Whose change it is** (`planner/change_authors.py`). Its authors are everyone whose words steered it:

- the owner of its goal, and whoever wrote or changed its issue (`muxxy_devs.authors`). A split part or a filed
  follow-up keeps the authors of the issue it came from. A GitHub issue's author is known by the account's number
  (`logins.people`), so whoever takes over a renamed account's old login passes for nobody.
- anyone whose own review findings a fix run was given.

A sysadmin is left out, so a sysadmin's own changes and Muxxy's system goals merge as on any repo. A name that can't be
read counts as an author nobody knows. The names are kept, so an author stays one when the issue's history no longer
shows them.

An issue Muxxy files has the authors of the issues its goal holds. One of those with no authors kept, such as one closed
long ago, is read from its tracker as the new issue is filed. When the tracker doesn't answer, `planner.issue_authors`
keeps that issue as still to be read. The next filing and the merge read it again, and until then its author is one
nobody knows. An issue that is gone from its tracker stays so.

**Who approves it** (`Standing.need`). The first row that fits decides, at every level of autonomy:

| The change | Who approves |
|---|---|
| In a sysadmin's own goal, with a Muxxy dev among its authors | a sysadmin, since GitHub shows it as the sysadmin's work |
| An author Muxxy can't name, or who is no Muxxy dev | a sysadmin |
| An author whose trust is New | a sysadmin |
| Every author Trusted, and it is a spot check | a sysadmin |
| It touches a held path | a sysadmin |
| Someone pushed to its branch outside Muxxy | a sysadmin |
| An author whose trust is Reviewed | a sysadmin, or a trusted Muxxy dev who is no author of it |
| Every author Trusted | nobody |

**Trust** (`planner/trust.py`). Each decision on a dev's change that deploys is an entry of `planner.trust_record`: an
approval of the change as first shown, or a change sent back, withdrawn while it waited, or reverted later. A change
counts once, and for its goal's owner alone, whoever else is an author. A YOLO is an approval when its review passes the
change as it is, and adds nothing when a fix came first. A change is reverted when a later merge gives every file it
changed its old lines back (`undoes`), or when a sysadmin marks it. The level is the share approved among the newest
entries: New until a sysadmin decided the first few, Reviewed below the bar and Trusted at it. The four numbers are the
`trust` configuration kind. A spot check is drawn once for each task from a secret of the deployment's, so a restart
draws the same. One sent back starts the dev's record over. A sysadmin reads the record at
`/v1/admin/users/{email}/trust`, starts it over and marks a merge as reverted (`planner/trust_api.py`). A dev reads
their own level, and nothing it is worked out from, at `GET /v1/me/trust`.

**Where trust shows.** The Users page has a Trust column with each Muxxy dev's level and score. Pressing it opens the
dev's record (`features/admin/TrustRecord.tsx`): each entry with its outcome, the reason for its review and who decided,
and the merges nobody reviewed. Mark as reverted, Remove the mark and Start over are there, and Audit lists each one
beside the role changes. User activity charts each score over time. A dev's Settings show their level and what it means
for their changes (`MyTrust.tsx`, `components/TrustLevel.tsx`). No page they can open gives a number, a count or the
rule behind the level. Nor does their Help: the topic on scores and their numbers shows only to who reads the Users
page. Both pages change as the record does: a new entry's event, `trust_entry_added`, reaches sysadmins alone, and
`trust_level_changed` reaches only the dev whose level moved and says no more than that.

**The gate** (`run_service/change_gate.py`). `merge_pr` asks it at the commit it is about to merge, for every task on
the repo and every kind of merge: a person's press, a goal's own, the Task Manager's, a document's fix and the repair
of a failed merge. It asks the planner whose change it is, reads the files from GitHub, and reads the approval from the
database. Nothing the workflow or a request says counts as an approval. When any of these can't be read, the activity
fails and is tried again, and nothing merges. The workflow asks the same gate once a review passed (`approval_due`,
patch `own-repo-approval`), so a change that waits says so before a merge is tried.

Muxxy never merges a pull request it did not open here by itself. A goal on one stops after its review or its fixes,
when it is made and at every edit (`pull_request_goal.refuse_merge_on_own`), and a sysadmin merges it.

**An approval** is a row of `tasks.approval` (`tasks/approvals.py`): who gave it, the commit, its files and a hash of
the issue's words. It holds through Muxxy's own updates, such as the base brought in or a failed check fixed, while
they stay inside those files and touch no held path. A YOLO holds through every update Muxxy makes. Either one ends,
and the change waits again with what changed, when:

- an author asks for a run (a retry, a start over or a message), or the issue's words change;
- an update reaches past what the approval covers. GitHub gives no patch for a picture, a large file or a file that
  only moved, so these are compared by their content's hash and old path (`GitHub.moved_files`), and an approval that
  is no YOLO ends when one changed;
- someone else pushes to the branch. `tasks.pushed` keeps each commit Muxxy pushed with the one it built on
  (`tasks/pushes.py`), and a commit these don't lead to is someone else's. A commit with exactly the change of
  Muxxy's last push is not;
- the approver may no longer approve it, which each merge checks again.

**The presses** (`tasks/approval_api.py`) are on the task's page, whose facts come from `GET /v1/tasks/{id}/approval`:
the authors, why the change waits, its files and lines, each held path it touches, its checks and what changed since an
earlier approval. Muxxy's code works these out, and no model does. The latest review stands beside them.
Each works out again who may make it, and is for the commit the person was shown: another commit answers 409. A press
that names no commit is for the last one Muxxy kept of the change, and answers 409 when it kept none. So while GitHub
does not answer for a change Muxxy has not read yet, the page offers no press and reads again on a pace. A security
review is shown with whether it read the change as it is now, by the digest of the files it was about
(`security_review.for_page`).
The panel there (`features/tasks/ChangeApproval.tsx`) draws the buttons the answer's `presses` lists, in that order,
and works out none itself. While the change waits, no other control on the page merges it
(`TaskManagerPanel.tsx` `offeredMoves`). A merge before it waits, or after GitHub refused an approved one, is an
approval too, so those controls name the commit as well (`shownChange.ts`). Nothing away from the page merges a change
that needs an approval: the command palette offers to open the page, a spoken merge opens it, Needs you opens it for a
review left unsettled, and Unstick leaves the task and says why. Whoever may not approve it reads why it waits and who
can. A press that is refused reads the task and the change again, so the page shows where it stands.

- **YOLO** (`POST /v1/tasks/{id}/approval/yolo`), a sysadmin's alone: one new review round with its fixes, a security
  review for a held path, then the merge. When the fix rounds run out, or the security review refuses twice, the
  change waits for a sysadmin again.
- **Merge now** (`POST /v1/tasks/{id}/merge`): it merges with no other review. A service that passes on a person's
  press approves nothing that waits, since the person was not shown the change. The operator key counts as a sysadmin.
- **Review again** (`/approval/review`): one new review round, at the same commit too, and then it waits again.
- **Send back** (`/approval/send-back`): it goes back to its author with a comment. People read the comment on the
  task. No agent's prompt and no event holds it, so an approver writes no part of what they approve. It answers 409
  when the change doesn't wait any more, as when someone pressed Merge now while this press read GitHub.

Each press takes the task's row and then its approval's, so two at once go one after the other. A press is a person's, so
its review uses none of the task's `drives`.

While an approval stands, only the approver decides on the change's reviews.

**The wait** is a person's hold (`failures.HELD_APPROVAL`, kinds `held_for_approval` and `merge_needs_approval`). The
Task Manager makes no move on it and spends no tries. Needs you lists it for each person who may approve, and its
sentence says who that is and links the pull request. An author sees that their change waits, and no Merge.

Before a change waits, its row and its page say who it will wait for, and why, only to a person who may approve it
(`Approvals.offered`). Otherwise an author could see a spot check coming, close the change for nothing, and draw again
with a new task. An author who asks for the merge of such a change is answered as for any other, and the gate then
puts it to wait. A sysadmin's press puts it to wait at once. While the trust numbers can't be used, a dev's change
shows as waiting for a sysadmin, and every list still answers.

### Credentials

| Credential | Who can read it |
|---|---|
| Deployment keys and GitHub App keys | On the VM, root and the `mh` group, including `mh-svc`. Of these, the edge can read only `MH_SERVICE_KEY` |
| `MH_SESSION_KEY` | The edge, and anyone who can read Terraform state. Never the VM, so its code can't forge sessions |
| A user's model key | In production, the VM's account. The gateway reads it from the secret store. Postgres has its ID and last four characters |
| A user's GitHub token | Code with the database and `MH_GITHUB_TOKEN_KEY`. It's encrypted in Postgres |
| A run's grant key | Its sandbox. [Harness details](#harness-details) covers the harness token, which the agent must never read |

Never put secrets in prompts, task descriptions, logs or events. Event payloads aren't redacted. Only access rules
protect them. The VM's account can manage only secrets that start with `aiapi-`.
[Goals and planning](#goals-and-planning) says whose model keys pay and whose GitHub access is used.

### Code and outside text

- **Sandboxes** have no code-host, provider, REST API or Google Cloud credential.
- **Code hosts:** only the control plane writes to them. App tokens cover one repo for up to an hour, and clone tokens
  are read-only. User tokens are broader. [Run lifecycle](#run-lifecycle) has the approval rules for pushes and
  merges.
- **Host Git:** the Git directory is read-only in the sandbox, and host commands turn hooks off.
- **Local repos:** pushing to one runs its hooks on the host. Only `MH_SMOKE_REPO` and repos under
  `MH_LOCAL_REPO_ROOTS` are allowed, after symlinks are followed. Production sets no roots. The Task API checks this,
  and the run service checks again before clone and push.
- **Outside text:** prompts mark issues, findings and CI output as data, not instructions (`config/prompts/`).

## Deployment

Production runs the control plane on one [Google Cloud](#google-cloud) VM and the edge on Cloud Run. Each merge to
main that has [something to deploy](#deploys) updates the platform, edge and VM after the checks. A smoke task must
pass before the version is released, unless the kill switch is on or the scheduler is draining. `deploy/README.md`
has the steps for setup, pausing the deployment and restoring a snapshot.

### Production

The **platform** Terraform stack has the network, data disk, identities and secrets. The **release** stack has the VM,
the edge and any servers that hold only task sandboxes.

- **Linux users:** the API services and HTTP Gateway run as `mh-svc`. The worker, image builds, egress proxy, Temporal
  and migrations run as `mh`. Docker access is control of the VM, so `mh-svc` must never be in the `docker` group.
- **Network:** from outside the VM, only the edge's subnet can reach the API services. Google Cloud doesn't open the
  gateway's port. Before services restart, `host-firewall.sh` blocks new sandbox connections to the gateway and API
  services.

### Configuration and secrets

Each repo needs branch protection with required checks. Each gateway provider key needs a spend limit.

- **Settings:** check each one at startup. Use a default for a bad value only when that's safe, and report it
  (`fallback.py`). Stop if there's no default, or the default could cost money, widen access, change the model or hide
  a mistake. If you aren't sure, stop.
- **Environment:** `environment.py` declares each setting Muxxy reads from its environment once, with its default,
  and code calls the declaration (`environment.GATEWAY_URL()`) when it needs the value. `environment.for_child`
  builds a child process's environment. `tests/test_environment.py` fails any other module that reads `os.environ`.
- **Saved configuration:** [Muxxy's services](#muxxys-services) has the rules.
- **Secrets:** Terraform creates the session key, but never sees outside secrets' values. At each boot and update,
  `boot.sh` writes the VM's secrets to files. A required secret can't be missing, empty or unreadable. An optional one
  may be missing, but not unreadable. Either problem stops a boot or rolls back an update.
- **Gateway code:** the gateway has provider keys, but this repo's checks don't cover its code. The VM runs only the
  full SHA in `deploy/vm/gateway.ref`, never a branch.

### Deploys

One deploy runs at a time (`.github/workflows/deploy.yml`). It ships its own commit once that commit's checks pass,
even when newer merges land while it waits. The newest merge waits behind it and deploys next, and it replaces any
older merge still waiting to start.

A merge doesn't deploy if only `docs/`, `README.md` and `AGENTS.md` changed since the commit production runs
(`deploy/production_needs.py`). The VM and edge must both run that commit. Its deploy must have passed, and no later
one may have failed. If any of this is in doubt, the merge deploys. A deploy started by hand always runs.

1. **Check main.** Each of the five required checks must pass or be skipped at the commit. Main skips a check that
   passed on the pull request on the same files. It also skips one the change can't alter (`checks_scope.py`), if the
   commit before passed or skipped it. A check that failed or still runs there runs again, so a skip never hides a
   broken main (`main_checks.py`).
2. **Update the platform** if its plan changed and `platform_guard.py` allows it. Nobody reviews this plan, and a
   failed apply isn't rolled back. Add any new Google Cloud role the deploy needs in an earlier pull request.
3. **Build the edge image and move the VM.** The first apply changes only the VM (`-target`), and the update
   runs on it. The edge and the console move once the VM runs the commit, so the console never calls a route the
   running services lack. A VM that rolled back leaves both on the old commit. A deploy that starts the VM again
   waits first, for up to 5 minutes, for the VM to say its new boot began (`vm_await_change`). A restart at a new
   size alone deploys the commit the VM already ran, and until the startup script writes `running` the VM's report
   is still the last boot's. A report that never changes goes to the smoke task with a warning.
4. **Run the smoke task** with a $0.25 limit per try and at most two tries (`smoke.py`). A failure fails the deploy,
   which puts the VM back on the last commit whose smoke task passed. The task is skipped while the kill switch is on
   or the scheduler is draining. After a VM boot, a deploy's own drain that is still on fails the deploy. A person's
   drain does not.
5. **Publish `v<version>`.** Pull requests can change `versioning.py`, so it runs without cloud access or secrets in
   CI, and as `mh` on the VM. Both accept only a version from it.

- **Servers that hold only task sandboxes** are in the release stack, as `mh-server-1`, `mh-server-2` and so on. The
  VM is the main server. Only an ask adds or removes one (`restart.ask_servers`), and the next deploy does it:
  - Before anything moves, the deploy reads from Google Cloud which servers there are. If it can't, it stops. With no
    ask it passes the same ones on, each at its machine type (`deploy/added_servers.py`). So a merge never makes,
    changes or removes one.
  - Once the VM runs the commit, the deploy makes the servers the ask adds and removes the ones it leaves out. It
    removes a server only when no run is on it. It updates the running ones in place, all at once, and their task
    sandboxes keep running. The deploy then tells the scheduler which servers there are. The scheduler refuses a list
    that leaves out a server that still answers, unless an ask removes it (`servers.there_are`).
  - The smoke task and the edge come next. Only after them does the deploy wait for a new server's first boot, for up
    to 30 minutes. If the smoke task fails, each server goes back with the VM.
  - Trouble with one server stops nothing else. The deploy leaves alone a server it could update only by making it
    again, and one that Terraform's state lacks. The edge's plan leaves every server out. The deploy then fails at its
    end, and its issue names the server and what to do. Remove, on Scale and cost, mends the first: its removal is a
    plain delete, which the deploy makes. A server on another commit than the VM's gets no new run.
  - The last step tells the scheduler that the deploy is over, whatever came of it once it had signed in to Google
    Cloud.
  - Every step that can run long has a limit of its own. On each path of a deploy that updates the VM in place, they fit
    in the job's 360 minutes, GitHub's most (`tests/test_deploy_servers.py`). So a deploy that adds a server and runs
    long still opens its issue.
- **Platform guard:** it refuses to delete or replace anything except IAM members and firewall rules. It keeps the
  grants the deploy account needs. It also refuses to create or update any `*_iam_policy` or `*_iam_binding`, or
  change an `attribute_condition`. Apply a refused plan by hand with `make platform`.
- **Deploy access:** GitHub has no Google Cloud key. Only this repo's main branch can sign in as `mh-deploy-sa`, which
  can give itself any role in the project. Checks, reviews, the guard and [merge approval](#run-lifecycle) protect it.
- **Outside images:** `deploy/edge.Dockerfile`, `images/harness-pi/Dockerfile` and the sample egress proxy's
  Dockerfile pin each outside image as `name:tag@sha256:<digest>`. A tag can move; the digest can't. The digest is
  the multi-platform index's, so builds work on amd64 and arm64. To update a pin, change the tag and take the new
  digest from `docker buildx imagetools inspect name:tag`. Use the top-level `Digest:` line, not a platform's.
  `tests/test_deploy.py` fails if an outside image lacks a tag or digest.
- **This repo's own checks:** `control-plane.yml` runs the tests across the runner's cores. On a pull request it
  posts the coverage of the changed lines, and fails only on a type error the change adds (`deploy/type_ratchet.py`).
  `security.yml` runs `pip-audit` and `npm audit` at high severity on a pull request that changes what is installed,
  and runs them, CodeQL and a scan of the sandbox image each night. The workflows download the Temporal CLI at a
  fixed version and check its hash. Dependabot opens weekly pull requests for minor and patch versions
  (`.github/dependabot.yml`).

### Updates and rollback

`boot.sh` installs the tools it needs without running a downloaded script. It downloads the linux amd64 release
archives of uv 0.12.5 and the Temporal CLI v1.10.0 from GitHub, checks each against a SHA-256 hash, and unpacks them
into `/usr/local/bin` (Temporal's real path is `/usr/local/temporal/bin`, with a symlink). Temporal's hash is in
`boot.sh`. The one for uv is in `services.sh`, since a server that holds only task sandboxes installs uv too
(`boot-server.sh`). A wrong hash stops the boot, and the log names the file. The Ops Agent comes from Google's apt repository, with Google's
signing key in a keyring file (`signed-by=`), pinned to major version 2. If that install fails, the boot or update
logs it and goes on.

A normal deploy updates the VM by running `boot.sh` over SSH. Postgres, Temporal and running sandboxes stay up:

1. Tell System health the update started (`deploy_window started`), so a problem its restarts cause is the
   deploy's. It ends with `deploy_window ended`, saying `updated`, `rolled_back` or `failed`, and only when its
   start was sent. The update logs a failure to tell it and goes on.
2. Run `mh migrate` beside the services. Never restart the `mh-migrate` unit, because that stops the API services.
   A statement waits 5 seconds at most for a lock a running service holds, so the queries queued behind it never
   wait longer, and the migrate tries that migration again, up to 12 times (`migrations.locked`). Every try failing
   stops the update, which rolls back. The migrate sets a row rule again only on a table whose rule changed
   (`planner.row_rule_applied`): setting one takes a lock every query on the table waits behind.
   `tests/test_migrations_only_add.py` fails a migration that drops or renames what code still names, changes a
   column's type, makes a column required or adds a check, unless its `ALLOWED` list names it with why old code's
   writes still pass.
3. Rebuild changed images. Replace the gateway only if its commit, its unit or `gateway_serve.py` changed. A new
   gateway starts beside the old one, which finishes its calls.
4. Restart the event service, task service, planner, scheduler and worker, one at a time. Each must be healthy within
   60 seconds. The worker then has 60 more to show in Temporal's list of the `run-task` queue's pollers
   (`worker_polls`): one that crash-loops is active between its crashes, and never polls.

**Releases.** Each commit runs from a release of its own, `/opt/meta-harness-releases/<commit>`: a worktree of the
clone at `/opt/meta-harness`, with its own virtual environment. The units start from `/opt/meta-harness-current`, a
link to the running release. A process keeps the tree it started from until it restarts, so old code never reads a
new commit's files. An update makes the release first and moves the link once its migrations ran, before it
restarts anything, so an update that fails earlier leaves the running release as it was. A release is marked ready
only once its environment installed in full. The commit an update replaces, and rolls back to, is the one the link
names. The worker and the images unit start Python from the release's own path: Python finds its packages through
the path it was started by. Each release is in git's `safe.directory`, so System health can read its origin
remote. An update keeps the running release and the one it replaced, and removes the rest
(`deploy/vm/services.sh`). A command run by hand on the VM runs from `/opt/meta-harness-current`: the clone's own
environment is no longer updated.

**Gateway releases.** The gateway runs from a release too, `/opt/ai-api-unified-http-releases/<commit>`: a worktree
of its clone with its own environment and a copy of the launcher, so a slot never reads the meta-harness release
it started beside. It runs in one of two slots, `mh-gateway@1` and `mh-gateway@2`, and each slot's file
(`/etc/meta-harness/gateway-<slot>.env`) names its release. Each slot also listens on loopback on a port of its own,
8081 or 8082. `swap_gateway` in `services.sh` starts the idle slot and waits until its process listens on 8080 and
answers `/health` on its own port: on 8080 the kernel may hand the check to the old slot. It then enables the new
slot, and disables and stops the other one without waiting, whether it served or was restarting after a crash. A
slot still finishing an earlier swap's calls starts again once they end. The unit from before slots holds the port
alone, so the first swap stops it first and starts slot 1 once the port is free. A rollback puts the gateway back
after the other services, since it can wait minutes for running calls. It puts back the replaced release the same
way. A rollback of the first swap waits for the old unit to finish its calls while the slot serves, then checks
the clone out at the commit the old unit ran, stops the slots and starts the old unit once the port is free. An update keeps the releases the two slots name and removes the rest.

**When a deploy replaces the egress proxy.** Once the worker has restarted, `update_services` restarts `mh-egress`
when the proxy code (`samples/temporal-run-task/egress-proxy`), its unit or `samples/temporal-run-task/Makefile`
(which holds `EGRESS_ALLOW` and the image name) changed. `start_egress` in `stack.sh` then compares the running proxy
with what it would start: the image ID behind `$EGRESS_IMAGE`, `EGRESS_ALLOW` and `CONTROL_ALLOW`. A digest of them is
a label on the container. When they match, the proxy stays. When any differs, `start_egress` starts a new proxy beside
the old one, as `mh-egress-proxy-next`, and attaches it to every run's network under the name `mh-egress-proxy`. Once
it serves, the old proxy is renamed `mh-egress-proxy-retired-<time>` and the new one takes its name. Docker's DNS
follows the name. An old proxy that also answers to it as an alias is sent `SIGUSR1`, which closes its egress
listener, so a sandbox that tries it is refused and goes on to the new address. Either way a running sandbox's next
connection goes to the new proxy, and the old one keeps the connections it has open and its control listener. No task
waits for the replacement. The update then runs `stack.sh egress-retire` for the proxies retired before the worker
last started. It removes one as soon as it is stopped or has no open connection at two looks five seconds apart,
waiting up to a minute (`RETIRE_WAIT`). The worker reads the proxy's control address when it takes a run back, and it
restarted before this replacement, so the proxy this update retired stays for the next update. One still busy then
also stays, until an update finds it idle or six hours have passed since it retired. A rollback leaves a running proxy
as the update left it: an older `start_egress` would remove a proxy that differs, under every running sandbox. With
none running, the rollback starts one. The worker asks again over the moment of the rename, and takes every proxy off
a finished run's network. An update that changes none of those files leaves the proxy running. After the update, the
deploy reads the running proxy's image ID and settings and compares them with the expected ones. A difference fails
the update, the log names each setting that differs, and the rollback runs. Restarting a stopped proxy is not part of
the update.

**Rollback:** once `boot.sh` sets its rollback trap, a failed step puts back the earlier gateway commit and its
dependencies, points the link back at the earlier release and installs its units. It then restarts what the update
restarted (`deploy/vm/services.sh`). The update kept that release, so the rollback installs nothing for it. A commit
from before releases runs from the clone again, with its dependencies installed there.

- The database schema, environment file and App key files don't go back. Old code must work with them.
- A full boot has no rollback. After a rollback, the deploy still fails. VM metadata still names the failed commit, so
  a reboot before a fix starts that commit.

**VM replacement:** a new boot image or disk definition replaces the VM. A new machine type stops and resizes it. The
deploy first turns the [drain](#kill-switch) on and waits for the sandboxes alive, up to the longest profile's
`max_minutes` plus ten. A task between its runs has no sandbox, so the deploy does not wait for it. Then it continues,
even if that interrupts a sandbox, and its summary names each one. If it can't reach the VM, it doesn't wait.

**The drain's end:** the new VM's boot ends it. A deploy that fails or is canceled ends its drain in a step of its own.
If neither can, the drain ends by itself at its end time. `deploy.yml` works that time out: the wait, and the limits of
the steps from the drain to the VM's boot.

**The VM's size:** each deploy plans the VM at a size it works out first: the `machine_type` input of a manual Run
workflow, else the size the VM runs. So only a person who gives one changes it, and no page does. The deploy then drains
as above, stops the VM, changes it and starts it again. The release stack's `machine_type` default sizes only the first
VM. When Google Cloud cannot say what size the VM runs, the deploy stops before it changes anything.

**What goes wrong with the drain of a deploy** is an error in System health when it passed its end time, since its
deploy did not end it.

### Migrations and running workflows

Old and new code run together during an update, and old code uses the new schema after a rollback.

- **Migrations only add.** `mh migrate` applies each one once, in order and in its own transaction. A new column must
  allow null or have a default. Remove a column, table or event field in a later pull request, once no running code
  reads it.
- **Workflows must replay.** Use `workflow.patched("<change-id>")` to change which activities, timers, signals or
  child workflows run, or their order. In a later pull request, remove the old branch with `workflow.deprecate_patch`.
  First wait until no workflow from before the change is running. Record a history for each new path and keep the old
  ones. `tests/run_service/test_replay.py` tests them.

### Backups and recovery

The data disk has the only live copy of Postgres, Temporal's history, run workspaces and the gateway's files. Daily
snapshots are kept for 14 days, even if the disk is deleted.

- **Snapshot:** restoring a snapshot loses later changes. Follow `deploy/README.md`, and keep the old disk until the
  new one runs a whole task.
- **Database copy:** `make gcp-backup` saves and checks a copy outside the project, then prints the restore command.
  Only the current user can read it. It has no Temporal history, run workspaces or Secret Manager secrets.
  Keep `MH_GITHUB_TOKEN_KEY`, or restored GitHub connections won't work.

### Local development

`make up` and `make serve` start the control plane, except the worker. `make up` in `samples/temporal-run-task` adds
the worker, gateway and egress proxy. `make e2e` there uses a fake gateway. `make image-checks` runs this repo's
checks in a sandbox. If a check fails only there, fix the sandbox or image.

## Classes

The diagram shows the central base classes and protocols, and the tables list Muxxy's other classes and the records
they pass. Both leave out:

- code written as modules of functions: FastAPI services (`create_app`), Temporal activities and the database
  stores;
- API request models (`BaseModel`), exceptions and log formatters;
- protocols that only type an argument, though Parent names the ones a class meets;
- helpers private to one module, except `_Loop`, and fakes used in tests.

`Workflows` only types an argument, but it is listed because the supervisor reads Temporal through it.

### Base classes

- **`CodeHost`** (`code_hosts/base.py`) is the interface to the code host: repos, branches, pull requests, checks,
  merges and workflow files. `GitHub` is its one adapter, and `code_hosts.of(work)` gives it for a piece of work.
- **`Tracker`** is the interface to one issue tracker. Each adapter implements it, and Muxxy picks the adapter by goal
  or issue. `MakesEpics` and `ListsPeople` are optional. `WithOwn` combines a goal's tracker with Muxxy's own and
  forwards other calls, such as `people()`, to the goal's tracker.
- **`Remedy`** is an action the supervisor can take on a stuck task. `rules.decide` names the remedy by its ID.
  `Drive` is the base for remedies that send a task back to the queue. `Stronger` is the base for those that also
  use the complex tier.
- **`Stage`** is a step of `outbound.prepare`, which checks or changes text before it is posted. Its subclasses run in
  this order: `Redact`, `Deslop`, `Inert`, `Fit`, `Stamp`.

A solid line is inheritance. A dashed line means that a class has the protocol's methods without inheriting from it.

```mermaid
classDiagram
    direction TB
    class Tracker {
        <<protocol>>
        +list_open()
        +create_issue()
        +set_status()
    }
    class MakesEpics {
        <<protocol>>
        +create_epic()
    }
    class ListsPeople {
        <<protocol>>
        +people()
    }
    class GitHubTracker
    class JiraTracker
    class OwnTracker
    class WithOwn
    class Remedy {
        +of()
        +tries()
        +apply()
    }
    class Drive
    class Stronger
    class Stage {
        +applies()
        +run()
    }

    GitHubTracker ..|> Tracker
    JiraTracker ..|> Tracker
    OwnTracker ..|> Tracker
    WithOwn ..|> Tracker
    GitHubTracker ..|> MakesEpics
    JiraTracker ..|> MakesEpics
    WithOwn ..|> MakesEpics
    GitHubTracker ..|> ListsPeople
    JiraTracker ..|> ListsPeople
    OwnTracker ..|> ListsPeople
    Remedy <|-- Drive
    Drive <|-- Stronger
```

### Other classes

Each table covers the files directly in one package. Package and module paths start at `src/meta_harness/`, except
`images/harness-pi/server`. "Meets" means the class has the protocol's methods without inheriting from it. A class
name used more than once in the code has its module beside it.

#### Top-level modules (`src/meta_harness`)

| Class | Parent | Purpose |
|---|---|---|
| `AppConfig` | none (dataclass) | Identifies one owner's GitHub App and its key file. |
| `AsyncRetryTransport` | `httpx.AsyncBaseTransport` | Retries transient failures of async HTTP clients. |
| `CallProvenance` | none (dataclass) | Names one model call: its request ID, the model that answered, its exact version, and whether the gateway's cache gave the answer. |
| `Conversation` | none | Holds one spoken conversation with a model open: passes sound and frames, records its cost as it grows and ends it at a spend limit. |
| `EachTry` | `Protocol` | Signs each try of a call to another system, and hears what came of it. |
| `Ends` | none (dataclass) | Says what ends one kind of wait: an event, a time, a person or a question asked again. |
| `GitHubApps` | none | Gets installation tokens and makes GitHub REST calls. |
| `Migration` | none (dataclass) | Identifies a component's database migration file. |
| `Down` | none (dataclass) | Names an outside system that is down, since when, and how that is known. |
| `Health` | `dict` | Holds every outside system's state at one reading. |
| `OneOf` | none (dataclass) | Is a skill chain's step that holds several skills, of which an answer uses one. |
| `Pass` (`signals.py`) | none (dataclass) | Holds what a pass's code says wakes it, or why no event can. |
| `Place` | none (dataclass) | Names one place that makes work wait, the pass that looks at it, its kinds of wait and what ends each. |
| `Policy` | none (dataclass) | Sets HTTP retry attempts, delays and the overall deadline. |
| `Row` (`signals.py`) | none (dataclass) | Describes one change, its events, what Muxxy does next and who is told. |
| `Seen` | none (dataclass) | Records one give-up or success of an outside system. |
| `State` | none (dataclass) | Says whether one outside system is down, since when, and when it recovered. |
| `Step` (`skill_chain.py`) | none (dataclass) | Names one skill of a skill chain and what the request tells it. |
| `System` | none (dataclass) | Names one outside system, what it holds up and its status page. |
| `Reporter` | `logging.Handler` | Sends reportable log records as `service_problem` events. A library line that Muxxy's code logs again with its cause (`problems.SAID_AGAIN`) is not sent. |
| `RetryTransport` | `httpx.BaseTransport` | Retries transient failures of synchronous HTTP clients. |
| `Settings` | none (dataclass) | Holds the GitHub user connection's client credentials and token key. |
| `Socket` (`inbound.py`) | none | Reads and writes a WebSocket a caller opened on a service. A caller who has gone is a value it returns. |
| `Socket` (`remote.py`) | none | Holds an open WebSocket to another system, with the two errors every call to one has. |
| `Woken` | none (dataclass) | Tells a pass's turn what to look at: the goals, tasks, issues and repos the waking events named, or everything. |

#### `code_hosts`

| Class | Parent | Purpose |
|---|---|---|
| `CheckRun` | none (dataclass) | Describes one check run on the code host and how it ended: passed, failed or stopped, with why. |
| `ChecksState` | none (dataclass) | Summarizes a commit's checks and names those that failed. |
| `GitHub` | none; meets `CodeHost` | Calls GitHub for one piece of work, with the access its `Work` acts as. |
| `Published` | none (dataclass) | Returns the branch, commit, files and pull request `publish` made. |
| `PullRequest` | none (dataclass) | Describes a pull request's state and commits. |
| `Release` | none (dataclass) | Describes a repo's published release: its tag, page and time. |
| `Ticket` | none (dataclass) | Holds an issue's text and checks, read for a task. |
| `WorkflowChange` | none (dataclass) | Identifies an exact change to workflow files by digest. |

#### `config`

| Class | Parent | Purpose |
|---|---|---|
| `Job` | none (dataclass) | Describes a job that models do, and what it requires. |
| `Kind` | none (dataclass) | Defines a configuration kind, its first version and its checks. |
| `Numbers` (`config/trust.py`) | none (dataclass) | Holds the numbers a Muxxy dev's trust is worked out from. |

#### `costs`

| Class | Parent | Purpose |
|---|---|---|
| `Cost` | none (dataclass) | Stores one day's cost for a source, item and other dimensions. |

#### `edge`

| Class | Parent | Purpose |
|---|---|---|
| `Connections` | none | Asks the planner to make, check and renew a connected app's connection. |
| `Directory` | none | Decides who may sign in and who is an admin. |
| `Gate` | none | Lets a request to `/mcp` through once it says who the request is from. |
| `Provider` | the `mcp` library's `OAuthAuthorizationServerProvider` | Answers an app's sign-in: its client, its code and its tokens. |
| `Signer` | none | Signs and reads each value given to a connected app, with a key for its kind. |

#### `events`

| Class | Parent | Purpose |
|---|---|---|
| `CommitSignal` | none | Wakes tail handlers when an event append commits, and when it hears of commits again after a loss. |
| `EventClient` | none; meets `Events`, `EventReader` | Sends and reads events through the event service. |
| `EventType` | none (dataclass) | Defines an event version's schema and retention class. |
| `Follower` | none | Reads the live stream for one service and hands each event once to its kept answers and passes. |
| `NewEvent` | none (dataclass) | Carries an event to append. |

#### `outbound`

| Class | Parent | Purpose |
|---|---|---|
| `Checked` | `str` | Marks text that came through `prepare`, with its context. |
| `Context` (`outbound/__init__.py`) | none (dataclass) | Tells stages a text's destination, kind, source and provenance. |
| `Deslop` | `Stage` | Runs the writing pass on model-written text, titles included. |
| `Finding` (`outbound/findings.py`) | none (dataclass) | Holds one finding a review raised: what the reviewer recorded, its evidence, the passage it is about, and whether it waits for an answer. |
| `Fit` | `Stage` | Cuts text to the destination's limit. |
| `Inert` | `Stage` | Stops GitHub mentions and issue-closing references from acting. |
| `Lines` (`outbound/findings.py`) | none (dataclass) | Holds a finding's three plain lines and whether they passed the check. |
| `Redact` | `Stage` | Redacts credentials when the task policy turns redaction on, or the text's `Context` asks. |
| `Result` | none (dataclass) | Returns a stage's text and what it did. |
| `StageOutcome` | none (dataclass) | Records what one stage did, for the caller's report. |
| `Stamp` | `Stage` | Adds the provenance line last. |
| `Worded` (`outbound/findings.py`) | none (dataclass) | Returns a finding's lines, who wrote them, the answers written for its question and what the writer did. |

#### `planner`

| Class | Parent | Purpose |
|---|---|---|
| `Added` (`planner/trust.py`) | none (dataclass) | One new entry on a Muxxy dev's trust record, with their level before and after it. |
| `Answered` | none (dataclass) | Returns an Overview answer, its suggested steps and cost. |
| `Cache` | none | Briefly keeps the last successful reading of goal costs. |
| `Check` (`planner/check_limits.py`) | none (dataclass) | Names a check whose time limit is too low, with its limit and its usual time. |
| `Document` (`planner/document_review.py`) | none; meets `review_run.Subject` | Gives the review run what only a document has: its versions, where Muxxy read it, its prompt, reviewers and findings. |
| `Draft` | none (dataclass) | Suggests a goal from issues that share a label. |
| `Draft` (`planner/issue_builder.py`) | none (dataclass) | One issue to file: its key, text, labels and parent, what its provenance names, the goal that holds it or the person to assign, and a plan task's size. |
| `GoalsClient` | none | Calls the planner's goal endpoints. |
| `Deps` (`planner/stage_deps.py`) | none (dataclass) | What a goal's stage needs from the planner: the Task API, the event service, the goal's tracker, the goal's row, its first planning run, its served read, a hold on the goal for one step, and its turn now. |
| `Filing` (`planner/document_improve.py`) | none (dataclass) | One filing of a document's fix issue: the goal, its document, the fix and who asked for it. |
| `Fix` (`planner/document_fix.py`) | none (dataclass) | One fix of a goal's document as the planner keeps it: its review's round, its issue, task and pull request, where it stands and when its document was first read after it merged. Moved only by `document_fix.move`, as `FIX_MOVES` allows; `move_or_read` goes on from the row as another pass left it when that pass moved it first. A move the table does not list is a `FixMoveError`, a `Fault`. |
| `GoalType` (`planner/goal_types.py`) | none (dataclass) | One kind of goal: its stages, the stages it may stop after, and who may start it. |
| `Records` (`planner/issue_standing.py`) | none (dataclass) | What a goal's records say beside its row: its issues, what its planning waits on, and which run has which issues. |
| `Standing` (`planner/issue_standing.py`) | none (dataclass) | What moves an open issue with no task next: the mover, the line and the sentence. It names the need, system, planning run, time or issues a page links. |
| `OfStage` (`planner/goal_standing.py`) | none (dataclass) | What a goal working a stage of its document, or being planned, says of where it stands: its need's action, the sentences while it waits and while Muxxy works, the stage's name, and the sentences while a fix's pull request waits for its owner's merge. |
| `Stopped` (`planner/goal_standing.py`) | none (dataclass) | What a goal that stopped after a stage says of where it stands: the stage it stopped after, how that stage ended and what comes next. |
| `Known` | none (dataclass) | Gives the enrichment model what is known about a goal. |
| `File`, `Issue`, `Upload` (`planner/document_lives.py`) | none; meet `document_lives.Place` | Read a goal's document where it lives, tell an epic or issue the review's findings, say where it lives to its reviewer (`said_where`), say which file its fix's pull request changes (`Lands`), link that pull request (`link`) and record where the document lives once it merged (`after_merge`). `document_lives.read` is every read: it saves the text, gives its version and tells each `on_read` hook. |
| `Review`, `Improve` (`planner/stages.py`) | none; meet `stages.Stage` | The stages of a goal's document: each one's turn, need, standing, awaited kind and what the goal's read shows of it. `Improve` and `Plan` meet `stages.Follows`: the button that offers the stage after a stop. |
| `Lives` (`planner/specs.py`) | none (dataclass) | Where a goal's specification lives: a file with its repo and path, an issue with its ref, or an upload. |
| `Narratives` | none | Serves stored narratives, rewriting in the background when facts change. |
| `Need`, `Standing` (`planner/change_authors.py`) | none (dataclasses) | Say whose change to Muxxy's own repo a task's is, who must approve it and why. |
| `NewGoal` | none (dataclass) | Carries the values for creating a goal. |
| `NextSteps` | none | Serves a goal's What's left: its follow-ups, the issues it left, and the stored suggestions, rewritten in the background when facts change. |
| `Overview` | none | Keeps one Overview's report and its daily model costs. |
| `Overviews` | none | Keeps each owner's `Overview` separate, plus one over every goal. |
| `Part` (`planner/issue_builder.py`) | none (dataclass) | Says which part of a split an issue the builder filed is, of how many, and the earlier parts it waits for. |
| `Plan` | none; meets `review_run.Subject` | Gives the review run what only a plan has: its versions, prompt, reviewers and findings. |
| `Proposal` | none (dataclass) | Returns a proposed goal statement, its additions, questions and cost. |
| `Repo` | none (dataclass) | Describes a registered repo, its tracker and its checks. |
| `Reads` | none (dataclass) | Names the planner's own reads a conversation's tools answer from: the goal list, a goal's row, its plan and the search. |
| `Score` (`planner/trust.py`) | none (dataclass) | Gives a Muxxy dev's level, the share of their changes approved and how many it counts. |
| `Starts` (`planner/start_items.py`) | none | Starts one goal from items of another goal's What's left. |
| `Item`, `Started` (`planner/started_items.py`) | none (dataclasses) | Hold an item a goal was started from as it was shown, and the goal it started. |
| `Session` | none (dataclass) | Holds what one conversation's tools share: what they read through, the needs Muxxy described, the tools called, the goal or task the conversation is on and whether its console runs commands. |
| `Command` | none (dataclass) | One thing the console can do, as the console told a conversation: its id, label and sentence, what it takes and may be given, whether it asks first and whether it changes anything. |
| `Console` | none (dataclass) | Holds the console's side of one conversation's commands: the commands it sent, whether the person has spoken since the last one, the question not yet answered (`Asked`) and each run the console has yet to answer. |
| `Found` | none (dataclass) | Names the goal or the task a conversation's call was about, by its kind, its id and the title on its own row. |
| `Turns` | none (dataclass) | Follows the model's replies in a conversation and says whether a turn that ended was its whole answer to what the person last said. |
| `Took` | none (dataclass) | Holds what the planner made of one call in a conversation, and nothing the call was given. It names what the call was about (`Found`), the command, which of an amount and words it carried, and why it did not run. |
| `Line` | none (dataclass) | One thing Muxxy understood in a conversation, with none of the words. It is both the `understood` frame and a row of `planner.talk_line`, and holds its sentence for the person (`says`). |
| `Kind` (`planner/notices.py`) | none (dataclass) | One kind of notice for one person: its line, or what makes the line from its facts. It also says whether the console celebrates it. |
| `Sized` | none (dataclass) | Reports an issue's size, missing parts and suggested split. |
| `Sound` | none (dataclass) | Separates a plan's sound part from what is left out. |
| `SpecDraft` | none (dataclass) | Returns a goal title and statement drafted from a specification. |
| `SweepResult` | none (dataclass) | Reports what a sweep did with a goal's issues and tasks. |
| `Title` | none (dataclass) | Returns a model-written goal title and its cost. |
| `Told` | none (dataclass) | Describes the status and comment to send to an issue. |
| `TooLow` | none (dataclass) | A repo's time limits that are too low: each check once, the tasks that wait on them, the goal its need is under and the open issue that raises each. |
| `Tool` | none (dataclass) | Names one thing Muxxy can find out in a conversation: its schema and what answers a call. |
| `Who` | none (dataclass) | Identifies an issue's assignee and where the name came from. |
| `Known` (`planner/plan_waits.py`) | none (dataclass) | What the planner's records say of one issue a plan waits on, before Muxxy reads its tracker. |
| `Waits` (`planner/plan_waits.py`) | none (dataclass) | Works out where each issue a plan waits on stands, adds one to the goal, and starts the plan's tasks without one. |
| `Written` (`planner/issue_builder.py`) | none (dataclass) | Returns each issue filed, one or a split's parts in order, and what each one's move and assignment came to. |
| `Written` (`planner/overview.py`) | none (dataclass) | Returns an Overview report and its cost. |
| `Written` (`planner/updates.py`) | none (dataclass) | Returns a goal update and its cost. |

#### `run_service`

| Class | Parent | Purpose |
|---|---|---|
| `_Loop` | none | Carries pull request, head and spend through the review loop. |
| `ActingInterceptor` | `Interceptor` | Sets the acting operator around each Temporal activity. |
| `Again` | none (dataclass) | Reports the checks run again on a commit, and the workflow runs GitHub refused. |
| `ApprovalDue` | none (dataclass) | Tells a workflow whether a change to Muxxy's own repo waits for a person, was approved or needs nobody. |
| `ApprovalRequest` | none (dataclass) | Asks that about one task's pull request. |
| `Attempt` | none (dataclass) | Records one attempted candidate and how its outcome was read. |
| `AttemptRecord` | none (dataclass) | Records a run in the run table and an event. |
| `Base` | none (dataclass) | Reports base-branch checks, including those this look reran. |
| `BaseChecksRequest` | none (dataclass) | Names the base and sandbox for running checks. |
| `BaseChecksResult` | none (dataclass) | Reports failed base checks, and whether any lack a result. |
| `BaseHealth` | none (dataclass) | Reports base checks to workflows from before `base-repair`. |
| `BaseHealthRequest` | none (dataclass) | Asks for base checks in workflows from before `base-repair`. |
| `BaseRepair` | none (dataclass) | Tells a merge the base's state and how long to wait. |
| `BaseRepairRequest` | none (dataclass) | Asks about the base before a task merges. |
| `BaseRequest` | none (dataclass) | Asks to bring base commits into a pull request's branch. |
| `BudgetHold` | none (dataclass) | Marks a running task as waiting on an operator, or not. |
| `Candidate` | none (dataclass) | Pairs a harness profile with a model for a run. |
| `Change` (`run_service/change_facts.py`) | none (dataclass) | Holds a pull request as the code host has it now: its head, base and files. |
| `ChecksRequest` | none (dataclass) | Asks for the checks on a commit, with the pull request whose head may have moved. |
| `ChecksResult` | none (dataclass) | Reports how a commit's checks ended, or that they're pending, with the base's failures and the stopped checks apart. |
| `CleanupResult` | none (dataclass) | Reports a run's grant spend after its cleanup. |
| `CommentRequest` | none (dataclass) | Asks to comment on a task's pull request. |
| `Decision` (`run_service/change_gate.py`) | none (dataclass) | Says whether a change to Muxxy's own repo may merge, and who approved it or must. |
| `DeliverRequest` | none (dataclass) | Carries an operator's message to a run. |
| `Earlier` | none (dataclass) | Holds what a task ran again before: re-runs since a person's retry, and starts at a commit. |
| `FailedBaseCheck` | none (dataclass) | Describes a failed base check and its final output. |
| `FailedCheck` | none (dataclass) | Gives a fix run a failed check's summary and log, or the time limit that stopped it. |
| `FollowUpsRequest` | none (dataclass) | Asks which findings concern code an earlier review passed. |
| `GoalBudget` | none (dataclass) | Gives a run its goal's budget and current spend. |
| `HarnessRequest` | none (dataclass) | Carries the inputs for a harness run. |
| `HarnessResult` | none (dataclass) | Returns the harness server's outcome and usage for a run. |
| `LoopPromptRequest` | none (dataclass) | Carries what review, fix and already-done prompts are built from. |
| `Merge` (`run_service/merge_as.py`) | none (dataclass) | Holds GitHub's answer to a merge, and which sysadmin approved it when their connection didn't make it. |
| `MergeChecksRequest` | none (dataclass) | Asks to wait for a merge commit's checks. |
| `MergeRequest` | none (dataclass) | Asks to merge a pull request at its reviewed head. |
| `MergeResult` | none (dataclass) | Reports whether a pull request merged, or what stopped it. |
| `OperatorMessage` | none (dataclass) | Carries an operator's message or stop request to a task. |
| `PostReviewRequest` | none (dataclass) | Asks to post a review on a pull request. |
| `PreparedRun` | none (dataclass) | Returns a task's prompt and any pinned candidates. |
| `Provenance` | none (dataclass) | Identifies where an outbound post came from. |
| `PublishedRecord` | none (dataclass) | Records a task's published branch and pull request. |
| `PublishRequest` | none (dataclass) | Asks the publish activity to publish a run's work. |
| `PublishResult` | none (dataclass) | Returns the publish activity's branch and pull request. |
| `Resources` | none (dataclass) | Limits the resources of one per-run sandbox. |
| `RestartRequest` | none (dataclass) | Names the pull request and branch to close before starting over. |
| `ResumeState` | none (dataclass) | Gives a requeued task its pull request and earlier runs, and the run a retry goes on from. |
| `ReviewPolicy` | none (dataclass) | Holds the review rules and available reviewer candidates. |
| `RouteRecord` | none (dataclass) | Records a routing decision in its table and an event. |
| `RouteRequest` | none (dataclass) | Gives the router a prompt, floor, ceiling and task. |
| `RouteResult` | none (dataclass) | Returns the router's tier, candidates and confidence. |
| `RunPromptRecord` | none (dataclass) | Records one run's prompt, kind and template. |
| `RunProvenance` | none (dataclass) | Records where one run of a task came from. |
| `RunTask` | none | Runs a task as a Temporal workflow. |
| `RunTaskInput` | none (dataclass) | Starts a `RunTask` workflow, without secrets. |
| `RunTaskResult` | none (dataclass) | Returns a workflow's outcome, attempts and spend. |
| `Sandbox` | none (dataclass) | Gives a sandbox's address, token and control proxy. |
| `Section` | none (dataclass) | Holds a pull request description's summary and its source. |
| `SecurityRequest` | none (dataclass) | Names the workflow change or pull request to review. |
| `SecurityResult` | none (dataclass) | Says whether a review passed, is needed or can't give a verdict. |
| `SecurityVerdict` | none (dataclass) | Carries a security review's verdict on its exact subject. |
| `StoppedCheck` | none (dataclass) | Names a check that stopped, why, its time limit, its usual time and the step that was running. |
| `SlotRequest` | none (dataclass) | Asks for the sandbox slot of one run of a task. |
| `TaskOrigin` | none (dataclass) | Identifies a task's goal, issue and parent task. |
| `TaskSpec` | none (dataclass) | Gives `RunTask` a task from the task service. |
| `TaskStatusRequest` | none (dataclass) | Asks to set a task's status, reason and pull request. |
| `Verdict` | none (dataclass) | Holds a kept security review's result, findings and reviewer. |

#### `scheduler`

| Class | Parent | Purpose |
|---|---|---|
| `Admission` | none | Decides which queued tasks to start, and starts them. |
| `AdmissionResult` | none (dataclass) | Reports the tasks an admission pass changed or held. |
| `Hold` | none (dataclass) | Explains why an admission pass didn't start a task. |
| `SchedulerClient` | none | Asks the scheduler for a run's sandbox slot and gives it back. |
| `Standing` | none (dataclass) | Holds the slots as one pass finds them: how many each task holds, and the runs that wait. |
| `WaitingRun` | none (dataclass) | Names a run that waits for its sandbox's slot. |

#### `supervisor`

| Class | Parent | Purpose |
|---|---|---|
| `CheckFailure` | none (dataclass) | Says whose a pull request's check that did not pass is, the next step, and the cause. |
| `Decision` | none (dataclass) | Says who has a task, why, and what comes next. |
| `Facts` | none (dataclass) | Gives `rules.decide` the state of a task. |
| `PassResult` | none (dataclass) | Reports what a supervisor pass did. |
| `Reviews` | none (dataclass) | Summarizes the results of a task's reviews. |
| `Standing` | none (dataclass) | Holds a task's situation as saved by the last pass. |
| `Supervisor` | none | Checks open tasks and applies remedies to stuck ones. |
| `TemporalWorkflows` | none; meets `Workflows` | Reads the state of a task's workflow from Temporal, and cancels it when the task's pull request ended outside Muxxy. |
| `WorkflowUnreachable` | `OutsideError` | Says Temporal did not take the supervisor's cancel of a task's workflow. |
| `Workflows` | `Protocol` | Gives the supervisor the state of a task's workflow, and stops its run when its pull request ended outside Muxxy. |

#### `supervisor/remedies`

| Class | Parent | Purpose |
|---|---|---|
| `CancelForGoal` | `Remedy` | Cancels an ended goal's unstarted task, or a canceled goal's running one. |
| `Context` (`supervisor/remedies/__init__.py`) | none (dataclass) | Gives a remedy the task, decision and supervisor's clients. |
| `EndAtPullRequest` | `Remedy` | Ends a task with no running workflow to match its merged or closed pull request. |
| `EndHold` | `Remedy` | Ends a budget hold when no allowed raise can lift it. |
| `FixAgain` | `Stronger` | Repeats the review loop, with its fix runs routed to the complex tier and its first fix run told the earlier rounds. |
| `Merge` | `Drive` | Sends a task back to merge its pull request. |
| `Outcome` (`supervisor/remedies/__init__.py`) | none (dataclass) | Reports what a remedy did and what comes next. |
| `RaiseLimit` | `Remedy` | Raises a held task's spend limit within its bounds. `will_raise` is the one rule for whether it will, and `for_page` serves it. |
| `Recover` | `Remedy` | Requeues a task without a workflow, or finishes its requested cancellation. |
| `Retry` | `Drive` | Runs a task again after a failure on the system's side. |
| `RetryStronger` | `Stronger` | Runs a failed task again on the complex tier. |
| `Review` | `Drive` | Sends a task back for another review. |
| `StartOver` | `Drive` | Closes the pull request and restarts from the current default branch. |
| `StopAtPullRequest` | `Remedy` | Stops the run of a task whose pull request merged or closed outside Muxxy, so the run ends the task as that end. |
| `Wait` | `Remedy` | Leaves a task alone until the next supervisor pass. |

#### `tasks`

| Class | Parent | Purpose |
|---|---|---|
| `Approvals` (`tasks/approval_api.py`) | none | Serves the presses on a change that waits for an approval, and what its approver reads. |
| `Approver` (`tasks/approvals.py`) | none (dataclass) | Names who approved a change, and what let them. |
| `Caller` | none (dataclass) | Identifies a Task API caller and the actor for audit events. |
| `Held`, `Shown` (`tasks/approvals.py`) | none (dataclasses) | Say whether an approval covers a change now, and what its approver was shown. |
| `NewTask` | none (dataclass) | Carries the values for creating a task. |
| `Press` (`tasks/approval_api.py`) | none (dataclass) | One press a person may make, with the change as it was read for it. |
| `TaskClient` | none; meets `TaskPages` | Calls the Task API to create, read and change tasks. |

#### `trackers`

| Class | Parent | Purpose |
|---|---|---|
| `Connections` | none | Shares Jira's HTTP client for each event loop among adapters. |
| `Issue` | none (dataclass) | Holds an issue's content and state in one common form. |
| `Marked` | none | Remembers labeled issues to avoid repeating label calls. |
| `Setting` | none (dataclass) | Describes a tracker setting in the console form. |
| `Site` | none (dataclass) | Holds the Jira site's configuration and project settings. |
| `Source` | none (dataclass) | Says which repos and tracker settings a goal uses. |
| `Supported` | none (dataclass) | Registers a tracker, its settings and its adapter builder. |
| `Trackers` | none; meets `MakesEpics`, `IssueWriter` | Sends calls to the right tracker by issue, goal or default. |

#### `images/harness-pi/server` (TypeScript)

| Class | Parent | Purpose |
|---|---|---|
| `EventLog` | none | Keeps run events in memory and notifies listeners. |
| `Harness` | none | Manages pi and the runs in its sandbox. |
| `RunRecord` | none | Records a run's actions for a fallback summary. |
