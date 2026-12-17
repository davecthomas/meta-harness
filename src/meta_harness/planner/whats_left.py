"""What a goal leaves for later, gathered from Muxxy's own records with no model call
(docs/technical-design.md, "What's left").

A goal's next-steps read (next_steps.py) answers with two groups beside the planner's suggestions:

- Its follow-ups: each issue a merged pull request's review findings went on (follow_ups.py), filed for them or
  added to as a comment, from the goal's `follow_ups_filed` and `follow_ups_added` events. On any goal, running or
  ended, since no goal holds them. The event holds the issue's ref, the pull request and its number of findings.
  Its title, status and acceptance checks come from a tracker read: every issue is read together, and each read is
  kept for ISSUE_SECONDS, since a page reads again every few seconds while the planner writes suggestions. An issue
  the tracker does not answer for keeps what its events hold and says so (UNREAD).
- The issues it left: on an ended goal only, each issue it held open when it ended, with the reason Muxxy recorded
  (cancel_issues.left_issues, the list behind left-open too). A split issue whose parts run in its place is not one:
  its parts are listed in its place. A running goal still holds these, and a new goal could not take one in
  (store.add_refs). One a goal was started from is that goal's now, so it is drawn from its record
  (started_items.py).

Each item names the goal started from it, if one was (`goal`), and says whether a goal can be started from it and
why not (`startable`), and each left issue whether Close as not planned closes it. Decided here once, so no page
works either out, and the start (start_items.py) refuses an item by the same answer. Nothing here fails the read: an
event service or a task service that does not answer leaves what it would have told out, and says so.
"""

import asyncio
from collections.abc import Collection, Mapping
from typing import Any

from meta_harness import db, errors, kept, said, work
from meta_harness.events import pages
from meta_harness.planner import (
    cancel_issues,
    follow_ups,
    goal_moves,
    left_out,
    plans,
    refs as ref_rule,
    started_items,
    store,
)
from meta_harness.planner.started_items import Item, Started
from meta_harness.planner.sweep import goal_tracker
from meta_harness.trackers.base import Issue, read_each

# The events that name each issue a goal's review findings went on after a merge.
RECORDED = f"{follow_ups.FILED},{follow_ups.ADDED}"
# How long one follow-up's tracker read is kept: a page reads every few seconds while suggestions are written.
ISSUE_SECONDS = 60.0
_issues = kept.Answers()

# Why an item has no start button, for the page to say in its place.
STARTED = "A goal was already started from it. Follow its work there."
CLOSED = "It's closed in the tracker. Reopen it there to work on it again."
HELD = "An open goal has it already. Follow its work there."
HELD_BY_ANOTHER = "Another person's goal has it already. You can start a goal from it once that goal ends."
PULL_OPEN = (
    "Its pull request is still open, so a new goal would take over this goal's task. Merge or close the pull "
    "request first."
)
TASKS_UNREAD = "Muxxy couldn't read this goal's tasks to check for an open pull request. Reload the page to try again."
# The group a left issue came from, for the page to tell apart.
HELD_OPEN = "held_open"
LEFT_OUT = "left_out"
# What an item or the read could not show, and what to do.
UNREAD = (
    "Muxxy couldn't read this issue in its tracker, so its title, status and checks are missing. Reload the page "
    "to try again."
)
# Why no goal can start from an issue its tracker did not answer for, after "no goal can be started from ...".
ISSUE_UNREAD = "Muxxy couldn't read it in its tracker just now. Try again in a minute."
FOLLOW_UPS_UNREAD = "Muxxy couldn't read this goal's follow-ups just now. Reload the page to try again."


