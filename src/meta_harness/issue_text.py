"""What an issue's text says about its task: the paths it names, its acceptance checks, and the rule on paths a
run is given. Read from the text alone, with no call to a code host or a tracker, so every tracker adapter and the
planner read an issue the same way (docs/specs/service-classes/09-code-host.md).
"""

import re

# "Paths: console/src/features/goals, src/meta_harness/planner" lines in an issue body.
PATHS_LINE = re.compile(r"^\s*paths:\s*(.+)$", re.IGNORECASE | re.MULTILINE)


def issue_paths(body: str) -> list[str]:
    """The paths a body's `Paths:` lines name, comma-separated, without backticks or leading and trailing
    slashes, in order and once each."""
    found: list[str] = []
    for line in PATHS_LINE.findall(body or ""):
        for item in line.split(","):
            path = item.strip().strip("`").strip().removeprefix("./").strip("/")
            if path and path not in found:
                found.append(path)
    return found


# The version rule outranks the paths rule: a review that read the version files as outside the task's paths had
# authors revert the bump the repository requires.
VERSION_RULE = {
    "review": (
        "The repository's own versioning rule, in its AGENTS.md, decides about its version files, whatever the "
        "task's paths say: a version change that rule asks for is never a finding, and one it forbids (as when "
        "it says the version is set at merge, not in a pull request), or a missing one it requires, is."
    ),
    "author": (
        "The repository's own versioning rule, in its AGENTS.md, decides about its version files, whatever the "
        "task's paths say: change them only as that rule says, and not at all when it says the version is set at "
        "merge, not in a pull request."
    ),
}


def paths_rule(description: str, kind: str) -> str:
    """The prompt's rule about the task's paths, from its description's `Paths:` lines, and the rule that the
    version files are always in scope. kind: task, review, fix."""
    paths = issue_paths(description)
    version = VERSION_RULE["review" if kind == "review" else "author"]
    if not paths:
        rule = (
            "The task names no paths, so the change should stay in the files the task is about."
            if kind == "review"
            else "Touch a file the task is not about only when the task cannot be done without it, and say so in your summary."
        )
        return f"{rule} {version}"
    listed = ", ".join(paths)
    if kind == "review":
        return (
            f"The task names its paths: {listed}. A changed file outside them, with no reason for it in the pull "
            f"request's summary, is a finding. {version}"
        )
    return (
        f"Keep to the task's paths: {listed}. Change a file outside them only when the task cannot be done "
        f"without it, and say why in your summary. {version}"
    )


def acceptance_checks(body: str) -> list[str]:
    """The list items under a `## Acceptance checks` or `## More acceptance checks` heading, with backticks
    removed. The second heading is where the planner adds checks to an issue whose own checks it doubted."""
    checks: list[str] = []
    in_section = False
    for line in body.splitlines():
        if line.startswith("#"):
            in_section = line.lstrip("#").strip().lower() in ("acceptance checks", "more acceptance checks")
            continue
        item = re.match(r"^\s*[-*]\s+(?:\[[ xX]\]\s+)?(.+)$", line)
        if in_section and item:
            checks.append(item.group(1).strip().strip("`"))
    return checks
