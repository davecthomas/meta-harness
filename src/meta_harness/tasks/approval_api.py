"""The presses on a change to Muxxy's own repo that waits for a person, and what its page shows
(docs/technical-design.md).

    GET  /v1/tasks/{id}/approval             why it waits, whose it is, what it changes and what its reviews said
    POST /v1/tasks/{id}/merge                Merge now: it merges with no other review (tasks/service.py)
    POST /v1/tasks/{id}/approval/yolo        one more review round and its fixes, then the merge: a sysadmin's alone
    POST /v1/tasks/{id}/approval/review      a new review round, and then it waits again
    POST /v1/tasks/{id}/approval/send-back   back to its author, with a comment

Each press works out afresh who wrote the change and whether this person may approve it (change_gate.may_approve),
and is for the commit they were shown. It then queues the task the way every review and merge is queued.
"""

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import psycopg
from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import code_hosts, db, inbound, owners, said, spoken
from meta_harness.events import pages
from meta_harness.events.client import Events
from meta_harness.planner import change_authors, muxxy_devs, trust
from meta_harness.planner.change_authors import Need, Standing
from meta_harness.run_service import change_facts, change_gate, security_review
from meta_harness.run_service.change_facts import Change
from meta_harness.stop_steps import checked, noted, steps
from meta_harness.stop_steps.checked import Seen
from meta_harness.supervisor import failures
from meta_harness.tasks import approvals, refreshing, reviews, store
from meta_harness.tasks.approvals import ApprovalError, Approver
from meta_harness.work import Work

READS = Work.for_deployment("who may approve a change to Muxxy's own repo")
MERGE, YOLO, REVIEW, SEND_BACK = "merge", "yolo", "review", "send_back"
# The presses on a change that waits, in the order the page shows them. YOLO is a sysadmin's alone.
PRESSES = (YOLO, MERGE, REVIEW, SEND_BACK)
RELOAD = "Reload the page, read the change, then press again"


READ_APPROVAL_SPOKEN = spoken.Spoken(
    "Tells why a task's change waits for a person, who may approve it and what its reviews said.",
    ("why is the task waiting for approval", "what does the task's change wait on", "show the approval of the task"),
    takes={"task_id": spoken.Input.task()},
)
YOLO_SPOKEN = spoken.Spoken(
    "Leaves the waiting change to Muxxy: one more review round with its fixes, then the merge. A sysadmin's alone.",
    ("approve the task's change with one more review", "leave the task's change to Muxxy", "yolo the task"),
    takes={"task_id": spoken.Input.task()},
    admin=True,
)
REVIEW_AGAIN_SPOKEN = spoken.Spoken(
    "Sends the waiting change through one more review round. It then waits again.",
    ("review the task's change again", "send the task's change to another review", "run another review of the task"),
    takes={"task_id": spoken.Input.task()},
)
SEND_BACK_SPOKEN = spoken.Spoken(
    "Sends the waiting change back to its author with a comment saying why.",
    ("send the task's change back", "send the task back to its author", "send back the task's change with a comment"),
    takes={"task_id": spoken.Input.task(), "comment": spoken.Input.words()},
)


class PressIn(BaseModel):
    # The pull request's commit the page showed. Left out: the last one Muxxy showed of it.
    head: str = Field(default="", max_length=64)


class SendBackIn(PressIn):
    # Why, for the change's author. It shows on the task, and no run reads it.
    comment: str = Field(min_length=1, max_length=4000)


@dataclass(frozen=True)
class Press:
    """A person's press on a change to Muxxy's own repo, held to who may make it."""

    task_id: str
    # None for a service with nobody asking, which approves nothing.
    approver: Approver | None
    standing: Standing
    need: Need
    change: Change
    # The task as it was before GitHub was asked, which the start it asks for is checked against.
    seen: Seen

    def begin(self, conn: psycopg.Connection) -> None:
        """Puts the change to wait when its approver presses before it did. Each press calls it in the transaction
        that moves the task, once it holds the task's row."""
        if self.approver is not None and self.need.who:
            need = self.need
            approvals.begin(conn, self.task_id, need.who, need.why, self.standing.authors, self.change.shown)

    def keep(self, conn: psycopg.Connection, yolo: bool = False) -> None:
        """Records the approval, in the transaction that queues the task, once it holds the task's row."""
        self.begin(conn)
        if self.approver is not None:
            shown, words, need = self.change.shown, self.standing.words, self.need
            approvals.approve(
                conn, self.task_id, self.approver, shown, words, need.who, need.why, self.standing.authors, yolo
            )

    def tell(self, events: Events, actor: str, yolo: bool = False) -> None:
        """Records the approval of a change that waited on the task's timeline."""
        if self.approver is not None and self.need.who:
            shown = self.change.shown
            events.emit(
                "approval_given",
                {"pr_url": shown.pr_url, "head_sha": shown.head_sha, "yolo": yolo, "why": self.need.why},
                task_id=self.task_id,
                actor=actor,
            )


