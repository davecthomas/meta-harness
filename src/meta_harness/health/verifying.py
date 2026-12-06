"""A fix's way from its merge to verified or regressed (docs/technical-design.md, State).

A sysadmin goal met with a merged pull request moves its problem from fixing to fix merged, with the newest merge
in the repo the goal fixes on the row (`merge_of`, which fixing.close_out calls). A met goal opened again sends it
back to fixing (`reopened`), so its next merge replaces the one kept.

The problem then waits for the deploy that holds the merge: the repo's deploy check (its settings' `deploy_check`,
else the one check on the merge whose name says it deploys) ending in success on the merge commit, or on the default
branch's newest commit once that commit holds the merge. A skipped or neutral deploy deployed nothing. The deploy
time is when that check run completed, as the code host says; where it does not say, the merge time. Both err early,
toward regressed: a sighting between the true deploy and a late time would be missed, and one before it is a
regression the sysadmin can dismiss. A repo that truly has no deploy check (the merge's checks ended and none
deploys), one Muxxy cannot read (a local repo, one the default branch never holds), or merge checks that never said
within CHECKS_WAIT: the merge time stands for the deploy (`deploy_assumed`), and the row says why. A fix whose deploy
never passed within STALE of its merge is filed again, its issue reopened, and Needs you asks the sysadmin.

QUIET_FOR after the deploy with no sighting, and once the sightings are read that far (store.read_through), the
problem is verified: its issue moves to done, then hears why, once (`verified_commented`). A person's close as
won't do is left as it is. A sighting after the deploy, verified or not, is a regression: the sighting's own time
counts, so records a reporter held from before the deploy never regress. The issue opens again with a comment saying
when and how often, unless a person closed it as won't do (the problem is then dismissed for good, as filing does
for such a close) or another goal holds it (it is left alone and the row says so). The problem is filed again on it,
with its count of regressions, which keeps it from ever starting a goal on its own; a return after an assumed
deploy is reported the same way but not counted, since the fix may not have been live. Needs you then asks the
sysadmin to fix it (actions.for_health).

A step the tracker or the code host refused is tried at the next pass. An outage is logged for the outage rules
(outside.py) and tried until it ends. A refusal for good is kept on the row (`fix_error`), logged once, and after
MAX_TRIES the step goes on without it: the problem moves on and the row says what the tracker did not do. Each move
is recorded as `health_problem_changed`.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, LiteralString, Protocol

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from meta_harness import db, outbound, outside
from meta_harness.health import filing, rules
from meta_harness.health import store as health_store
from meta_harness.run_service import code_host
from meta_harness.trackers.base import CLOSED_WONT_DO, DONE, TODO, TrackerError

log = logging.getLogger("meta_harness.health")

# How long a deployed fix must go without the problem before it is verified.
QUIET_FOR = timedelta(hours=24)
# How long a merge's checks are waited for to say which check deploys, or a deploy Muxxy cannot see is waited for:
# longer than the run service's own wait for them (wait_merge_checks, 120 minutes).
CHECKS_WAIT = timedelta(hours=3)
# How long a merged fix waits for its deploy before it is filed again for the sysadmin.
STALE = timedelta(days=7)
# How many passes in a row a refusal for good holds a step up before the step goes on without it.
MAX_TRIES = 5
# How many of a goal's or a task's events of one type one read takes: a goal has a few merges.
READ_LIMIT = 500
# The event that records each move.
CHANGED = "health_problem_changed"
# The only conclusion of a deploy check that deployed: skipped and neutral deployed nothing.
DEPLOYED = "success"
# What a new goal on the problem forgets of the last fix. regressed_count stays, so it never starts on its own.
FORGET_FIX: Final[LiteralString] = (
    "fix_sha = NULL, fix_pr_url = NULL, fix_task_id = NULL, fix_repo = NULL, fix_merged_at = NULL, "
    "deploy_check = NULL, deployed_at = NULL, deploy_note = NULL, deploy_assumed = false, verified_at = NULL, "
    "verified_commented = false, regressed_at = NULL, regressed_seen = NULL, fix_stale_at = NULL, fix_tries = 0, "
    "fix_error = NULL"
)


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


def _time(text: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text or "").replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def merge_of(events: Any, goal_id: str, repo: str = "") -> Merge | None:
    """The newest merge of the goal's tasks' pull requests in repo (any repo when none of them is in it, or no repo
    is given), from their `pull_request_merged` events; None when no pull request of the goal merged. Raises what the
    event service's read raises."""
    found = events.read(0, READ_LIMIT, goal_id=goal_id, event_type="pull_request_merged").get("events") or []
    merges: list[Merge] = []
    for event in sorted(found, key=lambda e: int(e["position"]), reverse=True):
        payload = event.get("payload") or {}
        sha, at = str(payload.get("merge_sha") or ""), _time(event.get("time_utc"))
        if not sha or at is None:
            continue
        pr_url = str(payload.get("pr_url") or "")
        try:
            of = code_host.pr_number(pr_url)[0]
        except code_host.CodeHostError:
            of = ""
        merges.append(Merge(sha, at, pr_url, str(event.get("task_id") or ""), of))
    mine = [m for m in merges if repo and m.repo.lower() == repo.lower()]
    return (mine or merges or [None])[0]


