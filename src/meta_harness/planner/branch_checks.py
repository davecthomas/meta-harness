"""A repo's checks on its default branch's newest commit, kept (kept.py) for every part of the planner that reads
them: how long each usually takes, the checks themselves and the commit. Repo health, a task's Checks tab, the last
deploy and the planning prompt read them here, so one read of the code host serves them all and each says the same.

A check that ran on the repo drops the read, and a running check shortens how long it stands. A read that fails
serves the last good one, so every page keeps the usual check times while the code host is down.
"""

import logging
from typing import Any

from meta_harness import code_hosts, kept, work

log = logging.getLogger("meta_harness.planner")

# How long a repo's usual check times are kept before they are read again.
USUAL_CHECKS_SECONDS = 600.0
# While a check on that commit still runs, its state is about to change, so the read is kept this long only: a
# deploy that had finished was shown as "Deploying now" for ten minutes.
RUNNING_CHECKS_SECONDS = 30.0
# How long the last good read of those checks is served when the code host cannot be read.
LAST_GOOD_CHECKS_SECONDS = 3600.0

_answers = kept.Answers()


def checks_kept_for(found: list[dict]) -> float:
    """How long a read of the default branch's checks is kept: briefly while any of them still runs."""
    running = any(check.get("status") != "completed" for check in found)
    return RUNNING_CHECKS_SECONDS if running else USUAL_CHECKS_SECONDS


def kept_for() -> str:
    """Who may be served a kept read of the code host: the caller's audience, and whose access read it."""
    seen = work.current()
    return f"{kept.audience(seen.role, seen.for_user or '')}:{seen.acts_as}"


async def head(repo: str) -> tuple[dict[str, int], list[dict[str, Any]], dict[str, str]]:
    """How long each of the repo's checks usually takes, every check on its default branch's newest commit (the code
    host's check_details), and that commit. The last good read when the code host cannot be read, and nothing when
    it has never been read."""

    async def read() -> tuple[tuple[dict[str, int], list[dict[str, Any]], dict[str, str]], bool]:
        found = await code_hosts.of().check_details(repo, "HEAD")
        # The commit only names the last deploy: the checks stand without it.
        try:
            commit = await code_hosts.of().head_commit(repo)
        except Exception as err:  # noqa: BLE001 - the deploy is shown by its log, with no title
            log.warning("could not read %s's newest commit: %s", repo, err, extra={"problem": "outside"})
            commit = {}
        # How long each check usually takes, worked out where the run's wait for checks reads it too.
        usual = await code_hosts.of().usual_seconds(repo, found)
        return (usual, found, commit), True

    try:
        return await _answers.answer_async(
            (repo,),
            kept_for(),
            read,
            kinds=("repo",),
            seconds=lambda value: checks_kept_for(value[1]),
            last_good=LAST_GOOD_CHECKS_SECONDS,
        )
    except code_hosts.CodeHostError as err:
        log.warning("could not read %s's checks on its default branch: %s", repo, err, extra={"problem": "outside"})
        # The code host failed: the last good read stands in, so every task page keeps the usual check times.
        return _answers.last((repo,), kept_for()) or ({}, [], {})


async def usual_seconds(repo: str) -> dict[str, int]:
    """How long each of the repo's checks usually takes, in seconds, by name (head)."""
    return (await head(repo))[0]


async def names(repo: str) -> list[str]:
    """The names of the repo's own checks, as the code host's check_names gives them from the kept read: what Repo
    health shows and what the planning prompt says each repo runs. A local repo has none, which check_names says
    without a read. They are kept for the read they come from, by its commit and its checks' names, since finding a
    skipped check's name asks the code host again (check_names) and Repo health asks for every repo it shows. So a new
    read, or one that stands in for a failed read, works them out again."""
    if code_hosts.is_local(repo):
        return await code_hosts.of().check_names(repo, None)
    _, found, commit = await head(repo)

    async def read() -> tuple[list[str], bool]:
        return await code_hosts.of().check_names(repo, found), True

    of_read = (str(commit.get("sha") or ""), *sorted(str(check.get("name") or "") for check in found))
    return await _answers.answer_async(
        ("names", repo, *of_read), kept_for(), read, kinds=("repo",), seconds=checks_kept_for(found)
    )
