"""What `decide` needs to know about a stopped task, and the one place that reads it.

Everything is read from what Muxxy has recorded: its database and its events. Nothing here asks GitHub, a tracker or a
provider, so a page or a route may ask. What only GitHub knows is read as the Task Manager last saved it (`_answer`).
What many tasks share is read once for all of them (`Together`). Each kind of fact is read apart. One that cannot be
read is named in `Facts.unread`, and never guessed.
"""

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, NamedTuple

from meta_harness import budget_request, errors
from meta_harness.events import pages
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


class Said(NamedTuple):
    """What GitHub said of a stop's condition, and when it was asked."""

    over: bool
    at: datetime


@dataclass(frozen=True)
class Facts:
    """What was read of one stopped task. Each default is what starts and merges nothing, so a fact that nobody gave never
    lets a step through."""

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
    work_kept: bool = False
    new_words: bool = False

    # Its goal's status: `none` for a task of none, "" when nothing says it. asks: at Ask. merges: the goal merges by itself. left: the issue is another
    # goal's now, or no goal's, and holder names that goal.
    goal: str = ""
    asks: bool = False
    merges: bool = False
    left: bool = False
    holder: str = ""
    # What its budget leaves this task, None for a goal with no budget, and what the task's last run of each kind cost
    # (steps.KINDS). at_ceiling: its budget is the most a goal may spend.
    share: Decimal | None = Decimal(0)
    costs: Mapping[str, Decimal] = field(default_factory=dict)
    at_ceiling: bool = False

    # Its issue: open, in a goal that works on it.
    issue: bool = False
    set_aside: bool = False
    split: bool = False
    splitting: bool = False

    # Its pull request: open, merged, closed or "". muxxys: Muxxy opened it. review_passed: at its current commit.
    pull: str = ""
    muxxys: bool = False
    review_only: bool = False
    pushed: bool = False
    review_passed: bool = False
    findings_left: bool = False
    insecure: bool = True
    checks_passed: bool = False

    # The systems. down: those a run needs that are down. system_down: the one that stopped this task still is.
    # actions_down: GitHub Actions is, which only a check that runs again needs.
    switch: bool = True
    down: frozenset[str] = frozenset()
    system_down: bool = True
    actions_down: bool = True

    # What the steps change.
    stronger: bool = False
    too_big: bool = False
    over_turns: bool = True
    limit_usd: str = ""
    more_usd: str = ""
    own_left: frozenset[str] = frozenset()
    has_key: bool = False
    # For a failure that no model has read: since when one could have, None while none can.
    readable_since: datetime | None = None
    has_github: bool = False
    muxxy_dev: bool = False
    # Whether GitHub said since the stop that its condition is over, for one that only GitHub knows (with_answer).
    answered_over: bool = False
    disk_gb: int = 0
    change: Change = field(default_factory=Change)
    # The steps today's rules offer, for a stop that keeps them.
    today: tuple[str, ...] = ()

    def room_for(self, step: str) -> bool:
        """Whether the goal covers the run that the step begins with."""
        needs = [self.costs.get(kind, Decimal(0)) for kind in steps.runs(step, bool(self.pull))]
        return budget_request.room(self.share, max(needs, default=Decimal(0)))


# The conditions whose end only GitHub says. The first two cannot be told until it is asked. The others hold until then,
# so their steps stay.
_UNREAD_UNTIL_ASKED = (conditions.CHECK_LIMIT_LOW, conditions.APP_MISSING)
# How long an answer that a condition is over is relied on once GitHub was asked. It is asked again every five minutes
# (supervisor/loop.py PULL_SECONDS), so a task whose answer is older missed three in a row: GitHub is down, or the Task
# Manager is, and a run started on that answer may meet the same stop again.
OVER_LASTS = timedelta(minutes=15)
ONLY_GITHUB_SAYS = (*_UNREAD_UNTIL_ASKED, conditions.CONFLICT, conditions.PULL_CLOSED)
# The events read beside those `stops.read` reads.
_ALSO = ("security_reviewed", "task_routed", "approval_review_asked", "approval_given")
# Those that today's rules read again for each task.
_COUNTED = ("attempt_finished", "run_finished")
# How often a task that moves while it is read is read again.
_READS = 3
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


class Unheard(errors.OutsideError):
    """The events of a task could not be read."""


