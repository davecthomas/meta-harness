"""The end of a run whose sandbox is on another server: what it changed comes back before anything of it goes, and a run
whose files did not come is not finished. The runs, their harness server and their attempts are test_run_end_kept's."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from types import SimpleNamespace

import pytest
from temporalio import activity
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from meta_harness import clients, code_hosts
from meta_harness.run_service import activities, run_files, run_server, sandbox, slot_activities, workflows
from meta_harness.run_service.shared import CleanupResult, ref_for

from .test_run_cost import gateway, store  # noqa: F401 - fixtures
from .test_run_end_kept import DISK, SERVICE, Run, Server, run  # noqa: F401 - a fixture

pytestmark = pytest.mark.db

NESTED = "the run left a git repository inside its workspace, at vendor/thing. Retry the task."


class Elsewhere:
    """The sandboxes of a server that holds only task sandboxes, with what a run asked of it, in order."""

    def __init__(self, run: Run) -> None:  # noqa: F811
        self.run, self.here = run, False
        self.asked: list[str] = []
        # What bringing the files back raises, at each time asked. True: they come. False: the server holds none.
        self.comes: list[Exception | bool] = []
        self.used_bytes, self.lost = (0, 0), ""
        # The store does not say where the run is, and this worker never met it.
        self.unknown = False

    async def bring_back(self, run_id: str, ref: str, limit: int) -> bool:
        self.asked.append("files")
        came = self.comes.pop(0) if self.comes else True
        if isinstance(came, Exception):
            raise came
        return came

    async def remove(self, run_id: str, ref: str, peaks: bool, within: float | None = None) -> sandbox.Removed:
        self.asked.append("remove")
        return sandbox.Removed(True, 1, None)

    async def used(self, ref: str, run_id: str) -> tuple[int, int]:
        return self.used_bytes

    async def lost_service(self, run_id: str, services: object) -> str:
        return self.lost

    async def is_running(self, run_id: str) -> bool:
        self.asked.append("is it running")
        return True


# The real ones, which the fixtures of these tests replace.
_RELEASE, _LEASE = activities._release, activities._lease


@pytest.fixture
def elsewhere(run: Run, monkeypatch: pytest.MonkeyPatch) -> Elsewhere:  # noqa: F811
    there = Elsewhere(run)
    revoke, usage = activities._revoke_grant, activities._usage

    async def sandboxes(run_id: str, *, must_know: bool = False) -> Elsewhere:
        assert run_id == run.run_id
        if there.unknown and must_know:
            raise run_server.ServerUnknown(
                f"Muxxy could not read which server run {run_id} is on: connection refused.", "Muxxy tries again."
            )
        return there

    async def revoking(tag: str, grant: str) -> str | None:
        there.asked.append("grant")
        return await revoke(tag, grant)

    async def reading(*args: object) -> dict:
        there.asked.append("usage")
        return await usage(*args)  # type: ignore[arg-type]

    async def docker(*args: str, **fields: object) -> tuple[int, str, str]:
        raise AssertionError(f"this server's Docker was asked: {args}")

    monkeypatch.setattr(run_server, "sandboxes", sandboxes)
    monkeypatch.setattr(activities, "_revoke_grant", revoking)
    monkeypatch.setattr(activities, "_usage", reading)
    monkeypatch.setattr(activities, "_release", _RELEASE)
    monkeypatch.setattr(sandbox, "_docker", docker)
    return there


async def _cleaned(run: Run, attempt: int = 1) -> CleanupResult:  # noqa: F811
    env = ActivityEnvironment()
    env.info = replace(run.env.info, attempt=attempt, retry_policy=RetryPolicy(maximum_attempts=3))
    return await env.run(activities.cleanup_run, run.run_id)


async def test_the_files_come_back_before_the_usage_the_grant_and_the_sandbox(run, elsewhere):  # noqa: F811
    run.server = Server(2, ends="completed")

    result = await run.try_()

    assert result.status == "FINISHED"
    assert elsewhere.asked == ["files", "usage", "grant", "remove"]
    assert run.beats[-1]["files_back"] is True


async def test_a_run_whose_files_do_not_come_back_is_not_finished(run, elsewhere):  # noqa: F811
    run.server = Server(2, ends="completed")
    elsewhere.comes = [sandbox.SandboxError("no answer"), False, True]

    assert await run.fails(1) == "HarnessUnavailable"
    assert await run.fails(2) == "HarnessUnavailable", "a server that lost them has nothing to publish"
    assert elsewhere.asked == ["files", "files"], "its grant and its sandbox are there for the next attempt"
    assert run.run_id in run.gateway.grants

    result = await run.try_(3)

    assert result.status == "FINISHED" and run.server.started == 1, "the same run, on the same sandbox"
    assert elsewhere.asked[2:] == ["files", "usage", "grant", "remove"]


async def test_a_run_is_not_finished_while_nothing_says_which_server_it_is_on(run, elsewhere):  # noqa: F811
    """A worker that started anew has met no run. Taken to be here, a run on another server would publish the files it
    started with, and what it changed there would be removed with its sandbox."""
    run.server = Server(2, ends="completed")
    elsewhere.unknown = True

    assert await run.fails(1) == "HarnessUnavailable"
    assert elsewhere.asked == [] and not run.beats[-1].get("files_back")
    assert run.run_id in run.gateway.grants, "its grant and its sandbox are there for the next attempt"

    elsewhere.unknown = False
    result = await run.try_(2)

    assert result.status == "FINISHED" and run.server.started == 1, "the same run, on the same sandbox"
    assert elsewhere.asked == ["files", "usage", "grant", "remove"]


async def test_files_that_came_back_are_not_asked_for_again(run, elsewhere):  # noqa: F811
    """The first attempt brought them, then could not read the usage. Publish may be reading them by the third."""
    run.server = Server(2, ends="completed")
    run.server.mute = True
    await run.fails(1)
    run.server.mute = False

    await run.try_(2)

    assert elsewhere.asked.count("files") == 1


async def test_a_stopped_run_keeps_its_work_and_its_cause(run, elsewhere):  # noqa: F811
    run.server = Server(2)
    elsewhere.lost = "its database stopped"

    assert await run.fails() == SERVICE
    assert elsewhere.asked[:3] == ["files", "grant", "remove"]


@pytest.mark.parametrize("seen_by", ("the watch", "the tar"))
async def test_a_run_past_its_disk_limit_loses_both_copies(run, elsewhere, seen_by):  # noqa: F811
    run.folder.mkdir(parents=True)
    if seen_by == "the watch":
        run.server = Server(2)
        elsewhere.used_bytes = (2 * 1024**3, 0)
    else:
        run.server = Server(2, ends="completed")
        elsewhere.comes = [run_files.OverLimit("its files and the repos it reads hold 2 GB, over the limit of 1 GB")]

    assert await run.fails() == DISK

    assert elsewhere.asked.count("files") == (0 if seen_by == "the watch" else 1)
    assert "remove" in elsewhere.asked and not run.folder.exists()


async def test_a_run_that_finished_as_its_disk_filled_still_brings_its_work_back(run, elsewhere):  # noqa: F811
    run.server = Server(2, ends="completed")
    run.server.ends_after = run.server.asked
    elsewhere.used_bytes = (2 * 1024**3, 0)

    assert (await run.try_()).status == "FINISHED"
    assert elsewhere.asked == ["files", "usage", "grant", "remove"]


async def test_a_git_repository_in_the_workspace_ends_the_run_with_the_words_it_always_had(run, elsewhere):  # noqa: F811
    run.server = Server(2, ends="completed")
    elsewhere.comes = [code_hosts.CodeHostError(NESTED, retryable=False)]

    with pytest.raises(ApplicationError, match="left a git repository inside its workspace") as ended:
        await run.try_()

    assert ended.value.type == "CodeHostError" and ended.value.non_retryable
    assert elsewhere.asked == ["files", "grant", "remove"], "they never can come, so nothing waits for them"


@pytest.mark.parametrize("comes", (True, False), ids=("they come", "they do not"))
async def test_a_canceled_runs_sandbox_goes_only_once_its_files_came(run, elsewhere, monkeypatch, comes):  # noqa: F811
    run.server = Server(2)
    run.server.answers_cancel = True
    streaming = asyncio.Event()
    events = run.server._events

    async def told(after: int) -> AsyncIterator[bytes]:
        async for event in events(after):
            yield event
            streaming.set()

    run.server._events = told
    elsewhere.comes = [] if comes else [sandbox.SandboxError("no answer")]
    monkeypatch.setattr(activity, "cancellation_details", lambda: SimpleNamespace(cancel_requested=True))
    going = asyncio.create_task(run.try_())
    await asyncio.wait_for(streaming.wait(), 10)
    run.env.cancel()
    with pytest.raises(asyncio.CancelledError):
        await going

    assert elsewhere.asked == (["files", "grant", "remove"] if comes else ["files", "grant"])
    await _cleaned(run)
    assert elsewhere.asked[-3:] == ["files", "grant", "remove"], "cleanup_run asks for them first"


def _lost(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """Which of the two lines says a run's files are lost, each with what System health is told it means."""
    said = ("did not send what the run changed", "cannot come back from its server")
    return [
        (text, vars(record)["problem"]) for record in caplog.records for text in said if text in record.getMessage()
    ]


