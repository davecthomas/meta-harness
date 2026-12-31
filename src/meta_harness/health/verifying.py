"""A fix's way from its issue's task to verified or regressed (docs/technical-design.md, State).

Muxxy tests each fix by the work on the problem's issue, whatever goal does it: the Self-healing system goal, which
watches System health's label, a person's goal, or one of System health's own still open from before
(`follow_tasks`, at each pass). The issue's link
(planner.issue_link) says which goal holds it and which task works on it: its own, or, for an issue split into
parts, each part's. A filed problem moves to fixing when an open goal takes in its issue and work on it goes on (a
task that has not ended, or none made yet). A fixing problem moves to fix merged once every task of its issue ended
and one merged a pull request since the fix began, with the newest such merge on the row (`merge_of`, from the
tasks' `pull_request_merged` events). Once they ended with nothing merged, the problem is filed again and held
(`auto_failed_at`, store.auto_hold), so its issue loses System health's label at this pass's read of it and a
sysadmin decides on the next fix. A goal that ended, or let the issue go, before any task did sends it back to
filed, unheld. A fix merged problem whose issue has work going on
again (its task opened again, or its link back to open with no task, as a label watch does) goes back to fixing,
so the next merge replaces the one kept.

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
counts, so records a reporter held from before the deploy never regress. After a verification closed the issue, the
return is checked once for that close (health/assess.py): any answer but a bug files the problem again with its
issue left closed, which a sysadmin's File issue opens again. Otherwise the issue opens again with a comment saying
when and how often, unless a person closed it as won't do (the problem is then dismissed for good, as filing does
for such a close) or a goal other than the one whose task fixed it holds it (it is left alone and the row says so).
It loses System health's label before it opens, so a goal that watches the label leaves it to a sysadmin. The
problem is filed again on it, with its count of regressions, which holds it for a sysadmin (store.auto_hold); a
return after an assumed deploy is reported the same way but not counted, since the fix may not have been live.
Needs you then asks the sysadmin to send it to the self-healing goal (actions.for_health).

A step the tracker or the code host refused is tried at the next pass. An outage is logged for the outage rules
(outside.py) and tried until it ends. A refusal for good is kept on the row (`fix_error`), logged once, and after
MAX_TRIES the step goes on without it: the problem moves on and the row says what the tracker did not do. Each move
is recorded as `health_problem_changed`.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, LiteralString

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from meta_harness import db, outbound, outside, owners, shown, work
from meta_harness.health import assess, authorization, decision_store, filing, fix_feed, replay_guard, rules, settings
from meta_harness.health import store as health_store
from meta_harness import code_hosts
from meta_harness.planner import own_edits
from meta_harness.planner import store as planner_store
from meta_harness.tasks import rows as task_rows
from meta_harness.trackers.base import CLOSED_DONE, CLOSED_WONT_DO, DONE, TODO, TrackerError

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
# How many of a task's events of one type one read takes: a task has a few merges.
READ_LIMIT = 500
# The event that records each move.
CHANGED = "health_problem_changed"
# What a fix that begins forgets of the last one. regressed_count stays, so a return holds it for a sysadmin until
# one sends it (store.auto_hold). The task the new fix waits on is the move's own to set (fix_task_id).
FORGET_FIX: Final[LiteralString] = (
    "fix_sha = NULL, fix_pr_url = NULL, fix_repo = NULL, fix_merged_at = NULL, "
    "deploy_check = NULL, deployed_at = NULL, deploy_note = NULL, deploy_assumed = false, verified_at = NULL, "
    "verified_commented = false, regressed_at = NULL, regressed_seen = NULL, fix_stale_at = NULL, fix_tries = 0, "
    "fix_error = NULL"
)
# What filing a fixing problem again keeps: the goal that worked its issue, and how that work ended.
ENDED: Final[LiteralString] = (
    "state = %s, goal_ended_id = goal_id, goal_ended_status = %s, goal_ended_at = %s, goal_id = NULL"
)
# What holds a problem for a sysadmin (store.auto_hold), and has this pass's follow read its issue, which takes
# System health's label off it (filing._relabel).
HOLD: Final[LiteralString] = "auto_failed_at = COALESCE(auto_failed_at, %s), issue_read_at = NULL"


@dataclass(frozen=True)
class Merge:
    """A task's merged pull request: its merge commit, when, the pull request, the task and the repo."""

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


