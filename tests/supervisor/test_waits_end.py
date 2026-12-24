"""Every wait of the Task Manager's ends (first principle 1).

A task whose run needs a change that has not merged runs again once the default branch has moved past the commit its
run started from, whoever merged what, as one of its tries. A wait that no outside system ends goes stale after
loop.WAIT_LONGEST and asks a person, naming what it waited for: one rule (rules.GOES_STALE) for every such wait. The
other waits end by themselves (rules.ENDS_ITSELF)."""

import dataclasses
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from meta_harness import db, migrations, said
from meta_harness.passes import Woken
from meta_harness.planner import actions, store as goal_store
from meta_harness.supervisor import explain, failures, first_change, ledger, loop, moves, rules, standing
from meta_harness.supervisor.loop import WAIT_LONGEST, Supervisor
from meta_harness.supervisor.rules import Facts, decide

from .kept import keep
from .test_loop import Events, Host, Tasks, Workflows, _goal, _standing

CHANGE = "the pagination API that issue 412 adds"
WAITS = Facts(
    "failed",
    goal="active",
    failure=failures.TRANSIENT,
    lift=failures.WAIT,
    unmerged=True,
    change=CHANGE,
    retry_due=True,
)
LEVELS = ("standard", "full", "yolo")


@pytest.mark.parametrize("level", LEVELS)
def test_a_task_whose_run_needs_a_change_waits_for_the_base_to_move_and_names_the_change(level: str):
    decision = decide(dataclasses.replace(WAITS, autonomy=level))

    assert (decision.owner, decision.action, decision.kind) == ("supervisor", "wait", "waits_for_work")
    assert decision.facts == {"change": CHANGE}
    text = said.say(decision.reason, {"detail": "low"}, decision.kind, decision.facts).text
    assert text == (
        f"The task needs another change merged first: {CHANGE}. Muxxy goes on with it once the default branch changes."
    )


@pytest.mark.parametrize("level", LEVELS)
def test_once_the_base_moved_it_runs_again_as_one_of_its_tries_and_asks_nobody(level: str):
    moved = dataclasses.replace(WAITS, autonomy=level, base_moved=True)

    decision = decide(moved)

    assert (decision.owner, decision.action, decision.kind) == ("supervisor", "retry", "waits_for_work_rerun")
    assert not decision.ask and not decision.moves
    assert rules.RULES[decision.kind].limit == "drives_left", "each rerun is a drive, which the usual limit stops"
    used = decide(dataclasses.replace(moved, drives_left=False))
    assert used.action != "retry", "with no tries left it does not run again"


def test_a_goal_that_asks_first_is_asked_before_the_rerun():
    decision = decide(dataclasses.replace(WAITS, autonomy="ask", base_moved=True))
    assert (decision.owner, decision.kind, decision.moves[0]) == ("operator", "asked_first", "retry")


def test_with_the_base_unmoved_for_a_day_a_person_is_asked_and_the_change_named():
    decision = decide(dataclasses.replace(WAITS, stale=True))

    assert (decision.owner, decision.situation, decision.kind) == ("operator", *(["waits_for_work_stale"] * 2))
    assert decision.moves == ("retry", "edit_issue", "cancel")
    assert "has not changed in a day" in decision.reason
    assert decision.facts == {"change": CHANGE}
    text = said.say(decision.reason, {"detail": "low"}, decision.kind, decision.facts).text
    assert text == (
        f"The task still needs another change merged first: {CHANGE}. Retry it once that change is on the default "
        "branch, or edit its issue to do without it."
    )
    # The base moving still ends it: the change may be there now.
    assert decide(dataclasses.replace(WAITS, stale=True, base_moved=True)).kind == "waits_for_work_rerun"


def test_a_stale_wait_is_set_aside_where_the_goal_asks_nobody_and_its_sentence_names_the_change():
    for level in ("full", "yolo"):
        decision = decide(dataclasses.replace(WAITS, stale=True, autonomy=level))
        assert (decision.owner, decision.situation) == ("planner", rules.SET_ASIDE), level
        assert decision.facts["cause"] == "waits_for_work_stale"
        text = said.say(decision.reason, {"detail": "low"}, decision.kind, decision.facts).text
        assert CHANGE in text, text


