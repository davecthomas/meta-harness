"""Which of a goal's repos a piece of work uses. Every such choice is made here, so a goal's repos are read one way
(docs/technical-design.md, "Picking repos"); tests/test_goal_repos.py fails code elsewhere that indexes them."""

from collections.abc import Iterable, Sequence


def item_repo(repos: Sequence[str], named: str | None = None) -> str:
    """The repo an issue, a draft or a cost belongs to: the one it names, else the goal's first, else "" for a
    goal with no repos. The first stands in for an item that names none, so the tracker lists it and the sweep
    finds it."""
    if named:
        return named
    return repos[0] if repos else ""


def among(repos: Sequence[str], named: Iterable[str]) -> list[str]:
    """The goal's repos a piece of work names, in the order named and spelled as the goal has them. A name that is
    none of the goal's repos is dropped, so what a model wrote names no repo the goal lacks."""
    spelled = {repo.lower(): repo for repo in repos}
    return list(dict.fromkeys(spelled[name.lower()] for name in named if name.lower() in spelled))


def run_repos(repos: Sequence[str]) -> tuple[str, list[str]]:
    """The repo a planning or plan review run works in, at /workspace, and the repos it reads besides: the
    goal's first, and the rest, each cloned read-only at /repos/<owner>/<name>."""
    return item_repo(repos), list(repos[1:])


def where_others(repos: Sequence[str]) -> str:
    """The sentence that says where each repo besides the first is in a run's sandbox, with a leading space, or
    "" for a goal of one repo."""
    return "".join(f" {repo} is read-only at /repos/{repo}." for repo in run_repos(repos)[1])
