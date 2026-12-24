"""What each stopped task waits on, and what comes next for it, as the Task Manager works it out on its pass
(docs/specs/actions-that-fix-the-cause.md, How a change reaches a stopped task).

    looked = waiting.look(tasks, events, now)
    looked.answer(task_id, said)       for each of looked.questions GitHub answered
    waiting.save(looked, ids, told)    gives the tasks whose steps changed

What a task waits on is its condition and what that condition is about: people, issues, repos and goals. waits.py says
which events end each condition, so an event that names one of these reaches the task, with no code for one condition.
Nothing here asks GitHub: `Question` is what only GitHub can say, and the Task Manager asks it.
"""

import logging
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from meta_harness.stop_steps import conditions, decide, facts, offers, table
from meta_harness.stop_steps.decide import Next
from meta_harness.stop_steps.facts import Facts, Known, Said, Together
from meta_harness.work import Work

log = logging.getLogger("meta_harness.stop_steps")

# The conditions a stopped task may wait on. The other two are over at once.
KINDS = tuple(name for name in conditions.CONDITIONS if name not in (conditions.NOTHING, conditions.MERGED))
# The rules before any step that keep a task from starting, whatever its condition.
RULES = (
    decide.ISSUE_LEFT,
    decide.GOAL_CANCELED,
    decide.GOAL_MET,
    decide.GOAL_WAITS,
    decide.SPLIT,
    decide.SPLITTING,
    decide.MERGED,
    decide.PULL_CLOSED,
    decide.SWITCHED_OFF,
    decide.SYSTEM_DOWN,
    decide.NOT_READ,
    decide.NO_ROOM,
)
# What a condition may be about, and the conditions that only GitHub knows, as whoever asks it names them.
ABOUT = PEOPLE, ISSUES, REPOS, GOALS = "people", "issues", "repos", "goals"
APP_MISSING, CONFLICT, PULL_CLOSED = conditions.APP_MISSING, conditions.CONFLICT, conditions.PULL_CLOSED
type About = dict[str, list[str]]


@dataclass(frozen=True)
class Question:
    """What only GitHub can say: whether this task's condition is over. task: its row as it was at the stop. since: when
    it stopped."""

    condition: str
    task: dict[str, Any]
    since: datetime


@dataclass
class Looked:
    """What was read of the stopped tasks. ended: those that wait on nothing, as their issue, goal or split ended their
    work. The rest is of the others. questions: by task id. said: what GitHub answered of them on this pass."""

    ended: dict[str, Next]
    together: Together
    read: dict[str, Facts]
    before: dict[str, Next]
    events: Any
    questions: dict[str, Question] = field(default_factory=dict)
    said: dict[str, Said] = field(default_factory=dict)

    def answer(self, task_id: str, said: Said) -> None:
        """Keeps what GitHub said of the task's condition. One it did not answer keeps what it said last."""
        self.said[task_id] = said
        self.read[task_id] = facts.with_answer(self.read[task_id], self.questions[task_id].condition, said.over)


def look(tasks: Iterable[dict[str, Any]], events: Any, now: datetime | None = None) -> Looked:
    """What comes next for each of these tasks that is stopped, from what Muxxy has recorded, and what GitHub is to be
    asked of it. A task whose goal ended, or whose issue left or was split, stays on the list for good, so nothing more
    is read of it: its events, its runs and its spend would cost each pass more as it ends more goals."""
    tasks = list(tasks)
    with Work.for_deployment("what stopped tasks wait on").run():
        says = {task_id: decide.ended(None, found) for task_id, found in facts.read_ended(tasks, now).items()}
        ended = {task_id: comes for task_id, comes in says.items() if comes is not None}
        together, read = facts.read_together([task for task in tasks if task["id"] not in ended], events, now)
        looked = Looked(ended, together, read, _next(together, read, events), events)
    for task_id, comes in looked.before.items():
        stop = together.known[task_id].stop
        # Nothing starts a task whose issue, goal or pull request ended its work, so GitHub is not asked about it.
        if stop is None or comes.says in decide.ENDS:
            continue
        condition = table.condition_of(stop)
        if condition in facts.ONLY_GITHUB_SAYS:
            looked.questions[task_id] = Question(condition, together.known[task_id].then(), stop.at)
    return looked


def _next(together: Together, read: Mapping[str, Facts], events: Any) -> dict[str, Next]:
    return offers(
        {task_id: (together.known[task_id].stop, found) for task_id, found in read.items()}, events, together.now
    )


