"""The repos' pull requests and days of activity, and the pull requests Muxxy has merged, for the Repos page's
Activity tab.

A pull request is the one a task opened. Its facts come from their owners:
the task's pull request URL and times from the Task API, and its events from
the events recorded on it. No query reads another component's tables. What the work cost is the
Performance page's, from GET /v1/costs.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from meta_harness import errors
from meta_harness.costs import series
from meta_harness.planner import actions
from meta_harness.planner.progress import EventReader
from meta_harness.supervisor import pulls

END_TYPES = ("pull_request_merged", "pull_request_closed")
EVENT_TYPES = (
    "pull_request_opened",
    "pull_request_reviewed",
    "pull_request_summary",
    *END_TYPES,
)
# The counts a day holds, each from the event kind that makes it.
COUNTS = ("pushes", "opened", "merged", "closed", "reviews", "goals_met")
# The one event the merged pull requests are counted from.
MERGE_TYPES = ("pull_request_merged",)
# The events that change what the tab counts (Facts): those it counts, and the making of a task, which may hold a pull
# request from the start (kinds.ADOPTED). No other event of a task or a goal changes a count, so none drops what is kept.
CHANGED_BY = (*EVENT_TYPES, "goal_met", "task_created")
# The events after which someone may no longer read a goal they read before: its repos changed, or its owner's role did.
READERS_CHANGED_BY = ("goal_changed", "user_role_changed", "user_deprovisioned")
# The longest the facts are kept with no such event, such as when a task starts over and its pull request leaves it.
KEPT_SECONDS = 600.0


class UnknownZone(errors.YoursToFix):
    """The time zone the console sent names no zone the planner knows."""


class UnknownYear(errors.YoursToFix):
    """The year asked for is before the first year Muxxy shows or after the current one."""


FIRST_YEAR = 2000


def check_year(year: int, zone: tzinfo, now: datetime | None = None) -> None:
    """Refuse a year before 2000 or after the current year in the viewer's zone, naming it."""
    this = (now or datetime.now(timezone.utc)).astimezone(zone).year
    if not FIRST_YEAR <= year <= this:
        raise UnknownYear(f"There is no activity to show for {year}. Pick a year from {FIRST_YEAR} to {this}")


TASKS_PER_READ = 100
EVENTS_PER_READ = 5000


def _read(reader: EventReader, types: tuple[str, ...], name: str, ids: list[str] | None) -> list[dict]:
    """Every event of these types, page after page: of the tasks or goals with these ids (name says which), a
    hundred ids to a read, or of every one when ids is None, which a read for the whole deployment asks."""
    chunks = (
        [None] if ids is None else [",".join(ids[n : n + TASKS_PER_READ]) for n in range(0, len(ids), TASKS_PER_READ)]
    )
    found: list[dict] = []
    for chunk in chunks:
        filters: dict[str, Any] = {"event_type": ",".join(types), **({name: chunk} if chunk is not None else {})}
        position = 0
        while True:
            page = reader.read(from_position=position, limit=EVENTS_PER_READ, **filters)
            found += page["events"]
            if len(page["events"]) < EVENTS_PER_READ:
                break
            position = page["next_position"]
    return found


def task_events(
    reader: EventReader, task_ids: list[str] | None, types: tuple[str, ...] = EVENT_TYPES
) -> dict[str, list[dict]]:
    """Each task's events of these types, in position order: by default its pull request events. With task_ids None,
    every task's."""
    by_task: dict[str, list[dict]] = {}
    for event in _read(reader, types, "task_id", task_ids):
        by_task.setdefault(event.get("task_id") or "", []).append(event)
    for events in by_task.values():
        events.sort(key=lambda e: e["position"])
    return by_task


def goal_events(reader: EventReader, goal_ids: list[str] | None, types: tuple[str, ...] = ("goal_met",)) -> list[dict]:
    """Every event of these types of these goals: by default each time one was met. With goal_ids None, every
    goal's."""
    return _read(reader, types, "goal_id", goal_ids)


def goal_of(event: dict) -> str:
    """The goal an event is of: the one its payload names, else the one it is tagged with."""
    return str((event.get("payload") or {}).get("goal_id") or event.get("goal_id") or "")


def zone_of(name: str | None) -> tzinfo:
    """The time zone a day is read in: UTC when none was sent, and a refusal when the name is no zone."""
    if not name:
        return timezone.utc
    try:
        return ZoneInfo(name)
    except (ValueError, OSError, KeyError) as err:
        raise UnknownZone(f"The time zone {name!r} is not one Muxxy knows. Reload the page to try again") from err


