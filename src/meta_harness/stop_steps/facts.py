"""What `decide` needs to know about a stopped task, and the one place that reads it.

Everything is read from what Muxxy has recorded: its database and its events. Nothing here asks GitHub, a tracker or a
provider, so a page or a route may ask. Each kind of fact is read apart. One that cannot be read is named in
`Facts.unread`, and never guessed.
"""

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from meta_harness.stop_steps import conditions, steps, stops, table
from meta_harness.stop_steps.stops import Stop, Story, Told

log = logging.getLogger("meta_harness.stop_steps")


@dataclass(frozen=True)
class Change:
    """The change a task needs merged first. waits: the open issues that make it. closed: each issue it waited for
    closed. looks: the planner still finds or files that issue. merged: something merged in the task's repo since the
    stop. way: the issue that nothing will close, when one is in the way, and way_task its own stopped task, "" when it
    has none with a step."""

    waits: tuple[str, ...] = ()
    closed: bool = False
    looks: bool = False
    merged: bool = False
    way: str = ""
    way_task: str = ""


@dataclass(frozen=True)
class Facts:
    """What was read of one stopped task. Each default is the plain case, with nothing in the way."""

    now: datetime
    status: str = "failed"
    # The kinds of fact that could not be read.
    unread: frozenset[str] = frozenset()

    # What ended a canceled task, and the step a person pressed on its newest stop.
    ended_by: str = ""
    press: str = ""
    # The stops on this condition since the task last got past it, the standing one last (stops.streak), and the runs
    # since that one, as a stop keeps them.
    streak: tuple[Stop, ...] = ()
    after: tuple[dict[str, Any], ...] = ()
    # Whether the task ever ran, and whether Muxxy still keeps the work of a canceled run.
    ran: bool = True
    work_kept: bool = True
    new_words: bool = False

    # Its goal: `none` for a task of none. asks: at Ask. merges: the goal merges by itself. left: the issue is another
    # goal's now, or no goal's, and holder names that goal.
    goal: str = "active"
    asks: bool = False
    merges: bool = False
    left: bool = False
    holder: str = ""
    # Whether the goal covers the task's next run, and whether its budget is the most a goal may spend.
    room: bool = True
    at_ceiling: bool = False

    # Its issue: open, in a goal that works on it.
    issue: bool = True
    set_aside: bool = False
    split: bool = False
    splitting: bool = False

    # Its pull request: open, merged, closed or "". muxxys: Muxxy opened it. review_passed: at its current commit.
    pull: str = ""
    muxxys: bool = True
    review_only: bool = False
    pushed: bool = False
    review_passed: bool = False
    findings_left: bool = False
    insecure: bool = False
    checks_passed: bool = False

    # The systems. down: those a run needs that are down. system_down: the one that stopped this task still is.
    switch: bool = False
    down: frozenset[str] = frozenset()
    system_down: bool = False

    # What the steps change.
    stronger: bool = False
    too_big: bool = False
    over_turns: bool = False
    limit_usd: str = ""
    more_usd: str = ""
    own_left: frozenset[str] = frozenset()
    has_key: bool = True
    has_github: bool = False
    muxxy_dev: bool = False
    limit_raised: bool = False
    disk_gb: int = 0
    change: Change = field(default_factory=Change)
    # The steps today's rules offer, for a stop that keeps them.
    today: tuple[str, ...] = ()


# The events read beside those `stops.read` reads.
_ALSO = ("security_reviewed", "task_routed")
# Today's moves by the names the table gives their steps, for a stop that keeps today's.
_MOVES = {
    "retry": steps.RUN_AGAIN,
    "retry_stronger": steps.STRONGER,
    "restart_checks": steps.RERUN_CHECK,
    "edit_issue": steps.EDIT_ISSUE,
    "open_goal": steps.OPEN_GOAL,
    "merge": steps.MERGE,
    "merge_as_is": steps.MERGE_AS_IS,
    "resolve_and_merge": steps.RESOLVE_AND_MERGE,
    "open_pull_request": steps.OPEN_PULL_REQUEST,
    "reopen_pull_request": steps.REOPEN_PULL_REQUEST,
    "start_over": steps.START_OVER,
    "add_model_key": steps.ADD_MODEL_KEY,
    "reconnect_github": steps.RECONNECT_GITHUB,
    "install_app": steps.INSTALL_APP,
    "open_egress_setting": steps.ALLOW_IN_SANDBOX,
}


