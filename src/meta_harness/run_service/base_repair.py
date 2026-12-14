"""A base branch whose own checks fail on the code host is repaired: rerun first, then fixed, then asked about.

Once nothing repaired one: a download that failed by chance held every merge until someone reran it by hand.
A failing base holds no merge now. A pull request merges when main is better with it than without it, and the
base's own failure is separate work. So whoever looks at the base (a merge, a task's first run, a task waiting
on its own merge's checks, and the goal's sweep while it fails) calls `look`:

    healthy     every check on the base's newest commit passed, or it runs none
    running     a check has not finished
    rerunning   a check failed, and its failed GitHub Actions jobs are running again
    failed      they failed again, or there was nothing to rerun: the planner starts one task to fix the base
                (planner/base_fix.py)

One row for each commit (`run_service.base_repair`) is what keeps two tasks from rerunning the same jobs. A
commit a task merged is that task's to fix, as it always was: `watch` says so before its checks end, so the
planner does not start a second fix beside it.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import db, outside
from meta_harness import code_hosts
from meta_harness import errors

log = logging.getLogger("meta_harness.run_service")

HEALTHY, RUNNING, RERUNNING, FAILED = "healthy", "running", "rerunning", "failed"
# How long a rerun's jobs may take to appear before the old failures are taken as its result. Also how long one
# caller has to ask for a rerun before another may.
RERUN_SHOWS_SECONDS = 180


class RepairError(errors.OutsideError, RuntimeError):
    """A rerun an operator asked for could not be started. The message says what to do."""


def healthy(run: code_hosts.CheckRun) -> bool:
    """Whether a check's ending is no sign the base is broken: it passed, or the code host canceled it. A deploy a
    later merge replaced ends canceled. Every reader of a base's checks asks this: base repair, whose a change's
    failure is (base_failures.py) and the base's health before a merge (activities.base_health)."""
    return run.ended == code_hosts.PASSED or run.stop in code_hosts.CANCELED_STOPS


@dataclass
class Base:
    """How a base branch's newest commit stands. checks: the names that failed or are still running. reran: the
    checks this look asked the code host to run again."""

    state: str
    sha: str = ""
    checks: list[str] = field(default_factory=list)
    reran: list[str] = field(default_factory=list)


def most_reruns() -> int:
    """How many times a failed job is run again before its failure stands (the task policy's rerun_checks)."""
    from meta_harness.config.kinds import remedy_tries
    from meta_harness.run_service import routing

    return remedy_tries(routing.task_policy(), "rerun_checks")


def watch(repo: str, base: str, sha: str, task_id: str, goal_id: str) -> None:
    """Records that this task merged the commit, so what its checks find is this task's to fix."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO run_service.base_repair (repo, commit_sha, base, task_id, goal_id) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (repo, commit_sha) DO UPDATE "
            "SET task_id = EXCLUDED.task_id, goal_id = EXCLUDED.goal_id",
            (repo.lower(), sha, base, task_id, goal_id),
        )


def merged_by(repo: str, sha: str) -> str:
    """The task that merged the commit, as `watch` recorded it; "" when no task did."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT task_id FROM run_service.base_repair WHERE repo = %s AND commit_sha = %s", (repo.lower(), sha)
        ).fetchone()
    return str(row[0]) if row else ""


def current(repo: str) -> dict[str, Any] | None:
    """The repo's base at its newest commit anyone looked at; None when nobody has."""
    with db.session(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT *, coalesce(looked_at < now() - interval '1 minute', true) AS old "
            "FROM run_service.base_repair WHERE repo = %s AND looked_at IS NOT NULL ORDER BY looked_at DESC LIMIT 1",
            (repo.lower(),),
        )
        return cur.fetchone()


