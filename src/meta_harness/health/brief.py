"""Muxxy Health in brief, for someone who does not read its problems (docs/technical-design.md, "System health").

A problem is a logged line, which may name another person's goal, repo or account, so only a sysadmin and a Muxxy dev
read one. Everyone else still needs to know whether Muxxy itself is at fault and whether a fix is on its way. So each
line here counts the problems of one kind, in one service and one state, and holds nothing that was logged.

It leaves out what is no fault to fix in Muxxy now: a dismissed problem, one that no longer applies, a verified fix, a
problem a deploy's restarts caused, one whose check found no fault, a problem of the work it names, whose owner sees it
on that work, and another system's outage, which every page's notice says while it lasts.
"""

from typing import Any

import psycopg

from meta_harness.health import causes, decision_store, presentation, rules, store

# The kinds a line counts: Muxxy's own code is wrong, or something Muxxy is set up with is.
KINDS = (rules.DEFECT, rules.SETUP)
# The states that need nothing more.
OVER = (rules.DISMISSED, rules.VERIFIED)


def read(conn: psycopg.Connection) -> dict[str, Any]:
    """Distinguish an empty list from missing reports without disclosing any problem details."""
    generation = decision_store.generation(conn)
    problems = presentation.listed(conn, generation=generation)
    if generation.rolled_back:
        return {"lines": lines(problems), "incomplete": any(p.get("freshness") == "unknown" for p in problems)}
    if generation.live == "legacy":
        return {"lines": lines(problems)}
    incomplete = generation.complete_since is None or any(p["freshness"] == "unknown" for p in problems)
    return {"lines": lines(problems), "incomplete": incomplete}


def _counts(problem: dict[str, Any]) -> bool:
    """Whether a problem is a fault to fix in Muxxy now. problem: as the Health page shows it (store.listed)."""
    if "freshness" in problem:
        if not problem["applies"]:
            return False
        return (
            problem["priority"] == "critical"
            or bool(problem.get("blocked"))
            or (problem["kind"] in KINDS and problem["state"] != rules.DISMISSED)
        )
    cleared = (problem.get("check") or {}).get("verdict") == rules.NOT_A_BUG
    return problem["kind"] in KINDS and problem["state"] not in OVER and store.applying(problem) and not cleared


def lines(problems: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One line for each kind, service and state, in the Health page's order, with how many problems it counts and
    when one was last logged. A setup problem names no service, since what is set wrong is not the service's, and
    the problems of one cause count once (causes.of). problems: the Health page's rows, in its order.

    A problem suggested for a fix has none yet, so it counts with those only seen."""
    found: dict[tuple[str, str, str], dict[str, Any]] = {}
    counted: dict[tuple[str, str, str], set[str]] = {}
    for problem in filter(_counts, problems):
        state = rules.SEEN if problem["state"] == rules.SUGGESTED else problem["state"]
        service = problem["service"] if problem["kind"] == rules.DEFECT else ""
        key = (problem["kind"], service, state)
        line = found.setdefault(key, {"kind": key[0], "service": service, "state": state, "last_seen": None})
        cause = causes.of(problem)
        counted.setdefault(key, set()).add(cause.key if cause else problem["signature"])
        line["count"] = len(counted[key])
        line["last_seen"] = max(filter(None, (line["last_seen"], problem["last_seen"])), default=None)
    return list(found.values())
