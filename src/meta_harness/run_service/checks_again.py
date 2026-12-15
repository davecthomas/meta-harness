"""Running checks again on a commit, and the record of it.

A failed check gets one re-run for a task, until a person retries it (`rerun_checks`): a check that failed by chance
passes it. A stopped check gets one start at each commit, apart from that re-run (`start_checks`). Both ask the code
host to run a GitHub Actions workflow run's failed jobs again, which runs its stopped jobs too (`run_again`), and both
are recorded in the supervisor's ledger and on the task's timeline (`remedy_applied`). The ledger is what counts them
for a pull request. The base's repair runs its newest commit's checks again through the same loop, and counts them by
the code host's attempts (`attempts`, `starts`), since the base has no task of its own (base_repair.py).

What decides whether a check runs again is failures.of_check, which takes plain values. `of_run` asks it of a check
as the code host reported it, with what the caller counted, and `usual_seconds` and `stopped_step` read what it needs
of a check its time limit stopped (`at_limit`). The waits for a pull request's checks and a merge commit's, and the
base's repair, all ask through these.

These functions log nothing: each caller logs what failed in its own words, under its own name, since System health
knows a problem by the words and the file that logged it.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from meta_harness import code_hosts, db
from meta_harness.run_service import events
from meta_harness.supervisor import failures

# The remedies the ledger records them under. They are apart, so a start never uses up a failed check's one re-run
# (nor the other way round), and Repo health's count of checks that failed by chance leaves the starts out
# (planner/repo_health.py). The task policy's remedies.rerun_checks turns both on and off.
RERUN = "rerun_checks"
START = "start_checks"


@dataclass
class Earlier:
    """What a task ran again before, from the ledger: the failed checks re-run since a person last retried it
    (rerun), the stopped checks started at this commit since then (started), how often each was started at this
    commit in all (started_ever), and that count of a person's retries (retries, the task's person_retries). read:
    whether the ledger was read; error: why it could not be."""

    rerun: set[str] = field(default_factory=set)
    started: set[str] = field(default_factory=set)
    started_ever: dict[str, int] = field(default_factory=dict)
    retries: int = 0
    read: bool = False
    error: Exception | None = None


def earlier(task_id: str, sha: str) -> Earlier:
    """What the task ran again before, read in one database session. Nothing for a run outside the Task API, which
    has no ledger rows, and nothing with the error when the ledger cannot be read."""
    if not task_id:
        return Earlier()
    try:
        with db.session(autocommit=True) as conn:
            row = conn.execute("SELECT person_retries FROM tasks.task WHERE id = %s", (task_id,)).fetchone()
            retries = int(row[0]) if row else 0
            rows = conn.execute(
                "SELECT remedy, finding FROM supervisor.remedy WHERE task_id = %s AND remedy IN (%s, %s) "
                "AND finding IS NOT NULL",
                (task_id, RERUN, START),
            ).fetchall()
    except Exception as err:  # noqa: BLE001 - the caller logs it, and goes on as with nothing run again
        return Earlier(error=err)
    found = Earlier(retries=retries, read=True)
    for remedy, finding in rows:
        try:
            said = json.loads(finding)
        except (TypeError, ValueError):
            continue
        if not isinstance(said, dict):
            continue
        names = [str(n) for n in said.get("checks") or []]
        now = said.get("retries") == retries
        if remedy == RERUN and now:
            found.rerun.update(names)
        elif remedy == START and said.get("commit") == sha:
            for name in names:
                found.started_ever[name] = found.started_ever.get(name, 0) + 1
            if now:
                found.started.update(names)
    return found


@dataclass
class Again:
    """What a run of checks again did: the checks it ran again, and each workflow run the code host refused, with
    its checks and the error."""

    ran: list[code_hosts.CheckRun] = field(default_factory=list)
    refused: list[tuple[int, list[code_hosts.CheckRun], code_hosts.CodeHostError]] = field(default_factory=list)


async def attempts(
    repo: str, runs: Sequence[code_hosts.CheckRun]
) -> tuple[dict[int, int], list[tuple[int, list[code_hosts.CheckRun], code_hosts.CodeHostError]]]:
    """The attempt each GitHub Actions workflow run behind these checks is at: the code host's count of how often its
    jobs ran at this commit, which a commit with no ledger of its own (the base's) counts its re-runs and starts by.
    Also each workflow run whose attempt could not be read, with its checks and the error."""
    found: dict[int, int] = {}
    unread: list[tuple[int, list[code_hosts.CheckRun], code_hosts.CodeHostError]] = []
    for run_id in sorted({r.actions_run for r in runs if r.actions_run}):
        try:
            found[run_id] = await code_hosts.of().run_attempt(repo, run_id)
        except code_hosts.CodeHostError as err:
            unread.append((run_id, [r for r in runs if r.actions_run == run_id], err))
    return found, unread


def starts(run: code_hosts.CheckRun, found: dict[int, int]) -> int:
    """How often a check was started again at its commit, from its workflow run's attempt (`attempts`): each attempt
    past the first is one. An attempt that could not be read counts as the first, so no start is known. That is the
    one reading the callers can share: none of them starts a check again on a count it could not read (the base's
    repair takes such a check as not startable), so an unread attempt never starts a check twice, and a person told
    of it is told it stopped, never that it stopped twice."""
    return max(0, found.get(run.actions_run or 0, 1) - 1)


def of_run(
    run: code_hosts.CheckRun,
    *,
    stop: str | None = None,
    on_base: bool = False,
    actions_down: bool = False,
    newer_commit: bool = False,
    rerun_left: bool = False,
    starts: int = 0,
    startable: bool = True,
    usual_seconds: int | None = None,
) -> failures.CheckFailure:
    """failures.of_check's answer for a check that did not pass, as the code host reported it, with what the caller
    counted of it (the keywords are of_check's). stop: why it stopped, when the caller reads the host's reason another
    way (the wait for a pull request's checks reads a replaced check on a head that has not moved as canceled once its
    newer run did not show)."""
    return failures.of_check(
        run.ended,
        run.stop if stop is None else stop,
        on_base=on_base,
        actions_down=actions_down,
        newer_commit=newer_commit,
        rerun_left=rerun_left,
        starts=starts,
        startable=startable,
        limit_seconds=run.limit_seconds,
        usual_seconds=usual_seconds,
    )


def at_limit(run: code_hosts.CheckRun) -> bool:
    """Whether a check's time limit stopped it: only then do how long it usually takes and the step it was in say
    whether the work makes it run too long."""
    return run.stop == code_hosts.TIME_LIMIT


async def usual_seconds(repo: str) -> tuple[dict[str, int], code_hosts.CodeHostError | None]:
    """How long the repo's checks usually take, by name (code_hosts usual_seconds, as Repo health reads it). None
    known, with the error, when it cannot be read: a check stopped at its limit then goes to a person, never to a fix
    run. A caller reads it only for a check at its limit (`at_limit`)."""
    try:
        return await code_hosts.of().usual_seconds(repo), None
    except code_hosts.CodeHostError as err:
        return {}, err


async def stopped_step(repo: str, run: code_hosts.CheckRun) -> tuple[str, code_hosts.CodeHostError | None]:
    """The step a check's GitHub Actions job was running when its time limit stopped it. "" for another stop and for a
    check that is no GitHub Actions job, and "" with the error when it cannot be read."""
    if not at_limit(run) or not run.actions_run:
        return "", None
    try:
        return await code_hosts.of().stopped_step(repo, run.actions_run, run.name), None
    except code_hosts.CodeHostError as err:
        return "", err


async def run_again(
    repo: str,
    runs: Sequence[code_hosts.CheckRun],
    bound: Callable[[code_hosts.CheckRun], int | None],
    before: Callable[[], Awaitable[None]] | None = None,
) -> Again:
    """Runs checks again: for each GitHub Actions workflow run behind them, its failed jobs, which runs its stopped
    jobs too. bound: for each check, the highest attempt its workflow run may be at for the check to run again, or
    None for no bound; a workflow run whose checks all have none is not asked its attempt. A workflow run none of
    whose checks may run again is left alone. A check that is no GitHub Actions job cannot be run again, and is left
    out. before: awaited right before each workflow run is run again, such as a look that the commit is still the
    newest; what it raises ends the loop and goes to the caller."""
    done = Again()
    for run_id in sorted({r.actions_run for r in runs if r.actions_run}):
        mine = [r for r in runs if r.actions_run == run_id]
        bounds = [bound(r) for r in mine]
        try:
            if all(most is None for most in bounds):
                allowed = mine
            else:
                attempt = await code_hosts.of().run_attempt(repo, run_id)
                allowed = [r for r, most in zip(mine, bounds, strict=True) if most is None or attempt <= most]
            if not allowed:
                continue
            if before is not None:
                await before()
            await code_hosts.of().rerun_failed_jobs(repo, run_id)
        except code_hosts.CodeHostError as err:
            done.refused.append((run_id, mine, err))
            continue
        done.ran += allowed
    return done


async def record(
    task_id: str,
    sha: str,
    names: Sequence[str],
    *,
    remedy: str,
    situation: str,
    because: str,
    did: str,
    next_step: str,
    most: int,
    finding: dict[str, Any] | None = None,
    retries: int | None = None,
    apart: Sequence[str] = (),
) -> Exception | None:
    """One run of checks again in the ledger and on the task's timeline. finding: what the ledger keeps to count it
    by (earlier). apart: what else tells this event from another of its remedy at the commit; retries, the person's
    retries it counts against, does too. Returns why the ledger row could not be written: the run again stands, and
    the event is still sent. Nothing for a run outside the Task API."""
    if not task_id:
        return None
    row = {
        "task_id": task_id,
        "goal_id": None,
        "situation": situation,
        "remedy": remedy,
        "try": 1,
        "of": most,
        "outcome": "started",
        "because": because,
        "did": did,
        "next": next_step,
        "error": None,
        "finding": json.dumps(finding) if finding is not None else None,
    }
    failed: Exception | None = None
    try:
        from meta_harness.supervisor import ledger

        await asyncio.to_thread(ledger.write, row)
    except Exception as err:  # noqa: BLE001 - the caller logs it; only the record is missing
        failed = err
    payload = {k: row[k] for k in ("situation", "remedy", "try", "outcome", "because", "did", "next")}
    events.emit(
        "remedy_applied",
        {**payload, "of": most},
        task_id=task_id,
        event_id=events.stable_id(task_id, remedy, sha, *apart, since=retries),
    )
    return failed
