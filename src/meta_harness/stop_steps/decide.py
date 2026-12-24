"""What a person or Muxxy may do next with a stopped task (docs/specs/actions-that-fix-the-cause.md, The table and
Before any step).

`offered` is pure: it takes the stop that stands and what was read about the task (stop_steps/facts.py), and reads
nothing. The row of the table says which steps act on what stopped the task. The rules here then leave out each step
that would be useless, refused by its route or paid for twice.
"""

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

from meta_harness.stop_steps import conditions, steps, stops, table
from meta_harness.stop_steps.conditions import OVER, UNREADABLE
from meta_harness.stop_steps.facts import Facts
from meta_harness.stop_steps.stops import Stop

# Who has the task: a person, a sysadmin, Muxxy, its goal's own step, a wait that ends by itself, or nobody.
OWNER, SYSADMIN, MUXXY, GOAL, WAIT, NOBODY = "owner", "sysadmin", "muxxy", "goal", "wait", "nobody"

# How long a failure waits for the model that reads it before it is unknown.
UNREAD_FOR = timedelta(hours=1)
# How long a change no issue makes is waited for before a person is asked.
CHANGE_FOR = timedelta(days=1)

# What the page says instead of the stop's own sentence, when a rule before any step decides.
ISSUE_LEFT, GOAL_CANCELED, GOAL_MET, GOAL_WAITS = "issue_left", "goal_canceled", "goal_met", "goal_waits"
SPLIT, SPLITTING, MERGED, PULL_CLOSED = "split", "splitting", "merged", "pull_closed"
SWITCHED_OFF, SYSTEM_DOWN, NOT_READ = "switched_off", "system_down", "not_read"
HEALTHY, NEW_TASK, NO_ROOM = "healthy", "new_task", "no_room"
# Those that leave no step at all.
ENDS = (ISSUE_LEFT, GOAL_CANCELED, GOAL_MET, SPLITTING, SPLIT, MERGED)

# The conditions that stop any run until somebody gives what is missing.
_MISSING = (
    conditions.NO_MODEL_KEY,
    conditions.NO_GITHUB,
    conditions.APP_MISSING,
    conditions.SANDBOX_REFUSES,
    conditions.NOT_A_MUXXY_DEV,
    conditions.SETTING_WRONG,
    conditions.MUXXY_FAILED,
    conditions.DISK_FULL,
)
# The conditions that stop a merge though its review passed.
_NO_MERGE = (
    conditions.CONFLICT,
    conditions.CHECK_FAILING,
    conditions.CHECK_LIMIT_LOW,
    conditions.SYSTEM_DOWN,
    conditions.PULL_CLOSED,
    conditions.NO_GITHUB,
    conditions.APP_MISSING,
    conditions.NOT_A_MUXXY_DEV,
    conditions.HELD,
)
# The conditions that stop a failed task again on its way back to its review, though a review passed there.
_NO_WAY_BACK = (*_MISSING, conditions.MONEY_TASK, conditions.MONEY_GOAL, conditions.CHANGE_NOT_MERGED)
# The goals whose tasks may start. `none`: the task has no goal.
_RUNNING_GOALS = ("none", "active", "budget_exhausted")
_ON_A_PULL_REQUEST = (steps.REVIEW_AGAIN, steps.RERUN_CHECK, steps.FIX_AGAIN, steps.FIX_STRONGER)
# Those a person used once and Muxxy then does not take by itself.
_TRIES = (steps.RUN_AGAIN, steps.RERUN_CHECK, steps.REVIEW_AGAIN)
# The steps that need GitHub Actions.
_ON_ACTIONS = (steps.RERUN_CHECK, steps.REOPEN_PULL_REQUEST)
# A fact that could not be read leaves out each step that starts a run, but for these, which only some of them rest on.
_ONLY = {
    "tier": (steps.STRONGER, steps.FIX_STRONGER),
    "amount": (steps.SPEND_AGAIN, steps.SPEND_MORE),
    "work": (steps.RUN_AGAIN,),
    # No read failed: a model has not read the failure yet, and that offers no start at all.
    "model": (),
}
# What a step that starts none needs to have been read.
_NEEDS = {
    steps.SPLIT: ("goal", "issue", "router"),
    steps.EDIT_ISSUE: ("goal", "issue"),
    steps.RAISE_GOAL_BUDGET: ("goal", "room"),
}


