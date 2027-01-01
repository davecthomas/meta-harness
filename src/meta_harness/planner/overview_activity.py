"""The Overview's last day of activity, and the newest activity however old it is (`latest`). Events say what
happened; today's rows supply names and links only."""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched
from typing import Any

from fastapi import Depends, FastAPI, Query
from psycopg.rows import dict_row

from meta_harness import code_hosts, db, shown, spend, spoken
from meta_harness import said as plain_words
from meta_harness.events import pages
from meta_harness.events.client import Events
from meta_harness.planner import goal_types, plan_holds, store, user_activity
from meta_harness.tasks import performance
from meta_harness.tasks import store as task_store
from meta_harness.trackers import refs

type Row = dict[str, Any]
type Link = dict[str, str]
type Part = str | Link

# A publication can record pull_request_opened again on an existing pull request. Only the host's original
# creation records an opening here. Each entry pairs its historical action with its words: a task that
# finished later still has a start in the feed.
PULLS = {
    user_activity.CREATION: ("pull_request", " opened."),
    "pull_request_merged": ("merged", " merged."),
    "pull_request_closed": ("pr_closed", " closed without merging."),
}
TASKS = {
    "approval_waits": ("wait", " needed approval."),
    "approval_given": ("approved", " got approval."),
    "approval_ended": ("approval_ended", " lost its approval."),
    "approval_review_asked": ("review", " went back for another review."),
    "approval_sent_back": ("sent_back", " went back for changes."),
    "workflow_change_held": ("wait", " needed approval for a workflow change."),
    "workflow_change_approved": ("approved", " got approval for its workflow change."),
}
STATUS = {
    "running": ("run", " started."),
    "failed": ("failed", " failed."),
    "canceled": ("canceled", " was canceled."),
    "review_unresolved": ("stopped", " stopped with review findings still open."),
    "ready": ("ready", " reached the merge step."),
    "closed": ("closed", " finished."),
}
ISSUES = {
    "issue_added": "Muxxy picked up ",
    "issue_joined": "Muxxy linked ",
    "issue_closed": "Issue closed: ",
    "issue_reopened": "Issue reopened: ",
    "issue_split": "Muxxy split ",
}
# What holds an issue or moves nothing on it, after its name (_stands).
STANDS = ("issue_held", "issue_released", "issue_stuck", "issue_planned_again", "issue_unstuck")
# The holds of an issue whose parts do its work: `issue_split` has said so.
SPLIT_HOLDS = ("split", "by_plan")
GOALS = {
    "goal_created": "Goal created: ",
    "goal_met": "Goal met: ",
    "plan_approved": "Plan approved for ",
}
EVENT_TYPES = (*PULLS, *TASKS, *ISSUES, *STANDS, *GOALS, "task_status_changed", "goal_watch_set")
# What `latest` reads back from: a position after every event's.
LAST = 2**62
# The most `latest` reads: this many pages of this many events, so 2,000 events. A person with few events has them all
# on the first page, and one whose newest 2,000 give too few entries gets the ones found.
PAGE_BACK, PAGES_BACK = pages.IDS_PER_READ, 10


def _when(event: Row) -> datetime | None:
    """When the event happened, even if a later pass recorded it."""
    if event["event_type"] == user_activity.CREATION:
        return user_activity.creation(event)[1]
    if event["event_type"] == "pull_request_merged":
        event = user_activity.timed_merge(event)
    return performance.time_of(event["time_utc"])


def _recent(events: Events, now: datetime) -> list[Row]:
    """Read all matching pages before sorting: arrival order can differ from event time."""
    since = spend.last_day(now)
    return _newest_first(
        pages.every(events.read, event_type=",".join(EVENT_TYPES), since=since.isoformat()), now, since
    )


def _newest_first(history: list[Row], now: datetime, since: datetime | None = None) -> list[Row]:
    """The events that say something happened by now, and from `since` when given, each once with when (`at`)."""
    found: dict[str, Row] = {}
    for event in history:
        kind, payload = event["event_type"], event["payload"]
        if kind not in EVENT_TYPES:
            continue
        if kind == "task_status_changed" and (payload["from"] == payload["to"] or payload["to"] not in STATUS):
            continue
        at = _when(event)
        if at and at.tzinfo and at <= now and (since is None or at >= since):
            found[event["event_id"]] = {**event, "at": at}
    return sorted(found.values(), key=lambda e: (e["at"], e["position"]), reverse=True)


def _goal_id(event: Row) -> str:
    return event["payload"].get("goal_id") or (event.get("tags") or {}).get("goal_id") or ""


def _refs(payload: Row) -> list[str]:
    return [refs.full(ref) for ref in (payload.get("ref"), *payload.get("issues", [])) if ref]