def step_of_move(move: str, has_pull: bool = False) -> str:
    """The step that one of today's moves is, "" for one that is none, such as Cancel."""
    return steps.FIX_STRONGER if move == "retry_stronger" and has_pull else _MOVES.get(move, "")


@dataclass
class Known:
    """One task while it is read: its row, its story, and the stop that stands."""

    row: dict[str, Any]
    story: Story
    stop: Stop | None
    streak: list[Stop]
    model_read: str = ""
    # What the goal has spent and granted, by the goal's id, read once for every task of it.
    measured: dict[str, tuple[Decimal, int, Decimal]] = field(default_factory=dict)
    goal: dict[str, Any] | None = None

    @property
    def id(self) -> str:
        return str(self.row["id"])

    @property
    def newest(self) -> Stop:
        return self.story.stops[-1]

    def then(self) -> dict[str, Any]:
        """The task's row as it was at the stop that stands. A cancel took the reason away, and today's rules read it
        from the row."""
        from meta_harness.supervisor import failures

        if self.stop is None:
            return self.row
        return {
            **self.row,
            "status": self.stop.status,
            "status_reason": self.stop.reason,
            "reason_kind": self.stop.reason_kind,
            "reason_facts": self.stop.reason_facts,
            "status_changed_at": self.stop.at.isoformat(),
            "pr_url": self.stop.pr_url,
            failures.MODEL_READ: self.model_read,
        }

    @property
    def reads_as(self) -> str:
        return (self.stop.reads_as or "") if self.stop else ""


def read(
    tasks: Iterable[dict[str, Any]], events: Any, now: datetime | None = None
) -> dict[str, tuple[Stop | None, Facts]]:
    """The stop that stands and the facts, for each of these tasks that is stopped. tasks: their rows, as the Task API
    serves them. events: the event client. Every read is the deployment's own, except the name of another goal that has
    a task's issue, which is what whoever asks may know."""
    from meta_harness import db
    from meta_harness.work import Work

    now = now or datetime.now(UTC)
    rows = {str(task["id"]): task for task in tasks if task.get("status") in stops.STOPPED}
    if not rows:
        return {}
    holders = _part("goal", {}, lambda: _holders(rows.values()))
    with Work.for_deployment("what comes next for a stopped task").run():
        with db.session(autocommit=True) as conn:
            told = _part("stops", None, lambda: stops.read(conn, events.read, rows, also=_ALSO))
            stories = told[0]
            if stories is None:
                stories = stops.read(conn, _no_events, rows)
        found = {}
        measured: dict[str, tuple[Decimal, int, Decimal]] = {}
        for task_id, story in stories.items():
            task = known(rows[task_id], story, measured)
            facts = _facts(task, events, now, holders, unheard=bool(told[1]))
            found[task_id] = (task.stop, facts)
        return found


def _no_events(*_: Any, **__: Any) -> dict[str, Any]:
    return {"events": []}


def _part[T](name: str, otherwise: T, reads: Callable[[], T]) -> tuple[T, str]:
    """What one read gives, and "" when it did. When it fails: `otherwise`, and the name of what could not be read."""
    try:
        return reads(), ""
    except Exception as err:  # noqa: BLE001 - what is not read is named, and its steps are left out
        log.warning(
            "what comes next for a stopped task could not read its %s: %s", name, err, extra={"problem": "outside"}
        )
        return otherwise, name


def known(row: dict[str, Any], story: Story, measured: dict[str, tuple[Decimal, int, Decimal]]) -> Known:
    """The task with each failure read by the table as it is now, with what the model that reads failures found."""
    readings: dict[int, str] = {}
    found = []
    for index, stop in enumerate(story.stops):
        if stop.status == stops.CANCELED:
            found.append(stop)
            continue
        reads_as = table.reading(stop, row)
        if reads_as == table.UNREAD:
            readings[index] = _part("model", "", lambda stop=stop: _model_read(stop))[0]
            reads_as = table.reading(stop, row, readings[index])
        found.append(replace(stop, reads_as=reads_as))
    story = story._replace(stops=found)
    stands = stops.standing(*story)
    model_read = readings.get(found.index(stands), "") if stands else ""
    return Known(row, story, stands, stops.streak(*story), model_read, measured)


