"""The rule for a picked issue's ref: whether it can be one of a goal's issues, and how the goal holds it.

A ref is refused when it is of another tracker than the goal's, when its tracker cannot say whose it is, or when
its repo is not one of the goal's. A GitHub ref is spelled with its repo as the registry spells it, so one issue
has one ref whatever case was typed. Goal create, Add issues, drafts, the scope need, the spec ref and Find issues
all ask this rule, so a ref one of them takes, the others take too, and a refusal reads the same in each.
"""

from collections.abc import Callable, Iterable
from typing import Any, NamedTuple

from meta_harness.trackers import registry as tracker_registry
from meta_harness.trackers.base import TrackerError
from meta_harness.trackers.github import parse_ref

# The tracker for a goal, or a goal to be: (tracker's name, its repos, what it tells the tracker) to the tracker.
Bind = Callable[[str | None, list[str], dict | None], Any]


class Answer(NamedTuple):
    """What the rule says of one ref. ref: as the goal holds it once taken, else as given. repo: its repo as the
    registry spells it, when taken. refused: why it cannot be taken, without the issue's name; empty when it can."""

    ref: str
    repo: str = ""
    refused: str = ""

    def why(self, name: str = "") -> str:
        """Why the issue cannot be taken, naming it as the asker did (its ref by default); empty when it can. Goal
        create names the ref it was sent, and Find issues the key that was typed."""
        return f"{name or self.ref} {self.refused}" if self.refused else ""


def reader(tracker: Any, bound_tracker: Bind, scheme: str | None, repos: list[str], settings: dict | None) -> Any:
    """The tracker that reads a goal's issues: the goal's own, bound to its repos and what it tells the tracker,
    or the only tracker of a planner built with one."""
    return bound_tracker(scheme, repos, settings) if hasattr(tracker, "named") else tracker


def answers(
    refs: Iterable[str],
    goal_repos: list[str],
    tracker: Any,
    bound_tracker: Bind,
    scheme: str | None = None,
    settings: dict | None = None,
) -> dict[str, Answer]:
    """Each ref given, once, with the rule's answer. scheme: the goal's tracker, since a goal's issues are all in
    one tracker. settings: what the goal tells its tracker, which says whether an issue is one of its (a Jira
    issue of its project). tracker: the planner's trackers; bound_tracker gives the goal's.

    Raises:
        YoursToFix: What the goal tells its tracker cannot be used (bound_tracker's refusal).
    """
    allowed = {name.lower(): name for name in goal_repos}
    source = reader(tracker, bound_tracker, scheme, goal_repos, settings)
    return {ref: _answer(ref, allowed, tracker, source, scheme) for ref in dict.fromkeys(refs)}


def _answer(ref: str, allowed: dict[str, str], tracker: Any, source: Any, scheme: str | None) -> Answer:
    # A task kept in the meta-harness may join any goal, whatever its tracker.
    kept = hasattr(tracker, "adapter") and ref.startswith(f"{tracker_registry.OWN.scheme}:")
    if scheme and hasattr(tracker, "named") and not kept and not ref.startswith(f"{scheme}:"):
        return Answer(ref, refused=f"is not a {scheme} issue, and the goal's tracker is {scheme}")
    try:
        # The tracker the ref names says which repo the issue's work is done in.
        whose = tracker.named(tracker_registry.OWN.scheme) if kept else source
        repo = whose.repo_of(ref) if hasattr(whose, "repo_of") else parse_ref(ref)[0]
    except (ValueError, TrackerError) as err:
        return Answer(ref, refused=f"cannot be one of the goal's issues: {err}")
    spelled = allowed.get(repo.lower())
    if spelled is None:
        return Answer(ref, refused=f"is in {repo}, which is not one of the goal's repos")
    # The repo's name as the registry spells it, so one issue has one ref whatever case was typed.
    if ref.startswith("github:"):
        ref = f"github:{spelled}#{parse_ref(ref)[1]}"
    return Answer(ref, spelled)
