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


def has_issue(problem: dict[str, Any]) -> bool:
    """A current open issue or a fix underway covers a duplicate filing, never a repair decision."""
    issue = problem.get("issue") or {}
    return (
        applying(problem)
        and problem.get("kind") == rules.DEFECT
        and problem.get("state") in (rules.FILED, rules.FIXING, rules.FIX_MERGED)
        and bool(issue.get("ref"))
        and not issue.get("missing")
        and not issue.get("closed_as")
    )


def action(problem: dict[str, Any], filing: str) -> Action | None:
    """Return the human action, if any. An optional filing button is not a request."""
    state, kind = problem.get("state"), problem.get("kind")
    if not applying(problem) or state == rules.DISMISSED:
        return None
    failed = bool(problem.get("filing_error") or problem.get("fix_error"))
    if kind == rules.DEPLOY:
        return "card" if failed else None

    buttons = problem.get("buttons") or ()
    if "send" in buttons and filing != "off":
        return "send"
    system = outside.classify(str(problem.get("message") or ""))
    ours = system is not None and system.ours
    if ours and (problem.get("counts") or {}).get("day"):
        return system
    if state in (rules.FIXING, rules.FIX_MERGED, rules.VERIFIED):
        return "card" if failed else None
    verdict = (problem.get("check") or {}).get("verdict")
    high = problem.get("priority") == rules.HIGH
    if kind != rules.DEFECT or verdict == rules.NOT_A_BUG:
        return "card" if failed or ours or kind == rules.SETUP else None
    # Reopening a closed issue or replacing a missing one is a repair decision, even at normal priority.
    if "file_issue" in buttons and filing != "off":
        # Ending a dismissal can put a problem back in suggested with its previous issue still attached.
        issue = problem.get("issue") or {}
        repair = state == rules.FILED or issue.get("closed_as") or issue.get("missing")
        if verdict == rules.UNSURE and (repair or failed or (high and problem.get("pattern"))):
            return "file"
        if state == rules.FILED:
            return "card"
        if high and (filing == "ask" or problem.get("filing_error")):
            return "file"
    # A busy queue or an inconclusive check leaves the next step with the automatic pass.
    if filing == "automatic" and state == rules.SUGGESTED and not problem.get("pattern"):
        return "card" if failed or ours else None
    if not high:
        return "card" if failed or ours else None
    if filing == "off" and state in (rules.SEEN, rules.SUGGESTED):
        return "high"
    if failed or ours or state in (rules.SUGGESTED, rules.REGRESSED) or problem.get("refiled"):
        return "card"
    return "card" if state == rules.FILED and not problem.get("goal_id") else None


def watching(problem: dict[str, Any]) -> bool:
    """Whether a high suggestion is waiting for evidence before the next automatic check."""
    return (
        problem.get("attention") is False
        and problem.get("state") == rules.SUGGESTED
        and problem.get("priority") == rules.HIGH
        and "file_issue" in problem["buttons"]
        and (problem.get("check") or {}).get("verdict") == rules.UNSURE
    )