def _model_read(stop: Stop) -> str:
    from meta_harness import said
    from meta_harness.supervisor import ledger

    return ledger.finding(stop.task_id, ledger.DIAGNOSE, said.capped(str(stop.reason or ""))) or ""


def _holders(rows: Iterable[dict[str, Any]]) -> dict[str, str]:
    """The open goal that has each issue now, as whoever asks may name it."""
    from meta_harness import db, work
    from meta_harness.planner import store as goals

    refs = sorted({str(row["external_ref"]) for row in rows if row.get("external_ref")})
    with db.session(work.current(), autocommit=True) as conn:
        return {ref: goal or goals.ANOTHERS for ref, goal in goals.holders(conn, refs).items()}


def _facts(task: Known, events: Any, now: datetime, holders: tuple[dict[str, str], str], unheard: bool) -> Facts:
    """Every fact of one task. holders: as `_holders`, with the name of what it could not read. unheard: its events
    could not be read, so what only they say is unread."""
    newest = task.newest
    unread = {holders[1]} if holders[1] else set()
    if unheard:
        # Without events nothing says whether a run since got past the failure before a cancel.
        unread |= {"stops"} if newest.status == stops.CANCELED else {"reviews", "router", "room"}
    facts = Facts(
        now=now,
        status=newest.status,
        ended_by=newest.ended_by or "",
        press=newest.pressed_step or "",
        streak=tuple(task.streak),
        after=tuple(runs_after(task)),
        ran=bool(task.story.runs) or any(stop.runs for stop in task.story.stops),
        splitting=any(stop.splitting_id and stop.answered_at is None for stop in task.story.stops),
    )
    parts: tuple[tuple[str, Callable[[], dict[str, Any]]], ...] = (
        ("goal", lambda: _goal(task, holders[0])),
        ("issue", lambda: _issue(task)),
        ("pull", lambda: _pull(task)),
        ("reviews", lambda: _reviews(task)),
        ("switch", _switch),
        ("systems", lambda: _systems(task)),
        ("work", lambda: _work(task, now)),
        ("router", lambda: _models(task, events)),
        ("amount", lambda: _limits(task)),
        ("room", lambda: _room(task, events)),
        ("tries", lambda: _tries(task, events, now)),
        *_own_condition(task),
    )
    for name, reads in parts:
        found, missed = _part(name, {}, reads)
        unread |= {missed} if missed else set(found.pop("unread", ()))
        facts = replace(facts, **found)
    return replace(facts, unread=frozenset(unread))


def _own_condition(task: Known) -> tuple[tuple[str, Callable[[], dict[str, Any]]], ...]:
    """The reads that only the task's own condition needs."""
    if task.stop is None:
        return ()
    condition = table.condition_of(task.stop)
    reads: dict[str, tuple[str, Callable[[], dict[str, Any]]]] = {
        conditions.NO_MODEL_KEY: ("key", lambda: _key(task)),
        conditions.NO_GITHUB: ("github", lambda: _github(task)),
        conditions.NOT_A_MUXXY_DEV: ("dev", lambda: _dev(task)),
        conditions.CHECK_LIMIT_LOW: ("limit", lambda: _limit_raised(task)),
        conditions.DISK_FULL: ("disk", _disk),
        conditions.CHANGE_NOT_MERGED: ("change", lambda: _change(task)),
        conditions.HELD: ("today", lambda: _today(task)),
    }
    if task.reads_as == table.UNREAD:
        return (("key", lambda: _key(task)),)
    return (reads[condition],) if condition in reads else ()


def runs_after(task: Known) -> list[dict[str, Any]]:
    """The runs since the stop that stands, for a task canceled since: as the cancel kept them, else as their records
    say."""
    if task.stop is None:
        return []
    later = task.story.stops[task.story.stops.index(task.stop) + 1 :]
    kept = [run for stop in later for run in stop.runs]
    ended = {run["id"] for run in task.stop.runs}
    since = [run for run in task.story.runs if run.ended_at > task.stop.at and run.id not in ended]
    return kept or ([{"id": run.id, "turns": run.turns} for run in since] if later else [])


