# Created by the meta-harness in run t-343872899a1c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The label watch (docs/technical-design.md, "The label watch"): the one reader of a watching goal's label.

A repeating pass of the planner, every How often label-watching goals look for new issues on the Advanced settings
(`label_watch_seconds`, whose default is MH_LABEL_WATCH_SECONDS, else 300), read before each wait. The pass always
runs: at 0 a turn looks at no goal and the pass waits a minute, so a value saved later starts the looks within 60
seconds, with no restart. Each turn takes the goals that watch and have not stopped, oldest watch first, and looks
at each (`look`), as that goal's work and in a part of its own so one goal's failure never stops the next. The planner service also looks at one goal at once: when it starts
watching, when its watch is turned on again, when it resumes, and when its owner presses Check for new issues
now. A goal is looked at by one look at a time. A look:

1. reads the open issues with the goal's label (`Tracker.list_labeled`), unless the goal is paused;
2. routes each by its link: no link, or a link to a goal that has ended, joins this goal; a link to another
   open goal stays there; this goal's dropped link stays out and never goes through `store.add_refs`, which
   would clear a plan's decision; this goal's closed link goes back to open, to be planned again, and one held
   for its repo stays held (store.reopen_link); this goal's open link that is held for its repo (`no_repo`) is
   placed again when the issue now names a repo, or when the planner picked a repo for it that was never used;
3. gives it a repo: an issue of GitHub or Muxxy's own tracker is in its own repo; any other names it (a
   `Repo:` line or a `repo:<name>` label) among the repos its owner can push to (the registered ones for a goal
   the system owns, which works as the GitHub App), or goes to `repo_pick.place`, whose one repo and reason are
   kept on the link; with no pick, or a repo the owner cannot push to, it joins held (`no_repo`); one naming a
   repo outside the goal's limit is left alone;
4. adds it: a new repo joins the goal's `repos` (a `goal_changed` event), the issue joins through
   `store.add_refs` with an `issue_added` event, and the goal is swept at once. The sweep works in the repo
   the link holds (sweep._take_in_added).

A look that reads the label records when, as `read_at` in the goal's `watch`. A read that still fails after the transport's retries goes into the goal's errors under the watch's own name
(SOURCE, service.swept), beside the sweep's, so neither clears or keeps the other's. Nobody is asked, and the next
turn reads again. The next read that succeeds replaces them, and a goal the watch no longer reads loses them at
the next turn.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from dataclasses import dataclass, field
from typing import Any

from meta_harness import db, github_user, goal_repos, owners, passes, said, work
from meta_harness.events.client import Events
from meta_harness.health import dispatch
from meta_harness.planner import epics, goal_types, link_changes, muxxy_devs, planning, reach, repo_pick, store, watch
from meta_harness.planner import repos as registered
from meta_harness.planner.sweep import SweepResult, goal_tracker
from meta_harness.planner.tracker import Issue, Tracker
from meta_harness.trackers import jira, own
from meta_harness.trackers import registry as tracker_registry
from meta_harness.trackers.base import TrackerError

log = logging.getLogger("meta_harness.planner")

JOIN, REOPEN, PLACE, LEAVE = "join", "reopen", "place", "leave"
# The name of the pass that looks at one goal behind a request (passes.once).
ONE_GOAL = "label watch of one goal"
# The name the watch's errors are kept under on a goal, beside the sweep's (service.swept).
SOURCE = "label watch"


# How long the pass waits while the watch is off, before it reads the setting again.
OFF_SECONDS = 60.0


def every_seconds() -> float:
    """How often the watch looks: How often label-watching goals look for new issues, on the Advanced settings, read
    now. 0 turns every watch off."""
    from meta_harness.config import advanced

    return float(advanced.value("label_watch_seconds"))


def pace() -> float:
    """How long the pass waits before its next turn: every_seconds, or OFF_SECONDS while the watch is off, so a value
    saved after 0 starts the looks within a minute."""
    return every_seconds() or OFF_SECONDS


@dataclass
class Hooks:
    """What the planner service gives the pass: its tracker and events, and the service's own ways to change a
    goal, sweep one, keep what a look could not do (swept(goal_id, errors, source=SOURCE)) and drop it for every
    goal outside the ones the watch reads (read_only)."""

    tracker: Tracker
    events: Events
    change_with: Callable[..., tuple[dict, dict]]
    sweep_one: Callable[[dict], Awaitable[SweepResult]]
    swept: Callable[..., None]
    read_only: Callable[[set[str]], None]
    # The goals a look is at work on now: a goal is looked at by one look at a time.
    looking: set[str] = field(default_factory=set)


