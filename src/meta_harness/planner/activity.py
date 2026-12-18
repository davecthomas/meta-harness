"""Every pull request the meta-harness opened lately, by repo and state, for the Repos page's Activity tab.

A pull request is the one a task opened, with its review and fix runs. Its
facts come from their owners: the task's status, pull request URL and times
from the Task API, and its fix rounds and runs from the events recorded on
it. No query reads another component's tables. What the work cost is the
Performance page's, from GET /v1/costs.
"""

from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from meta_harness import errors
from meta_harness.planner import actions
from meta_harness.planner.needs import held_by
from meta_harness.planner.progress import EventReader
from meta_harness.supervisor import pulls

# Each repo shows at most this many pull requests, its newest, and says how many it leaves out. The limit is
# each repo's own: one limit for them all let a busy repo push a quiet one's pull requests off the page.
REPO_LIMIT = 500
END_TYPES = ("pull_request_merged", "pull_request_closed")
EVENT_TYPES = (
    "attempt_finished",
    "pull_request_opened",
    "pull_request_reviewed",
    "pull_request_summary",
    *END_TYPES,
)
STATES = ("blocked", "waiting", "in_review", "left_open", "merged", "closed", "held")
# The counts a day holds, each from the event kind that makes it.
COUNTS = ("pushes", "opened", "merged", "closed", "reviews", "goals_met")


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


def _events(reader: EventReader, task_ids: list[str]) -> dict[str, list[dict]]:
    """Each task's attempts and pull request events, in position order."""
    by_task: dict[str, list[dict]] = {}
    for start in range(0, len(task_ids), TASKS_PER_READ):
        chunk = ",".join(task_ids[start : start + TASKS_PER_READ])
        position = 0
        while True:
            page = reader.read(
                from_position=position, limit=EVENTS_PER_READ, task_id=chunk, event_type=",".join(EVENT_TYPES)
            )
            for event in page["events"]:
                by_task.setdefault(event.get("task_id") or "", []).append(event)
            if len(page["events"]) < EVENTS_PER_READ:
                break
            position = page["next_position"]
    for events in by_task.values():
        events.sort(key=lambda e: e["position"])
    return by_task


def _goal_met_events(reader: EventReader, goal_ids: list[str]) -> list[dict]:
    """Every goal_met event of these goals."""
    found: list[dict] = []
    for start in range(0, len(goal_ids), TASKS_PER_READ):
        chunk = ",".join(goal_ids[start : start + TASKS_PER_READ])
        position = 0
        while True:
            page = reader.read(from_position=position, limit=EVENTS_PER_READ, goal_id=chunk, event_type="goal_met")
            found += page["events"]
            if len(page["events"]) < EVENTS_PER_READ:
                break
            position = page["next_position"]
    return found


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


def _tally(days: dict[str, dict[str, int]], event: dict, zone: tzinfo, first: date, last: date) -> None:
    """Add an event to the counts of its day, in the viewer's zone, when the day is in the window."""
    if not event.get("time_utc"):
        return
    day = datetime.fromisoformat(event["time_utc"]).astimezone(zone).date()
    if not first <= day <= last:
        return
    mine = days.setdefault(day.isoformat(), dict.fromkeys(COUNTS, 0))
    kind = event["event_type"]
    mine["pushes"] += _is_push(event)
    for key, kinds in (
        ("opened", ("pull_request_opened",)),
        ("merged", ("pull_request_merged",)),
        ("closed", ("pull_request_closed",)),
        ("reviews", ("pull_request_reviewed",)),
        ("goals_met", ("goal_met",)),
    ):
        mine[key] += kind in kinds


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
    if standing and not actions.waits_on_operator(task):
        # Whether a person must act is the needs list's own check of a task (actions.waits_on_operator).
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


def _by_repo(
    prs: list[dict], contributed: dict[str, str], days: dict[str, dict[str, dict[str, int]]]
) -> tuple[list[dict], list[dict]]:
    """The repos, the most recent contribution first and then by name, and the pull requests they show.

    prs is oldest first, and so are the ones shown. A repo's name is the same in any case, so all its pull
    requests take the newest one's spelling, and the console finds them by it."""
    grouped: dict[str, list[dict]] = {}
    for pr in prs:
        grouped.setdefault(pr["repo"].lower(), []).append(pr)
    repos: list[dict] = []
    shown: set[str] = set()
    for mine in grouped.values():
        name = mine[-1]["repo"]
        for pr in mine:
            pr["repo"] = name
        shown.update(pr["task_id"] for pr in mine[-REPO_LIMIT:])
        repos.append(
            {
                "repo": name,
                "contributed_at": max((contributed[pr["task_id"]] for pr in mine), key=datetime.fromisoformat),
                "total": len(mine),
                "left_out": max(0, len(mine) - REPO_LIMIT),
                "days": [{"date": d, **counts} for d, counts in sorted(days.get(name.lower(), {}).items())],
                "states": {
                    state: sum(1 for pr in mine if (pr["held_by"] and "held" or pr["state"]) == state)
                    for state in STATES
                },
            }
        )
    repos.sort(key=lambda r: r["repo"].lower())
    repos.sort(key=lambda r: datetime.fromisoformat(r["contributed_at"]), reverse=True)
    return repos, [pr for pr in prs if pr["task_id"] in shown]