async def test_the_cleanup_is_tried_again_for_the_files_and_its_last_try_goes_on(run, elsewhere, caplog):  # noqa: F811
    elsewhere.comes = [sandbox.SandboxError("no answer")] * 2
    with pytest.raises(ApplicationError, match="did not come back from its server") as failed:
        await _cleaned(run, 2)
    assert failed.value.type == "HarnessUnavailable" and not failed.value.non_retryable
    assert elsewhere.asked == ["files"]

    await _cleaned(run, 3)

    assert elsewhere.asked == ["files", "files", "grant", "remove"]
    assert _lost(caplog) == [("did not send what the run changed", "outside")]


async def test_the_cleanup_is_tried_again_until_it_knows_the_runs_server_and_its_last_try_goes_on(
    run,  # noqa: F811
    elsewhere,
    caplog,
):
    elsewhere.unknown = True
    with pytest.raises(ApplicationError, match="could not read which server run") as failed:
        await _cleaned(run, 2)
    assert failed.value.type == "HarnessUnavailable" and not failed.value.non_retryable
    assert elsewhere.asked == [], "neither its grant nor its sandbox goes before its files could come"

    await _cleaned(run, 3)

    assert elsewhere.asked[-2:] == ["grant", "remove"], "the last try asks as every other step does (run_server.of)"
    assert _lost(caplog) == []


