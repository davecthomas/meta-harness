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

## Order, and why

The order is by layer: a class comes after every class it calls. The foundations are built first, each once, and
every later class reuses them. Where two classes sit on the same layer, the one whose missing rule does more harm
goes first. Work context is third for that reason: it needs only errors, and its two fail-open defaults are closed
before anything else moves onto it.

Each class has a short spec in `docs/specs/service-classes/`. It gives the problem, the scope, the pattern and a
hint at the interface. The design inside the interface is the implementer's.

| # | Class | Pattern | Built on |
|---|---|---|---|
| 1 | [Errors](service-classes/01-errors.md) | Small class hierarchy, one translator | nothing |
| 2 | [Settings](service-classes/02-settings.md) | One typed object per service | 1 |
| 3 | [Work context](service-classes/03-work-context.md) | Required value object, named constructors | 1 |
| 4 | [Outbound HTTP](service-classes/04-outbound-http.md) | Client factory keyed by service | 1, 2 |
| 5 | [Database access](service-classes/05-database.md) | Connection helper, scoped query helper | 1, 2, 3 |
| 6 | [Calls between services](service-classes/06-service-clients.md) | Thin typed clients | 1 to 4 |
| 7 | [Spend](service-classes/07-spend.md) | Append-only ledger, chain of limit rules | 1, 2, 3, 5 |
| 8 | [AI services](service-classes/08-ai-services.md) | Facade | 1 to 4, 7 |
| 9 | [Code host](service-classes/09-code-host.md) | Interface with an adapter | 1 to 4 |
| 10 | [Background passes](service-classes/10-background-passes.md) | Registered job runner | 1, 2, 3, 5 |
| 11 | [Inbound API](service-classes/11-inbound-api.md) | Injected dependencies, the error translator | 1, 3 |
| 12 | [Console loading](service-classes/12-console-loading.md) | One data hook | 11 |

Each class is finished, with every caller moved and its check on, before the next one starts.

## Tests

A rule is tested once, where it lives. Today each feature's tests prove again that its own copy retries, refuses a
bad status, names a payer, holds a limit and words its failure. Once a class has its interface:

- The interface has the full tests: every failure, every limit, every kind of caller.
- A feature's tests cover what the feature decides, with the interface replaced by a fake that the class ships.
- Tests that only proved a feature's copy of a shared rule are deleted with the copy.

The suite is 3,707 tests on 2026-12-05. How many go is measured class by class as each one lands.

## Checks

- For each class, a test over the source that fails a file outside the class's module that reaches the service.
- For each class, a test that every caller in the code today is on the interface, so a half-moved class fails.
- The existing checks for trackers, outbound text and retries stay as they are.
