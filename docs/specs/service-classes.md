# One interface for each class of service

Each kind of thing Muxxy does in many places (call an AI model, call an outside API, report an error, spend money,
run a background pass) goes through one interface that does it the same way for every caller. A caller says what it
wants. The interface supplies everything the call needs. A check on the source fails any file that goes around it.

## Problem

On 2026-12-05 Muxxy Health had written no summary on any of its 53 problems. One AI call named nobody to pay for
it, a guard refused it, and no page said why. The cause is wider than that call: most classes of service have no
common interface, so each feature builds its own copy, and each copy holds only the rules its author remembered.

Three classes are built the strong way today: issue trackers (`trackers/base.py`), text posted for people
(`outbound.prepare`) and HTTP retries (`retrying.transport`). Each has one interface, every caller on it, and a
check that fails code going around it. This spec sets that standard for every class.

## What every interface gives

1. **Takes what the caller wants and nothing else.** A feature never builds a client, reads an address or a key,
   picks a timeout or parses a status.
2. **Requires what the call cannot run without.** Who the work is for is an argument with no default.
3. **Does the shared work the same way every time.** Retries, limits, cost, redaction.
4. **Fails one way.** One error family, carrying what happened and what to do.
5. **Leaves a record.** Every refusal and failure is recorded with its reason where the page that waited can show
   it.
6. **Is enforced by a ratchet.** A check over the source fails a file outside the module that reaches the service.
   Files not yet moved are on a list that may only shrink, as `deploy/type_ratchet.py` does for types. A class is
   done when its list is empty.

## Order, and why

The order is by layer: a class comes after every class it calls, so each foundation is built once and reused.
Where two sit on the same layer, the one whose missing rule does more harm goes first.

Each class has a short spec. It gives the problem, the scope, the pattern and a hint at the interface. The design
inside the interface is the implementer's.

| # | Class | Pattern | Built on | Pages |
|---|---|---|---|---|
| 1 | Errors (built: [design](../technical-design.md#errors-and-costs)) | Class hierarchy, a translator at each edge | nothing | 0.4 |
| 2 | Settings (built: [design](../technical-design.md#configuration-and-secrets)) | One typed, declared object per service | 1 | 0.3 |
| 3 | Work context (built: [design](../technical-design.md#accounts-github-access-and-keys)) | Required value object, named constructors | 1 | 0.4 |
| 4 | [Outbound HTTP](service-classes/04-outbound-http.md) | Client factory over the retry transport | 1, 2 | 0.4 |
| 5 | [Database access](service-classes/05-database.md) | Row-level security, one session helper | 1, 2, 3 | 0.4 |
| 6 | [Calls between services](service-classes/06-service-clients.md) | Thin typed clients | 1 to 4 | 0.3 |
| 7 | [Spend](service-classes/07-spend.md) | Chain of limit rules over running totals | 1, 2, 3, 5 | 0.4 |
| 8 | [AI services](service-classes/08-ai-services.md) | Facade | 1 to 4, 7 | 0.5 |
| 9 | [Code host](service-classes/09-code-host.md) | Interface with an adapter | 1 to 4 | 0.4 |
| 10 | [Background passes](service-classes/10-background-passes.md) | Registered job runner | 1, 2, 3, 5 | 0.4 |
| 11 | [Inbound API](service-classes/11-inbound-api.md) | One middleware, shared dependencies | 1, 3 | 0.3 |
| 12 | [Console loading](service-classes/12-console-loading.md) | Query cache, invalidation by key | 11 | 0.4 |

A page is 500 words. This overview is 1.6 pages.

A class's interface and ratchet land first, and its callers move in small pull requests after. The next class
starts once the interface it needs is live. A class's hidden values or old copies are deleted when their last
reader moves.

## Tests

A rule is tested once, where it lives. Once a class has its interface:

- The interface has the full tests: every failure, every limit, every kind of caller.
- A feature's tests cover what the feature decides, with the interface replaced by a fake the class ships.
- Tests that only proved a feature's copy of a shared rule are deleted with the copy.

## Measured for each class

Before and after each class, non-blank lines on main: Python source, Python tests, console source, console tests,
and the number of Python tests. The baseline on 2026-12-05, at `49d3cbef`: 59,045, 44,938, 31,707, 18,326, and
3,707 tests.

## Seen and left for later

These repeat by hand and have no spec yet: connecting to Temporal (4 files), Google Cloud credentials (3 files),
and running a child process with the parent's environment (3 files).