def test_with_no_tries_left_a_person_is_asked_at_once():
    decision = decide(dataclasses.replace(WAITS, drives_left=False))
    assert (decision.owner, decision.kind) == ("operator", "waits_for_work_stale")
    assert "it has no tries left" in decision.reason
    assert decide(dataclasses.replace(WAITS, drives_left=False, base_moved=True)).kind == "waits_for_work_stale"


def test_a_stale_waits_card_says_the_persons_step():
    task = {
        "status": "failed",
        "status_reason": f"run 1 needs work that is not on the base branch yet: {CHANGE}",
        "reason_kind": "needs_work",
        "reason_facts": {"run": 1, "change": CHANGE},
    }
    assert explain.diagnose(task)["fix"] == said.KINDS["waits_for_work"].next
    stale = explain.diagnose(task, "waits_for_work_stale")
    assert stale["fix"] == said.KINDS["waits_for_work_stale"].next
    assert CHANGE in stale["cause"], "the card names the change the run needs"


def test_a_stale_wait_asks_the_person_in_their_needs_and_a_live_one_does_not():
    task = {
        "id": "t-1",
        "status": "failed",
        "status_reason": f"run 1 needs work that is not on the base branch yet: {CHANGE}",
        "reason_kind": "needs_work",
        "reason_facts": {"run": 1, "change": CHANGE},
    }
    waiting = {**task, "standing": {"owner": "supervisor", "situation": "waits_for_work"}}
    stale = {**task, "standing": {"owner": "operator", "situation": "waits_for_work_stale"}}
    assert not actions.waits_on_operator(waiting) and actions.after_failure(waiting) == ""
    assert actions.waits_on_operator(stale) and actions.after_failure(stale) == "retry"


NAMED = dataclasses.replace(WAITS, change_issue="o/r#8", base_moved=True)


@pytest.mark.parametrize("status", ["failed", "review_unresolved"])
@pytest.mark.parametrize("level", LEVELS)
def test_a_task_waits_for_the_issue_that_makes_its_change_and_no_other_merge_runs_it_again(level: str, status: str):
    facts = dataclasses.replace(NAMED, status=status, pull="open", number=7, autonomy=level, stale=True)

    decision = decide(facts)

    assert (decision.owner, decision.action, decision.kind) == ("supervisor", "wait", "waits_for_issue")
    assert decision.facts == {"change": CHANGE, "key": "o/r#8"}
    text = said.say(decision.reason, {"detail": "low"}, decision.kind, decision.facts).text
    assert text == (
        "The task needs another change merged first, and o/r#8 makes it. Muxxy goes on with the task once o/r#8 closes."
    )


@pytest.mark.parametrize("status", ["failed", "review_unresolved"])
def test_an_issue_that_makes_the_change_and_that_nothing_works_on_is_asked_about(status: str):
    facts = dataclasses.replace(NAMED, status=status, pull="open", blocker="o/r#8")

    stuck = decide(dataclasses.replace(facts, dependency="stuck"))
    unheld = decide(dataclasses.replace(facts, dependency="unheld"))
    aside = decide(dataclasses.replace(facts, dependency="aside"))
    circle = decide(dataclasses.replace(facts, dependency="circle"))
    down = decide(dataclasses.replace(facts, blocked_by="github_actions"))

    assert (stuck.owner, stuck.kind) == ("operator", "blocked_on_stuck")
    assert (unheld.owner, unheld.kind) == ("operator", "blocked_on_unheld")
    assert (aside.owner, aside.kind) == ("operator", "blocked_on_aside")
    assert (circle.owner, circle.kind) == ("operator", "blocked_on_circle")
    assert (down.owner, down.kind) == ("outside", "blocked_on_outside")