# The goal and the issue.


def _goal(task: Known, holders: dict[str, str]) -> dict[str, Any]:
    from meta_harness import db
    from meta_harness.planner import membership
    from meta_harness.planner import store as goals

    if not task.row.get("goal_id"):
        return {"goal": "none"}
    with db.session(autocommit=True) as conn:
        task.goal = goals.get(conn, str(task.row["goal_id"]))
    left = task.id in membership.gone([task.row])
    return {
        "goal": str(task.goal["status"]),
        "asks": goals.autonomy_of(task.goal) == "ask",
        "merges": bool(task.goal.get("auto_merge")),
        "left": left,
        "holder": holders.get(str(task.row.get("external_ref") or ""), "") if left else "",
    }


def _issue(task: Known) -> dict[str, Any]:
    from meta_harness import db
    from meta_harness.planner import splits
    from meta_harness.planner import store as goals

    ref = str(task.row.get("external_ref") or "")
    link = None
    if ref:
        with db.session(autocommit=True) as conn:
            link = goals.link(conn, ref)
    if link is None:
        return {"issue": False}
    aside = bool(link.get("set_aside"))
    works = task.goal is not None and (task.goal["status"] in goals.OPEN_GOAL_STATUSES or aside)
    return {
        "issue": works and link.get("state") != "closed" and not link.get("dropped"),
        "set_aside": aside,
        "split": splits.is_replaced(link),
    }


# The pull request.


def _pull(task: Known) -> dict[str, Any]:
    from meta_harness import db
    from meta_harness.planner import store as goals
    from meta_harness.tasks import kinds

    url = task.newest.pr_url
    found = {"muxxys": not kinds.adopted(task.row), "review_only": kinds.of(task.row) == kinds.PULL_REQUEST_REVIEW}
    if not url:
        return found
    held = {task.id: url}
    with db.session(autocommit=True) as conn:
        merged = goals.merged_pull_requests(conn, held)
        ended = goals.ended_pull_requests(conn, held)
    closed = bool(ended) or task.newest.ended_by == stops.PULL_REQUEST
    return found | {"pull": "merged" if merged else "closed" if closed else "open"}


def _reviews(task: Known) -> dict[str, Any]:
    """What the pull request's reviews and checks came to at its current commit, from its events, and what the task's row
    says changed since the stop: its pull request's work, or the issue's words it was made again from. What the tracker
    says now is in no record."""
    from meta_harness import db

    newest, stop = task.newest, task.stop
    with db.session(autocommit=True) as conn:
        row = conn.execute("SELECT words, pull_head, pull_work FROM tasks.task WHERE id = %s", (task.id,)).fetchone()
    words, head, work = row or (None, None, None)
    new_words = stop is not None and None not in (words, stop.words) and words != stop.words
    if not newest.pr_url:
        return {"new_words": new_words}
    head, work = head or newest.head_sha or "", work or newest.work_sha
    then = stop.work_sha if stop else None
    return {
        **reviewed(task.story.told, stop, head),
        "pushed": None not in (then, work) and then != work,
        "new_words": new_words,
    }


def reviewed(told: Iterable[Told], stop: Stop | None, head: str) -> dict[str, Any]:
    """What a pull request's reviews and checks came to at its current commit, from its events. head: that commit, ""
    when nothing says it."""
    insecure = stop is not None and "insecure_no_round" in (stop.cause, stop.reason_kind)
    insecure = insecure or (stop is not None and stop.reason_kind == "security_refused")
    passed, findings, checked = "", False, ""
    for each in told:
        at = str(each.says.get("head_sha") or "")
        if each.what == "pull_request_reviewed":
            clean = each.says.get("verdict") == "clean"
            passed, findings = at if clean else "", not clean and bool(each.says.get("findings"))
        elif each.what == "base_brought_in" and each.says.get("review_stands") and passed:
            passed = at
        elif each.what == "security_reviewed":
            insecure = each.says.get("passed") is not True
        elif each.what == "pull_request_checks" and stop is not None and each.at > stop.at:
            checked = at if each.says.get("state") == "passed" else ""
    return {
        "review_passed": bool(passed) and passed == head,
        "findings_left": findings,
        "insecure": insecure,
        "checks_passed": bool(checked) and checked == head,
        "unread": {"reviews"} if passed and not head else set(),
    }