@dataclass
class Placed:
    """Where an issue goes: its repo, why it was picked when the planner picked it, and why it is held (None
    when it is not), with the repo its work is in when the goal cannot add that one."""

    repo: str
    reason: str | None = None
    held: str | None = None
    apart: str | None = None


@dataclass
class Looked:
    """What one look did: the sweep that followed when the goal took an issue in or gave one its repo (None
    when it did neither), and what the look itself could not do."""

    swept: SweepResult | None = None
    problems: list[str] = field(default_factory=list)


async def turn(hooks: Hooks) -> None:
    """One turn of the pass: nothing while the watch is off (every_seconds is 0), else each goal that watches
    (looks)."""
    if not await asyncio.to_thread(every_seconds):
        return
    await looks(hooks)


async def looks(hooks: Hooks) -> None:
    """Each goal that watches, oldest watch first, in a part of its own. A goal it no longer reads loses what an
    earlier look could not do, since no look will replace it."""
    goals = await asyncio.to_thread(_watching)
    hooks.read_only({goal["id"] for goal in goals if reads(goal)})
    for goal in goals:
        await passes.part(f"label watch of goal {goal['id']}", lambda goal=goal: look(hooks, goal))


def _watching() -> list[dict]:
    with db.session(autocommit=True) as conn:
        return store.watching_goals(conn)


def reads(goal: dict) -> bool:
    """Whether the watch reads the goal's label: it watches, and it is open and not paused."""
    return watch.watching(goal) and goal["status"] != "paused" and goal["status"] in store.OPEN_GOAL_STATUSES


async def look(hooks: Hooks, goal: dict) -> Looked:
    """One look at one goal's label, as that goal's work: its keys pay for the model calls, its operator's
    access reads GitHub. A goal the watch does not read is not looked at, and nor is one another look is at
    work on: that look is the look."""
    if not reads(goal):
        return Looked()
    if goal["id"] in hooks.looking:
        return Looked()
    hooks.looking.add(goal["id"])
    try:
        with work.Work.for_goal(goal).run():
            return await _watch_goal(hooks, goal)
    finally:
        hooks.looking.discard(goal["id"])


async def _watch_goal(hooks: Hooks, goal: dict) -> Looked:
    limit = list((goal.get("watch") or {}).get("repos") or [])
    listed = limit
    if not limit and not work.current().acts_as and muxxy_devs.works_on_muxxy(goal):
        # A Muxxy dev's goal on Muxxy's own repo acts as the GitHub App, which has no account to search as, so its
        # repos are listed one by one. It gains no other (muxxy_devs.why_not_together).
        if await asyncio.to_thread(muxxy_devs.bound, owners.owner_of(goal)):
            listed = list(goal["repos"])
    tracker = goal_tracker(hooks.tracker, goal)
    try:
        issues = await epics.without(await tracker.list_labeled(goal["label"], listed))
    except TrackerError as err:
        problem = f"{goal['label']}: the issues with the label could not be read: {err}"
        hooks.swept(goal["id"], [problem], source=SOURCE)
        return Looked(problems=[problem])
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
    first = await asyncio.to_thread(_read, goal["id"])
    if first is not None:
        # Tells an open goal page that the first look ended, so it stops saying it is reading.
        hooks.events.emit(
            "goal_changed",
            {"goal_id": goal["id"], "changes": {"watch": {"read_at": first}}},
            actor="planner",
            tags={"goal_id": goal["id"]},
        )
    result = await hooks.sweep_one(goal) if changed else None
    # The read succeeded, so this replaces what an earlier look could not do, even with nothing to take in.
    hooks.swept(goal["id"], [*problems, *(result.errors if result is not None else [])], source=SOURCE)
    return Looked(result, problems)


def _read(goal_id: str) -> str | None:
    """Record that a look read the label, as `read_at` in the goal's watch, so its page stops saying it is reading.
    One UPDATE merges the key into the stored JSON, so a Stop watching saved at the same time is kept. Returns
    the time when this look set it for the first time, else None."""
    when = datetime.now(UTC).isoformat()
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "WITH old AS (SELECT id, watch->>'read_at' AS before FROM planner.goal WHERE id = %s FOR UPDATE) "
            "UPDATE planner.goal g SET watch = g.watch || jsonb_build_object('read_at', %s::text) "
            "FROM old WHERE g.id = old.id AND g.watch IS NOT NULL RETURNING old.before",
            (goal_id, when),
        ).fetchone()
    return when if row is not None and not row[0] else None