def test_while_the_planner_finds_the_issue_no_merge_runs_the_task_again_and_that_wait_goes_stale():
    facts = dataclasses.replace(WAITS, change_due=True, base_moved=True)
    decision = decide(facts)
    assert (decision.owner, decision.action, decision.kind) == ("supervisor", "wait", "waits_for_work_named")
    assert decide(dataclasses.replace(facts, stale=True)).kind == "waits_for_work_stale"


def test_a_stopped_review_goes_back_to_review_once_the_change_may_be_there():
    parked = dataclasses.replace(WAITS, status="review_unresolved", pull="open", number=7)

    assert decide(parked).kind == "waits_for_work"
    back = decide(dataclasses.replace(parked, base_moved=True, retry_left=False))
    assert (back.owner, back.action, back.kind) == ("supervisor", "review", "waits_for_work_review")
    assert decide(dataclasses.replace(parked, base_moved=True, drives_left=False)).kind == "waits_for_work_stale"
    alone = decide(dataclasses.replace(parked, goal="none"))
    assert (alone.owner, alone.kind) == ("operator", "waits_for_work_stale"), "no goal's sweep sends it back to review"


def test_every_wait_no_outside_system_ends_goes_stale_by_one_rule():
    merge = Facts("ready", pull="open", goal="active", auto_merge=True, number=9)
    waits = {
        "merge_waiting": dataclasses.replace(merge, mergeable="checks_pending"),
        "merge_waits_for_base": dataclasses.replace(merge, mergeable="base_failing"),
        "merge_waits_for_review": dataclasses.replace(merge, mergeable="review_required"),
        "waits_for_work": WAITS,
    }
    assert set(waits) == set(rules.GOES_STALE)
    for situation, facts in waits.items():
        assert decide(facts).situation == situation
        stale = decide(dataclasses.replace(facts, stale=True))
        assert (stale.owner, stale.situation) == ("operator", rules.GOES_STALE[situation])
        assert stale.ask and stale.moves and stale.facts == decide(facts).facts, "it names what it waited for"


def test_a_wait_for_checks_that_never_started_ends_by_itself():
    """It is not one of the waits that go stale: after loop.CHECKS_MISSING_SECONDS the checks are restarted once,
    and after another such wait a person is asked."""
    missing = Facts("ready", pull="open", goal="active", auto_merge=True, mergeable="checks_missing", number=9)
    assert "checks_missing_waiting" in rules.ENDS_ITSELF
    assert decide(missing).situation == "checks_missing_waiting"
    restart = decide(dataclasses.replace(missing, missing_long=True))
    assert (restart.owner, restart.action) == ("supervisor", "restart_checks")
    asked = decide(dataclasses.replace(missing, missing_long=True, checks_restarted=True))
    assert (asked.owner, asked.situation) == ("operator", "checks_missing_restarted")


@pytest.fixture
def database():
    """Postgres with the tables migrated and no standing left from another test; the test skips without it."""
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE supervisor.standing, scheduler.repo_area_lock")


class BaseHost(Host):
    """The code host, with the newest commit of the default branch."""

    def __init__(self, head: str) -> None:
        super().__init__()
        self.head = head

    async def base_head(self, repo: str) -> str:
        return self.head


def _waiting(tasks: Tasks, events: Events, base: str) -> dict:
    """A task whose one run ended needs_work, started from `base`."""
    task = tasks.add(
        "failed",
        status_reason=f"run 1 needs work that is not on the base branch yet: {CHANGE}",
        reason_kind="needs_work",
        reason_facts={"run": 1, "change": CHANGE},
        status_changed_at=(datetime.now(UTC) - timedelta(minutes=10)).isoformat(),
    )
    events.stored.append({"task_id": task["id"], "event_type": "run_guidance", "payload": {"base": base}})
    return task


