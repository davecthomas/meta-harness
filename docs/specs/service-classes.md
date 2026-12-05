# One interface for each class of service

Each kind of thing Muxxy does in many places (call an AI model, call an outside API, report an error, spend money,
run a background pass) goes through one interface that does it the same way for every caller. A caller says what it
wants. The interface supplies everything the call needs. A check on the source fails any file that goes around it.

## Problem

On 2026-12-05 Muxxy Health had written no summary on any of its 53 problems. One AI call named nobody to pay for
it, a guard refused it, and no page said why. The cause is wider than that call: most classes of service in Muxxy
have no common interface, so each feature builds its own copy, and each copy holds only the rules its author
remembered.

Three classes are built the strong way today, and none of them has had this kind of fault:

- **Issue trackers.** One `Tracker` interface (`trackers/base.py`), with GitHub, Jira and Muxxy's own as adapters.
- **Text posted for people.** `outbound.prepare`; the adapters refuse text that skipped it.
- **HTTP retries.** `retrying.transport`; a test fails a client built without it.

Each has one interface, every caller on it, and a check that fails code going around it. That is the standard this
spec sets for every class.

## The classes, as the code stands

Counts are from `src/meta_harness` and `console/src` on 2026-12-05.

| Class | Today | State |
|---|---|---|
| AI model calls | 12 files each build the request, the client, the status check, the cost read and their own error class. 3 of the 12 are held to a spend limit. Whose key pays is a hidden value | Missing |
| Speech and embeddings | One hand-built caller each (`planner/speech_api.py`, `planner/embeddings.py`) | Missing |
| Spend and limits | 4 tables (`costs.daily_cost`, `planner.health_spend`, `planner.narrative_spend`, `run_service.run_cost`) written from 6 places. Each feature has its own limit code or none | Missing |
| Work context: who it is for, who pays, who it acts as | 5 hidden values (`user_keys._payer`, `owners._asking`, `_admin`, `_named`, `acting._acting`) and 3 startup hooks. "Nobody asking" reads every user's rows. An empty identity acts as the GitHub App. A service that never installs the payer lookup uses the deployment's keys | Missing |
| Background passes | 45 `while True` loops. 205 places catch every error and go on, and each decides by itself whether to log it, mark it or show it | Missing |
| Outbound HTTP calls | 37 clients in 34 files. Retries are common. Timeouts (8 different values), status checks (58), `except httpx` (45) and the error raised are each caller's own | Weak |
| Errors | 50 error classes. 305 `HTTPException` raises in 36 files pick their own status code and wording. 3 exception handlers. 226 log calls, 67 with a problem mark | Weak |
| Inbound API | 187 routes in 39 files. Sign-in is a shared dependency. What a route answers on failure is written per route | Weak |
| Code host | `run_service/code_host.py` does most of it. 4 files call GitHub's API. `CodeHost` and `Host` are separate interfaces in 2 files | Weak |
| Calls between Muxxy's services | `TaskClient`, `GoalsClient` and `EventClient` exist. The planner's address is read in 26 places and the task service's in 7 | Weak |
| Settings | Config kinds are checked at startup and fall back safely. The environment is read 120 times in 56 files | Weak |
| Database access | `db.connect` 299 times in 70 files, a pool 90 times. Each query that returns users' rows adds its own filter from the hidden "asking" value | Weak |
| Events | One `EventClient`. `Events` is declared again as a small interface in 4 files | Fair |
| Console calls and errors | One `call` (178 uses, 1 raw `fetch`). Errors go through `ErrorAlert` in 40 files. 290 `useEffect` loads and 25 `setInterval` polls are each page's own | Fair |

## What every interface gives

Each class gets a module that is the only door to that service. The door:

1. **Takes what the caller wants and nothing else.** A feature never builds a client, reads an address or a key,
   picks a timeout or parses a status.
2. **Requires what the call cannot run without.** A fact such as who the work is for is an argument with no default.
   Code that leaves it out does not pass the type check.
3. **Does the shared work the same way every time.** Retries, limits, cost, the writing rules, redaction.
4. **Fails one way.** One error type for the class, carrying what happened and what to do, that the API layer turns
   into one answer and the page draws through one component.
5. **Leaves a record.** Every refusal and failure is recorded with its reason where the page that waited can show
   it.
6. **Is enforced.** A check over the source fails a file outside the module that reaches the service directly.

## The interfaces

### AI services

One module, `meta_harness/ai`, for every way Muxxy reaches a model.

- `ai.ask(work, job, prompt, schema)` for a structured answer, `ai.write(work, job, prompt)` for prose,
  `ai.hear(work, audio)` for speech, `ai.embed(work, texts)` for vectors.
- The job (`config/ai_models.py`) decides the model and its fallbacks. `work` decides whose key is used.
- Each call is checked against the spend limit before it is sent and recorded after.
- Prose a person will read goes through the writing rules inside the call.
- One `AiError`. The twelve per-feature error classes go.
- The run sandbox's grants are issued by the same module, so one place knows every path to a model.

### Spend

One ledger and one limit check, `meta_harness/spend`.

- `spend.allow(work, purpose, expected)` answers yes or the reason no, from the limits that apply: the goal's, the
  user's, the feature's, the month's.
