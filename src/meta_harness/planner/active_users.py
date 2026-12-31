"""The Overview's rolling User activity summary. Only account names, times and counts leave the planner."""

from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from meta_harness import code_hosts
from meta_harness.costs import model_source
from meta_harness.planner import activity, goal_types, user_activity as usage

# An opening is evidence a PR existed, not evidence of when Muxxy created it.
PULL_EVENTS = (usage.CREATION, "pull_request_opened", *activity.END_TYPES)
RECENT = ",".join((*usage.GOAL_EVENTS, *PULL_EVENTS, *model_source.TASK_COSTS))
Call = tuple[str | None, str | None, str | None, datetime]


def _work(goals: list[dict], tasks: list[dict], events: list[dict], calls: list[Call]) -> Iterator[usage.Doing]:
    """The chart's work, using individual merge and spend times in place of their daily totals."""
    goal_events = (e for e in events if e["event_type"] in usage.GOAL_EVENTS)
    creations = (e for e in events if e["event_type"] == usage.CREATION)
    yield from usage.work(goals, tasks, goal_events, creations)
    by_task = {task["id"]: task["who"] for task in tasks}
    by_goal = {goal["id"]: goal["who"] for goal in goals}
    for goal_id, task_id, payer, at in calls:
        who = by_goal.get(goal_id) or by_task.get(task_id) or (payer or "").lower()
        yield usage.Doing(who, usage.SPEND, at)
    for event in events:
        who = by_task.get(event.get("task_id"))
        if not who or not event.get("time_utc"):
            continue
        kind = event["event_type"]
        if kind in activity.MERGE_TYPES:
            yield usage.Doing(who, usage.MERGED, datetime.fromisoformat(usage.timed_merge(event)["time_utc"]))
        elif kind in model_source.TASK_COSTS and model_source.task_cost(event) > 0:
            yield usage.Doing(who, usage.SPEND, datetime.fromisoformat(event["time_utc"]))


@dataclass
class Account:
    """One active account. Keep PR identities until the total, since two tasks can share a PR."""

    last: datetime
    goals: int
    created: set[str] = field(default_factory=set)
    opened: set[str] = field(default_factory=set)
    missing_creation: bool = False
    missing_state: bool = False


def accounts(
    since: datetime,
    now: datetime,
    open_goals: dict[str, int],
    goals: list[dict],
    tasks: list[dict],
    events: list[dict],
    calls: list[Call],
) -> dict[str, Account]:
    """Only console accounts with work in the window. An idle watch counts once its owner qualifies."""
    found: dict[str, Account] = {}
    for one in _work(goals, tasks, events, calls):
        if one.who not in open_goals or not usage.active(one.who, one.figure) or not since <= one.at <= now:
            continue
        if one.who not in found:
            found[one.who] = Account(one.at, open_goals[one.who])
        account = found[one.who]
        account.last = max(account.last, one.at)
        if one.pull:
            account.created.add(one.pull)
    return found


def _by_pull(task: dict, events: list[dict]) -> dict[str, list[dict]]:
    """Keep each PR's history separate when a task starts over. Match links as the publisher does."""
    grouped: dict[str, list[dict]] = defaultdict(list)
    if task["pr_url"]:
        grouped[code_hosts.pull_key(task["pr_url"])] = []
    for event in events:
        payload = event.get("payload") or {}
        key = code_hosts.pull_key(payload.get("pr_url") or "")
        grouped[key].append({**event, "payload": {**payload, "pr_url": key}})
    return grouped


def _older(events: list[dict], since: datetime) -> bool:
    """A record before the cutoff or a retry that recovered an earlier creation proves this PR is older."""
    for event in events:
        if event["event_type"] in activity.MERGE_TYPES:
            event = usage.timed_merge(event)
        if event.get("time_utc") and datetime.fromisoformat(event["time_utc"]) < since:
            return True
        if event["event_type"] == usage.CREATION:
            _, at = usage.creation(event)
            if at and at < since:
                return True
    return False


def count_pulls(people: dict[str, Account], tasks: list[dict], history: dict[str, list[dict]], since: datetime) -> None:
    """Count current PRs and check for missing creation facts, including PRs a task no longer holds.

    Tasks can share a PR, so a creation or an end recorded on one applies to every copy. A goal that adopted
    someone else's PR did not create it.
    """
    known = {key for account in people.values() for key in account.created}
    candidates: dict[str, set[str]] = defaultdict(set)
    detached: dict[str, set[str]] = defaultdict(set)
    ended: set[str] = set()
    for task in tasks:
        who = task["who"]
        current = code_hosts.pull_key(task["pr_url"] or "")
        for key, events in _by_pull(task, history.get(task["id"], [])).items():
            held = bool(current and key == current)
            older = (held and task["updated_at"] < since) or _older(events, since)
            if key and older:
                known.add(key)
            elif not goal_types.adopts(task):
                candidates[who].add(key)
            if not key:
                people[who].missing_state = True
                continue
            view = {"pr_url": key, "status": task["status"] if held else None}
            if (held and task.get("outcome")) or activity.pr_state(view, events) in ("merged", "closed"):
                ended.add(key)
            elif held:
                people[who].opened.add(key)
            elif not older:
                detached[who].add(key)
    for who, account in people.items():
        account.opened -= ended
        account.missing_state |= bool(detached[who] - ended - account.opened)
        account.missing_creation = bool(candidates[who] - known)


def _counts(accounts: Iterable[Account]) -> dict[str, int | None]:
    """An unknown count makes its total unknown too."""
    rows = list(accounts)
    return {
        "open_goals": sum(a.goals for a in rows),
        "open_prs": None if any(a.missing_state for a in rows) else len({pr for a in rows for pr in a.opened}),
        "created_prs": None if any(a.missing_creation for a in rows) else len({pr for a in rows for pr in a.created}),
    }


def answer(since: datetime, people: dict[str, Account]) -> dict[str, Any]:
    """Serve the latest work first, breaking ties by account."""
    users = [
        {"user": who, "last_at": people[who].last.astimezone(UTC).isoformat(), **_counts([people[who]])}
        for who in sorted(sorted(people), key=lambda name: people[name].last, reverse=True)
    ]
    return {"since": since.isoformat(), "count": len(users), "users": users, "totals": _counts(people.values())}