def activity(
    tasks: list[dict],
    reader: EventReader,
    days: int,
    now: datetime | None = None,
    tz: str | None = None,
    year: int | None = None,
) -> dict[str, Any]:
    """The pull requests of the tasks started in the last days, oldest first, each with its state and latest
    run, and their repos, the most recent contribution first. Each repo also has its days of activity, dated
    in the viewer's zone (tz, UTC when none), and how many of its pull requests are in each state.

    With a year, the window is that calendar year in the viewer's zone, and a pull request is shown when it
    has a contribution in it: one opened in December and merged in January shows in both years. The answer
    also gives first_year, the year of the oldest task with a pull request."""
    zone = zone_of(tz)
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(zone).date()
    with_pr = [t for t in tasks if t.get("pr_url")]
    first_year = min(
        (datetime.fromisoformat(t["created_at"]).astimezone(zone).year for t in with_pr), default=today.year
    )
    if year is None:
        since = now - timedelta(days=days)
        last = today
        first = last - timedelta(days=days - 1)
        recent = [t for t in with_pr if datetime.fromisoformat(t["created_at"]) >= since]
    else:
        check_year(year, zone, now)
        first, last = date(year, 1, 1), min(date(year, 12, 31), today)
        days = (last - first).days + 1
        end = datetime(year + 1, 1, 1, tzinfo=zone)
        recent = [t for t in with_pr if datetime.fromisoformat(t["created_at"]) < end]
    events = _events(reader, [t["id"] for t in recent]) if recent else {}
    prs = []
    contributed: dict[str, str] = {}
    counted: dict[str, dict[str, dict[str, int]]] = {}
    goal_repos: dict[str, set[str]] = {}
    for task in recent:
        mine = events.get(task["id"], [])
        repo_days = counted.setdefault(task["repo"].lower(), {})
        for event in mine:
            _tally(repo_days, event, zone, first, last)
        if task.get("goal_id"):
            goal_repos.setdefault(str(task["goal_id"]), set()).add(task["repo"].lower())
        attempts = [e for e in mine if e["event_type"] == "attempt_finished"]
        # The opening and the end of the pull request the task holds now, not of one it had before.
        own = pulls.of_pull_request(mine, task["pr_url"])
        opened = next((e for e in own if e["event_type"] == "pull_request_opened"), None)
        ended = next((e for e in reversed(own) if e["event_type"] in END_TYPES), None)
        opened_at = (opened or {}).get("time_utc") or task["created_at"]
        if year is not None and not any(
            first <= datetime.fromisoformat(t).astimezone(zone).date() <= last
            for t in _contribution_times(opened_at, mine)
        ):
            continue
        contributed[task["id"]] = contributed_at(opened_at, mine)
        prs.append(
            {
                "task_id": task["id"],
                "latest_run_id": next((e.get("run_id") for e in reversed(attempts) if e.get("run_id")), None),
                "title": task["title"],
                "repo": task["repo"],
                "pr_url": task["pr_url"],
                "opened_at": opened_at,
                "state": pr_state(task, mine),
                "state_at": (ended or {}).get("time_utc") or task["updated_at"],
                "fix_rounds": sum(1 for e in attempts if e["payload"].get("tier") == "fix"),
                # The outside system the pull request's task waits on (planner/needs.py held_by), or None.
                "held_by": held_by(task),
            }
        )
    # A goal met counts in each repo where it has a pull request.
    seen: set[str] = set()
    for event in _goal_met_events(reader, sorted(goal_repos)) if goal_repos else []:
        goal = str((event.get("payload") or {}).get("goal_id") or event.get("goal_id") or "")
        key = str(event.get("event_id") or event.get("position"))
        if goal in goal_repos and key not in seen:
            seen.add(key)
            for repo in goal_repos[goal]:
                _tally(counted.setdefault(repo, {}), event, zone, first, last)
    prs.sort(key=lambda p: (datetime.fromisoformat(p["opened_at"]), p["task_id"]))
    repos, shown = _by_repo(prs, contributed, counted)
    return {
        "days": days,
        "year": year,
        "first_year": first_year,
        "total": len(prs),
        "left_out": len(prs) - len(shown),
        "repos": repos,
        "prs": shown,
    }
