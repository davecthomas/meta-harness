"""How finely the planner divides work: the rule the planner, the sizer and a Split draft all follow.

VL-15040 asked for 7 to 9 tasks and became 32. The planner wrote about 8; the sizer called each large because
it touched many files, and two resize rounds split each one about four ways. Each task is a pull request with
the full checks, so a split past what a review needs costs checks, waits and conflicts for nothing.

So one rule says when work is too large, and one number says how many tasks an issue may become: Most tasks from
one issue, on the Advanced settings (config/advanced.py `max_split_parts`, at most 20: past it, one issue's tasks
are one pull request each for no review's sake). A plan that splits an issue into more is not approvable
(plans.problems), and the Settings page shows the number with the rule beside it (GET /v1/me/defaults).
"""

from typing import Any

from meta_harness import prompts

# How many tasks one issue may become when the Advanced settings leave it out (config/advanced.py holds the same).
DEFAULT_MAX_PARTS = 8
KEY = "max_split_parts"

# The rule's text, in config/prompts: when work is too large for one task, how many tasks an issue may become,
# and how an issue's own words on dividing its work are taken.
PROMPTS = ("split-too-large", "split-at-most", "split-issue-says")


def max_parts() -> int:
    """How many tasks one issue may become: Most tasks from one issue, read now. A stored value the Advanced check
    refuses reads as the default, so the limit is never left off."""
    from meta_harness.config import advanced

    return int(advanced.value(KEY))


def check(config: dict[str, Any]) -> list[str]:
    """What is wrong with the planning configuration's old `max_split_parts`, which moved to the Advanced settings:
    only its type, until a later change removes the key. Empty when it is fine or absent."""
    if KEY not in config:
        return []
    value = config[KEY]
    if isinstance(value, bool) or not isinstance(value, int):
        return [f"{KEY} must be a whole number: how many tasks one issue may become"]
    return []


def prompt_lines(parts: int) -> list[prompts.Prompt]:
    """The rule as a model that plans, sizes or splits work is told it."""
    return [
        prompts.render("split-too-large"),
        prompts.render("split-at-most", parts=str(parts)),
        prompts.render("split-issue-says"),
    ]