def _seen(repo: str, base: str, sha: str, state: str, goal_id: str, checks: list[dict] | None = None) -> str:
    """Records how the commit stands, and returns the state kept. While a rerun is under way its running checks
    are the rerun's, so a commit that is rerunning stays so until they end."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "INSERT INTO run_service.base_repair AS kept (repo, commit_sha, base, state, checks, goal_id, looked_at) "
            "VALUES (%(repo)s, %(sha)s, %(base)s, %(state)s, %(checks)s, %(goal)s, now()) "
            "ON CONFLICT (repo, commit_sha) DO UPDATE SET looked_at = now(), checks = EXCLUDED.checks, "
            "goal_id = CASE WHEN kept.goal_id = '' THEN EXCLUDED.goal_id ELSE kept.goal_id END, "
            "state = CASE WHEN EXCLUDED.state = 'running' AND kept.state = 'rerunning' THEN kept.state "
            "ELSE EXCLUDED.state END RETURNING state",
            {
                "repo": repo.lower(),
                "sha": sha,
                "base": base,
                "state": state,
                "checks": Jsonb(checks or []),
                "goal": goal_id,
            },
        ).fetchone()
    return str(row[0]) if row else state


def _claim(repo: str, base: str, sha: str, goal_id: str) -> bool:
    """Takes the next step for a failed commit, for this caller alone. Refused while another caller holds it or
    its rerun has not had time to show, and once its failure stands. A caller that died gives it up in time."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "INSERT INTO run_service.base_repair AS kept "
            "(repo, commit_sha, base, state, goal_id, rerun_at, looked_at) "
            "VALUES (%(repo)s, %(sha)s, %(base)s, 'rerunning', %(goal)s, now(), now()) "
            "ON CONFLICT (repo, commit_sha) DO UPDATE SET state = 'rerunning', rerun_at = now(), looked_at = now(), "
            "goal_id = CASE WHEN kept.goal_id = '' THEN EXCLUDED.goal_id ELSE kept.goal_id END "
            "WHERE kept.state <> 'failed' AND (kept.rerun_at IS NULL "
            "OR kept.rerun_at < now() - make_interval(secs => %(shows)s)) RETURNING 1",
            {"repo": repo.lower(), "sha": sha, "base": base, "goal": goal_id, "shows": RERUN_SHOWS_SECONDS},
        ).fetchone()
    return row is not None


class _Moved(Exception):
    """The base has a newer commit, so nothing is rerun on this one."""


async def _rerun(
    repo: str, base: str, sha: str, failed: list[code_hosts.CheckRun], most: int | None
) -> tuple[list[str], str]:
    """Runs the failed Actions jobs again, each workflow run at most `most` times (None: an operator asked, so
    however often it ran). Returns the checks being run again, and why one could not be.

    The base's newest commit is read again right before each rerun: a failed job may be a deploy, and one run
    again on an older commit would put old code over new.

    Raises:
        _Moved: The base has a newer commit.
    """
    again: list[str] = []
    why = ""
    for run_id in sorted({r.actions_run for r in failed if r.actions_run}):
        try:
            if most is not None and await code_hosts.of().run_attempt(repo, run_id) > most:
                continue
            if await code_hosts.of().branch_head(repo, base) != sha:
                raise _Moved
            await code_hosts.of().rerun_failed_jobs(repo, run_id)
        except code_hosts.CodeHostError as err:
            why = str(err)
            log.warning(
                "%s: could not rerun workflow run %s: %s; its failure stands",
                repo,
                run_id,
                err,
                extra={"problem": "outside"},
            )
            continue
        again += [r.name for r in failed if r.actions_run == run_id]
    return again, why


async def _evidence(repo: str, failed: list[code_hosts.CheckRun]) -> list[dict]:
    """What each failed check says: its job's log up to where it failed, else its summary, and its run's page."""
    found = []
    for run in failed:
        output = ""
        if run.actions_run and len(found) < code_hosts.JOB_LOGS_MOST:
            try:
                output = await code_hosts.of().failed_job_log(repo, run.actions_run, run.name)
            except code_hosts.CodeHostError as err:
                log.warning(
                    "%s: the log of the failed check %s could not be read: %s",
                    repo,
                    run.name,
                    err,
                    extra={"problem": "outside"},
                )
        url = f"https://github.com/{repo}/actions/runs/{run.actions_run}" if run.actions_run else ""
        found.append({"name": run.name, "output": output or run.summary, "url": url})
    return found


async def look(repo: str, base: str, goal_id: str = "") -> Base:
    """How the base's newest commit stands now, after taking the next step for a failed one. Calling it again,
    from anywhere, repeats nothing. A local repo has no checks, and is healthy.

    Raises:
        CodeHostError: The code host could not be asked.
    """
    if code_hosts.is_local(repo):
        return Base(HEALTHY)
    sha = await code_hosts.of().branch_head(repo, base)
    runs = await code_hosts.of().check_runs(repo, sha)
    failed = [r for r in runs if r.status == "completed" and not healthy(r)]
    running = sorted({r.name for r in runs if r.status != "completed"})
    if not runs and await code_hosts.of().pending_suites(repo, sha):
        # A commit pushed a moment ago: its workflows are queued and none of their jobs is a check yet.
        running = ["checks that have not started"]
    if running:
        # GitHub reruns a workflow run's failed jobs only once the whole run has ended, so a failure waits too.
        state = await asyncio.to_thread(_seen, repo, base, sha, RUNNING, goal_id)
        return Base(state, sha, sorted({r.name for r in failed}) or running)
    if not failed:
        await asyncio.to_thread(_seen, repo, base, sha, HEALTHY, goal_id)
        return Base(HEALTHY, sha)
    names = sorted({r.name for r in failed})
    if (await outside.health()).is_down(HELD_BY):
        # Checks that failed while GitHub Actions is down say nothing about the branch, and a rerun now starts
        # nothing or fails the same way. They are held: not rerun, not counted as failing, and no fix task is
        # started for them until they have run again after Actions is back.
        await asyncio.to_thread(_seen, repo, base, sha, RUNNING, goal_id)
        await asyncio.to_thread(_hold, repo, sha, HELD_BY)
        return Base(RUNNING, sha, names)
    if await asyncio.to_thread(_release, repo, sha):
        # Held through an outage that is over: the failed jobs run once more, however often they ran before,
        # and what they say then is the first that counts.
        try:
            again, _ = await _rerun(repo, base, sha, failed, None)
        except _Moved:
            return Base(RUNNING, sha, names)
        if again:
            await asyncio.to_thread(_rerunning, repo, sha)
            return Base(RERUNNING, sha, names, reran=sorted(set(again)))
    if not await asyncio.to_thread(_claim, repo, base, sha, goal_id):
        kept = await asyncio.to_thread(_touch, repo, sha)
        return Base(kept, sha, names)
    try:
        again, _ = await _rerun(repo, base, sha, failed, await asyncio.to_thread(most_reruns))
    except _Moved:
        # The newer commit's own checks decide, at the next look.
        return Base(RUNNING, sha, names)
    if again:
        return Base(RERUNNING, sha, names, reran=sorted(set(again)))
    evidence = await _evidence(repo, failed)
    await asyncio.to_thread(_seen, repo, base, sha, FAILED, goal_id, evidence)
    return Base(FAILED, sha, names)


