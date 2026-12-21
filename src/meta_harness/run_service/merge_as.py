"""Whose GitHub access makes the last call of a merge to Muxxy's own repo: the call that merges, and no other.

A Muxxy dev's change is the GitHub App's work on GitHub: the App pushes it, opens its pull request, comments on it,
brings the base in and merges it. When a sysadmin approved the change (Merge now or YOLO), the merge is theirs, so that
one call uses their own connection and GitHub shows them as the one who merged it. When a trusted Muxxy dev approved
it, or nobody had to, the App makes it too.

This is the one place that gives a call a person's connection past `acting.of` and `acting.for_repo`. It goes by the
gate's decision for this merge (change_gate.py) and nothing a request says, and `merge_pull_request` takes it as
`merges_as` for its merge call alone (tests/run_service/test_merge_as.py).

A sysadmin may merge past the repo's rules on GitHub, and the App may not. So GitHub is first asked, as the App,
whether the rules and required checks hold, and while they do not the App asks for the merge and GitHub refuses it as
for any other. The App makes it too when the sysadmin has no connection that works here. The task's timeline then says
whose approval it was (`merged_on_approval`).
"""

import asyncio
import logging
from dataclasses import dataclass

from meta_harness import acting, code_hosts, work
from meta_harness.planner import muxxy_devs
from meta_harness.run_service import change_gate, events, provenance
from meta_harness.run_service.shared import MergeRequest
from meta_harness.tasks import approvals

log = logging.getLogger("meta_harness.run_service")
# What GitHub answers a person whose token it no longer takes, or whose account cannot merge there. None: there was no
# token to send.
NO_ACCESS = (None, 401, 403, 404)


def approver(gate: change_gate.Decision | None) -> str:
    """The sysadmin whose approval is what lets this change merge, "" when no sysadmin's is."""
    if gate is None or not gate.approved or gate.row is None or gate.row["approved_as"] not in approvals.AS_SYSADMIN:
        return ""
    return str(gate.row["approved_by"] or "")


@dataclass(frozen=True)
class Merge:
    """What GitHub answered to a merge: the answer of `code_hosts.CodeHost.merge_pull_request`. approved_by: the
    sysadmin whose approval it landed on without their own connection, "" for any other. merged_as: whose connection
    made that one, "" for the GitHub App."""

    answer: tuple[str, str, str, str]
    approved_by: str = ""
    merged_as: str = ""


async def merge(
    request: MergeRequest,
    gate: change_gate.Decision | None,
    repo: str,
    number: int,
    signed: provenance.Provenance,
) -> Merge:
    """Merges the pull request. The last call is the approving sysadmin's when the gate's decision says one approved
    it, else the work's own.

    Raises:
        code_hosts.CodeHostError: GitHub could not be asked, or refused for another reason than whose access it was.
    """

    async def ask(**whose: str) -> tuple[str, str, str, str]:
        return await code_hosts.of().merge_pull_request(
            repo, number, request.head_sha, request.base, request.kind, provenance=signed, **whose
        )

    who = approver(gate)
    if gate is None or not who or not muxxy_devs.on_muxxy([repo]):
        return Merge(await ask())
    own = await asyncio.to_thread(acting.for_repo, work.current().acts_as, repo)
    if own.lower() == who.lower():
        # Their own goal: every call of it is theirs already.
        return Merge(await ask())
    if theirs := await asyncio.to_thread(acting.for_approved_merge, who):
        try:
            answer = await ask(merges_as=theirs)
        except code_hosts.CodeHostError as err:
            if err.retryable or err.status not in NO_ACCESS:
                raise
            log.info("%s: the approving sysadmin's GitHub connection cannot merge it: %s", request.pr_url, err)
        else:
            if answer[0] != code_hosts.NOT_CLEAR:
                return Merge(answer)
    answer = await ask()
    if answer[0] != "merged" or gate.change.state == "merged":
        # One that had merged before this was asked was an earlier try's, and only that try knew whose access made it.
        return Merge(answer)
    return Merge(answer, who, own)


def tell(made: Merge | None, request: MergeRequest) -> None:
    """Records on the task's timeline whose approval the merge landed on, when their own connection did not make it."""
    if made is None or not made.approved_by:
        return
    events.emit(
        "merged_on_approval",
        {"pr_url": request.pr_url, "approved_by": made.approved_by, "merged_as": made.merged_as},
        task_id=request.task_id,
        event_id=events.stable_id(request.task_id, "merged_on_approval", request.pr_url),
    )