def merge_of(events: Any, task_ids: list[str], since: datetime | None = None) -> Merge | None:
    """The newest merge of these tasks' pull requests since a time (at any time with none), from their
    `pull_request_merged` events; None when none merged since. A merge from before the fix began is an earlier fix's,
    which a task opened again keeps. Raises what the event service's read raises."""
    merges: list[Merge] = []
    for task_id in task_ids:
        found = events.read(0, READ_LIMIT, task_id=task_id, event_type="pull_request_merged").get("events") or []
        for event in found:
            payload = event.get("payload") or {}
            sha, at = str(payload.get("merge_sha") or ""), _time(event.get("time_utc"))
            if not sha or at is None or (since is not None and at < since):
                continue
            pr_url = str(payload.get("pr_url") or "")
            try:
                repo = code_hosts.pr_number(pr_url)[0]
            except code_hosts.CodeHostError:
                repo = ""
            merges.append(Merge(sha, at, pr_url, task_id, repo))
    return max(merges, key=lambda merge: merge.at, default=None)


@dataclass(frozen=True)
class Work:
    """The work on a problem's issue, as its link says it (planner.issue_link). goal: the open goal that holds the
    issue, "" when none does. tasks: the issue's tasks, its own or, for an issue split into parts, each part's, as
    (task id, status). waits: the issue, or a part of it, is open with no task yet, as before a plan makes one.
    ended_as: how the goal's hold on it ended, as goal_ended_status says it: the goal's status, store.LET_GO for an
    open goal that let it go, "gone" when no goal holds it."""

    goal: str = ""
    tasks: tuple[tuple[str, str], ...] = ()
    waits: bool = False
    ended_as: str = "gone"

    @property
    def under_way(self) -> bool:
        """Whether a goal works on the issue now: it holds it, and a task of it has not ended or none is made yet."""
        return bool(self.goal) and (self.waits or any(status not in shown.OVER for _, status in self.tasks))

    @property
    def ended(self) -> bool:
        """Whether the issue had tasks and every one of them ended, merged or not, with no work on it left."""
        return bool(self.tasks) and not self.under_way and all(status in shown.OVER for _, status in self.tasks)

    @property
    def task_id(self) -> str:
        """The task a page names for the work: the issue's own, or its first part's; "" before any."""
        return self.tasks[0][0] if self.tasks else ""


def _work(conn: psycopg.Connection, refs: list[str]) -> dict[str, Work]:
    """The work on each of these issues, by ref; an issue no goal ever held is left out. A task's status is read
    from the task service's row, as the planner's other reads of a goal's tasks do (goal_edits.py)."""
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            "SELECT l.ref, l.goal_id, g.status AS goal_status, l.dropped, l.state, l.task_id, "
            f"t.status AS task_status, l.split_into FROM ({planner_store.LINKS_TO_JOIN}) l "
            f"LEFT JOIN ({planner_store.GOALS_TO_JOIN}) g ON g.id = l.goal_id "
            f"LEFT JOIN ({task_rows.TASKS_TO_JOIN}) t ON t.id = l.task_id WHERE l.ref = ANY(%s) OR l.ref IN "
            f"(SELECT unnest(split_into) FROM ({planner_store.LINKS_TO_JOIN}) whole WHERE ref = ANY(%s))",
            (refs, refs),
        ).fetchall()
    links = {str(row["ref"]): row for row in rows}
    found: dict[str, Work] = {}
    for ref in refs:
        link = links.get(ref)
        if link is None:
            continue
        # The parts the goal split it into, which it still holds: their tasks are the issue's.
        parts = [
            links[part] for part in link["split_into"] or []
            if part in links and links[part]["goal_id"] == link["goal_id"] and not links[part]["dropped"]
        ]  # fmt: skip
        own = parts or [link]
        tasks = tuple((str(one["task_id"]), str(one["task_status"] or "")) for one in own if one["task_id"])
        waits = any(one["state"] == "open" and not one["task_id"] and not one["split_into"] for one in own)
        holds = not link["dropped"] and link["goal_status"] in planner_store.OPEN_GOAL_STATUSES
        ended_as = health_store.LET_GO if link["dropped"] else str(link["goal_status"] or "gone")
        found[ref] = Work(str(link["goal_id"]) if holds else "", tasks, waits, ended_as)
    return found


