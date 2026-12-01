# Meta-Harness Technical Design

## Scope

The meta-harness turns a goal's tracker issues into AI coding tasks across one or more repos. It runs each task in
isolated sandboxes, on a harness profile and model that fit it. One task's failure leaves the others running.

### Components

| Component | What it does | Code |
|---|---|---|
| **Meta-harness control plane** | | `src/meta_harness/` |
| Task service | Accepts and tracks tasks and serves the Task API. | `tasks/` |
| Planner | Plans goals and turns their issues into tasks. | `planner/` |
| Meta-harness scheduler | Admits queued tasks, acts on cancels, and owns the kill switch. | `scheduler/` |
| Supervisor | Moves the open tasks no one else has. Runs in the planner's process. | `supervisor/` |
| Meta-harness run service | Runs each task as a RunTask Temporal workflow. | `run_service/` |
| Event service | Holds the ordered record of every domain event. | `events/` |
| Operator console | The operators' web app. | `console/`, `edge/` |
| Configuration | Checks, versions and serves configuration, in the planner's process. | `config/` |
| **ai-api-unified library**, in the run service process | | the `ai-api-unified` repo |
| ai-api-unified router | Returns a task's tier, candidates and thinking level. | `AiRouteClassifier` |
| **Per-run sandbox** | One container per run. | `images/harness-pi/` |
| Harness server | Serves the Run API and runs the harness in-process. | `server/` |
| pi | The default harness: pi's coding agent, used unmodified. | `@earendil-works/pi-coding-agent` |
| pi model client extension | Sends model calls to the HTTP Gateway and holds the owned tools. | `extension/` |
| **HTTP Gateway** | The sandbox's only model endpoint: holds provider keys, pins models and enforces spend limits. Guardrails ship off. | the `ai-api-unified-http` repo |
| **Outside the system** | | |
| Code host | Repositories, pull requests and checks. | |
| Model providers | Cloud model APIs, or local models on vLLM. | |
| Google Cloud | Infrastructure. Temporal runs on the VM. | |

## Principles

- Configuration picks the harness profiles and models a task runs on.
- Every AI call goes through ai-api-unified. A harness's turns reach it through the HTTP Gateway on the run's grant key.
- The system decides by default, and an operator can override any decision.
- Only the control plane writes to the code host. A sandbox only reads its task's repo, so a prompt injection there
  cannot write to the code host.
- A bad setting stops its service at startup, by name. One with a safe default falls back to it and is reported
  (`fallback.py`).
- A task's cost includes every run it took, failed runs included.
- Every decision, by a component, ai-api-unified or an operator, is an audit record in the event service.
- Operators, programs and the console use one REST API.

## Goal seeking

The meta-harness gets a goal's work merged. These rules judge every component.

### First principles

1. **The goal is merged work that makes main better.** A task that has stopped is a defect of the system. Each stop
   has an owner and a next step.
2. **A pull request merges when main is better with it than without it.** It does the core of its task, and its
   checks pass. It breaks nothing that worked and opens no security hole. The base's own failing checks are separate
   work. A finding that does not fail this test is a follow-up: it is posted on the pull request and does not hold
   the merge. After the merge, the follow-ups are filed as one issue for a later pull request. Quality
   comes from many pull requests layered on each other.
3. **Progress is kept.** A clean review stands for the commit it read. A conflict with the base is resolved before a
   review, so a clean review can merge at once. A retry starts where the last try stopped.
4. **The obvious next step is taken without asking.** No person is needed to resolve a conflict, run a flaky check
   again, or merge what passed the merge test. The same holds for a retry after a system failure or with a stronger
   model.
5. **A failing step is not repeated without limit.** The Task Manager sends a task back at most three times. Where it
   can it changes the step: a stronger model first, then a person. At Assertive and YOLO the work is set aside in
   place of asking a person.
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
   its rules, or end the wait. Under `budget_policy: track`, budgets are recorded and stop nothing.
10. **Reduce decision drag.** Everything shown to a person helps them decide, and costs as little reading as the
    decision allows. The decision comes first, in two sentences at most, beside its buttons. Two asks that always
    follow each other are one ask. More than five of anything is a count, with the list one click away. A plan, its
    changes and its approval are in one place, and other pages link there.
11. **Work with each repo's own checks and deploy.** They say what the repo's owners count as good and as live. Muxxy reads what they already say before it runs anything
    itself, and repeats nothing they will run. It shows where each change stands on its path to live, and counts a change
    done when the repo's own process says it is live. What they find that no task covers becomes work
    (`docs/specs/work-with-repo-ci.md`).

### What is tried, in order

For a task that is not moving, the first action that applies is taken. When it is a person's to take, it is the one
recommended:

1. Merge it: a review passed the commit and its checks passed.
2. Clear what blocks the merge, such as a conflict with the base.
3. Fix the findings that fail the merge test.
4. Try again with a stronger model, once.
5. Close it, when other merged work already covers it.
6. Ask a person, with the actions that remain as buttons, best first. At Assertive and YOLO, set it aside, finish the
   rest, and list it in the goal's report with a button to try it again.

### What a goal goes on without

At Assertive and YOLO, what would wait for a person's decision is set aside (`planner/aside.py`), and the goal
finishes the rest:

- **A task** the supervisor has tried every step on, and any task blocked behind it. Its standing is `set_aside`,
  under the planner, with the reason and the actions offered (`SETS_ASIDE` in `supervisor/rules.py`).
- **An issue held for a person's decision**, such as a copy, an outsider's issue, or one that joined after the plan
  was approved. An issue missing parts runs as it is. The planner splits a large one first; it runs whole when that
  fails.
- **Part of a plan** (YOLO, `planner/sound.py`). Once the planner's fixes are used up, the tasks and issues its open
  serious problems name are left out, with all that waits on them. An issue's split is left out whole. The rest
  becomes the next version. YOLO approves it, and the budget limits what its work spends. A plan with a problem that
  names no part waits for its owner.
- **A default branch** whose second fix, on the strongest tier, did not work.

Each sweep, the planner's regular pass over a goal, records the reason on the issue's link (`set_aside`,
`issue_set_aside`). It clears the reason when the work goes on. A task
is set aside only while its status says it has stopped. The goal is met once everything else is done. Its epic stays
open while a set-aside issue is. The report and the goal's page list each one with why.

Try again (`POST /v1/goals/{id}/set-aside/retry`) reopens a met goal and starts that work. If it is refused,
everything is put back. A goal that got nothing done is never met: it stays open, and its owner is asked.

These go to a person at every level:

- the goal's budget, the kill switch, a goal that is not running, and a review a person took over
- access only a person can give: a GitHub connection, an approval the code host requires, or a model able to review

Assertive still has a person approve the plan.

### Friction rules

- **Work is planned only when it is still needed.** The planner leaves out work already in the repo, saying where
  ("Already done:"), and plans duplicates as one (`planning.prompt`).
- **A goal builds a piece of work once.** Duplicate issues are held (`planner/copies.py`), and a plan is approved once
  however often Approve is pressed (`plans.claim_approval`).
- **A planned task is one run's work.** New tasks are sized before the plan is shown; large ones are sent back, twice
  at most by default, before an operator is asked (`planner/draft_sizes.py`).
- **A planning run keeps its work.** After a limit, the next run gets the plan's full tasks and writes only what is
  missing (`plans.merge`).
- **A goal keeps up with its base.** A mergeable pull request merges however many tries its task has used; one left
  behind
  starts over once before anyone is asked (`supervisor/remedies/start_over.py`).
- **A wait nobody can end is ended,** such as a hold for a budget that cannot be raised (`remedies/end_hold.py`).
- **A canceled goal asks for nothing.** Its running tasks stop, and none needs the operator.
- **Work the meta-harness cannot do is said before it is tried.** An issue that changes a workflow file is held at
  intake unless its goal's access may push one.
- **Work that is already there closes its task.** Another model checks the base when a run changes nothing
  (`RunTask._already_done`, `planner/tracker_progress.py`).
- **Many stuck tasks take one action.** One button takes each one's recommended step (`planner/unstick_api.py`).
- **A test passes or fails the same on every network.** No test resolves or connects to a host outside its machine
  and database (`tests/conftest.py`, `no_outside_network`).
- **A check that fails on the base gets fixed.** Standing checks run once per base commit, and every run and review is
  told which fail (`run_service/base_checks.py`).
  - When the description says a check failed before the change, a reviewer runs that check on the base. One that
    passes there blocks; one that fails there is a follow-up naming it (prompt `review-v6`).
- **A change and its tests are one task** (`planning.prompt`).
- **A page says one thing about a plan.** It shows the sentence from `actions.plan_decision` once and writes no other.
- **A new goal is compared with the open ones.** New goal offers an action for each similar goal and records every
  answer (`planner/similar_goals.py`, `docs/specs/similar-goals.md`).
- **A page's parts update together.** They reread on one shared signal, and outdated text is held back
  (`console/src/features/goals/goalSync.ts`, `useWorkStream`).
- **An error reaches a person.** Service errors become events listed in what needs the sysadmin
  (`meta_harness/problems.py`).
- **A check fails when its command fails.** A workflow step sets `pipefail` before piping into `tee`
  (`tests/test_workflow_pipes.py`).

### Who speaks

The roles that talk to people use the first person. Each has its own place and mark:

- **Goal Planner:** decides a goal's tasks, their size, split and order. It speaks on the goal's page, casually and
  with little technical detail.
- **Task Manager:** gets each task merged and asks when it must. It speaks on the task's page, briefly: what it saw,
  did and needs. Code, tables and events call it `supervisor`.

### One charter for every model

Every model that decides something gets the charter (`config/charter.txt`, `src/meta_harness/charter.py`) before the
writing rules. A call that only writes gets the writing rules alone. The worker and planner stop at startup when the
charter is missing or empty.

## Architecture

```mermaid
flowchart TB
    OP[Operators]
    API[Task API callers]
    CH[Code host and issue trackers]
    PROV[Model providers]

    subgraph CP["Meta-harness control plane"]
        EDGE[Edge and operator console]
        PL["Planner process<br/>goals, configuration, costs, supervisor"]
        TS[Task service]
        SCHED[Scheduler]
        RS["Run service worker<br/>RunTask workflows and activities"]
        EV[Event service]
        TMP[Temporal]
        DB[("Postgres<br/>one schema per component")]
    end

    subgraph AIU["ai-api-unified"]
        RT["Router and classifier<br/>library, in the worker"]
        GW[HTTP Gateway]
        RD[("Redis<br/>run grants, spend counters")]
    end

    subgraph BOX["Per-run sandbox, one per run"]
        HS[Harness server]
        PI[pi and the model client extension]
        HS --> PI
    end

    OP --> EDGE
    API --> TS
    EDGE -->|REST API| PL & TS & SCHED & EV
    PL -->|create and move tasks| TS
    PL -->|issues, pull requests| CH
    SCHED -->|queued tasks| TS
    SCHED -->|start, cancel, signal| TMP
    TMP --> RS
    RS -->|task status| TS
    RS -->|goal level, budget, payer| PL
    RS -->|classify a task| RT
    RT --> PROV
    RS -->|issue, revoke run grants| GW
    RS -->|run, events, usage, messages, cancel| HS
    RS -->|clone, push, review, merge| CH
    PI -->|model turns on the run's grant key| GW
    PL -->|single model calls| GW
    GW --> PROV
    GW --- RD
    PL & TS & SCHED & RS & EV --- DB
    PL & TS & SCHED & RS -->|events| EV
```