@dataclass(frozen=True)
class Offered:
    """One step offered, and who may press it. label: its button's words when they are not the step's own. about: what a
    step that opens a page opens, such as the issue this task waits for. usd: the amount its label names."""

    step: str
    by: str = steps.PERSON
    label: str = ""
    about: str = ""
    usd: str = ""


@dataclass(frozen=True)
class Next:
    """What comes next for a stopped task.

    stop: the one that stands, None when nothing is in the way. says: the key of the sentence: the stop's reading, or
    the rule that decides instead. who: who has the task. own: the step Muxxy takes itself. steps: a person's, best
    first. waits_for: what a wait waits for: an outside system's id, or issues. unread: what could not be read, whose
    steps are left out. short: the goal has no room for a run: `goal` when its budget can be raised, `ceiling` when only
    a sysadmin can let it spend more. cancel: whether the task can be canceled, which is never counted as a step."""

    stop: Stop | None
    reads_as: str
    condition: str
    state: str
    says: str
    who: str = NOBODY
    own: str = ""
    steps: tuple[Offered, ...] = ()
    waits_for: tuple[str, ...] = ()
    unread: tuple[str, ...] = ()
    short: str = ""
    cancel: bool = True

    @property
    def names(self) -> tuple[str, ...]:
        """The steps a person is offered, by name."""
        return tuple(each.step for each in self.steps)


def offered(stop: Stop | None, facts: Facts) -> Next:
    """What comes next for the task whose standing stop this is, from what was read of it."""
    ended = _ended(stop, facts)
    if ended is not None:
        return ended
    found = _healthy(facts) if stop is None else _by_row(stop, facts)
    if "stops" in facts.unread:
        return replace(_draft(stop, facts), says=NOT_READ, who=WAIT, unread=("stops",), cancel=_cancelable(facts))
    if stop is not None:
        found = _untried_first(stop, facts, found)
    found = _pull_first(stop, facts, found)
    found = _startable(facts, found)
    found = _with_room(facts, found)
    return _whose(facts, found)


# The rules that leave no step at all.


def _ended(stop: Stop | None, facts: Facts) -> Next | None:
    """What comes next for a task whose issue, goal or pull request ended its work. None when none did."""
    says, own, waits = "", "", ()
    if facts.left:
        says, waits = ISSUE_LEFT, (facts.holder,) if facts.holder else ()
    elif facts.goal == "canceled":
        says = GOAL_CANCELED
    elif facts.goal == "met" and not facts.set_aside:
        says = GOAL_MET
    elif facts.splitting:
        says = SPLITTING
    elif facts.split:
        says = SPLIT
    elif facts.pull == "merged" or (stop is not None and _draft(stop, facts).condition == conditions.MERGED):
        says, own = MERGED, steps.END_MERGED
    else:
        return None
    who = MUXXY if own else WAIT if says == SPLITTING else GOAL
    return replace(_draft(stop, facts), says=says, own=own, waits_for=waits, who=who, cancel=_cancelable(facts))


def _draft(stop: Stop | None, facts: Facts) -> Next:
    """The stop as the table reads it, with no step yet."""
    if stop is None:
        return Next(None, "", conditions.NOTHING, OVER, HEALTHY)
    reads_as = stop.reads_as or table.reading(stop)
    since = facts.readable_since
    if reads_as == table.UNREAD and since is not None and facts.now - since > UNREAD_FOR:
        reads_as = table.UNKNOWN
    condition = table.row(reads_as, bool(stop.pr_url)).condition
    return Next(stop, reads_as, condition, conditions.state(condition, stop, facts), reads_as)


def _cancelable(facts: Facts) -> bool:
    """Whether the task can be canceled: a canceled one only to take back a press it waits on, and none during a
    split."""
    return not facts.splitting and (facts.status != stops.CANCELED or bool(facts.press))


# What the table offers.


def _healthy(facts: Facts) -> Next:
    """A task that nothing stopped, which was canceled: it goes on from its work while Muxxy keeps that."""
    found = _draft(None, facts)
    if not facts.ran:
        return replace(found, steps=(Offered(steps.RUN_AGAIN, label="Run it"),))
    if facts.pull:
        return replace(found, steps=_named(steps.RUN_AGAIN, steps.OPEN_PULL_REQUEST))
    if facts.work_kept:
        return replace(found, steps=_named(steps.RUN_AGAIN, steps.RUN_FROM_START))
    return replace(found, steps=_named(steps.RUN_FROM_START))


