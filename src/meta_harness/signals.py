"""What each change in Muxxy tells, in one table: the change, its events, what Muxxy does next and who hears of it.

A part of Muxxy that acts on a change says so in the one place for its kind: a page in `CHANGES` (events/types.py), a
pass in the `on` of its `passes.on` or `passes.every`, a person in `planner/needs.py`, `informs.BUILDERS` or
`notices.KINDS`. Those are spread over the code, so `table` reads them and writes one map. `ROWS` holds only what no
declaration says: a change in words, what a pass does about it, and whose need it is.

The design document holds the table between two marker lines (docs/technical-design.md, "What each change tells"),
and tests/test_signals.py fails when it differs from what this builds. To write it again:

    uv run python -m meta_harness.signals

An event that only changes what a page shows needs no row unless the row explains who sees the change.
"""

import ast
import importlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from meta_harness import errors
from meta_harness.events import announced
from meta_harness.events.types import CHANGES
from meta_harness.health import event_checks
from meta_harness.planner import former_devs, informs, notices

SRC = Path(__file__).resolve().parent
DOCUMENT = SRC.parents[1] / "docs" / "technical-design.md"
# The lines the table stands between in the document.
BEGINS = "<!-- signals.table() begins: write it again with `uv run python -m meta_harness.signals` -->"
ENDS = "<!-- signals.table() ends -->"

GOAL_TURN, TASK_MANAGER = "sweep", "supervisor"
SIGN_IN, LABEL_WATCH, VM_SIZE = "tracker sign-in check", "label watch", "VM size plan"
ADMISSION, SERVER_LOOK = "admission", "server look"
BRIEF = "health brief"
BRIEF_TELLS = "tells every console when the count of Muxxy's problems, or how far a fix is, changed"
# How the table names the passes a reader knows by another name.
CALLED = {
    **{name: f"the {called}" for name, called in event_checks.NAMES.items()},
    former_devs.NAME: "the pass for former Muxxy devs",
    "milestones": "the milestones pass",
    "shipped version": "the shipped version pass",
    "user activity": "the user activity pass",
    ADMISSION: "the scheduler",
    SERVER_LOOK: "the look at the servers",
    BRIEF: "the health brief",
}


class NotMapped(errors.Fault):
    """The table cannot be built: a declaration and `ROWS` disagree."""


@dataclass(frozen=True)
class Pass:
    """A pass as the code declares it: its name, the event types that wake it, or why none can, and whether it runs on
    a timer (`passes.every`) or only when something wakes it (`passes.on`)."""

    name: str
    on: tuple[str, ...]
    why: str
    timer: bool = True


@dataclass(frozen=True)
class Row:
    """One change. then: what each pass does about it, by the pass's name; the table says whether an event wakes the
    pass or its timer finds the change. also: what else follows. owes: who may owe something once it happens, which
    the row's events must change (`needs` in CHANGES)."""

    what: str
    events: tuple[str, ...]
    then: Mapping[str, str] = field(default_factory=dict)
    also: str = ""
    owes: str = ""


def _announcing(*columns: str) -> tuple[str, ...]:
    """The events that announce a change to these fields of an issue's link, in the order they are declared."""
    found = [event for f in announced.FIELDS if f.table == announced.LINK and f.column in columns for event in f.events]
    return tuple(dict.fromkeys(found))


OWNER = "The goal's owner"