def work_on(ref: str) -> Work:
    """The work on one issue, as follow_tasks reads it: the open goal that holds it, and its tasks with their status.
    An issue no goal ever held has none. Read as the deployment, past each user's row rules: a person's goal may hold
    the issue."""
    with work.Work.for_deployment("System health's fixes").run(), db.session(autocommit=True) as conn:
        return _work(conn, [ref]).get(ref, Work())


def follow_tasks(events: Any, now: datetime | None = None) -> list[str]:
    """Moves each filed, fixing or fix merged problem on by the work on its issue, as this module's docstring says.
    Without events, or while a task's merges cannot be read, a problem whose tasks ended waits for a pass that reads
    them. Returns the problems moved. The health pass calls it at each pass."""
    now = now or datetime.now(UTC)
    # As the deployment, past each user's row rules: a person's goal may hold the issue.
    with work.Work.for_deployment("System health's fixes").run():
        with db.session(autocommit=True) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                rows = cur.execute(
                    "SELECT signature, state, issue_ref, goal_id, goal_started_at, fix_task_id, xmin::text AS revision "
                    "FROM planner.health_problem WHERE issue_ref IS NOT NULL AND state = ANY(%s) ORDER BY signature",
                    ([rules.FILED, rules.FIXING, rules.FIX_MERGED],),
                ).fetchall()
            on_issue = _work(conn, sorted({str(row["issue_ref"]) for row in rows}))
        return [
            str(row["signature"]) for row in rows
            if _follow(row, on_issue.get(str(row["issue_ref"]), Work()), events, now)
        ]  # fmt: skip


def _observed(row: dict[str, Any], sets: LiteralString, values: tuple[Any, ...]) -> bool:
    """Record work that already happened, even across a switch. A changed issue needs another read."""
    query = sql.SQL(
        "UPDATE planner.health_problem SET {}, updated_at=now() WHERE signature=%s AND issue_ref=%s "
        "AND state=%s AND xmin::text=%s"
    ).format(sql.SQL(sets))
    with db.session() as conn, conn.transaction():
        decision_store.generation(conn, lock=True)
        return bool(
            conn.execute(query, (*values, row["signature"], row["issue_ref"], row["state"], row["revision"])).rowcount
        )


def _follow(row: dict[str, Any], work: Work, events: Any, now: datetime) -> bool:
    """Moves one problem on by the work on its issue; returns whether it moved."""
    signature, state = str(row["signature"]), str(row["state"])
    if state != rules.FIXING:
        return work.under_way and _take(row, work, now, events)
    goal = str(row.get("goal_id") or "") or None
    if work.under_way:
        if work.task_id != (row.get("fix_task_id") or "") or work.goal != (goal or ""):
            # Its task was made, or another goal holds the issue now: the page links what works on it.
            if _observed(row, "goal_id = %s, fix_task_id = %s", (work.goal, work.task_id or None)):
                if work.task_id and work.task_id != row.get("fix_task_id"):
                    record(events, signature, state, state, f"task {work.task_id} works on its issue", work.goal)
        return False
    if not work.tasks:
        # The goal ended, or let the issue go, before any task tried a change.
        return _let_go(row, goal, work.ended_as, now, events)
    if not work.ended or events is None:
        # A task still runs, though the goal let the issue go: its end decides. Or its merges cannot be read here.
        return False
    try:
        merge = merge_of(events, [task for task, _ in work.tasks], row.get("goal_started_at"))
    except Exception as err:  # noqa: BLE001 - the next pass reads the task's merges again
        # The event service's reads retry, and one still failing is its outage, named for the outage rules
        # (outside.py), which no issue on the tracker could fix.
        log.warning(
            "system health could not read the merges of task %s, which worked on problem %s: %s. It reads them at "
            "the next pass", work.task_id, signature, outside.mark(str(err), "event_service"),
            extra={"problem": "outside"},
        )  # fmt: skip
        return False
    if merge is not None:
        return _merged(row, goal, merge, events)
    return _held(row, goal, work, now, events)