class Heard:
    """The events of the tasks that are read together, in one read for many tasks. Whatever asks for them again is
    answered from here, with the event client's own words, and anything else goes to that client. The tasks of a read
    that failed are in `missed`, and the others keep their answers."""

    def __init__(
        self, live: Any, task_ids: list[str], until: datetime | None = None, also: tuple[str, ...] = ()
    ) -> None:
        """until: leaves out what was told from then on, whoever's events are asked for. also: other types of event that
        are asked for again."""
        self._live, self._until = live, until
        self._types = {*stops.TOLD, *_ALSO, *_COUNTED, *also}
        self._told: dict[str, list[dict[str, Any]]] = {}
        self.missed: set[str] = set()
        self.hear(task_ids)

    def hear(self, task_ids: list[str]) -> None:
        """Reads the events of these tasks, again for one that moved since."""
        self.missed -= set(task_ids)
        self._told |= {task_id: [] for task_id in task_ids}
        for start in range(0, len(task_ids), pages.IDS_PER_READ):
            batch = task_ids[start : start + pages.IDS_PER_READ]
            for event in self._of(batch, event_type=",".join(sorted(self._types))):
                self._told[event["task_id"]].append(event)

    def _from_the_client(self, from_position: int, limit: int, **filters: str) -> dict[str, Any]:
        """As the event client reads, up to the moment asked for. An event may arrive late, after ones of a later time. So
        this reads on until the page is full or nothing is left, as whoever reads page after page stops at a short one."""
        page = self._live.read(from_position, limit, **filters)
        if self._until is None:
            return page
        told: list[dict[str, Any]] = []
        found = page["events"]
        while True:
            told += [each for each in found if datetime.fromisoformat(str(each["time_utc"])) < self._until]
            if len(found) < limit or len(told) >= limit:
                return {**page, "events": told[:limit]}
            found = self._live.read(found[-1]["position"], limit, **filters)["events"]

    def _of(self, batch: list[str], **filters: str) -> list[dict[str, Any]]:
        found, missed = _part("events", [], lambda: pages.for_tasks(self._from_the_client, batch, **filters))
        if missed:
            self.missed |= set(batch)
        return found

    def read(self, from_position: int = 0, limit: int = 500, **filters: str) -> dict[str, Any]:
        """As the event client reads. Raises Unheard for a task whose events could not be read."""
        asked = filters.get("task_id", "").split(",")
        if self.missed.intersection(asked):
            raise Unheard("The events of this task could not be read. Try again in a minute.")
        return self._answer(from_position, limit, asked, filters)

    def quiet(self, from_position: int = 0, limit: int = 500, **filters: str) -> dict[str, Any]:
        """As `read`, with no event of a task whose events could not be read."""
        asked = [task_id for task_id in filters["task_id"].split(",") if task_id not in self.missed]
        filters["task_id"] = ",".join(asked)
        if not asked:
            return {"events": []}
        found, missed = _part("events", {"events": []}, lambda: self._answer(from_position, limit, asked, filters))
        if missed:
            self.missed |= set(asked)
        return found

    def _answer(self, after: int, limit: int, asked: list[str], filters: dict[str, str]) -> dict[str, Any]:
        types = set(filters.get("event_type", "").split(","))
        if set(filters) != {"task_id", "event_type"} or not types <= self._types or not set(asked) <= set(self._told):
            return self._from_the_client(after, limit, **filters)
        found = [
            event
            for task_id in asked
            for event in self._told[task_id]
            if event["event_type"] in types and event["position"] > after
        ]
        return {"events": sorted(found, key=lambda event: event["position"])[:limit]}


@dataclass
class Together:
    """The tasks read at once, and what they share. holders: the open goal that has each issue, as whoever asks may name
    it. moved: the tasks that did not hold still while they were read. started: the task that is read as it was just before
    something started it, "" when each is read as it is."""

    now: datetime
    events: Heard
    holders: dict[str, str] = field(default_factory=dict)
    rows: dict[str, dict[str, Any]] = field(default_factory=dict)
    stories: dict[str, Story] = field(default_factory=dict)
    moved: set[str] = field(default_factory=set)
    started: str = ""
    known: "dict[str, Known]" = field(default_factory=dict)
    _kept: dict[Any, tuple[Any, Exception | None]] = field(default_factory=dict)

    def once[T](self, what: Any, reads: Callable[[], T]) -> T:
        """What this read gives, or raises, read once however many tasks ask."""
        if what not in self._kept:
            try:
                self._kept[what] = (reads(), None)
            except Exception as err:  # noqa: BLE001 - raised again for each task that asks
                self._kept[what] = (None, err)
        found, err = self._kept[what]
        if err is not None:
            raise err
        return found


@dataclass
class Known:
    """One task while it is read: its row, its story, and the stop that stands. unread: whether what a model made of one of
    its failures could not be read."""

    row: dict[str, Any]
    story: Story
    stop: Stop | None
    streak: list[Stop]
    model_read: str = ""
    unread: bool = False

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
    """The stop that stands and the facts, for each of these tasks that is stopped. tasks: their rows. Only their ids and
    issues are taken from these: a task that moved since is read as it is now, so its row and its stops always agree.
    events: the event client. Every read is the deployment's own, except the name of another goal that has a task's
    issue, which is what whoever asks may know."""
    together, found = read_together(tasks, events, now)
    return {task_id: (together.known[task_id].stop, each) for task_id, each in found.items()}


def read_together(
    tasks: Iterable[dict[str, Any]], events: Any, now: datetime | None = None
) -> tuple[Together, dict[str, Facts]]:
    """As `read`, with everything that was read of the tasks."""
    from meta_harness.supervisor import ledger
    from meta_harness.work import Work

    stopped = {str(task["id"]): task for task in tasks if task.get("status") in stops.STOPPED}
    if not stopped:
        return Together(now or datetime.now(UTC), Heard(events, [])), {}
    holders, unheld = _part("goal", {}, lambda: _holders(stopped.values()))
    together = Together(now or datetime.now(UTC), Heard(events, []), holders)
    with Work.for_deployment("what comes next for a stopped task").run(), ledger.held(lambda: _tried(together)):
        together.events.hear(list(stopped))
        _read_stops(together, {task_id: task.get("status_changed_at") for task_id, task in stopped.items()})
        _part("issue", None, lambda: _size_each(together))
        together.known = {task_id: known(together.rows[task_id], story) for task_id, story in together.stories.items()}
        return together, {
            task_id: _facts(task, together, {unheld} if unheld else set()) for task_id, task in together.known.items()
        }


def read_ended(tasks: Iterable[dict[str, Any]], now: datetime | None = None) -> dict[str, Facts]:
    """What the task's row, its goal and its link say of each of these tasks that is stopped: enough to tell that its
    goal ended, or that its issue left or was split (decide.ended), before its events, its runs or its spend are read."""
    from meta_harness import db
    from meta_harness.tasks import store

    together = Together(now or datetime.now(UTC), Heard(None, []))
    with db.session(autocommit=True) as conn:
        rows = store.rows_of(conn, [str(task["id"]) for task in tasks])
    together.rows = {task_id: row for task_id, row in rows.items() if row["status"] in stops.STOPPED}

    def reads(row: dict[str, Any]) -> dict[str, Any]:
        task = Known(row, Story([], [], []), None, [])
        return _goal(task, together) | _issue(task, together)

    found = {}
    for task_id, row in together.rows.items():
        says, _ = _part("goal", {}, lambda row=row: reads(row))
        found[task_id] = replace(Facts(together.now, status=row["status"]), **says)
    return found


