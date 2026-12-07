"""How finely the planner divides work: the rule the planner, the sizer and a Split draft all follow.

VL-15040 asked for 7 to 9 tasks and became 32. The planner wrote about 8; the sizer called each large because
it touched many files, and two resize rounds split each one about four ways. Each task is a pull request with
the full checks, so a split past what a review needs costs checks, waits and conflicts for nothing.

So one rule says when work is too large, and one number says how many tasks an issue may become: the planning
configuration's `max_split_parts`. A plan that splits an issue into more is not approvable (plans.problems), and
the Settings page shows the number with the rule beside it (GET /v1/me/defaults).
"""

from typing import Any

from meta_harness import prompts
from meta_harness.config import store as config_store

# How many tasks one issue may become, unless the planning configuration's max_split_parts says.
DEFAULT_MAX_PARTS = 8
# The most the setting may name: past it, one issue's tasks are one pull request each for no review's sake.
MOST_PARTS = 20
KEY = "max_split_parts"

# The rule's text, in config/prompts: when work is too large for one task, how many tasks an issue may become,
# and how an issue's own words on dividing its work are taken.
PROMPTS = ("split-too-large", "split-at-most", "split-issue-says")


def max_parts(config: dict[str, Any] | None = None) -> int:
    """How many tasks one issue may become. A configuration that names none, or names a bad value, gets the
    default: `check` reports the bad value, and the limit is never left off."""
    if config is None:
        config = config_store.current_document("planning")
    value = config.get(KEY, DEFAULT_MAX_PARTS)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MOST_PARTS:
        return DEFAULT_MAX_PARTS
    return value


def check(config: dict[str, Any]) -> list[str]:
    """What is wrong with the setting, for the planning configuration's check; empty when it is fine or absent."""
    if KEY not in config:
        return []
    value = config[KEY]
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MOST_PARTS:
        return [f"{KEY} must be a whole number from 1 to {MOST_PARTS}: how many tasks one issue may become"]
    return []


def prompt_lines(parts: int) -> list[str]:
    """The rule as a model that plans, sizes or splits work is told it."""
    return [
        prompts.render("split-too-large").text,
        prompts.render("split-at-most", parts=str(parts)).text,
        prompts.render("split-issue-says").text,
    ]