def _take(row: dict[str, Any], work: Work, now: datetime, events: Any) -> bool:
    """Moves a filed or fix merged problem to fixing: a goal took in its issue, or works on it again. The fix begins
    now (goal_started_at), forgetting the last one, so a merge from before it never counts."""
    if not _observed(
        row, f"{FORGET_FIX}, state = %s, goal_id = %s, fix_task_id = %s, goal_started_at = %s",
        (rules.FIXING, work.goal, work.task_id or None, now),
    ):  # fmt: skip
        return False
    why = f"goal {work.goal} took in its issue" if row["state"] == rules.FILED else "a goal took up its issue again"
    record(events, row["signature"], rules.FIXING, row["state"], why, work.goal)
    return True


def _merged(row: dict[str, Any], goal: str | None, merge: Merge, events: Any) -> bool:
    """Moves a fixing problem whose issue's task merged its fix to fix merged, with the merge on the row. The goal
    stays the one that worked it; an earlier goal that ended without a fix is forgotten."""
    if not _observed(
        row, "state = %s, fix_sha = %s, fix_pr_url = %s, fix_task_id = %s, fix_repo = %s, "
        "fix_merged_at = %s, deploy_check = NULL, deployed_at = NULL, deploy_note = NULL, deploy_assumed = false, "
        "verified_at = NULL, verified_commented = false, fix_stale_at = NULL, fix_tries = 0, fix_error = NULL, "
        "goal_ended_id = NULL, goal_ended_status = NULL, goal_ended_at = NULL",
        (rules.FIX_MERGED, merge.sha, merge.pr_url, merge.task_id, merge.repo, merge.at),
    ):  # fmt: skip
        return False
    record(events, row["signature"], rules.FIX_MERGED, rules.FIXING, f"{merge.pr_url or merge.sha} merged", goal)
    return True


def _held(row: dict[str, Any], goal: str | None, work: Work, now: datetime, events: Any) -> bool:
    """Files a fixing problem again whose issue's tasks ended with nothing merged, held for a sysadmin (HOLD), with
    the task and how it ended on the row."""
    if not _observed(
        row, f"{ENDED}, fix_task_id = %s, {HOLD}",
        (rules.FILED, dict(work.tasks)[work.task_id], now, work.task_id, now),
    ):  # fmt: skip
        return False
    record(
        events, row["signature"], rules.FILED, rules.FIXING, f"task {work.task_id} ended without a merged change", goal
    )
    return True


def _let_go(row: dict[str, Any], goal: str | None, ended_as: str, now: datetime, events: Any) -> bool:
    """Files a fixing problem again whose goal ended, or let its issue go, before any task tried a change, keeping
    that goal and how it ended on the row, and no task, so the Health page names the goal. No change was tried, so
    nothing holds it: its issue keeps the label."""
    if not _observed(row, f"{ENDED}, fix_task_id = NULL", (rules.FILED, ended_as, now)):
        return False
    how = "let its issue go" if ended_as == health_store.LET_GO else f"ended {ended_as}"
    record(events, row["signature"], rules.FILED, rules.FIXING, f"its goal {how} with no merged fix", goal)
    return True


def record(events: Any, signature: str, state: str, was: str, reason: str, goal_id: str | None) -> None:
    """Records one move of a problem's state, or a sysadmin's press on it. It names the goal that worked the problem's
    issue only when that is a sysadmin goal, which keeps the record a sysadmin's (owners.py). With a person's goal, or none, it is about no
    goal, which only an admin (the sysadmin) reads: a person's goal's records are no sysadmin's to read, and System
    health's moves are. A record that fails is logged: the move stands."""
    if events is None:
        return
    try:
        named = goal_id if goal_id and _sysadmins(goal_id) else None
        # With no goal it names none, not an empty one: an empty goal_id is no admin's either (owners.event_clause).
        payload = {"signature": signature, "state": state, "from": was, "reason": reason}
        if named:
            payload["goal_id"] = named
        events.emit(CHANGED, payload, actor="planner", tags={"goal_id": named} if named else {})
    except Exception as err:  # noqa: BLE001 - the move stands without its record
        log.error(
            "system health moved problem %s to %s but could not record it: %s: %s", signature, state,
            type(err).__name__, err, extra={"problem": "defect"},
        )  # fmt: skip


