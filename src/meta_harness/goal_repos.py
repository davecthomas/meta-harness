"""Which of a goal's repos a piece of work uses. Every such choice is made here, so a goal's repos are read one way
(docs/specs/repos-across-an-account.md); tests/test_goal_repos.py fails code elsewhere that indexes them."""

from collections.abc import Sequence


def item_repo(repos: Sequence[str], named: str | None = None) -> str:
    """The repo an issue, a draft or a cost belongs to: the one it names, else the goal's first, else "" for a
    goal with no repos. The first stands in for an item that names none, so the tracker lists it and the sweep
    finds it."""
    if named:
        return named
    return repos[0] if repos else ""


def run_repos(repos: Sequence[str]) -> tuple[str, list[str]]:
    """The repo a planning or plan review run works in, at /workspace, and the repos it reads besides: the
    goal's first, and none."""
    return item_repo(repos), []
