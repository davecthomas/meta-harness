"""The gate before a change to Muxxy's own repo merges or pushes a workflow (docs/technical-design.md).

A Muxxy dev's change waits until someone who may approve it does. `decide` works that out each time it is asked: whose
change it is from the planner (planner/change_authors.py), what it changes from the code host (change_facts.py), and
the approval from the database (tasks/approvals.py). It takes nothing the workflow or a caller says as an approval,
and what it cannot read raises, so nothing merges on a guess.

`merge_pr` asks it at the commit it merges, and `approval_due` asks it once a review has passed, so a change that
waits says so. `merged` keeps what a merge does to the trust records (planner/trust.py).
"""

import asyncio
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

import psycopg
from temporalio import activity
from temporalio.exceptions import ApplicationError

from meta_harness import clients, code_hosts, db
from meta_harness.planner import change_authors, muxxy_devs, trust
from meta_harness.planner.change_authors import Need, Standing
from meta_harness.run_service import change_facts, events
from meta_harness.run_service.change_facts import Change
from meta_harness.run_service.shared import ApprovalDue, ApprovalRequest
from meta_harness.tasks import approvals
from meta_harness.tasks.approvals import Approver
from meta_harness.work import Work

READS = Work.for_deployment("whether a change to Muxxy's own repo may merge")
WAITS, APPROVED = "waits", "approved"
# The most files an event of a change that waits again names.
FILES_TOLD = 200


class Unmatched(code_hosts.CodeHostError):
    """The merge names no task, or a pull request its task does not hold, so whose change it is cannot be told."""

    def __init__(self, what: str) -> None:
        super().__init__(f"{what}, so Muxxy did not merge it. Reload the task's page and try again", retryable=False)


@dataclass(frozen=True)
class Decision:
    """What the gate says of one pull request on Muxxy's own repo."""

    merges: bool
    change: Change
    standing: Standing
    need: Need
    # The task's approval row now, None when it has none.
    row: dict[str, Any] | None = None
    # Whether an approval is what lets it merge: the change needed one, or a sysadmin pressed YOLO on it.
    approved: bool = False
    # Whether it waits anew: the last wait was for another commit, or another person.
    new_wait: bool = False
    # Why an approval it had no longer covers it, and the files that changed since.
    ended: str = ""
    changed: tuple[str, ...] = ()

    @property
    def yolo(self) -> bool:
        """Whether a sysadmin left it to Muxxy's review, which reads its protected files for security first."""
        return self.approved and bool(self.row and self.row["yolo"])

    def clears_protected(self, by_operator: bool) -> bool:
        """Whether its protected files need no security review: a sysadmin read this change and approved it. With YOLO
        the review reads them. For a change that needed nobody, by_operator says the merge under way is one a person
        asked for, which counts only when the person was a sysadmin."""
        if self.approved:
            return not self.yolo
        return by_operator and approvals.pressed_by_sysadmin(self.row, self.change.shown.pr_url)

    @property
    def said(self) -> dict[str, str]:
        """Who may approve it and why it waits, for the task's status."""
        return {"needs": self.need.who, "why": self.need.why}


def on_muxxy(repo: str) -> bool:
    """Whether work in this repo may merge to Muxxy's own, so its merge asks for an approval. Reads the database when
    the deployment cannot say which repo it runs from."""
    return not code_hosts.is_local(repo) and muxxy_devs.is_own(repo)


def ask_standing(task_id: str) -> Standing:
    """Whose change the task's pull request is, worked out afresh by the planner. Any failure raises: an answer that
    lacks a part is no answer."""
    with READS.run():
        return Standing.from_answer(clients.planner(strict=True).change_standing(task_id))


async def standing_of(task_id: str) -> Standing:
    """`ask_standing` for an activity.

    Raises:
        ApplicationError: The planner could not say. Tried again.
    """
    try:
        return await asyncio.to_thread(ask_standing, task_id)
    except Exception as err:  # noqa: BLE001 - whatever failed, nothing merges until the planner says whose it is
        raise ApplicationError(
            f"could not read whose change {task_id} is from the planner: {err}", type="PlannerUnavailable"
        ) from err