- `spend.record(work, purpose, usd)` writes one row. Costs by goal, by day and by feature are read from that ledger.
- Only `ai` and the run service call it. A feature has no spend code.

### Work context

One value, `Work`, passed explicitly.

- It holds who the work is for, who pays and who it acts as on the code host.
- It is made three ways: from a signed-in request, from a goal, or as the deployment's own work, by name.
- `ai`, the code host, the trackers and every query for users' rows take it. The five hidden values and the three
  startup hooks go.

### Outbound HTTP

One client builder, `meta_harness/http`, on top of `retrying`.

- A caller names the service it is calling and gets a client with that service's address, credentials, timeout and
  retry policy.
- An answer is returned as data or raised as one `Unreachable` or `Refused` error naming the service, with the
  remedy. No caller reads a status code.
- Outages are reported to `outside` from here.

### Errors

One error family and one path to a person.

- `MuxxyError(what, do, kind)`: what happened, what to do, and whether it is the user's to fix, a setting, an
  outside system or a fault in Muxxy.
- One handler turns it into the API's answer, with its status from its kind. Routes raise the error and never an
  `HTTPException`.
- The same error, logged, carries its problem mark from its kind, so Muxxy Health needs no per-call marking.
- The console draws it through one component.

### Background passes

One runner, `meta_harness/passes`.

- A pass is registered with its name, how often it runs, and the `Work` it runs as.
- The runner times it, catches its failure, records it once with its reason, and says on the page that shows the
  pass's results when it last ran and why it last failed.
- No feature writes a loop or a catch-all.

### The rest

- **Code host.** One `CodeHost` interface taking `Work`, with GitHub as its adapter, as trackers have.
- **Calls between services.** The three clients become the only way one service calls another, built on `http`.
- **Settings.** One typed read for each setting. The environment is read in one module.
- **Database.** One way to open a connection, and one query helper that scopes users' rows from `Work`.
- **Inbound API.** Routes declare what they need and return data. Sign-in, `Work` and errors are supplied.
- **Console.** One hook for loading and refreshing data in place of each page's own effect and timer.

## Priority and pattern

Ranked by the harm a missed rule does and how many callers can miss it. The pattern is the one that fits the need,
and it differs by class.

| # | Class | Why this rank | Pattern | Why this pattern |
|---|---|---|---|---|
| 1 | Work context | Two defaults fail open: every user's rows, and writes as the GitHub App | A required value object, built only by three named constructors | The need is a fact that must travel with the work. An object passed as an argument cannot be forgotten; a hidden value can |
| 2 | AI services | 12 copies, no shared limits, the fault that started this | A facade: one small module with four functions | The gateway already hides the providers, so adapters would add nothing. Callers need one simple front |
| 3 | Spend | Money, and 9 of 12 AI callers have no limit | An append-only ledger and a chain of limit rules | Limits stack (goal, user, feature, month) and each can say no. One ledger makes every cost report agree |
| 4 | Errors | 305 hand-written failure answers decide what a person reads | A small class hierarchy, a base and four kinds, with one translator at the API edge | The kinds differ in who fixes them, which is what subclasses are for. One translator keeps wording and status in one place |
| 5 | Background passes | A failed pass is silent, which hid the summaries for a day | A registered job runner | Every pass has the same life: start, time, catch, record, wait. Only the body differs |
| 6 | Outbound HTTP | 37 clients, each reading status and choosing timeouts | A client factory keyed by service name, wrapping the retry transport | The differences between services are data (address, key, timeout), so they belong in a table, not in code |
| 7 | Code host | Identity is hidden, and two interfaces overlap | An interface with an adapter, as trackers have | A second host is plausible, and the tracker design is proven here |
| 8 | Database rows by user | Each query adds its own filter | A query helper that takes `Work` | The filter is the same rule everywhere and should be written once |
| 9 | Settings | 120 direct reads of the environment | One typed settings object per service, read at startup | A setting has a name, a type and a default. Reading it in one place lets startup check all of them |
| 10 | Calls between services | Addresses read in 33 places | Thin typed clients built by the HTTP factory | Three clients exist. The work is moving callers onto them |
| 11 | Inbound API | Per-route failure answers | Injected dependencies for sign-in and `Work`, plus the error translator | The framework already supports this. No new structure is needed |
| 12 | Console loading | 290 effects and 25 timers | One data hook | Loading, refreshing and failing are the same on every page |

Trackers, text for people and retries stay as they are. Events needs only its four duplicate interfaces replaced by
the one in `events/client.py`.

## Order of work

Priority says what matters most. The build order differs where one class depends on another. Each step ends with
every caller moved and the check turned on.

1. Work context, starting with the two fail-open defaults.
2. Errors, since every later interface raises them.
3. Outbound HTTP.
4. Spend.
5. AI services, on top of 1 to 4.
6. Background passes.
7. Code host, then database rows by user.
8. Settings, calls between services, inbound API, console loading.

## Checks

- For each class, a test over the source that fails a file outside the class's module that reaches the service.
- For each class, a test that every caller in the code today is on the interface, so a half-moved class fails.
- The existing checks for trackers, outbound text and retries stay as they are.