ROWS = (
    Row("A goal starts", ("goal_created",)),
    Row("A document review ends", ("document_review_finished",)),
    Row(
        "A task is created, routed or restarted",
        ("task_created", "task_routed", "task_restarted"),
        {ADMISSION: "starts the new task, or says what it waits for"},
    ),
    Row("A run, an attempt or a writing check ends", ("run_finished", "attempt_finished", "writing_checked")),
    Row(
        "Muxxy creates a pull request, links one to a task or starts its checks again",
        ("pull_request_created", "pull_request_opened", "pull_request_checks_restarted"),
        {ADMISSION: "keeps the files of the pull request from other tasks"},
    ),
    Row("A user is invited", ("user_invited",)),
    Row("User activity changes", ("user_activity_changed",), also="The sysadmin's Overview reads the counts again"),
    Row(
        "A task changes status",
        ("task_status_changed",),
        {
            GOAL_TURN: "closes a closed task's issue, queues the tasks that waited on it and meets a goal with nothing left",
            TASK_MANAGER: "gives a failed task its next step",
            ADMISSION: "starts a queued task, and those that waited for what an ended one held",
        },
        owes=OWNER,
    ),
    Row(
        "The Task Manager starts a task again whose run was lost",
        ("task_recovered",),
        {ADMISSION: "starts the task again"},
    ),
    Row(
        "A person cancels a running task, writes to it or answers what it asked",
        (
            "task_cancel_requested",
            "operator_message",
            "attempt_chosen",
            "budget_decision",
            "finding_dismissed",
            "review_proceeded",
            "operator_review_claimed",
            "operator_review_released",
            "operator_review_submitted",
            "workflow_change_approved",
        ),
        {ADMISSION: "hands it to the task's run"},
    ),
    Row(
        "A task's run asks for a task sandbox",
        ("sandbox_slot_asked",),
        {ADMISSION: "gives it one on the server with the most room, or keeps its turn"},
    ),
    Row(
        "A task sandbox ends, or a server has room again",
        ("sandbox_slot_freed",),
        {ADMISSION: "gives the place to the run or task that waited longest"},
    ),
    Row(
        "How many task sandboxes run or are waited for changes",
        ("sandboxes_changed",),
        {
            SERVER_LOOK: "reads each server's disk, and asks each added one what it still holds",
            VM_SIZE: "checks whether the work needs more or fewer servers",
        },
    ),
    Row(
        "A run that ended gives back what it set aside of its goal's budget",
        ("goal_grant_returned",),
        {ADMISSION: "starts the goal's tasks that waited for it"},
    ),
    Row("The Task Manager decides who has a task", ("task_standing",), owes=OWNER),
    Row("A task stops, with no step left that Muxxy takes by itself", ("task_stopped",)),
    Row(
        "A person presses a step on a stopped task, its issue is being split, or its error is fixed",
        announced.NOTED,
        {TASK_MANAGER: "looks at the task again"},
        owes=OWNER,
    ),
    Row(
        "A pull request merges or closes",
        ("pull_request_merged", "pull_request_closed"),
        {
            GOAL_TURN: "files the follow-ups of a merge",
            TASK_MANAGER: "looks at the task, and at those that waited on the merge",
            "milestones": "adds the owner's notice when it is their first merge",
        },
        owes=OWNER,
    ),
    Row(
        "The checks of a merge commit end",
        ("merge_checks",),
        {
            "shipped version": "looks for the release the merge shipped in, and again every five minutes until it "
            "finds one or a day has passed"
        },
    ),
    Row(
        "The checks of a base branch ran",
        ("base_check_ran",),
        {
            GOAL_TURN: "files the fix for a branch that fails, or removes one no longer needed",
            TASK_MANAGER: "moves the tasks that waited on the branch",
        },
    ),
    Row(
        "An issue joins or leaves a goal, closes or reopens",
        _announcing("state", "dropped", "goal_id"),
        {
            GOAL_TURN: "takes in a new issue, frees the issues and tasks that waited on it and meets a goal with nothing left",
            TASK_MANAGER: "looks at the issue's task, and at those that waited on the issue",
        },
        owes=OWNER,
    ),
    Row(
        "An issue is held, or its hold ends",
        _announcing("held_kind", "held_cause"),
        {GOAL_TURN: "goes on with the issue and frees the issues that waited on it"},
        owes=OWNER,
    ),
    Row(
        "An issue is split into parts, or its split is undone",
        ("issue_split", "issue_split_undone"),
        {TASK_MANAGER: "looks at the issue's stopped task"},
        owes=OWNER,
    ),
    Row(
        "A goal changes or is met",
        ("goal_changed", "goal_met"),
        {
            GOAL_TURN: "starts a goal that waited on it",
            TASK_MANAGER: "holds or moves its tasks",
            ADMISSION: "starts or holds its queued tasks",
            "milestones": "adds the owner's notice when it is their first goal met",
        },
        owes=OWNER,
    ),
    Row(
        "A goal starts or stops watching a label",
        ("goal_watch_set",),
        {LABEL_WATCH: "looks for the label's new issues"},
        owes=OWNER,
    ),
    Row(
        "A plan is written, reviewed or approved",
        ("plan_updated", "plan_review_finished", "plan_approved"),
        also="An approval makes the plan's tasks in the same request",
        owes=OWNER,
    ),
    Row(
        "A change to Muxxy waits for approval, is approved or is sent back",
        ("approval_waits", "approval_given", "approval_sent_back"),
        also="An answer moves the change in the same request",
        owes="Whoever may approve it, or its author once it is sent back",
    ),
    Row(
        "A sysadmin saves the configuration",
        ("config_changed",),
        {
            SIGN_IN: "tries Muxxy's sign-in to each issue tracker, when the save was of the trackers",
            LABEL_WATCH: "looks for new issues at the pace now set",
            TASK_MANAGER: "decides each open task by what was saved",
            ADMISSION: "starts as many tasks as the settings now allow",
            VM_SIZE: "checks whether the work needs more or fewer servers",
        },
    ),
    Row(
        "A service reports the settings it uses",
        ("settings_checked",),
        {"health permissions": "checks which settings still need a change"},
    ),
    Row(
        "The gateway's model list changes",
        ("model_catalog_changed",),
        also="The planner checks the models in use against the new list",
    ),
    Row(
        "A provider plans to withdraw a model in use, the date passes or the provider withdraws it",
        ("model_standing_changed",),
        owes="Every sysadmin once the model stops working or has 30 days or fewer left",
    ),
    Row(
        "The kill switch goes on or off, or a deploy ends",
        ("kill_switch_changed",),
        {
            TASK_MANAGER: "looks at each open task again",
            ADMISSION: "stops the running tasks, or starts queued ones again",
        },
    ),
    Row(
        "A user's role changes, or their access ends",
        ("user_role_changed", "user_deprovisioned"),
        {
            former_devs.NAME: "ends what a former dev has open on Muxxy's own repo",
            TASK_MANAGER: "looks at the stopped tasks that wait for the user's new role",
        },
    ),
    Row(
        "A user adds or removes a key or a GitHub connection",
        ("user_key_set", "user_key_removed", "github_connected", "github_disconnected"),
        {TASK_MANAGER: "looks at the stopped tasks that wait for the user's key or connection"},
        owes="The user",
    ),
    Row("A user signs in for the first time", ("user_first_sign_in",)),
    Row("A Muxxy dev's trust level changes", ("trust_level_changed",), owes="The dev"),
    Row(
        "A system outside Muxxy goes down or comes back",
        ("outside_observed",),
        {
            TASK_MANAGER: "goes on with the tasks that waited on the system",
            ADMISSION: "holds queued tasks while a system they need is down, and starts them once it is back",
            SERVER_LOOK: "records whether task sandboxes start on the main server",
        },
    ),
    Row(
        "Muxxy logs an error or a warning",
        ("service_problem",),
        {"health reports": "reads the log, then reads it again once the newest events have settled"},
        also="System health keeps it as a problem at its next look",
        owes="Every sysadmin when the problem needs a decision",
    ),
    Row("System health files an issue", ("health_issue_filed",), {BRIEF: BRIEF_TELLS}),
    Row(
        "A deploy starts or ends",
        ("deploy_window",),
        also="System health keeps the deploy at its next look",
    ),
    Row(
        "What System health knows changes",
        ("health_evidence_changed",),
        {
            "health decisions": "reassesses the next step, and looks again when a time it waits for comes",
            "health release check": "confirms which fixes a new release still contains",
        },
    ),
    Row(
        "A problem changes or its code check finishes",
        ("health_problem_changed", "health_problem_checked"),
        {
            "health decisions": "reassesses the next step",
            "health permissions": "asks GitHub for the App's permissions while a missing one is open",
            ADMISSION: "starts a repair that System health now lets start",
            BRIEF: BRIEF_TELLS,
        },
    ),
    Row(
        "A fault blocks a task or the task can continue",
        ("task_impact_changed",),
        {"health task impact": "asks the task service which tasks are still blocked"},
    ),
    Row(
        "A server stops or is removed, and a run on it starts again on another",
        ("run_moved",),
        also="What the run left there is removed once the server answers again",
    ),
    Row(
        "Servers are added or removed",
        ("machine_size_changed",),
        {SERVER_LOOK: "records the main server's machine type"},
        owes="Every sysadmin",
    ),
    Row(
        "How many servers the work needs changes, or what adding or removing them waits for",
        ("vm_size_planned",),
        {VM_SIZE: "looks again while a deploy adds or removes servers"},
        owes="Every sysadmin when they have to decide",
    ),
    Row(
        "A server starts, stops answering, is ready again or is gone",
        ("server_state_changed",),
        {
            VM_SIZE: "records a server that is ready or gone, and asks for another in the place of one that stays down",
            ADMISSION: "starts runs on a server that is ready, and those a stopped one held on another",
            SERVER_LOOK: "asks a new server whether it is ready",
        },
    ),
)