@dataclass
class Records:
    goals: dict[str, Row]
    tasks: dict[str, Row]
    issues: dict[str, Row]


def _records(batch: tuple[Row, ...]) -> Records:
    """Read as the caller. Row rules cover goals and issues; list_tasks also filters tasks without a goal."""
    task_ids = {e["task_id"] for e in batch if e.get("task_id")}
    issue_refs = {ref for event in batch for ref in _refs(event["payload"])}
    goal_ids = {_goal_id(event) for event in batch}
    with db.session() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT ref, goal_id, task_id FROM planner.issue_link WHERE NOT dropped "
            "AND (ref = ANY(%s) OR task_id = ANY(%s))",
            (list(issue_refs), list(task_ids)),
        )
        issues = {row["ref"]: row for row in cur.fetchall()}
        task_ids.update(row["task_id"] for row in issues.values() if row["task_id"])
        tasks = {}
        if task_ids:
            rows, _ = task_store.list_tasks(conn, None, None, None, len(task_ids), ids=list(task_ids))
            tasks = {row["id"]: row for row in rows}
            goal_ids.update(task["goal_id"] for task in rows if task["goal_id"])
        cur.execute(
            f"SELECT id, title, statement, pull_request, {goal_types.columns()} FROM planner.goal "
            "WHERE id = ANY(%s) AND deleted_at IS NULL",
            (list(goal_ids),),
        )
        goals = {row["id"]: row for row in cur.fetchall()}
    return Records(goals, tasks, issues)


def _pull(url: str | None) -> Link | None:
    if not url or not (key := code_hosts.pull_key(url)):
        return None
    repo, _, number = key.rpartition("/")
    return {"kind": "pr", "id": url, "label": f"PR {repo}#{number}"}


def _task(task: Row) -> Link:
    return {"kind": "task", "id": task["id"], "label": shown.task_name(task)}


def _issue(records: Records, ref: str, goal_id: str) -> Link | None:
    # A moved issue no longer has a destination on this goal's board.
    if not goal_id or records.issues.get(ref, {}).get("goal_id") != goal_id or not refs.is_ref(ref):
        return None
    return {"kind": "issue", "id": ref, "goal_id": goal_id, "label": ref.partition(":")[2]}


def _plan_links(records: Records, payload: Row, goal_id: str) -> Iterator[Link | None]:
    """Keep each issue beside the task and pull request that belong to it."""
    for ref in _refs(payload):
        if issue := _issue(records, ref, goal_id):
            yield issue
            task = records.tasks.get(records.issues[ref].get("task_id") or "")
            if task and task.get("goal_id") == goal_id:
                yield _task(task)
                yield _pull(task.get("pr_url"))


def _joined(links: Iterable[Link | None], separator: str = " · ") -> list[Part]:
    parts: list[Part] = []
    for link in links:
        if link:
            if parts:
                parts.append(separator)
            parts.append(link)
    return parts


def _goal_action(kind: str, payload: Row, goal: Row) -> tuple[str, str]:
    if kind == "goal_watch_set":
        if payload["on"]:
            return "watch", "Muxxy resumed watching for new issues in "
        return "watch_stopped", "Muxxy stopped watching for new issues in "
    if kind == "goal_created" and payload.get("start") and goal_types.takes_in(goal):
        return "watch", "Muxxy started watching for new issues in "
    return kind, GOALS[kind]


def _stands(kind: str, payload: Row, issue: Link, goal: Row) -> list[Part]:
    """What holds an issue now, whether nothing moves it, and what Muxxy did about that (stuck.py). A hold is said in the
    words its card has (said.HELD): one for a plan, in a goal whose issues Muxxy plans itself, says that it does."""
    if kind == "issue_held":
        hold = payload["held_kind"]
        planning = hold == plan_holds.UNPLANNED and goal_types.takes_in(goal)
        why = plain_words.first(plain_words.held_text(hold, watching=planning, cause=payload.get("held_cause")))
        return [issue, f" is on hold: {why}" if why else " is on hold."]
    if kind == "issue_released":
        return [issue, " is no longer on hold."]
    if kind == "issue_stuck":
        return [issue, f" is stuck: {payload['cause']}"]
    if kind == "issue_unstuck":
        return [issue, " is no longer stuck."]
    if payload["started"]:
        return ["Muxxy is planning ", issue, " again."]
    return ["Muxxy tried to plan ", issue, " again, but no planning run started."]


