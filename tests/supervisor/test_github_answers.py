"""What only GitHub can say of a stopped task: which answers count, and what one that does not come costs the others."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from meta_harness import acting, db, outside, work
from meta_harness.code_hosts import CodeHostError
from meta_harness.planner import check_limits
from meta_harness.run_service import checks_again
from meta_harness.stop_steps import noted, stops
from meta_harness.stop_steps.stops import Commits
from meta_harness.supervisor import loop
from meta_harness.supervisor.loop import Supervisor, _Read
from meta_harness.tasks import store

from .test_event_finds_stopped_task import LIMIT, PAT, SAM, World, _saved, _steps, _told, world  # noqa: F401 - a fixture
from .test_loop import Workflows, clean, migrated  # noqa: F401 - fixtures

pytestmark = pytest.mark.db

DIRTY = {"mergeable": False, "mergeable_state": "dirty"}
CLEAN = {"mergeable": True, "mergeable_state": "clean"}


def _read_a_minute_ago(supervisor: Supervisor) -> None:
    """Dates what GitHub answered so far a minute back. The database dates a stop, and its clock may be some milliseconds
    behind the one that dates an answer."""

    def back(read: _Read[Any]) -> _Read[Any]:
        return replace(read, at=read.at - timedelta(minutes=1))

    supervisor._asked = {key: back(read) for key, read in supervisor._asked.items()}
    supervisor._pulls = {key: back(read) for key, read in supervisor._pulls.items()}
    supervisor._mergeable = {key: replace(kept, read=back(kept.read)) for key, kept in supervisor._mergeable.items()}


async def test_a_stop_with_no_pull_request_asks_github_nothing_about_one(world: World):  # noqa: F811 - the fixture
    bare, other = (
        world.stopped(PAT, "conflict_unresolved", {"asked": "conflict"}),
        world.stopped(SAM, "RepoNotInstalled"),
    )

    await world.supervisor.pass_once()

    assert (_saved(bare)["condition"], _saved(bare)["answer"], world.host.reads) == ("conflict", None, 0)
    assert _saved(other)["answer"]["over"] is False


async def test_a_question_that_fails_keeps_only_its_own_task_from_an_answer(
    world: World,  # noqa: F811 - the fixture
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    def fails(*_: Any) -> None:
        raise RuntimeError(f"no row for {PAT}")

    failing = world.stopped(PAT, "check_limit_low", LIMIT, 11)
    await world.supervisor.pass_once()
    other = world.stopped(SAM, "RepoNotInstalled")
    monkeypatch.setattr(check_limits, "raising", fails)
    world.host.raw[11]["base"] = {"ref": "main"}
    caplog.set_level("INFO", logger="meta_harness")

    await world.supervisor.pass_once()

    assert (_saved(failing)["condition"], _saved(failing)["answer"]) == ("check_limit_low", None)
    assert _saved(other)["answer"]["over"] is False
    assert f"what GitHub says of task {failing} could not be read: RuntimeError" in caplog.text


@pytest.mark.parametrize("kind", ["conflict_unresolved", "pull_left_closed"])
async def test_what_github_said_before_the_task_stopped_again_is_asked_again(
    world: World,  # noqa: F811 - the fixture
    kind: str,
):
    """It said that all was well a moment before the task went on and met the same thing."""
    task_id = world.stopped(PAT, kind, {"asked": "conflict"}, 11)
    world.host.raw[11] = CLEAN
    await world.supervisor.pass_once()
    first = _saved(task_id)["answer"]
    assert first["over"] is True
    _read_a_minute_ago(world.supervisor)

    world.host.raw[11], world.host.pulls[11] = DIRTY, "closed" if kind == "pull_left_closed" else "open"
    world.tasks.drive(task_id, "review", "it can go on", "0")
    with db.connect(autocommit=True) as conn:
        store.set_status(conn, task_id, "running")
        said = {"reason_kind": kind, "reason_facts": {"asked": "conflict"}, "pull": Commits("abc", "abc")}
        store.set_status(conn, task_id, "review_unresolved", "it met it again", **said)
    await world.supervisor.pass_once()

    again = _saved(task_id)["answer"]
    assert again["over"] is False and again["stop"] != first["stop"] and again["at"] > first["at"]


async def test_the_app_is_asked_of_again_for_a_task_that_stopped_after_it_last_answered(world: World):  # noqa: F811
    granted: list[dict[str, str] | None] = [{}]

    async def app_grants(repo: str) -> dict[str, str] | None:
        return granted[0]

    world.host.app_grants = app_grants
    first = world.stopped(PAT, "RepoNotInstalled")
    await world.supervisor.pass_once()
    assert _saved(first)["answer"]["over"] is True
    _read_a_minute_ago(world.supervisor)
    granted[0] = None
    row = world.tasks.get(first)
    second = world.tasks.stopped("RepoNotInstalled", repo=row["repo"], goal_id=row["goal_id"])

    await world.supervisor.pass_once()

    assert _saved(second)["answer"]["over"] is False


async def test_what_github_does_not_answer_is_asked_once_in_a_pass(world: World):  # noqa: F811 - the fixture
    """Each ask waits for as long as a system that is down is given, so tasks that ask the same wait together."""
    asked: list[str] = []

    async def app_grants(repo: str) -> dict[str, str] | None:
        asked.append("app")
        raise CodeHostError("GitHub is down")

    async def read_pull_request(repo: str, number: int) -> Any:
        asked.append(f"pull {number}")
        raise CodeHostError("GitHub is down")

    world.host.app_grants, world.host.read_pull_request = app_grants, read_pull_request
    first = world.stopped(PAT, "RepoNotInstalled")
    row = world.tasks.get(first)
    world.tasks.stopped("RepoNotInstalled", repo=row["repo"], goal_id=row["goal_id"])
    world.stopped(PAT, "conflict_unresolved", {"asked": "conflict"}, 11)
    world.stopped(PAT, "pull_left_closed", {}, 12)

    await world.supervisor.pass_once()
    assert sorted(asked) == ["app", "pull 11", "pull 12"]

    await world.supervisor.pass_once()
    assert sorted(asked) == ["app", "app", "pull 11", "pull 11", "pull 12", "pull 12"], "the next pass asks again"


@pytest.mark.parametrize("fails", ["base_head", "workflow_commits"])
async def test_a_default_branch_that_cannot_be_read_is_asked_of_once_for_all_its_tasks(
    world: World,  # noqa: F811 - the fixture
    fails: str,
):
    asked: list[str] = []

    async def no_answer(*_: Any) -> Any:
        asked.append(fails)
        raise CodeHostError("GitHub is down")

    first = world.stopped(PAT, "check_limit_low", LIMIT, 11)
    row = world.tasks.get(first)
    url = f"https://github.com/{row['repo']}/pull/12"
    second = world.tasks.stopped("check_limit_low", "", LIMIT, url, repo=row["repo"], goal_id=row["goal_id"])
    world.host.pulls[12] = "open"
    world.host.raw = dict.fromkeys((11, 12), {**CLEAN, "base": {"ref": "main"}})
    setattr(world.host, fails, no_answer)

    await world.supervisor.pass_once()

    assert asked == [fails] and _saved(first)["answer"] is _saved(second)["answer"] is None


async def test_a_connection_that_no_longer_works_keeps_no_other_persons_task_from_an_answer(
    world: World,  # noqa: F811 - the fixture
    monkeypatch: pytest.MonkeyPatch,
):
    """Two people's goals work in one repo, and the first one's access to GitHub ended."""
    first = world.stopped(PAT, "check_limit_low", LIMIT, 11)
    second = world.stopped(SAM, "check_limit_low", LIMIT, 12)
    repo = world.repos[first]
    with db.connect(autocommit=True) as conn:
        url = f"https://github.com/{repo}/pull/12"
        conn.execute("UPDATE tasks.task SET repo = %s, pr_url = %s WHERE id = %s", (repo, url, second))
    world.host.raw = dict.fromkeys((11, 12), {**CLEAN, "base": {"ref": "main"}})
    monkeypatch.setattr(acting, "of_task_row", lambda task: PAT if task["id"] == first else SAM)
    asked: list[str] = []

    async def base_head(repo: str) -> str:
        asked.append(work.current().acts_as)
        if asked[-1] == PAT:
            raise CodeHostError("connect GitHub again")
        return "b" * 40

    async def workflows_behind(repo: str, base: str, head: str, reads: dict, host: Any) -> tuple[bool, str]:
        reads[(repo, base)] = []
        return False, ""

    world.host.base_head = base_head
    monkeypatch.setattr(checks_again, "workflows_behind", workflows_behind)

    await world.supervisor.pass_once()

    assert asked == [PAT, SAM] and _saved(second)["answer"]["over"] is False


async def test_two_people_whose_work_in_a_repo_uses_the_app_wait_for_one_answer_of_it(
    world: World,  # noqa: F811 - the fixture
    monkeypatch: pytest.MonkeyPatch,
):
    """As on Muxxy's own repo, where a Muxxy dev's work uses the App whoever it names (acting.for_repo)."""
    first = world.stopped(PAT, "check_limit_low", LIMIT, 11)
    second = world.stopped(SAM, "check_limit_low", LIMIT, 12)
    repo = world.repos[first]
    with db.connect(autocommit=True) as conn:
        url = f"https://github.com/{repo}/pull/12"
        conn.execute("UPDATE tasks.task SET repo = %s, pr_url = %s WHERE id = %s", (repo, url, second))
    world.host.raw = dict.fromkeys((11, 12), {**CLEAN, "base": {"ref": "main"}})
    monkeypatch.setattr(acting, "of_task_row", lambda task: PAT if task["id"] == first else SAM)
    monkeypatch.setattr(acting, "for_repo", lambda who, repo: "")
    asked: list[str] = []

    async def base_head(repo: str) -> str:
        asked.append(repo)
        raise CodeHostError("GitHub did not answer")

    world.host.base_head = base_head

    await world.supervisor.pass_once()

    assert asked == [repo]


async def test_workflow_files_are_read_again_once_the_default_branch_moved_within_a_pass(
    world: World,  # noqa: F811 - the fixture
    monkeypatch: pytest.MonkeyPatch,
):
    """The pass decides by the head it has kept from before the stop, and then asks of what is so since the stop."""
    task_id = world.stopped(PAT, "check_limit_low", LIMIT, 11)
    repo = world.repos[task_id]
    world.host.raw[11] = {**CLEAN, "base": {"ref": "main"}}
    world.host.head = "b" * 40
    world.supervisor._bases = {repo: _Read("a" * 40, datetime.now(UTC) - timedelta(minutes=2))}
    newest = [["w1"], ["w2"]]

    async def workflows_behind(repo: str, base: str, head: str, reads: dict, host: Any) -> tuple[bool, str]:
        commits = reads.setdefault((repo, base), None) or newest.pop(0)
        reads[(repo, base)] = commits
        return commits == ["w2"], ""

    monkeypatch.setattr(checks_again, "workflows_behind", workflows_behind)

    await world.supervisor.pass_once()

    assert newest == [] and _saved(task_id)["answer"]["over"] is True


async def test_nothing_is_asked_while_github_is_down_and_what_it_said_last_stands(world: World):  # noqa: F811
    asked: list[str] = []
    down = outside.Health()

    async def app_grants(repo: str) -> dict[str, str] | None:
        asked.append(repo)
        return None

    async def health() -> outside.Health:
        return down

    world.host.app_grants = app_grants
    world.supervisor = Supervisor(world.tasks, world.events, Workflows(), world.host, health=health)
    task_id = world.stopped(PAT, "RepoNotInstalled")
    await world.supervisor.pass_once()
    said = _saved(task_id)["answer"]
    down["github_api"] = outside.State("github_api", down=True)
    world.supervisor._asked.clear()

    await world.supervisor.pass_once()

    assert asked == [world.repos[task_id]] and _saved(task_id)["answer"] == said and said["over"] is False


# When what GitHub said is saved, and when the pages hear of it.


async def test_the_answer_that_starts_a_task_is_saved_before_it_starts(
    world: World,  # noqa: F811 - the fixture
    monkeypatch: pytest.MonkeyPatch,
):
    """The note on a start says whether the table offered that step, by what was saved until then."""
    behind = [False]

    async def workflows_behind(repo: str, base: str, head: str, reads: dict, host: Any) -> tuple[bool, str]:
        reads[(repo, base)] = ["c" * 40]
        return behind[0], ""

    monkeypatch.setattr(checks_again, "workflows_behind", workflows_behind)
    task_id = world.stopped(PAT, "check_limit_low", LIMIT, 11, autonomy="full")
    world.host.raw[11] = {**CLEAN, "base": {"ref": "main"}}
    await world.supervisor.pass_once()
    assert world.tasks.driven == [] and _saved(task_id)["answer"]["over"] is False
    drive, noted_as = world.tasks.drive, []

    def drives(*said: Any) -> dict[str, Any]:
        with stops.answers() as given:
            answer = drive(*said)
        noted_as.extend(given)
        return answer

    monkeypatch.setattr(world.tasks, "drive", drives)
    behind[0] = True
    world.supervisor._behind.clear()

    await world.supervisor.pass_once()
    [start] = noted_as
    noted._note(world.events, start)

    assert [each for each, _ in world.tasks.driven] == [task_id]
    with db.connect(autocommit=True) as conn:
        [(offered,)] = conn.execute("SELECT was_offered FROM tasks.stop WHERE task_id = %s", (task_id,)).fetchall()
    assert offered is True


async def test_the_pages_hear_once_of_a_new_stop_whose_steps_github_changes_and_only_once_they_are_saved(
    world: World,  # noqa: F811 - the fixture
    monkeypatch: pytest.MonkeyPatch,
):
    async def app_grants(repo: str) -> dict[str, str] | None:
        return {}

    world.host.app_grants = app_grants
    task_id = world.stopped(PAT, "RepoNotInstalled")
    emit, steps_then = world.events.emit, []

    def emits(event_type: str, payload: Any = None, **fields: Any) -> str:
        if event_type == "task_standing":
            steps_then.append(_steps(task_id))
        return emit(event_type, payload, **fields)

    monkeypatch.setattr(world.events, "emit", emits)

    await world.supervisor.pass_once()

    assert _told(world) == [task_id] and steps_then == [["run_again"]]


async def test_a_pass_that_breaks_off_still_tells_the_pages_of_the_stops_it_saved(
    world: World,  # noqa: F811 - the fixture
    monkeypatch: pytest.MonkeyPatch,
):
    """The next pass sees no change in them, so nothing else would."""
    first, second = world.two("ImageMissing")
    real = loop._save

    def save(task_id: str, decision: Any) -> bool:
        if task_id == second:
            raise RuntimeError("the database did not answer")
        return real(task_id, decision)

    monkeypatch.setattr(loop, "_save", save)

    with pytest.raises(RuntimeError):
        await world.supervisor.pass_once()

    assert _told(world) == [first]


async def test_a_task_whose_goal_cannot_be_read_ends_no_pass(world: World, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    """Whose access a task uses is read from its goal. One that cannot be read is left for the next pass."""
    first, unread, last = (world.stopped(PAT, "ImageMissing") for _ in range(3))
    real = acting.of_task_row

    def of_task_row(task: dict[str, Any]) -> str:
        if task["id"] == unread:
            raise RuntimeError("the goal cannot be read")
        return real(task)

    monkeypatch.setattr(acting, "of_task_row", of_task_row)

    result = await world.supervisor.pass_once()

    assert result.errors == [f"{unread}: the goal cannot be read"]
    assert sorted(_told(world)) == sorted([first, last])