# Who an Inbox item tells (informs.BUILDERS), when that is not simply every sysadmin.
INBOX = {
    "health_issue_filed": "Every sysadmin, in the Inbox, when nobody asked for the issue",
    "task_stopped": "Every sysadmin but the goal's owner, in the Inbox",
    "machine_size_changed": "Every sysadmin, in the Inbox, when Muxxy added or removed a server by itself",
}
# Who a notice tells and when, by its kind (notices.KINDS).
NOTICES = {
    notices.FIRST_MERGE: "The goal's owner, once, for their first merged pull request",
    notices.FIRST_GOAL_MET: "The goal's owner, once, for their first goal met",
    notices.TRUSTED: "The dev, once, when they are first trusted",
    notices.GOAL_STOPPED: "The goal's owner, when a sysadmin stopped it",
    notices.MODELS_REPLACED: "Each person with a goal underway that ran on a model the save replaced",
}


def _value(node: ast.expr, module: str) -> Any:
    """What an argument of a pass's declaration says: a literal, or a name the module it is in holds. An event type
    given with a test of its events (`passes.On`) says the type."""
    if isinstance(node, ast.Tuple):
        return tuple(_value(item, module) for item in node.elts)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return getattr(importlib.import_module(module), node.id)
    if isinstance(node, ast.Attribute):
        return getattr(_value(node.value, module), node.attr)
    if isinstance(node, ast.Call) and ast.unparse(node.func) == "passes.On":
        return _value(node.args[0], module)
    raise NotMapped(f"{module} declares a pass with {ast.unparse(node)}: name its events as words or as a constant")


