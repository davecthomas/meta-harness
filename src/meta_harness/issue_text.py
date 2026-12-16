"""What an issue's text says about its task: the paths it names, its acceptance checks, and the rule on paths a
run is given. Read from the text alone, with no call to a code host or a tracker, so every tracker adapter and the
planner read an issue the same way (AGENTS.md).
"""

import re

from meta_harness import prompts

# The prompts paths_rule renders, by the reader of the rule: a review, or the run that writes the change.
PROMPTS = tuple(f"paths-{part}{who}" for who in ("review", "author") for part in ("", "none-", "version-"))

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


def paths_rule(description: str, kind: str) -> str:
    """The prompt's rule about the task's paths, from its description's `Paths:` lines
    (config/prompts/paths-*.txt), and the rule that the version files are always in scope. The version rule
    outranks the paths rule: a review that read the version files as outside the task's paths had authors revert
    the bump the repository requires. kind: task, review, fix. A block of a run's prompt, which the run's
    run_prompt event keeps whole."""
    who = "review" if kind == "review" else "author"
    paths = issue_paths(description)
    rule = prompts.render(f"paths-{who}", paths=", ".join(paths)) if paths else prompts.render(f"paths-none-{who}")
    return prompts.joined(" ", [rule, prompts.render(f"paths-version-{who}")]).text


# The programs a check may start with to be a command when it is not in backticks (is_command). Matched as
# written, in lowercase, so a sentence that starts "Make sure" or "Go to" stays words.
RUNNERS = ("uv", "npm", "pnpm", "npx", "make", "pytest", "cargo", "go")


# The headings whose list items are a ticket's checks, compared in lowercase without a trailing colon.
CHECK_HEADINGS = (
    "acceptance checks",  # the heading Muxxy writes and asks for
    "more acceptance checks",  # where the planner adds checks to an issue whose own checks it doubted
    "acceptance criteria",  # the usual name in other trackers' templates
    "tests",  # people list the tests that prove the work under this
    "checks",  # the short form of the first
    "done when",  # a list of outcomes that end the work
    "definition of done",  # the same, in agile teams' words
)


def checks_as_written(body: str) -> list[str]:
    """The list items under a heading in CHECK_HEADINGS, backticks kept, in any case and with or without a
    trailing colon. Whether a check is a command is read from these (is_command), since the backticks are what
    mark one."""
    checks: list[str] = []
    in_section = False
    for line in body.splitlines():
        if line.startswith("#"):
            in_section = line.lstrip("#").strip().rstrip(":").strip().lower() in CHECK_HEADINGS
            continue
        item = re.match(r"^\s*[-*]\s+(?:\[[ xX]\]\s+)?(.+)$", line)
        if in_section and item:
            checks.append(item.group(1).strip())
    return checks


def acceptance_checks(body: str) -> list[str]:
    """The checks under the acceptance checks headings (checks_as_written), with backticks removed."""
    return [check.strip("`") for check in checks_as_written(body)]


def is_command(check: str) -> bool:
    """Whether a check as written (checks_as_written) is a command to run, not words: it starts with a code span,
    or with one of RUNNERS. Read before the backticks go, since without them `uv run pytest -q tests/approvals`
    reads like a sentence about approvals."""
    words = check.split()
    return bool(words) and (words[0].startswith("`") or words[0] in RUNNERS)