def _tried(together: Together) -> Any:
    """What the record of remedies holds of the tasks that are read together and of their issues."""
    from meta_harness.supervisor import ledger

    refs = [str(row["external_ref"]) for row in together.rows.values() if row.get("external_ref")]
    return together.once("tried", lambda: ledger.of(list(together.rows), refs))


def _size_each(together: Together) -> None:
    """Puts the size of its issue on each task's row, for what counts its turns (loop.over_turns)."""
    from meta_harness.supervisor import loop

    links = _links(together)
    for row in together.rows.values():
        link = links.get(str(row.get("external_ref") or "")) or {}
        row[loop.SIZE] = link.get("size") if link.get("goal_id") == row.get("goal_id") else None


def just_before(row: dict[str, Any], events: Any, at: datetime) -> tuple[Stop | None, Facts]:
    """As `read`, for one task as it was just before something started it again. row: its row then. at: when it was
    started. What the task itself says is of that moment, its events included. The rest is read now, so this is asked
    right after the start."""
    from meta_harness import db
    from meta_harness.supervisor import ledger
    from meta_harness.work import Work

    task_id = str(row["id"])
    with Work.for_deployment("what was next for a stopped task").run(), ledger.as_of(at):
        with db.session(autocommit=True) as conn:
            old = stops.unsaid_turns(stops.runs_of(conn, [task_id]).get(task_id, ()))
        heard = Heard(events, [task_id], until=at, also=stops.USED if old else ())
        with db.session(autocommit=True) as conn:
            story = stops.history(conn, heard.quiet, [task_id], also=_ALSO)[task_id]
        task = known(row, stops.until(story, at))
        together = Together(
            at, heard, {}, {task_id: row}, {task_id: task.story}, started=task_id, known={task_id: task}
        )
        return task.stop, _facts(task, together, set())


def _read_stops(together: Together, seen: dict[str, Any]) -> None:
    """Reads each task's stops and its row, again for one that moved in between: what a row of an earlier stop says,
    such as the issues it waited for, is not true of a later one, and neither are the events heard before it. seen: since
    when each task had its status, when it was last read before its events were."""
    from meta_harness import db
    from meta_harness.tasks import store

    left = list(seen)
    for again in range(_READS):
        if again:
            together.events.hear(left)
        with db.session(autocommit=True) as conn:
            stories = stops.read(conn, together.events.quiet, left, also=_ALSO)
            rows = store.rows_of(conn, left)
        for task_id in left:
            together.stories.pop(task_id, None)
        together.stories |= {task_id: story for task_id, story in stories.items() if task_id in rows}
        together.rows |= rows
        since = {task_id: row["status_changed_at"] for task_id, row in rows.items()}
        left = [
            task_id
            for task_id, row in rows.items()
            if seen[task_id] != since[task_id] or not _agree(row, stories.get(task_id))
        ]
        if not left:
            return
        seen = {task_id: since[task_id] for task_id in left}
    together.moved = set(left) & set(together.stories)


def _agree(row: dict[str, Any], story: Story | None) -> bool:
    """Whether the task's row and its newest stop are of one moment."""
    if story is None:
        return row["status"] not in stops.STOPPED
    newest = story.stops[-1]
    return newest.status == row["status"] and newest.at >= datetime.fromisoformat(row["status_changed_at"])


def _part[T](name: str, otherwise: T, reads: Callable[[], T]) -> tuple[T, str]:
    """What one read gives, and "" when it did. When it fails: `otherwise`, and the name of what could not be read."""
    try:
        return reads(), ""
    except Exception as err:  # noqa: BLE001 - what is not read is named, and its steps are left out
        # No problem of Muxxy's yet: nothing but `mh stop-steps` and the note on a start asks, and both say what is
        # missing. Part 6 of docs/specs/actions-that-fix-the-cause.md, which acts on this, makes it a warning.
        log.info("what comes next for a stopped task could not read its %s: %s", name, err)
        return otherwise, name


def known(row: dict[str, Any], story: Story) -> Known:
    """The task with each failure read by the table as it is now, with what the model that reads failures found."""
    readings: dict[int, str] = {}
    unread = False
    found = []
    for index, stop in enumerate(story.stops):
        if stop.status == stops.CANCELED:
            found.append(stop)
            continue
        reads_as = table.reading(stop, row)
        if reads_as == table.UNREAD:
            readings[index], missed = _part("finding", "", lambda stop=stop: _model_read(stop))
            unread = unread or bool(missed)
            reads_as = table.reading(stop, row, readings[index])
        found.append(replace(stop, reads_as=reads_as))
    story = story._replace(stops=found)
    stands = stops.standing(*story)
    model_read = readings.get(found.index(stands), "") if stands else ""
    return Known(row, story, stands, stops.streak(*story), model_read, unread)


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


def _facts(task: Known, together: Together, unread: set[str]) -> Facts:
    """Every fact of one task. unread: what could not be read for any."""
    newest = task.newest
    unread = {*unread, *(("finding",) if task.unread else ())}
    if task.id in together.moved:
        unread.add("stops")
    if task.id in together.events.missed:
        # Without events nothing says whether a run since got past the failure before a cancel.
        unread.add("stops" if newest.status == stops.CANCELED else "reviews")
    facts = Facts(
        now=together.now,
        status=newest.status,
        ended_by=newest.ended_by or "",
        press=newest.pressed_step or "",
        streak=tuple(task.streak),
        after=tuple(runs_after(task)),
        ran=bool(task.story.runs) or any(stop.runs for stop in task.story.stops),
        splitting=any(stop.splitting_id and stop.answered_at is None for stop in task.story.stops),
    )
    parts: tuple[tuple[str, Callable[[Known, Together], dict[str, Any]]], ...] = (
        ("goal", _goal),
        ("issue", _issue),
        ("pull", _pull),
        ("reviews", _reviews),
        ("switch", _switch),
        ("systems", _systems),
        ("work", _work),
        ("router", _models),
        ("amount", _limits),
        ("room", _room),
        ("tries", _tries),
        *_own_condition(task),
    )
    for name, reads in parts:
        found, missed = _part(name, {}, lambda reads=reads: reads(task, together))
        unread |= {missed} if missed else set(found.pop("unread", ()))
        facts = replace(facts, **found)
    return replace(facts, unread=frozenset(unread))