def merged(conn: psycopg.Connection, signature: str, goal_id: str, merge: Merge, now: datetime) -> bool:
    """Moves a fixing problem whose goal merged its fix to fix merged, with the merge on the row and the goal kept
    as the one that fixed it. Returns whether it moved: False when it was no longer fixing that goal."""
    row = conn.execute(
        "UPDATE planner.health_problem SET state = %s, fix_sha = %s, fix_pr_url = %s, "
        "fix_task_id = %s, fix_repo = %s, fix_merged_at = %s, deploy_check = NULL, deployed_at = NULL, "
        "deploy_note = NULL, deploy_assumed = false, verified_at = NULL, verified_commented = false, "
        "fix_stale_at = NULL, fix_tries = 0, fix_error = NULL, goal_ended_id = goal_id, goal_ended_status = 'met', "
        "goal_ended_at = %s, updated_at = now() WHERE signature = %s AND state = %s AND goal_id = %s "
        "RETURNING signature",
        (rules.FIX_MERGED, merge.sha, merge.pr_url, merge.task_id, merge.repo, merge.at, now, signature,
         rules.FIXING, goal_id),
    ).fetchone()  # fmt: skip
    return row is not None


def reopened(events: Any) -> list[str]:
    """Sends each fix merged problem whose met goal was opened again back to fixing on that goal, forgetting the
    merge kept, so the goal's next merge replaces it. Returns the problems moved."""
    from meta_harness.planner import store as planner_store

    with db.connect(autocommit=True) as conn:
        rows = conn.execute(
            f"UPDATE planner.health_problem p SET {FORGET_FIX}, state = %s, goal_ended_id = NULL, "
            "goal_ended_status = NULL, goal_ended_at = NULL, updated_at = now() FROM planner.goal g "
            "WHERE g.id = p.goal_id AND p.state = %s AND g.status = ANY(%s) RETURNING p.signature, p.goal_id",
            (rules.FIXING, rules.FIX_MERGED, list(planner_store.OPEN_GOAL_STATUSES)),
        ).fetchall()
    for signature, goal_id in rows:
        record(events, str(signature), rules.FIXING, rules.FIX_MERGED, "its goal was opened again", str(goal_id))
    return [str(row[0]) for row in rows]


def record(events: Any, signature: str, state: str, was: str, reason: str, goal_id: str | None) -> None:
    """Records one move of a problem's state. The goal it names keeps the record a sysadmin's (owners.py); with
    none, it is about no goal, which only an admin (the sysadmin) reads. A record that fails is logged: the move
    stands."""
    if events is None:
        return
    # With no goal it names none, not an empty one: an empty goal_id is no admin's either (owners.event_clause).
    payload = {"signature": signature, "state": state, "from": was, "reason": reason}
    if goal_id:
        payload["goal_id"] = goal_id
    try:
        events.emit(CHANGED, payload, actor="planner", tags={"goal_id": goal_id} if goal_id else {})
    except Exception as err:  # noqa: BLE001 - the move stands without its record
        log.error(
            "system health moved problem %s to %s but could not record it: %s: %s", signature, state,
            type(err).__name__, err, extra={"problem": "defect"},
        )  # fmt: skip


