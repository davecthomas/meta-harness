"""A change that a stopped task waits for reaches that task at once, and no task that waits for another one.

Each test here has the timer far away: a turn runs only for the event given."""

import functools
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import goal_rows
import httpx
import pytest
from psycopg.rows import dict_row

from meta_harness import ai, db, outside, problems, signals, user_keys, waits
from meta_harness.events import store as event_store
from meta_harness.health import checks
from meta_harness.passes import Woken
from meta_harness.planner import check_limits, github_api, muxxy_devs, store as goal_store, updates, user_keys_api
from meta_harness.run_service import checks_again, routing
from meta_harness.supervisor import diagnose, first_change, ledger
from meta_harness.supervisor.loop import Supervisor, _Read
from meta_harness.work import Work

from .kept import KeptTasks
from .test_loop import Events, Host, Workflows, clean, migrated  # noqa: F401 - fixtures

pytestmark = pytest.mark.db

PAT, SAM = "pat@example.com", "sam@example.com"
LIMIT = {"check": "ci", "limit_seconds": 600, "usual_seconds": 550}
STOPPED, RULE = "stopped", "rule"


class OpenHost(Host):
    """The code host: each pull request is open and conflicts, and the App reaches no repo."""

    def __init__(self) -> None:
        super().__init__()
        self.head = "a" * 40

    async def base_head(self, repo: str) -> str:
        return self.head

    async def app_grants(self, repo: str) -> dict[str, str] | None:
        return None


@dataclass
class World:
    """Two tasks alike but for the person, issue, repo or goal they wait on, and the Task Manager that has them."""

    tasks: KeptTasks = field(default_factory=KeptTasks)
    events: Events = field(default_factory=Events)
    host: OpenHost = field(default_factory=OpenHost)
    supervisor: Supervisor = field(init=False)
    # Each task's goal, its issue and its repo.
    goals: dict[str, str] = field(default_factory=dict)
    refs: dict[str, str] = field(default_factory=dict)
    repos: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.supervisor = Supervisor(self.tasks, self.events, Workflows(), self.host)

    def stopped(
        self, owner: str, kind: str, facts: dict[str, Any] | None = None, pull: int = 0, reason: str = "", **goal: Any
    ) -> str:
        """A stopped task of an issue, in a goal and a repo of its own. The goal asks before each step, so today's rules
        start nothing by themselves, unless the test says otherwise."""
        repo, number = f"o/r{uuid.uuid4().hex[:8]}", uuid.uuid4().int % 10**9
        ref, url = f"github:{repo}#{number}", f"https://github.com/{repo}/pull/{pull}" if pull else ""
        with db.connect(autocommit=True) as conn:
            goal_id = goal_rows.insert(conn, owner, repos=[repo], label=None, **{"autonomy": "ask", **goal})
        task_id = self.tasks.stopped(kind, reason, facts, pr_url=url, repo=repo, goal_id=goal_id, external_ref=ref)
        with db.connect(autocommit=True) as conn:
            goal_store.save_link(conn, ref, goal_id, repo, "open", [], task_id=task_id)
            # A minute ago. The database's clock dates it, and may be some milliseconds off the one that dates a read.
            conn.execute(
                "UPDATE tasks.task SET status_changed_at = status_changed_at - interval '1 minute' WHERE id = %s",
                (task_id,),
            )
            conn.execute("UPDATE tasks.stop SET at = at - interval '1 minute' WHERE task_id = %s", (task_id,))
        self.goals[task_id], self.refs[task_id], self.repos[task_id] = goal_id, ref, repo
        if pull:
            self.host.pulls[pull], self.host.raw[pull] = "open", {"mergeable": False, "mergeable_state": "dirty"}
        return task_id

    def two(self, kind: str, facts: dict[str, Any] | None = None, pulls: bool = False, **goal: Any) -> tuple[str, str]:
        first = self.stopped(PAT, kind, facts, 11 if pulls else 0, **goal)
        return first, self.stopped(SAM, kind, facts, 12 if pulls else 0, **goal)

    def waits_on(self, task_id: str, refs: list[str]) -> None:
        with db.connect(autocommit=True) as conn:
            from meta_harness.tasks import store

            store.set_waits_on(conn, task_id, refs)

    async def hears(self, event_type: str, version: int = 1, **event: Any) -> int:
        """Runs the turn that this event wakes, once the event passes its schema. Returns how many tasks it looked at."""
        payload = event.get("payload") or {}
        new = event_store.NewEvent(uuid.uuid4(), event_type, version, datetime.now(UTC), "test", payload=payload)
        event_store.validate(new)
        told = {"event_type": event_type, "goal_id": None, "task_id": None, "actor": None, "payload": payload, **event}
        return (await self.supervisor.pass_once(woken=Woken.by(told))).looked_at


