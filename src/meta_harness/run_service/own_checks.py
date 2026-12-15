"""A repo's own checks, as the coding, fix and planning prompts are told them (docs/technical-design.md, "Tests in
a run").

A repo's own checks are the checks on the newest commit of its default branch (`check_names`), the ones Repo
health shows. The prompts say only that: some of them, such as a deploy job, may run only on that branch. The
repo's checks run again on every push to a pull request, and the whole test suite is theirs to run: a run tests
what it changed and leaves the suite to them, even when an acceptance check names it. A repo with none has no other
runner: a run there runs each acceptance check itself.

The read has three answers: the repo's checks by name, none, or a read that failed. A failed read is logged as a
warning and taken as none. The run then runs its acceptance checks itself, which costs time and misses nothing,
and no task fails to start for it.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence

from meta_harness import code_hosts, prompts

log = logging.getLogger("meta_harness.run_service")

# How long a run's prompt waits for the code host to name a repo's own checks. The prompt's activity has 30 seconds
# in all; past this, the repo is taken to have none.
READ_SECONDS = 10.0
# The two kinds of run that test what they change: a task's coding run and a fix round.
TASK, FIX = "task", "fix"


async def names(repo: str, read: Callable[[str], Awaitable[list[str]]] | None = None) -> list[str]:
    """The names of the repo's own checks, or none when it runs none or the code host cannot be read in
    READ_SECONDS. read: the planner's kept read of them (planner/branch_checks.py), awaited whole, since other
    readers share it; the code host's own read when not given."""
    try:
        if read is not None:
            return list(await read(repo))
        return list(await asyncio.wait_for(code_hosts.of().check_names(repo), READ_SECONDS))
    except (code_hosts.CodeHostError, TimeoutError) as err:
        log.warning(
            "could not read which checks %s runs on the code host, so a run there runs its acceptance checks: %s",
            repo,
            str(err) or "it took too long",
            extra={"problem": "outside"},
        )
    except Exception as err:  # noqa: BLE001 - a repo taken to have none costs a run time and misses nothing
        log.warning(
            "the read of %s's own checks broke, so a run there runs its acceptance checks: %s: %s",
            repo,
            type(err).__name__,
            err,
            extra={"problem": "defect"},
        )
    return []


def fact(repo: str, own: Sequence[str]) -> prompts.Prompt:
    """The repo's own checks by name, or that Muxxy knows of none: the one sentence the coding, fix and planning
    prompts each give it with."""
    if own:
        return prompts.render("own-checks", repo=repo, checks=", ".join(own))
    return prompts.render("own-checks-none", repo=repo)


def tests(kind: str, own: Sequence[str]) -> prompts.Prompt:
    """What a coding run or a fix round runs besides the tests of the files it changed. With checks of its own, a
    coding run runs each acceptance check narrower than the whole suite, and a fix round leaves the rest to them.
    With none, either runs each acceptance check."""
    if kind not in (TASK, FIX):
        raise ValueError(
            f"no test rule for a {kind} run: only a coding run and a fix round test what they change. "
            "Ask for own_checks.TASK or own_checks.FIX"
        )
    if not own:
        return prompts.render("own-checks-none-run")
    return prompts.render("own-checks-task") if kind == TASK else prompts.render("own-checks-fix")


def listed(checks: Sequence[str], own: Sequence[str]) -> prompts.Piece:
    """The acceptance checks as a run's prompt lists them. When none were given, a repo with checks of its own says
    only that, and a repo with none tells the run to run its tests."""
    if checks:
        return "\n".join(f"- {check}" for check in checks)
    return prompts.render("checks-none-own") if own else prompts.render("checks-none")


def values(kind: str, repo: str, own: Sequence[str], checks: Sequence[str]) -> dict[str, prompts.Piece]:
    """What a coding or fix prompt is given about tests: its acceptance checks, the repo's own checks, and what the
    run runs itself."""
    return {"checks": listed(checks, own), "own_checks": fact(repo, own), "tests": tests(kind, own)}