def _reload(goal: dict) -> dict:
    with db.session(autocommit=True) as conn:
        return store.get(conn, goal["id"])


async def _route(hooks: Hooks, goal: dict, issue: Issue, limit: list[str], writable: "_Writable") -> bool:
    """Route one issue by its link. Returns whether the goal took it in, took it up again or gave it its repo,
    for a sweep."""
    how = await asyncio.to_thread(_how, goal, issue)
    if how == LEAVE:
        return False
    if how == REOPEN:
        return await asyncio.to_thread(_reopen, hooks.events, goal["id"], issue.ref)
    placed = await _place(goal, issue, limit, writable, again=how == PLACE)
    if placed is None:
        return False
    if placed.held is None and await asyncio.to_thread(muxxy_devs.apart, goal, placed.repo):
        placed = Placed("", held=said.held_text(store.NO_REPO, repo=placed.repo), apart=placed.repo)
    if placed.held is None and not _has(goal["repos"], placed.repo):
        try:
            goal, _ = await asyncio.to_thread(
                hooks.change_with, goal["id"], "planner", repos=[*goal["repos"], placed.repo]
            )
        except store.GoalError as err:
            # A repo this goal may not work in, such as Muxxy's own for a goal no Muxxy dev owns
            # (muxxy_devs.may_hold): the issue waits, held with why, in the goal's first repo.
            placed = Placed(goal_repos.item_repo(goal["repos"]), held=str(err))
    repo = placed.repo if placed.held is None else goal_repos.item_repo(goal["repos"])
    if how == PLACE:
        return await asyncio.to_thread(_place_again, hooks.events, goal["id"], issue.ref, repo, placed)
    return await asyncio.to_thread(_add, hooks.events, goal["id"], issue.ref, repo, placed)


def _how(goal: dict, issue: Issue) -> str:
    """What the issue's link says to do with it, for this goal."""
    goal_id, ref = goal["id"], issue.ref
    with db.session(autocommit=True) as conn:
        if goal_types.is_self_healing(goal) and not dispatch.permitted(conn, ref):
            return LEAVE
        found = store.link(conn, ref)
        if found is None:
            return JOIN
        if found["goal_id"] == goal_id:
            # Dropped: a person removed it, or a plan left it out. It stays out while it is open and labeled.
            if found["dropped"]:
                return LEAVE
            if found["state"] == "closed":
                return REOPEN
            return PLACE if _placed_again(found, issue, goal) else LEAVE
        # Another goal's: it stays there while that goal is open and has not dropped it.
        return LEAVE if ref in store.holders(conn, [ref]) else JOIN


def _placed_again(link: dict[str, Any], issue: Issue, goal: dict) -> bool:
    """Whether an issue the goal holds for its repo is placed again: only with something new to go on. Either
    the issue now names a repo, or the planner picked a repo for it that was never used, as the sweep once held
    every picked issue of a goal with two repos, or the goal works in one repo, where it goes once its owner can
    push there (VL-16462). One with none of these waits for its text to name a repo, and no model is asked about it
    turn after turn (`_place` asks none when it places an issue again)."""
    waits = link["state"] == "open" and not link["task_id"] and link.get("held_kind") == store.NO_REPO
    return waits and bool(link.get("repo_reason") or named_repo(issue) or len(goal.get("repos") or []) == 1)


def _reopen(events: Any, goal_id: str, ref: str) -> bool:
    changed: list[link_changes.Change] = []
    with db.session() as conn, conn.transaction():
        if goal_types.is_self_healing(store.get(conn, goal_id)) and not dispatch.permitted(conn, ref):
            return False
        reopened = store.reopen_link(conn, goal_id, ref, changed)
    link_changes.record(events, changed, "planner")
    return reopened


def _add(events: Any, goal_id: str, ref: str, repo: str, placed: Placed) -> bool:
    """Take the issue in, held when it has no repo. Returns whether the goal holds it now and did not before."""
    changed: list[link_changes.Change] = []
    with db.session() as conn, conn.transaction():
        if goal_types.is_self_healing(store.get(conn, goal_id)) and not dispatch.permitted(conn, ref):
            return False
        added = store.add_refs(conn, goal_id, [(ref, repo)], picked=False, changed=changed)
        if added and placed.reason:
            store.set_link_repo_reason(conn, ref, placed.reason)
        if added and placed.held:
            store.set_link_held(conn, ref, placed.held, store.NO_REPO, repo=placed.apart, changed=changed)
    link_changes.record(events, changed, "planner")
    return bool(added)