def _own_condition(task: Known) -> tuple[tuple[str, Callable[[Known, Together], dict[str, Any]]], ...]:
    """The reads that only the task's own condition needs."""
    if task.stop is None:
        return ()
    if task.reads_as == table.UNREAD:
        return (("key", _readable),)
    reads: dict[str, tuple[str, Callable[[Known, Together], dict[str, Any]]]] = {
        conditions.NO_MODEL_KEY: ("key", _key),
        conditions.NO_GITHUB: ("github", _github),
        conditions.NOT_A_MUXXY_DEV: ("dev", _dev),
        **dict.fromkeys(ONLY_GITHUB_SAYS, ("answer", _answer)),
        conditions.DISK_FULL: ("disk", _disk),
        conditions.CHANGE_NOT_MERGED: ("change", _change),
        conditions.HELD: ("today", _today),
    }
    condition = table.condition_of(task.stop)
    return (reads[condition],) if condition in reads else ()


def runs_after(task: Known) -> list[dict[str, Any]]:
    """As `runs_since`, for the task's own stop that stands."""
    return runs_since(task.story, task.stop)


def runs_since(story: Story, stands: Stop | None) -> list[dict[str, Any]]:
    """The runs since the stop that stands, for a task canceled since: as the cancel kept them, else as their records
    say."""
    if stands is None:
        return []
    later = story.stops[story.stops.index(stands) + 1 :]
    kept = [run for stop in later for run in stop.runs]
    ended = {run["id"] for run in stands.runs}
    since = [run for run in story.runs if run.ended_at > stands.at and run.id not in ended]
    return kept or ([{"id": run.id, "turns": run.turns} for run in since] if later else [])


# The goal and the issue.


def _goal_of(task: Known, together: Together) -> dict[str, Any] | None:
    """The task's goal, None for a task of none."""
    from meta_harness import db
    from meta_harness.planner import store as goals

    goal_id = str(task.row.get("goal_id") or "")

    def reads() -> dict[str, dict[str, Any]]:
        ids = sorted({str(row["goal_id"]) for row in together.rows.values() if row.get("goal_id")})
        with db.session(autocommit=True) as conn:
            return goals.get_all(conn, ids)

    if not goal_id:
        return None
    found = together.once("goals", reads).get(goal_id)
    if found is None:
        raise goals.NotFound(goal_id)
    return found


def owner_of(task: Known, together: Together) -> str:
    """Who pays for the task."""
    from meta_harness import owners

    goal = _goal_of(task, together)
    return owners.owner_of(goal) if goal else ""


def _goal(task: Known, together: Together) -> dict[str, Any]:
    from meta_harness.planner import membership
    from meta_harness.planner import store as goals

    goal = _goal_of(task, together)
    if goal is None:
        return {"goal": "none"}
    left = task.id in together.once("left", lambda: membership.gone(list(together.rows.values())))
    return {
        "goal": str(goal["status"]),
        "asks": goals.autonomy_of(goal) == "ask",
        "merges": bool(goal.get("auto_merge")),
        "left": left,
        "holder": together.holders.get(str(task.row.get("external_ref") or ""), "") if left else "",
    }


def _links(together: Together) -> dict[str, dict[str, Any]]:
    """The goal's link of each task's issue, by its ref."""
    from meta_harness import db
    from meta_harness.planner import store as goals

    def reads() -> dict[str, dict[str, Any]]:
        refs = sorted({str(row["external_ref"]) for row in together.rows.values() if row.get("external_ref")})
        with db.session(autocommit=True) as conn:
            return goals.links_of(conn, refs)

    return together.once("links", reads)


def _issue(task: Known, together: Together) -> dict[str, Any]:
    from meta_harness.planner import splits
    from meta_harness.planner import store as goals

    link = _links(together).get(str(task.row.get("external_ref") or ""))
    if link is None:
        return {}
    goal, aside = _goal_of(task, together), bool(link.get("set_aside"))
    works = goal is not None and (goal["status"] in goals.OPEN_GOAL_STATUSES or aside)
    return {
        "issue": works and link.get("state") != "closed" and not link.get("dropped"),
        "set_aside": aside,
        "split": splits.is_replaced(link),
    }


# The pull request.


def _pull(task: Known, together: Together) -> dict[str, Any]:
    from meta_harness import db
    from meta_harness.planner import store as goals
    from meta_harness.tasks import kinds

    def reads() -> dict[str, str]:
        held = {each.id: each.newest.pr_url for each in together.known.values() if each.newest.pr_url}
        with db.session(autocommit=True) as conn:
            return goals.pull_request_ends(conn, held)

    found = {"muxxys": not kinds.adopted(task.row), "review_only": kinds.of(task.row) == kinds.PULL_REQUEST_REVIEW}
    if not task.newest.pr_url:
        return found
    ended = together.once("ends", reads).get(task.id)
    if ended is None and task.newest.ended_by == stops.PULL_REQUEST:
        ended = "closed"
    return found | {"pull": ended or "open"}