@dataclass(frozen=True)
class Deploy:
    """What the deploy check says of a merge: when it was deployed (None while it waits), the check, a note for the
    row (what it waits for, or what the deploy time rests on), and whether the merge time stands for a deploy no
    check showed."""

    at: datetime | None
    check: str
    note: str
    assumed: bool = False


def _checks_said(events: Any, task_id: str, sha: str) -> dict[str, Any] | None:
    """The newest `merge_checks` event of the task for this merge commit, with its time; None when there is none."""
    if not task_id:
        return None
    found = events.read(0, READ_LIMIT, task_id=task_id, event_type="merge_checks").get("events") or []
    for event in sorted(found, key=lambda e: int(e["position"]), reverse=True):
        payload = event.get("payload") or {}
        if payload.get("merge_sha") == sha:
            return {**payload, "at": _time(event.get("time_utc"))}
    return None


def _named_check(repo: str) -> str:
    """The deploy check the repo's settings name, "" for none. Raises what the registry's read raises."""
    from meta_harness.planner import repos

    return repos.settings(repo).deploy_check


def _found_check(names: list[str]) -> str:
    from meta_harness.planner import repos

    return repos.found_deploy_check(names)


def _passed(runs: list[code_host.CheckRun], check: str) -> code_host.CheckRun | None:
    """The run of the check that completed in success, if one did."""
    return next((r for r in runs if r.name == check and r.status == "completed" and r.conclusion == DEPLOYED), None)


def _assumed(merged_at: datetime, why: str) -> Deploy:
    return Deploy(merged_at, "", f"{why}, so the 24 hours count from the merge", assumed=True)


async def deploy(problem: dict[str, Any], events: Any, host: Host, now: datetime) -> Deploy:
    """Whether the problem's merged fix is deployed, and when. Raises what the event service's read, the registry's
    read or the code host raises: the next pass asks again."""
    sha, repo, merged_at = str(problem["fix_sha"]), str(problem.get("fix_repo") or ""), problem["fix_merged_at"]
    late = now - merged_at >= CHECKS_WAIT
    if not repo or code_host.is_local(repo):
        if late:
            return _assumed(merged_at, f"Muxxy cannot read the deploys of {repo or 'the repo the fix merged in'}")
        return Deploy(None, "", "waits for the merge's checks")
    said = await asyncio.to_thread(_checks_said, events, str(problem.get("fix_task_id") or ""), sha)
    check = await asyncio.to_thread(_named_check, repo) or str((said or {}).get("deploy_check") or "")
    runs: list[code_host.CheckRun] | None = None
    if not check:
        runs = await host.check_runs(repo, sha)
        check = _found_check([r.name for r in runs])
        if not check:
            # The merge's checks ended: as the run service read them, or every one of them on the code host.
            ended = (said or {}).get("state") in ("passed", "failed") or (
                bool(runs) and all(r.status == "completed" for r in runs)
            )
            if ended:
                return _assumed(merged_at, f"{repo} has no deploy check. Name one under Configuration, Repos")
            if late:
                return _assumed(merged_at, "the merge's checks did not say which one deploys within 3 hours")
            return Deploy(None, "", "waits for the merge's checks to say which one deploys")
    waits = Deploy(None, check, f"waits for {check} to pass on a commit that holds the merge")
    try:
        run = _passed(runs if runs is not None else await host.check_runs(repo, sha), check)
        if run is None:
            newest = await host.newest_containing(repo, "HEAD", sha)
            if newest is None:
                if late:
                    return _assumed(merged_at, f"the default branch of {repo} does not hold the merge")
                return waits
            if newest != sha:
                run = _passed(await host.check_runs(repo, newest), check)
    except code_host.CodeHostError:
        if said and said.get("deploy_check") == check and said.get("live") is True and said.get("at"):
            # The run service saw the deploy pass; its record's time stands while the code host cannot say when.
            return Deploy(min(said["at"], now), check, "")
        raise
    if run is None:
        return waits
    # When the deploy finished, never when this pass saw it: a later time could hide a return.
    return Deploy(_time(run.completed_at) or merged_at, check, "" if run.completed_at else "the code host did not say "
                  "when the deploy finished, so the 24 hours count from the merge")  # fmt: skip