def _sysadmins(goal_id: str) -> bool:
    """Whether the goal is a sysadmin goal, which only a sysadmin sees (owners.for_sysadmin)."""
    with db.session(autocommit=True) as conn:
        goal, _ = owners.goal_access(conn, goal_id)
    return goal is not None and owners.for_sysadmin(goal)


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


def _passed(runs: list[code_hosts.CheckRun], check: str) -> code_hosts.CheckRun | None:
    """The run of the check that completed in success, if one did: one skipped or neutral deployed nothing."""
    return next((r for r in runs if r.name == check and r.status == "completed" and r.succeeded), None)


def _assumed(merged_at: datetime, why: str) -> Deploy:
    return Deploy(merged_at, "", f"{why}, so the 24 hours count from the merge", assumed=True)


async def deploy(problem: dict[str, Any], events: Any, host: code_hosts.CodeHost, now: datetime) -> Deploy:
    """Whether the problem's merged fix is deployed, and when. Raises what the event service's read, the registry's
    read or the code host raises: the next pass asks again."""
    sha, repo, merged_at = str(problem["fix_sha"]), str(problem.get("fix_repo") or ""), problem["fix_merged_at"]
    late = now - merged_at >= CHECKS_WAIT
    if not repo or code_hosts.is_local(repo):
        if late:
            return _assumed(merged_at, f"Muxxy cannot read the deploys of {repo or 'the repo the fix merged in'}")
        return Deploy(None, "", "waits for the merge's checks")
    said = await asyncio.to_thread(_checks_said, events, str(problem.get("fix_task_id") or ""), sha)
    check = await asyncio.to_thread(_named_check, repo) or str((said or {}).get("deploy_check") or "")
    runs: list[code_hosts.CheckRun] | None = None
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
                return _assumed(merged_at, "in 3 hours, the merge's checks did not say which one deploys")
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
    except code_hosts.CodeHostError:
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
    """How many times the problem was logged after a time, and when first and last, leaving out what a deploy's
    restarts logged (store.seen_after): a later deploy never undoes a fix. Each sighting is at the time its records
    were logged: a reporter's held records count at the time it began holding them (store._sighted)."""
    seen = health_store.seen_after(conn, signature, after)
    if not seen:
        return 0, None, None
    return sum(s.count for s in seen), min(s.at for s in seen), max(s.at for s in seen)


def _fix_named(problem: dict[str, Any]) -> str:
    return str(problem.get("fix_pr_url") or "") or f"commit {str(problem['fix_sha'])[:12]}"


def verified_text(problem: dict[str, Any]) -> str:
    """The issue's closing comment: the fix and its deploy, and the quiet day after it."""
    lines = [
        "System health verified this fix: nothing logged this problem in the 24 hours after its deploy, so it "
        "closes this issue.",
        "",
        f"- Fix: {_fix_named(problem)}, merged {filing.when(problem.get('fix_merged_at'))}",
        f"- Deployed: {filing.when(problem.get('deployed_at'))}"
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
            f"- Fix: {_fix_named(problem)}, deployed {filing.when(problem.get('deployed_at'))}",
            f"- Logged {times} since, first {filing.when(first)}, last {filing.when(last)}",
        ]
    )


def stale_text(problem: dict[str, Any]) -> str:
    """The comment on the issue reopened because its fix's deploy never passed."""
    return "\n".join(
        [
            "This fix merged, but its deploy did not pass in the 7 days since, so System health opened this issue "
            "again. A sysadmin decides whether to start another fix.",
            "",
            f"- Fix: {_fix_named(problem)}, merged {filing.when(problem.get('fix_merged_at'))}",
            f"- Deploy: {problem.get('deploy_note') or 'not seen'}",
        ]
    )