@pytest.mark.db
@pytest.mark.usefixtures("database")
async def test_a_waiting_task_runs_again_once_its_base_moves_and_asks_nobody():
    tasks, events, workflows = Tasks(), Events(), Workflows()
    task = _waiting(tasks, events, "a" * 40)
    now = datetime.now(UTC)

    await Supervisor(tasks, events, workflows, BaseHost("a" * 40)).pass_once(now)

    found = _standing(task["id"])
    assert (found["owner"], found["situation"]) == ("supervisor", "waits_for_work")
    assert CHANGE in found["said"]["text"]
    assert tasks.driven == []

    # Whoever merged what, the default branch moved: the task runs again from the new base, as one of its tries.
    result = await Supervisor(tasks, events, workflows, BaseHost("b" * 40)).pass_once(now + timedelta(minutes=5))

    assert result.driven == [task["id"]]
    [(driven, action, why, _)] = tasks.driven
    assert (driven, action) == (task["id"], "retry")
    assert why.startswith("the default branch moved, so the change its run needs may be there now")
    assert task["drives"] == 1 and task["id"] not in tasks.uncounted
    assert _standing(task["id"])["owner"] == "supervisor", "nobody was asked"


@pytest.mark.db
@pytest.mark.usefixtures("database")
async def test_a_wait_for_a_change_that_lasts_a_day_asks_a_person_and_names_the_change():
    tasks, events, workflows = Tasks(), Events(), Workflows()
    task = _waiting(tasks, events, "a" * 40)
    supervisor = Supervisor(tasks, events, workflows, BaseHost("a" * 40))
    start = datetime.now(UTC)
    await supervisor.pass_once(start)

    await supervisor.pass_once(start + WAIT_LONGEST + timedelta(minutes=1))

    found = _standing(task["id"])
    assert (found["owner"], found["situation"]) == ("operator", "waits_for_work_stale")
    assert CHANGE in found["said"]["text"]
    assert found["moves"] == ["retry", "edit_issue", "cancel"]
    await supervisor.pass_once(start + WAIT_LONGEST + timedelta(hours=1))
    assert _standing(task["id"])["situation"] == "waits_for_work_stale", "it stays asked while nothing changes"
    assert tasks.driven == []


@pytest.mark.db
@pytest.mark.usefixtures("database")
async def test_a_wait_with_no_recorded_base_still_ends():
    """A run that recorded no base commit gives nothing to compare: the wait goes stale and asks a person."""
    tasks, events, workflows = Tasks(), Events(), Workflows()
    task = _waiting(tasks, events, "")
    supervisor = Supervisor(tasks, events, workflows, BaseHost("b" * 40))
    start = datetime.now(UTC)
    await supervisor.pass_once(start)
    assert _standing(task["id"])["situation"] == "waits_for_work"

    await supervisor.pass_once(start + WAIT_LONGEST + timedelta(minutes=1))

    assert _standing(task["id"])["owner"] == "operator" and tasks.driven == []


@pytest.mark.db
@pytest.mark.usefixtures("database")
async def test_with_the_retry_remedy_off_a_moved_base_starts_nothing_and_a_person_is_asked_at_once(
    monkeypatch: pytest.MonkeyPatch,
):
    """The rerun is the retry remedy's. With it off, nothing would end the wait, so the Task Manager asks a person
    at once, as it does once the task has no tries left, and never runs the task again by itself."""
    monkeypatch.setattr(loop.routing, "task_policy", lambda: {"remedies": {"retry": 0}})
    tasks, events, workflows = Tasks(), Events(), Workflows()
    task = _waiting(tasks, events, "a" * 40)
    supervisor = Supervisor(tasks, events, workflows, BaseHost("b" * 40))
    start = datetime.now(UTC)
    await supervisor.pass_once(start)

    found = _standing(task["id"])
    assert (found["owner"], found["situation"]) == ("operator", "waits_for_work_stale")
    assert found["moves"] == ["retry", "edit_issue", "cancel"] and tasks.driven == []
    assert CHANGE in found["said"]["text"]

    await supervisor.pass_once(start + WAIT_LONGEST + timedelta(minutes=1))

    assert _standing(task["id"])["situation"] == "waits_for_work_stale" and tasks.driven == []


