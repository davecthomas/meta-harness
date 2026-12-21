"""The issues outside a plan that its tasks wait on: Muxxy works each one out before it asks anyone.

A task waits on an issue when the plan says so (a new task's or a kept issue's `depends_on`), or when a kept issue's
own text names it on a `Depends on:` line, which the sweep reads too (`plans.outside_waits`). `where` is the one
place that says where such an issue stands:

- done: it is closed, or the plan leaves it out as done already. The wait is dropped.
- here: it is in this goal, or has the goal's label. The tasks wait for it, and nobody is asked.
- elsewhere: another open goal has it. The tasks wait for it, and the plan's page says which goal.
- unread: its tracker could not be read. The tasks wait for it, nobody is asked, and Muxxy looks again.
- ask: it is open and in no goal. A yolo goal takes it in itself (`Waits.add_itself`). Any other goal asks its
  owner, who adds it to the goal or starts the tasks without it.

`Waits.look` works a plan's waits out when the plan is saved, and again on the planner's pass while the plan waits
for its owner, so a question answers itself once a person closes the issue or labels it. It reads a tracker only for
a wait that may have changed (`_due`), and no read of a page looks. What it finds is kept on the plan's own version
(`plans.settle_waits`): a wait is no new plan, so no planning run starts and no review is owed again.

An issue a person starts the tasks without stays on the plan as `starts_without`. Approving the plan writes it on each
issue the plan runs, since that issue's own text may still name the wait, and the sweep leaves it out (`store.waits_of`).
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from meta_harness import db, errors
from meta_harness.events.client import Events
from meta_harness.planner import epics, planning, plans, refs, review_run, store, take_back, yolo
from meta_harness.planner.tracker import Issue
from meta_harness.trackers.base import TrackerError

log = logging.getLogger(__name__)

# Where an issue outside the plan stands for the tasks that wait on it.
DONE, HERE, ELSEWHERE, UNREAD, ASK = "done", "here", "elsewhere", "unread", "ask"

# How long what a tracker said of an issue stands before Muxxy reads it again: a question answers itself this soon
# after a person labels the issue or closes it, and the planner's pass, every few seconds, reads no tracker for it.
LOOK_AGAIN = timedelta(minutes=2)
# The most issues Muxxy adds to a goal by itself over one version of its plan. The next one is its owner's to decide,
# so a long chain of issues that wait on each other never comes into a goal unasked.
MOST_ADDED = 10
# The yolo step that adds an issue, by the issue: planner.yolo_step holds one row for each on a version.
ADDS = "add_issue:"

# The rule for whether an issue can be one of the goal's (planner/refs.py): (goal, refs) to an answer for each ref.
Rule = Callable[[dict[str, Any], list[str]], dict[str, refs.Answer]]


@dataclass(frozen=True)
class Known:
    """What the planner's own records say of one issue a plan waits on, before any tracker is read. ref: as the goal
    would hold it. cannot: why it can never be added to the goal, after its name."""

    ref: str
    repo: str = ""
    closed: bool = False
    here: bool = False
    elsewhere: bool = False
    removed: bool = False
    left_out: str | None = None
    cannot: str = ""


def _known(conn: psycopg.Connection, goal: dict, plan: dict, waits: list[str], rule: Rule) -> dict[str, Known]:
    """The records of each issue the plan waits on, by its ref in the plan."""
    answers = rule(goal, waits)
    held = [answers[ref].ref for ref in waits]
    others = store.holding(conn, held)
    removed = store.dropped_refs(conn, goal["id"])
    made = epics.among(held)
    left = {i["ref"]: plans.kind_of(i) for i in plan["items"] if i["decision"] == plans.LEAVE_OUT}
    with db.step_as(conn, store.HOLDS):
        # Whichever goal has the issue: only whether it closed is read of another's, as the sweep reads it.
        links = {ref: store.link(conn, ref) for ref in held}
    found = {}
    for ref in waits:
        answer = answers[ref]
        link = links[answer.ref] or {}
        here = bool(link) and link["goal_id"] == goal["id"] and not link["dropped"]
        found[ref] = Known(
            answer.ref,
            repo=answer.repo,
            closed=link.get("state") == "closed",
            here=here,
            elsewhere=not here and answer.ref in others,
            removed=answer.ref in removed,
            left_out=left.get(ref),
            cannot="is an epic, and no goal works on an epic itself" if answer.ref in made else answer.refused,
        )
    return found


def _wait(ref: str, state: str, issue: Issue | None = None, title: str = "", **more: Any) -> dict[str, Any]:
    """One wait as the plan keeps it."""
    return {
        "ref": ref,
        "state": state,
        "title": issue.title if issue else title,
        **{k: v for k, v in more.items() if v},
    }


async def where(goal: dict, ref: str, known: Known, tracker: Any, before: dict | None = None) -> dict[str, Any]:
    """Where one issue a plan waits on stands, as the plan keeps it: the one place that says so. Its tracker is read
    only when the planner's own records do not settle it. before: what the plan said of it, for its title and for a
    failure that is logged once.

    An issue the plan itself leaves out is done when the plan says so, and is else asked about: nothing in the goal
    does it, and adding it would undo the plan's decision."""
    title = str((before or {}).get("title") or "")
    if known.closed or known.left_out == plans.ALREADY_DONE:
        return _wait(ref, DONE, title=title)
    if known.left_out is not None:
        return _wait(ref, ASK, title=title, cannot="is an issue this plan leaves out")
    if known.here:
        return _wait(ref, HERE, title=title)
    try:
        issue = await tracker.read(known.ref)
    except (TrackerError, ValueError) as err:
        if known.elsewhere:
            return _wait(ref, ELSEWHERE, title=title)
        if (before or {}).get("state") != UNREAD:
            log.warning(
                "goal %s: %s, which its plan waits on, could not be read, so its tasks wait for it: %s",
                goal["id"],
                ref,
                err,
                extra={"problem": "outside"},
            )
        return _wait(ref, UNREAD, title=title)
    if issue.state != "open":
        return _wait(ref, DONE, issue)
    if known.elsewhere:
        return _wait(ref, ELSEWHERE, issue)
    if goal.get("label") in issue.labels and not known.removed and not known.cannot:
        return _wait(ref, HERE, issue)
    failed = (before or {}).get("failed")
    return _wait(ref, ASK, issue, removed=known.removed, cannot=known.cannot, failed=failed)


