"""Background work runs under meta_harness/passes.py: named, its failure recorded and logged, never lost."""

import asyncio
import logging
import re
from pathlib import Path

import pytest

from meta_harness import passes, work

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
# A workflow's tasks are Temporal's: it replays them, and a workflow may not log, keep time or hold state here.
TEMPORALS = {"run_service/workflows.py"}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(passes, "_statuses", {})


async def test_a_turn_that_fails_is_recorded_and_logged_and_the_next_still_runs(caplog):
    turns = []

    async def turn() -> None:
        turns.append(work.current())
        if len(turns) == 1:
            raise RuntimeError("the tracker is down")

    with caplog.at_level(logging.ERROR):
        task = passes.every("sweep", 0, turn)
        while len(turns) < 2:
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        passes.stop(task)
    found = passes.status("sweep")
    assert found.failures == 1 and found.runs >= 2
    assert any(
        r.name == "meta_harness.passes.sweep" and "the tracker is down" in r.getMessage() for r in caplog.records
    )
    # Each turn is the deployment's own work, by name: who pays and who it reads as are said.
    assert turns[0].named and turns[0].payer_named and turns[0].payer is None


async def test_a_pass_says_why_it_last_failed_until_a_turn_works():
    async def fails() -> None:
        raise RuntimeError("no room")

    async def works() -> str:
        return "done"

    assert await passes.part("harvest", fails) is None
    assert passes.status("harvest").failing == 1 and "no room" in passes.status("harvest").last_error
    assert await passes.part("harvest", works) == "done"
    assert passes.status("harvest").failing == 0 and passes.status("harvest").last_error == ""
    assert [s["name"] for s in passes.statuses()] == ["harvest"]


async def test_work_started_behind_a_request_keeps_its_work_and_its_failure(caplog):
    seen = []

    async def behind() -> None:
        seen.append(work.current().payer)
        raise RuntimeError("lost before")

    with work.Work.as_user("ana@example.com").run(), caplog.at_level(logging.ERROR):
        task = passes.once("sweep of one goal", behind())
    assert await task is None
    assert seen == ["ana@example.com"]
    assert passes.status("sweep of one goal").failures == 1
    assert any("lost before" in r.getMessage() for r in caplog.records)


async def test_awaited_work_keeps_its_work_gives_its_answer_and_raises_its_failure_to_the_awaiter(caplog):
    async def answers() -> str:
        return work.current().payer or ""

    async def fails() -> None:
        raise RuntimeError("the tracker is down")

    with work.Work.as_user("ana@example.com").run(), caplog.at_level(logging.ERROR):
        answer = passes.awaited("issue search", answers())
        failing = passes.awaited("issue search", fails())
    assert await answer == "ana@example.com"
    with pytest.raises(RuntimeError, match="the tracker is down"):
        await failing
    found = passes.status("issue search")
    assert (found.runs, found.failures, found.last_error) == (2, 1, "the tracker is down")
    assert not caplog.records, "the awaiter reports the failure, so it is logged once, there"


async def test_run_raises_what_its_body_raised():
    async def fails() -> None:
        raise ValueError("bad")

    with pytest.raises(ValueError):
        await passes.run("check", fails)
    assert passes.status("check").failures == 1


def test_only_passes_starts_a_task():
    starts = re.compile(r"\basyncio\.(create_task|ensure_future)\(")
    found = {
        str(p.relative_to(SRC))
        for p in SRC.rglob("*.py")
        if p.name != "passes.py"
        and str(p.relative_to(SRC)) not in TEMPORALS
        and starts.search(p.read_text(encoding="utf-8"))
    }
    assert not found, f"start it with passes.once, passes.awaited or passes.every: {sorted(found)}"