def _due() -> tuple[list[dict[str, Any]], datetime | None]:
    """The problems a fix is waiting on (merged, verified, or come back and not yet filed again), and how far the
    sightings are read."""
    with db.session(autocommit=True) as conn:
        through = health_store.read_through(conn)
        with conn.cursor(row_factory=dict_row) as cur:
            due = cur.execute(
                "SELECT * FROM planner.health_problem WHERE state = ANY(%s) AND fix_sha IS NOT NULL ORDER BY signature",
                ([rules.FIX_MERGED, rules.VERIFIED, rules.REGRESSED],),
            ).fetchall()
        waiting = authorization.waiting(conn)
    return [row for row in due if row["issue_ref"] not in waiting], through


def _update(signature: str, was: str, sets: LiteralString, values: tuple[Any, ...]) -> bool:
    """Updates a problem still in the state it was read in; returns whether it was. sets: this module's own
    assignments, never text from elsewhere."""
    query = sql.SQL("UPDATE planner.health_problem SET {}, updated_at = now() WHERE signature = %s AND state = %s "
                    "RETURNING signature").format(sql.SQL(sets))  # fmt: skip
    with db.session() as conn, conn.transaction():
        if permit := authorization.active():
            permit.require(conn)
        elif decision_store.generation(conn, lock=True).run_id:
            raise authorization.Stale()
        row = conn.execute(query, (*values, signature, was)).fetchone()
    return row is not None


def _after(signature: str, at: datetime) -> tuple[int, Any, Any]:
    with db.session(autocommit=True) as conn:
        return _sightings_after(conn, signature, at)


def _holder(ref: str, goal: str) -> str:
    """The goal that holds the issue when it is another than the one whose work fixed the problem (goal); "" when
    that one holds it, or none does."""
    with db.session(autocommit=True) as conn:
        link = planner_store.link(conn, ref)
    if link is None or link["dropped"] or str(link["goal_id"]) == goal:
        return ""
    return str(link["goal_id"])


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


async def _move(writer: Any, ref: str, status: str) -> None:
    """Do not send the same move twice if the comment or saving the result failed."""
    step = f"verification:{status}"
    if not await authorization.start(ref, step):
        # The issue no longer has the state we set. Never undo a later edit or claim our change still holds.
        raise authorization.Stale()
    try:
        await own_edits.move(writer, ref, status)
    except TrackerError as err:
        if not err.retryable:
            await authorization.finish(ref, step, done=False)
        raise
    await authorization.finish(ref, step)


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
        await _move(writer, ref, DONE)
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
    """Opens the issue again with the comment, unless a person closed it as won't do, a goal other than the one
    whose work fixed it holds it, or the tracker refused it MAX_TRIES passes in a row. The issue loses System
    health's label first: filed again after a merged fix, the problem is one store.auto_hold holds, so a goal that
    watches the label leaves it to a sysadmin.

    Raises:
        TrackerError, ValueError, outbound.Blocked: The tracker refused, or the text could not be checked.
    """
    signature, ref = str(problem["signature"]), str(problem["issue_ref"])
    if given_up := _gave_up(problem):
        return Refiled(f"the tracker would not open {ref} again ({given_up}). Open it there")
    fixed_by = str(problem.get("goal_id") or problem.get("goal_ended_id") or "")
    if holder := await asyncio.to_thread(_holder, ref, fixed_by):
        return Refiled(f"{ref} belongs to goal {holder}, so Muxxy left it as it is")
    issue = await _issue(writer, ref)
    if issue is None:
        return Refiled(missing=True)
    if issue.state != "open" and issue.closed_as == CLOSED_WONT_DO:
        return Refiled(dismissed=True)
    await filing._label(writer, ref, False, issue)
    await asyncio.to_thread(filing._set, signature, issue_labeled=False)
    if issue.state != "open":
        await _move(writer, ref, TODO)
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
        await asyncio.to_thread(filing.dismiss_closed, events, signature, now, goal)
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


def _quiet(deployed: datetime, now: datetime, through: datetime | None) -> bool:
    """Count the quiet day only when the reader has caught up with it."""
    return now - deployed >= QUIET_FOR and through is not None and through >= deployed + QUIET_FOR