def passes_declared(src: Path = SRC) -> dict[str, Pass]:
    """Every pass the services start, by its name, read from its `passes.every` or `passes.on`: each starts inside its
    service, so only the source says them all."""
    found = {}
    for path in sorted(src.rglob("*.py")):
        module = ".".join(("meta_harness", *path.relative_to(src).with_suffix("").parts))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and (call := ast.unparse(node.func)) in ("passes.every", "passes.on"):
                given = {k.arg: _value(k.value, module) for k in node.keywords if k.arg in ("on", "why")}
                name = _value(node.args[0], module)
                timer = call == "passes.every"
                found[name] = Pass(name, tuple(given.get("on", ())), given.get("why", ""), timer)
    return found


def unmapped(declared: Iterable[Pass]) -> list[str]:
    """What the code declares and no row says: an event that wakes a pass, tells a person or announces a change, and a
    kind of notice with no words. Also a row that says what a pass does about a change it never hears of."""
    declared = list(declared)
    started = {one.name for one in declared}
    named = {event: f"wakes the {one.name} pass" for one in declared for event in one.on}
    named |= {event: f"announces {f.table}.{f.column}" for f in announced.FIELDS for event in f.events}
    named |= dict.fromkeys(informs.BUILDERS, "tells every sysadmin")
    named |= {kind.event: f"brings the {name} notice" for name, kind in notices.KINDS.items()}
    known = {event for row in ROWS for event in row.events}
    missing = [f"{event}, which {why}, is in no row of ROWS" for event, why in named.items() if event not in known]
    missing += [f"the {kind} notice has no words in NOTICES" for kind in notices.KINDS if kind not in NOTICES]
    missing += [
        f"{row.what}: the {one.name} pass has no timer, and none of the row's events wakes it"
        for row in ROWS
        for one in declared
        if one.name in row.then and not one.timer and not set(one.on) & set(row.events)
    ]
    acting = {name for row in ROWS for name in row.then}
    return missing + [f"ROWS names the {name} pass, which no service starts" for name in sorted(acting - started)]