def _by_row(stop: Stop, facts: Facts) -> Next:
    """What the stop's row offers, by whether its condition still holds."""
    found = _draft(stop, facts)
    row = table.row(found.reads_as, bool(stop.pr_url))
    if found.condition == conditions.HELD:
        return replace(found, steps=_named(*(step for step in facts.today if _applies(step, stop, found, facts))))
    if found.reads_as == table.UNREAD:
        return _unread(facts, found)
    if facts.new_words and conditions.CONDITIONS[found.condition].words and not facts.pull:
        return _goes_on(facts, replace(found, state=OVER), steps.RUN_NEW_TEXT)
    if found.condition == conditions.SYSTEM_DOWN and found.state != OVER:
        named = table.system_of(found.reads_as)
        return replace(found, waits_for=(named,) if named else tuple(sorted(facts.down)))
    if found.condition == conditions.CHANGE_NOT_MERGED and found.state != OVER:
        return _change_first(stop, facts, found)
    if found.condition == conditions.CHECK_LIMIT_LOW and found.state != OVER:
        return replace(found, waits_for=(conditions.CHECK_LIMIT_LOW,))
    if found.state == OVER and row.over and found.condition != conditions.SYSTEM_DOWN:
        return _goes_on(facts, found, _over_step(stop, row, facts))
    return _listed(stop, row, facts, found)


def _unread(facts: Facts, found: Next) -> Next:
    """A failure that the model has not read yet: the wait for it, or the key it needs."""
    if facts.has_key or "key" in facts.unread:
        return replace(found, unread=("model",), waits_for=("model",))
    return replace(found, unread=("model",), steps=_named(steps.ADD_MODEL_KEY))


def _over_step(stop: Stop, row: table.Row, facts: Facts) -> str:
    """The step that goes on once the condition is over."""
    if row.condition == conditions.CHANGE_NOT_MERGED:
        return steps.REVIEW_AGAIN if stop.pr_url else steps.RUN_AGAIN
    if row.over != table.TO_REVIEW:
        return row.over
    if not facts.review_passed:
        return steps.REVIEW_AGAIN
    # A task whose merge its status refuses goes back through its review.
    return steps.MERGE if _may_merge(facts) else steps.RUN_AGAIN


def _goes_on(facts: Facts, found: Next, step: str) -> Next:
    """The start of a task whose condition is over: Muxxy's own, or offered when Muxxy may not start it."""
    return replace(found, own=step) if _starts_itself(facts) else replace(found, steps=_named(step))


def _change_first(stop: Stop, facts: Facts, found: Next) -> Next:
    """A task whose work needs another change merged first: the wait for the issue that makes it, what is in that
    issue's way, or a person's steps once nothing is left to wait for."""
    change = facts.change
    if found.state == UNREADABLE:
        return found
    if change.waits:
        waits = replace(found, waits_for=change.waits)
        return (
            replace(waits, steps=(Offered(steps.OPEN_GOAL, about=change.way_task or change.way),))
            if change.way
            else waits
        )
    if change.looks:
        return replace(found, own=steps.FIND_CHANGE)
    if "tries" in facts.unread:
        return found
    if facts.now - stop.at < CHANGE_FOR and steps.RUN_AGAIN in facts.own_left:
        return replace(found, waits_for=("default_branch",))
    # A start over would begin from a base that has no such change.
    wanted = [each for each in _shaped((steps.EDIT_ISSUE,), facts) if each != steps.START_OVER]
    asked = [each for each in wanted if _applies(each, stop, found, facts)]
    merged = Offered(steps.RUN_AGAIN, label="The change it needs is merged, run it again")
    return replace(found, steps=(*_named(*asked), merged))


def _listed(stop: Stop, row: table.Row, facts: Facts, found: Next) -> Next:
    """The row's own step of Muxxy's, and a person's steps in order. A one-off or an outage that Muxxy tries again itself
    offers nothing until it has."""
    used = _used(stop, facts)
    if row.fails and all(offer.when == table.ONCE and offer.step in used for offer in row.offers):
        return _failed(facts, found)
    own = "" if found.state == UNREADABLE else _own(stop, row, facts, found, used)
    if own and row.condition in (conditions.NOTHING, conditions.SYSTEM_DOWN):
        return replace(found, own=own)
    wanted = [offer.step for offer in row.offers if _wanted(offer, used, found, facts)]
    listed = [step for step in _shaped(wanted, facts) if _applies(step, stop, found, facts)]
    if found.state == UNREADABLE:
        listed = [step for step in listed if not steps.starts(step)]
    return replace(found, own=own, steps=_named(*listed))


