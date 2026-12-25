"""What an issue makes of its task: the task's text, and whether its work may start where the issue stands now.

A goal's intake makes a task from an issue (sweep.py), and every later start of that task takes the issue as it is then
(refresh.py). Both build the task here, so the two never read one issue two ways."""

from typing import Any

from meta_harness import code_hosts, outside
from meta_harness.planner import copies, repos, splits
from meta_harness.planner.tracker import Issue, task_text

TASK_TYPES = {"bug", "feature", "refactor", "dependency", "test", "security", "docs"}


def task_type_for(issue: Issue) -> str:
    """The type of the issue's task: its `type:` label's, else a bug."""
    for label in issue.labels:
        kind = label.removeprefix("type:")
        if label.startswith("type:") and kind in TASK_TYPES:
            return kind
    return "bug"


def checks_of(issue: Issue, repo: str) -> list[str]:
    """The checks its work must pass: its own, else the repo's as the goal's owner set them, else the registry's
    (repos.settings)."""
    return issue.checks or repos.settings(repo).default_checks


def text_of(issue: Issue, repo: str, link: dict[str, Any] | None) -> dict[str, Any]:
    """What the task says, from what its issue says: every field an edit of the issue changes. An issue whose split a
    person undid names the parts done already, so its task does not redo them. link: the goal's link of the issue."""
    return {
        "title": task_text(issue.title)[:300],
        "description": splits.with_done_parts(
            task_text(issue.body).strip() or task_text(issue.title), (link or {}).get("split_undone")
        ),
        "acceptance_checks": checks_of(issue, repo),
        "paths": issue.paths or None,
        "words": copies.issue_words(issue.title, issue.body),
    }


async def no_access(repo: str, paths: list[str]) -> tuple[str, outside.System | None]:
    """Why the goal's work may not change the workflow files these paths name, or "" when it may or they name none. An
    issue that changes one runs only where the goal's access may push one: without it the task would run to the end and
    fail at the push, which asks the same rule (code_hosts.workflow_files). A person still approves the change itself
    before it is pushed (tasks/workflow_changes.py). With it comes the system that did not answer, when that is all the
    reason: nothing then says that the access is missing, so no person is asked for it."""
    files = code_hosts.workflow_files(paths)
    if not files:
        return "", None
    named = ", ".join(files[:3])
    try:
        refused = await code_hosts.of().why_no_workflows(repo)
    except code_hosts.CodeHostError as err:
        system = outside.classify(err) or outside.BY_ID["github_api"]
        outside.gave_up(system, str(err))
        return (
            f"it changes {named}, and whether Muxxy may change a workflow file here could not be read yet ({err})",
            system,
        )
    if not refused:
        return "", None
    return (
        f"it changes {named}, and Muxxy may not change a workflow file: {refused}. "
        "Or take the workflow file out of its Paths if the rest stands without it"
    ), None