# The outside system whose outage holds a base's failed checks.
HELD_BY = "github_actions"


def _hold(repo: str, sha: str, system: str) -> None:
    """Marks the commit's failed checks as held by an outside system's outage."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE run_service.base_repair SET held_by = %s WHERE repo = %s AND commit_sha = %s",
            (system, repo.lower(), sha),
        )


def _release(repo: str, sha: str) -> bool:
    """Ends the hold on the commit's failed checks. True for the one caller that ended it."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "UPDATE run_service.base_repair SET held_by = NULL WHERE repo = %s AND commit_sha = %s "
            "AND held_by IS NOT NULL RETURNING 1",
            (repo.lower(), sha),
        ).fetchone()
    return row is not None


def _rerunning(repo: str, sha: str) -> None:
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE run_service.base_repair SET state = 'rerunning', rerun_at = now(), looked_at = now() "
            "WHERE repo = %s AND commit_sha = %s",
            (repo.lower(), sha),
        )


def held_by(repo: str) -> str:
    """The outside system the base's failed checks are held by, or "" when they are not held."""
    row = current(repo)
    return str((row or {}).get("held_by") or "")


def _touch(repo: str, sha: str) -> str:
    """Marks the commit as looked at, and returns its state."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "UPDATE run_service.base_repair SET looked_at = now() WHERE repo = %s AND commit_sha = %s RETURNING state",
            (repo.lower(), sha),
        ).fetchone()
    return str(row[0]) if row else FAILED


async def rerun(repo: str) -> list[str]:
    """Runs the base's failed jobs again because an operator asked, however often they ran. Returns their names.

    Raises:
        RepairError: There is nothing to rerun, or the code host refused.
        CodeHostError: The code host could not be asked.
    """
    row = await asyncio.to_thread(current, repo)
    if row is None or row["state"] != FAILED:
        raise RepairError("the default branch has no failed check waiting to be rerun. Reload the page")
    sha, base = row["commit_sha"], row["base"]
    newer = RepairError(
        "the default branch has a newer commit, and its checks are the ones that count now. Muxxy reads them "
        "within a few minutes"
    )
    if await code_hosts.of().branch_head(repo, base) != sha:
        raise newer
    runs = await code_hosts.of().check_runs(repo, sha)
    failed = [r for r in runs if r.status == "completed" and not healthy(r)]
    if not any(r.actions_run for r in failed):
        raise RepairError(
            "the failed checks are not GitHub Actions jobs, so Muxxy cannot rerun them. Start a fix task, or rerun "
            "them where they run"
        )

    def take(state: str, held: str) -> bool:
        with db.session(autocommit=True) as conn:
            done = conn.execute(
                "UPDATE run_service.base_repair SET state = %s, rerun_at = now() "
                "WHERE repo = %s AND commit_sha = %s AND state = %s RETURNING 1",
                (state, repo.lower(), sha, held),
            ).fetchone()
        return done is not None

    if not await asyncio.to_thread(take, RERUNNING, FAILED):
        raise RepairError("the checks are being rerun already. Reload the page")
    try:
        again, why = await _rerun(repo, base, sha, failed, None)
    except _Moved:
        await asyncio.to_thread(take, FAILED, RERUNNING)
        raise newer from None
    if not again:
        await asyncio.to_thread(take, FAILED, RERUNNING)
        raise RepairError(f"GitHub would not rerun the checks: {why}. Start a fix task instead")
    return sorted(set(again))