# The systems.


def _switch() -> dict[str, Any]:
    from meta_harness.scheduler import admission

    engaged, draining = admission.kill_switch_state()
    return {"switch": engaged and not draining}


def _systems(task: Known) -> dict[str, Any]:
    from meta_harness import outside

    health = outside.observed()
    down = frozenset(system for system in outside.RUN_NEEDS if health.is_down(system))
    named = table.system_of(task.reads_as) if task.stop else ""
    return {
        "down": down,
        "system_down": health.is_down(named) if named else bool(down),
        "unread": {"systems"} if outside.unread() else set(),
    }


# What the steps change.


def _work(task: Known, now: datetime) -> dict[str, Any]:
    """Whether Muxxy still keeps the folder of a canceled task's last run (run_service/run_folders.py)."""
    from meta_harness.config import advanced

    ended = task.story.runs[-1].ended_at if task.story.runs else task.newest.at
    return {"work_kept": now - ended < timedelta(days=float(advanced.value("closed_run_days")))}


def _models(task: Known, events: Any) -> dict[str, Any]:
    """Whether a stronger model is left to try, and whether the work is too big for one run."""
    from meta_harness import owners
    from meta_harness.run_service import routing, task_activities
    from meta_harness.supervisor import loop, too_large

    if task.stop is None:
        return {}
    names = routing.tier_names()
    top = task_activities.FLOOR_FOR_COMPLEXITY["high"]
    given_up = task.newest.status == stops.CANCELED and not stops.tried(task.stop, tuple(runs_after(task)))
    routed = tier_then(task, names, given_up)
    asked = task.row.get("complexity") == "high" and not given_up
    most = str(task.row.get("max_tier") or top)
    owner = owners.owner_of(task.goal) if task.goal else ""
    reached = top in names and most in names and names.index(most) >= names.index(top)
    may_go_up = reached and not task.row.get("pin") and routing.runs_on(top, owner)
    stronger = may_go_up and not asked and routed in names and names.index(routed) < names.index(top)
    if task.stop.pr_url:
        return {"stronger": stronger, "unread": set() if routed else {"tier"}}
    over = loop.over_turns(events, task.row)
    ran_out = table.condition_of(task.stop) == conditions.TOO_BIG
    again = len(task.streak) > 1 and task.reads_as in ("spend_limit", "spend_limit_used", "cut_off")
    # No tier above the one that ran may take it, though the router may have one.
    largest = too_large.larger(task.row, events) or (bool(routed) and not may_go_up and not stronger)
    return {
        "stronger": stronger,
        "over_turns": over,
        "too_big": again or (ran_out and largest),
        "unread": set() if routed else {"tier"},
    }


def tier_then(task: Known, names: list[str], given_up: bool) -> str:
    """The strongest tier that tried the task in its streak: of the runs its stops ended, and of its routes until then,
    which is where a fix run's author was routed. given_up: the last start was canceled before it was tried, so its route
    does not count."""
    assert task.stop is not None
    first = task.streak[0].at if task.streak else task.stop.at
    ran = [str(run.get("tier") or "") for stop in task.streak for run in stop.runs]
    if not given_up:
        ran += [str(run.get("tier") or "") for run in runs_after(task)]
    routes = [each for each in task.story.told if each.what == "task_routed" and _counts(each, task.stop, given_up)]
    before = [each for each in routes if each.at <= first][-1:]
    ran += [str(each.says.get("tier") or "") for each in (*before, *(each for each in routes if each.at > first))]
    known = [tier for tier in ran if tier in names]
    return max(known, key=names.index) if known else ""


def _counts(route: Told, stop: Stop, given_up: bool) -> bool:
    return not given_up or route.at <= stop.at