def startable(
    closed: bool = False,
    held_by: dict | None = None,
    pull_open: bool | None = False,
    started: bool = False,
    refused: str = "",
    unread: bool = False,
    waits_on: Collection[str] = (),
) -> dict[str, Any]:
    """Whether a goal can be started from an item, and why not: one was started from it already; its issue is
    closed; an open goal holds it (held_by, as store.holding names that goal); its task's pull request may still be
    open (cancel_issues.pull_open, None when the tasks could not be read), so a new goal would take over the old
    goal's task; it cannot be one of the goal's issues (refused, the ref rule's reason: refs.py); or its tracker did
    not answer for it (unread). Such an issue may be closed or gone, and a goal of it alone would stop with nothing
    to plan. waits_on: the issues it waits on that are still open: a goal can start once they are done."""
    if started:
        why = STARTED
    elif closed:
        why = CLOSED
    elif held_by:
        why = HELD if held_by["id"] else HELD_BY_ANOTHER
    elif pull_open:
        why = PULL_OPEN
    elif pull_open is None:
        why = TASKS_UNREAD
    elif waits_on:
        why = waiting(list(waits_on))
    elif refused:
        why = f"It {refused}. Start a goal for it from New goal."
    elif unread:
        why = ISSUE_UNREAD
    else:
        why = ""
    return {"can_start": not why, "why_not": why}


def waiting(refs: list[str]) -> str:
    """Why an issue has no start while the issues it waits on are open."""
    if len(refs) == 1:
        return f"It waits on {refs[0]}. A goal can start once that issue is done."
    return f"It waits on {', '.join(refs[:-1])} and {refs[-1]}. A goal can start once those issues are done."