def who_may(need: Need) -> str:
    """Who may approve a change with this need, in words."""
    return "a sysadmin" if need.who == change_authors.SYSADMIN else "a sysadmin or a trusted Muxxy dev"


def approver_of(who: inbound.Caller, standing: Standing) -> Approver | None:
    """Who is pressing, and as what. The operator key counts as a sysadmin. None for a service with nobody asking."""
    if not who.service:
        return Approver(who.label.strip().lower(), approvals.OPERATOR_KEY)
    person = (owners.asking() or "").strip().lower()
    if not person:
        return None
    if owners.asking_admin():
        return Approver(person, approvals.SYSADMIN)
    return Approver(person, approvals.OWNER if person == standing.owner else approvals.TRUSTED_DEV)


def _ended_short(task: dict[str, Any]) -> bool:
    """Whether a parked task stopped on something Muxxy has no further step for by itself: its fix rounds ran out, its
    security review refused it twice, or no model could review it. A wait for the base, a merge GitHub put off and a
    system that did not answer are the Task Manager's to finish."""
    found = failures.of(task)
    if task["status"] == "ready":
        return found.security_refused or found.unreviewed or bool(found.held)
    return found.kind != failures.TRANSIENT and found.lift != failures.WAIT


def shown_author(author: str) -> str:
    """An author as a page names them."""
    if author == muxxy_devs.UNNAMED:
        return "Someone Muxxy cannot name"
    if (account := muxxy_devs.account_of(author)) is not None:
        return f"{account[0]} on GitHub"
    return author


def presses(need: Need, authors: Sequence[str], row: dict[str, Any] | None) -> list[str]:
    """The presses to offer whoever is asking on a change that waits. What a page offers, by what Muxxy keeps: each
    press works it out again. row: the change's approval. One that was given, or sent back, is not sent back again."""
    person = (owners.asking() or "").strip().lower()
    undecided = row is None or row["state"] in (approvals.OPEN, approvals.WAITING)
    offered = [press for press in PRESSES if press != SEND_BACK or undecided]
    if owners.asking() is None or owners.asking_admin():
        return offered
    if need.who != change_authors.TRUSTED_DEV or person in authors or not trust.is_trusted(person):
        return []
    return [press for press in offered if press != YOLO]


