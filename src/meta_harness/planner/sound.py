"""The sound part of a plan whose problems the planner could not settle.

A YOLO goal sends its plan back for its serious problems. Once its tries are used, the parts those problems are
about are left out, and the rest goes on (yolo.py). Left out with them is everything that waits on one. An
issue's split is left out whole when part of it is, so no issue is half done. What is left is checked as any
plan is, and saved as its next version. That version is approved, or stopped by the budget, as any other.

A problem that names no part of the plan is about all of it. Then no part is known to be sound, and the plan
waits for its owner.

A watching goal's intake goes on the same way when its plan still has a problem once the planner's tries are used
(plan_holds.py): there an issue the problem is about is taken out of the plan and held, instead of left out.
"""

from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg.rows import dict_row

from meta_harness.planner import plans, split_rule


@dataclass
class Sound:
    """The part to go on with, and what is left out: each with its name, title and why. issues: the issues the part
    is made over."""

    drafts: list[dict[str, Any]]
    items: list[dict[str, Any]]
    left_out: list[dict[str, str]]
    issues: list[dict[str, Any]]


def part(
    plan: dict[str, Any], repos: list[str], problems: list[tuple[list[str], str]], hold: bool = False
) -> Sound | None:
    """The plan's sound part; None when there is none, or it cannot be told. problems: for each, the names of
    the tasks and issues it is about, and what is wrong. hold: the plan is a watching goal's intake, whose issues
    left out are held rather than decided on (plan_holds.py): they leave the part with their decisions, and the
    part is checked as an intake's plan, which may keep no issue."""
    drafts, items, issues = (list(plan.get(key) or []) for key in ("drafts", "items", "issues"))
    titles = {i["ref"]: i.get("title") or i["ref"] for i in issues} | {d["draft_id"]: d["title"] for d in drafts}
    why: dict[str, str] = {}
    for names, says in problems:
        if not names or any(name not in titles for name in names):
            return None
        for name in names:
            why.setdefault(name, says)
    if not why:
        return None
    waits = {d["draft_id"]: d["depends_on"] for d in drafts}
    waits |= {i["ref"]: i["depends_on"] for i in items if i["decision"] == plans.KEEP}
    refs = {i["ref"] for i in issues}

    def gone(name: str) -> str:
        """How the part says a name it goes on without: an issue held, or a task left out."""
        return "is on hold" if hold and name in refs else "was left out"

    while True:
        more: dict[str, str] = {}
        for name, on in waits.items():
            if name not in why and (dep := next((d for d in on if d in why), None)):
                more[name] = f"it waits on {titles.get(dep, dep)}, which {gone(dep)}"
        for item in items:
            group = [item["ref"], *item["replaced_by"]]
            if item["decision"] == plans.SPLIT and any(name in why for name in group):
                said = (
                    f"it is part of the split of {titles.get(item['ref'], item['ref'])}, and part of that was left out"
                )
                more |= {name: said for name in group if name not in why}
        if not more:
            break
        why |= more
    kept = [d for d in drafts if d["draft_id"] not in why]
    if hold:
        decided = [i for i in items if i["ref"] not in why]
        issues = [i for i in issues if i["ref"] not in why]
    else:
        decided = [
            {**i, "decision": plans.LEAVE_OUT, "reason": why[i["ref"]], "depends_on": [], "replaced_by": []}
            if i["ref"] in why
            else i
            for i in items
        ]
    if plans.validate(kept, repos, decided, issues, split_rule.max_parts(), intake=hold):
        return None
    left = [{"name": n, "title": titles.get(n, n), "why": said} for n, said in why.items()]
    return Sound(kept, decided, left, issues)


def keep(conn: psycopg.Connection, goal_id: str, left_out: list[dict[str, str]]) -> None:
    """Keeps what the goal's plan left out, for its report."""
    for each in left_out:
        conn.execute(
            "INSERT INTO planner.plan_left_out (goal_id, name, title, why) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (goal_id, name) DO UPDATE SET title = EXCLUDED.title, why = EXCLUDED.why",
            (goal_id, each["name"], each["title"], each["why"]),
        )


def left_out(conn: psycopg.Connection, goal_id: str) -> list[dict[str, str]]:
    """What the goal's plan left out, oldest first."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "SELECT name, title, why FROM planner.plan_left_out WHERE goal_id = %s ORDER BY left_out_at, name",
            (goal_id,),
        )
        return [dict(row) for row in cur.fetchall()]
