# Created by the meta-harness in run t-343872899a1c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The label watch (docs/specs/watch-a-label.md, part 2): the one reader of a watching goal's label.

A repeating pass of the planner, every MH_LABEL_WATCH_SECONDS (300). Each turn takes the goals that watch and
have not stopped, oldest watch first, and for each, as that goal's work and in a part of its own so one goal's
failure never stops the next:

1. reads the open issues with the goal's label (`Tracker.list_labeled`), unless the goal is paused;
2. routes each by its link: no link, or a link to a goal that has ended, joins this goal; a link to another
   open goal stays there; this goal's dropped link stays out and never goes through `store.add_refs`, which
   would clear a plan's decision; this goal's closed link goes back to open, to be planned again;
3. gives it a repo: an issue of GitHub or Muxxy's own tracker is in its own repo; any other names it (a
   `Repo:` line or a `repo:<name>` label) among the repos its owner can push to, or goes to `repo_pick`,
   whose reason is kept on the link; with no pick, or a repo the owner cannot push to, it joins held
   (`no_repo`); one naming a repo outside the goal's limit is left alone;
4. adds it: a new repo joins the goal's `repos` (a `goal_changed` event), the issue joins through
   `store.add_refs` with an `issue_added` event, and the goal is swept at once.

A read that still fails after the transport's retries goes into the goal's sweep errors, nobody is asked, and
the next turn reads again.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from meta_harness import db, environment, fallback, github_user, goal_repos, owners, passes, work
from meta_harness.events.client import Events
from meta_harness.planner import epics, planning, reach, repo_pick, store
from meta_harness.planner.sweep import SweepResult, goal_tracker
from meta_harness.planner.tracker import Issue, Tracker
from meta_harness.trackers import github, jira, own
from meta_harness.trackers.base import TrackerError

log = logging.getLogger("meta_harness.planner")

JOIN, REOPEN, LEAVE = "join", "reopen", "leave"
# The trackers whose issues are in a code repo already: the issue's `repo` is where its work is done.
IN_THEIR_REPO = (github.SCHEME, own.SCHEME)


def every_seconds() -> float:
    """How often the watch looks, from MH_LABEL_WATCH_SECONDS: 300 when it is not set, 0 to turn it off. A bad
    value falls back to 300 and says so (fallback.py): the default only decides how soon an issue is seen."""
    setting = environment.MH_LABEL_WATCH_SECONDS
    return fallback.seconds(setting.name, float(setting.default))


@dataclass
class Hooks:
    """What the planner service gives the pass: its tracker and events, and the service's own ways to change a
    goal, sweep one and keep what a sweep could not do."""

    tracker: Tracker
    events: Events
    change_with: Callable[..., tuple[dict, dict]]
    sweep_one: Callable[[dict], Awaitable[SweepResult]]
    swept: Callable[[str, list[str]], None]


@dataclass
class Placed:
    """Where an issue goes: its repo, why it was picked when the planner picked it, and why it is held (None
    when it is not)."""

    repo: str
    reason: str | None = None
    held: str | None = None


async def turn(hooks: Hooks) -> None:
    """One turn of the pass: each goal that watches, oldest watch first, in a part of its own."""
    goals = await asyncio.to_thread(_watching)
    for goal in goals:
        await passes.part(f"label watch of goal {goal['id']}", lambda goal=goal: _goal_turn(hooks, goal))


def _watching() -> list[dict]:
    with db.session(autocommit=True) as conn:
        return store.watching_goals(conn)


async def _goal_turn(hooks: Hooks, goal: dict) -> None:
    """One goal's turn, as that goal's work: its keys pay for the model calls, its operator's access reads GitHub."""
    with work.Work.for_goal(goal).run():
        await _watch_goal(hooks, goal)


async def _watch_goal(hooks: Hooks, goal: dict) -> None:
    if goal["status"] == "paused":
        return
    limit = list((goal.get("watch") or {}).get("repos") or [])
    tracker = goal_tracker(hooks.tracker, goal)
    try:
        issues = await epics.without(await tracker.list_labeled(goal["label"], limit))
    except TrackerError as err:
        hooks.swept(goal["id"], [f"{goal['label']}: the issues with the label could not be read: {err}"])
        return
    problems: list[str] = []
    writable = _Writable(goal)
    changed = False
    for issue in issues:
        try:
            took = await _route(hooks, goal, issue, limit, writable)
        except (planning.PlanError, github_user.GitHubUserError, TrackerError) as err:
            problems.append(f"{issue.ref}: {err}")
            continue
        if took:
            changed = True
            # Its repos may have grown.
            goal = await asyncio.to_thread(_reload, goal)
    if changed:
        result = await hooks.sweep_one(goal)
        problems.extend(result.errors)
    if problems:
        hooks.swept(goal["id"], problems)
    elif changed:
        hooks.swept(goal["id"], [])