def _sightings_after(conn: psycopg.Connection, signature: str, after: datetime) -> tuple[int, Any, Any]:
    """How many times the problem was logged after a time, and when first and last. Each sighting is at the time its
    records were logged: a reporter's held records count at the time it began holding them (store._sighted)."""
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


def stale_text(problem: dict[str, Any]) -> str:
    """The comment on the issue reopened because its fix's deploy never passed."""
    return "\n".join(
        [
            "This fix merged, but its deploy did not pass in the 7 days since, so System health opened this issue "
            "again. A sysadmin decides whether to start another fix.",
            "",
            f"- Fix: {_fix_named(problem)}, merged {_when(problem.get('fix_merged_at'))}",
            f"- Deploy: {problem.get('deploy_note') or 'not seen'}",
        ]
    )


def _due() -> tuple[list[dict[str, Any]], datetime | None]:
    """The problems a fix is waiting on (merged, verified, or come back and not yet filed again), and how far the
    sightings are read."""
    with db.connect(autocommit=True) as conn:
        through = health_store.read_through(conn)
        with conn.cursor(row_factory=dict_row) as cur:
            due = cur.execute(
                "SELECT * FROM planner.health_problem WHERE state = ANY(%s) AND fix_sha IS NOT NULL ORDER BY signature",
                ([rules.FIX_MERGED, rules.VERIFIED, rules.REGRESSED],),
            ).fetchall()
    return due, through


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


def _holder(ref: str, signature: str) -> str:
    """The goal that holds the issue when it is neither this problem's sysadmin goal nor none; "" otherwise."""
    from meta_harness.health import goals

    with db.connect(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            "SELECT g.id, g.source, g.audience FROM planner.issue_link l JOIN planner.goal g ON g.id = l.goal_id "
            "WHERE l.ref = %s AND NOT l.dropped",
            (ref,),
        ).fetchone()
    if row is None or goals.signature_of(row) == signature:
        return ""
    return str(row["id"])


def _gone(err: TrackerError) -> bool:
    return err.status == 404


async def _issue(writer: Any, ref: str) -> Any:
    """The issue as the tracker has it now; None when it is gone from the tracker."""
    try:
        return await writer.read(ref)
    except TrackerError as err:
        if _gone(err):
            return None
        raise


def _gave_up(problem: dict[str, Any]) -> str:
    """What the tracker refused a fix's step with, once it refused MAX_TRIES passes in a row; "" before that."""
    if int(problem.get("fix_tries") or 0) < MAX_TRIES:
        return ""
    return str(problem.get("fix_error") or "the tracker refused it")


async def _close(writer: Any, problem: dict[str, Any]) -> str:
    """Moves the issue to done, then tells it the fix is verified, once. Returns what the row says of the close: ""
    when it went as it should.

    Raises:
        TrackerError, ValueError, outbound.Blocked: The tracker refused, or the text could not be checked.
    """
    signature, ref = str(problem["signature"]), str(problem["issue_ref"])
    if given_up := _gave_up(problem):
        return f"the tracker would not close {ref} ({given_up}). Close it there"
    issue = await _issue(writer, ref)
    if issue is None:
        return f"{ref} is gone from the tracker, so there was nothing to close"
    if issue.state != "open" and issue.closed_as == CLOSED_WONT_DO:
        return f"a person closed {ref} as won't do, so it was left as it is"
    if issue.state == "open":
        await writer.set_status(ref, DONE)
    if not problem.get("verified_commented"):
        await filing._comment(writer, ref, verified_text(problem))
        await asyncio.to_thread(_update, signature, rules.FIX_MERGED, "verified_commented = true", ())
    return ""