class Approvals:
    """The presses and the page's data. `service.py` makes one, and its Merge route asks it first."""

    def __init__(self, app: FastAPI, events: Events, visible: Callable[[dict, inbound.Caller], dict]) -> None:
        self.app, self.events, self.visible = app, events, visible

    async def pressing(self, task_id: str, who: inbound.Caller, press: str, head: str = "") -> Press | None:
        """Holds one press to who may make it. None for a change to any other repo, which the goal's own rules cover.

        Raises:
            inbound.NotAllowed: They may not approve it.
            ApprovalError: It does not wait, or it has another commit than the one they were shown.
            errors.OutsideError: Whose change it is, or what it changes, could not be read. Nothing is approved.
        """

        def load() -> tuple[dict[str, Any], bool, dict[str, Any] | None]:
            with self.app.state.pool.connection() as conn:
                task = self.visible(store.get_to_approve(conn, task_id), who)
                if not task["pr_url"] or not muxxy_devs.holds_changes():
                    return task, False, None
                with db.step_as(conn, READS):
                    found = change_authors.task_of(conn, task_id)
                mine = found is not None and change_authors.on_muxxy(found)
                return task, mine, approvals.get(conn, task_id) if mine else None

        task, on_muxxy, row = await asyncio.to_thread(load)
        if not on_muxxy:
            if press != MERGE:
                raise ApprovalError("This change does not wait for an approval. Reload the page to see where it stands")
            return None
        if task["status"] not in store.MERGEABLE:
            raise ApprovalError(f"The task is {task['status']}, so nothing waits for you. Reload the page")
        with inbound.reading("whose change this is", "Try again in a minute"):
            standing = await asyncio.to_thread(change_gate.ask_standing, task_id)
        if standing.authors:
            with inbound.reading("the pull request from GitHub", "Try again in a minute"):
                change = await _read(task_id, task["pr_url"])
        else:
            # A sysadmin's or Muxxy's own work waits for nobody's reading: only who asked for the merge is kept.
            repo, number = code_hosts.pr_number(task["pr_url"])
            change = Change(repo, number, "", "open", approvals.Shown(task["pr_url"], task["head_sha"] or ""))
        with inbound.reading("the pull request from GitHub", "Try again in a minute"):
            need = await change_gate.need_of(task_id, standing, change)
        approver = approver_of(who, standing)
        waited = approvals.waited(row, task["pr_url"])
        if (
            need.why == trust.SPOT_CHECK
            and not waited
            and not await asyncio.to_thread(self._may, approver, standing, need)
        ):
            # Nothing tells them that it is drawn before it waits. The merge they ask for is what puts it to wait: the
            # gate before it takes this press for no approval (approvals.standing_for).
            standing = standing.untold()
            need = await change_gate.need_of(task_id, standing, change)
        # A change that waits is approved where the person was shown it. A button that asks for many things at once,
        # which a service passes on, approves none.
        shown_it = not who.service or who.from_browser
        pressing = approver if shown_it or not need.who else None
        await asyncio.to_thread(self._held, press, pressing, standing, need, waited)
        if standing.authors:
            await asyncio.to_thread(self._same, task_id, row, change, head, who.service and bool(need.who))
        return Press(task_id, approver, standing, need, change, Seen.of(task))

    def _may(self, approver: Approver | None, standing: Standing, need: Need) -> bool:
        """Whether this person may approve the change (change_gate.may_approve). A service with nobody asking may not."""
        if approver is None:
            return False
        with self.app.state.pool.connection() as conn:
            return change_gate.may_approve(conn, approver, standing, need)

    def _held(self, press: str, approver: Approver | None, standing: Standing, need: Need, waited: bool) -> None:
        """Refuses a press this person may not make, saying who can. waited: whether the change waits for them yet."""
        if not need.who:
            if press != MERGE:
                raise ApprovalError(
                    "This change does not wait for an approval. Press Merge, or Retry to review it again"
                )
            if standing.sysadmins_own and approver is not None and not approver.sysadmin:
                raise inbound.NotAllowed(
                    "GitHub shows a merge in this goal as the sysadmin's own.", "Ask the sysadmin to merge it."
                )
            return
        if approver is None:
            raise inbound.NotAllowed(
                "This change waits for an approval, which a person gives on its own page.",
                "Open the task and press Merge now there.",
            )
        if press == YOLO and not approver.sysadmin:
            raise inbound.NotAllowed("Only a sysadmin can press YOLO on this change.", "Ask a sysadmin.")
        if self._may(approver, standing, need):
            return
        wrote = "You wrote part of this change, so you" if approver.who in standing.authors else "You"
        listed = (
            "is on their Needs you list already" if waited else "goes on their Needs you list once its review passes"
        )
        raise inbound.NotAllowed(f"{wrote} cannot approve it.", f"Ask {who_may(need)}. It {listed}.")

    def _same(self, task_id: str, row: dict[str, Any] | None, change: Change, head: str, approves: bool) -> None:
        """Refuses a press for another commit than the pull request has now, and shows its new one from then on.
        approves: the press is a person's approval of the change, so it is for a commit they were shown: one that
        names none is for the last one Muxxy kept, and is refused when Muxxy kept none."""
        kept = row if row is not None and row["pr_url"] == change.shown.pr_url else None
        if kept is not None and not approves and kept["state"] != approvals.WAITING:
            kept = None
        read = head or (str(kept["head_sha"] or "") if kept is not None else "")
        if not read and approves:
            raise ApprovalError(f"Muxxy could not tell which commit you read. {RELOAD}")
        if not read or read == change.head:
            return
        if kept is not None:
            with self.app.state.pool.connection() as conn:
                approvals.refresh(conn, task_id, change.shown)
        raise ApprovalError(f"The pull request got a new commit after this page loaded. {RELOAD}")

    def steered(self, conn: psycopg.Connection, task_id: str, who: inbound.Caller) -> None:
        """Keeps that a person's own words went into the task's next fix run, for a change to Muxxy's own repo: they
        are an author of it from then on, so they do not approve it. A sysadmin's words count for nobody."""
        person = owners.asking()
        if not who.service or not person or owners.asking_admin() or not muxxy_devs.holds_changes():
            return
        with db.step_as(conn, READS):
            found = change_authors.task_of(conn, task_id)
        if found is not None and change_authors.on_muxxy(found):
            approvals.steer(conn, task_id, person)

    def ended_by(self, conn: psycopg.Connection, task_id: str, who: inbound.Caller, what: str) -> str:
        """Ends the task's approval when someone who is no sysadmin asks for a run of it: the change waits again.
        Returns why it ended, in words, and "" when there was none to end."""
        if not muxxy_devs.holds_changes() or not who.service or owners.asking_admin():
            return ""
        why = f"{owners.asking() or 'Muxxy'} {what} after it was approved."
        return why if approvals.end(conn, task_id, why) else ""

    def tell_ended(self, task_id: str, why: str, actor: str) -> None:
        """Records on the task's timeline that its approval ended (ended_by), once that is saved."""
        if why:
            self.events.emit("approval_ended", {"why": why}, task_id=task_id, actor=actor)

    def may_review(self, conn: psycopg.Connection, task_id: str, who: inbound.Caller) -> None:
        """Holds a person's word on a review to the approver while an approval of the change stands: the review is what
        the approval was left to, so the change's author does not decide it.

        Raises:
            inbound.NotAllowed: Someone else approved it, or left it to Muxxy's review.
        """
        if not who.service or owners.asking_admin() or not muxxy_devs.holds_changes():
            return
        row = approvals.get(conn, task_id)
        if row is None or row["state"] != approvals.SAID_YES or row["ended_at"] is not None:
            return
        if row["yolo"] or (owners.asking() or "") != row["approved_by"]:
            raise inbound.NotAllowed(
                f"{row['approved_by']} approved this change, so its review is theirs to decide.", "Ask them."
            )

    def may_push_workflow(self, conn: psycopg.Connection, task: dict[str, Any]) -> None:
        """Holds the approval of a workflow change to a sysadmin on Muxxy's own repo: it runs with the repo's secrets
        as soon as it is pushed.

        Raises:
            inbound.NotAllowed: The person is no sysadmin.
        """
        if not owners.asking_admin() and change_authors.on_muxxy(task):
            raise inbound.NotAllowed(
                "Only a sysadmin can approve a workflow change on Muxxy's own repo.", "Ask a sysadmin to approve it."
            )

    def parked(self, conn: psycopg.Connection, task: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """The task as its workflow or a service moved it, and the wait to tell of when it waits anew. A YOLO whose
        review could not get the change through waits for the sysadmin again, with what stopped it. An end that was
        not the work's leaves the YOLO standing, and the Task Manager finishes it."""
        if task["status"] not in store.MERGEABLE or not muxxy_devs.holds_changes():
            return task, None
        row = approvals.get(conn, task["id"])
        if row is None or not approvals.is_yolo(row) or not _ended_short(task):
            return task, None
        approvals.hand_back(conn, task["id"], said.YOLO_ENDED)
        facts = {**(task.get("reason_facts") or {}), "needs": approvals.SYSADMIN, "why": row["why"], "yolo_ended": True}
        kept, _ = store.set_status(
            conn,
            task["id"],
            task["status"],
            task["status_reason"],
            reason_kind=failures.HELD_KINDS[failures.HELD_APPROVAL],
            reason_facts=facts,
        )
        shown = {"pr_url": task["pr_url"], "head_sha": task["head_sha"] or row["head_sha"], "why": row["why"]}
        return kept, {**shown, "needs": approvals.SYSADMIN, "ended": said.YOLO_ENDED, "changed": []}

    def left(self, conn: psycopg.Connection, task_id: str, who: str) -> list[trust.Added]:
        """The task was closed or started over. A change that waited counts as withdrawn on its owner's trust record.
        Returns the entries, which `trust.tell` says once the transaction ended."""
        if not muxxy_devs.holds_changes():
            return []
        with db.step_as(conn, READS):
            row = approvals.left(conn, task_id)
            task = change_authors.task_of(conn, task_id) if row is not None else None
            if row is None or task is None or not trust.deploys(approvals.paths_of(row["files"])):
                return []
            owner = change_authors.known(conn, task).owner
            if not owner:
                return []
            return trust.decided(conn, owner, trust.WITHDRAWN, who, task_id, row["pr_url"], row["why"])

    def offered(self, conn: psycopg.Connection, tasks: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """What each task's row says of its approval, by task, for the parked tasks whose pull request is on Muxxy's
        own repo: whether it waits for one, who for and why, the presses to offer whoever is asking, and whether
        they may merge it at all. Before it waits, only a person who may approve it is told who it will wait for and
        why, so an author never learns of a spot check in time to close the change for nothing."""
        parked = [task for task in tasks if task["status"] in store.MERGEABLE and task["pr_url"]]
        pushes = [task for task in tasks if task["waiting_on"] == "workflow_change"]
        if not (parked or pushes) or not muxxy_devs.holds_changes():
            return {}
        rows = approvals.for_tasks(conn, [task["id"] for task in parked])
        everything = owners.asking() is None or owners.asking_admin()
        # The push of a workflow change waits for a sysadmin (may_push_workflow), whoever wrote it.
        push = {"waits": True, "sent_back": False, "needs": approvals.SYSADMIN, "why": trust.PROTECTED_FILE}
        push |= {"yolo": False, "presses": [], "merges": everything}
        found = {task["id"]: dict(push) for task in pushes if change_authors.on_muxxy(task)}
        for task in parked:
            row = rows.get(task["id"])
            kept = row if row is not None and approvals.waited(row, task["pr_url"]) and row["needs"] else None
            if kept is None and not change_authors.on_muxxy(task):
                continue
            standing = self._known(conn, task["id"]) if kept is None else None
            need = (
                standing.need(False) if standing is not None else Need(kept["needs"], kept["why"]) if kept else Need()
            )
            authors = standing.authors if standing is not None else kept["authors"] if kept else ()
            may = presses(need, authors, kept) if need.who else []
            if standing is not None and not _tells(standing, may):
                need = standing.untold().need(False)
                told = Need()
            else:
                told = need
            # Its review passed, or the sysadmin's YOLO came back: a change waits for nobody before that.
            passed = task["status"] == "ready" or task["reason_kind"] == failures.HELD_KINDS[failures.HELD_APPROVAL]
            sent_back = kept is not None and kept["state"] == approvals.SENT_BACK
            approved = kept is not None and kept["state"] in (approvals.SAID_YES, approvals.MERGED)
            found[task["id"]] = {
                "waits": bool(told.who) and passed and not sent_back and not approved,
                "sent_back": sent_back,
                "needs": told.who,
                "why": told.why,
                "yolo": approvals.is_yolo(kept),
                "presses": may if told.who else [],
                "merges": MERGE in may if need.who else everything or not (standing and standing.sysadmins_own),
            }
        return found

    def _known(self, conn: psycopg.Connection, task_id: str) -> Standing:
        with db.step_as(conn, READS):
            task = change_authors.task_of(conn, task_id)
            return change_authors.known(conn, task) if task is not None else Standing(task_id)

    async def page(self, task_id: str, who: inbound.Caller) -> dict[str, Any]:
        """What an approver reads on the task's page. The pull request is read now. When GitHub does not answer, the
        page shows it as Muxxy last read it, and `read_now` is false."""

        def kept() -> tuple[dict[str, Any], dict[str, Any] | None, Standing | None, list[dict[str, Any]]]:
            with self.app.state.pool.connection() as conn:
                task = self.visible(store.get(conn, task_id), who)
                if not task["pr_url"] or not change_authors.on_muxxy(task):
                    return task, None, None, []
                verdicts = security_review.verdicts(conn, task_id)
                return task, approvals.get(conn, task_id), self._known(conn, task_id), verdicts

        task, row, standing, verdicts = await asyncio.to_thread(kept)
        if standing is None:
            return {"task_id": task_id, "state": approvals.OPEN, "needs": "", "presses": []}
        shown = approvals.Shown(task["pr_url"], "")
        if row is not None and row["pr_url"] == task["pr_url"]:
            shown = approvals.Shown(row["pr_url"], row["head_sha"], row["files"], row["protected_files"])
        checks, read_now, files = None, False, None
        need = standing.need(bool(shown.protected))
        try:
            change = await _read(task_id, task["pr_url"])
            need = await change_gate.need_of(task_id, standing, change)
            shown, read_now, files = change.shown, True, change.shown.files
            found = await code_hosts.of().head_checks(change.repo, change.head, change.base)
            checks = {"state": found.state, "failed": found.failed, "missing": found.missing}
        except code_hosts.CodeHostError:
            # The page says what it shows is not from now; the press reads it again and says why it cannot.
            pass
        waiting = row is not None and row["state"] == approvals.WAITING
        if waiting and row is not None:
            need = Need(row["needs"], row["why"])
        authors = sorted(set(standing.authors) | set(row["authors"] if row is not None and waiting else ()))
        with inbound.reading("the task's reviews", "Reload to try again"):
            recorded = await asyncio.to_thread(
                pages.every, self.events.read, task_id=task_id, event_type=",".join(reviews.SHOWN_EVENT_TYPES)
            )
        rounds = await asyncio.to_thread(reviews.shown, task, recorded)

        may = await asyncio.to_thread(presses, need, authors, row) if need.who else []
        # Before it waits only whoever may approve it is told what it will wait for, as on its row (offered).
        told = need if approvals.waited(row, task["pr_url"]) or _tells(standing, may) or not who.service else Need()
        return {
            "task_id": task_id,
            "state": row["state"] if row is not None else approvals.OPEN,
            "needs": told.who,
            "why": told.why,
            "authors": [shown_author(author) for author in authors],
            "pr_url": shown.pr_url,
            "head_sha": shown.head_sha,
            "read_now": read_now,
            "files": [
                {key: file.get(key) for key in ("path", "previous_path", "status", "additions", "deletions")}
                for file in shown.files
            ],
            "lines_added": sum(int(file.get("additions") or 0) for file in shown.files),
            "lines_removed": sum(int(file.get("deletions") or 0) for file in shown.files),
            "protected_files": list(shown.protected),
            "checks": checks,
            "waits_since": row["waits_since"] if row is not None else None,
            "approved": _approved(row),
            "sent_back": _sent_back(row),
            "review": rounds[-1] if rounds else None,
            "security_review": security_review.for_page(verdicts, files),
            # A press names the commit it is for, so none is offered on a change Muxxy has not read yet.
            "presses": may if told.who and shown.head_sha and task["status"] in store.MERGEABLE else [],
        }


def _tells(standing: Standing, may: Sequence[str]) -> bool:
    """Whether whoever is asking is told who a change will wait for, and why, before it waits: a person who may approve
    it (may: the presses they are offered). Everyone is while the trust numbers cannot be used, since the change then
    waits for a sysadmin whoever wrote it."""
    return bool(may) and owners.asking() is not None or not standing.levels_known


def _approved(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """The last approval, with why it no longer stands and what changed since, for the page."""
    if row is None or row["approved_at"] is None:
        return None
    return {
        "by": row["approved_by"],
        "yolo": row["yolo"],
        "at": row["approved_at"],
        "head_sha": row["approved_head"],
        "ended": row["ended_why"] if row["ended_at"] is not None else "",
        "changed_since": row["changed_since"],
    }


def _sent_back(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None or row["sent_back_at"] is None:
        return None
    return {"by": row["sent_back_by"], "at": row["sent_back_at"], "comment": row["sent_back_comment"]}


async def _read(task_id: str, pr_url: str) -> Change:
    """The pull request now, read with the access the task's own work has."""
    work = await asyncio.to_thread(Work.for_task, task_id)
    with work.run():
        return await change_facts.read(pr_url)


def register(
    app: FastAPI,
    events: Events,
    caller: Callable[..., Any],
    approving: Approvals,
    row: Callable[[dict], dict],
    emit_status: Callable[[dict, str, str], None],
) -> None:
    """Adds the routes. row(task): the task as every page shows it. emit_status(task, previous, actor): records that
    the task moved."""

    def queue(task_id: str, press: Press, who: inbound.Caller, yolo: bool) -> dict[str, Any]:
        with app.state.pool.connection() as conn:
            found = store.get_to_approve(conn, task_id)
            refreshing.require_start(conn, found)
        refreshing.ahead(found, steps.REVIEW, person=True)
        with app.state.pool.connection() as conn, conn.transaction():
            # The task's row first, as every press takes it: a press that landed while this one read GitHub has moved
            # the task, and this one then changes nothing.
            start = checked.check(conn, task_id, steps.REVIEW, who.actor, press.seen)
            task, previous = store.requeue(conn, start)
            if yolo:
                press.keep(conn, yolo=True)
            else:
                press.begin(conn)
                approvals.ask_round(conn, task_id)
        emit_status(task, previous, who.actor)
        if yolo:
            press.tell(events, who.actor, yolo=True)
        else:
            events.emit(
                "approval_review_asked",
                {"pr_url": press.change.shown.pr_url, "head_sha": press.change.head},
                task_id=task_id,
                actor=who.actor,
            )
        return row(task)

    @app.get("/v1/tasks/{task_id}/approval", openapi_extra=spoken.route(READ_APPROVAL_SPOKEN))
    async def read_approval(task_id: str, who: inbound.Caller = Depends(caller)) -> dict[str, Any]:
        """What a change to Muxxy's own repo waits for, for whoever reads the task: its authors, why it waits, its
        files and checks, what changed since an earlier approval, and its newest review and security review."""
        return await approving.page(task_id, who)

    @app.post("/v1/tasks/{task_id}/approval/yolo", status_code=202, openapi_extra=spoken.route(YOLO_SPOKEN))
    async def yolo(task_id: str, body: PressIn | None = None, who: inbound.Caller = Depends(caller)) -> dict[str, Any]:
        """A sysadmin leaves the change to Muxxy: one more review round, whose fixes Muxxy makes, a security review
        when it changes a protected file, and then the merge. It waits for the sysadmin again when that fails."""
        press = await approving.pressing(task_id, who, YOLO, (body or PressIn()).head)
        assert press is not None
        return await noted.started(events, lambda: queue(task_id, press, who, True))

    @app.post("/v1/tasks/{task_id}/approval/review", status_code=202, openapi_extra=spoken.route(REVIEW_AGAIN_SPOKEN))
    async def review_again(
        task_id: str, body: PressIn | None = None, who: inbound.Caller = Depends(caller)
    ) -> dict[str, Any]:
        """Send the change through one more review round, at the same commit too. It then waits again."""
        press = await approving.pressing(task_id, who, REVIEW, (body or PressIn()).head)
        assert press is not None
        return await noted.started(events, lambda: queue(task_id, press, who, False))

    @app.post("/v1/tasks/{task_id}/approval/send-back", status_code=202, openapi_extra=spoken.route(SEND_BACK_SPOKEN))
    async def send_back(task_id: str, body: SendBackIn, who: inbound.Caller = Depends(caller)) -> dict[str, Any]:
        """Send the change back to its author with why. It stays parked until someone who may change it starts a run,
        and it waits for an approval again after that. The comment is for people: no run reads it. 409 for a change
        that does not wait any more, as when someone merged it meanwhile."""
        press = await approving.pressing(task_id, who, SEND_BACK, body.head)
        assert press is not None and press.approver is not None
        approver, change, standing = press.approver, press.change, press.standing
        comment = body.comment.strip()

        def keep() -> tuple[dict[str, Any], list[trust.Added]]:
            with app.state.pool.connection() as conn, conn.transaction():
                # The task's row first, as Merge now takes it. One that landed while this press read GitHub has queued
                # the task, and it stands.
                now = store.hold(conn, task_id)
                if now["status"] not in store.MERGEABLE:
                    raise ApprovalError(approvals.NO_LONGER)
                press.begin(conn)
                approvals.send_back(conn, task_id, approver.who, comment, change.shown)
                added: list[trust.Added] = []
                if standing.owner and trust.deploys(change.shown.paths):
                    added = trust.decided(
                        conn,
                        standing.owner,
                        trust.SENT_BACK,
                        approver.who,
                        task_id,
                        change.shown.pr_url,
                        press.need.why,
                    )
                number = code_hosts.pr_number(change.shown.pr_url)[1]
                task, _ = store.set_status(
                    conn,
                    task_id,
                    now["status"],
                    f"{approver.who} sent its change back",
                    reason_kind=failures.HELD_KINDS[failures.HELD_SENT_BACK],
                    reason_facts={"who": approver.who, "number": number},
                )
            return task, added

        task, added = await asyncio.to_thread(keep)
        emit_status(task, task["status"], who.actor)
        events.emit(
            "approval_sent_back",
            {"pr_url": change.shown.pr_url, "head_sha": change.head},
            task_id=task_id,
            actor=who.actor,
        )
        await asyncio.to_thread(trust.tell, events, added)
        return await asyncio.to_thread(row, task)