def _item(event: Row, records: Records) -> Row | None:
    """Keep only resolved subjects. A task's current PR never replaces the one named by a past event."""
    kind, payload = event["event_type"], event["payload"]
    ref = refs.full(payload.get("ref") or "")
    task_id = event.get("task_id") or records.issues.get(ref, {}).get("task_id") or ""
    task = records.tasks.get(task_id, {})
    goal_id = _goal_id(event) or task.get("goal_id") or ""
    goal = records.goals.get(goal_id, {})
    if (event.get("task_id") and not task) or (goal_id and not goal):
        return None
    if task and goal_id and task.get("goal_id") != goal_id:
        return None
    label = store.goal_title(goal.get("title"), goal.get("statement") or "")
    goal_link = {"kind": "goal", "id": goal_id, "label": label or goal_id} if goal else None
    task_link = _task(task) if task else None
    issue = _issue(records, ref or refs.full(task.get("external_ref") or ""), goal_id)
    pull = _pull(payload.get("pr_url", None if kind in PULLS else task.get("pr_url")))
    line: list[Part]
    if kind in PULLS:
        if not pull or not task_link:
            return None
        action, words = PULLS[kind]
        line = [pull, words]
        context = _joined((task_link, issue, goal_link))
    elif kind in TASKS or kind == "task_status_changed":
        if not task_link:
            return None
        action, words = STATUS[payload["to"]] if kind == "task_status_changed" else TASKS[kind]
        line = ["Task ", task_link, words]
        context = _joined((issue, pull, goal_link))
    elif kind in STANDS:
        if not issue or payload.get("held_kind") in SPLIT_HOLDS:
            return None
        action, line = kind, _stands(kind, payload, issue, goal)
        context = _joined((task_link, pull, goal_link))
    elif kind in ISSUES:
        if not issue:
            return None
        action = kind
        line = [ISSUES[kind], issue]
        if kind == "issue_joined":
            if not task_link:
                return None
            line.extend([" to ", task_link])
            task_link = None
        elif kind == "issue_split":
            parts = _joined((_issue(records, part, goal_id) for part in _refs(payload)[1:]), ", ")
            if parts:
                line.extend([" into ", *parts])
        line.append(".")
        context = _joined((task_link, pull, goal_link))
    else:
        if not goal_link:
            return None
        action, words = _goal_action(kind, payload, goal)
        line = [words, goal_link, "."]
        context = _joined([_pull(goal.get("pull_request")), *_plan_links(records, payload, goal_id)])
    return {"id": event["event_id"], "at": event["at"].isoformat(), "action": action, "line": line, "context": context}


def activity(events: Events, limit: int, now: datetime | None = None) -> Row:
    """The first limit visible entries. One more resolved entry proves there is earlier activity."""
    items = []
    for batch in batched(_recent(events, now or datetime.now(UTC)), pages.IDS_PER_READ):
        records = _records(batch)
        for event in batch:
            if item := _item(event, records):
                if len(items) == limit:
                    return {"items": items, "more": True}
                items.append(item)
    return {"items": items, "more": False}


def latest(events: Events, limit: int, *, goal_id: str = "", task_id: str = "", now: datetime | None = None) -> Row:
    """The newest limit entries whoever asks may read, however old, as `activity` answers: of one goal when goal_id
    names it, or of the events about one task when task_id does. more: an earlier entry was found, or events are left
    that were not read."""
    now = now or datetime.now(UTC)
    held = {name: value for name, value in (("goal_id", goal_id), ("task_id", task_id)) if value}
    found: list[tuple[datetime, int, Row]] = []
    before, unread = LAST, True
    for _ in range(PAGES_BACK):
        page = events.read(0, PAGE_BACK, before_position=before, event_type=",".join(EVENT_TYPES), **held)["events"]
        if batch := tuple(_newest_first(page, now)):
            records = _records(batch)
            found += [(event["at"], event["position"], item) for event in batch if (item := _item(event, records))]
        if len(page) < PAGE_BACK:
            unread = False
            break
        first = min(page, key=lambda event: event["position"])
        before = first["position"]
        # An event can record something from long before, such as a merge a sweep found late, and an older event may
        # have happened after that. So only the entries from this page's time on are sure to be the newest.
        reached = performance.time_of(first["time_utc"])
        if reached and sum(at >= reached for at, _, _ in found) > limit:
            break
    found.sort(key=lambda entry: entry[:2], reverse=True)
    return {"items": [item for _, _, item in found[:limit]], "more": unread or len(found) > limit}


def register(app: FastAPI, operator: Callable[..., str], events: Events) -> None:
    @app.get(
        "/v1/overview/activity",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Shows what changed in the last 24 hours.",
                ("show recent activity", "what changed in the last 24 hours", "show activity on the overview"),
            )
        ),
    )
    def overview_activity(limit: int = Query(10, ge=1, le=5000), who: str = Depends(operator)) -> Row:
        return activity(events, limit)