@dataclass(frozen=True)
class Refiled:
    """How a problem filed again left its issue: open again (or never touched, with why), or gone."""

    note: str = ""
    missing: bool = False
    dismissed: bool = False


async def _reopen(writer: Any, problem: dict[str, Any], text: str) -> Refiled:
    """Opens the issue again with the comment, unless a person closed it as won't do, another goal holds it, or the
    tracker refused it MAX_TRIES passes in a row.

    Raises:
        TrackerError, ValueError, outbound.Blocked: The tracker refused, or the text could not be checked.
    """
    signature, ref = str(problem["signature"]), str(problem["issue_ref"])
    if given_up := _gave_up(problem):
        return Refiled(f"the tracker would not open {ref} again ({given_up}). Open it there")
    if holder := await asyncio.to_thread(_holder, ref, signature):
        return Refiled(f"{ref} is held by goal {holder}, so it was left as it is")
    issue = await _issue(writer, ref)
    if issue is None:
        return Refiled(missing=True)
    if issue.state != "open" and issue.closed_as == CLOSED_WONT_DO:
        return Refiled(dismissed=True)
    if issue.state != "open":
        await writer.set_status(ref, TODO)
    await filing._comment(writer, ref, text)
    return Refiled()


async def _refile(
    problem: dict[str, Any], tracker: Any, events: Any, now: datetime, state: str, text: str, goal: str | None
) -> None:
    """Files the problem again on its issue, opened again, with no goal on it: the sysadmin decides on another fix.
    One whose issue a person closed as won't do is dismissed for good instead, as filing does for that close."""
    signature = str(problem["signature"])
    done = await _reopen(filing._by_ref(tracker, str(problem["issue_ref"])), problem, text)
    if done.dismissed:

        def dismiss() -> bool:
            with db.connect(autocommit=True) as conn:
                try:
                    health_store.dismiss(conn, signature, "good", filing.CLOSED_REASON, "the tracker", now)
                except (health_store.NotFound, health_store.Refused):
                    return False
            return True

        if await asyncio.to_thread(dismiss):
            record(events, signature, rules.DISMISSED, state, "a person closed its issue as won't do", goal)
        return
    stale = state == rules.FIX_MERGED
    if await asyncio.to_thread(
        _update, signature, state, "state = %s, issue_closed_at = NULL, issue_closed_as = NULL, "
        "issue_missing_at = %s, goal_ended_id = COALESCE(goal_id, goal_ended_id), goal_id = NULL, noted_at = %s, "
        "fix_tries = 0, fix_error = %s, fix_stale_at = CASE WHEN %s THEN %s ELSE fix_stale_at END",
        (rules.FILED, now if done.missing else None, now, done.note or None, stale, now),
    ):  # fmt: skip
        why = "its deploy did not pass in 7 days" if stale else "filed again on its reopened issue"
        record(events, signature, rules.FILED, state, why, goal)