def _limits(task: Known) -> dict[str, Any]:
    """The task's spend limit, and twice that up to the most a task may spend, "" when it is there already."""
    from meta_harness.config import store as config_store
    from meta_harness.run_service import task_activities

    limit = Decimal(task_activities._spend_limit(task.row))
    more = min(limit * 2, config_store.task_spend_ceiling())
    return {"limit_usd": f"{limit:.2f}", "more_usd": f"{more:.2f}" if more > limit else ""}


def _room(task: Known, events: Any) -> dict[str, Any]:
    """Whether the goal covers what the task's last run cost, counting what its running tasks hold."""
    from meta_harness import budget_request, db
    from meta_harness.config import store as config_store
    from meta_harness.run_service import budget_activities, goal_grants
    from meta_harness.tasks import spend

    goal = task.goal
    if goal is None or goal.get("max_usd") is None:
        return {}
    goal_id = str(goal["id"])
    if goal_id not in task.measured:
        with db.session(autocommit=True) as conn:
            rows = conn.execute("SELECT id, status FROM tasks.task WHERE goal_id = %s", (goal_id,)).fetchall()
            running = [task_id for task_id, status in rows if status == "running"]
            granted = goal_grants.outstanding(conn, goal_id, running)
        spent = spend.goal_spent(goal_id, goal, [{"id": task_id} for task_id, _ in rows], events.read)
        task.measured[goal_id] = (spent, len(running), granted)
    spent, others, granted = task.measured[goal_id]
    budget = budget_activities.measured(goal, spent, others + 1, task.row)
    ran = [run for stop in task.story.stops for run in stop.runs if run.get("usd") is not None]
    need = Decimal(str(ran[-1]["usd"])) if ran else Decimal(0)
    return {
        "room": budget_request.room(replace(budget, granted_usd=str(granted)).share(), need),
        "at_ceiling": Decimal(str(goal["max_usd"])) >= config_store.goal_spend_ceiling(),
    }


def _tries(task: Known, events: Any, now: datetime) -> dict[str, Any]:
    """Muxxy's own steps of the stop's row that today's rules leave a try for."""
    from meta_harness.supervisor import rules

    if task.stop is None:
        return {}
    then = task.then()
    row = table.row(task.reads_as, bool(task.stop.pr_url))
    tried, most = rules.retries(then)
    recent = now - task.stop.at <= rules.RETRY_WINDOW
    wanted = {*row.own, *((row.over,) if row.over else ()), steps.REVIEW_AGAIN, steps.RUN_AGAIN}
    left = {step for step in wanted if _left(step, then, events, tried < most, recent)}
    return {"own_left": frozenset(left)}


def _left(step: str, then: dict[str, Any], events: Any, drives: bool, recent: bool) -> bool:
    """Whether today's rules leave Muxxy a try of the step. drives: the task may be sent back once more. recent: it
    stopped lately enough for a retry with nobody asked."""
    from meta_harness.config.kinds import remedy_tries
    from meta_harness.run_service import routing
    from meta_harness.supervisor import ledger, loop, too_large
    from meta_harness.supervisor.remedies.drive import Retry

    policy = routing.task_policy()

    def remedy(name: str) -> bool:
        return ledger.tries(then["id"], name) < remedy_tries(policy, name) and not ledger.gave_way(then["id"], name)

    if step == steps.STRONGER:
        return drives and remedy("retry_stronger")
    if step == steps.FIX_STRONGER:
        return drives and remedy("fix_again")
    if step == steps.SPLIT:
        return bool(then.get("external_ref")) and too_large.tries_left(str(then["external_ref"]))
    if step == steps.START_OVER:
        return loop.start_over_left(then, events)
    if step in (steps.RUN_AGAIN, steps.REVIEW_AGAIN, steps.RERUN_CHECK):
        return drives and recent and Retry().enabled(policy)
    return drives if step == steps.RESOLVE_AND_MERGE else step in (steps.FIND_CHANGE, steps.END_MERGED)


# What only one condition needs.


def _key(task: Known) -> dict[str, Any]:
    """Whether whoever pays for the task has a key for a model of the tier it ran on, else of the default one."""
    from meta_harness import owners
    from meta_harness.run_service import routing

    ran = [str(run.get("tier") or "") for run in (task.stop.runs if task.stop else ())]
    tier = next((name for name in reversed(ran) if name in routing.tier_names()), routing.default_tier())
    return {"has_key": routing.runs_on(tier, owners.owner_of(task.goal) if task.goal else "")}