def _failed(facts: Facts, found: Next) -> Next:
    """A stop whose steps are used: a defect of Muxxy's or a failure it cannot read, so a sysadmin's."""
    assert found.stop is not None
    state = conditions.state(conditions.MUXXY_FAILED, found.stop, facts)
    found = replace(found, condition=conditions.MUXXY_FAILED, state=state, says=conditions.MUXXY_FAILED)
    if state == OVER:
        return _goes_on(facts, found, table.MUXXY_FAILED.over)
    return replace(found, steps=_named(*(offer.step for offer in table.MUXXY_FAILED.offers)))


def _own(stop: Stop, row: table.Row, facts: Facts, found: Next, used: set[str]) -> str:
    """Muxxy's own next step in this row: the first that applies and that today's rules leave a try for. A person's send
    back gives Muxxy its tries again, and one that then stopped the same way is no reason to spend them."""
    if facts.asks or facts.status == stops.CANCELED:
        return ""
    left = facts.own_left - {step for step in _TRIES if step in used}
    may = [step for step in _shaped(row.own, facts) if step in left and _applies(step, stop, found, facts)]
    return may[0] if may else ""


def _wanted(offer: table.Offer, used: set[str], found: Next, facts: Facts) -> bool:
    """Whether the row offers this step now, by what the table says of it."""
    if offer.step == steps.MERGE_AS_IS and offer.step in used:
        return False
    if offer.when == table.ONCE:
        return offer.step not in used
    if offer.when == table.NO_STRONGER:
        return not _stronger(found, facts)
    if offer.when == table.REVIEWED:
        return facts.review_passed
    return facts.findings_left if offer.when == table.LEFT else True


def _shaped(wanted: Iterable[str], facts: Facts) -> list[str]:
    """The steps as they are for this task. On an open pull request a stronger model fixes that, and an edit of the issue
    gives way to the pull request and a start over, since the run after it would go on with the old change. A task
    whose merge would be refused by its status goes back through its review, which brings the base in."""
    found: list[str] = []
    for step in wanted:
        if step == steps.STRONGER and facts.pull:
            found.append(steps.FIX_STRONGER)
        elif step == steps.EDIT_ISSUE and facts.pull:
            found += [steps.OPEN_PULL_REQUEST, steps.START_OVER]
        elif step == steps.RESOLVE_AND_MERGE and facts.status in ("failed", stops.CANCELED):
            found.append(steps.RUN_AGAIN)
        else:
            found.append(step)
    return list(dict.fromkeys(found))


def _applies(step: str, stop: Stop, found: Next, facts: Facts) -> bool:
    """Whether the step can do anything for this task, and its route would take it."""
    parked = facts.status == "review_unresolved"
    if step in (steps.STRONGER, steps.FIX_STRONGER):
        return _stronger(found, facts) and (step == steps.STRONGER) != bool(facts.pull)
    if step == steps.SPLIT:
        return facts.issue and facts.too_big and not facts.pull
    if step in (steps.EDIT_ISSUE, steps.RUN_NEW_TEXT):
        return facts.issue and not facts.pull
    if step == steps.SPEND_MORE:
        return bool(facts.more_usd)
    if step == steps.START_OVER:
        return bool(facts.pull) and facts.muxxys and stop.reason_kind != table.FIX_OF_MERGED
    if step in (steps.MERGE, steps.MERGE_AS_IS):
        return _may_merge(facts)
    if step == steps.RESOLVE_AND_MERGE:
        return parked and facts.pull == "open" and not facts.review_only
    if step == steps.REOPEN_PULL_REQUEST:
        return parked
    if step == steps.OPEN_PULL_REQUEST or step in _ON_A_PULL_REQUEST:
        return facts.pull == "open"
    return True


def _stronger(found: Next, facts: Facts) -> bool:
    """Whether a stronger model is left to try. A task past its size's turns gets none: it is too big for any."""
    return facts.stronger and not (found.condition == conditions.TOO_BIG and facts.over_turns)


def _may_merge(facts: Facts) -> bool:
    """Whether the merge route takes the task, and nothing a review found stands against its merge."""
    if facts.review_only or facts.insecure or "reviews" in facts.unread:
        return False
    return facts.status == "review_unresolved" and facts.pull == "open"


# What was tried.


