"""bring_base: the base's newest commits come into a pull request's branch before a review reads it.

A review used to read the branch as it stood, and only the merge after a clean verdict found that the base had
moved under it. A conflict then cost a fix run and a whole new review, which could ask for changes the
verdict before it had not: a pull request could pass review again and again and never merge. So the loop
brings the base in first. A clean review is then of a commit that merges at once, and a conflict is found,
and resolved, before any review is spent on a commit that could not merge.
"""

from temporalio import activity
from temporalio.exceptions import ApplicationError

from meta_harness.run_service import change_gate, provenance
from meta_harness import code_hosts
from meta_harness.said import capped
from meta_harness.run_service.shared import BaseRequest, MergeResult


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
