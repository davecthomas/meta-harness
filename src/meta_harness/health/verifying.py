"""A fix's way from its merge to verified or regressed (docs/specs/system-health.md, State).

A sysadmin goal met with a merged pull request moves its problem from fixing to fix merged, with the merge commit
on the row (`merge_of`, which fixing.close_out calls). The problem then waits for the deploy that holds the merge:
the repo's deploy check (its settings' `deploy_check`, else the one check on the merge whose name says it deploys)
passing on the merge commit, as the merge's own `merge_checks` event says, or on the default branch's newest commit
once that commit holds the merge. A repo with no deploy check at all has no deploy to wait for, so once the merge's
checks ended, or after CHECKS_WAIT with no word of them, the merge time stands for the deploy and the row says so.
That errs toward regressed, never toward verified: a sighting before the change was live counts as coming back,
which asks the sysadmin, while 24 quiet hours counted from too late a time could only delay a close.

QUIET_FOR after the deploy with no sighting, the problem is verified and its issue closed, with a comment that says
so. A sighting after the deploy, verified or not, is a regression: the issue opens again with a comment saying when
and how often, and the problem is filed again on it, with its count of regressions, which keeps it from ever
starting a goal on its own. Needs you then asks the sysadmin to fix it (actions.for_health).

Each move is recorded as `health_problem_changed`. A step the tracker or the code host refused is logged and tried
at the next pass; the problem stays where it was.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, LiteralString, Protocol

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from meta_harness import db, outbound
from meta_harness.health import filing, rules
from meta_harness.run_service import code_host
from meta_harness.trackers.base import DONE, TODO, TrackerError

log = logging.getLogger("meta_harness.health")

# How long a deployed fix must go without the problem before it is verified.
QUIET_FOR = timedelta(hours=24)
# How long a merge's checks are waited for to say which check deploys, for a repo whose settings name none: longer
# than the run service's own wait for them (wait_merge_checks, 120 minutes).
CHECKS_WAIT = timedelta(hours=3)
# How many of a goal's or a task's events of one type one read takes: a goal has a few merges.
READ_LIMIT = 500
# The event that records each move.
CHANGED = "health_problem_changed"


class Host(Protocol):
    """What verification reads of the code host: the newest commit on a branch that holds a commit, and a
    commit's checks."""

    async def newest_containing(self, repo: str, base: str, sha: str) -> str | None: ...

    async def check_runs(self, repo: str, sha: str) -> list[code_host.CheckRun]: ...


@dataclass(frozen=True)
class Merge:
    """A goal's task's merged pull request: its merge commit, when, the pull request, the task and the repo."""

    sha: str
    at: datetime
    pr_url: str
    task_id: str
    repo: str


def _time(event: dict[str, Any]) -> datetime | None:
    text = str(event.get("time_utc") or "")
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def merge_of(events: Any, goal_id: str) -> Merge | None:
    """The newest merge of the goal's tasks' pull requests, from their `pull_request_merged` events; None when no
    pull request of the goal merged. Raises what the event service's read raises."""
    found = events.read(0, READ_LIMIT, goal_id=goal_id, event_type="pull_request_merged").get("events") or []
    for event in sorted(found, key=lambda e: int(e["position"]), reverse=True):
        payload = event.get("payload") or {}
        sha, at = str(payload.get("merge_sha") or ""), _time(event)
        if not sha or at is None:
            continue
        pr_url = str(payload.get("pr_url") or "")
        try:
            repo = code_host.pr_number(pr_url)[0]
        except code_host.CodeHostError:
            repo = ""
        return Merge(sha, at, pr_url, str(event.get("task_id") or ""), repo)
    return None