async def _one(problem: dict[str, Any], tracker: Any, events: Any, host: Host, now: datetime, through: Any) -> None:
    signature, state = str(problem["signature"]), str(problem["state"])
    goal = str(problem.get("goal_id") or problem.get("goal_ended_id") or "") or None
    if state == rules.FIX_MERGED and problem.get("deployed_at") is None:
        if now - problem["fix_merged_at"] >= STALE:
            await _refile(problem, tracker, events, now, state, stale_text(problem), goal)
            return
        try:
            found = await deploy(problem, events, host, now)
        except (code_host.CodeHostError, TrackerError, ValueError):
            if not _gave_up(problem):
                raise
            found = _assumed(problem["fix_merged_at"], f"the code host would not say ({problem.get('fix_error')})")
        if found.at is None:
            if (found.check, found.note) != (problem.get("deploy_check") or "", problem.get("deploy_note") or ""):
                await asyncio.to_thread(
                    _update, signature, state, "deploy_check = %s, deploy_note = %s", (found.check or None, found.note)
                )
            return
        await asyncio.to_thread(
            _update, signature, state, "deploy_check = %s, deployed_at = %s, deploy_note = %s, deploy_assumed = %s, "
            "fix_tries = 0, fix_error = NULL", (found.check or None, found.at, found.note or None, found.assumed),
        )  # fmt: skip
        problem.update(
            deploy_check=found.check or None, deployed_at=found.at, deploy_note=found.note or None,
            deploy_assumed=found.assumed, fix_tries=0, fix_error=None,
        )  # fmt: skip
    deployed = problem.get("deployed_at")
    if deployed is None:
        return
    seen, first, last = await asyncio.to_thread(_after, signature, deployed)
    if state in (rules.FIX_MERGED, rules.VERIFIED) and seen:
        # It came back after the deploy: a regression, which reopens the issue below. After an assumed deploy the fix
        # may not have been live, so the return is reported and not counted against it.
        counted = 0 if problem.get("deploy_assumed") else 1
        if not await asyncio.to_thread(
            _update, signature, state, "state = %s, regressed_count = regressed_count + %s, regressed_at = %s, "
            "regressed_seen = %s, fix_tries = 0, fix_error = NULL", (rules.REGRESSED, counted, first, seen),
        ):  # fmt: skip
            return
        record(events, signature, rules.REGRESSED, state, f"logged {seen} times after its fix was deployed", goal)
        state = rules.REGRESSED
        problem.update(fix_tries=0, fix_error=None)
    if state == rules.REGRESSED:
        await _refile(problem, tracker, events, now, state, regressed_text(problem, seen, first, last), goal)
        return
    # Verified only once the sightings are read through its quiet day, so one not yet read is never missed.
    if (
        state == rules.FIX_MERGED
        and now - deployed >= QUIET_FOR
        and through is not None
        and through >= deployed + QUIET_FOR
    ):
        said = await _close(filing._by_ref(tracker, str(problem["issue_ref"])), problem)
        if await asyncio.to_thread(
            _update, signature, state, "state = %s, verified_at = %s, fix_tries = 0, fix_error = %s",
            (rules.VERIFIED, now, said or None),
        ):  # fmt: skip
            record(events, signature, rules.VERIFIED, state, "24 quiet hours after its fix was deployed", goal)


def _refused(signature: str, problem: dict[str, Any], err: Exception) -> None:
    """Keeps a refusal for good on the row and counts it; logs it only when it is new, so a refusal that holds is
    said once, not at every pass."""
    said = str(err) or "the tracker or the code host refused it"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.health_problem SET fix_tries = fix_tries + 1, fix_error = %s WHERE signature = %s",
            (said, signature),
        )
    if said != (problem.get("fix_error") or ""):
        # A setting, a permission or a transition the tracker or the code host lacks: the sysadmin's to fix.
        log.warning(
            "system health's fix of problem %s is refused: %s. It goes on without that step after %s passes",
            signature, said, MAX_TRIES, extra={"problem": "setup"},
        )  # fmt: skip


async def advance(tracker: Any, events: Any, host: Host | None = None, now: datetime | None = None) -> int:
    """Moves each merged fix on: to deployed when its deploy check passed, to verified after a quiet day, or to
    regressed and filed again when the problem came back. Returns how many problems it read. One that fails is
    tried at the next pass."""
    now = now or datetime.now(UTC)
    found_host: Host = host or code_host
    due, through = await asyncio.to_thread(_due)
    for problem in due:
        signature = str(problem["signature"])
        try:
            await _one(problem, tracker, events, found_host, now, through)
        except (TrackerError, ValueError, outbound.Blocked, code_host.CodeHostError) as err:
            system = outside.classify(err)
            if system is None:
                await asyncio.to_thread(_refused, signature, problem, err)
                continue
            # An outside system's outage, named for the outage rules (outside.py), never an issue to file.
            log.warning(
                "system health could not move the fix of problem %s on: %s. It tries at the next pass",
                signature, outside.mark(str(err), system), extra={"problem": "outside"},
            )  # fmt: skip
        except Exception as err:  # noqa: BLE001 - one problem's failure never ends the pass
            log.error(
                "system health failed moving the fix of problem %s on: %s: %s. It tries at the next pass",
                signature, type(err).__name__, err, extra={"problem": "defect"},
            )  # fmt: skip
    return len(due)