def _reload(goal: dict) -> dict:
    with db.session(autocommit=True) as conn:
        return store.get(conn, goal["id"])


async def _route(hooks: Hooks, goal: dict, issue: Issue, limit: list[str], writable: "_Writable") -> bool:
    """Route one issue by its link. Returns whether the goal took it in or took it up again, for a sweep."""
    how = await asyncio.to_thread(_how, goal["id"], issue.ref)
    if how == LEAVE:
        return False
    if how == REOPEN:
        return await asyncio.to_thread(_reopen, goal["id"], issue.ref)
    placed = await _place(goal, issue, limit, writable)
    if placed is None:
        return False
    if placed.held is None and not _has(goal["repos"], placed.repo):
        goal, _ = await asyncio.to_thread(hooks.change_with, goal["id"], "planner", repos=[*goal["repos"], placed.repo])
    repo = placed.repo if placed.held is None else goal_repos.item_repo(goal["repos"])
    added = await asyncio.to_thread(_add, goal["id"], issue.ref, repo, placed)
    if not added:
        return False
    hooks.events.emit(
        "issue_added", {"ref": issue.ref, "goal_id": goal["id"]}, actor="planner", tags={"goal_id": goal["id"]}
    )
    return True


def _how(goal_id: str, ref: str) -> str:
    """What the issue's link says to do with it, for this goal."""
    with db.session(autocommit=True) as conn:
        found = store.link(conn, ref)
        if found is None:
            return JOIN
        if found["goal_id"] == goal_id:
            # Dropped: a person removed it, or a plan left it out. It stays out while it is open and labeled.
            return REOPEN if found["state"] == "closed" and not found["dropped"] else LEAVE
        # Another goal's: it stays there while that goal is open and has not dropped it.
        return LEAVE if ref in store.holders(conn, [ref]) else JOIN


def _reopen(goal_id: str, ref: str) -> bool:
    with db.session(autocommit=True) as conn:
        return store.reopen_link(conn, goal_id, ref)


def _add(goal_id: str, ref: str, repo: str, placed: Placed) -> bool:
    with db.session(autocommit=True) as conn:
        added = store.add_refs(conn, goal_id, [(ref, repo)], picked=False)
        if not added:
            return False
        if placed.reason:
            store.set_link_repo_reason(conn, ref, placed.reason)
        if placed.held:
            store.set_link_held(conn, ref, placed.held, "no_repo")
        return True


def _has(repos: list[str], repo: str) -> bool:
    return repo.lower() in {name.lower() for name in repos}


class _Writable:
    """The repos the goal's owner can push to, read once for a goal's turn and only when an issue needs them."""

    def __init__(self, goal: dict) -> None:
        self.owner = owners.owner_of(goal)
        self._names: list[str] | None = None

    async def names(self) -> list[str]:
        if self._names is None:
            found = await reach.offered(self.owner)
            self._names = [str(r["name"]) for r in found.get("repos") or [] if r.get("access") == "write"]
        return self._names


def named_repo(issue: Issue) -> str:
    """The repo an issue names, by its `Repo:` line or a `repo:<name>` label; "" when it names none."""
    lines = jira.REPO_LINE.findall(issue.body or "")
    labels = [m[1] for label in issue.labels if (m := jira.REPO_LABEL.match(label))]
    return next(iter([*lines, *labels]), "")


def _matching(name: str, repos: list[str]) -> list[str]:
    """The repos a name stands for, by owner/name or by name alone."""
    wanted = name.lower()
    return [r for r in repos if wanted in (r.lower(), r.lower().split("/")[-1])]


async def _place(goal: dict, issue: Issue, limit: list[str], writable: _Writable) -> Placed | None:
    """The repo the issue's work is done in. None leaves it alone: it is in, or names, a repo outside the goal's
    limit."""
    scheme = issue.ref.partition(":")[0]
    if scheme in IN_THEIR_REPO and issue.repo:
        if limit and not _has(limit, issue.repo):
            return None
        # A GitHub issue is in a repo its owner's access reaches. Muxxy's own tracker holds every repo's issues.
        if scheme == own.SCHEME and not _has(await writable.names(), issue.repo):
            return None
        return Placed(issue.repo)
    pushable = await writable.names()
    if limit:
        pushable = [r for r in pushable if _has(limit, r)]
    named = named_repo(issue)
    if named:
        if limit and not _matching(named, limit):
            return None
        found = _matching(named, pushable)
        if len(found) == 1:
            return Placed(found[0])
        who = writable.owner or "the goal's owner"
        if found:
            return Placed("", held=f"it names the repo {named}, which fits more than one repo {who} can push to")
        return Placed("", held=f"it names the repo {named}, which {who} cannot push to")
    picked = await repo_pick.pick({**goal, "title": issue.title, "statement": issue.body}, "")
    for name, reason in picked.items():
        if _has(pushable, name):
            return Placed(name, reason=reason)
    return Placed("", held="it names no repo, and none of the repos its owner can push to was picked for it")