@pytest.mark.db
@pytest.mark.usefixtures("database")
async def test_a_task_that_waits_for_an_issue_goes_on_when_it_closes_and_the_events_turn_does_it():
    """The issue's close wakes the Task Manager, which goes on with the task in that turn. A merge of anything else
    before then starts no run."""
    tasks, events, workflows = Tasks(), Events(), Workflows()
    goal_id, first = _goal("active"), f"github:o/r#{uuid.uuid4().int % 10**12}"
    task = _waiting(tasks, events, "a" * 40)
    task.update(goal_id=goal_id, external_ref=f"{first}1", waits_on=[first])
    with db.connect(autocommit=True) as conn:
        goal_store.save_link(conn, first, goal_id, "o/r", "open", [], None)
        goal_store.save_link(conn, task["external_ref"], goal_id, "o/r", "open", [], task["id"])
    keep(task)
    supervisor = Supervisor(tasks, events, workflows, BaseHost("b" * 40))
    start = datetime.now(UTC)
    await supervisor.pass_once(start)

    found = _standing(task["id"])
    assert (found["owner"], found["situation"]) == ("supervisor", "waits_for_issue")
    assert first.removeprefix("github:") in found["said"]["text"]
    await supervisor.pass_once(start + WAIT_LONGEST + timedelta(hours=1))
    assert _standing(task["id"])["situation"] == "waits_for_issue" and tasks.driven == []

    with db.connect(autocommit=True) as conn:
        goal_store.save_link(conn, first, goal_id, "o/r", "closed", [], None)
    closed = Woken.by({"event_type": "issue_closed", "goal_id": None, "payload": {"ref": first}})
    result = await supervisor.pass_once(start + WAIT_LONGEST + timedelta(hours=2), closed)

    assert result.driven == [task["id"]] and tasks.driven[0][1] == "retry"


@dataclasses.dataclass
class Waits:
    """A stopped task of an active goal that waits for the issue `first`, with the Task Manager that reads it."""

    tasks: Tasks
    goal_id: str
    first: str
    task: dict
    supervisor: Supervisor
    start: datetime

    def link(self, state: str = "open", task_id: str | None = None, **fields: str) -> None:
        with db.connect(autocommit=True) as conn:
            goal_store.save_link(conn, self.first, self.goal_id, "o/r", state, [], task_id)
            for name, value in fields.items():
                conn.execute(f"UPDATE planner.issue_link SET {name} = %s WHERE ref = %s", (value, self.first))

    def goal(self, status: str) -> None:
        with db.connect(autocommit=True) as conn:
            conn.execute("UPDATE planner.goal SET status = %s WHERE id = %s", (status, self.goal_id))

    def tried(self) -> None:
        """The planner's try to find or file the change failed."""
        task = self.task
        ledger.write(
            {
                **{"task_id": task["id"], "ref": task["external_ref"], "goal_id": self.goal_id, "outcome": "failed"},
                **{"situation": "waits_for_work", "remedy": first_change.REMEDY, "try": 1, "of": 1, "error": "none"},
                **{"because": first_change.because(task), "did": "looked", "next": "waits"},
            }
        )

    async def stands(self, minutes: int, woken: Woken | None = None) -> dict:
        at = self.start + timedelta(minutes=minutes)
        await (self.supervisor.pass_once(at, woken) if woken else self.supervisor.pass_once(at))
        with db.connect(autocommit=True) as conn:
            found = standing.for_tasks(conn, [self.task["id"]])[self.task["id"]]
        self.task["standing"] = found
        return found


@pytest.fixture
def waits(database) -> Waits:
    tasks, events, goal_id = Tasks(), Events(), _goal("active")
    first = f"github:o/r#{uuid.uuid4().int % 10**12}"
    task = _waiting(tasks, events, "a" * 40)
    task.update(goal_id=goal_id, external_ref=f"{first}1", waits_on=[first])
    with db.connect(autocommit=True) as conn:
        goal_store.save_link(conn, task["external_ref"], goal_id, "o/r", "open", [], task["id"])
    # The default branch never moves, as when the change is another repo's: only the issue ends the wait.
    supervisor = Supervisor(tasks, events, Workflows(), BaseHost("a" * 40))
    return Waits(tasks, goal_id, first, task, supervisor, datetime.now(UTC))