def _saved(task_id: str) -> dict[str, Any]:
    with db.connect(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute("SELECT * FROM supervisor.standing WHERE task_id = %s", (task_id,)).fetchone()
        assert row is not None
        return row


def _steps(task_id: str) -> list[str]:
    """The steps a person was last offered, by name."""
    return [each["step"] for each in _saved(task_id)["steps"]["steps"]]


def _forget_steps() -> None:
    """So that a turn which looks at a task again shows: it saves the task's steps."""
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE supervisor.standing SET steps = '{}'")


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    """Nobody has a model key, a working GitHub connection or the Muxxy dev's part, until a test gives it."""
    monkeypatch.setattr(routing, "runs_on", lambda tier, email: False)
    monkeypatch.setattr(github_api, "row_of", lambda identity: {"state": "expired", "identity": identity})
    monkeypatch.setattr(muxxy_devs, "may_work", lambda goal: False)
    return World()


# One case for each condition and each event in its entry: what the first task waits on, and the event that names it.


def _changes(**changed: Any) -> dict[str, Any]:
    return {"changes": {name: {"from": None, "to": to} for name, to in changed.items()}}


type Case = Callable[[World], tuple[tuple[str, str], dict[str, Any]]]


def _an_issue_closes(world: World) -> tuple[tuple[str, str], dict[str, Any]]:
    first, second = world.two("needs_work")
    world.waits_on(first, ["github:o/first#1"])
    world.waits_on(second, ["github:o/second#1"])
    return (first, second), {"payload": {"ref": "github:o/first#1"}}


def _merges(first: str, world: World) -> dict[str, Any]:
    """The merge of another task's pull request in the first task's repo."""
    said = {"pr_url": "https://github.com/x/y/pull/1", "repo": world.repos[first].upper(), "head_sha": "abc"}
    return {"task_id": "t-merged", "version": 2, "payload": said}


def _a_repo_gets_a_merge(world: World) -> tuple[tuple[str, str], dict[str, Any]]:
    first, second = world.two("needs_work")
    return (first, second), _merges(first, world)


def _the_limits_issue_closes(world: World) -> tuple[tuple[str, str], dict[str, Any]]:
    first, second = world.two("check_limit_low", LIMIT, pulls=True)
    return (first, second), {"payload": {"ref": f"github:{world.repos[first]}#900"}}


def _the_limits_repo_gets_a_merge(world: World) -> tuple[tuple[str, str], dict[str, Any]]:
    first, second = world.two("check_limit_low", LIMIT, pulls=True)
    return (first, second), _merges(first, world)


def _a_key_is_added(world: World) -> tuple[tuple[str, str], dict[str, Any]]:
    return world.two("NoModelKey"), {"actor": PAT.upper(), "payload": {"provider": "openai"}}


def _an_account_is_connected(world: World) -> tuple[tuple[str, str], dict[str, Any]]:
    """The goal acts as someone who does not pay for it, and its payer connects an account too."""
    reason = "they have no working GitHub connection. Connect GitHub again"
    first = world.stopped("ada@example.com", "", reason=reason, acts_as=PAT)
    second = world.stopped(PAT, "", reason=reason, acts_as=SAM)
    return (first, second), {"actor": PAT.upper(), "payload": {"login": "pat-gh"}}


def _a_role_changes(world: World) -> tuple[tuple[str, str], dict[str, Any]]:
    return world.two("NotAMuxxyDev"), {"actor": "ada@example.com", "payload": {"email": PAT, "to": "muxxy_dev"}}


def _of_the_goal(kind: str, **changed: Any) -> Case:
    def case(world: World) -> tuple[tuple[str, str], dict[str, Any]]:
        first, second = world.two(kind, max_usd=1)
        goal_id = world.goals[first]
        return (first, second), {"goal_id": goal_id, "payload": {"goal_id": goal_id, **_changes(**changed)}}

    return case


def _of_the_task(kind: str, **payload: Any) -> Case:
    def case(world: World) -> tuple[tuple[str, str], dict[str, Any]]:
        first, second = world.two(kind, {"block": "refused"} if kind == "sandbox_blocked" else None)
        return (first, second), {"task_id": first, "goal_id": world.goals[first], "payload": payload}

    return case


def _of_its_issue(**payload: Any) -> Case:
    def case(world: World) -> tuple[tuple[str, str], dict[str, Any]]:
        first, second = world.two("max_turns")
        # The goal that the event names is another one, such as the one that took the issue.
        return (first, second), {
            "goal_id": "g-other",
            "payload": {"ref": world.refs[first], "goal_id": "g-other", **payload},
        }

    return case


NOTED = {"stop": "s-1", "what": "pressed"}
PULL = {"pr_url": "https://github.com/x/y/pull/1"}

NAMES_IT: dict[tuple[str, str, str], Case] = {
    (STOPPED, "change_not_merged", "issue_closed"): _an_issue_closes,
    (STOPPED, "change_not_merged", "pull_request_merged"): _a_repo_gets_a_merge,
    (STOPPED, "check_limit_low", "issue_closed"): _the_limits_issue_closes,
    (STOPPED, "check_limit_low", "pull_request_merged"): _the_limits_repo_gets_a_merge,
    (STOPPED, "too_big", "task_stop_changed"): _of_the_task("max_turns", **NOTED),
    (STOPPED, "issue_text", "task_stop_changed"): _of_the_task("nothing_changed", **NOTED),
    (STOPPED, "disk_full", "task_stop_changed"): _of_the_task("DiskLimit", **NOTED),
    (STOPPED, "sandbox_refuses", "task_stop_changed"): _of_the_task("sandbox_blocked", **NOTED),
    (STOPPED, "setting_wrong", "task_stop_changed"): _of_the_task("ImageMissing", **NOTED),
    (STOPPED, "muxxy_failed", "task_stop_changed"): _of_the_task("sandbox_broke", **NOTED),
    (STOPPED, "no_model_key", "user_key_set"): _a_key_is_added,
    (STOPPED, "no_github", "github_connected"): _an_account_is_connected,
    (STOPPED, "not_a_muxxy_dev", "user_role_changed"): _a_role_changes,
    (STOPPED, "money_goal", "goal_changed"): _of_the_goal("goal_budget_ended", max_usd=50),
    (RULE, "issue_left", "issue_dropped"): _of_its_issue(),
    (RULE, "issue_left", "issue_added"): _of_its_issue(),
    (RULE, "goal_canceled", "goal_changed"): _of_the_goal("max_turns", status="canceled"),
    (RULE, "goal_met", "goal_changed"): _of_the_goal("max_turns", status="met"),
    (RULE, "goal_waits", "goal_changed"): _of_the_goal("max_turns", status="paused"),
    (RULE, "split", "issue_split"): _of_its_issue(issues=["github:o/r#5"]),
    (RULE, "split", "issue_split_undone"): _of_its_issue(taken_back=[], done=[]),
    (RULE, "splitting", "task_stop_changed"): _of_the_task("max_turns", **NOTED),
    (RULE, "merged", "pull_request_merged"): _of_the_task("max_turns", **PULL, head_sha="abc"),
    (RULE, "pull_closed", "pull_request_closed"): _of_the_task("max_turns", **PULL),
}
# What an event that names nothing may end, which reaches every stopped task.
NAMES_NOTHING = {
    (STOPPED, "system_down", "outside_observed"): {"system": "sandbox", "ok": True, "source": "seen"},
    (STOPPED, "disk_full", "config_changed"): {"kind": "advanced", "version": 2, "origin": "console"},
    (RULE, "switched_off", "kill_switch_changed"): {"engaged": False},
    (RULE, "system_down", "outside_observed"): {"system": "sandbox", "ok": True, "source": "seen"},
}


def test_each_event_that_ends_a_wait_has_a_case_here():
    """An entry with an event that cannot name what the task waits on has no case that passes."""
    entries = {
        (place, kind, event)
        for place, ends in ((STOPPED, waits.STOPPED), (RULE, waits.RULES))
        for kind, one in ends.items()
        for event in one.events
    }
    assert entries == NAMES_IT.keys() | NAMES_NOTHING.keys()


@pytest.mark.parametrize("named", NAMES_IT, ids="-".join)
async def test_an_event_reaches_the_task_that_waits_on_it_and_not_one_like_it(
    world: World, monkeypatch: pytest.MonkeyPatch, named: tuple[str, str, str]
):
    monkeypatch.setattr(
        check_limits,
        "raising",
        lambda checks: {repo: {check.key: f"github:{repo}#900" for check in each} for repo, each in checks.items()},
    )
    place, condition, event_type = named
    (first, second), event = NAMES_IT[named](world)
    await world.supervisor.pass_once()
    # A stop becomes Muxxy's own failure only once its steps are used. Its event names the task, whatever it waits on.
    if place == STOPPED and condition != "muxxy_failed":
        assert (_saved(first)["condition"], _saved(second)["condition"]) == (condition, condition)
    _forget_steps()
    left = _saved(second)

    assert await world.hears(event_type, **event) == 1

    assert _saved(first)["steps"] != {} and _saved(second) == left


@pytest.mark.parametrize("named", NAMES_NOTHING, ids="-".join)
async def test_an_event_that_names_nothing_reaches_every_stopped_task(world: World, named: tuple[str, str, str]):
    world.two("DiskLimit")
    await world.supervisor.pass_once()

    assert await world.hears(named[2], payload=NAMES_NOTHING[named]) == 2


async def test_a_budget_reaches_no_other_task_of_its_goal_and_an_issues_words_none_that_waits_on_its_close(
    world: World,
):
    """An event ends only the conditions whose entry names its type."""
    first, _ = world.two("needs_work")
    world.waits_on(first, ["github:o/first#1"])
    await world.supervisor.pass_once()
    goal_id = world.goals[first]

    budget = {"goal_id": goal_id, **_changes(max_usd=50)}
    assert await world.hears("goal_changed", goal_id=goal_id, payload=budget) == 0
    added = {"ref": "github:o/first#1", "goal_id": goal_id}
    assert await world.hears("issue_added", goal_id=goal_id, payload=added) == 0


async def test_what_happens_to_the_blocker_reaches_the_task_that_waits_for_its_issue(world: World):
    """The blocker stopped or started again, or its close was found by the watch and not by its own event."""
    first, second = world.two("needs_work")
    blocker, other = world.two("max_turns")
    world.waits_on(first, [world.refs[blocker]])
    world.waits_on(second, [world.refs[other]])
    await world.supervisor.pass_once()
    _forget_steps()
    left = _saved(second)

    moved = {"status": "failed", "previous": "running"}
    found = await world.supervisor.pass_once(
        woken=Woken.by(
            {"event_type": "task_status_changed", "goal_id": None, "task_id": blocker, "payload": moved},
        )
    )

    assert found.looked_at == 2, "the blocker, and the task that waits for it"
    assert _saved(first)["steps"] != {} and _saved(second) == left
    said = {"table": "planner.issue_link", "field": "state", "row": world.refs[blocker], "missing": ["issue_closed"]}
    assert await world.hears("change_found", payload={**said, "ref": world.refs[blocker]}) == 2


# What is saved of a stopped task.


async def test_what_each_stopped_task_waits_on_is_saved_and_goes_once_it_stops_no_more(world: World):
    keyless, goalless = world.stopped(PAT, "NoModelKey"), world.stopped(SAM, "goal_budget_ended", max_usd=1)
    change, big = world.stopped(PAT, "needs_work"), world.stopped(PAT, "max_turns")
    world.waits_on(change, ["github:o/first#1"])
    await world.supervisor.pass_once()

    about = {task_id: (_saved(task_id)["condition"], _saved(task_id)["about"]) for task_id in world.goals}
    assert about == {
        keyless: ("no_model_key", {"people": [PAT]}),
        goalless: ("money_goal", {"goals": [world.goals[goalless]]}),
        change: ("change_not_merged", {"issues": ["o/first#1"], "repos": [world.repos[change]]}),
        big: ("too_big", None),
    }
    world.tasks.drive(keyless, "retry", "its key is there", "0")
    await world.supervisor.pass_once()
    gone = _saved(keyless)
    assert (gone["condition"], gone["about"], gone["answer"], gone["steps"]) == (None, None, None, None)


async def test_a_canceled_task_keeps_what_it_waits_on(world: World):
    task_id = world.stopped(PAT, "NoModelKey")
    with db.connect(autocommit=True) as conn:
        from meta_harness.stop_steps.stops import Ended
        from meta_harness.tasks import store

        store.request_cancel(conn, task_id, "stop", ended=Ended("person", PAT))
        if store.get(conn, task_id)["status"] != "canceled":
            store.set_status(conn, task_id, "canceled", "the task was canceled")
    await world.supervisor.pass_once()

    found = _saved(task_id)
    assert (found["condition"], found["about"]) == ("no_model_key", {"people": [PAT]})


async def test_no_answer_event_or_log_says_whom_a_task_waits_on(world: World, caplog: pytest.LogCaptureFixture):
    """What a task waits on may name a person by email, and others may read the task."""
    from meta_harness.supervisor import standing

    caplog.set_level("DEBUG", logger="meta_harness")
    task_id = world.stopped(PAT, "NoModelKey")
    await world.supervisor.pass_once()
    await world.hears("user_key_set", actor=PAT, payload={"provider": "openai"})

    assert _saved(task_id)["about"] == {"people": [PAT]}
    with db.connect(autocommit=True) as conn:
        served = standing.for_tasks(conn, [task_id])[task_id]
    assert not {"about", "condition", "answer", "steps"} & served.keys()
    assert PAT not in str(world.events.emitted) and PAT not in caplog.text


async def test_a_user_reads_what_only_their_own_tasks_wait_on(world: World):
    mine, theirs = world.two("NoModelKey")
    await world.supervisor.pass_once()

    with db.session(Work.from_request(PAT, "user"), autocommit=True) as conn:
        read = conn.execute("SELECT task_id, about FROM supervisor.standing WHERE about IS NOT NULL").fetchall()

    assert read == [(mine, {"people": [PAT]})] and _saved(theirs)["about"] == {"people": [SAM]}


async def test_a_wait_that_cannot_be_saved_moves_no_task_and_says_only_what_kind_of_error_it_was(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    from meta_harness.stop_steps import waiting

    def fails(*_: Any) -> None:
        raise RuntimeError(f"no row for {PAT}")

    task_id = world.stopped(PAT, "NoModelKey")
    monkeypatch.setattr(waiting, "save", fails)

    found = await world.supervisor.pass_once()

    assert (found.looked_at, found.errors) == (1, []) and _saved(task_id)["condition"] is None
    assert "RuntimeError" in caplog.text and PAT not in caplog.text


async def test_one_task_whose_wait_cannot_be_named_keeps_no_other_from_being_saved_and_names_nobody_in_the_log(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    from meta_harness.stop_steps import waiting

    first, second = world.two("NoModelKey")
    payer = waiting._ABOUT["no_model_key"]

    def fails_for_the_first(task: Any, *rest: Any) -> Any:
        if task.id == first:
            raise RuntimeError(f"no row for {PAT}")
        return payer(task, *rest)

    monkeypatch.setitem(waiting._ABOUT, "no_model_key", fails_for_the_first)
    caplog.set_level("DEBUG", logger="meta_harness")

    await world.supervisor.pass_once()

    assert (_saved(first)["condition"], _saved(first)["about"]) == ("no_model_key", None)
    assert _saved(second)["about"] == {"people": [SAM]}
    assert "RuntimeError" in caplog.text and PAT not in caplog.text


async def test_a_change_that_cannot_be_read_is_not_saved_as_a_wait_for_no_issue(
    world: World, monkeypatch: pytest.MonkeyPatch
):
    from meta_harness.stop_steps import facts

    def fails(*_: Any) -> None:
        raise RuntimeError("the links cannot be read")

    task_id = world.stopped(PAT, "needs_work")
    monkeypatch.setattr(facts, "_change", fails)

    await world.supervisor.pass_once()

    assert (_saved(task_id)["condition"], _saved(task_id)["about"]) == ("change_not_merged", None)


async def test_a_check_whose_limit_no_record_gives_waits_for_a_merge_in_its_repo(world: World):
    task_id = world.stopped(PAT, "check_limit_low", {"check": "ci"}, 11)

    await world.supervisor.pass_once()

    found = _saved(task_id)
    assert (found["condition"], found["about"]) == ("check_limit_low", {"repos": [world.repos[task_id]]})


# Pages hear of new steps.


def _told(world: World) -> list[str]:
    """The tasks whose pages were told to read again, one for each time."""
    return [fields["task_id"] for event_type, _, fields in world.events.emitted if event_type == "task_standing"]


async def test_the_pages_hear_once_of_steps_that_changed_and_nothing_of_a_turn_that_changed_none(
    world: World, monkeypatch: pytest.MonkeyPatch
):
    first, second = world.two("ImageMissing")
    await world.supervisor.pass_once()
    await world.supervisor.pass_once()
    assert sorted(_told(world)) == sorted([first, second]), "each was told of its stop, and of nothing else"
    said = len(world.events.emitted)

    # A sysadmin says the first one's setting is right now, which today's rules say nothing of.
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE tasks.stop SET fixed_at = now() WHERE task_id = %s", (first,))
    for _ in range(3):
        await world.hears("task_stop_changed", task_id=first, payload={"stop": "s-1", "what": "fixed"})
    await world.supervisor.pass_once()

    told = world.events.emitted[said:]
    assert [(event_type, fields["task_id"]) for event_type, _, fields in told] == [("task_standing", first)]
    _, payload, fields = told[0]
    new = event_store.NewEvent(
        uuid.uuid4(), "task_standing", fields["schema_version"], datetime.now(UTC), "test", payload=payload
    )
    event_store.validate(new)


async def test_the_first_turn_after_a_deploy_tells_no_page_of_steps_it_saves_for_the_first_time(world: World):
    world.two("DiskLimit")
    await world.supervisor.pass_once()
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE supervisor.standing SET condition = NULL, about = NULL, steps = NULL")
    said = len(_told(world))

    await world.supervisor.pass_once()

    assert len(_told(world)) == said


async def test_what_a_turn_says_of_new_steps_does_not_wake_the_next_turn(world: World):
    world.two("ImageMissing")
    await world.supervisor.pass_once()

    said = {event_type for event_type, _, _ in world.events.emitted}
    assert "task_standing" in said and said.isdisjoint(signals.passes_declared()["supervisor"].on)


# What Muxxy keeps in memory about what an event names.


async def test_a_turn_reads_again_what_was_kept_of_the_person_and_the_repo_its_event_names(world: World):
    from meta_harness import acting

    first, second = world.two("needs_work")
    user_keys_api._standing.update({PAT: (9e9, "none"), SAM: (9e9, "none")})
    acting._held[world.goals[first]] = (9e9, SAM)
    world.supervisor._bases = {world.repos[first]: _Read("a"), world.repos[second]: _Read("a")}

    await world.hears("user_key_set", actor=PAT, payload={"provider": "openai"})
    assert PAT not in user_keys_api._standing and SAM in user_keys_api._standing
    assert world.goals[first] not in acting._held

    world.supervisor._forget_named(Woken.by({"event_type": "pull_request_merged", "task_id": "t-1", "goal_id": None,
                                             "payload": {"repo": world.repos[first].upper()}}))  # fmt: skip
    assert set(world.supervisor._bases) == {world.repos[second]}
    user_keys_api._standing.pop(SAM)


# The change it needs first.


NEEDS = {"run": 1, "change": "the new column"}


def _began_from(world: World, task_id: str, base: str) -> None:
    world.events.stored.append({"task_id": task_id, "event_type": "run_guidance", "payload": {"base": base}})


def _looked_for_its_change(world: World, task_id: str) -> None:
    """The planner looked for an issue that makes the change, and found none and filed none."""
    task = world.tasks.get(task_id)
    ledger.write(
        {
            **{"task_id": task_id, "ref": task["external_ref"], "goal_id": task["goal_id"], "outcome": "failed"},
            **{"situation": "waits_for_work", "remedy": first_change.REMEDY, "try": 1, "of": 1, "error": "none"},
            **{"because": first_change.because(task), "did": "looked", "next": "waits"},
        }
    )


async def test_an_unrelated_merge_starts_nothing_while_an_issue_makes_the_change_and_its_close_starts_it_once(
    world: World,
):
    first, blocker = world.two("needs_work", NEEDS, autonomy="full")
    world.waits_on(first, [world.refs[blocker]])
    _began_from(world, first, "b" * 40)
    await world.supervisor.pass_once()

    assert await world.hears("pull_request_merged", **_merges(first, world)) == 1
    assert world.tasks.driven == []

    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET state = 'closed' WHERE ref = %s", (world.refs[blocker],))
    for _ in range(3):
        await world.hears("issue_closed", payload={"ref": world.refs[blocker]})
    assert world.tasks.driven == [(first, "retry")]


async def test_a_merge_in_its_repo_starts_a_task_whose_change_no_issue_makes(world: World):
    """The default branch was read a moment before the merge, so what was kept of it is dropped."""
    first, second = world.two("needs_work", NEEDS, autonomy="full")
    for task_id in (first, second):
        _began_from(world, task_id, "a" * 40)
        _looked_for_its_change(world, task_id)
    await world.supervisor.pass_once()
    world.host.head = "b" * 40
    await world.supervisor.pass_once()
    assert world.tasks.driven == [], "each branch was read less than five minutes before"

    await world.hears("pull_request_merged", **_merges(first, world))

    assert world.tasks.driven == [(first, "retry")]


async def test_a_branch_that_was_read_before_the_stop_does_not_show_that_it_moved_since(world: World):
    """Somebody pushed, and the run began from that push. What was kept of the branch is older than both."""
    first, _ = world.two("needs_work", NEEDS, autonomy="full")
    _began_from(world, first, "b" * 40)
    _looked_for_its_change(world, first)
    world.host.head = "b" * 40
    world.supervisor._bases = {world.repos[first]: _Read("a" * 40, datetime.now(UTC) - timedelta(minutes=2))}

    await world.supervisor.pass_once()

    assert world.tasks.driven == []


async def test_a_branch_that_moved_starts_nothing_before_the_planner_looked_for_the_change(world: World):
    first, _ = world.two("needs_work", NEEDS, autonomy="full")
    _began_from(world, first, "b" * 40)
    await world.supervisor.pass_once()

    assert await world.hears("pull_request_merged", **_merges(first, world)) == 1
    assert world.tasks.driven == []

    _looked_for_its_change(world, first)
    await world.hears("pull_request_merged", **_merges(first, world))
    assert world.tasks.driven == [(first, "retry")]


async def test_a_model_key_that_its_owner_adds_changes_the_steps_of_their_task_alone(
    world: World, monkeypatch: pytest.MonkeyPatch
):
    first, _ = world.two("NoModelKey")
    await world.supervisor.pass_once()
    said = len(_told(world))
    monkeypatch.setattr(routing, "runs_on", lambda tier, email: True)

    await world.hears("user_key_set", actor=PAT, payload={"provider": "openai"})

    assert _told(world)[said:] == [first] and _steps(first) == ["run_again"]


@pytest.fixture
def models(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """Users pay with their own keys. The model that reads failures answers, and gives each call it got."""
    monkeypatch.setenv("GATEWAY_URL", "http://gateway")
    monkeypatch.setenv("GATEWAY_API_KEY", "k")
    monkeypatch.setattr(user_keys, "enabled", lambda: True)
    monkeypatch.setattr(user_keys, "_resolve", user_keys_api.resolve)
    monkeypatch.setattr(user_keys, "_job_profile", None)
    monkeypatch.setattr(user_keys_api, "_standing", {})
    monkeypatch.setattr(updates, "settings", lambda: {"model": "claude:test-model"})
    asked: list[httpx.Request] = []

    def answers(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        data = {"kind": "permanent", "why": ""}
        return httpx.Response(200, json={"finish_reason": "complete", "data": data, "usd_cost": "0"})

    reads = functools.partial(diagnose.diagnose, transport=httpx.MockTransport(answers))
    monkeypatch.setattr(diagnose, "diagnose", reads)
    return asked


async def test_a_key_reaches_a_task_whose_failure_no_model_may_read_without_one(
    world: World,
    models: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    """No model was asked, so no system failed. No log says whose key is missing."""
    gave_up: list[str] = []
    monkeypatch.setattr(outside, "gave_up", lambda system, why="", *_: gave_up.append(system))
    caplog.set_level("DEBUG", logger="meta_harness")
    world.supervisor = Supervisor(world.tasks, world.events, Workflows(), world.host)
    first, second = world.two("new_code")
    await world.supervisor.pass_once()
    assert (_saved(first)["condition"], _saved(first)["about"]) == ("no_model_key", {"people": [PAT]})
    assert (_saved(first)["situation"], models, gave_up) == ("needs_model_key", [], [])
    assert PAT not in caplog.text and SAM not in caplog.text
    left = _saved(second)

    user_keys_api._record(PAT, "anthropic", "ref", "WXYZ")
    try:
        await world.hears("user_key_set", actor=PAT, payload={"provider": "anthropic"})
    finally:
        user_keys_api._forget(PAT, "anthropic")

    assert len(models) == 1 and _saved(first)["situation"] != "needs_model_key"
    assert _saved(second) == left


async def test_a_failure_no_answer_reads_is_muxxys_fault_and_no_system_is_down(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    """The gateway and the model answered. Counted as an outage, they would hold every task that waits for a model."""
    unread = diagnose.DiagnoseError("Muxxy could not use the model's answer.")
    unread.__cause__ = ai.UnusableAnswer("Its kind is 'both'.", ai.Answer({}, "claude:m", "0", {}))

    async def reads(reason: str) -> None:
        raise unread

    gave_up: list[str] = []
    monkeypatch.setattr(outside, "gave_up", lambda system, why="", *_: gave_up.append(system))
    monkeypatch.setattr(diagnose, "diagnose", reads)
    world.supervisor = Supervisor(world.tasks, world.events, Workflows(), world.host)
    task = world.stopped(PAT, "new_code", reason="It broke.")
    await world.supervisor.pass_once()

    [line] = [r for r in caplog.records if task in r.getMessage() and r.levelname == "ERROR"]
    assert problems.mark(line) == "defect" and gave_up == []


async def test_a_turn_that_changes_who_has_the_task_and_its_steps_tells_its_pages_once(world: World):
    first, _ = world.two("max_turns")
    await world.supervisor.pass_once()
    before, said = _saved(first), len(_told(world))

    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'canceled' WHERE id = %s", (world.goals[first],))
    await world.supervisor.pass_once()

    after = _saved(first)
    assert after["steps"] != before["steps"] and after["situation"] != before["situation"]
    assert _told(world)[said:] == [first]


# What only GitHub knows.


async def test_a_task_that_lacked_a_permission_waits_until_the_app_holds_that_one(world: World):
    answers: list[dict[str, str]] = [{"checks": "read"}, {"checks": "read", "workflows": "write"}]

    async def app_grants(repo: str) -> dict[str, str] | None:
        return answers.pop(0)

    world.host.app_grants = app_grants
    lacked = {"cause": "GrantMissing", "permissions": {"workflows": "write"}}
    task_id = world.stopped(PAT, "run_error", lacked)
    await world.supervisor.pass_once()
    assert (_saved(task_id)["answer"]["over"], _steps(task_id)) == (False, ["install_app"])

    world.supervisor._asked.clear()
    await world.supervisor.pass_once()
    assert (_saved(task_id)["answer"]["over"], _steps(task_id)) == (True, ["run_again"])


async def test_a_stop_that_does_not_say_which_permission_the_app_lacked_is_not_read_as_over(world: World):
    """One from before stops kept the permission. While the App does not reach the repo at all, it is not over."""
    grants: list[dict[str, str] | None] = [checks.asked()]

    async def app_grants(repo: str) -> dict[str, str] | None:
        return grants[0]

    world.host.app_grants = app_grants
    task_id = world.stopped(PAT, "run_error", {"cause": "GrantMissing"})
    await world.supervisor.pass_once()
    assert (_saved(task_id)["condition"], _saved(task_id)["answer"]) == ("app_missing", None)

    grants[0] = None
    world.supervisor._asked.clear()
    await world.supervisor.pass_once()
    assert _saved(task_id)["answer"]["over"] is False


async def test_github_is_not_asked_of_a_task_whose_goal_ended(world: World, monkeypatch: pytest.MonkeyPatch):
    asked: list[str] = []

    async def app_grants(repo: str) -> dict[str, str] | None:
        asked.append(repo)
        return None

    monkeypatch.setattr(world.host, "app_grants", app_grants)
    going, _ = world.stopped(PAT, "RepoNotInstalled"), world.stopped(SAM, "RepoNotInstalled", status="canceled")

    await world.supervisor.pass_once()

    assert asked == [world.repos[going]]


async def test_a_step_on_the_pull_request_has_github_asked_again_whether_it_conflicts(world: World):
    first, second = world.two("conflict_unresolved", {"asked": "conflict"}, pulls=True)
    world.host.raw = dict.fromkeys((11, 12), {"mergeable": True, "mergeable_state": "clean"})
    await world.supervisor.pass_once()
    assert set(world.supervisor._asked) == {("conflict", first), ("conflict", second)}

    world.supervisor.forget_reads(first)

    assert set(world.supervisor._asked) == {("conflict", second)}


async def test_github_is_asked_of_an_app_once_a_while_and_its_answer_changes_the_steps(world: World):
    asked: list[str] = []
    answers: list[dict[str, str] | None | Exception] = [None]

    async def app_grants(repo: str) -> dict[str, str] | None:
        asked.append(repo)
        if isinstance(answers[-1], Exception):
            raise answers[-1]
        return answers[-1]

    world.host.app_grants = app_grants
    task_id = world.stopped(PAT, "RepoNotInstalled")
    other = world.stopped(SAM, "RepoNotInstalled")
    await world.supervisor.pass_once()
    await world.supervisor.pass_once()
    assert sorted(asked) == sorted([world.repos[task_id], world.repos[other]])
    assert (_saved(task_id)["answer"]["over"], _steps(task_id)) == (False, ["install_app"])

    said = len(_told(world))
    world.supervisor._asked.clear()
    answers.append(RuntimeError("GitHub is down"))
    await world.supervisor.pass_once()
    assert _saved(task_id)["answer"]["over"] is False and len(_told(world)) == said, "what it said last stands"

    answers.append({})
    await world.supervisor.pass_once()
    assert (_saved(task_id)["answer"]["over"], _steps(task_id)) == (True, ["run_again"])
    assert sorted(_told(world)[said:]) == sorted([task_id, other])


@pytest.mark.parametrize(
    ("kind", "before", "after"),
    [("conflict_unresolved", "dirty", "clean"), ("pull_left_closed", "closed", "open")],
)
async def test_a_pull_request_that_github_says_is_mended_ends_the_wait(
    world: World, kind: str, before: str, after: str
):
    first, second = world.two(kind, {"asked": "conflict"}, pulls=True)

    def stands(number: int, how: str) -> None:
        world.host.pulls[number] = "closed" if how == "closed" else "open"
        world.host.raw[number] = {
            "mergeable": how != "dirty",
            "mergeable_state": "dirty" if how == "dirty" else "clean",
        }

    stands(11, before)
    stands(12, before)
    await world.supervisor.pass_once()
    assert _saved(first)["answer"]["over"] is False
    reads = world.host.reads
    await world.supervisor.pass_once()
    assert world.host.reads == reads, "a pass asks nothing it just asked"

    stands(11, after)
    world.supervisor._asked.clear()
    world.supervisor._pulls.clear()
    world.supervisor._mergeable.clear()
    await world.supervisor.pass_once()
    assert (_saved(first)["answer"]["over"], _saved(second)["answer"]["over"]) == (True, False)


async def test_a_closed_pull_request_says_nothing_of_whether_its_conflict_is_over(world: World):
    task_id = world.stopped(PAT, "conflict_unresolved", {"asked": "conflict"}, 11)
    world.host.pulls[11] = "closed"
    world.host.raw[11] = {"mergeable": True, "mergeable_state": "clean"}

    await world.supervisor.pass_once()

    assert (_saved(task_id)["condition"], _saved(task_id)["answer"]) == ("conflict", None)


@pytest.mark.parametrize(("behind", "over"), [(True, True), (False, False), (None, None)])
async def test_a_checks_limit_is_over_once_the_base_has_a_workflow_change_and_unknown_when_that_cannot_be_read(
    world: World, monkeypatch: pytest.MonkeyPatch, behind: bool | None, over: bool | None
):
    async def workflows_behind(repo: str, base: str, head: str, reads: dict, host: Any) -> tuple[bool | None, str]:
        reads[(repo, base)] = ["c" * 40]
        return behind, "GitHub is down" if behind is None else ""

    monkeypatch.setattr(checks_again, "workflows_behind", workflows_behind)
    task_id = world.stopped(PAT, "check_limit_low", LIMIT, 11)
    world.host.raw[11]["base"] = {"ref": "main"}

    await world.supervisor.pass_once()

    found = _saved(task_id)
    assert (found["condition"], (found["answer"] or {}).get("over")) == ("check_limit_low", over)
    assert task_id in world.supervisor._behind or behind is None