def tries(stop: Stop, streak: Sequence[Stop], after: Sequence[dict[str, Any]]) -> list[Stop]:
    """The stops of the streak that something was tried after: at this commit of the work, for a stop on a pull request.
    A start that was canceled counts only when it was tried (stops.tried). after: the runs since the stop."""
    again = [each for each in streak if each.id != stop.id or each.at != stop.at]
    if stops.tried(stop, after):
        again.append(stop)
    if stop.pr_url:
        again = [each for each in again if None in (each.work_sha, stop.work_sha) or each.work_sha == stop.work_sha]
    return again


def _used(stop: Stop, facts: Facts) -> set[str]:
    """The steps used once already in the streak."""
    again = tries(stop, facts.streak, facts.after)
    used = {steps.FIX_AGAIN, steps.RESOLVE_AND_MERGE, steps.SPEND_AGAIN} if again else set()
    if any(each.answered_at is not None and each.answered_who != stops.MUXXY for each in again):
        used |= {steps.RUN_AGAIN, steps.RERUN_CHECK, steps.REVIEW_AGAIN}
    if any(each.answered_by in (steps.MERGE, steps.MERGE_AS_IS) for each in again):
        # Its merge was asked for at this work already, and what stopped it then stopped it again.
        used.add(steps.MERGE_AS_IS)
    return used


def _untried_first(stop: Stop, facts: Facts, found: Next) -> Next:
    """A start that was canceled before it was tried comes first again."""
    if facts.status != stops.CANCELED or not stop.answered_by or stops.tried(stop, facts.after):
        return found
    [wanted] = _shaped((stop.answered_by,), facts)[:1]
    first = [each for each in found.steps if each.step == wanted]
    return replace(found, steps=(*first, *(each for each in found.steps if each.step != wanted)))


# The rules before any step.


def _starts_itself(facts: Facts) -> bool:
    """Whether Muxxy starts the task once its condition is over. At Ask, and after a cancel that was a decision, only
    when a press asked for it. A sysadmin's press starts no task that a person canceled."""
    decided = facts.status == stops.CANCELED and facts.ended_by in (stops.PERSON, stops.SWITCH, stops.PULL_REQUEST)
    if not decided and not facts.asks:
        return True
    return bool(facts.press) and not (decided and steps.STEPS[facts.press].by == steps.SYSADMIN)


def _pull_first(stop: Stop | None, facts: Facts, found: Next) -> Next:
    """The step that the pull request's own state puts first. None is, before anything has read why the task stopped: the
    run would stop on the same thing."""
    if found.reads_as == table.UNREAD:
        return found
    held = found.state != OVER
    if facts.pull == "closed" and found.reads_as != "pull_left_closed":
        # A start over would stop on the same thing while a key, a setting or the change it needs is missing.
        waits = found.condition == conditions.CHANGE_NOT_MERGED and bool(found.waits_for or found.own)
        may = facts.muxxys and (stop is None or stop.reason_kind != table.FIX_OF_MERGED)
        may = may and not (held and (found.condition in _MISSING or waits))
        kept = [each for each in found.steps if not steps.starts(each.step) and each.step != steps.OPEN_PULL_REQUEST]
        if may:
            return replace(found, says=PULL_CLOSED, own="", waits_for=(), steps=_named(steps.START_OVER))
        own = found.own if found.own == steps.FIND_CHANGE else ""
        return replace(found, says=found.says if held else PULL_CLOSED, own=own, steps=tuple(kept))
    if facts.pull != "open" or found.condition == conditions.HELD:
        return found
    if facts.review_passed and facts.review_only:
        # The review was the whole task, so another run would pay for the same verdict.
        return replace(found, own="", steps=_named(steps.OPEN_PULL_REQUEST))
    if facts.review_passed and not facts.insecure:
        if held and found.condition in _NO_MERGE:
            return found
        if _may_merge(facts):
            # The review passed here, so another would pay for the same verdict.
            others = [each for each in found.steps if each.step not in (steps.REVIEW_AGAIN, steps.RUN_AGAIN)]
            own = steps.MERGE if facts.merges and _starts_itself(facts) else ""
            return replace(found, own=own, steps=_first(steps.MERGE, others))
        if found.own == steps.RUN_AGAIN or (held and found.condition in _NO_WAY_BACK):
            return found
        others = [each for each in found.steps if each.step != steps.REVIEW_AGAIN]
        return replace(found, own="", steps=_first(steps.RUN_AGAIN, others))
    if facts.pushed and not (held and found.condition in _MISSING):
        own = steps.REVIEW_AGAIN if found.own and steps.REVIEW_AGAIN in facts.own_left else ""
        return replace(found, own=own, steps=_first(steps.REVIEW_AGAIN, found.steps))
    return found