def _reviews(task: Known, together: Together) -> dict[str, Any]:
    """What the pull request's reviews and checks came to at its current commit, from its events, and what the task's row
    says changed since the stop: its pull request's work, or the issue's words it was made again from. What the tracker
    says now is in no record."""
    from meta_harness.planner import muxxy_devs
    from meta_harness.tasks import approvals

    newest, stop, row = task.newest, task.stop, task.row
    new_words = stop is not None and None not in (row["words"], stop.words) and row["words"] != stop.words
    if not newest.pr_url:
        return {"new_words": new_words}
    head, work = row["pull_head"] or newest.head_sha or "", row["pull_work"] or newest.work_sha
    then = stop.work_sha if stop else None
    found = reviewed(task.story.told, stop, head)
    if found["review_passed"]:
        # As the workflow reads it: what an approver asked to have read again does not stand (resume_activities.py).
        last = max(each.at for each in task.story.told if each.what == "pull_request_reviewed")
        asked = [each for each in task.story.told if each.at > last and _asks_for_a_round(each)]
        # The approval keeps the last ask only, which may be the start that is looked back at: its event tells of one before.
        again = bool(together.started and asked and muxxy_devs.holds_changes())
        found["review_passed"] = not (
            again or approvals.asked_after(_approvals(together).get(task.id), last, before=together.now)
        )
    return {
        **found,
        "pushed": None not in (then, work) and then != work,
        "new_words": new_words,
    }


def _approvals(together: Together) -> dict[str, dict[str, Any]]:
    """What an approver said of each task, by its id. Nothing where changes wait for no approver."""
    from meta_harness import db
    from meta_harness.planner import muxxy_devs
    from meta_harness.tasks import approvals

    def reads() -> dict[str, dict[str, Any]]:
        with db.session(approvals.KEEPS, autocommit=True) as conn:
            return approvals.for_tasks(conn, list(together.rows))

    return together.once("approvals", reads) if muxxy_devs.holds_changes() else {}


def _asks_for_a_round(each: Told) -> bool:
    """Whether an approver asked here for a review round: by itself, or with their approval at YOLO (approval_api.py)."""
    return each.what == "approval_review_asked" or (each.what == "approval_given" and bool(each.says.get("yolo")))


def reviewed(told: Iterable[Told], stop: Stop | None, head: str) -> dict[str, Any]:
    """What a pull request's reviews and checks came to at its current commit, from its events. head: that commit, ""
    when nothing says it."""
    told = stops.settled(told)
    passed, findings, checked = "", False, ""
    for each in told:
        at = str(each.says.get("head_sha") or "")
        if each.what == "pull_request_reviewed":
            clean = each.says.get("verdict") == "clean"
            passed, findings = at if clean else "", not clean and bool(each.says.get("findings"))
        elif each.what == "base_brought_in" and each.says.get("review_stands") and passed:
            passed = at
        elif each.what == "pull_request_checks" and stop is not None and each.at > stop.at:
            checked = at if each.says.get("state") == "passed" else ""
    return {
        "review_passed": bool(passed) and passed == head,
        "findings_left": findings,
        "insecure": _insecure(told, stop),
        "checks_passed": bool(checked) and checked == head,
        "unread": {"reviews"} if passed and not head else set(),
    }


def _insecure(told: Iterable[Told], stop: Stop | None) -> bool:
    """Whether a security review refused the change and none passed it since. Each verdict is of its own subject: a change
    to a workflow file that passed says nothing of the whole pull request, while a pass of that read every file in it. What
    the stop itself records, a fix of what a review refused that changed nothing included, is newer than every verdict
    told before it."""
    from meta_harness.run_service import security_review

    refused: set[bool] = set()
    recorded = stop is not None and (
        "insecure_no_round" in (stop.cause, stop.reason_kind)
        or stop.reason_kind == "security_refused"
        or (
            "fix_changed_nothing" in (stop.cause, stop.reason_kind)
            and (stop.reason_facts or {}).get("asked") == "security"
        )
    )
    verdicts = [each for each in told if each.what == "security_reviewed"]
    if stop is not None and recorded:
        refused, verdicts = {True}, [each for each in verdicts if each.at > stop.at]
    for each in verdicts:
        whole = str(each.says.get("subject") or "").startswith(security_review.PULL)
        if each.says.get("passed") is not True:
            refused.add(whole)
        else:
            refused -= {True, False} if whole else {False}
    return bool(refused)


# The systems.


def _switch(_: Known, together: Together) -> dict[str, Any]:
    from meta_harness.scheduler import admission

    return {"switch": together.once("switch", admission.kill_switch_state)[0]}


def _systems(task: Known, together: Together) -> dict[str, Any]:
    from meta_harness import outside

    health = together.once("systems", outside.observed)
    down = frozenset(system for system in outside.RUN_NEEDS if health.is_down(system))
    named = table.system_of(task.reads_as) if task.stop else ""
    return {
        "down": down,
        # Trouble short of an outage holds what it stopped too: the Task Manager asks nobody about it (rules.decide).
        "system_down": (health.is_down(named) or health.has_trouble(named)) if named else bool(down),
        "actions_down": health.is_down("github_actions"),
        "unread": {"systems"} if outside.unread() else set(),
    }


# What the steps change.


def _work(task: Known, together: Together) -> dict[str, Any]:
    """Whether Muxxy still keeps the folder of the task's last run."""
    from meta_harness.config import advanced
    from meta_harness.run_service import run_folders

    limits = {name: float(advanced.value(name)) for name in run_folders.ENDED.values()}
    ended = {"status": task.newest.status, "status_changed_at": task.newest.at}
    return {"work_kept": run_folders.in_use(ended, limits, together.now.timestamp())}


def _over_turns(task: Known, together: Together) -> bool:
    from meta_harness.supervisor import loop

    # It answers as the event client does (Heard).
    events: Any = together.events
    return together.once(("turns", task.id), lambda: loop.over_turns(events, task.row))