def itself(goal: dict) -> bool:
    """Whether Muxxy takes the steps of the goal's plan by itself: the goal is yolo, and a sysadmin offers YOLO now."""
    return goal.get("autonomy") == yolo.YOLO and yolo.allowed()


def takes_itself(goal: dict, wait: dict[str, Any]) -> bool:
    """Whether Muxxy adds the issue to the goal by itself: the goal is yolo, the issue can join it, no person took it
    out of the goal, and adding it has not failed."""
    stays = wait["state"] != ASK or wait.get("removed") or wait.get("cannot") or wait.get("failed")
    return not stays and itself(goal)


def asked(goal: dict, plan: dict) -> list[dict[str, Any]]:
    """The plan's waits that its owner decides on, each with the tasks that wait (`tasks`, by draft id or ref)."""
    waits = [wait for wait in plan.get("waits") or [] if wait["state"] == ASK and not takes_itself(goal, wait)]
    outside = plans.outside_waits(plan) if waits else {}
    return [{**wait, "tasks": outside[wait["ref"]]} for wait in waits if wait["ref"] in outside]


def _due(plan: dict, known: dict[str, Known], now: datetime) -> bool:
    """Whether a wait of the plan may stand elsewhere than the plan says: Muxxy has not looked at it, its records
    changed since, or a tracker's word on it is old. A plan whose every wait is settled reads no tracker."""
    if not plan["waits_at"]:
        return True
    said = {wait["ref"]: wait["state"] for wait in plan["waits"]}
    old = now - datetime.fromisoformat(plan["waits_at"]) >= LOOK_AGAIN
    for ref, record in known.items():
        state = said.get(ref)
        if state is None or record.closed:
            return True
        if state in (ASK, UNREAD) and (old or record.here or record.elsewhere):
            return True
        if state == ELSEWHERE and not record.elsewhere:
            return True
        if state == HERE and record.removed:
            return True
    return False


def _kept(item_ref: str, waiting: list[str], plan: dict) -> dict[str, Any]:
    """The plan's decision on an issue added for the tasks that wait on it: it runs as it is, and why."""
    names = [plans.task_name(plan, name) for name in waiting]
    reason = f"{plans.listed(names)} {'waits' if len(names) == 1 else 'wait'} for it." if names else ""
    return plans.clean_item({"ref": item_ref, "decision": plans.KEEP, "reason": reason})


