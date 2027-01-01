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
PULL_EVENTS = (usage.CREATION, "pull_request_opened", "pull_request_summary", *activity.END_TYPES)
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
    missing_creation: set[str] = field(default_factory=set)
    missing_state: set[str] = field(default_factory=set)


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


@dataclass
class Pull:
    """One PR across tasks. candidates: the tasks that may have opened it, each with whose it is."""

    held: set[str] = field(default_factory=set)
    detached: set[str] = field(default_factory=set)
    candidates: dict[str, str] = field(default_factory=dict)
    ended: bool = False
    known: bool = False


def pull_records(tasks: list[dict], history: dict[str, list[dict]], since: datetime) -> dict[str, Pull]:
    """Each PR the tasks name or named, by its key, so a task that changed PRs still counts for the earlier one."""
    records: dict[str, Pull] = defaultdict(Pull)
    for task in tasks:
        who = task["who"]
        current = code_hosts.pull_key(task["pr_url"] or "")
        for key, events in _by_pull(task, history.get(task["id"], [])).items():
            pull = records[key or f"?{task['id']}"]
            held = bool(key and key == current)
            older = (held and task["updated_at"] < since) or _older(events, since)
            if not goal_types.adopts(task):
                pull.candidates[task["id"]] = who
            if not key:
                pull.detached.add(who)
                continue
            if older or any(e["event_type"] == usage.CREATION and usage.creation(e)[1] for e in events):
                pull.known = True
            view = {"pr_url": key, "status": task["status"] if held else None}
            if (held and task.get("outcome")) or activity.pr_state(view, events) in ("merged", "closed"):
                pull.ended = True
            elif held:
                pull.held.add(who)
            elif not older:
                pull.detached.add(who)
    return records


def count_pulls(people: dict[str, Account], tasks: list[dict], history: dict[str, list[dict]], since: datetime) -> None:
    """A creation or an end on one task applies to every copy of the same PR."""
    known = {key for account in people.values() for key in account.created}
    for key, pull in pull_records(tasks, history, since).items():
        if not pull.known and key not in known:
            for who in pull.candidates.values():
                people[who].missing_creation.add(key)
        if not pull.ended:
            for who in pull.held:
                people[who].opened.add(key)
            for who in pull.detached - pull.held:
                people[who].missing_state.add(key)


def _counts(accounts: Iterable[Account]) -> dict[str, int]:
    """Keep confirmed counts and report gaps separately. Count each PR once in the total."""
    rows = list(accounts)
    counts = {"open_goals": sum(a.goals for a in rows)}
    opened = {pr for a in rows for pr in a.opened}
    counts["open_prs"] = len(opened)
    counts["created_prs"] = len({pr for a in rows for pr in a.created})
    if state := {pr for a in rows for pr in a.missing_state} - opened:
        counts["unverified_open"] = len(state)
    if creation := {pr for a in rows for pr in a.missing_creation}:
        counts["unverified_created"] = len(creation)
    return counts


def answer(since: datetime, people: dict[str, Account]) -> dict[str, Any]:
    """Serve the latest work first, breaking ties by account."""
    users = [
        {"user": who, "last_at": people[who].last.astimezone(UTC).isoformat(), **_counts([people[who]])}
        for who in sorted(sorted(people), key=lambda name: people[name].last, reverse=True)
    ]
    return {"since": since.isoformat(), "count": len(users), "users": users, "totals": _counts(people.values())}