def _models(task: Known, together: Together) -> dict[str, Any]:
    """Whether a stronger model is left to try, and whether the work is too big for one run."""
    from meta_harness.run_service import routing, task_activities
    from meta_harness.supervisor import too_large

    if task.stop is None:
        return {}
    names = together.once("tiers", routing.tier_names)
    top = task_activities.FLOOR_FOR_COMPLEXITY["high"]
    given_up = task.newest.status == stops.CANCELED and not stops.tried(task.stop, tuple(runs_after(task)))
    routed = tier_then(task, names, given_up)
    asked = task.row.get("complexity") == "high" and not given_up
    most, pinned = str(task.row.get("max_tier") or top), bool(task.row.get("pin"))
    owner = owner_of(task, together)
    reached = top in names and most in names and names.index(most) >= names.index(top)
    may_go_up = reached and not pinned and _runs_on(top, owner, together)
    stronger = may_go_up and not asked and routed in names and names.index(routed) < names.index(top)
    found = {
        "stronger": stronger,
        "over_turns": _over_turns(task, together),
        "unread": set() if routed or pinned else {"tier"},
    }
    if task.stop.pr_url:
        return found
    ran_out = table.condition_of(task.stop) == conditions.TOO_BIG
    again = len(task.streak) > 1 and task.reads_as in ("spend_limit", "spend_limit_used", "cut_off")
    # A pinned task runs its pair whatever it is routed to, so it has no tier and nothing stronger.
    strongest = pinned or (bool(routed) and not stronger)
    too_big = again or (ran_out and too_large.larger(task.row, together.events, strongest))
    return {**found, "too_big": too_big}


def _runs_on(tier: str, owner: str, together: Together) -> bool:
    """Whether the owner's keys can run a model of the tier."""
    from meta_harness.run_service import routing

    return together.once(("runs", tier, owner), lambda: routing.runs_on(tier, owner))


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


def _limits(task: Known, _: Together) -> dict[str, Any]:
    """The task's spend limit, and twice that up to the most a task may spend, "" when it is there already."""
    from meta_harness.config import store as config_store
    from meta_harness.run_service import task_activities

    limit = Decimal(task_activities._spend_limit(task.row))
    more = min(limit * 2, config_store.task_spend_ceiling())
    return {"limit_usd": f"{limit:.2f}", "more_usd": f"{more:.2f}" if more > limit else ""}


def _room(task: Known, together: Together) -> dict[str, Any]:
    """What the goal leaves this task, counting what its running tasks hold, and what the task's last runs cost."""
    from meta_harness import db
    from meta_harness.config import store as config_store
    from meta_harness.run_service import budget_activities, goal_grants
    from meta_harness.tasks import spend
    from meta_harness.tasks import store as task_store

    goal = _goal_of(task, together)
    if goal is None or goal.get("max_usd") is None:
        return {"share": None}
    goal_id = str(goal["id"])

    def reads() -> tuple[Decimal, int, Decimal]:
        with db.session(autocommit=True) as conn:
            rows = task_store.statuses_in_goal(conn, goal_id)
            # The one read as it was before its start held nothing then.
            running = [task_id for task_id, status in rows if status == "running" and task_id != together.started]
            granted = goal_grants.outstanding(conn, goal_id, running)
        tasks = [{"id": task_id} for task_id, _ in rows]
        spent = spend.goal_spent(goal_id, goal, tasks, together.events.read, together.now)
        return spent, len(running), granted

    spent, others, granted = together.once(("room", goal_id), reads)
    budget = budget_activities.measured(goal, spent, others + 1, task.row)
    ran = [(run.tier, run.usd) for run in task.story.runs]
    return {
        "share": replace(budget, granted_usd=str(granted)).share(),
        "costs": {kind: budget_request.last_cost(ran, kind) for kind in steps.KINDS},
        "at_ceiling": Decimal(str(goal["max_usd"])) >= config_store.goal_spend_ceiling(),
    }


def _tries(task: Known, together: Together) -> dict[str, Any]:
    """Muxxy's own steps of the stop's row that today's rules leave a try for."""
    from meta_harness.supervisor import rules

    if task.stop is None:
        return {}
    then = task.then()
    row = table.row(task.reads_as, bool(task.stop.pr_url))
    tried, most = rules.retries(then)
    recent = together.now - task.stop.at <= rules.RETRY_WINDOW
    wanted = {*row.own, *((row.over,) if row.over else ()), steps.REVIEW_AGAIN, steps.RUN_AGAIN}
    past_turns = _over_turns(task, together)
    left = {step for step in wanted if _left(step, then, together.events, tried < most, recent, past_turns)}
    return {"own_left": frozenset(left)}


def _left(step: str, then: dict[str, Any], events: Any, drives: bool, recent: bool, past_turns: bool) -> bool:
    """Whether today's rules leave Muxxy a try of the step. drives: the task may be sent back once more. recent: it
    stopped lately enough for a retry with nobody asked. past_turns: it used more turns than its size may."""
    from meta_harness.run_service import routing
    from meta_harness.supervisor import loop, too_large
    from meta_harness.supervisor.remedies.drive import Retry

    if step == steps.STRONGER:
        return drives and loop.remedies_left(then, events, past_turns)["stronger_left"]
    if step == steps.FIX_STRONGER:
        return drives and loop.remedies_left(then, events, past_turns)["fix_again_left"]
    if step == steps.SPLIT:
        return bool(then.get("external_ref")) and too_large.tries_left(str(then["external_ref"]))
    if step == steps.START_OVER:
        return not past_turns and loop.start_over_left(then, events)
    if step in (steps.RUN_AGAIN, steps.REVIEW_AGAIN, steps.RERUN_CHECK):
        return drives and recent and Retry().enabled(routing.task_policy())
    return drives if step == steps.RESOLVE_AND_MERGE else step in (steps.FIND_CHANGE, steps.END_MERGED)


# What only one condition needs.


def _key(task: Known, together: Together) -> dict[str, Any]:
    """Whether whoever pays for the task has a key for the pair it is pinned to, else for a model of the tier it ran on or
    was routed to, else of the default one."""
    from meta_harness.run_service import routing

    owner = owner_of(task, together)
    if pin := str(task.row.get("pin") or ""):
        return {"has_key": together.once(("pin", pin, owner), lambda: routing.pin_runs_on(pin, owner))}
    names = together.once("tiers", routing.tier_names)
    routes = [str(each.says.get("tier") or "") for each in task.story.told if each.what == "task_routed"]
    ran = [str(run.get("tier") or "") for run in (task.stop.runs if task.stop else ())]
    tier = next((name for name in reversed([*routes, *ran]) if name in names), "")
    return {"has_key": _runs_on(tier or routing.default_tier(), owner, together)}