def _is_push(event: dict) -> bool:
    """Whether an event is a push: the one that opened a pull request, or a fix that changed code."""
    payload = event["payload"]
    fixed = (
        event["event_type"] == "pull_request_summary"
        and payload.get("fix_round")
        and payload.get("changed") is not False
    )
    return bool(fixed) or event["event_type"] == "pull_request_opened"


def _tally(days: dict[str, dict[str, int]], event: dict, zone: tzinfo, first: date, last: date) -> bool:
    """Add an event to the counts of its day, in the viewer's zone, when the day is in the window. Says whether it
    counted: an event no count is made from, such as a run, adds no day, since only days with activity are listed."""
    if not event.get("time_utc"):
        return False
    day = datetime.fromisoformat(event["time_utc"]).astimezone(zone).date()
    if not first <= day <= last:
        return False
    kind = event["event_type"]
    # A merge is counted apart, by merged_by_day, as the merged pull requests' own read counts it.
    adds = {
        "pushes": int(_is_push(event)),
        "opened": int(kind == "pull_request_opened"),
        "closed": int(kind == "pull_request_closed"),
        "reviews": int(kind == "pull_request_reviewed"),
        "goals_met": int(kind == "goal_met"),
    }
    if not any(adds.values()):
        return False
    mine = days.setdefault(day.isoformat(), dict.fromkeys(COUNTS, 0))
    for key, count in adds.items():
        mine[key] += count
    return True


def merged_by_day(
    tasks: list[dict], events: dict[str, list[dict]], zone: tzinfo, group: Callable[[dict], str]
) -> dict[str, dict[date, int]]:
    """How many pull requests merged on each day, dated in the viewer's zone, for each group of tasks that group
    names, such as a repo. Both the days of activity and the merged pull requests' read count merges here.

    Each pull_request_merged event of a task is one pull request merged: the event's id names the task and the pull
    request (sweep.py _emit_end), so a merge the run and the sweep both record is one event. A task reopened after
    its pull request merged has the merge of its second pull request as well."""
    counts: dict[str, dict[date, int]] = {}
    for task in tasks:
        for event in events.get(task["id"], []):
            if event["event_type"] != "pull_request_merged" or not event.get("time_utc"):
                continue
            day = datetime.fromisoformat(event["time_utc"]).astimezone(zone).date()
            mine = counts.setdefault(group(task), {})
            mine[day] = mine.get(day, 0) + 1
    return counts


def repo_of(task: dict) -> str:
    """The repo a task's work counts under. A repo's name is the same in any case."""
    return task["repo"].lower()


def pr_state(task: dict, events: list[dict]) -> str:
    """What a task's pull request is waiting on now: in_review, waiting, blocked, left_open, merged or closed.

    Merged or closed is what the end events of the pull request the task holds now say, not the task's status
    alone: an operator can cancel a task and leave its pull request open, to merge or close by hand, and the sweep
    records that end when it comes (sweep.py). A task reopened or started over has an earlier pull request's end
    recorded too, which is not this one's (pulls.of_pull_request).

    Waiting and blocked mean waiting on the operator, so they follow the needs list's check of a task
    (actions.waits_on_operator), as the console's Needs you does: the two then count the same pull requests. A
    task the Task Manager or a planner has is in review, whatever its status. One that is over, with nothing left
    to do and its pull request still open, is left open: nobody is asked to act on it. A task the Task Manager
    has not looked at yet is judged by its status."""
    kinds = {e["event_type"] for e in pulls.of_pull_request(events, task.get("pr_url") or "")}
    if "pull_request_merged" in kinds or task["status"] == "closed":
        return "merged"
    if "pull_request_closed" in kinds:
        return "closed"
    by_status = {"ready": "waiting", "canceled": "waiting", "review_unresolved": "blocked", "failed": "blocked"}
    state = by_status.get(task["status"])
    if state is None:
        return "in_review"
    standing = task.get("standing")
    if standing and standing.get("over"):
        return "left_open"
    if standing and (not actions.waits_on_operator(task) or actions.left_to_sysadmin(task)):
        # Whether this person must act is the needs list's own check of a task (actions.waits_on_operator), and what
        # waits for a sysadmin is no one else's (needs.for_sysadmins).
        return "in_review"
    return state