def merged(conn: psycopg.Connection, signature: str, goal_id: str, merge: Merge, now: datetime) -> bool:
    """Moves a fixing problem whose goal merged its fix to fix merged, with the merge on the row and the goal kept
    as the one that fixed it. Returns whether it moved: False when it was no longer fixing that goal."""
    row = conn.execute(
        "UPDATE planner.health_problem SET state = %s, fix_sha = %s, fix_pr_url = %s, fix_task_id = %s, "
        "fix_repo = %s, fix_merged_at = %s, deploy_check = NULL, deployed_at = NULL, deploy_note = NULL, "
        "verified_at = NULL, goal_ended_id = goal_id, goal_ended_status = 'met', goal_ended_at = %s, "
        "updated_at = now() WHERE signature = %s AND state = %s AND goal_id = %s RETURNING signature",
        (rules.FIX_MERGED, merge.sha, merge.pr_url, merge.task_id, merge.repo, merge.at, now, signature,
         rules.FIXING, goal_id),
    ).fetchone()  # fmt: skip
    return row is not None


def record(events: Any, signature: str, state: str, was: str, reason: str, goal_id: str | None) -> None:
    """Records one move of a problem's state. The goal it names keeps the record a sysadmin's (owners.py). A record
    that fails is logged: the move stands."""
    if events is None:
        return
    payload = {"signature": signature, "state": state, "from": was, "reason": reason, "goal_id": goal_id or ""}
    try:
        events.emit(CHANGED, payload, actor="planner", tags={"goal_id": goal_id} if goal_id else {})
    except Exception as err:  # noqa: BLE001 - the move stands without its record
        log.error(
            "system health moved problem %s to %s but could not record it: %s: %s", signature, state,
            type(err).__name__, err, extra={"problem": "defect"},
        )  # fmt: skip


@dataclass(frozen=True)
class Deploy:
    """What the deploy check says of a merge: when it was deployed (None while it waits), the check, and a note
    for the row: what it waits for, or what the deploy time rests on."""

    at: datetime | None
    check: str
    note: str


def _checks_said(events: Any, task_id: str, sha: str) -> dict[str, Any] | None:
    """The newest `merge_checks` event of the task for this merge commit, with its time; None when there is none."""
    if not task_id:
        return None
    found = events.read(0, READ_LIMIT, task_id=task_id, event_type="merge_checks").get("events") or []
    for event in sorted(found, key=lambda e: int(e["position"]), reverse=True):
        payload = event.get("payload") or {}
        if payload.get("merge_sha") == sha:
            return {**payload, "at": _time(event)}
    return None


def _named_check(repo: str) -> str:
    """The deploy check the repo's settings name, "" for none. Raises what the registry's read raises."""
    from meta_harness.planner import repos

    return repos.settings(repo).deploy_check


async def deploy(problem: dict[str, Any], events: Any, host: Host, now: datetime) -> Deploy:
    """Whether the problem's merged fix is deployed, and when. Raises what the event service's read, the registry's
    read or the code host raises: the next pass asks again."""
    sha, repo, merged_at = str(problem["fix_sha"]), str(problem.get("fix_repo") or ""), problem["fix_merged_at"]
    said = await asyncio.to_thread(_checks_said, events, str(problem.get("fix_task_id") or ""), sha)
    named = await asyncio.to_thread(_named_check, repo) if repo else ""
    check = named or str((said or {}).get("deploy_check") or "")
    if check:
        if said and said.get("deploy_check") == check and said.get("live") is True:
            return Deploy(said.get("at") or now, check, "")
        waits = f"waits for {check} to pass on a commit that holds the merge"
        if not repo or code_host.is_local(repo):
            return Deploy(None, check, waits)
        newest = await host.newest_containing(repo, "HEAD", sha)
        if newest:
            runs = [run for run in await host.check_runs(repo, newest) if run.name == check]
            if any(run.status == "completed" and run.conclusion in code_host.PASSING_CONCLUSIONS for run in runs):
                return Deploy(now, check, "")
        return Deploy(None, check, waits)
    if said is None and now - merged_at < CHECKS_WAIT:
        return Deploy(None, "", "waits for the merge's checks to say which one deploys")
    where = repo or "the repo"
    return Deploy(
        merged_at,
        "",
        f"{where} names no deploy check, so the 24 hours count from the merge. Name one under Configuration, Repos",
    )