def _readable(task: Known, together: Together) -> dict[str, Any]:
    """Whether whoever pays for the task has a key for the model that reads failures, and since when it could have read
    this one: not while there was no key, or while the models were down."""
    from meta_harness import outside
    from meta_harness.planner import user_keys_api

    assert task.stop is not None
    owner = owner_of(task, together)
    paid = user_keys_api.standing(owner)
    keyed_at = together.once(("keyed", owner), lambda: _keyed_at(owner)) if paid == user_keys_api.PROFILE else None
    if paid == user_keys_api.NONE or (paid == user_keys_api.PROFILE and keyed_at is None):
        return {"has_key": False}
    health = together.once("systems", outside.observed)
    models = ("model_gateway", "model_provider")
    if outside.unread() or any(health.is_down(system) for system in models):
        return {"has_key": True}
    since = [task.stop.at, keyed_at, *(health.recovered_after(system, task.stop.at) for system in models)]
    return {"has_key": True, "readable_since": max(at for at in since if at is not None)}


def _keyed_at(owner: str) -> datetime | None:
    """Since when these keys of a user's own pay for a model that reads failures (supervisor/diagnose.py), None when none
    of them does."""
    from meta_harness.config import ai_models
    from meta_harness.planner import updates, user_keys_api
    from meta_harness.run_service import routing

    keys = {provider: datetime.fromisoformat(key["set_at"]) for provider, key in user_keys_api.held(owner).items()}
    models = ai_models.call_models("report") or [updates.settings()["model"]]
    needs = {routing.provider_of(str(model).partition(":")[0]) for model in models}
    usable = keys if None in needs else {name: at for name, at in keys.items() if name in needs}
    return min(usable.values(), default=None)


def _github(task: Known, together: Together) -> dict[str, Any]:
    """Whether the connection the task uses works, as its last use left it. A task that uses none has nothing that says
    whether its access came back."""
    from meta_harness import acting
    from meta_harness.planner import github_api

    identity = acting.of_task_row(task.row)
    if not identity:
        return {"unread": {"github"}}
    row = together.once(("github", identity), lambda: github_api.row_of(identity))
    return {"has_github": row is not None and row["state"] == "connected"}


def _dev(task: Known, together: Together) -> dict[str, Any]:
    from meta_harness.planner import muxxy_devs

    goal = _goal_of(task, together)
    if goal is None:
        return {"muxxy_dev": False}
    return {"muxxy_dev": together.once(("dev", goal["id"]), lambda: muxxy_devs.may_work(goal))}


def _answer(task: Known, together: Together) -> dict[str, Any]:
    """What the Task Manager saved that GitHub said of the task's condition. An answer about an earlier stop says nothing
    of this one: what was over then let the task run again, and it met the same thing again."""
    from meta_harness import db
    from meta_harness.supervisor import standing

    def reads() -> dict[str, dict[str, Any]]:
        with db.session(autocommit=True) as conn:
            return standing.answers(conn, list(together.known))

    assert task.stop is not None
    condition = table.condition_of(task.stop)
    saved = together.once("answers", reads).get(task.id) or {}
    of_this = saved.get("condition") == condition and datetime.fromisoformat(saved["stop"]) == task.stop.at
    said = Said(saved["over"], datetime.fromisoformat(saved["at"])) if of_this else None
    # The change that ended a condition may be taken back, and only GitHub says so. That it still holds needs no such
    # care: at worst the task waits for the next answer.
    old = said is not None and said.over and together.now - said.at > OVER_LASTS
    return _as_answered(condition, None if said is None or old else said.over)


def answer_for(stop: Stop, condition: str, said: Said) -> dict[str, Any]:
    """What GitHub said of a stop's condition, as `_answer` reads it."""
    return {"stop": stop.at.isoformat(), "condition": condition, "over": said.over, "at": said.at.isoformat()}


def _as_answered(condition: str, over: bool | None) -> dict[str, Any]:
    unread = {"answer"} if over is None and condition in _UNREAD_UNTIL_ASKED else set()
    return {"answered_over": over is True, "unread": unread}


def with_answer(found: Facts, condition: str, over: bool) -> Facts:
    """The facts, with what GitHub said just now of the condition in place of what was saved."""
    says = _as_answered(condition, over)
    return replace(found, answered_over=says["answered_over"], unread=(found.unread - {"answer"}) | says["unread"])


def _disk(*_: Any) -> dict[str, Any]:
    from meta_harness.run_service import disk_watch

    return {"disk_gb": disk_watch.limit_gb()}


def _change(task: Known, together: Together) -> dict[str, Any]:
    change = _waits(task, together)
    return {"change": replace(change, merged=_goes_by_a_merge(change) and _merged_since(task, together))}


def _goes_by_a_merge(change: Change) -> bool:
    """Whether only a merge in the task's repo ends its wait. One whose every issue closed is over already."""
    return not (change.closed or change.waits or change.looks)