@pytest.mark.parametrize("why", (run_files.OverLimit("too much"), code_hosts.CodeHostError(NESTED, retryable=False)))
async def test_the_cleanup_does_not_wait_for_files_that_never_can_come(run, elsewhere, why, caplog):  # noqa: F811
    elsewhere.comes = [why]

    await _cleaned(run, 1)

    assert elsewhere.asked == ["files", "grant", "remove"]
    assert _lost(caplog) == [("cannot come back from its server", "work")]


async def test_a_cleanup_whose_files_take_too_long_is_tried_again(run, elsewhere, monkeypatch):  # noqa: F811
    async def slow(*args: object) -> bool:
        await asyncio.sleep(60)
        return True

    monkeypatch.setattr(activities, "files_back_seconds", lambda gb: 0.01)
    monkeypatch.setattr(elsewhere, "bring_back", slow)
    with pytest.raises(ApplicationError, match="they did not come within"):
        await _cleaned(run, 1)


def test_a_cleanup_has_time_for_all_it_waits_for():
    """Past its timeout Temporal stops it, and its last try would then neither revoke the grant nor say what is lost.
    The two steps that keep paused work wait for no files: a worker that died in one is noticed after a minute."""
    waits = activities.FILES_BACK_MOST + activities.RELEASE_SECONDS + activities.SLOT_SECONDS
    # The rest is for the grant, whose cost the HTTP Gateway is asked for.
    assert waits + 60 <= workflows.CLEANUP_RUN_TIMEOUT.total_seconds()
    assert workflows.CLEANUP_TIMEOUT.total_seconds() == 60