def save(looked: Looked, task_ids: Iterable[str], told: Collection[str]) -> set[str]:
    """Saves what each stopped task waits on, what GitHub said of it and its steps. Takes them off each of these tasks
    that is not stopped. Returns the tasks whose steps changed since whoever shows them was last told to look: since the
    steps were last saved, or, for a task in `told`, which this pass spoke of already, by what GitHub just said."""
    from meta_harness import db
    from meta_harness.supervisor import standing

    with Work.for_deployment("what stopped tasks wait on").run():
        after = _next(looked.together, looked.read, looked.events) if looked.said else looked.before
        rows = {
            task_id: standing.Waits(
                _condition(comes, looked.read[task_id]),
                _about_of(task_id, comes, looked),
                _answer(task_id, looked),
                _steps(comes),
            )
            for task_id, comes in after.items()
        }
        # What a task whose work ended stopped on is over, and no event about it is worth a look.
        rows |= {task_id: standing.Waits("", None, None, _steps(comes)) for task_id, comes in looked.ended.items()}
        before = looked.before | looked.ended
        with db.session(autocommit=True) as conn:
            last = standing.save_waits(conn, rows, [each for each in task_ids if each not in rows])
    changed = set()
    for task_id, row in rows.items():
        unsaid = _steps(before[task_id])
        # A row from before steps were saved says nothing of a change, so a deploy tells of none.
        if row.steps != unsaid or (task_id not in told and row.steps != last.get(task_id, unsaid)):
            changed.add(task_id)
    return changed


def _condition(comes: Next, found: Facts) -> str:
    """The condition the task waits on. A failure that no model may read waits for the key its owner has not added."""
    if comes.reads_as == table.UNREAD and not found.has_key and "key" not in found.unread:
        return conditions.NO_MODEL_KEY
    return comes.condition


def _answer(task_id: str, looked: Looked) -> dict[str, Any] | None:
    """What GitHub said on this pass, None to keep what is saved."""
    stop = looked.together.known[task_id].stop
    if stop is None or task_id not in looked.said:
        return None
    return facts.answer_for(stop, looked.questions[task_id].condition, looked.said[task_id])


def _steps(comes: Next) -> dict[str, Any]:
    """The steps a page shows, in the form they are saved in."""
    return {"own": comes.own, "steps": [asdict(each) for each in comes.steps]}


# What each condition is about.


def _payer(task: Known, together: Together, _: Facts) -> About:
    return {PEOPLE: [facts.owner_of(task, together)]}


def _connection(task: Known, _: Together, __: Facts) -> About:
    from meta_harness import acting

    return {PEOPLE: [acting.of_task_row(task.row)]}


def _change(task: Known, _: Together, found: Facts) -> About | None:
    if "change" in found.unread:
        return None
    return {ISSUES: list(found.change.waits), REPOS: [str(task.row["repo"])]}


def _limit(task: Known, together: Together, _: Facts) -> About:
    from meta_harness.planner import check_limits

    repo, check = str(task.row["repo"]), check_limits.of_task(task.then())
    if check is None:
        return {REPOS: [repo]}
    raising = together.once(("raising", repo, check.key), lambda: check_limits.raising({repo: [check]}))
    return {ISSUES: [name(raising.get(repo, {}).get(check.key, ""))], REPOS: [repo]}


def _goal(task: Known, _: Together, __: Facts) -> About:
    return {GOALS: [str(task.row.get("goal_id") or "")]}


_ABOUT: dict[str, Callable[[Known, Together, Facts], About | None]] = {
    conditions.NO_MODEL_KEY: _payer,
    conditions.NO_GITHUB: _connection,
    # A Muxxy dev is made of the goal's owner, who pays for it too.
    conditions.NOT_A_MUXXY_DEV: _payer,
    conditions.CHANGE_NOT_MERGED: _change,
    conditions.CHECK_LIMIT_LOW: _limit,
    conditions.MONEY_GOAL: _goal,
}


def name(ref: str) -> str:
    """An issue by the name a person writes, as `Change.waits` holds it."""
    return ref.removeprefix("github:")


def _about_of(task_id: str, comes: Next, looked: Looked) -> About | None:
    """What the task's condition is about, None for one that is about no one thing, or when that cannot be read: the
    timer's turn then finds the task."""
    found = looked.read[task_id]
    reads = _ABOUT.get(_condition(comes, found))
    if reads is None:
        return None
    try:
        about = reads(looked.together.known[task_id], looked.together, found) or {}
    except Exception as err:  # noqa: BLE001 - one task's names must not keep the others from being saved
        # An error may name whom the task waits on, so only its kind is told.
        log.info("what task %s waits on could not be read: %s", task_id, type(err).__name__)
        return None
    lower = (PEOPLE, REPOS)
    named = {
        kind: [each.strip().lower() if kind in lower else each for each in names if each]
        for kind, names in about.items()
    }
    return {kind: names for kind, names in named.items() if names} or None
