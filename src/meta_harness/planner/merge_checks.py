"""A merged task's checks as the task judges them, for the console's Checks tab.

A merge to the default branch cancels the checks still running on the merge before it, and that merge's
deploy then fails for want of them. Neither is the earlier merge's failure: the newer commit's run covers its
code too. The task's merge wait already judges a check that did not pass by the same check on the branch's
newest commit (`run_service.activities._merge_runs`); this does the same for what the operator reads, so a
replaced run shows the run that replaced it, not a red "failed".
"""

from typing import Any

from meta_harness import code_hosts
from meta_harness.supervisor import failures


async def judged(repo: str, merge_sha: str, checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The merge commit's checks, with each one that did not pass swapped for the same check on the default
    branch's newest commit when that commit holds the merge. A swapped check carries `replaced`: the commit and
    how the run it stands in for ended. One the newer commit holds (failures.newer_holds, as the task's wait asks it),
    with no newer run yet, shows as queued (code_hosts.merge_check_as_judged)."""
    unpassed = [c for c in checks if c["status"] == "completed" and c.get("ended") != code_hosts.PASSED]
    if not unpassed:
        return checks
    newest = await code_hosts.of().newest_containing(repo, "HEAD", merge_sha)
    if not newest or newest == merge_sha:
        return checks
    later = {c["name"]: c for c in await code_hosts.of().check_details(repo, newest)}
    return [
        code_hosts.merge_check_as_judged(
            check,
            merge_sha,
            later.get(check["name"]),
            failures.newer_holds(check.get("ended"), check.get("stop") or ""),
        )
        if check in unpassed
        else check
        for check in checks
    ]