def contributed_at(opened_at: str, events: list[dict]) -> str:
    """When a task last contributed to its repo: its pull request was opened, a fix was pushed to it, or it was
    merged or closed, whichever came last.

    The task's updated_at would not do: an edit of its budget or a claim of its review changes it too. A fix
    round's pull_request_summary is recorded once its fix is pushed, and for a fix run that changed nothing, which
    says so (v2's changed) and contributed nothing."""
    return max(_contribution_times(opened_at, events), key=datetime.fromisoformat)


def _contribution_times(opened_at: str, events: list[dict]) -> list[str]:
    """When a task's pull request was opened, fixed, merged or closed."""
    times = [opened_at]
    for event in events:
        payload = event["payload"]
        summary = event["event_type"] == "pull_request_summary"
        fixed = summary and payload.get("fix_round") and payload.get("changed") is not False
        if (fixed or event["event_type"] in ("pull_request_opened", *END_TYPES)) and event.get("time_utc"):
            times.append(event["time_utc"])
    return times


def _by_repo(prs: list[dict], contributed: dict[str, str], days: dict[str, dict[str, dict[str, int]]]) -> list[dict]:
    """The repos with activity in the year, the most recent contribution first and then by name.

    A repo shows when one of its pull requests had activity in the year, or when it has a day of activity, such as
    a goal met. Its total counts the pull requests with activity in the year. A repo's name is the same in any
    case, so all its pull requests take the newest one's spelling, and the console finds them by it."""
    grouped: dict[str, list[dict]] = {}
    for pr in prs:
        grouped.setdefault(pr["repo"].lower(), []).append(pr)
    repos: list[dict] = []
    for mine in grouped.values():
        name = mine[-1]["repo"]
        active = [pr for pr in mine if pr["active"]]
        own_days = days.get(name.lower(), {})
        if not active and not own_days:
            continue
        repos.append(
            {
                "repo": name,
                "contributed_at": max(
                    (contributed[pr["task_id"]] for pr in active or mine), key=datetime.fromisoformat
                ),
                "total": len(active),
                "days": [{"date": d, **counts} for d, counts in sorted(own_days.items())],
            }
        )
    repos.sort(key=lambda r: r["repo"].lower())
    repos.sort(key=lambda r: datetime.fromisoformat(r["contributed_at"]), reverse=True)
    return repos


@dataclass(frozen=True)
class Facts:
    """What both of the tab's answers are counted from, read once: the tasks with a pull request, each one's own events
    in position order, and each time a goal was met. It holds every year, in no zone, so a year or a zone is a count
    of what is kept and never another read."""

    tasks: list[dict]
    events: dict[str, list[dict]]
    met: list[dict]


# What a count reads of an event and of its payload. The rest, such as a summary's text, is not kept.
_KEPT = ("position", "event_id", "event_type", "time_utc", "goal_id")
_KEPT_PAYLOAD = ("pr_url", "fix_round", "changed", "goal_id")


def _slim(event: dict) -> dict:
    payload = event.get("payload") or {}
    return {
        **{key: event[key] for key in _KEPT if key in event},
        "payload": {key: payload[key] for key in _KEPT_PAYLOAD if key in payload},
    }


def facts(tasks: list[dict], reader: EventReader) -> Facts:
    """Reads what the tab counts: the tasks here with a pull request, their events, and when their goals were met.

    A few tasks' events are read by the tasks' ids. More than one read's worth is read whole and the others' left out:
    one read of every pull request event is quicker than one for each hundred tasks."""
    with_pr = [task for task in tasks if task.get("pr_url")]
    if not with_pr:
        return Facts([], {}, [])
    ids = {task["id"] for task in with_pr}
    goals = {str(task["goal_id"]) for task in with_pr if task.get("goal_id")}
    events = task_events(reader, sorted(ids) if len(ids) <= TASKS_PER_READ else None)
    met = goal_events(reader, sorted(goals) if len(goals) <= TASKS_PER_READ else None) if goals else []
    return Facts(
        with_pr,
        {task_id: [_slim(event) for event in own] for task_id, own in events.items() if task_id in ids},
        [_slim(event) for event in met if goal_of(event) in goals],
    )