def _github(task: Known) -> dict[str, Any]:
    """Whether the connection the task uses works, as its last use left it. The GitHub App's own is no person's to
    renew."""
    from meta_harness import acting
    from meta_harness.planner import github_api

    identity = acting.of_task_row(task.row)
    row = github_api.row_of(identity) if identity else None
    return {"has_github": not identity or (row is not None and row["state"] == "connected")}


def _dev(task: Known) -> dict[str, Any]:
    from meta_harness.planner import muxxy_devs

    return {"muxxy_dev": task.goal is not None and muxxy_devs.may_work(task.goal)}


def _limit_raised(task: Known) -> dict[str, Any]:
    """Whether the Task Manager found that a workflow file changed since the check met its time limit."""
    from meta_harness import db
    from meta_harness.supervisor import standing

    with db.session(autocommit=True) as conn:
        found = standing.for_tasks(conn, [task.id]).get(task.id) or {}
    return {"limit_raised": found.get("situation") == "check_limit_raised"}


def _disk() -> dict[str, Any]:
    from meta_harness.run_service import disk_watch

    return {"disk_gb": disk_watch.limit_gb()}


def _change(task: Known) -> dict[str, Any]:
    from meta_harness import db
    from meta_harness.supervisor import first_change, loop, rules, standing
    from meta_harness.tasks import store

    assert task.stop is not None
    then = task.then()
    with db.session(autocommit=True) as conn:
        open_issues = loop.open_waits(conn, then)
        ids = [str(link["task_id"]) for _, link in open_issues if link and link.get("task_id")]
        others = {task_id: store.get(conn, task_id) for task_id in ids}
        before = standing.read(conn) if open_issues else {}
        merged = conn.execute(
            "SELECT 1 FROM tasks.task WHERE repo = %s AND id <> %s AND status = 'closed' AND status_changed_at > %s "
            "AND reason_kind IN ('merged', 'pull_merged_outside') LIMIT 1",
            (task.row.get("repo"), task.id, task.stop.at),
        ).fetchone()
    # A task never waits for its own issue, which only it would close.
    own = str(task.row.get("external_ref") or "")
    waits = [ref for ref, _ in open_issues if ref != own]
    how, name = loop.dependency(then, others, before) if waits else ("open", "")
    way = name if how in rules.IN_THE_WAY else ""
    stopped = [task_id for task_id, other in others.items() if other["status"] in stops.STOPPED]
    of_way = [str(link["task_id"]) for ref, link in open_issues if link and ref.removeprefix("github:") == way]
    canceled = task.newest.status == stops.CANCELED
    return {
        "change": Change(
            waits=tuple(ref.removeprefix("github:") for ref in waits),
            closed=then.get("waits_on") is not None and not open_issues,
            # The planner finds and files nothing for a task that a person canceled.
            looks=not canceled and first_change.due(task.goal, then),
            merged=merged is not None,
            way=way,
            way_task=next((task_id for task_id in of_way if task_id in stopped), ""),
        )
    }


def _today(task: Known) -> dict[str, Any]:
    return {"today": tuple(today([task.row]).get(task.id, ()))}


def today(rows: Iterable[dict[str, Any]]) -> dict[str, list[str]]:
    """The steps today's rules offer a person for each of these tasks, by the names the table gives them, best first.
    Cancel is left out, as it is no step."""
    from meta_harness import db
    from meta_harness.supervisor import moves, standing

    tasks = {str(row["id"]): row for row in rows}
    with db.session(autocommit=True) as conn:
        standings = standing.for_tasks(conn, list(tasks))
        levels = dict(conn.execute("SELECT id, autonomy FROM planner.goal").fetchall())
    found = {}
    for task_id, row in tasks.items():
        served = moves.served(standings.get(task_id), row, levels.get(row.get("goal_id"))) or {}
        named = [step_of_move(move, bool(row.get("pr_url"))) for move in served.get("moves") or []]
        found[task_id] = list(dict.fromkeys(step for step in named if step))
    return found