def _startable(facts: Facts, found: Next) -> Next:
    """Leaves out each step that starts a run while none may start, and each that rests on what could not be read."""
    says = ""
    waits: tuple[str, ...] = ()
    runs = facts.goal in _RUNNING_GOALS or (facts.goal == "met" and facts.set_aside)
    if not runs and "goal" not in facts.unread:
        says = GOAL_WAITS
    elif facts.switch and "switch" not in facts.unread:
        says = SWITCHED_OFF
    elif facts.down:
        says, waits = SYSTEM_DOWN, tuple(sorted(facts.down))
    unread = {*found.unread, *facts.unread, *((found.condition,) if found.state == UNREADABLE else ())}
    no_actions = facts.actions_down and "systems" not in facts.unread

    def stays(step: str) -> bool:
        return not (says and steps.starts(step)) and not rests_on(step, unread)

    def goes(step: str) -> bool:
        return stays(step) and not (no_actions and step in _ON_ACTIONS)

    if not says and no_actions and any(stays(step) and not goes(step) for step in (*found.names, found.own) if step):
        waits = ("github_actions",)
    kept = tuple(each for each in found.steps if goes(each.step))
    own = found.own if found.own and goes(found.own) else ""
    left_out = len(kept) < len(found.steps) or own != found.own
    if waits and not says and not kept and not own:
        says = SYSTEM_DOWN
    if says and left_out:
        found = replace(found, says=says)
    elif left_out and not kept and not own:
        found = replace(found, says=NOT_READ)
    if left_out:
        found = replace(found, waits_for=tuple(dict.fromkeys((*found.waits_for, *waits))))
    return replace(found, steps=kept, own=own, unread=tuple(sorted(unread)))


def rests_on(step: str, unread: Collection[str]) -> set[str]:
    """Which of these facts, which could not be read, leave the step out."""
    if steps.starts(step):
        return {name for name in unread if step in _ONLY.get(name, (step,))}
    return {name for name in _NEEDS.get(step, ()) if name in unread}


def _with_room(facts: Facts, found: Next) -> Next:
    """What is left when the goal has no room for a run: the steps whose own first run it still covers, and those that
    start none. The goal's budget comes first when a run it does not cover would have."""
    if "room" in facts.unread:
        return found

    def lacks(step: str) -> bool:
        return steps.starts(step) and not facts.room_for(step)

    if not any(lacks(step) for step in (steps.RUN_AGAIN, *found.names, found.own) if step):
        return found
    short = "ceiling" if facts.at_ceiling else "goal"
    raises = Offered(steps.OPEN_SETTING, steps.SYSADMIN) if facts.at_ceiling else Offered(steps.RAISE_GOAL_BUDGET)
    first = found.own or (found.steps[0].step if found.steps else "")
    kept = tuple(
        raises if each.step == steps.RAISE_GOAL_BUDGET else each for each in found.steps if not lacks(each.step)
    )
    if first and lacks(first):
        others = tuple(each for each in kept if each.step != raises.step)
        return replace(found, own="", says=NO_ROOM, steps=(raises, *others), short=short)
    return replace(found, steps=kept, short=short)


def _whose(facts: Facts, found: Next) -> Next:
    """Who has the task. When no step is left, and nobody else has it, what is left is a new task."""
    amounts = {steps.SPEND_AGAIN: facts.limit_usd, steps.SPEND_MORE: facts.more_usd}
    priced = tuple(replace(each, usd=amounts.get(each.step, "")) for each in found.steps)
    found = replace(found, steps=priced, cancel=_cancelable(facts))
    if found.own:
        return replace(found, who=MUXXY)
    if found.steps:
        return replace(found, who=SYSADMIN if found.steps[0].by == steps.SYSADMIN else OWNER)
    if found.says == GOAL_WAITS:
        return replace(found, who=GOAL)
    if found.waits_for or found.unread or found.says == SWITCHED_OFF:
        return replace(found, who=WAIT)
    return replace(found, says=NEW_TASK, who=NOBODY)


def _named(*names: str) -> tuple[Offered, ...]:
    return tuple(Offered(name, steps.STEPS[name].by) for name in names)


def _first(step: str, others: Sequence[Offered]) -> tuple[Offered, ...]:
    return (*_named(step), *(each for each in others if each.step != step))