def may_approve(conn: psycopg.Connection, approver: Approver, standing: Standing, need: Need) -> bool:
    """Whether this person may approve the change now: a sysadmin any, and a trusted Muxxy dev one that needs no
    sysadmin and that they are no author of. An owner's press on their own change approves nothing it waits for."""
    if approver.approved_as == approvals.OPERATOR_KEY:
        return True
    if approver.approved_as == approvals.SYSADMIN:
        with db.step_as(conn, READS):
            return approver.who in muxxy_devs.sysadmins(conn)
    if approver.approved_as != approvals.TRUSTED_DEV or need.who == change_authors.SYSADMIN:
        return False
    from meta_harness.planner import users

    with db.step_as(conn, READS):
        is_dev = users.role_of(conn, approver.who) == "muxxy_dev"
    return is_dev and approver.who not in standing.authors and trust.level(approver.who, conn) == trust.TRUSTED


def may_approve_workflow(conn: psycopg.Connection, repo: str, who: str) -> bool:
    """Whether this person's approval lets a workflow change be pushed to the repo: anyone's who could give it, and on
    Muxxy's own repo only a sysadmin's, since the workflow runs with the repo's secrets as soon as it is pushed."""
    if not on_muxxy(repo):
        return True
    with db.step_as(conn, READS):
        return who.strip().lower() in muxxy_devs.sysadmins(conn)


async def a_devs(task_id: str) -> bool:
    """Whether the task's change is one to Muxxy's own repo with a Muxxy dev among its authors, or someone Muxxy
    cannot name. Reads the planner only for a task on that repo."""

    def in_muxxy() -> bool:
        with db.session(READS, autocommit=True) as conn:
            task = change_authors.task_of(conn, task_id)
        return task is not None and change_authors.on_muxxy(task)

    if not await asyncio.to_thread(muxxy_devs.holds_changes):
        return False
    return await asyncio.to_thread(in_muxxy) and bool((await standing_of(task_id)).authors)


async def decide(task_id: str, pr_url: str) -> Decision | None:
    """Whether the task's pull request may merge as it is now, None when it is on no repo of Muxxy's own. A change
    that waits is kept as waiting, with what its approver is shown.

    Raises:
        Unmatched: The merge names no task, or a pull request its task does not hold.
        code_hosts.CodeHostError, ApplicationError: What decides it could not be read. Nothing merges.
    """
    repo, _ = code_hosts.pr_number(pr_url)
    if not await asyncio.to_thread(muxxy_devs.is_own, repo):
        return None
    if not task_id:
        raise Unmatched("the pull request belongs to no task")

    def held_by() -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        with db.session(READS, autocommit=True) as conn:
            return change_authors.task_of(conn, task_id), approvals.get(conn, task_id)

    task, row = await asyncio.to_thread(held_by)
    if task is None or (task["pr_url"] or "").rstrip("/").lower() != pr_url.rstrip("/").lower():
        raise Unmatched("the pull request is not the one its task holds")
    standing = await standing_of(task_id)
    if not standing.on_muxxy or standing.task_id != task_id:
        raise Unmatched("the planner does not know it as a change to Muxxy's own repo")
    change = await change_facts.read(pr_url)
    need = standing.need(bool(change.shown.protected))

    def may_still() -> bool:
        if row is None or not row["approved_at"]:
            return False
        approver = Approver(str(row["approved_by"] or ""), str(row["approved_as"] or ""))
        with db.session(READS, autocommit=True) as conn:
            return may_approve(conn, approver, standing, need)

    held = await approvals.standing_for(
        row,
        change.shown,
        standing.words,
        await asyncio.to_thread(may_still),
        lambda before, after: change_facts.moved(change, before, after),
        change_facts.protected,
    )
    if held.stands and (need.who or approvals.is_yolo(row)):
        return Decision(True, change, standing, need, row, approved=True)
    if not need.who:
        return Decision(True, change, standing, need, row)

    def wait() -> tuple[bool, dict[str, Any] | None]:
        with db.session(READS, autocommit=True) as conn:
            new = approvals.wait(
                conn, task_id, need.who, need.why, standing.authors, change.shown, held.why, held.changed
            )
            return new, approvals.get(conn, task_id)

    if change.state == "merged":
        # It merged before this was asked, so nothing waits: the merge that follows says so and merges nothing.
        return Decision(True, change, standing, need, row)
    new, kept = await asyncio.to_thread(wait)
    return Decision(
        False, change, standing, need, kept, new_wait=new and not held.why, ended=held.why, changed=held.changed
    )