def _sightings_after(conn: psycopg.Connection, signature: str, after: datetime) -> tuple[int, Any, Any]:
    """How many times the problem was logged after a time, and when first and last."""
    row = conn.execute(
        "SELECT COALESCE(sum(count), 0), min(at), max(at) FROM planner.health_sighting WHERE signature = %s AND at > %s",
        (signature, after),
    ).fetchone()
    return (int(row[0]), row[1], row[2]) if row else (0, None, None)


def _when(at: datetime | None) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC") if at else "unknown"


def _fix_named(problem: dict[str, Any]) -> str:
    return str(problem.get("fix_pr_url") or "") or f"commit {str(problem['fix_sha'])[:12]}"


def verified_text(problem: dict[str, Any]) -> str:
    """The issue's closing comment: the fix and its deploy, and the quiet day after it."""
    lines = [
        "System health verified this fix: nothing logged this problem in the 24 hours after its deploy, so it "
        "closes this issue.",
        "",
        f"- Fix: {_fix_named(problem)}, merged {_when(problem.get('fix_merged_at'))}",
        f"- Deployed: {_when(problem.get('deployed_at'))}"
        + (f", when {problem['deploy_check']} passed" if problem.get("deploy_check") else ""),
    ]
    if problem.get("deploy_note"):
        lines.append(f"- {str(problem['deploy_note']).split('. ')[0]}")
    return "\n".join(lines)


def regressed_text(problem: dict[str, Any], seen: int, first: datetime | None, last: datetime | None) -> str:
    """The comment on the reopened issue: when the problem came back after the fix's deploy, and how often."""
    times = "once" if seen == 1 else f"{seen} times"
    return "\n".join(
        [
            "This problem came back after its fix was deployed, so System health opened this issue again. A sysadmin "
            "decides whether to start another fix.",
            "",
            f"- Fix: {_fix_named(problem)}, deployed {_when(problem.get('deployed_at'))}",
            f"- Logged {times} since, first {_when(first)}, last {_when(last)}",
        ]
    )


def _due() -> list[dict[str, Any]]:
    """The problems a fix is waiting on: merged, verified, or come back and not yet filed again."""
    with db.connect(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT * FROM planner.health_problem WHERE state = ANY(%s) AND fix_sha IS NOT NULL ORDER BY signature",
            ([rules.FIX_MERGED, rules.VERIFIED, rules.REGRESSED],),
        ).fetchall()


def _update(signature: str, was: str, sets: LiteralString, values: tuple[Any, ...]) -> bool:
    """Updates a problem still in the state it was read in; returns whether it was. sets: this module's own
    assignments, never text from elsewhere."""
    query = sql.SQL("UPDATE planner.health_problem SET {}, updated_at = now() WHERE signature = %s AND state = %s "
                    "RETURNING signature").format(sql.SQL(sets))  # fmt: skip
    with db.connect(autocommit=True) as conn:
        row = conn.execute(query, (*values, signature, was)).fetchone()
    return row is not None


def _after(signature: str, at: datetime) -> tuple[int, Any, Any]:
    with db.connect(autocommit=True) as conn:
        return _sightings_after(conn, signature, at)


async def _close(writer: Any, problem: dict[str, Any]) -> None:
    """Tells the issue the fix is verified and closes it. An issue gone from the tracker has nothing to close.

    Raises:
        TrackerError, ValueError, outbound.Blocked: The tracker refused, or the text could not be checked.
    """
    ref = str(problem["issue_ref"])
    try:
        await filing._comment(writer, ref, verified_text(problem))
        await writer.set_status(ref, DONE)
    except TrackerError as err:
        if err.status != 404:
            raise


async def _reopen(writer: Any, problem: dict[str, Any], seen: int, first: Any, last: Any) -> bool:
    """Opens the issue again and says when and how often the problem came back. Returns False when the issue is
    gone from the tracker, which the row then offers to file again.

    Raises:
        TrackerError, ValueError, outbound.Blocked: The tracker refused, or the text could not be checked.
    """
    ref = str(problem["issue_ref"])
    try:
        await writer.set_status(ref, TODO)
        await filing._comment(writer, ref, regressed_text(problem, seen, first, last))
    except TrackerError as err:
        if err.status == 404:
            return False
        raise
    return True