def _waits(task: Known, together: Together) -> Change:
    """The issues that make the change the task needs, but for what merged since its stop."""
    from meta_harness.supervisor import first_change, loop, rules, standing

    def reads() -> Change:
        then = task.then()
        waited, others, given_up = together.once("waited", lambda: _waited(together))
        open_issues = waited.open[task.id]
        before = together.once("before", _all_standings) if open_issues else {}
        # A task never waits for its own issue, which only it would close.
        own = str(task.row.get("external_ref") or "")
        waits = [ref for ref, _ in open_issues if ref != own]
        how, name = loop.dependency(then, others, before, waited) if waits else ("open", "")
        way = name if how in rules.IN_THE_WAY else ""
        if not way:
            # Muxxy starts no task that a person canceled, so only a person's step closes its issue.
            left = [ref for ref, link in open_issues if ref != own and link and link.get("task_id") in given_up]
            way = left[0].removeprefix("github:") if left else ""
        of_way = [str(link["task_id"]) for ref, link in open_issues if link and ref.removeprefix("github:") == way]
        return Change(
            waits=tuple(ref.removeprefix("github:") for ref in waits),
            closed=then.get("waits_on") is not None and not open_issues,
            # The planner finds and files nothing for a task that a person canceled.
            looks=task.newest.status != stops.CANCELED and first_change.due(_goal_of(task, together), then),
            way=way,
            way_task=next((each for each in of_way if each in others and others[each]["status"] in stops.STOPPED), ""),
        )

    def _all_standings() -> dict[str, Any]:
        from meta_harness import db

        with db.session(autocommit=True) as conn:
            return standing.read(conn)

    return together.once(("waits", task.id), reads)


def _need_a_change(together: Together) -> list[Known]:
    return [
        each
        for each in together.known.values()
        if each.stop is not None and table.condition_of(each.stop) == conditions.CHANGE_NOT_MERGED
    ]


def _waited(together: Together) -> tuple[Any, dict[str, dict[str, Any]], set[str]]:
    """For every task that needs another change first: the issues it waits on (loop.Waited), the tasks of those issues by
    id, and which of these a person canceled."""
    from meta_harness import db
    from meta_harness.supervisor import loop
    from meta_harness.tasks import store

    waited = loop.Waited([each.then() for each in _need_a_change(together)])
    links = [link for waits in waited.open.values() for _, link in waits]
    with db.session(autocommit=True) as conn:
        others = store.rows_of(conn, sorted({str(link["task_id"]) for link in links if link and link.get("task_id")}))
        return waited, others, _given_up(conn, others)


def _given_up(conn: Any, tasks: dict[str, dict[str, Any]]) -> set[str]:
    """Which of these tasks a person canceled."""
    canceled = [task_id for task_id, row in tasks.items() if row["status"] == stops.CANCELED]
    found = stops.read(conn, _no_events, canceled) if canceled else {}
    return {task_id for task_id, story in found.items() if story.stops[-1].ended_by == stops.PERSON}


def _no_events(*_: Any, **__: Any) -> dict[str, Any]:
    return {"events": []}


@dataclass(frozen=True)
class Merge:
    """A pull request that merged in a repo: its task's, when, and its commit."""

    task_id: str
    at: datetime
    commit: str


def _merged_since(task: Known, together: Together) -> bool:
    """Whether another task's pull request merged in this repo since the stop. One whose commit the stopped run began
    from is no news to it."""
    assert task.stop is not None
    at, repo = task.stop.at, str(task.row.get("repo") or "")
    began_from = {run.get("base_sha") for run in task.stop.runs} - {None}
    merges = together.once(("merges", repo), lambda: _merges(repo, together))
    return any(each.at > at and each.task_id != task.id and each.commit not in began_from for each in merges)


def _merges(repo: str, together: Together) -> list[Merge]:
    """What merged in the repo since the oldest stop there that only a merge ends, by each merge's own event. The run
    that merged tells of it at once. Whoever only found a merge says when it happened, and one that does not say so
    proves nothing."""
    from meta_harness import db
    from meta_harness.planner import store as goals
    from meta_harness.tasks import store as task_store

    since = min(at for each in _need_a_change(together) if (at := _asks_since(each, repo, together)))
    with db.session(autocommit=True) as conn:
        # A merge that was only found moves no task that had ended before it.
        rows = task_store.maybe_merged_since(conn, repo, since, goals.merges_found_since(conn, since))
    merged = [task_id for (task_id,) in rows]
    found = []
    for each in pages.for_tasks(
        together.events.read, merged, event_type="pull_request_merged", since=since.isoformat()
    ):
        says = each.get("payload") or {}
        if at := each["time_utc"] if each.get("source") == "run" else says.get("merged_at"):
            found.append(Merge(each["task_id"], datetime.fromisoformat(str(at)), str(says.get("merge_sha") or "")))
    return found


def _asks_since(task: Known, repo: str, together: Together) -> datetime | None:
    """Since when a merge in the repo ends the task's wait: its stop. None when none does."""
    if task.stop is None or task.row.get("repo") != repo:
        return None
    # A task whose own issues could not be read asks nothing, and keeps no other from its answer.
    change, _ = _part("change", None, lambda: _waits(task, together))
    return task.stop.at if change is not None and _goes_by_a_merge(change) else None


def _today(task: Known, together: Together) -> dict[str, Any]:
    def reads() -> dict[str, list[str]]:
        held = [each.row for each in together.known.values() if each.stop and _is_held(each.stop)]
        return today(held)

    return {"today": tuple(together.once("today", reads).get(task.id, ()))}


def _is_held(stop: Stop) -> bool:
    return table.condition_of(stop) == conditions.HELD


def today(rows: Iterable[dict[str, Any]]) -> dict[str, list[str]]:
    """The steps today's rules offer a person for each of these tasks, by the names the table gives them, best first:
    those its page offers whoever may change it. Cancel is left out, as it is no step."""
    from meta_harness import db, shown
    from meta_harness.supervisor import standing
    from meta_harness.tasks import service

    tasks = {str(row["id"]): dict(row) for row in rows}
    with db.session(autocommit=True) as conn:
        standings = standing.for_tasks(conn, list(tasks))
        levels = shown.goal_autonomies(conn, [str(row.get("goal_id") or "") for row in tasks.values()])
    found = {}
    for task_id, row in tasks.items():
        served = service.stands(row, standings.get(task_id), levels.get(str(row.get("goal_id") or ""))) or {}
        named = [step_of_move(move, bool(row.get("pr_url"))) for move in served.get("moves") or []]
        found[task_id] = list(dict.fromkeys(step for step in named if step))
    return found