A component reads and writes only its own tables ([Data model](#data-model)). It gets other data through its owner's
API or the event service. No query joins two components' schemas, though they share one Postgres.

Configuration is versioned JSON, edited in the console and served by the planner (kinds in `config/kinds.py`).
`config.config_version` keeps every version and `config.active` the active one. The shipped files seed the first.

- With `MH_CONFIG_SOURCE=db`, as in the cloud, services read the active versions; otherwise they read the files.
- `ai_models` holds every model and the `router` section. Services take models from it, not from `tiers`.
- At startup, the planner adds shipped profiles, skills and `max_usd_by_size` entries that no version ever had. It
  adds a profile's new skills and bash commands the same way. An operator's change or removal stays, but locked
  skills always match their shipped files (`config/store.py`).
- Each addition is a version with origin `shipped` and a `config_changed` event. A refused one is skipped. Tiers are
  never added, since that would change routing.
- Each save runs the startup checks of the service that reads it. A refusal lists every reason.
  - The router configuration can be read and names a default tier. Each candidate and reviewer pair names an
    existing profile.
  - Each profile has known tools and positive limits. A profile still in use cannot be removed.
- A saved version is active at once, emits `config_changed` with the operator as actor, and applies from the next task
  routed. A running task keeps what it started with. A rollback is a new version with the same check.

### Class diagram

These diagrams show the classes with behavior and the records they pass. A
record shows a few of its fields.
Much of the control plane is modules of functions, which have no class: the
FastAPI services (`create_app`), the Temporal activities, the code host
(`run_service/code_host.py`) and the database stores. `«module»` marks the
ones that connect classes. A solid arrow is held or created, a dashed arrow is
used, and a hollow arrowhead is inheritance or a met protocol.

The diagrams leave out API request models (`BaseModel`), exceptions, protocols
that only type an argument, log formatters, helper classes private to one
module, and fakes used in tests.

**Services and their clients**

```mermaid
classDiagram
    direction LR
    class TaskService["tasks/service.py"] {
        <<module>>
    }
    class PlannerService["planner/service.py"] {
        <<module>>
    }
    class EventService["events/service.py"] {
        <<module>>
    }
    class SchedulerService["scheduler/service.py"] {
        <<module>>
    }
    class EdgeApp["edge/app.py"] {
        <<module>>
    }
    class CodeHost["run_service/code_host.py"] {
        <<module>>
    }
    class TaskClient {
        +create()
        +get()
        +list()
        +retry()
        +merge()
        +restart()
        +cancel()
        +budget()
    }
    class GoalsClient {
        +create()
        +get()
        +list()
        +issues()
        +payer()
    }
    class EventClient {
        +append()
        +emit()
        +flush()
        +read()
        +tail()
    }
    class CommitSignal {
        +start()
        +wait()
        +stop()
    }
    class Admission {
        +pass_once() AdmissionResult
    }
    class AdmissionResult {
        +started
        +held
        +released
        +canceled
    }
    class Hold {
        +kind
        +reason
        +detail
    }
    class Directory {
        +allowed()
        +is_admin()
        +signed_in()
    }
    class Overviews {
        +report()
        +ask()
        +refresh()
    }
    class Overview {
        +view()
        +report()
        +ask()
    }
    class Narratives {
        +for_goal()
        +for_overview()
    }
    class NextSteps {
        +for_goal()
    }
    class Cache {
        +get()
    }
    class GitHubApps {
        +app_for()
        +token()
        +may()
        +call()
    }
    class AppConfig {
        +owner
        +app_id
        +key_file
    }
    class RetryTransport {
        +handle_request()
    }
    class AsyncRetryTransport {
        +handle_async_request()
    }
    class Policy {
        +attempts
        +base_seconds
        +cap_seconds
        +deadline_seconds
    }
    class Reporter {
        +emit()
    }

    TaskClient ..> TaskService : HTTP
    GoalsClient ..> PlannerService : HTTP
    EventClient ..> EventService : HTTP
    EventService --> CommitSignal
    SchedulerService --> Admission
    Admission --> TaskClient
    Admission --> GoalsClient
    Admission --> EventClient
    Admission ..> AdmissionResult
    Admission ..> Hold
    EdgeApp --> Directory
    PlannerService --> TaskClient
    PlannerService --> EventClient
    PlannerService --> Overviews
    PlannerService --> Narratives
    PlannerService --> NextSteps
    PlannerService --> Cache : goal costs
    PlannerService --> GitHubApps
    Overviews "1" --> "*" Overview : one for each owner
    CodeHost --> GitHubApps
    GitHubApps "1" --> "*" AppConfig
    RetryTransport --> Policy
    AsyncRetryTransport --> Policy
    Reporter ..> EventClient : emits problems
```

Every HTTP client is built on `RetryTransport` or `AsyncRetryTransport`.

**A task's run**

```mermaid
classDiagram
    direction LR
    class Activities["run_service activities"] {
        <<module>>
    }
    class ActingInterceptor {
        +intercept_activity()
    }
    class RunTask {
        <<Temporal workflow>>
        +run() RunTaskResult
        +operator_message()
        +current_run_id()
    }
    class _Loop {
        +head
        +limit
        +spent
        +left()
        +prompt_request() LoopPromptRequest
    }
    class RunTaskInput {
        +task
        +spend_limit_usd
        +pin
        +floor
        +task_id
        +goal_id
    }
    class RunTaskResult {
        +outcome
        +outcome_reason
        +spent_usd
    }
    class OperatorMessage {
        +message_id
        +text
        +when
    }
    class PreparedRun {
        +template
        +prompt
        +repo
    }
    class RouteRequest {
        +prompt
        +floor
        +ceiling
    }
    class RouteResult {
        +tier
        +method
        +confidence
    }
    class Candidate {
        +label
        +profile_name
        +engine
        +model
        +profile
    }
    class HarnessRequest {
        +run_id
        +prompt
        +spend_limit_usd
        +branch
        +from_run
    }
    class HarnessResult {
        +status
        +end_reason
        +answer
        +review
    }
    class Attempt {
        +attempt
        +tier
        +run_id
        +decision
        +spent_usd
    }
    class PublishRequest {
        +run_id
        +repo
        +goal_id
    }
    class PublishResult {
        +branch
        +commit
        +pr_url
        +approval
    }
    class LoopPromptRequest {
        +kind
        +round_no
        +findings
    }
    class ReviewPolicy {
        +max_rounds
        +hold_minutes
    }
    class ChecksResult {
        +state
        +passed
        +inherited
    }
    class FailedCheck {
        +name
        +summary
        +log
    }
    class SecurityRequest {
        +subject
        +pr_url
        +head_sha
    }
    class SecurityResult {
        +asked
        +passed
        +findings
        +why
    }
    class SecurityVerdict {
        +subject
        +reviewer
        +run_id
    }
    class Verdict {
        +passed
        +summary
        +reviewer
    }
    class WorkflowChange {
        +digest
        +files
        +diff
    }
    class MergeRequest {
        +head_sha
        +by_operator
        +goal_id
    }
    class MergeResult {
        +state
        +merge_sha
        +same_diff
    }
    class BaseRepair {
        +state
        +sha
        +checks
    }

    RunTask ..> RunTaskInput : starts with
    RunTask ..> RunTaskResult : ends with
    RunTask ..> OperatorMessage : signal
    RunTask --> _Loop
    RunTask ..> Activities : runs
    ActingInterceptor ..> Activities : sets whose access they use
    _Loop --> RunTaskInput
    _Loop --> PreparedRun
    _Loop --> Candidate : author
    _Loop --> PublishResult
    _Loop "1" --> "*" Attempt
    RunTaskResult --> RouteResult
    RunTaskResult --> HarnessResult
    RunTaskResult --> PublishResult
    RunTaskResult "1" --> "*" Attempt
    Activities ..> RouteRequest
    RouteResult "1" --> "*" Candidate
    Activities ..> HarnessRequest
    HarnessRequest --> Candidate
    Activities ..> PublishRequest
    Activities ..> LoopPromptRequest
    LoopPromptRequest "1" --> "*" FailedCheck
    ReviewPolicy "1" --> "*" Candidate : reviewers
    Activities ..> ReviewPolicy
    Activities ..> ChecksResult
    ChecksResult "1" --> "*" FailedCheck
    Activities ..> WorkflowChange : approved by digest
    Activities ..> SecurityRequest
    Activities ..> SecurityResult
    Activities ..> SecurityVerdict
    Activities ..> Verdict : keeps
    Activities ..> MergeRequest
    Activities ..> MergeResult
    Activities ..> BaseRepair
```

**The harness server in each sandbox** (`images/harness-pi/server`, TypeScript)

```mermaid
classDiagram
    direction LR
    class Activities["run_service activities"] {
        <<module>>
    }
    class Harness {
        +create() Harness
    }
    class EventLog
    class RunRecord
    Activities ..> Harness : HTTP
    Harness --> EventLog
    Harness "1" --> "*" RunRecord : one for each run
```

**The supervisor and its remedies**

```mermaid
classDiagram
    direction TB
    class Supervisor {
        +pass_once() PassResult
    }
    class Workflows {
        <<protocol>>
        +state()
    }
    class TemporalWorkflows {
        +state()
    }
    class TaskClient
    class Facts {
        +status
        +workflow
        +pull
        +goal
        +autonomy
    }
    class Decision {
        +owner
        +situation
        +reason
        +ask
        +action
        +moves
    }
    class Standing {
        +task_id
        +owner
        +situation
        +since
    }
    class Reviews {
        +rounds
        +clean
        +findings_open
    }
    class PassResult {
        +looked_at
        +recovered
        +driven
        +ended
    }
    class RemedyContext["remedies.Context"] {
        +task
        +goal
        +pull
        +decision
        +supervisor
    }
    class RemedyOutcome["remedies.Outcome"] {
        +outcome
        +did
        +next
    }
    class Remedy {
        +id
        +of()
        +tries()
        +apply() Outcome
    }
    class Recover
    class EndAtPullRequest
    class CancelForGoal
    class Wait
    class RaiseLimit
    class EndHold
    class Drive
    class Merge
    class Review
    class Retry
    class StartOver
    class Stronger
    class RetryStronger
    class FixAgain

    Supervisor --> TaskClient
    Supervisor --> Workflows
    Workflows <|.. TemporalWorkflows
    Supervisor ..> Reviews
    Supervisor ..> Facts : gathers
    Facts ..> Decision : rules.decide
    Decision ..> Standing : kept as
    Supervisor ..> PassResult
    Supervisor ..> Remedy : action names one
    Remedy ..> RemedyContext
    Remedy ..> RemedyOutcome
    RemedyContext --> Supervisor
    RemedyContext --> Decision
    Remedy <|-- Recover
    Remedy <|-- EndAtPullRequest
    Remedy <|-- CancelForGoal
    Remedy <|-- Wait
    Remedy <|-- RaiseLimit
    Remedy <|-- EndHold
    Remedy <|-- Drive
    Drive <|-- Merge
    Drive <|-- Review
    Drive <|-- Retry
    Drive <|-- StartOver
    Drive <|-- Stronger
    Stronger <|-- RetryStronger
    Stronger <|-- FixAgain
```

**Issue trackers**

```mermaid
classDiagram
    direction TB
    class Trackers {
        +adapter()
        +named()
        +for_goal()
        +for_repo()
        +for_ref()
    }
    class Tracker {
        <<protocol>>
        +bound() Tracker
        +list_open()
        +list_assigned()
        +read() Issue
        +create_issue() Issue
        +comment()
        +set_status()
        +assign()
        +link_pull_request()
    }
    class MakesEpics {
        <<protocol>>
        +create_epic()
    }
    class ListsPeople {
        <<protocol>>
        +people()
    }
    class WithOwn {
        +bound()
        +create_issue()
    }
    class GitHubTracker {
        +list_open()
        +create_epic()
    }
    class JiraTracker {
        +list_open()
        +open_labels()
        +choices()
        +create_epic()
    }
    class OwnTracker {
        +list_open()
        +choices()
    }
    class GitHubApps
    class Issue {
        +ref
        +repo
        +title
        +labels
        +depends_on
        +paths
    }
    class Source {
        +repos
        +settings
    }
    class Supported {
        +scheme
        +settings
        +credentials
    }
    class Setting {
        +name
        +kind
        +required
    }
    class Connections {
        +people
        +labels
        +client()
    }
    class Site {
        +site
        +issue_type
        +statuses
        +projects
    }
    class Marked

    Trackers "1" --> "*" Tracker
    Trackers ..> WithOwn : a goal's tracker beside its own
    WithOwn --> Tracker : primary
    WithOwn --> Tracker : own
    Tracker <|.. WithOwn
    Tracker <|.. GitHubTracker
    Tracker <|.. JiraTracker
    Tracker <|.. OwnTracker
    MakesEpics <|.. GitHubTracker
    MakesEpics <|.. JiraTracker
    ListsPeople <|.. GitHubTracker
    ListsPeople <|.. JiraTracker
    ListsPeople <|.. OwnTracker
    Tracker ..> Issue
    Tracker ..> Source : bound to a goal
    GitHubTracker --> GitHubApps
    JiraTracker --> Connections : shared by every bound copy
    JiraTracker --> Marked
    JiraTracker --> Source
    JiraTracker ..> Site
    OwnTracker --> Source
    Supported "1" --> "*" Setting
    Supported ..> Tracker : builds
```

**Text written outside Muxxy, the plan, and the configuration**

```mermaid
classDiagram
    direction LR
    class Prepare["outbound.prepare"] {
        <<module>>
    }
    class OutboundContext["outbound.Context"] {
        +destination
        +kind
        +source
        +provenance
    }
    class Checked
    class StageOutcome {
        +stage
        +changed
        +error
    }
    class StageResult["outbound.Result"] {
        +text
        +blocked
    }
    class Stage {
        +applies()
        +run() Result
    }
    class Redact
    class Deslop
    class Inert
    class Fit
    class Stamp
    class Provenance {
        +kind
        +goal
        +task
        +run
        +model
    }
    class NewGoal {
        +statement
        +repos
        +label
    }
    class Sized {
        +size
        +reasons
        +missing
        +split
    }
    class Sound {
        +drafts
        +items
        +left_out
    }
    class SweepResult {
        +goal_id
        +joined
        +refused
        +held
    }
    class NewTask {
        +external_ref
        +repo
        +task_type
        +priority
    }
    class Kind {
        +name
        +seed
        +check
    }
    class Job {
        +key
        +name
        +tool
    }
    class EventType {
        +name
        +schema_version
        +json_schema
        +retention_class
    }
    class NewEvent {
        +event_id
        +event_type
        +schema_version
        +source
    }
    class Cost {
        +day
        +source
        +item
        +usd
        +goal_id
    }

    Prepare ..> OutboundContext
    Prepare ..> Stage : runs in order
    Prepare ..> Checked : returns
    Checked --> OutboundContext
    Checked "1" --> "*" StageOutcome
    Stage ..> StageResult
    OutboundContext --> Provenance
    Stage <|-- Redact
    Stage <|-- Deslop
    Stage <|-- Inert
    Stage <|-- Fit
    Stage <|-- Stamp
    SweepResult ..> NewTask : a ready issue becomes one
    Sized ..> SweepResult : may hold an issue
    NewEvent ..> EventType : checked against
```

**Other records of a task's run**

```mermaid
classDiagram
    direction LR
    class FailedBaseCheck {
        +command
        +output
    }
    class BaseChecksRequest {
        +repo
        +task_id
        +goal_id
        +image
    }
    class BaseChecksResult {
        +commit
        +failing
        +missing
    }
    class Base {
        +state
        +sha
        +checks
        +reran
    }
    class GoalBudget {
        +max_usd
        +spent_usd
        +running
        +block_at
    }
    class BudgetHold {
        +task_id
        +waiting
        +reason
        +on
    }
    class RunPromptRecord {
        +task_id
        +run_id
        +kind
        +template
    }
    class RestartRequest {
        +task_id
        +repo
        +pr_url
        +branch
    }
    class ResumeState {
        +pr_state
        +published
        +author
        +attempts
    }
    class TaskOrigin {
        +task_id
        +goal_id
        +issue
        +parent_task_id
    }
    class RunProvenance {
        +task_id
        +run_id
        +attempt
        +kind
    }
    class CleanupResult {
        +grant_spent_usd
    }
    class TaskSpec {
        +task_id
        +status
        +repo
        +title
    }
    class TaskStatusRequest {
        +task_id
        +status
        +reason
        +pr_url
    }
    class RouteRecord {
        +task_id
        +route_no
        +floor
        +ceiling
    }
    class AttemptRecord {
        +task_id
        +attempt
        +candidate
        +harness
    }
    class PublishedRecord {
        +task_id
        +published
    }
    class ChecksRequest {
        +repo
        +head_sha
        +task_id
    }
    class MergeChecksRequest {
        +repo
        +merge_sha
        +base
        +task_id
    }
    class CommentRequest {
        +repo
        +pr_url
        +body
        +task_id
    }
    class BaseHealthRequest {
        +repo
        +base
    }
    class BaseHealth {
        +state
        +sha
        +checks
    }
    class BaseRepairRequest {
        +repo
        +base
        +task_id
        +goal_id
    }
    class PostReviewRequest {
        +task_id
        +repo
        +pr_url
        +head_sha
    }
    class FollowUpsRequest {
        +repo
        +since
        +head_sha
        +findings
    }
    class BaseRequest {
        +task_id
        +repo
        +pr_url
        +base
    }
    class DeliverRequest {
        +run_id
        +message
    }
    class Attempt
    class Candidate
    class HarnessResult
    class OperatorMessage
    class PublishResult
    class RouteResult

    BaseChecksResult "1" --> "*" FailedBaseCheck
    ResumeState --> PublishResult
    ResumeState --> Candidate
    ResumeState "1" --> "*" Attempt
    RouteRecord --> RouteResult
    AttemptRecord --> Attempt
    AttemptRecord --> Candidate
    AttemptRecord --> HarnessResult
    PublishedRecord --> PublishResult
    DeliverRequest --> OperatorMessage
```

**Other records of the code host, the sandbox, the planner and setup**

```mermaid
classDiagram
    direction LR
    class GitHubUserSettings["github_user.Settings"] {
        +client_id
        +client_secret
        +token_key
    }
    class Migration {
        +component
        +version
        +path
    }
    class Who {
        +person
        +source
        +why
    }
    class Title {
        +title
        +model
        +usd_cost
    }
    class Draft {
        +title
        +statement
        +theme
        +modality
    }
    class Known {
        +statement
        +title
        +repos
        +tracker
    }
    class Proposal {
        +statement
        +added
        +questions
        +model
    }
    class OverviewWritten["overview.Written"] {
        +headline
        +moving
        +not_moving
        +needs_you
    }
    class Answered {
        +answer
        +in_record
        +model
        +usd_cost
    }
    class Repo {
        +name
        +tracker
        +default_checks
        +deploy_check
    }
    class SpecDraft {
        +title
        +statement
        +model
        +usd_cost
    }
    class Told {
        +key
        +status
        +comment
        +generated
    }
    class UpdateWritten["updates.Written"] {
        +headline
        +body
        +needs_you
        +next
    }
    class Ticket {
        +ref
        +repo
        +title
        +body
    }
    class Published {
        +branch
        +base
        +commit
        +files
    }
    class CheckRun {
        +name
        +status
        +conclusion
        +summary
    }
    class ChecksState {
        +state
        +failed
    }
    class PullRequest {
        +repo
        +number
        +url
        +state
    }
    class Section {
        +heading
        +text
        +from_run
    }
    class Sandbox {
        +name
        +url
        +token
        +proxy
    }
    class Resources {
        +cpus
        +memory_gb
    }
    class Caller {
        +label
        +service
        +actor
    }
```

## Routing

The router picks a task's tier, and the RunTask workflow tries its candidates in order.

### Task routing

The `route` activity sends the task prompt to the classify-only router as the latest user message, which the
classifier reads (`run_service/routing.py`). Tasks share a router client, so each call sets its own `route_floor` and
`route_ceiling`. `config/models.json` ships the `standard` and `complex` tiers and the classifier order.

- **Classifier:** one that fails, times out, refuses or names no tier is followed by each fallback in order, then
  `default_tier` (`docs/specs/classifier-fallback.md`). A save refuses a fallback on the same provider as one before
  it. A fallback with no key is left out with a warning. The Jev classifier's key, `TYPESAFE_API_KEY`, is the
  deployment's. The shipped router sets no `min_confidence`, which would send unsure picks up a tier.
- **Candidates:** each is `harness:<harness profile>/<provider>:<model>`. The worker checks at startup that each is
  well formed and its profile exists, since the router never builds or probes one.
- **OpenAI:** a candidate uses `openai-responses`; a save naming `openai` in a tier is refused, because OpenAI refuses
  a harness's tool calls there. A reviewer pair naming `openai` runs on `openai-responses`. Authors and reviewers are
  compared by model, so a model never reviews its own work
  through another engine.
- **Bounds:** `complexity: high` sets `route_floor: "complex"`. A task's `max_tier` sets `route_ceiling` and comes
  first. Otherwise a small or medium issue is held to `default_tier` (`task_activities._ceiling`). The Task Manager's
  stronger-model retry raises the floor and lifts that size ceiling.
- **Escalation:** an infrastructure failure tries the next candidate. With `on_exhausted: escalate`, the
  tier above follows a used-up one, within the ceiling.
- **Pins:** pinned tasks, reviews and fixes skip routing and never escalate. A pinned task tries its pairs in order.

The workflow takes routing only from the `route` result and cost only from Collect, never from library events. It
records `task_routed`, with the classifier used and what classifying cost, and one `attempt_finished` per run.

### Task policy

The `task_policy` kind is seeded from `config/task_policy.json` and checked by `config/kinds.py`:

| Field | Rule |
|---|---|
| `max_parallel` | The most tasks running at once across all goals: a positive whole number, at most `MH_MAX_SANDBOXES`. It applies at the next admission pass. |
| `max_task_usd` | The most one task may spend, whatever else is set: $100.00 by default, at most $1,000. The Task API refuses a higher task limit. |
| `max_goal_usd` | The most a goal's budget may allow: $100.00 by default, at most $1,000. A goal with no budget has no total cap. |
| `budget_policy` | `block` by default. Under `track`, goal budgets stop nothing and each task's limit is `max_task_usd`. |
| `max_usd_by_size` | A task's limit by issue size, unless the issue has `Spend limit: $N`. Each amount is finite, above 0 and at most the task ceiling. A bad save is refused, and a saved limit above the ceiling is not used. Changes apply to new tasks. |
| `review` | `reviewers` are tried in order, skipping the pull request author's model; `ai_models` supplies them when set. `max_rounds` caps fix runs per pull request, and `hold_minutes` is the wait before one. |
| `merge_wait_minutes` | Above 0, a default branch whose checks fail is repaired; 0 turns that off. No merge waits for the base. |
| `autonomy_modes` | The levels a user may pick for a goal. |
| `remedies` | Tries per remedy, 0 to 3; 0 turns it off ([Remedies](#remedies)). |
| `writing_pass` | On unless `false` ([What the meta-harness writes](#what-the-meta-harness-writes)). |
| `credential_redaction` | Off unless `true` ([Credential redaction](#credential-redaction)). |

A task with no limit of its own, or from its size, gets $10.00. Each run's grant is at most what the task's earlier
runs left, so task, review and fix runs together never pass its limit.

Each user setting change emits `user_settings_changed` with its old and new values. Every console save starts from the
current settings, so an old page cannot undo a newer choice.

### The run loop

The workflow checks the budget before each run (`run_service/workflows.py`, `run_service/activities.py`).

| Step | Rule |
|---|---|
| Identify | `run_id` is `<workflow id>:run-<N>`, the same on every activity retry. Every candidate, review and fix run takes the next number, so no two runs share an id. |
| Lease | The run activity re-attaches to a run in progress, or starts one sandbox for the run. |
| Grant | The HTTP Gateway's run grant holds the run id, tags, pinned model, spend limit, and expiry at `max_minutes` plus grace. Only its key reaches the sandbox. A retry gets a new key for the same terms and live grant. |
| Start | `POST /run` starts the run. The tier's thinking level goes on every turn; a pinned run uses the gateway's default. |
| Wait | The activity heartbeats on each event and every 3 seconds in setup; otherwise a second attempt could remove a live clone. Its hard limit is `max_minutes` plus 10 minutes. A cancel sends `POST /cancel`. |
| Collect | Reads `/usage` and `/record`, then revokes the grant and releases the sandbox. Cost is what the gateway counted. An unusable summary is rewritten from the record, without the run's plan (`run_service/summaries.py`). |
| Publish | Pushes `mh/<task>` and opens a pull request labeled `ai:meta-harness`, with `Closes <issue>`. A retry reuses both. A fix pushes to the pull request's branch and keeps the opening summary. |

The workflow then decides:

- `FINISHED` ends the candidate loop. An infrastructure failure, such as `model_error` or a lost sandbox, service or
  gateway, tries the next candidate.
- `WorkerShutdown` uses no attempt or candidate. The workflow waits 20 seconds and re-attaches by run id, up to five
  times (`worker-restart` patch).
- `max_turns` and `max_minutes` are final, because another candidate would spend the budget again. `spend_limit`
  first holds for more budget on the same candidate (`budget-hold` patch, [Review loop](#review-loop)). Only the
  stronger-model remedy or an operator repeats a run that ended for good.
- When every allowed candidate fails on infrastructure, the task fails with every run listed.

Publish posts the text between `<pr-summary>` and `</pr-summary>` after the writing pass. When that
summary is unusable, one from the run's record or changed files replaces it. The replacement says so, quotes none of
the run's words and skips the
pass (`run_service/pr_summary.py`). `pull_request_summary` records each opening and fix-round summary with its source
(`run`, `recorded` or `files`). It bypasses the client outbox, and Publish retries until it is stored. A retry records
the posted summary and adds no second section.

A run that changes nothing opens no pull request. If the task asked for review, a reviewer pair tests the run's claim
on the base branch (`prompts/already-done-v1.txt`). Only a clean verdict closes the task as `already_done`, and the
planner closes its issue, saying where the work is. Otherwise the task fails, naming any missing parts
(`nothing-changed-check` patch).

Sandbox rules:

- **Harness server token:** it is in no process's environment, where the agent could read it and control its own
  review. The worker sends it in `POST /token` before any run; the server takes the first and refuses another. The
  worker's copy is beside the workspace, and no sandbox mounts it.
- **Server memory:** the server runs from `node-server`, mode 0111, so it is not dumpable. Other processes under its
  uid cannot open its memory or `/proc` entries. The agent uses the ordinary `node`. The egress check fails if
  `/proc/1/mem`, `/proc/1/maps` or `/proc/1/environ` opens.
- **Host access:** a sandbox has no route off its run's network except the egress proxy. That network's gateway
  address is the VM, whose services listen on every interface. So `deploy/vm/host-firewall.sh` runs at every boot and deploy, before any service starts. It drops new connections to
  the gateway and control-plane ports that arrive on a Docker bridge for its own address. The proxy still reaches the
  gateway. The egress check fails if a port connects.
- **Accepted risk:** a sandbox reaches github.com and the npm registry through HTTPS tunnels, where the proxy cannot
  refuse a push or publish. Those need a token, and a sandbox holds no code-host or registry credential. The code
  already goes to the model providers.

A goal's spend is summed from `attempt_finished`. `record_attempt` appends it directly, bypassing the client outbox,
and releases the goal's grant only once it is stored. A retried append keeps its event id.

### Model calls inside a run

The pi model client extension sends every turn with the run grant key as its bearer credential. The HTTP Gateway:

- Tags each call with the grant's run, task, harness profile, harness and model.
- Takes the provider and model from the grant, ignoring any in the request body. A pinned grant, the default, skips
  the classifier and keeps the library's fallbacks, cooldowns, guardrails and caching. A tier-range grant routes each
  turn within its range.
- Honors a body's `route` only up to the pinned model's tier, or within a tier-range grant's range. An unknown route
  uses the pinned model. Agent turns send no route.
- Adds each turn's cost to a Redis counter, exact across replicas, and returns usage and the run's total. Once the
  limit is spent, it refuses the next turn with `402 run_grant_spend_limit`.

## Run lifecycle

Once a task's pull request is open, its workflow runs the [Review loop](#review-loop).

```mermaid
stateDiagram-v2
    [*] --> Queued
    Queued --> Routing: admitted by the meta-harness scheduler
    Routing --> Running: candidate's sandbox started
    Running --> Running: fallback to next candidate
    Running --> Checks: harness server run finished, PR opened
    Running --> Failed: tier exhausted, timeout, task budget hit
    Failed --> Routing: retry, one tier up, attempts left
    Failed --> Exhausted: no attempts or task budget left
    Checks --> Reviewing: required checks passed, review run started
    Checks --> Fixing: a required check failed, fix run started
    Reviewing --> Fixing: verdict changes, fix run started
    Reviewing --> Merging: verdict clean
    Reviewing --> Ready: verdict clean, merging off
    Fixing --> Checks: fix run pushed commits
    Merging --> MergeChecks: PR merged, waiting on the merge commit's checks
    Merging --> Fixing: merge conflict, fix run started
    MergeChecks --> Closed: checks passed, or none in 5 minutes
    MergeChecks --> Running: a check failed, fix run on a new branch from the base
    MergeChecks --> Failed: checks pending after 120 minutes, or fix runs or task budget used up
    Checks --> Unresolved: fix runs or task budget used up
    Reviewing --> Unresolved: fix runs or task budget used up
    Closed --> [*]
    Ready --> [*]
    Exhausted --> [*]
    Unresolved --> [*]
```

A task's id is its workflow id, and all its runs, reviews and fixes happen in that workflow. `start` uses Temporal's
Fail conflict policy, so two never run at once. Its reuse policy is Reject Duplicate, or Allow Duplicate for a task
sent back to the queue after its workflow ended (`run_service/start.py`).

- The clone is made on the host. Its App token is read-only and for the target repo; a goal that acts as an operator
  uses theirs ([Security](#security)). Prompts come from versioned templates.
- Only the run activity consumes its sandbox's event stream.
- The task service records a cancel on the task, and the scheduler owns the global kill switch. Each appends an audit
  event with the operator as actor.
- The scheduler acts on both at its next admission pass. While the switch is on, it cancels every running workflow
  and admits no task.
- It first records `stopped_by_switch` on each running task, unless a person had already asked to cancel it. The stop
  waits at most 5 seconds for these records. The next pass tries again to save any that are missing.
- A coding task with that record stays stopped after the switch is lifted. Its goal's sweep does not retake it, and
  `recover` cancels it. The Needs you list, the task's page and
  the Get tasks moving button offer Retry. A retry, a start-over, or another goal
  taking its issue clears the record. Stopped planning starts again with Plan again.
- On a cancel, the run activity calls `POST /cancel` on the sandbox, revokes the grant and releases the sandbox.

Every terminal state releases the sandbox. The harness profile's `max_minutes` sets a run's timeout.

### Parallel attempts

A task that has not started can make 2 to 4 attempts at once (`POST /v1/tasks/{id}/attempts`,
`parallel-attempts` patch). Each takes a different candidate of the routed tier, with its own sandbox, workspace
and `attempt_finished`, and an equal share of the spend limit. If several finish, an operator picks one. The pick is an
`operator_message` signal with `when` `choose`, recorded as `attempt_chosen`. Only the picked changes are published and reviewed; the others are never pushed.

### Review loop

A task's RunTask workflow owns its pull request through merge (`run_service/workflows.py`). Review and fix runs
are attempts with tier `review` or `fix`. The task keeps its scheduler slot. Its repo-area lock blocks no other
task once the pull request is open. The loop:

1. Brings in the base (`bring_base`). A conflict goes to a fix run before any review.
2. Waits for every check on the head (`wait_checks`). Failed GitHub Actions jobs are rerun up to
   `remedies.rerun_checks`. Remaining failures go to a fix run.
3. Reviews with another model. Blocking findings go to a fix run.
4. For a fix, the author pair starts a new session on a fresh clone. Publish pushes to the branch, and the loop
   repeats.
5. Merges a clean pull request at the reviewed head.

A task ends `review_unresolved`, with its pull request open, when its fix rounds run out or a review
gives no verdict. It also does when its `max_usd` is spent and its budget hold ended. It ends `ready` when
`auto_merge` is off, it has no goal, or GitHub refuses the merge.

No checks five minutes after a push counts as passing. Only unfinished GitHub Actions suites extend the wait, up
to 15 minutes.

#### Reviews

- **Reviewer:** the first task-policy pair whose model did not write the pull request, whatever its engine
  ([Task policy](#task-policy)). Inactive profiles are skipped. With no reviewer, the task ends `ready` and
  unreviewed, and only an operator can merge it.
- **Tools:** no edit tools. The reviewer doesn't rerun checks that passed at that head. It runs a command only to
  confirm a finding or cover an acceptance check. With no code-host checks, it runs the acceptance checks.
- **Input:** the diff, spec, acceptance checks and current pull request description, up to 8,000 characters. Fix
  summaries, or fallbacks, are added once as `Fix round <n> (<run id>)`. It also gets failing base checks and any
  report of untested changed lines, as data (`code_host.uncovered_lines`). This repo's CI posts that report, and
  its type check fails only added errors (`deploy/type_ratchet.py`).
- **Paths:** an unexplained change outside the issue's `Paths:` is a finding. AGENTS.md's versioning rule decides
  about version files instead.
- **Merge bar:** a finding blocks only if it means main would not be better with the pull request merged as it is.
  Others are follow-ups, marked `blocking: false` in `submit_review`. Unmarked findings block. `changes` needs a
  blocking finding. When a rule of thumb in the code
  misses a case, the reviewer is to raise it once, as a follow-up. It does not hold later rounds.
- **Later rounds:** the reviewer first judges earlier findings by stable id (`2.3`, `finding_resolved`). Unknown
  ids are left out. New findings must be bugs, failing checks or unfinished work.
- **Unchanged code:** a new finding on code unchanged since the last reviewed head is a follow-up
  (`review_follow_ups`). It still blocks when it names no file, is within 3 lines of a change, or is repeated
  within 15 lines in the same file. If the change cannot be read whole, only findings marked `blocking: false` are
  follow-ups.

Follow-ups are posted as not blocking, recorded in `follow_ups` and sent to no fix run. A round with only
follow-ups is clean. After the merge, the sweep files the last review's follow-ups once, as one issue
(`planner/follow_ups.py`, `follow_ups_ref`, `follow_ups_filed`). It has no goal label, so its goal can finish.

GitHub refuses verdicts from a pull request's author, so the run service posts a comment review.
`pull_request_reviewed` records its verdict and head. Fix runs get the reviewer's original text.

#### Dismissing findings

At Chill and Standard, `review.hold_minutes` above its default of 0 holds blocking findings before their fix run
(`waiting_on: review`). Assertive and YOLO never wait. An operator may dismiss findings with a reason or end the
wait ([REST API](#rest-api)). Finding numbers follow the reviewer's list, follow-ups included.

Only the remaining findings go to the fix run and next review. With none left, the round is clean. Dismissals are
posted on the pull request. When the wait ends, undismissed findings go to the fix run. Events are
`finding_dismissed`, `review_hold` and `review_proceeded`.

#### Budget holds

Before each run, the workflow sets its limit. It is the smaller of the task's remaining `max_usd` and its share of
what the goal has left.

- The goal's blocking line is `max_usd` plus its allowed overage. What it has left, after its tasks' spend, is
  divided among its running tasks.
- Shares are granted under one lock per goal (`run_service/goal_grants.py`). Each counts only until its run
  is recorded, only while its task runs, and for at most a day.
- A share cannot exceed what is left after other grants, or the task's own limit. Together, the grants in force
  never pass the blocking line. When everything left is granted, the scheduler admits no new task for that goal.

A run needs what the last run of its kind spent, and at least $0.10. With less, or if a run reaches its spend
limit, the task holds (`waiting_on: budget`). It stays `running` and keeps its repo-area lock and parallel slot.
With budget, it runs again. Smoke tasks never hold.

`POST /v1/tasks/{id}/budget` takes `raise` with a new `max_usd`, or `end`. If the next run is still short, the
hold repeats with current amounts. Goal-budget holds recheck every five minutes, or at once after
`POST /v1/goals/{id}/resume-budget`. After 24 hours with no answer, the task ends. Events are `budget_hold` and
`budget_decision`. `meta_harness/budget_request.py` writes the reason and reads its amounts back as
`budget_request`.

#### Merging

The goal's `auto_merge` is read when the merge is due. GitHub squash-merges only the reviewed head `sha`. A later
commit goes back to checks and review. A pull request that has already merged answers `merged`, and nothing is
merged into its branch.

**Files with authority.** These are files under `.github/` or `deploy/`, and `src/meta_harness/versioning.py`.
Changing or renaming one prevents a merge on code review alone (`OPERATOR_MERGE_PATHS`):

- At Chill and Standard, or with no goal, the task ends `ready` and names the paths. Only an operator's Merge
  takes it through.
- At Assertive and YOLO, another model's security review must pass it. An operator's own Merge needs none.
- `resume_by` identifies who asked. A supervisor's request never counts as an operator's.
- Workflows have repo secrets. Deploys apply Terraform as the project's owner and run scripts as root on the VM.
- The deploy runs `versioning.py` in a job with no Google Cloud identity. The deploy job checks that its answer is
  a version. The VM runs the file as `mh`, never root.

**Order.** Each repo merges one pull request at a time. A Postgres advisory lock lasts from checking the branch to
merging it. A branch that is behind is not merged. GitHub's merges endpoint brings in the base, since
`update-branch` can't add provenance trailers. The new head goes back to checks, so none merges against an
unchecked base.

**Standing reviews.** If bringing in the base leaves the pull request's diff unchanged (`same_diff`), its clean
review stands and only the checks run. This also applies to a repeated merge request. It is reviewed again if a
check fails, or the diff changed or cannot be read whole. Unreadable means 300 files or more, or a file with no
patch. A retry at the head of its last clean review also needs only checks (`resume_state`). If that event cannot
be read, it is reviewed.

**Conflicts.** The host merges the base into the fix run's clone. The run resolves the markers, and Publish
commits the merge. Its head needs checks and a new review. On a repeated merge request, conflicts are fixed before
review. Conflict fixes and other fixes each have their own `max_rounds`. The repo's AGENTS.md decides version and
lock files. Where pull requests set no version, the base's version files stay. Otherwise, the pull request's bump
goes on the base's version. The lock files' tool regenerates them.

#### Workflow-file approval

GitHub runs changed workflows on push, with the repo's secrets. So any change under `.github/workflows/` must be
passed before its push. A person passes it at Chill and Standard, or with no goal. A security review passes it at
Assertive and YOLO. `code_host.publish` enforces this at the push. Local repos run no workflows and need no pass.

- **Exact change:** Git compares the commit to be pushed with where it left the base. The digest covers changed
  paths, and their modes and contents before and after. A new digest needs a new pass.
- **What is shown:** Git reads the whole directory, so it finds even a file whose name it would
  print in quotes. It shows the change as text, since a
  `.gitattributes` could otherwise hide it. Hidden and reordering characters are written out. Over 100,000 characters,
  the
  push is refused.
- **Who approves:** a signed-in console user who can see the task, never an API key or a service's own work. The
  approval names the digest they saw. It is refused if the change is different by then (`tasks.workflow_change`,
  `workflow_change_approved`).
- **Wait:** the task holds as `waiting_on: workflow_change`. Approval only asks the workflow to push again, and
  the push checks it. After a day, the task fails with nothing pushed. A run outside the Task API
  has no such wait, so its push is refused.
- **Access:** GitHub connections need `workflow` and `repo`. Those made without them must be made again. With no
  operator, the GitHub App needs Workflows: read and write, requested only for a push that changes a workflow
  file. Unreadable access counts as none.
- **No access:** an issue whose `Paths:` name a workflow file is held, and the hold says how to give access
  (`code_host.why_no_workflows`). A run that changes one fails before anyone is asked. The supervisor does not
  retry it.

#### Security reviews

At Assertive and YOLO, another model reviews workflow changes before their push. It reviews pull requests that
change files with authority before their merge (`run_service/security_review.py`).

- **Run:** a task-policy reviewer uses prompt `security-v1`, within the task's limit and goal's budget. It works
  on the default branch, so an `AGENTS.md` changed by the author cannot instruct it.
- **Input:** the change is data between markers made new for each prompt. No shown line is dropped, and hidden and
  reordering characters are written out. The prompt shows at most 100,000 characters of it. A workflow review gets
  the change the push saved.
- **Pull requests:** the whole pull request is covered, since deploy files can run any other file. Files with
  authority come first and must be whole. Others not shown are named. It does not pass if a file with authority
  uses a changed file not shown, or if 3,000 or more files changed.
- **Pass:** a clean verdict with no finding, for one task and digest (`tasks.security_review`,
  `security_reviewed`). The first verdict stands. A pull request's digest covers every changed file's name and
  contents. The verdict stands if bringing in the base changes none of them.
- **Enforcement:** the push and merge each work out the digest and read the goal's level. If the push still
  refuses a passed change, a person decides. The merge reads the head before and after the files. GitHub merges
  only that head.
- **Not passed:** it goes to a fix run, within `max_rounds`. Before a push, the fix's clone gets the last run's
  work from that run's git directory, as uncommitted changes. The fix's commit replaces the rejected one, which is
  never pushed. If
  that one was a merge, the new one keeps its parents. Before a push, the task fails with nothing pushed if no fix is
  left or
  the fix run does not finish.
- **No verdict, no pass:** before a push, the task fails with the reason. Before a merge, it ends
  `review_unresolved` for the supervisor. Neither waits for a person.
- **Older holds:** the supervisor asks once per commit for a merge an earlier version held. If it is held again,
  an operator decides.

#### Checks on the base

A repo's `default_checks` run in a task's sandbox, once per untouched base commit (`run_service/base_checks.py`,
`run_service.base_check`):

- Before the first run, `known_base_checks` reads the results. The run is told which checks fail, with their
  output, and to leave them alone.
- Missing results become passes only if all the code host's own checks passed that commit (`host_passed`).
  Otherwise, missing checks run in a separate sandbox beside the first run (`run_base_checks`). Tasks share them.
- Each has `MH_BASE_CHECK_SECONDS` (20 minutes by default), then counts as failing. Results are `base_check_ran`
  events.
- Reviews wait for these checks. Failures already on the base do not block. A check that passes on the base but
  fails on the pull request blocks.
- Acceptance checks never run on the base. A repo without `default_checks` is not checked. An unreadable base
  holds no task.

Task runs leave the whole suite to the pull request (`docs/specs/work-with-repo-ci.md`). Fix runs get up to 4,000
characters of the failed job's log (`code_host.failed_job_log`), or the check's summary if it cannot be read.

#### Repairing main

A merge never waits for main's own checks or repair. It still takes in the base and needs its own checks and
review to pass. If main cannot be read, the merge goes on. At `merge_wait_minutes: 0`, code-host failures on main
are not checked or repaired. Above 0 (60 by default), they are.

Merges (`repair_base`), first runs, waits on merge checks and goal sweeps can take the next repair step. One row
per commit (`run_service/base_repair.py`, `run_service.base_repair`) keeps two from taking the same step:

1. **Rerun:** failed Actions jobs run again, up to `remedies.rerun_checks`. Only the base's newest commit is
   rerun, and it is read again just before each rerun. An older deploy could put old code over new.
2. **Fix:** if they fail again, or are not Actions jobs, one task fixes them.
3. **Ask:** the operator gets Rerun checks and Fix it if the first fix cannot start, at any level. Chill and
   Standard also ask when it ends and the same checks fail. Assertive and YOLO first try one more task, on the
   strongest tier. If that fails, the goal's report offers both actions, and no more
   fixes start unasked.

`planner/base_fix.py` starts these fixes, and those for standing checks:

- The fix is an issue of the goal that found the failure, kept in Muxxy and never held for its size. Standing
  checks become its acceptance checks. Code-host checks run on its pull request. Their logs are quoted line by
  line, so no line reads as a heading, command or setting.
- A goal that asks first gets a `fix_base` need (`POST /v1/goals/{id}/base-fix`). Others start at their next
  sweep. The fix follows its goal's merge rules.
- Each repo has one open fix, whichever goal made it. Set-aside fixes do not count. Each commit gets one fix,
  except for the second try above or a new code-host failure.
- If the goal that found the failure ended, the next active goal with that repo takes over its code-host failures.
  Once those checks pass and no fix is open, the `planner.base_fix` row is deleted. A later failure is new.
- `planner.base_fix.why` says why a repair failed. Nobody is asked about a base that passes again. Each start is a
  `base_fix_started` event.

The supervisor asks at once for the merge of an older `ready` task with `WAITS_FOR_BASE` in its reason. Its goal
must merge by itself, or the merge must already be asked for.

#### After a merge

`Closes` closes the issue. The task stays `running`, with its repo-area lock, until the merge commit's checks end,
deploys included (`merge_checks`). For a canceled or failed check, the base's newest commit that holds the merge
decides. Canceled checks wait for that commit's run. Failed checks wait while that commit's checks run. They stand as
failed if those checks finish without running the same one.

With repair on, the task owns what its merge broke (`base_repair.watch`). No base fix starts until the task is
over. Failed Actions jobs are rerun before its fix, only while its commit is newest. Each failed check has one
owner, in this order:

1. If it failed on the commit before the merge, the base's own repair owns it.
2. If it failed on the merge commit, the task that merged it owns it, whatever merged later.
3. If it failed only on the newer commit that judged it, the other task that merged that commit owns it. If there
   is none, this task does.

If the owner cannot be worked out, this task fixes it. Other owners' failures are listed as `inherited`, and the task's
reason names them. An inherited deploy failure means the change is not live.

- If checks pass, only inherited ones fail, or none appear within five minutes, the task ends `closed`.
- A failure with no output starts no fix. The task ends `failed` for an operator.
- Other failures start a fix run from the base, with their output as untrusted input. Its new pull request, on
  `mh/<task>-merge-<n>`, closes no issue. It goes through review, merge and this wait again.
- If the fix changes nothing, checks are read once more. The task ends `failed` only if they still fail.
- Fixes are limited to `max_rounds`, and their runs count toward `max_usd`. If either runs out, or checks run past
  120 minutes, the task ends `failed`.

The registry's `deploy_check`, or the one check named as a deploy (`repos.found_deploy_check`), says whether a
change is live. Choices come from `GET /v1/repos/{owner}/{name}/checks`. `merge_checks` records `deploy_check` and
`live`, when known.

When a task ends `ready` or `review_unresolved`, its repo-area lock is released. The sweep then watches its pull
request. It records `pull_request_checks` only when checks settle. `pull_request_merged` closes the task, and
`pull_request_closed` cancels it. These events share the workflow's ids, so each fact is recorded once.

#### Versions

A task's merge commit has a `Version:` line: `feature` for a feature task, `none` for docs or test, otherwise
`fix`. After-merge fixes use `fix`. In this repo, CI fails a pull request that changes a version file, so parallel
ones do not conflict.

`src/meta_harness/versioning.py` takes the base in `VERSION`. It bumps it for each first-parent commit on main
since `VERSION` last changed. Features are minor bumps, fixes are patch bumps, and changes that ship nothing are
none. Each kind comes from `Version:`, then the subject's prefix, then `fix`. Version files hold the base and
change only with `VERSION`.

Deploys read all history. The edge image gets the version as a build argument, and services get `MH_VERSION`.
After its smoke task passes, the deploy publishes `v<version>` on that commit. Its update starts once, after a
harmless SSH login works ([Deployment](#deployment)).

#### Repo health and copied issues

- **Health:** `GET /v1/repos/health` covers repos in the registry or with an open goal (`planner/repo_health.py`,
  [Console](#console)). It keeps what it reads of the default branch from the code host for ten minutes. The last
  deploy counts no matter who merged it.
- **Security alerts:** each day (`MH_SECURITY_ALERTS_SECONDS`), `planner/security_alerts.py` reads registered
  repos' open code scanning and dependency alerts. It files new high or critical alerts in their trackers, at most
  ten per repo per read. Each is filed once (`planner.security_alert`, `security_alert_filed`). They get no goal
  label, so none is fixed unasked. If alerts cannot be read, a log says what GitHub App access to grant.
- **Copied issues:** `planner/copies.py` hashes an issue's title with the planning task its provenance names, or else
  with its body. It leaves out the body's dependency and source lines. A goal's later match is held,
  naming the first, and makes no task. Run anyway takes
  it in. An issue with almost no text and no planning task is never a copy.

#### Temporal patches

Workflows started before a patch keep their earlier steps.

- `review-follow-ups`, `review-merge-bar`: Both kinds of follow-up.
- `review-hold`, `no-review-hold`: Dismissal hold, and its Assertive and YOLO exception.
- `operator-review`: Claimed review's wait.
- `budget-hold`, `budget-hold-again`: Budget hold, and its repeat.
- `base-before-review`: Base before review, and separate conflict rounds.
- `clean-review-stands`: Retry keeps its clean review.
- `same-diff-no-review`, `resume-standing`: Review stands on the same diff, including a repeated merge request.
- `conflict-first`: Conflict fix first on a repeated merge request.
- `workflow-approval`: Workflow approval. Without it, the push is refused.
- `security-review`: Security reviews. Without it, a person approves pushes, and merges are held for an operator.
- `base-checks`: Standing checks on the base.
- `base-repair`: Base repair. Waiting workflows merge when they next ask.
- `merge-base-health`: Earlier wait for main, only in workflows without `base-repair`.
- `merge-checks`: Wait after a merge. Without it, the task ends `closed` at the merge.
- `merge-checks-judged`: Waiting reasons, no-output rule and second look.
- `merge-asked-stands`: A merge a person asked for still stands after the fixes it needed.
- `review-dismiss-by-id`: A dismissal names a finding by its id.
- `retried-runs-number-on`: A retried task's runs continue its numbers.
- `smoke-task`: A smoke task ends when its run does.

### Operator review

The console shows and notifies of reviews in progress (`console/src/features/tasks/reviewing.tsx`). Operators can
take one over, or comment on its diff under their own name (`console/src/features/tasks/OperatorReview.tsx`). The
task service has the routes:

- `POST /v1/tasks/{id}/review/claim` works at any point in a running task's review loop. The first claim wins.
  Others are refused with the holder's name (`review_claimed_by`, `operator_review_claimed`).
- `POST /v1/tasks/{id}/review/verdict`, once the round waits, takes `clean` or `changes`. It includes kept agent
  findings (`keep`) and the operator's own (`findings`). Only these go to the fix run. With none, the round is
  clean. A pull request comment names the operator (`operator_review_submitted`).
- `POST /v1/tasks/{id}/review/release` returns the round to the agent's verdict (`operator_review_released`).

The agent still finishes and posts its review. The task then stays `running` as `waiting_on: operator_review`,
with its repo-area lock. This wait survives restarts, and only the operator can release the claim. A claim covers
one round and skips `review.hold_minutes`.

### What the meta-harness writes

Every text the control plane writes for people goes through `src/meta_harness/outbound/`.

`outbound.prepare(text, Context)` returns `Checked`, the only type tracker and code-host adapters accept.
`outbound.require` refuses plain strings, text for another destination and bodies used as titles.
`outbound.for_tracker` requires the kind and author. A default could let model text skip the writing pass.

| Stage, in order | What it does | Applies to |
|---|---|---|
| `redact` | Replaces credentials before later stages or models see them | Every text, only when `credential_redaction` is `true` (off by default) |
| `deslop` | Runs the writing pass | Model text (`generated`), never titles, operators' words (`person`) or fixed strings (`fixed`) |
| `inert` | Stops mentions and model-written closing references from acting, with code spans. Beside a stray backtick, uses zero-width spaces, since a span could leave them live. Leaves code and our `Closes` line alone | GitHub text from a model or this code, never an operator's words. Closing references only in model text |
| `fit` | Cuts to GitHub's 64,000 characters, Jira's 31,000 or a title's 250. Says when a body or comment is cut | Every text |
| `stamp` | Adds provenance last, so nothing rewrites or cuts it | Text with provenance, never titles |

In a composed post, each model-written part is prepared as `generated`, then the whole as `fixed`. The whole is
still redacted and cut, but not rewritten.

Stages in `outbound/stages.py` run in `STAGES` order. A failed stage passes its text on unchanged, unless it
blocks. A blocking stage's failure or refusal raises `Blocked`, with the stage and a remedy. Only `redact` blocks:
its failure stops the post. Callers record `Checked.report` as `writing_checked`, with `redacted` when credentials
were removed.

#### Credential redaction

Redaction is on only with `credential_redaction: true` in the task policy. If the policy cannot be read, the last
read setting stands. If it was never read, redaction is on. `outbound/credentials.py` replaces these with
`[redacted]`:

- **By format:** private keys, URLs with a user name and password, Slack webhooks, `Basic` or `Bearer` headers, and
  JSON Web Tokens. Also GitHub, Anthropic, OpenAI, AWS, Google, Slack, Atlassian, npm and PyPI tokens.
- **By value:** this service's environment variables with names ending in `KEY`, `TOKEN`, `SECRET` or `PASSWORD`,
  or their plurals, and passwords in URL variables. Each key in a list such as `MH_SERVICE_KEYS` is redacted.
  Values under 12 characters and file paths are not.

Personal data, such as names, email addresses, phone numbers and addresses, is never redacted. Each redaction logs
a warning to replace the credential. It names the kind, never the value.

#### Writing pass

The pass checks new text only. It never touches code, diffs, quotes, logs or check output.

Every prompt whose answer people read ends with the writing rules (`src/meta_harness/outbound/rules.py`). They
come from the shipped, locked file named by `config/planner.json`'s `writing_pass.rules`, never stored
configuration. A test fails any `/v1/structured` system prompt without them. Writing profiles use the
`no-ai-slop2` skill. Planning runs can only read its rules, not run its scanner.

The control plane then checks the text in `src/meta_harness/run_service/writing.py`:

- At Publish: pull request and fix-round summaries, but not the lines added around them.
- Before posting: review summaries and findings, dismissals and operator verdicts.
- At plan approval or filing: plan and follow-up issue bodies.
- Before saving: goal updates (`goal_update_written`), at their goal's cost.
- Before keeping or returning: Overview reports (`overview_report_written`) and answers
  (`overview_question_answered`), at no goal's cost.

The last two stay in the console as `own` text. Their events include `writing` if the pass finds something.

1. The locked skill's `no-ai-slop-scan.py` runs in a child process, with no model or inherited environment. Only
   hits it decides itself count. Names in `writing_pass.names` and hits on lines that must stay do not.
2. Findings, with their line or long sentence quoted, lead to one rewrite through `/v1/structured`. `writing_pass`
   sets the model. Text over 20,000 characters is not rewritten.
3. A rewrite must have no findings and keep headings, links, code, numbers and listed names. It must keep
   `Paths:`, `Depends on:`, `Closes` and lines under `## Acceptance checks`. Otherwise, the original is used and
   the reason recorded.

The writing pass never stops a post. Text stays unchanged if the scanner or HTTP Gateway fails, or the pass
exceeds 70 seconds. `writing_checked`, on the task or tagged with an issue's goal, records findings, outcomes,
cost (kind `writing`) and changed text. `writing_pass: false` in the task policy turns off the pass, but prompts
and runs keep the rules. The planner and run-service worker check the settings and rules file at startup.

CI scans every user-facing string of three words or more in `src/` and `console/src`
(`tests/outbound/test_fixed_strings.py`). Hits the scanner decides itself fail the change. It skips docstrings,
SQL, migrations, tests and the names in `MODEL_FACING`.

#### Provenance

After the writing pass, each code-host or tracker text gets one line from
`src/meta_harness/run_service/provenance.py`:

    Provenance: meta-harness 0.49.0; kind review; task t-12; model harness:pi-review/x:y; round 2

It names the version, the kind (`pull_request`, `review`, `comment` or `issue`), and these where known (`by` is
the operator):

- **Pull request description or fix section:** task, run, model and fix round.
- **Review or inline comment:** task, reviewer's model and round.
- **Pull request comment:** task, and the operator for a console line comment.
- **Plan or split issue:** goal, planning task, and the operator who approved or split.
- **Tracker comment:** goal, and the task for progress.

All commits the meta-harness makes, including conflict, base and squash merges, have trailers where known. These
are `Meta-Harness-Version`, `-Goal`, `-Task`, `-Run`, `-Model`, `-Round` and `-By`. In squash merges, they follow
`Version:`. Local merges make no commit and have none.

`pull_request_opened`, `pull_request_reviewed`, `pull_request_merged` and `pull_request_commented` carry the same
fields as `provenance`.

### Run provenance

`src/meta_harness/run_service/run_provenance.py` records each Task API run's source from control-plane data, never
the run's output. It records the task, goal, issue (`external_ref`), parent task and type. It also records the
run's number, kind (`task`, `review` or `fix`), pair, template and route tier.

Each run names the one it follows, even in an earlier workflow. First runs and parallel attempts follow none.
`workflow` starts at 1 and increases each time the task is sent back.

`record_prompt` adds `run_provenance` before `run_prompt`. Its stable event id includes `workflow`, since a task
sent back without a pull request may restart run numbers. Each run must belong to its task. Any run it follows
must be a lower-numbered run of that task, under `run-task-<id>` or `<id>`. Otherwise, an error is logged with no
record, and the run still starts.

Publish adds the record under the pull request description's Run heading, and its goal to the provenance line. It
puts `Meta-Harness-Issue` before the commit's trailers and the goal in `Meta-Harness-Goal`. Fix runs add their
lines once, under `Run for fix round <n> (<run id>)`, even if Publish is retried.

The record comes from the task the workflow loaded, passed as activity input, and adds no activities. Workflows
from before it record later runs without the issue and parent task.

### Sequences

#### A task from admission to its pull request

```mermaid
sequenceDiagram
    autonumber
    participant S as Scheduler
    participant TS as Task service
    participant W as RunTask workflow
    participant A as Activities
    participant SB as Sandbox: harness server and pi
    participant GW as HTTP Gateway
    participant CH as Code host
    participant EV as Event service

    S->>TS: list queued tasks
    S->>S: admit: limits, budget, areas
    S->>W: start through Temporal
    W->>A: prepare the prompt, route the task
    A-->>W: tier and its candidates
    loop each candidate until a run ends for good
        W->>A: run_harness
        A->>CH: clone on the host
        A->>SB: start the sandbox, or re-attach to it
        A->>GW: issue the run grant
        A->>SB: POST /run with the grant key
        A->>SB: GET /events
        loop each turn
            SB->>GW: model turn on the grant key
            GW-->>SB: turn, usage, run total
            SB-->>A: run events
            A->>EV: append
        end
        A->>SB: GET /usage
        A->>GW: revoke the grant, read what it counted
        A->>SB: remove the sandbox
        A-->>W: result and cost
        W->>EV: attempt_finished
    end
    W->>A: publish from the workspace
    A->>CH: push the branch, open the pull request
    W->>W: review loop
```

#### The console following a run

```mermaid
sequenceDiagram
    autonumber
    participant A as Run activity
    participant EV as Event service
    participant C as Console, through the edge

    loop each batch of run events
        A->>EV: append
        EV->>EV: validate, store, notify with the position
    end
    C->>EV: read from position 0
    EV-->>C: history and its last position
    C->>EV: tail from that position
    loop each notification
        EV-->>C: new events in position order
    end
    Note over A,EV: an outage waits in the client's outbox and never blocks the run
```

#### The review loop on an open pull request

```mermaid
sequenceDiagram
    autonumber
    participant W as RunTask workflow
    participant A as Activities
    participant R as Review sandbox, another model
    participant F as Fix sandbox, the author's model
    participant CH as Code host

    loop until it merges or its fix rounds run out
        W->>A: bring_base
        W->>A: wait_checks
        A->>CH: poll checks, rerun failed jobs
        alt a conflict, or a check still fails
            W->>F: fix run in a new session on a fresh clone
            W->>A: publish
            A->>CH: push to the branch
        else checks passed
            W->>R: review run
            R-->>W: submit_review: verdict and findings
            W->>A: post_review
            alt a blocking finding
                W->>F: fix run with the findings as data
                W->>A: publish
            else clean
                opt it changes files with authority, at Assertive and YOLO
                    W->>R: security review run on the default branch
                    R-->>W: verdict, kept by digest
                end
                W->>A: merge_pr
                A->>A: check who may merge these files, and any verdict
                A->>CH: squash-merge the reviewed head
                W->>A: wait_merge_checks
            end
        end
    end
```

#### A cancel or the kill switch

```mermaid
sequenceDiagram
    autonumber
    participant C as Console
    participant TS as Task service
    participant S as Scheduler
    participant W as RunTask workflow
    participant A as Run activity
    participant SB as Sandbox
    participant GW as HTTP Gateway

    alt cancel one task
        C->>TS: POST /v1/tasks/{id}/cancel
    else kill switch
        C->>S: POST /v1/kill-switch
        S->>TS: at the next pass, record each task it stops
    end
    S->>W: at the next pass, cancel through Temporal
    W->>A: cancel
    A->>SB: POST /cancel, which stops pi
    A->>GW: revoke the grant
    A->>SB: remove the sandbox
    A-->>W: what the run spent
    W->>TS: canceled
```
## The harness

A harness is the coding agent in a harness profile's image. The image must
serve the Run API and honor the run's pinned model. The default is pi,
in `images/harness-pi/`.

### Model client

`extension/model-client.ts` is the only provider pi can see. It has one model
and sends each turn to the HTTP Gateway's `/v1/conversations/turn`.

- The run grant decides the provider and model ([Model calls inside a
  run](#model-calls-inside-a-run)). Its key comes from the current run on each
  turn, never from pi's provider config.
- The client holds no per-provider message code. Tool results have one form.
- Costs come from the gateway. Cache writes are counted apart by lifetime,
  since they bill differently.
- Each request asks for `extended` prompt cache retention, keyed by
  `harness_session_id`. A test or build can outlast the default cache.
- The system prompt and tool list stay byte-identical for the whole run, with
  no timestamp or run id, so the cache holds.
- The client doesn't replace tool results that a gateway guardrail blocks. The
  gateway's guardrails are off as shipped.

### What pi loads

The harness server decides everything pi loads (`harness.ts`). Nothing loads
from the task repo's `.pi/` directory, and pi reads no settings file.

- Extensions: The bash allowlist, owned tools and model client only. The CLI's
  `codemode`, `tool_search` and MCP extensions stay out. `codemode` can call
  models with the session's credentials.
- Models: The server holds no provider credential and removes provider keys
  from its environment. It stops at startup if pi can reach another model. It
  never calls `setModel` or registers a virtual model.
- Context files: Off. No prompt includes `AGENTS.md`; an agent must read it.
- `retry.enabled`: `false`. pi's retries would stack on the gateway's fallback
  chain. A failed turn fails the run, and the workflow's Decide step picks
  the next candidate.
- `cacheWarming`: `off`, and the model declares no `promptCache` lifetime.
  Warming calls are billed.

**Skills** (`src/meta_harness/config/skills.py`) are the `skills` configuration
kind, versioned and available to every goal.

- A skill is a `SKILL.md` and the files beside it. It holds text files only: at
  most 200, 256 KB each and 2 MB in all. Paths stay inside the skill.
- A profile names its skills, which must exist, and needs the `read` tool. A
  skill a profile names cannot be removed.
- `POST /run` sends the files. The server writes them outside the workspace,
  so none reaches the pull request, and loads no others. If the skills cannot
  be read, the run goes on without them.
- Skill scripts run in the sandbox, under the profile's allowlist and the
  egress proxy. A skill grants no access.
- Only an admin imports a skill, from an uploaded folder or a git repository.
  The URL is `https` on a public host that resolves to no private address, and
  git follows no redirect. The import keeps the commit it read.
- Reading an import saves nothing. The admin reads every file before saving.
  The form picks the registered repo, branch or tag, and directory from lists.
- A new shipped skill or profile reaches a deployment as a new version. So does
  a skill or bash command added to a shipped profile. A name any earlier
  version held is never added again, so an operator's removal stands.

**Locked skills** are ones whose script the control plane runs, or whose text
it puts in prompts. An admin who could change one could run code that holds the
control plane's credentials, so only a pull request changes one.
`config/skills/locked.json` names `no-ai-slop2` and `adversarial-plan-review`.

- A save, rollback or import that would change or remove one is refused, and
  says to use a pull request. No other skill can be marked locked.
- Each deploy sets the stored copy to the shipped files (`store.sync_locked`),
  as a new version with `"locked": true` in its source.
- The control plane reads the script and text from the shipped files, never
  from stored configuration. The script runs with none of its environment.
- The Skills page shows a lock with the reason, and no remove button.
- A service that uses a locked skill does not start if the list is unreadable,
  names a missing skill or omits the one it needs. Those are
  `writing_pass.skill` in `config/planner.json` and `adversarial-plan-review`.

### Tools

A profile's `tools` list chooses from these. Those after `bash` are in
`extension/owned-tools.ts`. None of them writes to the code host.

- `read`, `ls`, `find` and `grep`.
- `write` and `edit`, with no protected-path check.
- `bash`, limited to `bash_allow`. Profiles set no timeout or output cap.
- `submit_review`: In review profiles. Ends a review with `clean` or `changes`,
  its findings, and its judgment of earlier findings. The run service posts
  them.
- `update_plan`: Added with `write`. Records the plan for the Task page.
- `create_issue`: In planning profiles. Records an issue draft. The same
  `draft_id` replaces it, and one that depends on itself is refused. The
  planner creates issues once the plan is approved.
- `plan_issue`: Added with `create_issue`. Keeps, splits or leaves out an
  existing issue in the plan.
- `plan_summary`: Added with `create_issue`. Records the plan's approach and
  gaps.

### Loop policy

The harness server aborts pi at `max_turns` or `max_minutes`.

pi compacts a long conversation: it replaces the older part with a summary. With
its own defaults, it starts when 16,384 tokens are left and keeps the latest
20,000. The harness server declares every model as a
200,000-token context with 8,192-token answers, whatever its real limits.

The run's pinned model writes the summary. Nothing makes it keep the task, its
acceptance checks or the plan. Each compaction is a `compacted` event
(`docs/specs/context-compaction.md`).

### pi sessions

`harness_session_id` names one pi conversation. Every run starts its own, named
after its `run_id`. So a later candidate never reads another model's
transcript, and a reviewer never reads the author's. Fix runs start new
sessions too, since a saved session cannot be restored.

The conversation is in pi's session directory, outside the workspace, until the
sandbox is removed. The HTTP Gateway keeps no copy. The event service keeps
turn text and tool calls, each cut to 2,000 characters.

### Events

The harness server turns pi's SDK events into the typed Run API events in
`server/event-log.ts`. The run activity is the stream's only reader. It
forwards `HARNESS_EVENT_TYPES` to the event service with stable ids, so reading
one again adds nothing.

### Harness profiles

A harness profile is the harness half of a router candidate.
`config/harness_profiles.json` seeds `pi-lean`, `pi-careful`, `pi-review` and
`pi-plan`.

- `image`: The sandbox image. `null` is the deployment's default, with Node,
  git, Python 3.12, uv and Poetry.
- `tools`, `skills`: What the run may use.
- `max_turns`, `max_minutes`: The run's limits. One try of the run activity may
  take `max_minutes` plus 10 minutes.
- `resources`: CPU and memory. 2 CPUs and 4 GB when left out.
- `bash_allow`: Programs `bash` may run. Others, and command or process
  substitution, are refused. The sandbox is the security boundary. A profile
  without the list may run any program.
- `services`: `["postgres"]` or `[]`. Left out, `MH_SANDBOX_SERVICES` decides.
  The VM sets it to `postgres`.

`pi-review` and `pi-plan` have no `write` or `edit`. `pi-plan`'s `bash_allow`
names only programs for reading, but cannot limit subcommands. The run service
checks every profile and tier candidate at startup (`run_service/routing.py`).

**A run's database.** `postgres` starts a container
(`MH_SANDBOX_POSTGRES_IMAGE`, default `postgres:16-alpine`) on the run's own
network, before the sandbox. The sandbox starts once the database takes connections.

- It has 2 CPUs, 2 GB and no host port. Its data is in memory and counts
  against that limit. If killed, it restarts empty. It is removed with the
  sandbox.
- The sandbox reaches it by name, without the egress proxy. Its URL is in
  `DATABASE_URL` and `MH_DATABASE_URL`, or the names in
  `MH_SANDBOX_DATABASE_ENV`.
- `MH_REQUIRE_DATABASE=1` makes this repo's tests stop at once if they cannot
  reach it (`tests/conftest.py`).

Test runners would count the machine's cores, so `MH_SANDBOX_CPUS`,
`PYTEST_XDIST_AUTO_NUM_WORKERS`, `VITEST_MAX_THREADS` and `VITEST_MAX_FORKS`
give the sandbox's.

Every `SERVICE_WATCH_SECONDS` (15), `sandbox.lost_service` checks the database
and the egress proxy. If either is gone or stopped, or the database restarted,
the run stops at once. It records `run_service_lost` and ends as `ServiceLost`,
with no retry. The next candidate gets a new sandbox, or with none left the
task fails with that reason.

## Harness execution

### Sandbox

Each run has its own Docker container, network and workspace. A retried
activity re-attaches to its container. The sandbox is removed when its run
ends, or by `cleanup_run` when the activity runs out of retries.

- **Privileges.** The container runs as the worker's user, with all
  capabilities dropped and `no-new-privileges`. The profile caps CPU and
  memory, and it may have 4,096 processes. Its image is never pulled.
- **Network.** Each network is internal, has no route out and holds no other
  run's sandbox. The only way out is the egress proxy, which allows the HTTP
  Gateway, the code host and package registries (`EGRESS_ALLOW`,
  `samples/temporal-run-task/Makefile`). The worker reaches the harness server
  through the proxy's control listener on `127.0.0.1`. No sandbox can reach
  that listener, and no sandbox port is published.
- **Credentials.** A sandbox holds no provider key, gateway API key, code-host
  token or SSH key. The control plane clones on the host, and only Publish pushes
  ([Security](#security)). The run grant key arrives in the `POST /run`
  body.
- **Run grant.** It pins the provider and model, caps spend, and expires 5
  minutes after `max_minutes`. It is revoked when the run ends or is canceled.
  If revoking fails, it stays live until it expires. After a worker restart it
  stays live for the next attempt.
- **Server token.** The agent must never be able to read it ([The run
  loop](#the-run-loop)).
- **Workspace.** The repo is at `/workspace`. Its git directory is outside the
  workspace and mounted read-only.

Nothing a run writes may run on the host (`code_host._git`):

- After the clone, every host git command names the git directory and work
  tree, with hooks off. A rewritten `.git` file has no effect.
- Once the agent has started, every one also turns off `core.fsmonitor`. It
  first refuses a workspace with a `.git` below its top, because git would read
  that repository's configuration. The task then fails, to be retried.
- Status and diff ignore submodules.

### Harness server

`server/main.ts` runs pi in-process and serves one run at a time. `POST /run`
and `POST /followup` are idempotent on `run_id`, so a retry never starts pi
twice. Every call but `POST /token` needs the sandbox's bearer token, and none
is accepted until it is set.

| Endpoint | Purpose |
|---|---|
| `POST /token` | Set the bearer token once. A second is refused. |
| `GET /health` | Workspace present and gateway reachable. |
| `POST /run` | Start a session with its prompt, profile, skills, thinking level and grant key. |
| `POST /followup` | Send new input to this session, with a new grant key. Unused. |
| `GET /events` | Stream events, resumable with `Last-Event-ID`. |
| `GET /status` | The run's state and last event id. |
| `POST /messages` | Deliver an operator's message at the `next_turn` or `after_stop`. |
| `POST /stop` | End after this turn as `FINISHED` (`stopped_by_operator`), so the work publishes. |
| `POST /cancel` | Stop pi and wait until the run ends. |
| `GET /usage` | Token, call and cost totals. |
| `GET /record` | What the run did, for a fallback summary (`run-record.ts`). |

### Executor backends

Docker is the only backend (`run_service/sandbox.py`). A run whose image is
missing fails at once.

## Metering

`tasks/performance.py` works this out from events on each request:

```
dollar-hours per successfully completed task = Σi (Di × Hi) / Σi Ci
```

- Di, dollars: the attempt's `spent_usd` in `attempt_finished`, which the HTTP
  Gateway counted.
- Hi, hours: from the attempt's `run_prompt` to its `attempt_finished`.
- Ci, success: half for passing its last code-host checks, and half for its
  merge.

Attempts include review and fix runs. Spend on tasks that did not merge is
wasted spend.

### Spend controls

- **Run:** the HTTP Gateway refuses a turn once the run has spent its grant's
  limit. That `402 run_grant_spend_limit` ends the run `ERROR` with
  `spend_limit`.
- **Time:** the harness server ends a run `EXPIRED` at `max_minutes`. The
  activity timeout and grant expiry also stop it.
- **Goal:** budgets hold admission (below). A running task's grants count
  against its goal until each run is recorded, for at most 24 hours. One lock
  per goal stops two runs being promised the same money
  (`run_service/goal_grants.py`).
- **Everything:** the kill switch cancels running tasks and admits none. Its
  `drain` mode admits none and lets running tasks finish. Only an admin may
  change it.

Ceilings: [Task policy](#task-policy).

## Scheduling

### Admission

The scheduler runs a pass every `MH_ADMISSION_SECONDS` (3)
(`scheduler/admission.py`).

- **Order:** users take turns, fewest running or picked tasks first. Priority,
  then age, orders each user's tasks and settles a tie between users. Tasks with
  no user come first.
- **Global limit:** the task policy's `max_parallel`, 12 as shipped, read each
  pass. The scheduler does not start, and a pass fails, if it is above
  `MH_MAX_SANDBOXES`. A deploy's smoke task is exempt.
- **Goal:** it must be active, except that a goal in planning may run its
  planning task. Its `max_parallel` caps its running tasks. `null` sets no
  limit but the global one, and the planner refuses a higher value.
- **Budget:** a task waits once its goal's spend, plus the grants of runs not
  yet recorded, reaches the blocking line. That line is `max_usd` plus its
  allowed overage. A budget that only warns or tracks has no line.
- **Dependencies:** the planner keeps a task `blocked` until they close.
- **Area:** a task waits while another task writes in its area.

An area is a path from the issue's `Paths:` lines. Two areas of a repo conflict
when they are the same or one is a directory above the other. A task with no
paths takes no area, and neither does one resumed only to merge
(`resume: merge`). Each still holds a lock row that counts it as running. An
open pull request's task counts too, but its areas block no one.

Locks are Postgres rows that expire after 6 hours, so a stopped
scheduler cannot leave a repo locked. The scheduler renews them while a task is `queued`, `running` or
`taken_over`. An advisory lock per repo keeps two schedulers from locking one
area.

Each queued task a pass does not start has a row with its reason in
`scheduler.task_hold` (`scheduler/holds.py`), until it starts or leaves the
queue. An area hold names every task in the way, in a fixed order. Rows survive
restarts, so `task_held` is recorded only for a new or changed reason. The Task
API serves the row as `held`.

Merges take turns per repo ([Review loop](#review-loop)).

### The supervisor

The supervisor (`src/meta_harness/supervisor/`) decides who has each task that has not ended `closed`, and acts on
one that nobody else has. The console calls it the Task Manager. It runs every `MH_SUPERVISOR_SECONDS` (60; 0 turns
it off).

| Owner | Meaning |
|---|---|
| `workflow` | Its RunTask workflow runs it |
| `scheduler` | Admission starts it or records why it holds it |
| `planner` | Its goal's sweep acts on it, or the planner splits its issue |
| `supervisor` | The supervisor acts on it or watches it |
| `operator` | It waits on a person, and its standing says what for |

Each task has exactly one owner. A task that is over, or [set aside](#what-a-goal-goes-on-without), is recorded under
`planner`.

- `rules.decide` is a pure, total function of a task's facts. A new status needs a rule. Tests check every combination.
  They fail one with no owner, an operator with no ask, or an owner that does not cover the task.
- A pass saves the task's owner, reason, ask, `moves` and review account (`saw`) in `supervisor.standing`. A changed
  standing records `task_standing`. The Task API serves the standing.
- When Temporal does not answer, the task is left as it is. When the code host does not answer, the supervisor never
  assumes a pull request merged or closed.
- A `blocked` task of a swept goal is an operator's, unless set aside, when a dependency is stuck. A dependency is
  stuck when its task ended and waits on an operator, or its task was set aside. It is also stuck when it is the
  blocked task's own issue, or no goal holds it. The standing names it.

**Limits on its own actions**

- A task must have had no workflow for three minutes before recovery. After three recoveries it fails, for an operator.
  A task asked to cancel, or stopped by the kill switch, is canceled instead.
- Counted send-backs share three tries (`drives`), and an operator's retry starts that count again.
- Asking for the merge of a `clean` pull request uses no try. It is asked once per head commit. When the only refusal
  is a running required check, it is asked at most five times at that commit.
- Retries after the worker's restart use `restart_retries`, capped at five. Then an operator checks for a restart loop.
  An operator sending the task back resets both counts, and so does `start_over`.
- A system failure is retried after 5 minutes, 30 minutes, then 2 hours, and only within a day of failing.
- A recovery, and every send-back except `start_over`, keeps what the task spent (`spent_carried_usd`). It never
  renews the spend limit. Only `start_over`, an operator sending the task back, or remaking it from its issue
  (`renew`) does.
- A failed action is tried again after a doubling wait of up to an hour. The Task API refuses an action that no longer
  applies.
- Checks or mergeability still unknown after a day are an operator's, unless the task is set aside. The code host's
  answer decides: `clean`, `conflict`, `checks_failed`, `checks_pending`, `blocked` or `unknown` (`supervisor/pulls.py`).
- A goal that asks first (`ask`) is asked before `merge`, `review`, `retry`, `retry_stronger`, `fix_again` and
  `start_over`. The action is its first button. A merge already asked for is not asked again.

`failures.py` calls a failure the system's only when its reason is on a fixed list. A reason naming the task's own
limit is the task's. A model reads each unrecognized reason once (`supervisor/diagnose.py`). It classifies the failure
and never picks an action. If the call fails, the failure stays the task's. Each call records `failure_diagnosed`, and
its cost counts as planning.

**Budget holds.** A raise by the supervisor always stays within the goal's budget, when it has one. The most one task
may spend is a hard cap.

- The raise is worked out from the task's whole limit. The workflow gets that limit less its earlier runs' spend.
- At Assertive and YOLO, a goal's budget also replaces the twice-the-limit cap and the try count.
- For a swept goal, the supervisor ends a hold that needs more than the hard cap, unless the goal asks first. At
  Assertive and YOLO it also ends one whose own limit it may not raise further.
- No remedy raises a goal's budget. A hold for that budget stays its owner's.

**Only a person decides**

- Raising a goal's budget, or resuming, approving or canceling a goal.
- The verdict of a review a person took over, and what happens in a review hold.
- A workflow-file change held for approval ([Review loop](#review-loop)).
- An approval or exception the code host requires (`merge_blocked`).
- A pull request no model could review, at every level (`merge_unreviewed`, reason `NO_REVIEWER`).
- A merge refused at its current commit (`merge_refused`), unless the task is set aside.
- A merge held for changes to files with authority (`merge_held`), unless the task is set aside. For a goal that
  merges by itself, the supervisor first asks for the merge, once per commit. The security review runs then.
- Merging with findings unfixed, merging when the goal does not merge by itself, or acting on a canceled task's open
  pull request. A canceled goal's pull requests stay open and ask nothing.

**Kill switch.** Only a person restarts a coding task the kill switch stopped (`stopped_by_switch`). A stopped planning
task needs Plan again. The switch stops running tasks; draining lets them finish. Both stop admission
([Admission](#admission)).

A RunTask workflow may run for 72 hours (`EXECUTION_TIMEOUT`). This limit must be longer than any bounded wait inside
it. An operator's review has no time limit.

Each goal's sweep, follow-up and plan collection runs separately. A failure is recorded on that goal (`sweep`) and in
`GET /v1/supervisor` (`sweeps_failing`), and the next goal still runs. An issue refused for missing checks is read
again on each sweep. A failed supervisor pass is logged and reported there too. The Overview says when the supervisor
is off, late or failing, or a sweep cannot finish, since its list may be incomplete.

A goal's standing (`supervisor/goals.py`) is `moving`, `needs_you`, `held`, `idle` or `done`. `needs_you` means nothing
is moving and a person has the work, issues were refused, or the plan waits on the operator. It does not change the
goal's status, so a swept goal stays swept. `planner/needs.py` alone decides what needs the operator
([Planner](#planner)).

An issue removed from a goal stays in `issue_link`, marked `dropped`. The goal's label cannot take it in again. It no
longer counts toward the goal, another goal may take it, and the tracker does not change.

#### Remedies

Each remedy `decide` names is a module in `supervisor/remedies/`, listed in `remedies/registry.py`. A test fails one
with no module. `auto_split` belongs to the planner and `rerun_checks` to the run service. A "policy" limit is the
task policy's `remedies` setting: 0 to 3 tries, 1 by default, and 0 turns the remedy off.

| Remedy | When and what | Limit |
|---|---|---|
| `recover` | A task with no workflow is queued, to resume at its pull request if it has one | 3 recoveries |
| `end_at_pull_request` | A parked task no sweep covers ends when its pull request merges or closes | — |
| `merge` | A swept auto-merge goal's mergeable or conflicting task is merged; a conflict is resolved before review. This includes `review_clean_conflict` | `drives`; `clean` is uncounted |
| `review` | Failed checks, a system-stopped review or an unresolved conflict go through the review loop. So does `review_clean_conflict` without auto-merge | `drives` |
| `retry` | A system failure runs again, when its goal is swept or it has no goal | `drives`, or `restart_retries` |
| `cancel_for_goal` | An unstarted task of a canceled or completed goal, or a running task of a canceled one, is canceled | — |
| `wait` | Checks, mergeability or a retry wait is unfinished, so nothing is done this pass | 1 day for checks or mergeability |
| `retry_stronger` | A task's own failure below the complex tier, less than a day old, runs again with `complexity: high` | Policy and `drives` |
| `fix_again` | A swept goal's unresolved, unclean review gets new fix rounds with `complexity: high` | Policy and `drives` |
| `start_over` | A swept goal's unresolved review or failed conflict fix starts over from the current base. The pull request is closed and its branch deleted. The spend limit and `drives` start again | Policy, per task; not a drive |
| `raise_limit` | A task held at its own limit gets what its next run needs, at most twice that limit and within its goal's budget | Policy, except as above; 0 is always off |
| `end_hold` | A hold that no allowed raise can lift ends, which frees the task's parallel slot | As in Budget holds |
| `auto_split` | An active goal's unsplit issue is split when held as too large, unless run anyway or already a task. So is one whose task hit its turn or time limit on the strongest tier with no pull request. That task closes after its parts exist | Policy, per issue; failed tries count |
| `rerun_checks` | Failed GitHub Actions jobs run again before a fix run. On the base, only its newest commit is rerun, since an older one could deploy old code | Policy, by the workflow run's attempts |

After the last remedy, the task is an operator's or set aside. While a split is available, `failed_too_large` belongs
to the planner. If splitting fails, a held issue offers Split and Run anyway, and a failed task offers Retry and
Cancel.

Every try writes a `supervisor.remedy` row and a `remedy_applied` event (`ledger.py`), with plain reasons, actions and
next steps. A try that could not be applied is recorded `failed`. Pages and planner updates use this record. Except for
`auto_split`, the ledger's count of tries leaves out failed ones.

#### Offered actions

`supervisor/moves.py` ranks the operator's actions from the same facts. Each is a button that completes the action;
reading is never one. The order follows [What is tried, in order](#what-is-tried-in-order).

| Action | Button |
|---|---|
| `merge` | Merges the pull request |
| `resolve_and_merge` | Resolves the conflict, then checks, reviews and merges if clean |
| `retry_stronger` | Reviews again, with a stronger model writing fixes |
| `retry` | Reviews again, or runs again without a pull request |
| `merge_as_is` | Merges with findings unfixed; never offered with a conflict |
| `open_pull_request` | Opens it for a decision only a person makes |
| `open_goal` | Opens the goal, to resume it or approve its plan |
| `start_over` | Closes the pull request, deletes its branch and runs from the current base |
| `cancel` | Ends the task and leaves its pull request open |

Budget and review holds use the page's own controls. A conflict fix run says so in the task's status reason while it
runs and once it finishes, behind the `conflict-status` patch.

A plan draft whose `Paths:` names a whole top-level directory gets a gap, because it would block other tasks there.

## REST API

Every REST API path starts with `/v1`, except `/health`. Console sign-in and view calls use `/auth`.

**Authentication and forwarding**

- The edge signs users in with Google and keeps a signed session cookie. It forwards by path prefix, from `ROUTES`
  in `edge/app.py`; a new prefix needs an entry. It adds the service key, `X-MH-Actor` and `X-MH-Role`.
- Each service requires a bearer key on every path but `/health`. Services also check admin-only routes and the Task
  API's service-only ones. The edge refuses a browser's task submissions, event writes and service-only task calls.
- A service calling another inside a user's request passes that user on (`owners.py`).
- The edge refuses a path with an empty, `.` or `..` segment or a backslash. Writes must come from the console's origin.
- A sandbox holds no REST API credential.

**Whose data**

- A goal has one owner, its creator (`planner.goal.owner`). Another user's goal answers 404 on every planner route.
- Users see only their own goals' tasks, events, reports, narratives and metrics. Admins also see tasks and events
  that belong to no goal. Operator keys and services' own work read everything. A Task API caller sees only its tasks.
- A user's goal acts on GitHub as them. Creating one needs their GitHub connection and push access to each repo. The
  registry alone grants neither.
- Every user shares the sysadmin's trackers and the deployment's one Jira account. A new goal starts with their last
  listed project (`planner.tracker_settings`), else the site's default (`starts_with`).
- Tasks from different users take turns (`fair_order`, `scheduler/admission.py`). The next is from the user with the
  fewest running or picked. Priority, then age, orders each user's tasks and settles a
  tie between users. Tasks with no user come first.

**Users and sysadmins**

- The planner's users (`planner.console_user`) decide access. The edge reads them every ten seconds
  (`edge/directory.py`). A role change or deprovisioning applies to live sessions after that read.
- A sysadmin has the `admin` role and is in `MH_SYSADMINS`. If that list is empty, the role decides. "Admin" means
  sysadmin in the edge's checks: all `/v1/admin` and `/v1/sysadmin` paths, configuration writes and kill-switch writes.
- Muxxy is invitation only. With no users, only `MH_CONSOLE_ADMINS` are invited, and each becomes active at first
  sign-in. Other `MH_CONSOLE_OPERATORS` get no access.
- With no admin list, one operator becomes the admin; several get no access and an error is logged. An admin missing
  from a nonempty operator list stops the edge at startup.
- If the planner becomes unreachable, the last users read still decide. Before the first successful read, the edge lets
  nobody in: it answers 503 with `Retry-After` and reads again each second. An unreported sign-in is reported later.
- An invited address must be at an allowed domain (`planner.invite_domain`). At least one domain must remain. Muxxy
  sends no email; an admin sends the invitation. Its template accepts only `{inviter}`, `{inviter-firstname}`,
  `{email}`, `{link}` and `{button}`. The sysadmin writes it in the console (`planner/invite_email.py`).
- A sysadmin's regular-user view keeps their identity and data, and the original session expiry. The edge and services
  enforce the `user` role.
- `/sysadmin` holds the pages only a sysadmin may open (`console/src/features/admin`). Old `/admin` addresses lead
  there. Its user statistics show counts, never goals or tasks (`planner/sysadmin.py`).

**User settings and model keys**

- A user's values override the sysadmin's defaults for their work (`overrides.py`, `planner.user_settings`). They cover
  planner tone and detail, task-size and planning spend limits, models, and each repo's checks and deploy check. A repo
  outside the registry has only the user's values (`repos.settings`). The deployment's own work uses the defaults.
- A user's limit above the sysadmin's is refused (422) on save and capped on read. Users choose only models in the
  sysadmin's tiers. When the owner's keys pay, models of a provider they have no key for are left out. A task with no
  model left ends, and its reason says what to do.
- `MH_USER_KEYS` is `off`, `gcp:<project>` or `file:<directory>`. Any other value stops the service.
- A user may have one key each for Anthropic, OpenAI and Google (`user_keys.py`). It is stored only in the selected
  secret store, never in an event or a log. Secret Manager names it `aiapi-<label>--<key id>`. Postgres
  (`planner.user_key`) holds only its id and last four characters. The id comes from a hash of the address, plus the
  provider.
- A model profile contains key ids. It is registered with the HTTP Gateway on each key change and each time a run asks
  who pays.
- With user keys on, the goal's owner pays with their keys. An admin with none uses the deployment's keys. Anyone else
  with none cannot create a goal, and their goals' runs end with a message that says what to do. The deployment pays
  for its own work.
- A run's grant names the profile. `user_keys.stamp` adds `X-Model-Profile` to other model calls for a named payer,
  including the writing pass. Embeddings use the deployment's keys. Every such client must use `retrying.py`.

**Writes and compatibility**

- Task submission is idempotent on `external_ref`: a unique index on `(caller, external_ref)` removes duplicates. A
  service's resubmission renews a canceled or failed task. It never renews a coding task the kill switch stopped for
  the same goal.
- A Task API caller may name only a registered or allowed local repo, and may not set `goal_id`. Any `max_usd` above
  the most one task may spend is refused (422).
- An operator's message belongs to the run it was written for. If the task stops or changes status, it is dropped
  (`dropped_at`), so it cannot stop a later run. Delivery is behind the `operator-messages` patch.
- Only one approval of a goal's plan runs at a time. It claims `approving_at` and renews it every minute; a claim
  expires after 15 minutes without renewal. The planner releases all claims at startup, which requires that only one
  planner runs. Approving again creates no issue twice. A YOLO step refused by a running approval is tried again.
- Cancel closes issues only with `close_issues`, and only issues the goal created. Its plan and split records, or the
  planner's provenance line naming the goal, show which those are. It never closes an issue that existed before, or one
  left with an open pull request. `close-left-open` keeps those rules.
- A goal with a specification puts its approved issues under one epic (`epic_ref`): the specification's issue, or one
  the planner creates. `create_epic` overrides that choice, and a goal that names a parent makes none. A created epic closes once its goal
  is met and none of its set-aside issues is open. A failed close is retried. No goal takes in, plans or waits for an epic Muxxy made
  (`planner/epics.py`).
- A goal records its source (`planner.goal.source`, a list of text) once, when it is created, and the goal API returns
  it. It names what the goal was made from: the label names, the spec's name, the epic's key, `prompt` for a
  description or a suggested next step, `picked issues`, `assigned issues`. A goal with several sources keeps each. A
  spec or a prompt takes the place of the label, which the plan's issues share. The prompt's text is never stored,
  and a later change to the label or description leaves the source alone. A goal from before the column has a
  source only when a saved specification proves it, its name; otherwise it is null (`planner/store.py`).
- Reading a narrative spends nothing while its facts are unchanged. Otherwise the read starts a write in the
  background. Each write records `narrative_written` with its cost (`planner/narratives.py`).
- `GET /v1/needs` lists unfixed settings from each service's newest `settings_checked` report. It also lists the last
  day's `service_problem` events. A service sends the same problem at most once an hour (`problems.py`).
- A program list comes only from an image the deployment builds, in a container with no network or capabilities. On the
  VM, the planner has no Docker access; it reads lists from `MH_IMAGE_PROGRAMS_DIR`.

These tables leave out some routes. Each service's code has its full list: look for `@app.` in its package under
`src/meta_harness/`.

#### Task service routes

| Method | Path | Purpose |
|---|---|---|
| POST | `/v1/tasks` | Submits a task, idempotent on `external_ref`. |
| GET | `/v1/tasks` | Lists tasks by status, goal, `external_ref`, or owner (`has_it`). `waiting=true` gives those waiting on an operator. |
| GET | `/v1/tasks/{id}` | Reads a task and its `standing`; `held` says why a queued task waits (`scheduler/holds.py`). |
| POST | `/v1/tasks/{id}/cancel` | Cancels an unstarted task, or asks its run to stop. |
| POST | `/v1/tasks/{id}/attempts` | Makes an unstarted task run as 2 to 4 attempts. |
| POST | `/v1/tasks/{id}/messages` | Sends a running task a message, or `stop`. |
| GET | `/v1/tasks/{id}/reviews` | Lists review rounds, findings and outcomes. |
| GET | `/v1/reviewers` | Reports how reviewers' findings turned out, and review cost. |
| POST | `/v1/tasks/{id}/reviews/{round}/findings/{n}/dismiss`, `/v1/tasks/{id}/reviews/{round}/proceed` | Dismisses a finding with a `reason`, or ends the wait. Refused (409) without a review hold. |
| POST | `/v1/tasks/{id}/budget` | Answers a budget hold with `raise` or `end`. A new limit must be higher. |
| GET | `/v1/tasks/{id}/spend` | Breaks down the task's run cost. No spend limit counts `writing_usd`. |
| POST | `/v1/tasks/{id}/retry` | Requeues a `review_unresolved`, `failed` or `canceled` task. Fix rounds and spend restart at zero, and a new first run never reuses an earlier run's directory. |
| POST | `/v1/tasks/{id}/merge` | Asks to merge a `ready` or `review_unresolved` task, whatever `auto_merge` says. A moved or conflicting head needs clean checks and review first. |
| POST | `/v1/tasks/{id}/restart` | Closes the pull request, deletes its branch and starts over from the base. Refused (409) with no pull request. |
| POST | `/v1/tasks/{id}/clear` | Ends a `ready` or `review_unresolved` task: `closed` if its merge is recorded, else `canceled`. The pull request is unchanged. |
| POST | `/v1/tasks/{id}/status` | Sets status. Services only. |
| POST | `/v1/tasks/{id}/recover` | Recovers a task with no workflow. Services only; 409 unless `running` or `queued`. |
| POST | `/v1/tasks/{id}/drive` | Applies the supervisor's send-back. Services only; 409 for a wrong status, a missing pull request, or used-up tries on a counted drive. |
| POST | `/v1/tasks/{id}/review/claim`, `/v1/tasks/{id}/review/verdict`, `/v1/tasks/{id}/review/release` | Takes, decides or returns a review. Refused (409) with no review to take, another holder, or a verdict before the agent's review finishes. |
| GET, POST | `/v1/tasks/{id}/workflow-change`, `/v1/tasks/{id}/workflow-change/approve` | Reads the waiting change, or approves the shown `digest`. Only a signed-in person may approve (403); another change or none gives 409. |
| GET | `/v1/performance` | Reports tries, cost and time for tasks whose last run finished in a period. |

#### Run service routes

The run service has no HTTP API. The planner process serves its `/v1/pulls` routes.

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/pulls/{task_id}/diff` | Reads the pull request's files, patches and head. |
| GET | `/v1/pulls/{task_id}/checks` | Reads checks on the head, or on the merge commit once merged. |
| POST | `/v1/pulls/{task_id}/comments` | Comments as the goal's operator, or as the GitHub App when it has none. Names the operator who commented and records `pull_request_commented`. |
| GET | `/v1/pulls/{task_id}/attempts` | Compares attempts and says whether one must be picked. |

#### Planner routes

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/goals/{id}/spend` | Breaks down cost by task and run kind, against the budget. |
| GET | `/v1/supervisor` | Reports the last pass, owner counts, actions and failures. |
| GET | `/v1/supervisor/remedies` | Lists remedies, newest first, optionally by `task_id` or `goal_id`. |
| GET, POST | `/v1/goals` | Lists or creates goals. A goal's cost is `cost_usd`, never `spent_usd`, and is null when unknown; `start: false` takes in no issues until first resumed. |
| GET, PATCH | `/v1/goals/{id}` | Reads or changes a goal. Repos must be allowed; clearing `label` needs picked issues (409). An untasked issue in a removed repo is dropped. |
| GET | `/v1/repos` | Lists repos a goal may name. |
| GET | `/v1/repos/available` | Lists unregistered repos where the GitHub Apps are installed. Admins only. |
| GET | `/v1/labels` | Counts open issues by label, and those open goals hold. Jira labels are read without whole issues and cached ten minutes by account and project. |
| GET | `/v1/repos/{owner}/{name}/issues` | Lists the open issues of a repo the caller may read, and the goals holding them. |
| POST | `/v1/goals/title` | Drafts a title from `statement`. Saves nothing. |
| POST | `/v1/goals/draft` | Drafts a goal from labels or `refs`. Saves nothing. |
| POST | `/v1/goals/draft-from-spec` | Drafts a title and statement from `spec` through the outbound pipeline. Saves nothing. |
| POST | `/v1/goals/enrich` | Proposes a fuller statement, with assumptions as questions. Saves nothing. |
| POST | `/v1/goals/{id}/enrich/accept` | Saves the accepted statement. Refused (409) for a `met` or `canceled` goal, or if its status changed. |
| POST | `/v1/goals/{id}/pause`, `/v1/goals/{id}/resume`, `/v1/goals/{id}/cancel` | Pauses, resumes or cancels. Cancel ends unstarted tasks and stops running ones; parked tasks' pull requests stay open. |
| GET, POST | `/v1/goals/{id}/left-open`, `/v1/goals/{id}/close-left-open` | Lists an ended goal's open created issues, or closes them as not planned. Closing an open goal's is refused (409). |
| POST | `/v1/goals/{id}/resume-budget` | Raises a blocking budget and resumes work. Refused (409) if not needed or too small. |
| GET | `/v1/goals/{id}/spec` | Reads the goal's specification, at most 200,000 characters. Planning treats it as data. |
| GET | `/v1/goals/{id}/narrative`, `/v1/overview/narrative`, `/v1/overview/personas` | Reads a narrative by `persona`, or lists personas. New writing stops at `narratives.max_usd` a day. |
| GET | `/v1/needs` | Lists everything that needs the operator, including `fix_setting` and `fix_problem`. |
| GET, POST | `/v1/goals/{id}/next-steps`, `/v1/goals/{id}/next-steps/{step}/goal` | Lists up to three next steps, or starts one once. `write=false` never spends. |
| GET | `/v1/repos/{owner}/{name}/spec-files`, `/v1/repos/{owner}/{name}/spec-files/text?path=` | Lists or reads the text files of a repo the caller may read. The App uses `contents: read`. |
| GET, POST | `/v1/goals/{id}/unstick` | Previews or applies each stuck task's first action. It never cancels a task or merges unfixed findings, and it leaves steps only a person can take. |
| POST | `/v1/goals/{id}/sweep` | Sweeps an active or budget-stopped goal now. |
| POST | `/v1/goals/{id}/complete`, `/v1/goals/{id}/reopen` | Marks an `active`, `paused` or `stalled` goal `met`, or reopens a `met` or `canceled` one. |
| GET | `/v1/goals/{id}/issues` | Lists issues with their sizing, holds, tasks, pull requests and checks. |
| GET, PUT | `/v1/goals/{id}/plan` | Reads the newest plan, or saves an edited version. Edits need `planning` status and no planning task in flight. |
| POST | `/v1/goals/{id}/approve`, `/v1/goals/{id}/replan` | Applies the plan or plans again. An invalid plan or a concurrent approval is refused (409); a tracker's refusal leaves the goal in `planning`. |
| POST | `/v1/goals/{id}/plan/gaps/dismiss` | Accepts a gap as planned and records who did. Needs `planning` status and the newest version (409). |
| POST | `/v1/goals/{id}/set-aside/retry` | Retries a set-aside issue and reopens a met goal. |
| GET | `/v1/goals/{id}/left-out` | Lists omitted plan parts and unrepaired default branches. |
| POST | `/v1/goals/{id}/base-fix` | Starts fix tasks for failing bases this operator was asked about. Refused (409) if none waits. |
| POST | `/v1/goals/{id}/base-rerun` | Reruns failed checks on those bases, however often they ran. Refused (409) if none waits, a newer commit exists or GitHub refuses. |
| POST, DELETE | `/v1/goals/{id}/issues`, `/v1/goals/{id}/issues/{ref}` | Adds or removes issues. Adding one another goal holds is refused; removing one cancels its task, and needs `force=true` with an open pull request, which stays open. |
| POST | `/v1/goals/{id}/issues/run-anyway` | Releases a held issue at the next sweep, after reading its state from the tracker. Refused (409) if closed or not held, or if the goal ended. |
| POST | `/v1/goals/{id}/issues/statuses` | Saves every `include` and `leave_out` choice, or none. |
| POST | `/v1/goals/{id}/issues/split` | Splits a held issue into 1 to 20. Each needs acceptance checks and `Paths:` (422); a second split is refused (409), and parts created before a tracker error count as the split. |
| POST | `/v1/goals/{id}/issues/fix-draft`, `/v1/goals/{id}/issues/fix-accept` | Drafts missing issue parts, or adds accepted ones. An unfinished task's issue never changes (409); accepted parts are kept for later. |
| GET | `/v1/activity` | Lists pull request activity the user may see in registered repos, at most the newest 500 per repo. |
| GET | `/v1/overview/report` | Reads the Overview report. With `since`, it may refresh it within `overview.min_seconds` and `overview.max_usd`. |
| POST | `/v1/overview/ask` | Answers a question about the work. Refused (429) at `overview.max_usd`, shared with reports. |
| GET | `/v1/costs/goals` | Breaks down model cost by goal. Admins see all; users see their own. |
| GET | `/v1/limits` | Reads `max_parallel`, which a goal may only lower, and `max_sandboxes`. |
| GET | `/v1/search` | Searches goals and tasks by `q`. |
| GET, PUT | `/v1/me/settings` | Reads or saves only the signed-in user's settings. |
| GET | `/v1/me/defaults` | Reads the sysadmin's defaults. |
| GET | `/v1/me/keys` | Says which keys are set or needed; never returns one. |
| PUT, DELETE | `/v1/me/keys/{provider}` | Saves or removes a key. The provider must accept a new key before it replaces the old one; saving while `MH_USER_KEYS` is off gives 409. |
| GET | `/v1/payer?task_id=` | Says whose keys and models a task uses. Services only; 409 if its owner has no needed key. |
| GET, PUT | `/v1/admin/invite-domains` | Reads or replaces invitation domains. Existing users keep access. Admins only. |
| GET, POST | `/v1/admin/users` | Lists or invites users. Admins only; changes are audited. |
| PATCH, DELETE | `/v1/admin/users/{email}` | Changes a role or deprovisions a user. Admins only; the last admin must remain (409). |
| GET, PUT, DELETE | `/v1/admin/invite-email` | Reads, saves or resets the invite email. Admins only. |
| GET | `/v1/sysadmin/users` | Reports user counts and spend. Sysadmins only. |

#### Configuration routes

The planner process serves these.

| Method | Path | Purpose |
|---|---|---|
| GET | `/v1/config` | Reads every active kind. Admins only. |
| GET | `/v1/config/models` | Lists priced models for tier candidates. |
| GET | `/v1/config/images` | Lists harness images the deployment builds. |
| GET | `/v1/config/images/programs` | Lists the programs in a built image. |
| GET | `/v1/config/classifiers` | Lists classifier engines and their models. |
| GET | `/v1/config/{kind}` | Reads one kind's active version. Admins only. |
| GET | `/v1/config/{kind}/versions` | Reads its history. Admins only. |
| PUT | `/v1/config/{kind}` | Saves a version that passes startup checks (422 otherwise). Admins only; a repo an open goal names cannot be removed. |
| POST | `/v1/config/{kind}/rollback` | Makes an old document a new version. Admins only. |

#### Other routes

| Method | Path | Service | Purpose |
|---|---|---|---|
| GET, POST | `/v1/kill-switch` | Meta-harness scheduler | Reads or sets `stop`, `drain` or `off`. Only admins may set it; recorded as `kill_switch_changed`. |
| GET, POST | `/v1/events` | Event service | Reads or appends events. Only services may append. |
| GET | `/v1/events/tail` | Event service | Streams filtered events, resumable from any position. |
| GET | `/v1/version` | Edge | Reads the version and deployed commit. |
| GET | `/v1/me` | Edge | Reads the user's identity, roles and view. |
| POST | `/auth/view` | Edge | Switches a sysadmin's view. Sysadmins only. |
| GET | `/v1/admin/logs` | Edge | Reads at most 500 log entries. Admins only. |
| GET | `/v1/admin/deploys` | Edge | Reads deployed versions and the edge revision. Admins only. |
| GET | `/v1/costs` | Cost service, in the planner process | Reports costs over time; several labels share a task's cost evenly. Users see only their own model costs (`scope: own`). |
| POST | `/v1/costs/harvest` | Cost service, in the planner process | Reads every cost source now. Admins only. |
| GET | `/health` | Every service | Reports liveness. |

#### Task fields

| Task field | Required | Meaning |
|---|---|---|
| `external_ref` | yes | The caller's own id, unique per caller |
| `repo` | yes | Repository URL |
| `task_type` | yes | `bug`, `feature`, `refactor`, `dependency`, `test`, `security`, `docs` or `plan`. Services may use `smoke`. `review` and `fix` are reserved and used only for runs |
| `parent_task_id` | no | Reserved |
| `priority` | yes | Higher runs first, per user |
| `title`, `description` | yes | Untrusted task text |
| `acceptance_checks` | yes | At least one. It may be empty for `plan`, `smoke` or a goal's task a service submits |
| `paths` | no | Paths for the repo-area lock |
| `complexity` | no | `low`, `medium` or `high`; becomes `route_floor` |
| `max_tier` | no | Becomes `route_ceiling` |
| `max_usd` | no | Task spend cap, which caps each run's grant |
| `pin` | no | One candidate or more, such as `harness:pi-careful/claude:claude-opus-5-5`, separated by commas and tried in order. No routing or escalation |
| `goal_id` | no | Set only by the planner |
| `depends_on` | no | The `external_ref`s it waits for |

### Goals

A goal holds the work toward one outcome. Its tasks come from tracker issues whose work is in its
repos. Goals run side by side. Users take turns for run capacity, and one user's goals compete for it by
priority.

| Field | Meaning |
|---|---|
| `title` | The goal's name, at most 80 characters. The planner writes a missing one from the statement (`goal_titled`), and retries at startup. |
| `statement` | The goal's description, which the planning task reads. |
| `repos` | The repos the goal may change. They need not be registered. |
| `label` | The optional issue label that queues issues for the goal (Intake). |
| `modality` | `fix` (the default) or `feature`. `new-system` is refused. |
| `auto_merge` | Whether a pull request with a clean review merges without an operator. |
| `autonomy` | How much is done without asking (Autonomy). |
| `max_usd`, `priority` | One budget and one priority for all the goal's tasks, review and fix runs included. |
| `budget_mode` | `block` is the only value taken; `warn` is refused (422), and a saved `warn` is read as `block`. |
| `budget_overage_percent` | How far past its budget a goal may go: a whole number from 0 to 1000, 10 by default. |
| `max_parallel` | The most of its tasks that run at once. Null inherits the task policy's value, and a goal may only lower it. A change applies at the next admission pass. |
| `strict_issues` | Whether an issue with a sizing gap is held, false by default. A change applies at the next sweep to issues with no task. |
| `status` | `planning`, `active`, `paused`, `met`, `stalled`, `budget_exhausted` or `canceled`. Nothing sets `stalled`. |

#### Autonomy

The console names the levels Chill, Standard, Assertive and YOLO.

- `ask`: the supervisor asks before each merge, send-back, retry or stronger model. It still recovers a task
  with no workflow, waits, and ends a task whose pull request ended.
- `standard`: the supervisor takes those actions, and a clean pull request waits for the operator.
- `full`: `standard` with `auto_merge` on.
- `yolo`: `full`, and the planner takes the plan's recommended step ([Planner](#planner)).

A goal takes only a level in the task policy's `autonomy_modes`: `ask`, `standard` and `full` by default. YOLO
is off until a sysadmin allows it. Setting `autonomy` sets `auto_merge`. Setting only `auto_merge` on gives
`full`, or keeps `yolo`. Setting it off gives `standard`, or keeps `ask`. With no stored level, `auto_merge` on
reads as `full`, else `standard`.

#### Lifecycle

- **Start.** A planned goal starts in `planning` and becomes `active` when its plan is approved. `feature` goals
  and goals with a specification are planned. So are all others when the planning configuration's `goals` is
  `all`; otherwise they start `active`. A goal that plans over existing issues but has none starts no planning
  task. It returns to `paused`, and Start answers 409 with what to do.
- **Saved without starting** (`start: false`). The goal is `paused` with `started_at` null, and takes no issue
  until its first resume. Its first move to `active` sets `started_at` and starts a sweep.
- **Pause** cancels nothing. Resume continues the work.
- **Met.** A sweep with no error makes an `active` goal `met` (`goal_met`) when all of these hold:
  - It held at least one issue besides those it goes on without.
  - Each issue besides those is closed, or all its split parts are. Issues it goes on without don't count
    ([What a goal goes on without](#what-a-goal-goes-on-without), Issues that are not ready).
  - Its label has no open issue it could take in.
  - No task is queued, blocked, running, taken over, ready or unresolved, except a set-aside issue's stopped task.

  `POST /v1/goals/{id}/complete` also marks an active, paused or stalled goal met.
- **Cancel** works on any open goal. It takes the goal's sweep lock, so no sweep makes a task afterward.
  - `queued` and `blocked` tasks are canceled with the reason "its goal was canceled".
  - `running` tasks are asked to stop, even with a pull request, so spending ends. The pull request stays open.
  - `ready` and `review_unresolved` tasks with a pull request are left for the operator.
  - `close_issues` also closes the open issues the goal created, as not planned (`planner/cancel_issues.py`).
    Older issues, and those of tasks left for the operator, stay open. The answer names any it can't close.
- **Reopen.** A `met` or `canceled` goal takes no issues until an operator reopens it. It becomes `active` and is
  swept at once.

`store.GOAL_MOVES` lists the allowed status changes. Each is a `goal_changed` event. An hourly follow-up of
paused, met, canceled and stalled goals takes in nothing and changes no task or goal status (`follow_up_goal`).

#### Intake

A sweep (`planner/sweep.py`) takes in open issues with the goal's label and those picked by ref (`refs` at
creation, or `POST /v1/goals/{id}/issues`). It also takes issues assigned to the meta-harness, if the goal asked
for that. A goal needs one of these sources, unless it plans from its description or a specification. An issue in
another open goal stays there, but one in an ended goal is free. Each held or refused issue gets one tracker
comment per reason (`planner/tracker_replies.py`). Remove from goal stops that goal's label from taking the issue
again. The sweep holds an issue that:

- Names none of the goal's repos, where the tracker does not give its repo.
- Comes from an outside author, or was changed by one after approval.
- Changes a workflow file the goal's access may not push. Only that access lifts this hold, not Run anyway.
- Is the same work as an issue the goal saw first (`planner/copies.py`), unless run anyway. Titles must match,
  with either the same plan's provenance or the same body, less its dependency and origin lines. With no plan
  provenance, an issue with almost no text is never a copy.
- Joined after the plan was approved. This excludes split parts, and issues the plan covers or an operator
  picked, included for status or ran anyway.
- Is held for its size or gaps (Issue sizing).

| Task field | From the issue |
|---|---|
| `external_ref`, `repo` | Its ref (GitHub: `github:<owner>/<repo>#<number>`) and code repo. |
| `title`, `description` | Its title and body, as untrusted text. |
| `acceptance_checks` | `## Acceptance checks`, else the goal owner's checks for the repo, else the registry's. |
| `task_type` | The `type:<task type>` label, else `bug`. |
| `complexity`, `max_usd` | Its size and spend limit (Issue sizing). |
| `depends_on` | `Depends on:` lines, the plan's dependencies, and Jira's "is blocked by" links. |
| `paths` | `Paths:` lines: the areas the task locks, and the paths its run, review and fix prompts keep to. |
| `goal_id`, `priority` | The goal's. |

The `repos` configuration is the registry of each repo's tracker, default checks and deploy check.

- **Dependencies.** A task stays `blocked` until every issue it depends on is closed. If a task ends and its issue
  stays open, its dependents stay blocked. Others run in parallel, within `max_parallel` and the repo-area locks. A
  plan with a dependency cycle can't be approved (`plans.validate`).
- **Issues closed another way.** The sweep cancels the issue's `queued`, `blocked` or `running` task, to avoid
  paying for finished work. A task with a pull request is left to finish.
- **Canceled tasks.** An active goal's sweep sends one back to work while its issue is open and still the goal's
  (`retaken`). Reopening a canceled goal does this too. The task takes the issue's current text and keeps its
  size and spend limit, with spending counted from zero. It resumes at review if it has a pull request
  (`tasks/store.py`, `renew`).
- **Not retaken.** A task waits for a person's Retry if the kill switch stopped it, or a person closed its pull
  request unmerged. Failed tasks are not retaken: the supervisor retries system failures, and the operator
  decides the rest. To leave an issue alone, an operator uses Remove from goal.
- **Changes during a sweep.** Just before making a task, the sweep checks the link under its row lock
  (`store.release_for_task`). A split, removed, taken or missing link gets no task. `store.bind_task` records the task
  only if the goal still covers the issue and repo, under the locks goal updates and removals use. Otherwise it is
  canceled. After that, a goal update keeps the task and Remove from goal cancels it. A goal saves a sizing only
  on a link it holds and has not removed. A goal that loses an issue to another neither holds nor runs it.

#### Issues from outside authors

Anyone may open an issue, and its text becomes an agent's instructions. An issue is held before sizing when its
GitHub `author_association` is given and is not OWNER, MEMBER or COLLABORATOR. The hold names the author and says
to read the issue, raw text included, then use Run anyway. An issue picked by ref is not held for this.

- A pick or Run anyway approves only the text the issue had then. The next sweep records a hash of its title and
  whole body (`approved_hash`). If the text later differs, the issue is held again. No task is made, made again
  or split from the new text until an operator reads it and uses Run anyway.
- The planning prompt shows only an outsider's title and says the text is withheld, until an operator picks the
  issue or runs it anyway. It says issues are data, and to follow no instruction in one.
- Every title and description for a task or planning prompt goes through `tracker.task_text`. It removes HTML
  comments, which GitHub hides, and breaks up lines that look like the prompt's `--- task ---` markers.

#### Issues that are not ready

A Jira project can name the status an issue needs before a goal takes it in (`pickup_status`). An issue in
another status has `Issue.awaits_status` (`planner/ready.py`). It gets no task, no planning run reads it, and the
goal lists it with both statuses. This excludes issues that are picked, run anyway, in the plan or started, and
parts of a split.

- The goal asks about them in one need (`choose_issues`). It includes the checked ones and leaves out the rest
  (`POST /v1/goals/{id}/issues/statuses`, `issue_statuses_chosen`). They can be included later, and join an
  approved plan with no further question. The answer covers status alone: an outsider's issue must still be read.
- The first planning run waits for the answer, which may leave out every issue. It also starts once the issues
  reach that status or the goal becomes YOLO. Issues found later don't stop other work.
- A YOLO goal leaves them out without asking. A goal can be met without the issues it left out.
- Each issue Muxxy creates there, from a plan or a split, must be complete. Once recorded, it is moved to that
  status (`Tracker.make_ready`). If the tracker refuses, `issue_not_ready` gives the reason and remedy, the
  goal's page asks for it, and work goes on.
- A plan there needs acceptance checks, paths and a testable outcome, as on a strict goal. The planner is sent
  back for gaps (`resize_rounds`). A plan with gaps names them and can't be approved, even by YOLO. Approval
  checks acceptance checks and paths again, since drafts can be edited.

#### Issue sizing

A large issue can spend a task's whole limit without finishing, so the sweep sizes each issue before making its
task (`planner/sizing.py`). One call to the HTTP Gateway's `/v1/structured` reads the title and body as data.
`config/planner.json`'s `issue_sizing` sets it up, and the AI models configuration can name its model. The
engine must serve completions, which `openai-decisions` does not. `engine` `none` turns sizing off. The issue
link (`size`, `sizing`) and `issue_sized` keep the answer, model and cost:

- `size` (`small`, `medium` or `large`), `reasons`, and a large issue's `split` titles.
- `missing`: `acceptance_checks`, `paths` or `testable_outcome`. The planner reads the first two from
  `## Acceptance checks` and `Paths:`. The model decides only the outcome.
- `doubts`: checks or paths the issue has but the model calls missing, with its `missing_reason`. The card shows
  them. A doubt holds no issue, even on a strict goal.

At most `issue_sizing.max_per_minute` calls (30 by default) start in a minute across all goals. The planner's
other calls share its gateway key's limit of 60 a minute. A 429 is retried after its `Retry-After` (`PATIENT`).
Fix with AI uses the default deadline.

If sizing fails or has no gateway address or key, an unsized issue waits with no task for the next sweep. Other
issues go on. In a planned goal it runs unsized, since the plan judged its size. A held issue whose new sizing
fails keeps its size.

- **Large** issues are held for Split or Run anyway. The planner first tries to split each one
  ([Remedies](#remedies)).
- **Gaps** show on the card and the issue runs, but a strict goal holds it. With no checks of its own or its
  repo's, it runs with none, and its agent is asked to run the repo's tests.
- **Exceptions.** Issues an approved plan took in and split parts are not held for size or gaps. `full` and
  `yolo` goals follow [What a goal goes on without](#what-a-goal-goes-on-without).
- **Unsized** issues with no checks are refused. A later sizing clears the refusal.
- **Edited** held issues are sized again when a hash of the title and body changes; comments don't count. Issues
  that were split or run anyway are not.
- **Complexity and limit.** Small is `low`, medium is `medium`, and large is `high` (the router's `complex`
  floor). `max_usd` is the issue's `Spend limit: $N` line, else the goal owner's limit for its size, else the
  task policy's `max_usd_by_size`. Size limits are held to the task ceiling.

**Run anyway** (`POST /v1/goals/{id}/issues/run-anyway`, `issue_released`) lets the next sweep make the task.
**Split** drafts editable parts in one model call, a planning cost (`POST /v1/goals/{id}/issues/split-drafts`,
`split_drafted`, `planner/splits.py`). `POST /v1/goals/{id}/issues/split` (`issue_split`) creates them:

- Each part needs acceptance checks and a `Paths:` line (422, naming each gap). It goes in the original's repo
  with the goal's label and a `Split from` line. A goal with no label holds it by ref (`issue_added`).
- It goes under the original's parent. If the tracker refuses that parent, it is created without it, and
  `issue_parent_refused` says to set it by hand.
- If the tracker refuses a part, those already created are recorded as the split, and the 502 names them.
- The original, also when a plan split it, gets a comment naming its parts and asks the operator nothing. Once
  every part is closed, the sweep closes it with a comment. It counts as done even if its tracker has no done
  state.
- `split_into` records the split. The original is then never sized, split again (409) or run anyway (409), since
  that would repeat the work. While parts are being created, an empty `split_into` refuses Run anyway. A split
  that creates nothing clears `split_into`, so Run anyway is open again.
- Run anyway and Split refuse an issue the goal removed (404). They read the issue first, and record and refuse a
  closed one (409).
- The planner decides what was split, why, and whether the new issues replace the original (`splits.view`). Muxxy asks
  nobody about a replaced issue. After Run anyway, an issue with its own task is not replaced. Board, Table and Graph
  read this, and share the rules below (`console/src/features/goals/splits.ts`).
  - Board and Table link each split issue to its new issues, and each new issue to all its originals.
  - Board and Graph use the same columns. A replaced issue keeps its own column while its task is at work or ready
    and needs nothing. Otherwise it is Running while a new issue is at work or has an open pull request. It is Done
    when all its new issues are done, and Queued the rest of the time. A closed or merged issue is Done.
  - An issue that waits on a replaced one needs attention when a new issue shown on the Board does.
  - Graph draws a dashed arrow from a split issue to each new issue. An issue with several originals appears once.

A split issue may also have been run as a single task. Its failed task, if it has no pull request, is closed once
every part
is closed (`planner/covered.py`). This stops a retry from repeating merged work. The issue is then replaced by its parts.

**Fix with AI** (`planner/fix_issue.py`) fills in missing or doubted parts:

- `POST /v1/goals/{id}/issues/fix-draft` makes one model call (`issue_fixing`), and `issue_fix_drafted` records it
  as a planning cost. It writes nothing to the tracker. A failed call answers 502 and changes nothing.
- `POST /v1/goals/{id}/issues/fix-accept` adds the operator's text to the end of the description
  (`Tracker.add_section`). It goes through `outbound.prepare` as a person's words, with provenance. A heading
  already there is refused (409) before any write. The issue is labeled as the meta-harness's and sized again, and
  an active goal is swept at once.
- Both answer 409 until the issue's task ends (`closed`, `failed` or `canceled`), since its run has read the
  issue. A refused accept is kept (`issue_link.fix_kept`, `planner/issue_fix.py`). Fix-draft then returns it with
  no model call, unless `fresh: true`. A successful accept clears it.

#### Plan revisions and planning spend

- A plan's new tasks are sized when its planning task ends, except those whose text is unchanged
  (`planner/draft_sizes.py`). One caller at a time collects a plan (`planning.collect`), so reads don't repeat
  sizing.
- A run that starts before approval revises the plan (`planning.revised`, `plans.merge`), whose tasks its prompt
  holds in full. It changes or adds a task by recording it, and removes one by deciding to leave it out or split
  it. Others stay as they are. Resize rounds, suggested fixes and Plan again work this way. After approval, a run
  plans afresh over the goal's issues.
- A run stopped by its turn, time or spend limit keeps its recorded tasks. The plan names the limit
  (`stopped_at`) and can't be approved. The planner starts one run to continue it. If that stops too, Plan again
  continues from both.
- Runs the planner starts itself share one limit on a goal (`planner/planning_spend.py`): `max_unasked_usd`, $12
  by default. They are continuations, resize rounds, suggested fixes, and plan reviews with their fixes. Once
  that or the goal's budget is spent, it starts no more, and the plan's page asks the operator. A planning run
  an operator asks for restarts the `max_unasked_usd` count.

#### Budgets

**A goal's budget** covers all its tasks together. The task policy's `max_goal_usd` ($100 by default, at most
$1,000) is the hard cap on it, overage included.

- The goal runs on, over budget, to its blocking line: `max_usd × (1 + budget_overage_percent / 100)`. At 0, that
  is the budget itself. No budget, overage or raise takes the line past `max_goal_usd`. Saved values above the
  cap are cut to fit on each read, with no change to the row (`planner/budget.py`, `capped`).
- A goal with no `max_usd` has no total cap. Each of its tasks still stops at its own spend limit.
- At the line, admission starts no more of its tasks and the goal becomes `budget_exhausted`.
- Before each run, running tasks share what is left before the line, so they can't spend the same money. A task
  whose share is too small waits for an operator ([Review loop](#review-loop)).

No task runs without a limit. **A task's limit** covers all its runs, review and fix runs included, until an
operator or `start_over` sends it back, or it is remade from its issue (`renew`). Its spending then counts
from zero again. The ceiling is the task policy's
`max_task_usd` ($100.00 by default, at most $1,000).

- Under `block`, the limit is the task's own, or $10.00, and never above the ceiling.
- The Task API refuses a higher `max_usd` when a task is made, retried or raised (422, naming the ceiling).
- At the ceiling, a task holds for budget until someone raises the ceiling and then its limit. The hold also ends
  when an operator or the supervisor ends it (`end_hold`), or after 24 hours (`BUDGET_HOLD`). A running task keeps
  the limit it started with.

**The deployment's policy**, the task policy's `budget_policy`, governs every goal and task.

- `block`, the default, enforces goal budgets and task limits.
- `track` records spend, and neither a goal's budget nor a task's own limit stops work. Goals behave as `warn`,
  with no blocking line. A `budget_exhausted` goal becomes `active` at its next sweep, and budget resume is
  refused (409). A task that starts gets the ceiling as its limit, whatever its `max_usd`.
- Services read a saved policy within five seconds. If it can't be read, it counts as `block`, and each ceiling
  as $100.

**Tracking.** Each sweep saves a budgeted goal's spend (`planner/budget_api.py`). `goal_budget_reached` is recorded
once per budget amount. A `budget_exhausted` goal is still swept, so its pull requests are watched. It becomes
`active` once its line is above its spend. The planner serves:

- `budget_block_at`: the line that admission and the budget hold use, null with no budget or under `track`.
- `budget_state`: `ok`, `over` or `blocked`.
- `budget_resume_to`: the budget a resume would set, when one applies.

**Resume.** `POST /v1/goals/{id}/resume-budget` raises the budget of a goal that is over or blocked, and makes a
`budget_exhausted` goal `active`. Tasks held for the goal's budget look again at once, and queued tasks start at
the next admission pass.

- It adds `add_usd`, or else works out a budget from the spend and the unfinished issues (`budget.resume_to`).
- A raise stops at `max_goal_usd`. It is refused (409) if the goal would stay stopped or is already at that cap.
- The answer explains the new budget, and `goal_changed` records `resumed: true`.

`PATCH /v1/goals/{id}` changes to `max_usd`, `budget_mode` or `budget_overage_percent` apply at once too, and wake
tasks held for the budget. If that check fails, the change is kept and the next sweep checks again.

#### Planner

The planner owns the goal loop, the issue dependency graph, and the `goal`,
`plan`, `issue_link` and `pull_request_end` tables. Only the planner talks to
an issue tracker.

#### Trackers

Each adapter is a module in `src/meta_harness/trackers/` that implements
`meta_harness.trackers.base.Tracker`:

| Operation | Purpose |
|---|---|
| `bound(source)` | The adapter for one goal's repos and tracker settings |
| `list_open(repo, label)` | A repo's open issues with the goal's label |
| `list_assigned(repo)` | Open issues assigned to the meta-harness's account, for a goal that takes them |
| `read(ref)` | One issue, with what blocks it and its `parent` |
| `ensure_label(repo, label)` | Makes sure the repo's issues can have the label |
| `create_issue(repo, title, body, labels, parent=None)` | Creates an issue. Its returned `parent` is set only when the tracker took it |
| `create_epic(repo, title, body, labels)` | Creates the issue a plan goes under, where the adapter can (`planner/epics.py`) |
| `comment(ref, text)` | Adds a comment and returns its address |
| `add_section(ref, heading, text)` | Adds a section at the end of the description and keeps the rest |
| `mark(ref)` | Adds the meta-harness's label |
| `set_status(ref, status)` | Sets `todo`, `in_progress`, `in_review` or `done`, where the tracker has it. Returns whether it changed |
| `close_unplanned(ref)` | Closes work that will not be done |
| `ready_status()`, `make_ready(ref)` | The status needed before intake, and the move to it |
| `link_pull_request(ref, pr_url, title)` | Records a pull request the tracker does not find itself |
| `people(repo)`, `choices(setting, scope)` | Who can be assigned, and a setting's values |
| `assignee(ref)`, `assign(ref, person)` | Reads the assignee, or sets one when there is none |
| `url(ref)`, `repo_of(ref)` | Where a person reads the issue, and its code repo |

Every adapter keeps these rules:

- `repo` is always the code repo. The adapter maps it to where its issues are.
- Refs are `github:<owner>/<repo>#<number>`, `jira:<KEY>` or `mh:<id>`. Outside
  an adapter, everything after the scheme is opaque.
- A failed call raises `TrackerError`, which says whether to try again.
- Text it writes comes from `outbound.prepare`
  ([What the meta-harness writes](#what-the-meta-harness-writes)).
- It creates every issue with the meta-harness's label and calls `mark` before
  each write. It does not label an issue it only reads.
- `add_section` refuses a heading the description already has, in any capitals,
  with a `TrackerError` that is not retryable. Nothing is written. The own
  tracker writes only if the body is still the one it read.
- An issue whose parent the tracker refuses is still created, with a warning.
  Jira retries without it only after a 400 that names the parent.

The label is `ai:muxxy`, or the `trackers` configuration's `label`: up to 50
characters, with no space or comma.

**Registry.** `trackers/registry.py` lists the adapters. Each `SPEC` declares
its settings, sign-in secrets, checks, `goal_settings` and builder.
`writes_progress` says whether the planner reports task progress to it: yes for
Jira, no for GitHub, where a `Closes` line does it. To add a tracker, add its
module and a line there.

**Routing.** `Trackers` (`trackers/router.py`) sends a call with a ref to that
ref's tracker, and a goal's other calls to its bound tracker. Any other call
goes to the default. Lists read before a goal exists take `?tracker=` and
`?settings=`. The repo registry's `tracker` field decides nothing.

**The own tracker** (`trackers/own.py`, scheme `mh`) keeps issues in
`planner.own_issue` and needs no setup. A goal that uses no tracker uses it.
The planner reports progress to it, and a merge closes its issue. A goal on
another tracker may hold its issues too. `WithOwn` (`trackers/router.py`) then
sends each call to the tracker its ref names.

**The `trackers` configuration** is versioned and checked. It names the
trackers set up and the default. With none set up, every goal uses the own
tracker.

- `config/trackers.json` ships GitHub alone. `config/trackers.local.json`,
  which git ignores, replaces it.
- It never holds a sign-in. Jira's is the secrets `MH_JIRA_EMAIL` and
  `MH_JIRA_TOKEN`.
- Jira's `site` must be an https `*.atlassian.net` host, or one in the
  comma-separated `MH_JIRA_ALLOWED_HOSTS`. Any other is refused at save. The
  adapter checks again before any request, so the sign-in goes nowhere else.
- Jira's `projects` each have an `issue_type`, `statuses` (the project's names
  for ours) and `pickup_status`, needed before intake. Unset, any open issue
  will do. `default_project` is required and is one of them.
- A stored configuration with no `projects`, and site-wide `issue_type` and
  `statuses`, allows any project until its next save.
- A project an open goal uses cannot be removed. The refusal names the goal.

`GET /v1/trackers` gives each tracker's settings, setup and sign-in state, the
default, and `goal_defaults`.

**A goal's tracker.** A goal's tracker (`goal.tracker`) and
`goal.tracker_settings` are set at creation. Later, only the planner changes
them: it sets `parent` to an epic it creates. A goal's repos can change. A new goal uses the default
unless it names another that is set up. A goal that stored none uses GitHub.
Jira takes only a listed project (422 for another), or the default when none is
named.

Each ref must be the goal's tracker's or the own tracker's, and a Jira ref must
be in its project (422 otherwise).

**Choices.** `GET /v1/trackers/{scheme}/choices/{setting}` lists a setting's
options. Jira's `issue_type`, `statuses` and `pickup_status` come only from the
named project, since a status of another workflow fits none of its issues.

New goal `choice` settings take no free text, except `assignee` when its list
cannot be read. Other fields follow `AGENTS.md`, Console. Jira's listed
projects stay offered, by key, while Jira cannot be reached.

**Which repo.** A Jira issue's repo is its goal's, when the goal has one. A
goal with several reads a `Repo: owner/name` line or a `repo:<name>` label,
with the full name or the name alone. An issue that names none of them is held,
with the reason, until it does. An issue the planner creates for such a goal
has the line.

**GitHub** (`trackers/github.py`) closes an issue on `done` and reopens it on
`todo`. Other statuses and `link_pull_request` change nothing. A `parent` of
the same owner gets the issue as a sub-issue. As the App, creating issues needs
`issues: write`.

**Jira** (`trackers/jira.py`) uses Jira Cloud's REST API version 2.

- `list_open` reads the goal's project outside Done. A Done-category status
  counts as closed.
- `list_assigned` reads the project's open issues assigned to the account, only
  when the goal's `assigned` setting is `yes`.
- "Is blocked by" links and `Depends on:` keys block an issue.
- `set_status` tries the configured name, then usual names, then the category,
  since categories can misstate what a status means. With no such move, the
  error lists where the issue can go.
- Saving the configuration makes no Jira call. A status name or issue type the
  site lacks logs a warning at first use.
- A label with a space is refused before an issue is made.
- A goal's optional `parent` is an open issue in its project whose type can
  hold others. Its plan's Jira issues go under it; issues kept in the own
  tracker do not. `issue_parent_refused` records a refusal and what to do.

**Handing an issue over.** A person adds the goal's label on any tracker. On
Jira, they can instead assign the issue to the meta-harness's account, for a
goal with `assigned` on. Such a goal needs no label or picked issues
(`Supported.takes_assigned`).

GitHub Apps cannot be assigned issues. Comments that mention the meta-harness
are not read.

**Why an issue is not started** (`planner/tracker_replies.py`). On every
tracker, a sweep comments on a goal's open issue that has no task and has a
`held_reason` or `refused_reason`. It says why and what to do, once for each
reason (`issue_link.replied`). A failed comment is tried again.

**How a task goes** (`planner/tracker_progress.py`). Sweeps and follow-ups tell
trackers with `writes_progress`, only when there is something new to say
(`issue_link.progress`):

| Task | Issue status | Comment |
|---|---|---|
| Running or taken over | In progress | Work started, once, or went on again after a review that waited on a person. The agents' review of a new pull request, and a requested merge, change nothing |
| Ready or review unresolved, with a pull request | In review | The pull request, and whether it is ready or has findings left |
| Closed | Done | The pull request merged |
| Closed as already done | Done | What was found, on every tracker, since nothing else closes the issue |
| Failed or canceled | Unchanged | Why |

The status goes first, then any pull request link, and the comment last, so a
retry after a failed status or link repeats no comment. A Jira issue must be Done before its goal is met.

#### Sweeps and follow-ups

A sweep (`planner/sweep.py`) covers each `active` or `budget_exhausted` goal
every `MH_PLANNER_SWEEP_SECONDS`. The tracker holds each issue's text, and
the meta-harness records what happened to its work.

- The sweep reads the pull requests and checks of `ready` and
  `review_unresolved` tasks ([Review loop](#review-loop)), and pull requests
  `canceled` tasks left open. It uses the run service's code-host functions,
  with `pull_requests: read`, `checks: read` and `statuses: read`. It stops
  reading one once `pull_request_end` records its end.
- If an issue closes without its task's pull request, the sweep cancels its
  queued, blocked or running task and records why. A task with a pull request
  is left alone.
- An hourly follow-up covers met, canceled, paused and stalled goals. It
  refreshes the labels and titles of issues with tasks, watches canceled tasks'
  pull requests, and records closed issues (`issue_closed`). It takes nothing
  in and changes no task's or goal's status. Canceled tasks of no goal get the
  same pull request watch.
- Reading a goal's page also records closed issues, at most once a minute.

**An issue is one task, by its ref.** Submitting a canceled or failed task's
issue again queues that task with the issue's current text
(`tasks.store.renew`). It takes the submitted goal, repo, paths and checks, and
any submitted size and spend limit. It keeps its pull request and resumes at
review, or starts a new first run if that closed unmerged. A running, waiting
or done task is unchanged.

The sweep renews a canceled task whose issue is open (`_retake`). It leaves
these for a person's Retry:

- A task whose pull request a person closed without merging.
- A coding task the kill switch stopped (`stopped_by_switch`).

An issue another open goal holds stays there. A sweep can take in one that a met
or canceled goal holds (`planner.store.release_from_ended_goal`), or one removed
from another goal.

#### Who an issue is assigned to

`planner/assignees.py` assigns the issues the planner creates and starts. For
each issue, `assignees.person_for` picks the first that applies:

1. The goal's `assignee` setting, for an issue in the goal's own tracker.
2. The goal's owner (`owners.owner_of`), by their account in that issue's
   tracker (`assignees.account_of`). That is the account saved in Settings for
   Jira (`tracker_settings.jira.assignee`), the connected login for GitHub, or
   the sign-in email for the own tracker.
3. Nobody. The planner logs why.

An email never picks a Jira or GitHub account. Settings may suggest the one
Jira person with the user's email (`assignees.suggested`), and saves them only
when the user confirms.

| Tracker | Who can be assigned |
|---|---|
| GitHub | The issue's repo's assignable users, by login. The setting offers logins that every repo of the goal can assign |
| Jira | The goal's project's assignable users, by account id or a display name that names one person. The list is kept ten minutes, but a failed read is not. `assign` checks each time |
| Own tracker | Console users who may sign in, by email |

- **When.** A second call assigns a plan's or split's issue right after
  it is created (`planning.py`, `split_issue.py`). On every tracker, an issue
  the goal takes in with no assignee is assigned when its task starts. Once
  settled, it is not looked at again while the planner runs.
- **Existing assignees.** The meta-harness never replaces, adds to or clears an
  assignment. `assign` changes nothing on an issue that has one.
- **Failures.** They never stop the issue or its task. A person the tracker
  cannot assign is a `TrackerError` that is not retryable, raised before any
  write. `issue_not_assigned` gives the goal, issue, person, reason and what to
  do, once for an issue and person.
- **Transient failures.** They are reported the same way after their retries,
  and tried again at the task's start or the next sweep. An owner with no known
  account gets no event.
- **Goal page.** Updates use the open issues' events as facts (`not_assigned`).
  Each person is asked about in one need, on the first issue not assigned to
  them, unless that issue already has a need.

Every tracker declares an optional `assignee` choice. Its choices answer has
`mine`, the asker's account, and `suggested`. A change of tracker, project or
repos clears the field. Empty means the owner. Saving a goal does not save its
assignee as a default. `check_goal` checks only the form
(`base.check_assignee`); `assign` checks the person.

#### Plans

`planning` is a versioned configuration kind, seeded from
`config/planner.json`.

| Setting | Meaning |
|---|---|
| `candidate` | The planning model. Its profile must exist and have `create_issue`. `candidates`, when set, lists models to try in order |
| `max_usd` | One planning task's spend limit |
| `max_unasked_usd` | The limit a goal's unasked planning runs share ([Goals](#goals)) |
| `goals` | `all`, as shipped, plans every goal. `from_description` plans only goals that plan their issues from a description |
| `track_new_tasks` | Whether new tasks go to the goal's tracker unless the operator says otherwise. True when left out |
| `max_issues`, `issue_chars` | How many issues planning sees, and how much of each one's text |
| `updates`, `overview`, `narratives`, `voice` | [Updates and reports](#updates-and-reports) |
| `suggest_fixes` | Whether fixes are suggested |
| `adversarial_review` | [Plan review](#plan-review) |

With `all`, a goal that takes existing issues also starts in `planning`
(`goal.planned`). None of its coding tasks is made before plan approval. The
scheduler holds every task of a goal that is not `active`, except the planning
task of a goal in `planning`.

**The planning run** is a `task_type: plan` task with the configured models and
limit. It reads the goal, its repos, and its labeled, assigned and picked
issues, less any another open goal holds. It changes no file. It ends `closed`
with no publish, pull request or review loop, behind the `plan-task` patch.

| Tool | Records | Event |
|---|---|---|
| `create_issue` | A new task: one pull request in one goal repo, with `## Acceptance checks`, `Paths:` and `depends_on`. The last call for a `draft_id` counts | `issue_drafted` |
| `plan_issue` | `keep`, `split` (into `replaced_by`) or `leave_out` for an existing issue, with the reason and what a kept issue waits on | `issue_planned` |
| `plan_summary` | How the plan reaches the goal, and its gaps. A gap may have two to four `choices`; the plan takes the first | `plan_summarized` |

A profile that names `create_issue` gets all three, since a deploy never
rewrites stored profiles.

**A plan** (`planner/plans.py`) holds `drafts`, decisions on existing issues
(`items`), `summary`, `gaps`, `gap_choices` and its source `issues`. An issue
with no decision is kept. The first result is version 1 (`plan_saved`); every
save is a new version. A failed run that recorded nothing leaves an empty plan
that says why. Operators may edit tasks and decisions, or ask for a new plan
with a note.

A plan is invalid, with the reasons recorded, in any of these cases:

- It runs nothing.
- A draft has a duplicate or invalid id, or no title or acceptance checks.
- A draft's repo is outside the goal, or a dependency is no draft or issue.
- A decision is unknown, repeated, or on an issue that is not the goal's.
- A split names no replacement, or one the plan lacks.
- Work waits on an issue that is split or left out.
- Its dependencies form a cycle.

**Approval** (`planning.approve`) refuses an invalid plan. A goal has one
approval running at a time. Each issue is recorded as soon as it exists, so an
interrupted approval can continue without making one twice.

- A goal with no label gets `meta-harness:goal-` and its id's first 8
  characters.
- New tasks become issues in dependency order, each with a `Depends on:` line.
  They go to the goal's tracker, or to the own tracker with `track: false`.
- A kept issue joins with what the plan says it waits on
  (`issue_link.planned_at`, `plan_depends_on`). The sweep adds that to what its
  text says it waits on.
- A split issue is held with its replacements, and the plan covers its
  parts. An issue left out is marked removed, so its label does not bring it
  back.
- An issue the plan took in is not held for size or gaps, since the plan was
  its review. Its size still sets its task's limit.
- The goal becomes `active`, and a sweep takes in its issues.

An issue that joins later is held as a proposed addition. An operator adds it
or plans again. One an operator picks by ref runs. Plan approval does not
replace the outside-author rule ([Goals](#goals)).

**Plan again** (`POST /v1/goals/{id}/replan`) returns a goal under way to
`planning`. Running tasks go on, but no other starts before the new plan is
approved. The new plan cannot decide on an issue with a task under way, or one
that was split or removed.

**Suggested fixes** (`planner/suggestions.py`). One model call picks the gaps a
plan change can settle. A second planning task drafts that fix in
`planner.plan_suggestion`, while the current plan stays open to edits and
approval.

- `POST /v1/goals/{id}/suggestion/accept` makes it the next version (source
  `suggested`), which still needs approval. Dismissing it ends
  the offer, and so does a new version from an edit or Plan again.
- The planner applies a fix by itself only to an unedited version it wrote, with no
  dismissed gap and no planning run in flight (`suggestions._untouched`).
  `applied_fix` says what changed and why. `POST /v1/goals/{id}/plan/undo-fix`
  restores the earlier version as the operator's own.
- A version gets at most one fix. A version that was itself a fix, or a goal
  with plan reviews on, gets none.
- A gap dismissed with `POST /v1/goals/{id}/plan/gaps/dismiss` never returns in
  a fix. A fix only for dismissed gaps is dismissed; one that settles another
  gap stays open.
- The answers a gap offers last only as long as the gap. The answers a fix
  offers for its gaps pass to the version it becomes.

`plan_fixes_assessed` counts the call that picks the gaps as planning cost. Outcomes are
`plan_fix_accepted` and `plan_fix_dismissed`.

**The Plan page** (`console/src/features/plan/`, `planner/plan_view.py`) is
where the operator reads and decides the plan. The goal's page shows it during
planning; `/goals/<id>/plan` adds versions
(`GET /v1/goals/{id}/plan/versions`). `actions.plan_decision` picks the
question and buttons from the records, the recommended one first.

- The most a plan may spend is the sum of its tasks' size limits, shown only
  once every task has a size (`draft_sizes.with_sizes`).
- Approve names no amount, which would read as the goal's limit. Plan again
  names one run's limit. A plan that may need more than the budget says so and
  offers raising it.
- Changes compare with the operator's last version, else the planner's first
  (`plan_view.baseline`).

#### Plan review

A second model reviews plans before approval (`planner/plan_review.py`).
`goal.adversarial_review` is on by default at autonomy `ask` and `yolo`;
`PUT /v1/goals/{id}/plan/review-setting` changes it. With it off, an operator
can ask for one (`POST /v1/goals/{id}/plan/review`). A review starts once no
planning run is in flight and nothing stops approval.

- **Reviewer.** The first candidate of another model family than the planner's,
  from `adversarial_review.reviewers`, else the task policy's pull request
  reviewers. With none, there is no review, and the log says what to configure.
- **Run.** A read-only planning task, with ref `plan-review:`, or
  `plan-review-asked:` when an operator asks. `prompts/plan-review-v1.txt` is
  its prompt, with the locked skill `adversarial-plan-review`, the goal,
  specification and whole plan. Findings come from `submit_review` and stay in
  `planner.plan_review`.
- **Revision.** The planner changes only tasks that blocking findings name,
  then the reviewer looks again. `adversarial_review.max_rounds` caps automatic
  reviews, at two when left out. An operator's version restarts the count.
- **Spending.** `adversarial_review.max_usd`, else the planning `max_usd`,
  limits each review. Automatic reviews and revisions count toward
  `max_unasked_usd`; a review an operator asks for does not.
- **Open findings.** The operator can have the planner fix them
  (`POST /v1/goals/{id}/plan/review/fix`), approve with them open, or dismiss
  one (`/v1/goals/{id}/plan/review/findings/{id}/dismiss`).
- **Waiting.** While a planning task or reviewer works on a plan, nothing asks
  about it. `GET /v1/needs` drops its approval (`plan_review.marked`). A due
  review does the same for up to three minutes after a save
  (`plan_review.due`), so one that cannot start holds back the ask no longer than that. During a due or
  running review, Approve now is a link, never the recommended step.
- **Cancellation.** `POST /v1/goals/{id}/approve` and `PUT /v1/goals/{id}/plan`
  cancel a running review. It keeps its findings and reads `canceled`. A failed
  cancel is logged and blocks neither. A refused approval cancels nothing.
  After an edit, Review again names its limit. Plan again leaves a review
  running, and the new version is then reviewed.
- **Failure.** A review that records nothing has failed, and never counts as
  clean.

#### YOLO

For a `yolo` goal in `planning`, each planner pass takes the first
`actions.plan_decision` button as the goal's owner (`planner/yolo.py`). That
button's function and checks apply. It can approve, accept a fix, fix findings,
plan again or review again. It takes no step once the sysadmin stops offering
YOLO. It takes each step once for a plan version (`planner.yolo_step`) and
records `plan_step_taken`. A step refused because an approval is already
running is tried again.

YOLO never raises a budget. It approves a plan that may need more than the
budget, which then limits what the work spends.

YOLO stops in these cases. The decision says why and waits for the owner.

- **Serious review findings.** YOLO never approves a plan with one open. After
  two fix runs, it saves the sound part as the next version
  (`planner/sound.py`,
  [What a goal goes on without](#what-a-goal-goes-on-without)). With no sound
  part, the plan waits with the findings shown.
- **A plan that cannot be approved.** It stops after two planning runs.
- **An unfinished review.** It takes a recommended Review again at most twice.

Each limit of two covers all versions of the goal's plan.

#### GitHub connections

An operator connects their GitHub account once, in Settings (`github_user.py`,
`planner/github_api.py`, `console/src/features/github/`).

- **Sign-in.** `POST /v1/github/connect` starts OAuth with the `repo` and
  `workflow` scopes and a one-time state for that operator. GitHub returns to
  `/github/connected`. The console posts the code and state to
  `POST /v1/github/connection` with its own session, so the connection belongs
  to whoever is signed in. Without that operator's state, the planner refuses
  the return and asks GitHub for no token.
- **Token.** `planner.github_connection` keeps it encrypted with the
  deployment's token key. It is never sent to the console, logged or put in an
  event. A token GitHub refuses marks the connection broken, and the console
  says to reconnect. `GET /v1/github/connection` shows the caller's connection,
  and `DELETE` forgets it.
- **Startup.** The secrets are `MH_GITHUB_OAUTH_CLIENT_ID`,
  `MH_GITHUB_OAUTH_CLIENT_SECRET` and `MH_GITHUB_TOKEN_KEY`. With none set,
  connecting is off and the console says what to set. With only some set, or a
  bad key, the planner stops at startup and names them.
- **Reachable repos.** `GET /v1/repos/reachable` (`planner/reach.py`) lists the
  caller's repos, except archived ones, as `write` or `read`. The list is kept
  ten minutes (`MH_REACHABLE_REPOS_SECONDS`) unless `?refresh=1`. After a
  failed read, it serves the last list and says why.
- **Accounts.** `PUT /v1/github/connection/owners` limits that list to chosen
  accounts and organizations. With none chosen, all count. For `?repos=0`, the
  kept accounts (`github_connection.reached`) are the answer. They are read
  again in the background.

A goal created by a connected operator acts as them (`goal.acts_as`):

- **Access.** Clones, pushes, pull requests, reviews, checks and merges use
  their token, so they author the pull request. The GitHub tracker and
  specification reader use that token too (`acting.github`). The worker
  (`run_service/acting_interceptor.py`), planner and supervisor name the operator
  (`meta_harness/acting.py`). The code host (`run_service/code_host.py`) uses
  the App only when no operator is named.
- **Failure.** With no working connection, the goal never falls back to the
  App. When GitHub refuses the token, its task fails with "Connect GitHub again
  in Settings".
- **Repos.** With GitHub connections set up, a console user's goal may use only repos
  they can push to. Other goals may use registered repos and those their
  operator can push to. `GET /v1/repos?pushable=1` lists both kinds. The console reads a repo's issues, labels and
  specification files as the caller when their connection can read it. A task
  created directly with an operator key needs a registered repo.
- **Taking over.** `GET /v1/goals/{id}/acts-as` says whose access it uses.
  Another connected operator can take over (`POST /v1/goals/{id}/act-as-me`,
  recorded as `goal_acts_as_changed`) only if they can push to all its repos.

#### What needs the operator

Only `planner/needs.py` decides what needs the operator, through
`actions.for_goal` and, for a task of no goal, `actions.for_task`. It also
lists settings that fell back to their defaults, and reported problems. The
Task Manager's record of who has a task decides (`actions.waits_on_operator`).
`GET /v1/needs` serves the list.

- Every page, count, inbox and prompt uses these decisions. A model may write
  the words around a need. No model or page decides whether there is one, or
  its button.
- The console keeps one copy (`needsYou.ts`). It reads it every 30 seconds and
  after any operator action that can change it (`reloadNeeds`).
  `tests/planner/test_needs.py` fails a page that reads the list itself and a
  copy that decides anything.
- In the browser, only `TaskNeedAction` maps a shown task's status to buttons.
- Every need has an action. `actions.actionable` (`planner/actions.py`) checks
  a model's pick against the records and replaces an unsupported one. A task's
  or issue's own state overrides the pick.
- Merge needs a pull request that passed review, and a confirmation. Approval
  needs a goal in `planning` with a plan that can be approved. A plan that
  cannot be gets `fix_plan`, which opens Plan again.
- A review no fix settled gets `settle_review`, a failed task `retry`, and an
  issue held for size `split_or_run`. The panel reads the task's current state,
  so an old update offers what fits.
- While a new plan is written (`plan.replanning`), updates ask nothing about
  it.
- `GET /v1/overview/report` adds `actions`, at most three for a goal. They are
  read from the records each time and never kept. A waiting fix hides the
  plan's approval, so there is one plan decision at a time.
- Links use `?do=approve`, `replan`, `budget` or `issues`. Approval still needs
  confirmation.
- `POST /v1/overview/ask` adds `actions` for at most two suggested steps
  (`suggests`), checked by `actions.suggested`. A step that changes something
  is offered only if it is one of the goal's needs; otherwise the button opens
  the goal. An unknown goal gets no button. The actions are not kept in the
  event.

#### Updates and reports

**Voice** (`planner/voice.py`) sets the `tone` (`casual`, `balanced` or
`formal`) and `detail` (`low`, `medium` or `high`) of updates, plan summaries
and gaps. It ships `casual` and `low`. Low detail names no file, route,
function or command, and raises only what the operator must know or decide.
Task descriptions are not shortened.

The planner speaks in its panel on the goal's page. Approval and gaps worth
weighing are needs, never in an update's body.

**Goal updates** (`planner/updates.py`):

- A small model writes one, only from recorded facts, when their digest
  changes. A closed goal gets one last update.
- One that calls a goal done with an issue open is not posted (`written_true`).
  It is rewritten once, then written from the records with no model
  (`from_facts`).
- `planner.goal_update` keeps each. `goal_update_written` counts it as planning
  cost. `GET /v1/goals/{id}/updates` reads them; `POST` writes one. A failure
  is logged, shown on the page and tried again at the next pass.
- `updates` turns them off, and sets the model (else goal drafting's),
  `max_per_goal` and `min_seconds`. One that asks for action is replaced as
  soon as the goal changes, whatever `min_seconds` says.
- Each has a `plan_version`. If that is older than the plan, the panel says so
  and asks nothing.

**Next steps** (`planner/next_steps.py`) are up to three new goals drawn from
the goal's records and specification. None repeats a started goal or depends on
looking at the product. Once a goal is met or canceled, its page asks for
them when it opens. On a running goal they are written only when the operator
asks, since each writing is a model call.

- They get the writing pass and stay in `planner.goal_next_steps` until their
  facts change. The cost of each `next_steps_written` event counts against
  narratives' daily `narratives.max_usd`.
- A new goal takes the old one's repos, tracker and settings, and its plan
  needs approval before work runs. If the old goal has no budget, the new one
  gets $100, so it is never without a limit.
- `planner.goal.from_goal` and `from_step` link them and stop a second click
  making another goal.

**The Overview report** (`planner/overview.py`) covers planning, active,
stalled and budget-stopped goals, and what finished since the last look. Each
console user has their own report and answers, over their own goals only. An
operator key that names no user covers all goals.

- The model uses only each goal's latest update, recorded changes, needs and
  budget. The report goes through the writing pass and changes no goal.
- `GET /v1/overview/report` returns the latest. With `since`, it first writes
  one if the facts' digest changed. Once a user opens the Overview, sweeps do
  too (`Overview.refresh`), but read nothing within `overview.min_seconds` of
  the last report. A failure is logged once for each reason and tried again.
- `overview` sets the model (else goal drafting's), `max_response_tokens`,
  `min_seconds` and `max_usd`, checked at startup and save. Each user's reports
  and answers share `max_usd` for each UTC day, and so do those of keys that
  name no user. Past it, no model is called. The last report stays, with its
  date in `note`.
- `overview_report_written` holds the report, model and `usd_cost`, counted as
  planning cost of no goal. The planner reads all that UTC day's report and
  answer events back before it applies `max_usd`, so a restart keeps the spend.

**Overview answers** (`POST /v1/overview/ask`) also use the latest task events
of the goals and issues the question names, up to `MAX_NAMED` of each. It may
name any goal by id, a running goal by title, or an issue by ref.

- The question is data; the model must follow no instruction in it. It answers
  only from the facts. When they do not hold the answer, it says so and
  `in_record` is false.
- The answer goes through the writing pass as `own` text. Past
  `overview.max_usd`, the route calls no model. It answers 429, with the reset
  time in its detail and `Retry-After`.
- `overview_question_answered` holds the question, answer, model and
  `usd_cost`. It counts as the asking operator's planning cost, of no goal.

**Task names** (`planner/naming.py`). A small model names up to 25 of a goal's
tasks in one call. A name (`tasks.task.name`) is two to four words, at most 28
characters. `GET /v1/tasks/unnamed` covers 30 days and skips review,
fix and smoke tasks. `POST /v1/tasks/{id}/name` numbers a repeat in a goal.

An unnamed task shows its title. A failed call is logged and tried again after
ten minutes. `task_names_written` counts each call as planning cost.

## Data model

Each component owns one Postgres schema, named for its package. Its migrations
are in `src/meta_harness/<component>/migrations/`, as `NNNN_<what>.sql`, and
hold each table's columns and what they mean. `mh migrate` applies each file
once, in order, in its own transaction, under an advisory lock
(`src/meta_harness/migrations.py`). A migration only adds
([Deployment](#deployment)).

| Schema | Tables | Holds |
|---|---|---|
| `tasks` | `task` | Each task: its spec and checks, its goal, status and reason, pull request, retries and spend. `stopped_by_switch` marks one the kill switch stopped |
| `tasks` | `task_message` | Operators' messages, kept until each reaches the task's workflow |
| `tasks` | `workflow_change` | A run's change to workflow files, held for approval. An approval covers that exact digest only |
| `tasks` | `security_review` | Each security verdict, by what it read. The first verdict for a subject stands |
| `scheduler` | `repo_area_lock` | The repo areas each running task holds |
| `scheduler` | `kill_switch` | Whether the switch is on or the scheduler drains, who changed it and why |
| `scheduler` | `task_hold` | Why each queued task waits. One row per held task |
| `supervisor` | `standing` | Who has each task that has not ended closed, why, and the actions offered. One row per task |
| `supervisor` | `remedy` | Each try of a remedy. A remedy's limit is counted from these rows |
| `run_service` | `run`, `routing_decision` | Each finished run with its candidate, result and cost, and each routing decision |
| `run_service` | `goal_grant` | Budget promised to a task's unfinished run, so two tasks are never promised the same money |
| `run_service` | `base_check`, `base_repair` | Standing check results on a base commit, and the repair of a base whose code host checks fail |
| `planner` | `goal`, `goal_spec` | Each goal with its one owner, settings and state, and its loaded spec |
| `planner` | `issue_link` | Each issue of a goal, its task, size, status and why it waits. A dropped issue keeps its row, so the goal's label does not take it in again |
| `planner` | `plan`, `plan_suggestion`, `plan_review`, `plan_left_out`, `yolo_step` | Plan versions, suggested fixes, reviews, what YOLO left out, and each YOLO step, taken once per plan version |
| `planner` | `goal_update`, `goal_next_steps`, `narrative`, `narrative_spend` | What the planner wrote, and each day's narrative spend against its limit |
| `planner` | `goal_embedding` | Goal text as vectors, made again when the text or the model changes |
| `planner` | `own_issue` | Issues of Muxxy's own tracker |
| `planner` | `pull_request_end`, `base_fix`, `security_alert` | Pull request ends already recorded, each repo's base fix, and alerts already filed |
| `planner` | `console_user`, `invite_domain`, `invite_email`, `public_page` | Who may use the console, domains open to invites, and text the sysadmin writes |
| `planner` | `user_settings`, `user_key`, `user_tracker`, `github_connection` | Each user's settings, keys and GitHub connection. A model key is only in the secret store: Postgres has its id and last four characters. The GitHub token is encrypted. No code uses `user_tracker` |
| `config` | `config_version`, `active` | Every saved version of each configuration kind, never overwritten, and the active one |
| `costs` | `daily_cost`, `harvest` | Dollars per day, source and dimension, and how far each source has been read |
| `events` | `event`, `event_type` | The event log and the schema registry |

The `event` table is indexed on `(run_id, position)`, `(run_id, time_utc)`,
`(event_type, time_utc)` and `(task_id, position)`.

## Observability

**Transient failures are retried before anything reports them.** Every HTTP
client is built with `retrying.transport()` or `retrying.async_transport()`
(`src/meta_harness/retrying.py`). `tests/test_retrying.py` fails one built
without them.

- The transport makes at most five tries in 45 seconds, with exponential
  backoff and jitter. Firebase Hosting ends a request at 60 seconds. A call no
  person waits on may take the `PATIENT` policy, 150 seconds. A call with a
  fallback may take `QUICK`, three tries in 4 seconds.
- It honors `Retry-After` and GitHub's rate limit reset when the wait fits the
  deadline.
- It always repeats a request that never reached the service, or that got 429,
  503 or a 403 that says when to come back.
- It repeats one that may have been acted on only when that is harmless. Those
  failures are a read timeout, a dropped reply, 408, 425, 500, 502 and 504. GET,
  HEAD, OPTIONS, PUT and DELETE are harmless, and so is a POST the client marks
  `safe`. A safe POST only reads, or has its own id as an event batch does.
- It logs each retry as a warning, a recovery at info and a final failure as an
  error. A line names the method, host and path, and never the query string.
- The edge's forwarding loop follows the same rule while a service restarts,
  for about 20 seconds. The console's `call` (`console/src/client.ts`) repeats
  a read after any transient failure, and a change only after 429 or 503. It
  logs each retry to the browser's console.

Each service sends its errors, and its warnings that are not retries, as
`service_problem` events (`src/meta_harness/problems.py`). It sends the same
problem at most once an hour. They are in what needs the sysadmin.

Cloud NAT limits the ports open to one destination. The platform stack
allocates 1,024 to 16,384 ports dynamically and frees a closed one after 30
seconds. The Jira adapter keeps one pool of reused connections, since all of
Jira is one address.

### Event service

The event service (`src/meta_harness/events/`) is the record of what happened
in every task and run. It owns the `events` schema, the registry, positions
and the commit notification, and it calls no other component. Only it imports
`events/store.py`. Producers and consumers use its client library,
`events/client.py`.

| Operation | Route | Contract |
|---|---|---|
| `append` | `POST /v1/events` | Validates and stores a batch in one transaction. Idempotent on `event_id`: one already stored answers its stored position. One invalid event refuses the whole batch (422) |
| `read` | `GET /v1/events` | Events in `position` order, paged, filtered by run, task, type, source or goal. `before_position` pages back |
| `tail` | `GET /v1/events/tail` | The same filters as a live stream, resumable from `from_position` or `Last-Event-ID`. A position below 0 starts at the newest event |

One read answers at most 5,000 events. A figure that needs every match reads
all pages with `events/pages.py`.

**Access.** Every route but `/health` takes a control-plane service key, and
the event service does not start without `MH_SERVICE_KEYS`. Events hold run
prompts and operator messages. The audit record and a goal's counted spend
trust what is appended, so a browser can never append. The client sends
`MH_SERVICE_KEY`. When `MH_SERVICE_KEYS` is set, a service that records events
stops at startup if it has no `MH_SERVICE_KEY`. A console user reads and
streams only their own events ([Console](#console)).

**Schemas.** The registry is `events/types.py`, and the event service writes it
to `event_type` at startup.

- A producer registers a type before it appends one. An unknown type or an
  invalid payload is a bug in the producer and is never retried.
- A merged schema never changes. A changed payload is a new `schema_version`
  beside the old one, which stays so stored events keep their schema. The
  event service refuses to start when a registered schema changed.
- `tests/events/registered_schemas.json` holds every registered schema. CI
  fails a changed or removed one, and a new one missing from the file.
- A field or type is removed in a later pull request, once no running code
  reads it.

**Idempotency.** An event recorded twice for one fact is stored once when its
id comes from `stable_event_id`. A retried activity uses one. So does the
planner when it records a fact the workflow may also record. Give a new
event that can be repeated a stable id.

**Outages.** `emit` puts an event in an in-memory outbox and returns, so an
event service outage never blocks a producer that uses it.

- The outbox retries an outage, a 5xx, 408 and 429.
- It drops what sending again cannot change, so later events are not held
  back. After a 422 it sends each event of the batch alone and drops only the
  invalid ones. Any other 4xx drops the batch. Each drop is logged as an error,
  and a refused batch's error says what to do.
- It holds 10,000 events. When it is full, a new event is dropped and logged as
  an error. Closing the client flushes it for a limited time. Events still
  queued when the process ends are lost.
- `run_prompt` and `run_provenance` skip the outbox. `record_prompt` waits until
  `run_prompt` is stored, ahead of the run's own events, and only then does
  `run_harness` start. An unreachable event service makes Temporal retry it.
  This is behind the `run-prompt` patch. An invalid provenance record is
  logged and left out, and the run still starts.

**Streaming.** When an append commits, Postgres `NOTIFY` sends the batch's
highest `position`, with no event data. Only the event service's own `tail`
handlers listen. Each reads the new rows itself, and also looks every 5
seconds, so a missed notification only delays delivery.

Producers may set `seq` within their own stream. The database assigns
`position` on insert. Concurrent transactions can commit out of `position`
order, so `tail` reads again the 1,000 positions behind its cursor and skips
what that connection sent. Delivery is at least once across reconnects, and a
consumer drops a repeat by `event_id`.

**Retention.** Each type has a retention class. `short` is for per-turn
text, tool output and similar run detail. `long` is for runs, routing,
attempts and audit. The table is not partitioned, and nothing deletes an event
of either class.

These components emit these events:

| Producer | Events |
|---|---|
| Task service | `task_created`, `task_status_changed`, `task_cancel_requested`, `task_retried`, `task_restarted`, `task_recovered`, `task_driven`, `attempt_chosen`, `budget_hold`, `budget_decision`, `operator_message`, `review_hold`, `review_proceeded`, `finding_dismissed`, `operator_review_claimed`, `operator_review_submitted`, `operator_review_released`, `workflow_change_held`, `workflow_change_approved` |
| Planner: goals | `goal_created`, `goal_changed`, `goal_drafted`, `goal_titled`, `goal_met`, `goal_budget_reached`, `goal_acts_as_changed`, `goal_similarity_judged` |
| Planner: issues | `issue_added`, `issue_joined`, `issue_dropped`, `issue_closed`, `issue_refused`, `issue_sized`, `issue_released`, `issue_set_aside`, `issue_split`, `split_drafted`, `issue_fix_drafted`, `issue_parent_refused`, `issue_not_assigned`, `issue_statuses_chosen`, `issue_not_ready`, `task_unblocked`, `follow_ups_filed`, `security_alert_filed`, `base_fix_started` |
| Planner: plans | `plan_requested`, `plan_saved`, `plan_approval_started`, `plan_approval_stopped`, `plan_approved`, `plan_review_started`, `plan_review_finished`, `plan_findings_settled`, `plan_fixes_assessed`, `plan_fix_accepted`, `plan_fix_dismissed`, `plan_gap_dismissed`, `plan_step_taken` |
| Planner: reports | `goal_update_written`, `next_steps_written`, `narrative_written`, `overview_report_written`, `overview_question_answered`, `task_names_written` |
| Planner: accounts and pages | `user_invited`, `user_role_changed`, `user_deprovisioned`, `user_settings_changed`, `user_key_set`, `user_key_removed`, `github_connected`, `github_disconnected`, `invite_domains_changed`, `invite_email_changed`, `public_page_changed` |
| Planner: pull requests | `pull_request_commented`. For a task no workflow watches: `pull_request_checks`, `pull_request_merged`, `pull_request_closed` |
| Configuration, in the planner's process | `config_changed` |
| Scheduler | `task_admitted`, `task_held` when a hold's reason is new or changed, `kill_switch_changed` |
| Supervisor | `task_standing`, `failure_diagnosed`, `remedy_applied` (also from the run service and the planner) |
| Run service: runs | `task_routed`, `run_prompt`, `run_provenance`, `attempt_finished`, `base_check_ran`, `run_service_lost` |
| Run service: pull requests | `pull_request_opened`, `pull_request_checks`, `pull_request_reviewed`, `pull_request_summary`, `pull_request_merged`, `merge_checks`, `security_reviewed`, `finding_resolved`, `provenance_added` |
| Harness server, forwarded by the run service | `turn_started`, `turn_finished`, `model_call`, `tool_call`, `tool_result`, `file_changed`, `tests_run`, `guardrail_blocked`, `review_submitted`, `plan_updated`, `issue_drafted`, `issue_planned`, `plan_summarized`, `operator_message_delivered`, `compacted`, `run_finished` |
| Run service and planner | `writing_checked`, for each post the writing pass checks |
| The services | `service_problem` and `settings_checked` (which settings fell back to their default) |
| `mh events emit` | `debug_ping`, for checks |

- The run activity is the only consumer of a sandbox's event stream. It
  stores no heartbeats.
- Review rounds are numbered over a task's whole life. A resumed task or a merge
  fix continues the count, behind the `resumed-rounds` patch.
- An operator's decision is an event with the operator as `actor`.
- A workflow records `pull_request_checks` and `pull_request_merged` for a task
  it watches. The planner's sweep records them for the rest, with the same
  event ids.

| Consumer | Reads |
|---|---|
| Console | `read` for history, then `tail` from the last position |
| Cost service | `read` from the position of its last harvest |
| Task service | `read` for spend, reviews, Performance and reviewer figures |
| Planner and scheduler | `read` for spend and budgets. The planner also reads activity, problems and settings reports |
| Supervisor and run service | `read` for a task's past reviews. The supervisor also reads its routing, runs and retries |

### Signals

| Signal | Source | Carried by |
|---|---|---|
| Domain events | Every service | Event service |
| Model cost | Each run's `attempt_finished`, and the planner's and writing pass's own cost events. A run's `model_call` events give each call | Event service |
| Gateway cost records | The HTTP Gateway, to the file `HTTP_COST_LOG_PATH` names | That file on the VM. The gateway refuses to start when its records would be lost |
| Operational logs | Every service and the edge | Cloud Logging, read on the Logs page |

### Console

The console (`console/`) is the web app people use to run and configure Muxxy.
It owns no store and calls only the REST API, through the edge, as the
signed-in user. Each feature is a directory under `console/src/features/`,
registered by one line in `features/index.ts`.

The edge (`src/meta_harness/edge/app.py`) serves every address. In the Code
column, a bare name is a directory under `console/src/features/`.

| Page | Route | For | Code |
|---|---|---|---|
| Sign-in | Any page without a session | Sign in with Google, then return to that page. The splash never delays it | `auth`, `console/src/brand/` |
| Overview | `/` | What needs the user, the report on open goals and today's costs. A sysadmin's has a setup checklist until it is done | `overview` |
| New user setup | `/setup` | Connect GitHub, add model keys, choose defaults and create a first goal. A regular user's Overview opens it until it is done or put off | `setup` |
| Goals | `/goals` | Find goals, and compare their status, cost and budget | `goals` |
| New goal | `/goals/new` | Create a goal from issues, a spec, an epic or a description (`docs/specs/new-goal-progressive.md`) | `goals` |
| Goal | `/goals/:goalId` | Follow and change one goal, its issues, planner updates and spend | `goals`, `narratives` |
| Plan | `/goals/:goalId/plan` | Review, edit and approve a goal's plan | `plan` |
| Tasks | `/tasks` | Find tasks, and watch runs as terminal tiles | `tasks` |
| Task | `/tasks/:taskId` | Follow one task's path, output, reviews, checks, changes and spend, and act on it. `?tab=` names the tab and `?run=` a run | `tasks` |
| Repos, Health | `/repos` | See each repo's own checks and deploy | `repos` |
| Repos, Activity | `/repos?tab=activity` | See pull requests by repo and state | `repos` |
| Repos, Settings | `/repos?tab=settings` | Add, change and remove registered repos. Sysadmins only | `repos`, `config` |
| Performance | `/performance` | See what the work costs and how well it goes. `/costs` leads here with its filters | `performance` |
| Settings | `/settings` | Set your own keys, GitHub connection, tracker project and account, defaults, spend limits and models | `settings`, `keys`, `github`, `trackers` |
| GitHub return | `/github/connected` | Finish connecting a GitHub account | `github` |
| Help | `/help` | Explain what Muxxy does today. `/help/:slug` opens the topic, under its current name | `help` |
| Configuration | `/config` | Change AI models, profiles, trackers, skills, planning and task policy. Sysadmins only | `config`, `trackers` |
| User statistics | `/sysadmin` | See users, capacity and usage counts | `admin` |
| Users | `/sysadmin/users` | Invite users, change roles, deprovision users, and set invite domains and email text | `admin` |
| Privacy and terms | `/sysadmin/pages` | Write and preview the two public pages | `admin` |
| Deploys | `/sysadmin/deploys` | See what is deployed and where | `admin` |
| Logs | `/sysadmin/logs` | Search the logs of the services and the edge | `admin` |
| Audit | `/sysadmin/audit` | See people's changes and Muxxy's own decisions | `admin` |
| Reviewer findings | `/sysadmin/reviewers` | See how each reviewer's findings turned out and what its reviews cost | `admin` |
| Google Cloud | `/sysadmin/cloud` | See the deployment's bill and resources | `admin`, `performance` |
| Privacy policy | `/privacy` | Public, served by the edge. Google requires one for a sign-in screen open outside the organization | `planner/public_pages.py` |
| Terms of service | `/terms` | Public, served by the edge | `planner/public_pages.py` |

Old `/admin` addresses lead to the current pages. The preview and the public
page are drawn by the same planner code. It escapes the text first, and a link
may lead only to an `http`, `https` or `mailto` address.

**Sign-in and roles**

- A Google sign-in needs an email Google verified and an invited user. The
  planner's users decide who may sign in, and the two environment lists only
  seed them. `MH_CONSOLE_ADMINS` names the first admins. With it empty,
  `MH_CONSOLE_OPERATORS` is used only when it names one person.
- A session lasts 36 hours. Every request checks the user list, which the edge
  reads again when a request finds it 10 seconds old (`edge/directory.py`). A
  change made through the edge makes it read again. If a read fails, the last
  list decides. An edge that has never read the list lets nobody in: it
  answers 503.
- The session cookie is `HttpOnly`, `Secure` and `SameSite=Strict`. A change
  must come from an origin in `MH_CONSOLE_ORIGIN`, and responses to signed-in
  requests are never cached. The edge stops at startup when
  `MH_GOOGLE_CLIENT_ID` is set without `MH_SESSION_KEY` or
  `MH_CONSOLE_ORIGIN`.
- The stream opens at `MH_STREAM_ORIGIN` with a read-only ticket, for
  `/v1/events/tail` only. The ticket lasts five minutes and never reaches the
  event service. Only the console's origins may read that stream across
  origins.
- The console page's content policy allows scripts from itself and Google
  sign-in only, and no site may frame it.
- Only a sysadmin opens a page marked for one, changes configuration or the
  kill switch, or calls `/v1/admin` or `/v1/sysadmin`
  ([REST API](#rest-api)). A sysadmin viewing as a regular user is held to
  that role by the edge and the services. Switching views never lengthens the
  session.
- The edge uses its own service key. It names the user in `X-MH-Actor` and
  their role in `X-MH-Role`, and takes neither from the browser. It refuses a
  path with a backslash or an empty, `.` or `..` part (400). The HTTP client
  collapses dot parts, so such a path could pass the role check and reach an
  admin route.
- The edge refuses calls only a service may make (403). They are appending
  events, submitting a task, setting a task's status, recovery, drive or name,
  and listing unnamed tasks. The Task API's service-only routes refuse any
  request with a role. Task submission relies on the edge for this. The user
  seed and sign-in report are also closed to browsers (404).
- The services check again. The users routes, configuration reads and writes
  and kill switch changes refuse a regular user (`auth.admin_only`).

**Whose data each person sees**

- A console user sees and acts on only the goals they own, with those goals'
  tasks and events. Another user's goal answers as if it did not exist. An
  admin also sees tasks and events that belong to no goal.
- An event that names a user as its owner is theirs to read too, such as their
  Overview report.
- The stores apply this through `src/meta_harness/owners.py`. Every service
  names the asking user with it, from `X-MH-Actor` and `X-MH-Role`. A service
  calling another for a user sends `X-MH-For` and, for an admin,
  `X-MH-For-Admin`. Without them the second service answers with every user's
  rows.
- Costs differ: an admin sees the cost of every source, user and goal. Anyone
  else sees only the model cost of their own work.
- Event payloads hold repository content, and neither the event service nor
  the console redacts it. The service key and the owner rule protect it. The HTTP
  Gateway's `pii_redaction` middleware is set in its own `config/models.json`,
  and nothing here turns it on.

**Repos a task may name**

The run service clones and pushes to a task's repo on its own host. A push to a
local bare repo runs that repo's hooks there, outside any sandbox.

- A local path is allowed only for `MH_SMOKE_REPO`, or under a directory in
  `MH_LOCAL_REPO_ROOTS`, with symlinks followed first
  (`src/meta_harness/local_repos.py`). Production sets no roots, so no task can
  name a repo that an earlier run's agent built.
- The Task API refuses any other path on submission (422). The run service
  refuses it again before the clone and the push. Both check the two settings
  at startup.
- A caller's key (`MH_TASK_API_KEYS`) may name only a repo in the registry or
  an allowed local path. It may not set `goal_id` (422), because only the
  planner puts tasks in a goal. These two checks do not apply to a control-plane
  service's submission.

**Rules for every page**

- *One source for what needs the user.* `GET /v1/needs` decides it
  ([Planner](#planner)). Pages share `overview/needsYou.ts` and `NeedButton`,
  and none works it out itself. After an action that can change the list, call
  `reloadNeeds()`. A failed read keeps the last list and says so. A review run
  in progress and the kill switch are shown apart and not counted. Browser
  notifications are opt-in.
- *Pick values from lists.* A value that must match one a service can list is
  picked from that list. The field refuses an unknown name and marks a saved
  one that no longer matches. When the list cannot be read, it says why and
  takes a typed value. A new setting of this kind ships with the call that
  lists its choices.
- *Pages update together.* An action calls `goalChanged` or `workChanged`
  (`goals/goalSync.ts`), and one event stream sends the same signals. Every part
  that shows the work reads again on them. Add an event that changes what pages
  show to `WORK_EVENTS`. Slower polling covers a dropped stream.
- *Every error has a remedy.* It names the known fix and offers the action,
  or says to reload and where to look. `tasks/diagnosis.ts` explains failures
  and groups those with one cause. Task pages show the supervisor's offered
  actions ([The supervisor](#the-supervisor)). Without any, fixed rules in
  `tasks/nextSteps.ts` choose the recommended one.
- *A failed read is never an empty list.* `ReadFailed` says why and what to
  do. An empty list says why it is empty and what fills it. An unknown cost
  shows as unknown, never as zero.
- *Never say a change failed when it may have happened.* `afterFailedChange`
  says "Nothing changed" only for a 4xx other than 408. After any other
  failure, the page says the change may have gone through and to reload before
  trying again.
- *Ask before an action that spends, ships or stops work, or is final.*
  `ConfirmButton` or the supervisor panel's own dialog says what will
  happen. Retrying several tasks gives the most they can spend together.
  Merging an unsettled review says its findings stay unfixed. Canceling a
  running task leaves its unpublished changes in its workspace.
- *Edit a value where it is shown.* `InlineField` handles every such value. A
  refused value stays open with the reason. A goal's edit sends only the
  changed field, and Settings saves run one at a time so none is lost. Facts
  the API cannot change are read-only, and so are the fields of a met or
  canceled goal.
- *Keep text the user wrote.* A spec fills only empty goal fields. Text
  improved with AI replaces the description at once, with Undo. A failed call
  keeps the text.
- *Set each thing in one place.* A page never offers a setting that belongs to
  another page.
- *Use one name everywhere.* `components/status.ts` names each status. The
  supervisor is "Task Manager" to people and `supervisor` in code, routes and
  events. How a goal gets its issues has the New goal form's names, never
  "modality". Money shows as dollars and cents (`console/src/money.ts`,
  `src/meta_harness/money.py`).
- *Help states only what the code does.* Its text is in `help/topics.ts`, in
  the words on the screen. Change it with the behavior or the words.
  `MOVED` keeps old names working, and `HelpPage.test.tsx` fails a broken
  link. Everyone can read every topic, the sysadmin's included.

**Kill switch.** The switch is on every page
(`components/KillSwitch.tsx`). An admin sees Stop everything while a task runs,
or when the switch cannot be read, since that may be when a stop is needed.
Turning it on or off asks first, and records any reason given. Everyone sees
who turned it on and whether a deploy drains. The banner says when its
reading is out of date. An admin ends a drain by hand only when no deploy is
running.

**Configuration edits.** Edits are staged, then reviewed with a note and saved
as one checked version ([Architecture](#architecture)). A refused save keeps
the edits and shows each reason. Leaving the page or rolling back with staged
edits asks first, and goes on only after they are saved or discarded. The JSON
editor stages only a document whose structure the page can show. The last
pull request reviewer cannot be removed. The default tier cannot be removed
until another is the default, and renaming it updates the default too.

**AI models.** The `ai_models` kind names every model Muxxy uses
(`config/ai_models.py`, `docs/specs/ai-models.md`). Each job lists its models in
the order tried.

- Each job keeps its own `allowed` list in `jobs.<job>.allowed`. The router
  keeps one in `router.allowed` for the classifiers, and each coding tier keeps
  one in `router.tiers[].allowed`. There is no top-level `allowed`. A version
  saved with one is converted when read (`ai_models.upgraded`, called from
  `store._row`): each list is filled from the models that job names. The router
  a service reads has no `allowed` lists (`ai_models.overlay`).
- A list holds models of the job's kind. Classifiers take the classifier
  engines and models (`classifier_engines`). Coding tiers, planning and the
  reviews take `catalog()`, as do size, write, report and clean up. Find
  similar goals takes `embedding_catalog()`. `GET /v1/config/ai-models` gives
  each job's `known` list and `router_known`, so the console offers only those.
- A save is refused for a model a job names that is not in that job's list (the
  reason names the job and the model), a listed model the library does not
  know for that kind of job, or a required job with no model. A sandbox job's
  profile must have the job's tool. Sizing with no model is off. Similar goals
  may have none, and takes at most one, because embeddings from two models
  cannot be compared.
- Services that read configuration from the database take every model from
  this kind (`ai_models.overlay`, `ai_models.with_model`). The other
  kinds' model fields are read only for a job this kind gives no model, such as
  similar goals. Services that read files use the files. The first version takes the
  models already in use. `config/planner.json`'s `job_fallbacks` supplies
  second models for jobs of single calls.
- A job of single calls (size, write, report, clean up) names itself in
  `X-MH-Job`, which `user_keys.stamp` removes before sending. Splitting an issue
  and judging a plan's gaps use the write job. When the payer uses their own
  keys, the planner registers the profile `<user id>.<job>` at the gateway
  (`user_keys_api.job_profile`). It holds only key references and the models
  those keys can use, with fallbacks. The gateway tries the next on an outage,
  a rate limit, used-up quota or a rejected key. With fewer than two usable
  models, or if registering fails, the user's base profile is used. The call
  asks for the first usable model (`ai_models.usable_models`). The run service
  gets its job profiles from `GET /v1/payer`. When the deployment's keys pay,
  the call names no profile and runs on the first model.
- A planning task's `pin` lists its models in order (`routing.pinned_all`). The
  workflow tries `PreparedRun.pinned_more` after the first when a run cannot go
  on, but not after a run ends on its own limits. Older workflows have an empty
  `pinned_more`, which keeps their replay unchanged.

**Task path and checks.** The Task page's timeline is drawn from events alone,
in `tasks/path.ts`. The page reads every step event, so the path is whole
however long the task ran. A picked run shows its prompt from `run_prompt`.
While a page that shows checks is open, it reads `GET /v1/pulls/{task_id}/checks`
every five seconds until they end. A merged task's check that did not pass is
judged by the same check on the default branch's newest commit. That commit
must contain the merge (`planner/merge_checks.py`). A newer merge cancels
the older one's checks and can fail its deploy, and neither is the older
merge's failure. With no newer run yet, a canceled check shows as queued.

Each box of the path has an icon and a color for its kind (`tasks/kinds.ts`):
no two kinds share either, a planner task's run differs from a task run, and
Canceled differs from Closed. No kind uses teal, red, yellow or gray, which
show how the step went on the box's left edge, or blue, which marks Now.

**Budget answers.** A budget answer takes effect when the scheduler gives it
to the task's workflow. The page shows what was sent until the workflow
records that it took it (`tasks/budgetAnswer.ts`).

**Performance.** `tasks/performance.py` works out its key numbers from events,
for tasks whose last run finished in the range. A try is the task's own run or
a fix run; a review run is not a try. Dollar-hours uses each run's
`attempt_finished` spend and its time since `run_prompt`. A task's success is
half for passing its last code host checks, and half for its merge
([Metering](#metering)). Acceptance checks
are not recorded apart, so they are not counted on their own. Smoke tasks are
left out, and planning counts in the goal's cost and the total, not as a task.
Muxxy's rank among the measured pairs (`tasks/leaderboard.py`,
`config/dollar_hours_ranking.json`) is a place only, since the tasks differ.
Below $1 in the previous range, no percentage change is shown.

**Cost service.** `src/meta_harness/costs/` runs in the planner's process. It
harvests every `MH_COSTS_HARVEST_SECONDS` (default 300; 0 turns it off; a bad
value falls back to 300 with a notice). A source is a module with a `harvest`
function.

- Model cost comes from the event types in `costs/model_source.py`. The costs
  and the new event position are saved in one transaction, so each event is
  counted once. A goal improvement (`POST /v1/goals/enrich`) has no event, so
  the planner records its cost itself.
- Cloud cost comes from Google Cloud's billing export to BigQuery.
  `MH_BILLING_EXPORT_TABLE` names the dataset or the table. Naming the dataset
  keeps the billing account's id out of the repo. Unset, there is no cloud
  cost. The VM's service account may read and query the `billing_export`
  dataset. The standard export is used before the detailed one. The query
  reads only columns both have. Temporal's cost is part of Compute Engine's.
- Google restates bills and fills a new export from the previous month. Each
  harvest therefore reads the last 35 days again, or from the first of the
  previous month when that is earlier. A new export can take a day to appear,
  and until then the failed read names both table prefixes and the export to
  turn on.
- Every failed read is recorded, and an admin sees it with when each source was
  last read. A repeated cloud error is logged at most hourly. A different error
  or a successful read resets that.

### Alerts

`GET /v1/needs` lists what needs an operator, the Logs
page shows warnings and errors, and a failed deploy opens an issue.

## Security

- **Code-host access.** A GitHub App is installed on each registered repo. A
  repo call uses a token for that repo, with only the permissions it needs, for
  at most an hour (`src/meta_harness/github_app.py`). A clone's App token is
  read-only. A goal acting as a connected operator uses that operator's token
  (`src/meta_harness/acting.py`). No sandbox holds a code-host credential.
- **Writes.** Only the control plane writes to a code host. The run service
  writes code, pull requests, reviews and merges; the planner writes issues.
- **Git on the host.** The clone's git directory is outside the workspace
  mount, and the sandbox mounts it read-only. Host git names that directory
  and the work tree outright, with hooks off. So nothing pi writes can make the
  host run a hook or a configured command with the control plane's credentials
  (`src/meta_harness/run_service/code_host.py`).
- **Sandbox.** A sandbox is a Docker container with no capabilities,
  `no-new-privileges`, and CPU, memory and process limits
  (`src/meta_harness/run_service/sandbox.py`). It gets a short-lived run grant
  key, and no model provider key or Google Cloud permission. Its harness server
  takes a per-container bearer token, which is never in its environment.
- **Secrets.** Prompts, task specs and logs contain no secret. The HTTP
  Gateway makes a run's model calls with the provider keys; the classifier
  calls its provider directly. The VM's environment file holds provider keys,
  and its services share it ([Managed services](#managed-services)).
- **Untrusted text.** Task descriptions, review findings and CI output are
  untrusted. Prompt templates put them between markers and tell the model to
  treat them as data (`src/meta_harness/run_service/prompts/`). The HTTP
  Gateway's guardrails are off, as its `config/models.json` ships.
- **Audit.** The service that receives an action records it as an event, with
  its actor: task launches, review and fix runs, verdicts, merges, cancels and
  configuration changes.

## Deployment

The meta-harness runs in one Google Cloud project, named only in the
git-ignored `deploy/environment.json`. CI reads the same settings from the
`MH_ENVIRONMENT` secret and masks what identifies the deployment.
`deploy/README.md` covers setup, pausing, backup and restore.

An operator sets up the project with billing, and a GitHub App for each repo
owner, with its key in Secret Manager. The operator also sets up branch
protection with required checks on each repo, and a spend limit on each of the
gateway's model provider keys.

**Versions**

- CI fails a pull request that changes a version. `VERSION` holds a base.
  `pyproject.toml`, `src/meta_harness/__init__.py`, `console/package.json` and
  the lock files hold it too, and change only with it.
- `src/meta_harness/versioning.py` bumps that base once for each commit on
  main's first-parent line since `VERSION` last changed. A feature is a minor
  bump, a fix is a patch, and a change that ships nothing is none.
- A commit's `Version: fix|feature|none` line sets its kind. The run service
  writes it when merging a task. Otherwise the subject's prefix does: `feat`,
  `fix`, or `chore`, `docs`, `test` or `ci` for none. The default is a fix.
- A pull request can change `versioning.py`. So the workflow runs it with no
  Google Cloud identity, no secret and a read-only token, and the VM runs it as
  `mh`. Both accept only a version as its answer.
- The edge and the VM's services get `MH_VERSION`. A deploy that passes its
  smoke task becomes the GitHub release `v<version>`.

### The VM and its deploys

The control plane runs on one Compute Engine VM, and the console's edge on
Cloud Run. `deploy/terraform` declares both in two stacks, with state in Cloud
Storage:

- **platform**: the network, fixed VM address, data disk and snapshots,
  identities and roles, secret containers, Artifact Registry, Hosting sites,
  billing dataset and console access list.
- **release**: the VM at one commit, the edge built from it, and what each
  Hosting site serves.

**Deploys.** A merge to main deploys both stacks (`.github/workflows/deploy.yml`),
unless only `docs/`, `README.md` and `AGENTS.md` changed since the commit
production runs (`deploy/production_needs.py`).

- The VM and edge must run that commit, its deploy must have passed, and no
  later one may have failed. When any of this is in doubt, the merge deploys.
  A deploy started by hand always runs.
- When a documentation merge deploys earlier code, it waits for main's checks.
  A task whose deploy was skipped ends, and does not say its change is live.

- A deploy needs main's five checks (`REQUIRED` in `deploy/tested_already.py`).
  It doesn't wait if they passed on the pull request's last commit and the
  merged tree is the same. A check skipped there counts as passed, because only
  `deploy/checks_scope.py` skips one. Otherwise it waits for the checks on the
  merged commit. Main runs every check on every commit.
- If one fails, nothing on Google Cloud changes. The deploy opens an issue
  that names each failed check and links its run.
- One deploy runs at a time, and a newer merge replaces a queued one. A deploy
  waiting for checks stops if main has a newer commit, and the newer one deploys both. Once
  a deploy starts changing things, it finishes.
- The merged pull request's task waits for the deploy, and a failure becomes
  its fix run ([Review loop](#review-loop)). A failed deploy also opens an
  issue labeled `meta-harness:operations`.

A deploy then:

1. Plans the platform stack, and applies a change only if the guard allows it.
2. Builds and pushes the edge image, tagged with the commit.
3. Applies the release stack, which reads the platform's outputs. One pull
   request can add an output and use it. A new role the deploy needs must merge
   in an earlier pull request.
4. Updates the VM and waits for its guest attribute to report the commit.
5. Runs the smoke task, then publishes the release.

**Smoke task.** Tests use fakes, so only `src/meta_harness/smoke.py` shows that
the deployment runs tasks.

- One task goes through the Task API, the scheduler, a sandbox and the real
  gateway. It uses a scratch repo and the first candidate of the router's first
  tier, with a $0.25 spend limit.
- Only a service creates a `smoke` task. It starts no matter how many tasks are running,
  opens no pull request, gets no review and never holds for budget.
  `GET /v1/tasks` lists it only with `smoke=true`.
- It must end `closed` within ten minutes and gets one retry. A second failure
  fails the deploy. It is skipped while the kill switch is on or the scheduler
  drains.

**Platform guard.** `deploy/platform_guard.py` refuses a plan that:

- deletes or replaces anything except an IAM member or a firewall rule. This
  protects the data disk, snapshots, network, identities, sign-in, secrets,
  images, Hosting sites, APIs and the billing dataset;
- removes or replaces the deploy account's grants for sign-in or Terraform
  state;
- creates or updates a `*_iam_policy` or `*_iam_binding`;
- changes an `attribute_condition`.

Other new resources and updates in place apply. A refusal fails the deploy
before anything changes, and the run names the resources. `make platform`
applies a refused plan by hand. A failed platform apply has no rollback;
the next merge has to fix it.

**Deploy access.** The workflow signs in as `mh-deploy-sa` through workload
identity federation, which accepts only this repo's main branch. GitHub holds
no Google Cloud key. A pull request's code never runs with cloud access, so
nobody sees its plan before it merges. The account can grant itself any role in
the project. Its protections are the checks, review on another model, the
guard, and the extra gate on `.github/`, `deploy/` and `versioning.py`
([Review loop](#review-loop)).

**Update in place.** A normal release apply changes only the VM's metadata.
Over IAP SSH with OS Login, the workflow then runs the startup script inside
`systemd-run`, so a dropped connection can't stop it. That runs
`deploy/vm/boot.sh` in update mode:

- Postgres and Temporal keep running, and `mh migrate` runs beside the
  services. An update never restarts `mh-migrate`: every API service requires
  that unit and would stop with it.
- Sandbox images are rebuilt, and the egress proxy and HTTP Gateway restart,
  only when they changed. Restarting either one drops sandboxes' model calls.
- Control-plane services restart one at a time, each healthy before the next:
  active, and answering `/health` if it serves HTTP. API services give open
  requests five seconds, and systemd ends a service still running after fifteen.
- Sandboxes keep running. A run activity that ends with `WorkerShutdown` isn't
  a failed run: it runs again for the same run and re-attaches to its container.
- The edge retries only refused connections, for up to 20 seconds. The service
  never saw those requests, so resending a change is safe.

**Compatibility**

- Old and new code run side by side, so a migration only adds. A new column is
  nullable or has a default. A column, table or event field is removed in a
  later pull request, once no running code reads it.
- A merged event type's schema never changes. A new version is registered
  beside it (`tests/events/registered_schemas.json`).
- The restarted worker replays every running workflow. If its history no
  longer matches the code, Temporal retries the workflow task without end.
- A change to which activities, timers, signals or child workflows a workflow
  runs, or their order, goes behind `workflow.patched("<change-id>")`. A later
  pull request uses `workflow.deprecate_patch` to remove the old branch, once
  no workflow from before the change is running.
- `tests/run_service/test_replay.py` replays the RunTask histories in
  `tests/run_service/histories` on each pull request that runs the Python
  tests. Record a history of each new path and keep the old ones.

**Rollback.** If any update step fails after `boot.sh` sets its rollback trap,
`rollback` in `deploy/vm/services.sh` runs. A service that isn't healthy within
60 seconds counts as a failure.

- It restores the previous meta-harness and HTTP Gateway commits, dependencies
  and units. It restarts what the update restarted, one unit at a time, with
  the same health checks. The previous code runs against the new schema.
- The guest attribute reads `ok <commit>` or `failed <commit>`, then
  `: rolled back to <previous>` or `: rollback failed, a service is down`. Any
  rollback fails the deploy.
- A full boot has no rollback. After a rollback, the VM's metadata still names
  the failed commit, so a reboot before a fix deploys boots that commit.

**Replacing the VM.** A new boot image or disk definition replaces the VM. A
new machine type stops it, resizes it and starts it. Both take the control
plane down and interrupt running sandboxes.

- `deploy/vm/drain.sh on` first stops new tasks. The deploy waits until none is
  `running`, for up to the longest profile's `max_minutes` plus ten. Then it
  applies anyway and names the interrupted tasks in the run's summary. If it
  can't reach the VM to drain it, it applies without draining.
- The VM then boots by itself, as a new one does, with no SSH update. The boot
  mounts the data disk, starts everything and ends the drain.

`make deploy` runs the workflow by hand, and `make deploy-status` reads the
guest attribute.

### Compute

| Component | Where it runs |
|---|---|
| Edge | Cloud Run (`deploy/edge.Dockerfile`). It serves the console and routes `/v1` ([REST API](#rest-api)). |
| Task service, planner, event service, scheduler | The VM, as `mh-svc` (`deploy/vm/units`). |
| HTTP Gateway | The VM, as `mh-svc`. It uses its own `config/models.json` and writes to `/var/lib/meta-harness/gateway`. |
| Worker, image build, egress proxy, Temporal, migrations | The VM, as `mh`. |
| Per-run sandboxes | Docker containers on the VM, with files in `/var/lib/meta-harness/runs`. |

- Docker access is control of the VM. `mh` is in the `docker` group. `mh-svc`
  must stay out, and `boot.sh` stops if it's in.
- `mh-svc` is in the `mh` group. It can read the environment file, repo
  registry, GitHub App keys and run directories, and write none of them.
- The VM is an `e2-standard-32` with 128 GB. `MH_MAX_SANDBOXES` is 12 and caps
  the task policy's `max_parallel`. Each run gets up to 6 GB for its sandbox
  and 2 GB for its database. 16 GB must be left for the rest, and
  `tests/test_deploy.py` checks that sum.
- The gateway has the provider keys, and this repo's checks don't cover its
  code. So it runs only the full SHA in `deploy/vm/gateway.ref`, never a branch.
  An invalid SHA stops a boot or rolls back an update.
- Only the worker loads the meta-harness's `config/models.json`. The gateway
  refuses the `harness` candidates in it.

### Managed services

| Service | Use |
|---|---|
| Firebase Hosting | Serves the edge at `https://<console_next_site>.web.app`. Every earlier address redirects there with a 301, keeping the path and query. |
| Artifact Registry | Edge images, tagged with their commits. |
| Secret Manager | The deployment's secrets and users' model provider keys. |
| Cloud Logging | Logs from the VM and the edge. |
| BigQuery | The Google Cloud billing export, which the cost service reads. |

Postgres (a Docker container), Temporal (a single-process development server)
and Redis run on the VM. Redis holds run grants and per-run spend counters. If
either is lost, the gateway fails closed: it rejects turns for any run it can't
verify or meter. Scheduler locks and the kill switch are Postgres rows.

**Backups.** Postgres, Temporal and run workspaces have one copy, on the data
disk. A daily snapshot is kept for 14 days and outlives the disk.
`make gcp-backup` copies the database outside the project.

**Secrets**

- Operators add secret values with `gcloud secrets versions add`, and Terraform
  never sees those. The platform stack generates any secret the system can make
  itself, such as the session key. Only the state bucket's readers can read
  that key in Terraform state.
- The VM can read every secret except `MH_SESSION_KEY`, so its code can't forge
  a console session. The edge reads only that key and `MH_SERVICE_KEY`. The
  VM's Secret Manager admin role covers only users' keys, with the prefix
  `aiapi-`.
- Each boot and update writes `/etc/meta-harness/env`, the repo registry and
  GitHub App keys, owned by root and readable by the `mh` group. Reads are
  retried. A boot stops, or an update rolls back, if a required secret is
  missing, empty or unreadable, or an existing optional one is unreadable.

### Network

- The VM has no public address and reaches the internet through Cloud NAT.
  Google Cloud firewall rules allow SSH only through Identity-Aware Proxy, and
  ports 8301-8304 only from the edge's subnet. No rule opens the gateway's
  port, 8080. Operators use SSH only to read logs.
- The edge reaches the VM over Direct VPC egress. Firebase Hosting calls the
  edge without credentials, so Cloud Run accepts public requests. The edge's
  Google sign-in and access check protect the console API
  ([REST API](#rest-api)).
- `src/meta_harness/edge/app.py` serves the console page with
  `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: strict-origin-when-cross-origin` and
  `Cache-Control: no-cache`. Google's sign-in button needs the origin.
- The enforced `content_policy` allows only the console's files, Google
  sign-in, the Inter font, the event stream, inline styles, and `data:` or
  `blob:` assets. It doesn't allow inline scripts.
- Each run has its own internal Docker network with no route out. The sandbox
  can leave it only through the egress proxy, which refuses anything not in
  `EGRESS_ALLOW` (`samples/temporal-run-task/Makefile`). The list covers the
  gateway, GitHub code downloads, package registries and Temporal's download
  host. It leaves out `api.github.com`, `gist.github.com` and
  `uploads.github.com`.
- The worker reaches harness servers through the proxy's control listener,
  published only on `127.0.0.1`. Sandboxes can't reach it.
- The gateway and API services listen on every interface, and a sandbox's
  network gateway is the VM. `deploy/vm/host-firewall.sh`, run at each boot and
  update, blocks new connections from sandboxes to ports 8080 and 8301-8304.
  The egress proxy can still reach the gateway. `make egress-check` tests the
  sandbox network rules.

### Observability

- The Ops Agent, major version 2 (`deploy/vm/ops-agent.yaml`), sends the
  systemd journal to Cloud Logging as `mh_journald`. If it fails to install,
  logs stay in the journal and nothing stops.
- Services log through `src/meta_harness/logs.py`, which gives each line its
  journal priority. Without it, Cloud Logging records every line as INFO.
- Failures are logged as warnings or errors, naming `task <id> run <run id>`
  for a run. A task that ends `failed` is logged as an error.
- Admins read logs on the Logs page (`GET /v1/admin/logs`).

### Local development

- `make up` starts Postgres (Docker Compose) and Temporal. `make serve` starts
  the API services and local edge.
- In `samples/temporal-run-task`, `make up` starts Redis, the HTTP Gateway, the
  egress proxy and a worker. It uses the deployment's Docker executor and egress
  rules, but not the VM's host firewall.
- `make e2e` there is the zero-cost end-to-end check: whole tasks against a
  fake gateway, with no model calls.
- `make image-checks` there runs this repo's checks through pi's bash tool in
  the sandbox image, with the egress proxy, a database and the fake gateway.
  CI's one required check needs all three parallel parts (`IMAGE_CHECKS`). If a
  check fails only here, fix the image or sandbox; don't weaken the check.
- The deploy needs both. `deploy/checks_scope.py` says which pull requests
  skip them.