@pytest.mark.parametrize(("gb", "seconds"), [(1, 87), (10, 328), (100, 480)])
def test_a_cleanup_waits_as_long_as_files_up_to_the_disk_limit_take(gb: int, seconds: int):
    """A workspace at the limit of 10 GB takes about 240 seconds from an added server's disk. Every try once stopped at
    180, so the run's work was lost."""
    assert round(activities.files_back_seconds(gb)) == seconds


async def test_a_cleanup_waits_for_the_limit_set_now(run, elsewhere, monkeypatch):  # noqa: F811
    asked: list[int] = []
    monkeypatch.setattr(activities.disk_watch, "limit_gb", lambda: 7)
    monkeypatch.setattr(activities, "files_back_seconds", lambda gb: asked.append(gb) or 60.0)

    await _cleaned(run, 1)

    assert asked == [7]


async def test_a_run_here_moves_no_files(run, elsewhere):  # noqa: F811
    run.server = Server(2, ends="completed")
    elsewhere.here = True

    await run.try_()
    await _cleaned(run)

    assert "files" not in elsewhere.asked


async def _leases(run: Run, elsewhere: Elsewhere, monkeypatch: pytest.MonkeyPatch, fails: Exception) -> str:  # noqa: F811
    """A lease whose sandbox does not start for this error, and the text it ends the run with."""

    async def no_slot(*args: object) -> None:
        return None

    async def ensure(*args: object) -> sandbox.Sandbox:
        raise fails

    monkeypatch.setattr(activities, "_ask_slot", no_slot)
    elsewhere.ensure = ensure  # type: ignore[attr-defined]
    ref = ref_for(run.env.info.workflow_id)
    with pytest.raises(ApplicationError) as failed:
        await ActivityEnvironment().run(_LEASE, "[test]", run.run_id, ref, "img", sandbox.Resources())
    return f"{failed.value.type}: {failed.value.message}"


async def test_a_lease_there_that_fails_holds_no_start_here(run, elsewhere, monkeypatch):  # noqa: F811
    """sandbox_host is the main server's Docker. Another server's trouble does not make every task wait for it."""
    noted: list[str] = []
    monkeypatch.setattr(activities.outside, "gave_up", lambda system, why: noted.append(system))
    for here in (False, True):
        elsewhere.here = here
        failed = await _leases(run, elsewhere, monkeypatch, sandbox.SandboxError("mh-server-1: no answer"))
        assert failed == "SandboxUnavailable: mh-server-1: no answer"
        assert noted == (["sandbox_host"] if here else [])


async def test_a_run_too_large_to_send_out_ends_as_one_over_its_disk_limit(run, elsewhere, monkeypatch):  # noqa: F811
    run.folder.mkdir(parents=True)
    over = run_files.OverLimit("its files and the repos it reads hold 2 GB, over the limit of 1 GB")

    failed = await _leases(run, elsewhere, monkeypatch, over)

    assert failed.startswith(f"{DISK}: Muxxy stopped the run because {over}. It removed the run's task sandbox")
    assert not run.folder.exists()


async def test_a_run_that_is_over_gives_its_place_back_whatever_its_server_still_holds(run, elsewhere, monkeypatch):  # noqa: F811
    """The looks there remove what is left. A server that stopped would otherwise hold the place for good."""
    released: list[str] = []
    monkeypatch.setenv("MH_SERVICE_KEY", "svc")
    monkeypatch.setattr(clients, "scheduler", lambda: SimpleNamespace(release_slot=released.append))
    await run.env.run(slot_activities.give_up_run_slot, run.run_id)
    assert released == [run.run_id] and elsewhere.asked == []
