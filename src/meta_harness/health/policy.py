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


def action(problem: dict[str, Any], filing: str) -> Action | None:
    """Return the human action, if any. An optional filing button is not a request."""
    state, kind = problem.get("state"), problem.get("kind")
    if not applying(problem) or state == rules.DISMISSED:
        return None
    failed = bool(problem.get("filing_error") or problem.get("fix_error"))
    if kind == rules.DEPLOY:
        return "card" if failed else None

    system = outside.classify(str(problem.get("message") or ""))
    ours = system is not None and system.ours
    if ours and (problem.get("counts") or {}).get("day"):
        return system
    buttons = problem.get("buttons") or ()
    if "send" in buttons and filing != "off":
        return "send"
    if state in (rules.FIXING, rules.FIX_MERGED, rules.VERIFIED):
        return "card" if failed else None
    verdict = (problem.get("check") or {}).get("verdict")
    high = problem.get("priority") == rules.HIGH
    if kind != rules.DEFECT or verdict == rules.NOT_A_BUG:
        return "card" if failed or ours or kind == rules.SETUP else None
    # Reopening a closed issue or replacing a missing one is a repair decision, even at normal priority.
    if "file_issue" in buttons and filing != "off":
        if verdict == rules.UNSURE and (high or state == rules.FILED or failed):
            return "file"
        if state == rules.FILED:
            return "card"
        if high and (filing == "ask" or problem.get("filing_error") or problem.get("filing_waits")):
            return "file"
    if not high:
        return "card" if failed or ours else None
    if filing == "off" and state in (rules.SEEN, rules.SUGGESTED):
        return "high"
    if failed or ours or state in (rules.SUGGESTED, rules.REGRESSED) or problem.get("refiled"):
        return "card"
    return "card" if state == rules.FILED and not problem.get("goal_id") else None