def _place_again(events: Any, goal_id: str, ref: str, repo: str, placed: Placed) -> bool:
    """Give an issue the goal holds for its repo the repo it was placed in now, and let it go on. One that
    still has none keeps its hold, with why, and loses the pick that was not used. Returns whether it has a
    repo now."""
    changed: list[link_changes.Change] = []
    with db.session() as conn, conn.transaction():
        if goal_types.is_self_healing(store.get(conn, goal_id)) and not dispatch.permitted(conn, ref):
            return False
        if placed.held:
            store.set_link_repo_reason(conn, ref, None)
            store.set_link_held(conn, ref, placed.held, store.NO_REPO, repo=placed.apart, changed=changed)
            has_one = False
        else:
            has_one = store.place_link(conn, goal_id, ref, repo, placed.reason, changed)
    link_changes.record(events, changed, "planner")
    return has_one


def _has(repos: list[str], repo: str) -> bool:
    return repo.lower() in {name.lower() for name in repos}


class _Writable:
    """The repos the goal's owner can push to, read once for a goal's turn and only when an issue needs them."""

    def __init__(self, goal: dict) -> None:
        self.owner = owners.owner_of(goal)
        self._repos: list[dict[str, Any]] | None = None

    async def repos(self) -> list[dict[str, Any]]:
        """Each with what the code host says of it: its name, description, language and last push. A goal owned by
        the system, the Self-healing system, works as the GitHub App, in the registered repos: no person's
        connection reads them."""
        if self._repos is None:
            if owners.is_system(self.owner):
                self._repos = [{"name": repo.name, "access": "write"} for repo in registered.registry().values()]
                return self._repos
            found = await reach.offered(self.owner)
            self._repos = [r for r in found.get("repos") or [] if r.get("access") == "write"]
        return self._repos

    async def names(self) -> list[str]:
        return [str(r["name"]) for r in await self.repos()]


def named_repo(issue: Issue) -> str:
    """The first repo an issue names, by its `Repo:` line or a `repo:<name>` label (jira.repos_named); "" when it
    names none. The watch checks it against the repos the owner can push to, not the goal's."""
    return next(iter(jira.repos_named(issue.body, issue.labels)), "")


async def _place(goal: dict, issue: Issue, limit: list[str], writable: _Writable, again: bool = False) -> Placed | None:
    """The repo the issue's work is done in. None leaves it alone: it is in, or names, a repo outside the goal's
    limit. again: the issue was held for its repo and is placed again, so the model is not asked a second time
    about a goal that works in one repo."""
    scheme = issue.ref.partition(":")[0]
    # An issue in a code repo already, as a GitHub issue is: its `repo` is where its work is done.
    if not tracker_registry.repo_from_goal(issue.ref) and issue.repo:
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
        if limit and not jira.repos_matching(named, limit):
            return None
        found = jira.repos_matching(named, pushable)
        if len(found) == 1:
            return Placed(found[0])
        who = writable.owner or "the goal's owner"
        if found:
            return Placed("", held=f"it names the repo {named}, which fits more than one repo {who} can push to")
        return Placed("", held=f"it names the repo {named}, which {who} cannot push to")
    # A watch limited to one repo leaves nothing to pick: an issue that names none works there.
    if len(limit) == 1 and pushable:
        return Placed(pushable[0])
    # A goal that works in one repo its owner can push to: an issue that names none works there, as jira.repo_for
    # gives a goal with one repo, when the model picks no other repo for it.
    works_in = [str(name) for name in goal.get("repos") or []]
    one = next((r for r in pushable if len(works_in) == 1 and r.lower() == works_in[0].lower()), "")
    held = "it names no repo, and none of the repos its owner can push to was picked for it"
    if again and len(works_in) == 1:
        return Placed(one) if one else Placed("", held=held)
    # A repo the goal cannot add beside the ones it works in is not offered, so no pick is paid for and then refused.
    fits = await asyncio.to_thread(muxxy_devs.fitting, owners.owner_of(goal), pushable, works_in)
    picked = await repo_pick.place(goal, issue, [r for r in await writable.repos() if _has(fits, str(r["name"]))])
    if picked is not None:
        return Placed(picked[0], reason=picked[1])
    return Placed(one) if one else Placed("", held=held)