@pytest.mark.db
async def test_a_close_while_the_goal_is_paused_still_counts_once_it_resumes(waits: Waits):
    waits.link()
    assert (await waits.stands(0))["situation"] == "waits_for_issue"
    waits.goal("paused")
    waits.link("closed")
    await waits.stands(1)
    assert waits.tasks.driven == []

    waits.goal("active")
    await waits.stands(2)

    assert [drive[1] for drive in waits.tasks.driven] == ["retry"]


@pytest.mark.db
async def test_a_stuck_issue_asks_in_the_same_words_everywhere_and_its_close_runs_the_task_again(waits: Waits):
    """The needs list offers the task's page and not a retry, which would stop the same way, and the task's card gives
    the step the Task Manager asks for. A person finishing the issue by hand ends the wait."""
    other = waits.tasks.add(
        "failed", status_reason="run 1 changed nothing", reason_kind="nothing_changed", reason_facts={}
    )
    other.update(goal_id=waits.goal_id, external_ref=waits.first)
    other["status_changed_at"] = (waits.start - timedelta(days=3)).isoformat()
    waits.link(task_id=other["id"])
    await waits.stands(0)
    found = await waits.stands(1)

    name = waits.first.removeprefix("github:")
    step = f"Retry or fix the task of {name} from the goal's page, and this one goes on once {name} closes."
    assert (found["owner"], found["situation"]) == ("operator", "blocked_on_stuck") and step in found["said"]["text"]
    assert actions.after_failure(waits.task) == "open_task"
    assert explain.diagnose(waits.task, found["situation"])["fix"] == step
    assert moves.served(found, waits.task)["diagnosis"]["fix"] == step

    other["status"] = "closed"
    waits.link("closed", task_id=other["id"])
    await waits.stands(2)

    assert waits.task["id"] in [drive[0] for drive in waits.tasks.driven]


@pytest.mark.db
async def test_an_issue_nothing_will_close_asks_a_person_at_once(waits: Waits):
    waits.link(held_reason="opened by eve", held_kind="outsider", set_aside="opened by eve")
    found = await waits.stands(0)
    assert (found["owner"], found["said"]["kind"]) == ("operator", "blocked_on_aside")

    waits.link(goal_id=_goal("canceled"))
    found = await waits.stands(1)
    assert (found["owner"], found["said"]["kind"]) == ("operator", "blocked_on_unheld")
    assert found["moves"] == ["open_goal", "cancel"] and waits.tasks.driven == []


@pytest.mark.db
@pytest.mark.parametrize("status", ["planning", "reviewing", "paused", "stalled", "budget_exhausted"])
@pytest.mark.parametrize("stopped", [True, False], ids=["stopped", "blocked"])
async def test_an_issue_an_open_goal_has_is_not_in_the_way(waits: Waits, status: str, stopped: bool):
    """Its goal takes it up by itself, or is held where its own page says so. At YOLO a task asked about here would be
    set aside, and its goal could end without it."""
    if not stopped:
        waits.task.update(status="blocked", depends_on=[waits.first], reason_kind=None, reason_facts=None)
    waits.link(goal_id=_goal(status))
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET autonomy = 'yolo' WHERE id = %s", (waits.goal_id,))

    assert (await waits.stands(0))["situation"] == ("waits_for_issue" if stopped else "blocked")


@pytest.mark.db
async def test_two_tasks_that_wait_on_each_other_ask_a_person_and_an_edit_ends_it(waits: Waits):
    """The other issue is another goal's, and its plan has it wait for this task's own. Neither would ever go on."""
    own = waits.task["external_ref"]
    waits.link(goal_id=_goal("active"))
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET depends_on = %s WHERE ref = %s", ([own], waits.first))

    found = await waits.stands(0)

    name = waits.first.removeprefix("github:")
    assert (found["owner"], found["situation"]) == ("operator", "blocked_on_circle")
    assert found["said"]["text"].startswith(f"The task waits on {name}, which waits on this task.")
    waits.link()
    assert (await waits.stands(1))["situation"] == "waits_for_issue"

    # The same when its goal starts only once this task's goal ends.
    later = _goal("paused")
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET start_after = %s WHERE id = %s", ([waits.goal_id], later))
    waits.link(goal_id=later)
    assert (await waits.stands(2))["situation"] == "blocked_on_circle"