def activity(
    found: Facts,
    now: datetime | None = None,
    tz: str | None = None,
    year: int | None = None,
) -> dict[str, Any]:
    """The repos with activity in one calendar year in the viewer's zone (tz, UTC when none), the current year when
    none is asked, the most recent contribution first. Each repo has the count of its pull requests with activity
    in the year and its days of activity.

    An event counts in the year it is dated in, whatever year its task was created in: a pull request opened in
    December and merged in January shows in both years. The answer also gives first_year, the year of the oldest
    task with a pull request, where stepping back ends, and days, the days of the year up to today, which a console
    from before the year draws as a window ending today."""
    zone = zone_of(tz)
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(zone).date()
    year = today.year if year is None else year
    check_year(year, zone, now)
    first, last = date(year, 1, 1), min(date(year, 12, 31), today)
    end = datetime(year + 1, 1, 1, tzinfo=zone)
    first_year = min(
        (datetime.fromisoformat(t["created_at"]).astimezone(zone).year for t in found.tasks), default=today.year
    )
    recent = [t for t in found.tasks if datetime.fromisoformat(t["created_at"]) < end]
    events = found.events
    prs = []
    contributed: dict[str, str] = {}
    counted: dict[str, dict[str, dict[str, int]]] = {}
    goal_repos: dict[str, set[str]] = {}
    for task in recent:
        mine = events.get(task["id"], [])
        repo_days = counted.setdefault(repo_of(task), {})
        tallied = [_tally(repo_days, event, zone, first, last) for event in mine]
        if task.get("goal_id"):
            goal_repos.setdefault(str(task["goal_id"]), set()).add(repo_of(task))
        # The opening and the end of the pull request the task holds now, not of one it had before.
        own = pulls.of_pull_request(mine, task["pr_url"])
        opened = next((e for e in own if e["event_type"] == "pull_request_opened"), None)
        opened_at = (opened or {}).get("time_utc") or task["created_at"]
        active = any(tallied) or any(
            first <= datetime.fromisoformat(t).astimezone(zone).date() <= last
            for t in _contribution_times(opened_at, mine)
        )
        contributed[task["id"]] = contributed_at(opened_at, mine)
        prs.append({"task_id": task["id"], "repo": task["repo"], "opened_at": opened_at, "active": active})
    for repo, merges in merged_by_day(recent, events, zone, repo_of).items():
        for day, count in merges.items():
            if first <= day <= last:
                counted[repo].setdefault(day.isoformat(), dict.fromkeys(COUNTS, 0))["merged"] += count
    # A goal met counts in each repo where it has a pull request.
    seen: set[str] = set()
    for event in found.met:
        goal = goal_of(event)
        key = str(event.get("event_id") or event.get("position"))
        if goal in goal_repos and key not in seen:
            seen.add(key)
            for repo in goal_repos[goal]:
                _tally(counted.setdefault(repo, {}), event, zone, first, last)
    prs.sort(key=lambda p: (datetime.fromisoformat(p["opened_at"]), p["task_id"]))
    return {
        "days": (last - first).days + 1,
        "year": year,
        "first_year": first_year,
        "total": sum(pr["active"] for pr in prs),
        "repos": _by_repo(prs, contributed, counted),
    }


def merged(found: Facts, now: datetime | None = None, tz: str | None = None) -> dict[str, Any]:
    """The pull requests Muxxy has merged, in every repo and all time, for the Activity tab's chart: the total, and
    for each repo how many merged in each bucket from the day the first one merged to today, dated in the viewer's
    zone (tz, UTC when none). The bucket follows the span (series.bucket_for), and the buckets are the Performance
    page's (series.buckets), so both charts follow one rule. A bucket with no merge counts 0. The repos come most
    merged first, then by name, each with its newest task's spelling.

    Merges are counted as the days of activity count them (merged_by_day), from the same facts."""
    zone = zone_of(tz)
    today = (now or datetime.now(timezone.utc)).astimezone(zone).date()
    with_pr = sorted(found.tasks, key=lambda t: datetime.fromisoformat(t["created_at"]))
    by_repo = merged_by_day(with_pr, found.events, zone, repo_of)
    span = series.span_of((day for merges in by_repo.values() for day in merges), today)
    names = {repo_of(task): task["repo"] for task in with_pr}
    repos = []
    for repo, merges in by_repo.items():
        counts = span.fold(merges)
        if any(counts):
            repos.append({"repo": names[repo], "total": sum(counts), "merged": counts})
    repos.sort(key=lambda r: r["repo"].lower())
    repos.sort(key=lambda r: r["total"], reverse=True)
    return {"total": sum(r["total"] for r in repos), **span.served(), "repos": repos}