def _entry(decision: Decision, moved: Collection[str] | None) -> dict[str, Any] | None:
    """What an approval adds to the owner's trust record: an approved entry for a change its approver passed as they
    first saw it. None for one that was sent back first, and for a YOLO whose review needed a fix (moved: the files
    whose change differs from the one the sysadmin pressed YOLO on, None when that cannot be read)."""
    row = decision.row
    if not decision.approved or row is None or row["sent_back_at"] is not None:
        return None
    if row["yolo"] and (moved is None or moved):
        return None
    return {"why": row["why"] or decision.need.why, "yolo": row["yolo"]}


async def merged(decision: Decision, task_id: str, head_sha: str) -> None:
    """Keeps a merge to Muxxy's own repo: its approval is used, the owner's trust record gains what it adds, and a
    Muxxy dev's earlier change it undoes counts as reverted. Asked twice of one merge, it adds nothing twice."""
    row, standing, change = decision.row, decision.standing, decision.change
    moved: list[str] | None = []
    if decision.yolo and row is not None and row["approved_head"] != head_sha:
        # A YOLO that merged the repair of its own merge commit needed more than its first review.
        same = row["pr_url"] == change.shown.pr_url
        moved = await change_facts.moved(change, row["approved_head"], head_sha) if same else None
    approver = str(row["approved_by"] or "") if row and row["ended_at"] is None and row["approved_at"] else ""
    reviewed_by = approver if approver and approver not in standing.authors else None

    def keep() -> list[trust.Added]:
        with db.session(READS, autocommit=True) as conn, conn.transaction():
            if row is not None:
                approvals.merged(conn, task_id, change.shown.pr_url)
            return trust.merged(
                conn,
                task_id,
                change.shown.pr_url,
                standing.owner if standing.owner in standing.levels else None,
                change.shown.files,
                reviewed_by,
                _entry(decision, moved),
            )

    added = await asyncio.to_thread(keep)
    await asyncio.to_thread(trust.tell, events, added)


def tell_wait(decision: Decision, task_id: str) -> None:
    """Records on the task's timeline that its change waits for approval, once for each commit and approver, and what
    changed when an approval it had no longer covers it."""
    if decision.merges or not (decision.new_wait or decision.ended):
        return
    shown = decision.change.shown
    events.emit(
        "approval_waits",
        {
            "pr_url": shown.pr_url,
            "head_sha": shown.head_sha,
            **decision.said,
            "ended": decision.ended,
            "changed": list(decision.changed)[:FILES_TOLD],
        },
        task_id=task_id,
        event_id=events.stable_id(task_id, "approval_waits", shown.pr_url, shown.head_sha, decision.need.who),
    )


def refused(decision: Decision) -> str:
    """The task's reason for a change that waits, for the log and its record. A page says it in said.py's words."""
    who = "a sysadmin" if decision.need.who == change_authors.SYSADMIN else "a sysadmin or a trusted Muxxy dev"
    ended = f" {decision.ended}" if decision.ended else ""
    return f"held for approval: {who} approves it before it merges ({decision.need.why}).{ended}"


@activity.defn
async def approval_due(request: ApprovalRequest) -> ApprovalDue:
    """Whether a change to Muxxy's own repo whose review passed waits for a person now, whatever its goal's level. An
    empty state leaves the merge to the goal. The merge asks the gate again itself."""
    try:
        decision = await decide(request.task_id, request.pr_url)
    except code_hosts.CodeHostError as err:
        raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err
    if decision is None or (decision.merges and not decision.approved):
        return ApprovalDue()
    if decision.merges:
        return ApprovalDue(APPROVED, **decision.said)
    await asyncio.to_thread(tell_wait, decision, request.task_id)
    return ApprovalDue(WAITS, detail=refused(decision), **decision.said)