async def _one(problem: dict[str, Any], tracker: Any, events: Any, host: Host, now: datetime) -> None:
    signature, state = str(problem["signature"]), str(problem["state"])
    goal = str(problem.get("goal_id") or problem.get("goal_ended_id") or "") or None
    if state == rules.FIX_MERGED and problem.get("deployed_at") is None:
        found = await deploy(problem, events, host, now)
        if found.at is None:
            if (found.check, found.note) != (problem.get("deploy_check") or "", problem.get("deploy_note") or ""):
                await asyncio.to_thread(
                    _update, signature, state, "deploy_check = %s, deploy_note = %s", (found.check or None, found.note)
                )
            return
        await asyncio.to_thread(
            _update, signature, state, "deploy_check = %s, deployed_at = %s, deploy_note = %s",
            (found.check or None, found.at, found.note or None),
        )  # fmt: skip
        problem.update(deploy_check=found.check or None, deployed_at=found.at, deploy_note=found.note or None)
    deployed = problem.get("deployed_at")
    if deployed is None:
        return
    seen, first, last = await asyncio.to_thread(_after, signature, deployed)
    if state in (rules.FIX_MERGED, rules.VERIFIED) and seen:
        # It came back after the deploy: a regression, which reopens the issue below.
        if not await asyncio.to_thread(
            _update, signature, state, "state = %s, regressed_count = regressed_count + 1, regressed_at = %s, "
            "regressed_seen = %s", (rules.REGRESSED, first, seen),
        ):  # fmt: skip
            return
        record(events, signature, rules.REGRESSED, state, f"logged {seen} times after its fix was deployed", goal)
        state = rules.REGRESSED
    if state == rules.REGRESSED:
        writer = filing._by_ref(tracker, str(problem["issue_ref"]))
        there = await _reopen(writer, problem, seen, first, last)
        # Filed again on the same issue, open, with no goal on it: the sysadmin decides on another fix.
        if await asyncio.to_thread(
            _update, signature, state, "state = %s, regressed_seen = %s, issue_closed_at = NULL, "
            "issue_closed_as = NULL, issue_missing_at = %s, goal_ended_id = COALESCE(goal_id, goal_ended_id), "
            "goal_id = NULL, noted_at = %s", (rules.FILED, seen or problem.get("regressed_seen"),
                                             None if there else now, now),
        ):  # fmt: skip
            record(events, signature, rules.FILED, state, "filed again on its reopened issue", goal)
        return
    if state == rules.FIX_MERGED and now - deployed >= QUIET_FOR:
        await _close(filing._by_ref(tracker, str(problem["issue_ref"])), problem)
        if await asyncio.to_thread(_update, signature, state, "state = %s, verified_at = %s", (rules.VERIFIED, now)):
            record(events, signature, rules.VERIFIED, state, "24 quiet hours after its fix was deployed", goal)


async def advance(tracker: Any, events: Any, host: Host | None = None, now: datetime | None = None) -> int:
    """Moves each merged fix on: to deployed when its deploy check passed, to verified after a quiet day, or to
    regressed and filed again when the problem came back. Returns how many problems it read. One that fails is
    logged and tried at the next pass."""
    now = now or datetime.now(UTC)
    found_host: Host = host or code_host
    due = await asyncio.to_thread(_due)
    for problem in due:
        try:
            await _one(problem, tracker, events, found_host, now)
        except (TrackerError, ValueError, outbound.Blocked, code_host.CodeHostError) as err:
            # The tracker's and the code host's calls retry; one still refused leaves a fix unmoved, which is Muxxy's.
            log.warning(
                "system health could not move the fix of problem %s on: %s. It tries at the next pass",
                problem["signature"], err, extra={"problem": "defect"},
            )  # fmt: skip
        except Exception as err:  # noqa: BLE001 - one problem's failure never ends the pass
            log.error(
                "system health failed moving the fix of problem %s on: %s: %s. It tries at the next pass",
                problem["signature"], type(err).__name__, err, extra={"problem": "defect"},
            )  # fmt: skip
    return len(due)