@dataclass(frozen=True)
class Waits:
    """The planner's work on what its plans wait on. tracker: the planner's trackers. rule: whether an issue can be
    one of a goal's (service.py gives planner/refs.py's)."""

    tracker: Any
    events: Events
    rule: Rule

    async def look(self, goal_id: str) -> dict | None:
        """Works out where each issue outside the goal's plan that a task of it waits on stands, when one may have
        changed. Returns the plan as it now stands when that changed it, else None. A plan that waits on nothing
        outside it, and one nobody decides on now, are left alone."""

        def read() -> tuple[dict, dict, dict[str, Known]] | None:
            with db.session(autocommit=True) as conn:
                found = planning.waiting(conn, goal_id)
                if found is None:
                    return None
                goal, stored = found
                plan = _named(goal, stored)
                waits = list(plans.outside_waits(plan))
                known = _known(conn, goal, plan, waits, self.rule) if waits else {}
                due = plan != stored or (known and _due(plan, known, datetime.now(UTC)))
                return (goal, plan, known) if due else None

        found = await asyncio.to_thread(read)
        if found is None:
            return None
        goal, plan, known = found
        tracker = self._tracker(goal)
        before = {wait["ref"]: wait for wait in plan["waits"]}
        seen = await asyncio.gather(*(where(goal, ref, k, tracker, before.get(ref)) for ref, k in known.items()))
        return await asyncio.to_thread(self._settle, goal_id, plan["version"], list(seen))

    def _tracker(self, goal: dict) -> Any:
        # The sweep imports what the planner's pages do, this module with it.
        from meta_harness.planner.sweep import goal_tracker

        return goal_tracker(self.tracker, goal)

    def _settle(self, goal_id: str, version: int, seen: list[dict[str, Any]]) -> dict | None:
        """Keeps what a look found on the plan's version: a wait on an issue that is done goes, and the others say
        where they stand. Nothing is kept when the plan was saved again meanwhile: its own look comes."""

        def change(goal: dict, plan: dict) -> dict:
            done = {wait["ref"] for wait in seen if wait["state"] == DONE}
            out = {i["ref"] for i in plan["items"] if i["decision"] == plans.LEAVE_OUT} & done
            at = datetime.now(UTC).isoformat(timespec="seconds")
            drafts, items = plans.without_waits(plan["drafts"], plan["items"], done)
            return {
                **plan,
                "drafts": drafts,
                "items": items,
                "issues": _unnamed(plan["issues"], done),
                "waits": [wait for wait in seen if wait["state"] != DONE],
                # The plan left it out as done, and its tracker still has it open, so a kept issue's own text would
                # hold that issue's task for good.
                "starts_without": [
                    *plan["starts_without"],
                    *({"ref": ref, "by": "planner", "at": at} for ref in sorted(out)),
                ],
            }

        return self._change(goal_id, version, change, "planner")

    def _change(
        self,
        goal_id: str,
        version: int | None,
        change: Callable[[dict, dict], dict],
        who: str,
        looked: bool = True,
        **said: Any,
    ) -> dict | None:
        """Changes the goal's waiting plan in place, one change at a time, with why it cannot be approved worked out
        again when its tasks changed. Records plan_waits_changed, with what `said` adds, when anything a page shows
        did. Returns the plan when it changed, else None. version: the one the change was worked out for."""
        with db.session(autocommit=True) as conn, conn.transaction():
            plans.hold_goal(conn, goal_id)
            found = planning.waiting(conn, goal_id)
            if found is None or (version is not None and found[1]["version"] != version):
                return None
            goal, stored = found
            after = change(goal, _named(goal, stored))
            if (after["drafts"], after["items"]) != (stored["drafts"], stored["items"]):
                invalid, facts = planning.verdict_again(goal, stored, after["drafts"], after["items"], after["issues"])
                after = {**after, "invalid": invalid, "invalid_facts": facts}
            saved = plans.settle_waits(conn, after, looked)
        shown = ("drafts", "items", "issues", "invalid", "waits", "starts_without")
        if all(saved[key] == stored[key] for key in shown):
            return None
        done = [w["ref"] for w in stored["waits"] if w["ref"] not in {x["ref"] for x in saved["waits"]}]
        gone = [ref for ref in done if ref not in (said.get("added"), said.get("without"))]
        self.events.emit(
            "plan_waits_changed",
            {
                "goal_id": goal_id,
                "version": saved["version"],
                "asks": [w["ref"] for w in asked(goal, saved)],
                "settled": gone,
                **said,
            },
            actor=who,
            tags={"goal_id": goal_id},
        )
        return saved

    async def add(self, goal_id: str, ref: str, who: str) -> list[str]:
        """Adds the issue to the goal, for the tasks of its plan that wait on it: the goal's label goes on it in its
        tracker, the goal holds it, and the plan runs it as it is. No planning run starts. Returns a sentence for what
        a person has to do still, such as for an issue that could not be moved to its project's pick-up status.

        An issue that was closed, or that joined this goal, since the plan was read is settled and not added.

        Raises:
            NotNow: The plan is not one to decide on now, or another goal has the issue.
            NotThere: No task of the plan waits on the issue.
            YoursToFix: The issue cannot be one of this goal's.
            TrackerError: The issue's tracker could not be read or written.
        """

        def read() -> tuple[dict, dict, Known]:
            with db.session(autocommit=True) as conn:
                goal, plan = self._waiting_on(conn, goal_id, ref)
                return goal, plan, _known(conn, goal, plan, [ref], self.rule)[ref]

        goal, plan, known = await asyncio.to_thread(read)
        name = plans.issue_name(ref, plan["waits"])
        tracker = self._tracker(goal)
        issue = None if known.closed or known.here else await tracker.read(known.ref)
        if issue is None or issue.state != "open":
            await self._again(goal_id)
            return []
        if known.elsewhere:
            await self._again(goal_id)
            raise errors.NotNow(f"{name} is in another goal now, so its tasks wait for it there. Reload the page")
        if known.cannot or known.left_out is not None:
            why = known.cannot or "is an issue this plan leaves out"
            raise errors.YoursToFix(f"{name} {why}. Start the tasks without it, or change what they wait for")
        if goal.get("label") and goal["label"] not in issue.labels:
            await tracker.ensure_label(known.repo, goal["label"])
            await tracker.add_label(known.ref, goal["label"])
        said: list[str] = []

        def hold() -> list[str]:
            with db.session(autocommit=True) as conn:
                # Nobody has read it: an outside author's issue still waits for a person to read it.
                return take_back.hold(conn, goal_id, who, [(known.ref, known.repo)], self.events, said, picked=False)

        added = await asyncio.to_thread(hold)
        if not added and said:
            # Another goal took it between the read and here.
            raise errors.NotNow(said[0])
        moved = await take_back.pick_up(tracker, added)

        def change(goal: dict, plan: dict) -> dict:
            waiting = plans.outside_waits(plan).get(ref, [])
            if any(i["ref"] == known.ref for i in plan["issues"]):
                return plan
            drafts, items = plans.with_full_refs(plan["drafts"], plan["items"], plan["issues"], {ref: [known.ref]})
            new = {"ref": known.ref, "repo": known.repo, "title": issue.title, "depends_on": issue.depends_on}
            return {
                **plan,
                "drafts": drafts,
                "items": [*items, _kept(known.ref, waiting, plan)],
                "issues": [*plan["issues"], plans.clean_issue(new)],
                "waits": [wait for wait in plan["waits"] if wait["ref"] != ref],
            }

        # Not looked at yet: the issue may wait on others of its own.
        await asyncio.to_thread(self._change, goal_id, None, change, who, False, added=ref)
        await self.look(goal_id)
        return moved

    def without(self, goal_id: str, ref: str, who: str) -> None:
        """Starts the plan's tasks without the issue: none of them waits on it, whatever their own text names. The
        issue itself is left as it is. No planning run starts.

        Raises:
            NotNow: The plan is not one to decide on now.
            NotThere: No task of the plan waits on the issue.
        """
        with db.session(autocommit=True) as conn:
            self._waiting_on(conn, goal_id, ref)

        def change(goal: dict, plan: dict) -> dict:
            drafts, items = plans.without_waits(plan["drafts"], plan["items"], {ref})
            at = datetime.now(UTC).isoformat(timespec="seconds")
            return {
                **plan,
                "drafts": drafts,
                "items": items,
                "waits": [wait for wait in plan["waits"] if wait["ref"] != ref],
                "starts_without": [*plan["starts_without"], {"ref": ref, "by": who, "at": at}],
            }

        self._change(goal_id, None, change, who, without=ref)

    async def add_itself(self, goal_id: str) -> list[str]:
        """Adds each issue a yolo goal's plan waits on that is in no goal, as Muxxy's own step on the record, like the
        plan's other steps (yolo.py). One that cannot be added is asked about, and so is the next one once a version
        of the plan had MOST_ADDED. Returns the refs added."""
        added: list[str] = []
        for _ in range(MOST_ADDED + 1):
            step = await asyncio.to_thread(self._next, goal_id)
            if step is None:
                break
            version, ref = step
            if await asyncio.to_thread(yolo.taken_as, goal_id, ADDS, version) >= MOST_ADDED:
                why = f"this plan had {MOST_ADDED} issues added already"
                await asyncio.to_thread(self._could_not, goal_id, version, ref, why)
                break
            if not await asyncio.to_thread(yolo.claim, goal_id, f"{ADDS}{ref}", version):
                # Muxxy added it once on this version, and it is asked about again: it is the owner's now.
                await asyncio.to_thread(self._could_not, goal_id, version, ref, "it was added once already")
                continue
            try:
                await self.add(goal_id, ref, review_run.PLANNER)
            except (errors.OutsideError, ValueError) as err:
                log.warning(
                    "goal %s: Muxxy could not add %s, which its plan waits on, so its owner is asked: %s",
                    goal_id,
                    ref,
                    err,
                    extra={"problem": "outside"},
                )
                await asyncio.to_thread(self._could_not, goal_id, version, ref, str(err))
                continue
            except errors.YoursToFix as err:
                # It changed since the look, such as an issue another goal just took: the plan asks if it still waits.
                log.info("goal %s: Muxxy did not add %s, which its plan waits on: %s", goal_id, ref, err)
                await asyncio.to_thread(self._could_not, goal_id, version, ref, str(err))
                continue
            added.append(ref)
            self.events.emit(
                "plan_step_taken",
                {"goal_id": goal_id, "action": f"{ADDS}{ref}", "version": version},
                actor="planner",
                tags={"goal_id": goal_id},
            )
        return added

    @staticmethod
    def _next(goal_id: str) -> tuple[int, str] | None:
        """The plan's version and the next issue Muxxy adds to the goal by itself, if any."""
        with db.session(autocommit=True) as conn:
            found = planning.waiting(conn, goal_id)
        if found is None:
            return None
        goal, plan = found
        ref = next((wait["ref"] for wait in plan["waits"] if takes_itself(goal, wait)), "")
        return (plan["version"], ref) if ref else None

    def _could_not(self, goal_id: str, version: int, ref: str, why: str) -> None:
        """Records why Muxxy did not add the issue itself, so the plan asks its owner."""

        def change(goal: dict, plan: dict) -> dict:
            return {**plan, "waits": [{**w, "failed": why} if w["ref"] == ref else w for w in plan["waits"]]}

        self._change(goal_id, version, change, "planner")

    async def _again(self, goal_id: str) -> None:
        """Looks at the plan's waits now, however lately Muxxy did."""

        def unset() -> None:
            with db.session(autocommit=True) as conn, conn.transaction():
                plans.hold_goal(conn, goal_id)
                if found := planning.waiting(conn, goal_id):
                    plans.settle_waits(conn, found[1], now=False)

        await asyncio.to_thread(unset)
        await self.look(goal_id)

    @staticmethod
    def _waiting_on(conn: psycopg.Connection, goal_id: str, ref: str) -> tuple[dict, dict]:
        """The goal and its waiting plan, when a task of it waits on the issue."""
        found = planning.waiting(conn, goal_id)
        if found is None:
            raise errors.NotNow("this plan is not one to decide on now. Reload the page to see where it stands")
        goal, plan = found
        if ref not in plans.outside_waits(plan):
            raise errors.NotThere(
                f"no task of this plan waits for {plans.issue_name(ref, plan['waits'])} now. Reload the page"
            )
        return goal, plan


def _named(goal: dict, plan: dict) -> dict:
    """The goal's plan with each wait on a task of an earlier plan written as the issue that task became. A plan saved
    before waits were read so could not be approved, and is put right here."""
    drafts, items = planning.named_before(goal, plan["drafts"], plan["items"], plan["issues"])
    return {**plan, "drafts": drafts, "items": items}


def _unnamed(issues: list[dict[str, Any]], done: set[str]) -> list[dict[str, Any]]:
    """The plan's issues, with these taken out of what each one's own text is said to wait on."""
    return [
        plans.clean_issue({**issue, "depends_on": [d for d in issue.get("depends_on") or [] if d not in done]})
        for issue in issues
    ]