def recorded(found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry for each follow-up issue, in the order first recorded: its ref, each pull request whose findings
    went on it with how many (as first recorded), and the goal's issues those pull requests closed."""
    by_ref: dict[str, dict[str, Any]] = {}
    for event in sorted(found, key=lambda e: e["position"]):
        payload = event.get("payload") or {}
        ref = str(payload.get("ref") or "")
        if not ref:
            continue
        entry = by_ref.setdefault(ref, {"ref": ref, "pull_requests": [], "from_refs": []})
        url = str(payload.get("pr_url") or "")
        if url and url not in [pull["url"] for pull in entry["pull_requests"]]:
            entry["pull_requests"].append({"url": url, "findings": int(payload.get("findings") or 0)})
        if (from_ref := payload.get("from_ref")) and from_ref not in entry["from_refs"]:
            entry["from_refs"].append(from_ref)
    return list(by_ref.values())


async def _read(tracker: Any, refs: list[str], now: bool) -> dict[str, Issue | str]:
    """Each follow-up as its tracker has it, read together and kept for ISSUE_SECONDS for whoever may see it. now:
    read again though one is kept."""
    seen = work.current()
    who = kept.audience(seen.is_admin, seen.for_user or "")

    async def read(ref: str) -> Issue:
        async def build() -> tuple[Issue, bool]:
            return await tracker.read(ref), True

        return await _issues.answer_async(("follow-up", ref), who, build, seconds=ISSUE_SECONDS, renew=now)

    return await read_each(read, refs)


def _known(goal_id: str, refs: list[str]) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    """The repo of each of the goal's issues, and the open goal that holds each of these follow-ups, whoever owns
    that goal: the look store.add_refs takes an issue by."""
    with db.session(autocommit=True) as conn:
        repos = {link["ref"]: link["repo"] for link in store.links(conn, goal_id) if link.get("repo")}
        return repos, store.holding(conn, refs)


def _held(refs: list[str]) -> dict[str, dict[str, str]]:
    """The open goal that holds each of these issues, whoever owns it."""
    with db.session(autocommit=True) as conn:
        return store.holding(conn, refs)


def _not_the_goals(goal: dict, tracker: Any, refs: list[str]) -> dict[str, str]:
    """Why each of these issues cannot be one of a goal's with this goal's tracker and repos, "" for one that can:
    the rule the new goal's save asks (refs.py), with the tracker the goal's issues are read from."""
    answers = ref_rule.answers(
        refs, goal["repos"], tracker, lambda *_: goal_tracker(tracker, goal), goal.get("tracker") or "github"
    )
    return {ref: answer.refused for ref, answer in answers.items()}


def _follow_up(
    entry: dict[str, Any],
    issue: Issue | str,
    repos: dict[str, str],
    holder: dict[str, str] | None,
    begun: Started | None,
    refused: str,
) -> dict[str, Any]:
    """One follow-up as the read serves it. Its repos are those Muxxy filed it in, the repos of the goal's issues
    its pull requests closed; the tracker's, when those are not on record."""
    if isinstance(issue, Issue):
        closed: bool | None = issue.state == "closed"
        shown = {"title": issue.title, "status": issue.status, "closed": closed, "checks": list(issue.checks)}
        own, unread = [issue.repo] if issue.repo else [], ""
    else:
        closed, shown, own, unread = None, {"title": "", "status": "", "closed": None, "checks": []}, [], UNREAD
    filed_in = list(dict.fromkeys(repos[ref] for ref in entry["from_refs"] if ref in repos))
    return {
        "ref": entry["ref"],
        **shown,
        "pull_requests": entry["pull_requests"],
        "repos": filed_in or own,
        # Another person's goal is not named to whoever is asking: `why_not` says whose it is.
        "held_by": holder if holder and holder["id"] else None,
        **startable(
            closed=bool(closed), held_by=holder, started=begun is not None, refused=refused, unread=bool(unread)
        ),
        "goal": begun.goal if begun else None,
        "unread": unread,
    }


async def follow_ups_of(
    goal: dict, tracker: Any, events: Any, begun: Mapping[str, Started], only: Collection[str] | None = None
) -> tuple[list[dict[str, Any]], str]:
    """The goal's follow-ups, oldest first, and why the list may be missing some ("" when it is whole). begun: the
    goal's started items. only: just these, read from the tracker now."""
    try:
        found = await asyncio.to_thread(pages.every, events.read, goal_id=goal["id"], event_type=RECORDED)
    except errors.OutsideError:
        # The event client has logged the failure already, after its own tries.
        return [], FOLLOW_UPS_UNREAD
    entries = [entry for entry in recorded(found) if only is None or entry["ref"] in only]
    if not entries:
        return [], ""
    refs = [entry["ref"] for entry in entries]
    issues, (repos, holders), refused = await asyncio.gather(
        _read(tracker, refs, only is not None),
        asyncio.to_thread(_known, goal["id"], refs),
        asyncio.to_thread(_not_the_goals, goal, tracker, refs),
    )
    return [
        _follow_up(entry, issues[ref], repos, holders.get(ref), begun.get(ref), refused[ref])
        for entry in entries
        if (ref := entry["ref"])
    ], ""


def left_item(entry: dict[str, Any]) -> Item:
    """A left issue, as the read serves it, as the item a goal is started from."""
    raw = {"raw": entry["why"]["raw"]} if entry["why"]["raw"] else {}
    return Item(started_items.LEFT, entry["ref"], entry["title"], entry["why"]["text"], raw)


def _plan_left_out(goal_id: str) -> list[left_out.LeftOut]:
    """The issues the goal's latest plan left out, when that plan was approved."""
    with db.session(autocommit=True) as conn:
        plan = plans.latest(conn, goal_id)
        approved = conn.execute("SELECT plan_approved_at FROM planner.goal WHERE id = %s", (goal_id,)).fetchone()
    return left_out.of_plan(plan) if plan and approved and approved[0] else []


def _dropped(
    out: list[left_out.LeftOut],
    begun: Mapping[str, Started],
    refused: dict[str, str],
    now: dict[str, Issue | str],
    waited: dict[str, Issue | str],
    holders: dict[str, dict[str, str]],
) -> list[dict[str, Any]]:
    """Each issue the plan left out, as a left issue: the plan's reason, what it waits on and whether a goal can
    start from it. An open issue it waits on stops the start."""
    found = []
    for item in out:
        ref = item.ref
        read = now.get(ref)
        # An issue that was asked for and has no state did not answer.
        state = (read.state if isinstance(read, Issue) else "") if ref in now else None
        open_waits = [w for w in item.waits_on if isinstance(i := waited.get(w), Issue) and i.state != "closed"]
        unread_wait = any(not isinstance(waited.get(w), Issue) for w in item.waits_on)
        found.append(
            {
                "ref": ref,
                "title": item.title,
                "why": said.fixed(item.reason or "The goal's plan left it out."),
                "suggested": None,
                "waits_on": item.waits_on,
                **startable(
                    closed=state == "closed",
                    held_by=holders.get(ref),
                    started=ref in begun,
                    refused=refused[ref],
                    unread=state == "" or unread_wait,
                    waits_on=open_waits,
                ),
                "can_close": False,
                "group": LEFT_OUT,
                "goal": begun[ref].goal if ref in begun else None,
            }
        )
    return found


def drawn(begun: Started) -> dict[str, Any]:
    """A left issue a goal was started from, from its record: it is the started goal's issue now, and the goal that
    left it holds it no more."""
    item = begun.item
    return {
        "ref": item.key,
        "title": item.title,
        "why": said.fixed(item.reason, item.shown.get("raw")),
        "suggested": None,
        **startable(started=True),
        "can_close": False,
        "goal": begun.goal,
    }


async def left_of(
    goal: dict, tracker: Any, tasks: Any, begun: Mapping[str, Started], only: Collection[str] | None = None
) -> list[dict[str, Any]]:
    """The issues the ended goal left open, each with whether a goal can be started from it (`startable`) and
    whether Close as not planned closes it (`can_close`), then those a goal was started from. [] for a goal that has
    not ended: its issues are still its own. begun: the goal's started items. only: the issues a start asks for,
    each read from its tracker now, since the goal's record can be an hour behind it."""
    if goal["status"] not in goal_moves.ENDED:
        return []
    try:
        left: list[str] | None = await cancel_issues.with_open_pull_request(goal["id"], tasks)
    except errors.OutsideError:
        # The task client has logged the failure already. Each issue with a task then says it could not tell.
        left = None
    # A split issue whose parts run in its place is left out: its parts are listed in its place, as the Board draws
    # them (`card`, board.counts). A goal started from it would take on its whole work again, beside its parts.
    found = [item for item in await cancel_issues.left_issues(goal, goal_tracker(tracker, goal), left) if item["card"]]
    # The issues the plan left out are dropped from the goal, so they are in no list above.
    out = [
        item
        for item in await asyncio.to_thread(_plan_left_out, goal["id"])
        if item.ref not in {i["ref"] for i in found}
    ]
    out_refs = [item.ref for item in out]
    waits = list(dict.fromkeys(ref for item in out for ref in item.waits_on))
    refused, now, waited, holders = await asyncio.gather(
        asyncio.to_thread(_not_the_goals, goal, tracker, [*(item["ref"] for item in found), *out_refs]),
        _read(tracker, [ref for ref in [*(item["ref"] for item in found), *out_refs] if ref in (only or ())], True),
        _read(tracker, waits, only is not None),
        asyncio.to_thread(_held, out_refs),
    )
    # An issue that was asked for and has no state did not answer.
    states = {ref: issue.state if isinstance(issue, Issue) else "" for ref, issue in now.items()}
    held = [
        {
            **{key: item[key] for key in cancel_issues.LISTED},
            **startable(
                closed=states.get(item["ref"]) == "closed",
                pull_open=item["pull_open"],
                started=item["ref"] in begun,
                refused=refused[item["ref"]],
                unread=states.get(item["ref"]) == "",
            ),
            "can_close": item["closes"],
            "group": HELD_OPEN,
            "goal": begun[item["ref"]].goal if item["ref"] in begun else None,
        }
        for item in found
    ]
    held += _dropped(out, begun, refused, now, waited, holders)
    still = {item["ref"] for item in held}
    return held + [drawn(one) for ref, one in begun.items() if one.item.kind == started_items.LEFT and ref not in still]


async def of_goal(
    goal: dict,
    tracker: Any,
    tasks: Any,
    events: Any,
    begun: Mapping[str, Started],
    only: Collection[str] | None = None,
) -> dict[str, Any]:
    """The goal's follow-ups and, on an ended goal, the issues it left, as the next-steps read adds them. `unread`
    says why the follow-ups may be missing some, and what to do. begun: the goal's started items. only: the
    issues a start asks for, each read from its tracker now (follow_ups_of, left_of)."""
    (follow, unread), left = await asyncio.gather(
        follow_ups_of(goal, tracker, events, begun, only), left_of(goal, tracker, tasks, begun, only)
    )
    # A follow-up the goal took in and left is in both groups, and what stops one stops the other.
    stopped = {item["ref"]: item["why_not"] for item in left if not item["can_start"]}
    for item in follow:
        if item["can_start"] and item["ref"] in stopped:
            item.update(can_start=False, why_not=stopped[item["ref"]])
    return {"follow_ups": follow, "left": left, "unread": unread}