def _permission(problem: dict[str, Any], now: datetime) -> authorization.Permit | None:
    """A merged change can await deployment. Only a fresh verification result can move its issue."""
    with db.session() as conn, conn.transaction():
        action = fix_feed.gate(conn, problem, now)
        generation = decision_store.generation(conn)
        if action == "legacy":
            if problem["state"] == rules.FIX_MERGED and not replay_guard.legacy(conn, problem["signature"], generation):
                # Finish the existing repair without granting the legacy sweep permission to refile it.
                deployed = problem.get("deployed_at")
                if deployed and not _quiet(deployed, now, health_store.read_through(conn)):
                    return None
                return authorization.claim(
                    conn, problem["signature"], "verify" if deployed else "wait", verification=problem
                )
            return authorization.claim(conn, problem["signature"], action)
        if action == "wait" and (
            not generation.switched_at or problem["state"] != rules.FIX_MERGED or problem.get("deployed_at")
        ):
            return None
        candidates = [r for r in decision_store.load(conn).values() if r.signature == problem["signature"]]
        if len(candidates) != 1:
            raise authorization.Stale()
        if action in ("assess", "regress") and not replay_guard.fresh(candidates[0], generation):
            raise authorization.Stale()
        if action == "assess":
            config = settings.current()
            if filing.refusal(config):
                return None
            # Share the filing hold across overlapping sweeps. No tracker step can use this claim.
            if not conn.execute(
                "UPDATE planner.health_problem SET filing_since = %s WHERE signature = %s "
                "AND (filing_since IS NULL OR filing_since < %s) RETURNING signature",
                (now, problem["signature"], now - filing.FILING_HOLDS),
            ).fetchone():
                return None
            return authorization.Permit(
                problem["signature"], action, candidates[0], config, now, problem, run_id=generation.run_id
            )
        return authorization.Permit(
            problem["signature"], action, candidates[0], verification=problem, run_id=generation.run_id
        )


async def _one(
    problem: dict[str, Any], tracker: Any, events: Any, host: code_hosts.CodeHost, now: datetime, through: Any
) -> None:
    signature, state = str(problem["signature"]), str(problem["state"])
    goal = str(problem.get("goal_id") or problem.get("goal_ended_id") or "") or None
    permit = authorization.active()
    legacy = permit is not None and permit.action == "legacy"
    if permit and permit.action == "assess":
        # A later pass must claim reopening separately, against the then-current clock and verdict.
        try:
            shown = await asyncio.to_thread(_shown, signature, now)
            named = await asyncio.to_thread(filing.titles, [*shown["tasks"], *shown["goals"]])
            await assess.checked(shown, named, events, now=now, closed=problem.get("verified_at"))
        except filing.FilingError as err:
            if err.sent:
                raise
        finally:
            await asyncio.to_thread(filing._release, signature, now, None, tried=False)
        return
    if state == rules.FIX_MERGED and problem.get("deployed_at") is None:
        if legacy and now - problem["fix_merged_at"] >= STALE:
            await _refile(problem, tracker, events, now, state, stale_text(problem), goal)
            return
        try:
            found = await deploy(problem, events, host, now)
        except (code_hosts.CodeHostError, TrackerError, ValueError):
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
    if deployed is None or not permit or permit.action == "wait":
        return
    seen, first, last = (0, None, None)
    if legacy:
        seen, first, last = await asyncio.to_thread(_after, signature, deployed)
    elif permit.action == "regress" and permit.record:
        decision = permit.record.decision
        seen = decision.sample.slow if decision.sample else 1
        first = decision.sample.first_slow if decision.sample else decision.last_failure
        last = decision.sample.last_slow if decision.sample else decision.last_failure
    if state in (rules.FIX_MERGED, rules.VERIFIED) and (seen or permit.action == "regress"):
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
        problem.update(state=state, fix_tries=0, fix_error=None)
    if state == rules.REGRESSED:
        if legacy and problem.get("verified_at") is not None and not await _checked_back(problem, events, now, goal):
            # Its issue was closed when the fix was verified, and its check did not call the return a bug.
            return
        await _refile(problem, tracker, events, now, state, regressed_text(problem, seen, first, last), goal)
        return
    # Verified only once the sightings are read through its quiet day, so one not yet read is never missed.
    quiet = legacy and _quiet(deployed, now, through)
    if state == rules.FIX_MERGED and (quiet or permit.action == "verify"):
        said = await _close(filing._by_ref(tracker, str(problem["issue_ref"])), problem)
        if await asyncio.to_thread(
            _update, signature, state, "state = %s, verified_at = %s, fix_tries = 0, fix_error = %s",
            (rules.VERIFIED, now, said or None),
        ):  # fmt: skip
            why = (
                "24 quiet hours after its fix was deployed"
                if not permit.record
                else "the deployed fix passed its checks"
            )
            record(events, signature, rules.VERIFIED, state, why, goal)


