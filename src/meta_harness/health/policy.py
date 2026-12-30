"""Which current problems need a person, for both the Health page and Needs you."""

from typing import Any, Literal

from meta_harness import outside
from meta_harness.health import rules

# A card alone needs attention on Health. Needs you groups internal failures by system
# and high defects by filing mode. Setup has its own settings actions.
Action = Literal["card", "file", "send", "high"] | outside.System


def applying(problem: dict[str, Any]) -> bool:
    """Whether the last sweep still considers this problem current."""
    return problem.get("applies") is not False


def current(problem: dict[str, Any]) -> bool:
    """Only a current, undismissed problem can ask for help or stand for another problem."""
    return applying(problem) and problem.get("state") != rules.DISMISSED


def cleared(problem: dict[str, Any]) -> bool:
    """Whether the check found no defect to file for this report."""
    return (problem.get("check") or {}).get("verdict") == rules.NOT_A_BUG


def action(problem: dict[str, Any], filing: str) -> Action | None:
    """Return the human action, if any. An optional filing button is not a request."""
    if not current(problem):
        return None
    state, kind = problem.get("state"), problem.get("kind")
    failed = bool(problem.get("filing_error") or problem.get("fix_error"))
    if kind == rules.DEPLOY:
        return "card" if failed else None

    buttons = problem.get("buttons") or ()
    if "send" in buttons and filing != "off":
        return "send"
    system = outside.classify(str(problem.get("message") or ""))
    if system is not None and system.ours and (problem.get("counts") or {}).get("day"):
        return system
    if state in (rules.FIXING, rules.FIX_MERGED, rules.VERIFIED):
        return "card" if failed else None
    if kind == rules.SETUP or (system is not None and system.ours):
        return "card"
    if kind != rules.DEFECT or cleared(problem) or problem.get("priority") != rules.HIGH:
        return "card" if failed else None
    if filing == "off" and state in (rules.SEEN, rules.SUGGESTED):
        return "high"
    if "file_issue" in buttons and filing != "off":
        unfiled = filing == "ask" or problem.get("filing_error") or problem.get("filing_waits")
        if (problem.get("check") or {}).get("verdict") == rules.UNSURE or (state == rules.SUGGESTED and unfiled):
            return "file"
        return "card"
    if failed or state in (rules.SUGGESTED, rules.REGRESSED) or problem.get("refiled"):
        return "card"
    return "card" if state == rules.FILED and not problem.get("goal_id") else None