@pytest.mark.db
@pytest.mark.parametrize("left", ["removed from its goal", "its goal ended"])
async def test_a_record_that_may_be_old_is_not_what_a_stopped_task_waits_for(waits: Waits, left: str):
    """The planner found nothing open for the stop: the issue closed in its tracker after it left its goal, which no
    record here says. The default branch moved, so the task goes on, and no person is asked to close that issue."""
    waits.link(goal_id=_goal("canceled")) if left == "its goal ended" else waits.link(dropped="true")
    with db.connect(autocommit=True) as conn:
        goal_store.save_link(
            conn, waits.task["external_ref"], waits.goal_id, "o/r", "open", [waits.first], waits.task["id"]
        )
    waits.task["waits_on"] = None
    waits.tried()

    waits.supervisor.host.head = "b" * 40

    await waits.stands(0)

    assert [drive[1] for drive in waits.tasks.driven] == ["retry"]


@pytest.mark.db
async def test_an_issue_set_aside_is_named_where_the_goal_asks_nobody(waits: Waits):
    """The task is set aside in turn, in the words a person would be asked with."""
    waits.link(held_reason="too large", held_kind="size", set_aside="too large")
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET autonomy = 'yolo' WHERE id = %s", (waits.goal_id,))

    found = await waits.stands(0)

    name = waits.first.removeprefix("github:")
    assert (found["owner"], found["situation"]) == ("planner", rules.SET_ASIDE)
    assert f"The task waits on {name}, which its goal set aside before it started." in found["said"]["text"]


@pytest.mark.db
async def test_a_task_that_stops_again_still_waits_for_the_issue_its_plan_names(waits: Waits):
    """A new stop clears what the task waited for (tasks/store.py set_status), and the planner has not looked yet. The
    default branch moved meanwhile, which is no reason to run it."""
    waits.link()
    with db.connect(autocommit=True) as conn:
        goal_store.add_plan_wait(conn, waits.goal_id, waits.task["external_ref"], waits.first)
    waits.task["waits_on"] = None
    keep(waits.task)
    waits.supervisor.host.head = "b" * 40

    assert (await waits.stands(0))["situation"] == "waits_for_issue" and waits.tasks.driven == []

    # Its close reaches the task by that name too, and the task goes on once the planner has noted the close.
    waits.link("closed")
    closed = Woken.by({"event_type": "issue_closed", "goal_id": None, "payload": {"ref": waits.first}})
    assert (await waits.stands(1, closed))["said"]["kind"] == "waits_for_work_named" and waits.tasks.driven == []
    waits.task["waits_on"] = []
    await waits.stands(2)
    assert [drive[1] for drive in waits.tasks.driven] == ["retry"]


@pytest.mark.db
async def test_a_wait_with_nothing_closed_runs_nothing_again(waits: Waits):
    """The planner's try for the change failed, so the task waits on no issue. Nothing was merged either."""
    waits.link()
    await waits.stands(0)
    waits.task["waits_on"] = None
    waits.tried()

    found = await waits.stands(1)

    assert (found["situation"], found["said"]["kind"]) == ("waits_for_work", "waits_for_work")
    assert waits.tasks.driven == []


@pytest.mark.db
async def test_the_closes_event_reaches_the_task_after_the_planner_took_the_issue_off_it(waits: Waits):
    waits.link()
    keep(waits.task)
    await waits.stands(0)
    waits.link("closed")
    waits.task["waits_on"] = []

    closed = Woken.by({"event_type": "issue_closed", "goal_id": None, "payload": {"ref": waits.first}})
    await waits.stands(1, closed)

    assert [drive[1] for drive in waits.tasks.driven] == ["retry"]