def _sentence(text: str) -> str:
    return f"{text[0].upper()}{text[1:]}."


def _follows(row: Row, declared: Iterable[Pass]) -> str:
    """What Muxxy does about a change: each pass that acts on it, and whether an event of the row wakes the pass or
    its timer finds the change, then what else follows."""
    woken, timed = [], []
    order = list(row.then)
    for one in sorted(declared, key=lambda one: order.index(one.name) if one.name in order else len(order)):
        heard = [event for event in row.events if event in one.on]
        if not heard and one.name not in row.then:
            continue
        does = f"{CALLED.get(one.name, f'the {one.name}')} {row.then.get(one.name, 'looks again')}"
        if not heard:
            timed.append(f"at its next timer turn, {does}")
        else:
            woken.append(does if len(heard) == len(row.events) else f"on {_codes(heard)}, {does}")
    return " ".join(_sentence(text) for text in (*woken, *timed, row.also) if text) or "Nothing."


def _told(row: Row) -> str:
    """Who hears of a change: whoever may owe something, then the Inbox, then a notice."""
    said = []
    if row.owes:
        if not any("needs" in CHANGES[event] for event in row.events):
            raise NotMapped(f"{row.what}: someone owes something, and none of its events changes the needs (CHANGES)")
        said.append(f"{row.owes}, in Needs you")
    said += [INBOX.get(event, "Every sysadmin, in the Inbox") for event in row.events if event in informs.BUILDERS]
    said += [NOTICES[name] for name, kind in notices.KINDS.items() if kind.event in row.events]
    return " ".join(_sentence(text) for text in said) or "Nobody."


def _codes(names: Iterable[str]) -> str:
    return ", ".join(f"`{name}`" for name in names)


def table() -> str:
    """The table of changes, in Markdown. Raises NotMapped when something the code declares is in no row."""
    declared = sorted(passes_declared().values(), key=lambda one: one.name)
    if missing := unmapped(declared):
        raise NotMapped("; ".join(missing))
    lines = ["| The change | Its events | What Muxxy does next | Who is told |", "|---|---|---|---|"]
    lines += [f"| {row.what} | {_codes(row.events)} | {_follows(row, declared)} | {_told(row)} |" for row in ROWS]
    timed = ", ".join(CALLED.get(one.name, one.name) for one in declared if not one.on)
    woken = ", ".join(CALLED.get(one.name, one.name) for one in declared if not one.timer)
    lines.append(
        f"| Something changes outside Muxxy, or time passes | None | These passes run only when an event or a time in "
        f"their records wakes them: {woken}. Every other pass also has a timer. These have nothing else: {timed}. "
        f"| Whoever hears of the change it leads to. |"
    )
    return "\n".join(lines)


def placed(document: str, built: str) -> str:
    """The document with the table between its marker lines."""
    before, begins, rest = document.partition(BEGINS)
    _, ends, after = rest.partition(ENDS)
    if not begins or not ends:
        raise NotMapped(f"{DOCUMENT.name} lacks the lines the table stands between: {BEGINS} and {ENDS}")
    return f"{before}{BEGINS}\n\n{built}\n\n{ENDS}{after}"


if __name__ == "__main__":
    DOCUMENT.write_text(placed(DOCUMENT.read_text(encoding="utf-8"), table()), encoding="utf-8")