def _shown(signature: str, now: datetime) -> dict[str, Any]:
    with db.session(autocommit=True) as conn:
        return health_store.one(conn, signature, now)


async def _checked_back(problem: dict[str, Any], events: Any, now: datetime, goal: str | None) -> bool:
    """Whether a verified fix's problem that came back opens its closed issue again: its check, made once for the
    close the verification made (filing._checked_back), calls the return a bug. Any other answer files the problem
    again with its issue left closed, at that close, which a sysadmin's File issue opens again (store.reopens).
    While no check can be had, the problem stays regressed and the next pass asks again."""
    signature, closed = str(problem["signature"]), problem["verified_at"]
    found = await filing._checked_back(await asyncio.to_thread(_shown, signature, now), closed, events, None, now)
    if found is None:
        return False
    if found.bug:
        return True
    if await asyncio.to_thread(
        _update, signature, rules.REGRESSED, "state = %s, issue_closed_at = %s, issue_closed_as = %s, "
        "goal_ended_id = COALESCE(goal_id, goal_ended_id), goal_id = NULL, noted_at = %s, fix_tries = 0, "
        "fix_error = NULL", (rules.FILED, closed, CLOSED_DONE, now),
    ):  # fmt: skip
        record(events, signature, rules.FILED, rules.REGRESSED, "its check left its closed issue closed", goal)
    return False


def _refused(signature: str, problem: dict[str, Any], err: Exception, permit: authorization.Permit | None) -> None:
    """Keeps a refusal for good on the row and counts it; logs it only when it is new, so a refusal that holds is
    said once, not at every pass."""
    said = str(err) or "the tracker or the code host refused it"
    with db.session() as conn:
        if decision_store.generation(conn, lock=True).run_id != (permit.run_id if permit else None):
            return
        if problem.get("issue_ref") in authorization.waiting(conn):
            return
        conn.execute(
            "UPDATE planner.health_problem SET fix_tries = fix_tries + 1, fix_error = %s WHERE signature = %s",
            (said, signature),
        )
    if said != (problem.get("fix_error") or ""):
        # A setting, a permission or a transition the tracker or the code host lacks: the sysadmin's to fix.
        log.warning(
            "system health's fix of problem %s is refused: %s. It goes on without that step after %s passes",
            signature, said, MAX_TRIES, extra={"problem": "setup", "fix_at": "config:system_health"},
        )  # fmt: skip


async def advance(
    tracker: Any, events: Any, host: code_hosts.CodeHost | None = None, now: datetime | None = None
) -> int:
    """Moves each merged fix on: to deployed when its deploy check passed, to verified after a quiet day, or to
    regressed and filed again when the problem came back. Returns how many problems it read. One that fails is
    tried at the next pass."""
    now = now or datetime.now(UTC)
    found_host: code_hosts.CodeHost = host or code_hosts.of()
    await filing.reconcile(tracker)
    due, through = await asyncio.to_thread(_due)
    for problem in due:
        signature = str(problem["signature"])
        permit = None
        try:
            permit = await asyncio.to_thread(_permission, problem, now)
            if permit:
                with authorization.working(permit):
                    await _one(problem, tracker, events, found_host, now, through)
            elif problem["state"] == rules.FIX_MERGED and not problem.get("deployed_at"):
                await _one(problem, tracker, events, found_host, now, through)
        except authorization.Stale:
            continue
        except (TrackerError, ValueError, outbound.Blocked, code_hosts.CodeHostError) as err:
            system = outside.classify(err)
            if system is None:
                await asyncio.to_thread(_refused, signature, problem, err, permit)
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
