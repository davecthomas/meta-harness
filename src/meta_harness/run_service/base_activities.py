"""bring_base: the base's newest commits come into a pull request's branch before a review reads it.

A review used to read the branch as it stood, and only the merge after a clean verdict found that the base had
moved under it. A conflict then cost a fix run and a whole new review, which could ask for changes the
verdict before it had not: a pull request could pass review again and again and never merge. So the loop
brings the base in first. A clean review is then of a commit that merges at once, and a conflict is found,
and resolved, before any review is spent on a commit that could not merge.
"""

import asyncio

from temporalio import activity
from temporalio.exceptions import ApplicationError

from meta_harness.run_service import change_gate, provenance
from meta_harness import code_hosts, db
from meta_harness.said import capped
from meta_harness.run_service.shared import BaseRequest, MergeResult
from meta_harness.stop_steps import stops


async def same_work(repo: str, base: str, before: str, after: str) -> bool:
    """Whether a commit that no workflow made left the pull request's work as it was before, as a person's merge of the
    base does. False when the code host cannot say, so the commit counts as new work."""
    if code_hosts.is_local(repo):
        return False
    try:
        return await code_hosts.of().same_diff(repo, base, before, after)
    except code_hosts.CodeHostError as err:
        activity.logger.warning(
            "the pull request's change at %s could not be compared with the one at %s, so it counts as new work: %s",
            after[:12],
            before[:12],
            err,
            extra={"problem": "outside"},
        )
        return False


async def stands_at(task_id: str, repo: str, base: str, pr_url: str, head: str) -> stops.Commits:
    """Where the task's pull request stands at a head that no workflow of it saw move: its last commit that changed the
    work is the one the task's row holds, unless the head has moved since and brought more than its base in (same_work).
    It is the head when the store cannot say, since only the record of a stop reads it."""
    try:
        stood = await asyncio.to_thread(_stood_at, task_id, pr_url)
    except Exception as err:  # noqa: BLE001 - only the record of a later stop is less exact
        activity.logger.warning(
            "the last commit that changed the work of %s's pull request could not be read: %s",
            task_id,
            err,
            extra={"problem": "outside"},
        )
        stood = None
    if stood is not None and (stood.head == head or await same_work(repo, base, stood.head, head)):
        return stops.Commits(head, stood.work)
    return stops.Commits(head, head)


def _stood_at(task_id: str, pr_url: str) -> stops.Commits | None:
    with db.session(autocommit=True) as conn:
        return stops.pull_at(conn, task_id, pr_url)


@activity.defn
async def bring_base(request: BaseRequest) -> MergeResult:
    """Brings the base into the pull request's branch. state is current (the branch holds the base's newest
    commit), head_changed (the base came in, and head_sha is the new head) or conflict (it does not merge in
    cleanly, and a fix run must resolve it). A local repo has no pull request to bring a base into: current."""
    if code_hosts.is_local(request.repo):
        return MergeResult(state="current", head_sha=request.head_sha)
    brought_by = provenance.Provenance(provenance.COMMIT, task=request.task_id)
    same = False
    try:
        repo, number = code_hosts.pr_number(request.pr_url)
        state, _, head, detail = await code_hosts.of().bring_base_in(
            repo, number, request.base, request.head_sha, provenance=brought_by
        )
        if state == "head_changed" and head:
            if detail.startswith(code_hosts.BROUGHT):
                await change_gate.keep_base(request.task_id, repo, head)
            same = await code_hosts.of().same_diff(repo, request.base, request.head_sha, head)
    except code_hosts.CodeHostError as err:
        raise ApplicationError(str(err), type="CodeHostError", non_retryable=not err.retryable) from err
    activity.logger.info("bring_base: %s at %s: %s %s", request.pr_url, request.head_sha[:12], state, detail)
    return MergeResult(state=state, head_sha=head, detail=capped(detail), same_diff=same)
