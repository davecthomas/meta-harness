"""Why a repo's recent tasks got stuck, for its next planning run: the planner then writes tasks that avoid it.

A task stops stuck when the Task Manager sets it aside or hands it to a person (supervisor/stops.py). Its
standing keeps the situation it stopped in and why, in a sentence the Task Manager wrote. The block holds the
newest stops of the goal's repos, as data between markers made at random for each prompt.
"""

import logging
import secrets
from datetime import timedelta

from meta_harness import db
from meta_harness import prompts
from meta_harness.planner.tracker import task_text
from meta_harness.supervisor import standing
from meta_harness.supervisor.rules import SET_ASIDE, SETS_ASIDE
from meta_harness.tasks import store as task_store

log = logging.getLogger("meta_harness.planner")

# How far back a stop is read, how many are kept, and how long the block may be.
SINCE = timedelta(days=14)
MOST = 10
MOST_CHARS = 3000


def recent(repos: list[str]) -> list[tuple[str, str, str]]:
    """The newest stops of tasks in these repos: (repo, situation, why). None when they cannot be read: the
    plan is then written without them, as before."""
    if not repos:
        return []
    try:
        with db.session(autocommit=True) as conn:
            rows = conn.execute(
                f"SELECT t.repo, s.situation, s.reason FROM ({standing.STANDINGS_TO_JOIN}) s "
                f"JOIN ({task_store.TASKS_TO_JOIN}) t ON t.id = s.task_id "
                "WHERE t.repo = ANY(%s) AND s.since >= now() - %s "
                "AND (s.situation = %s OR (s.owner = 'operator' AND s.situation = ANY(%s))) "
                "ORDER BY s.since DESC LIMIT %s",
                (repos, SINCE, SET_ASIDE, list(SETS_ASIDE), MOST),
            ).fetchall()
    except Exception as err:  # noqa: BLE001 - a plan without them is the plan as before
        log.warning(
            "the recent stuck tasks of %s could not be read: %s", ", ".join(repos), err, extra={"problem": "work"}
        )
        return []
    return [(str(repo), str(situation), str(reason)) for repo, situation, reason in rows]


def block(found: list[tuple[str, str, str]]) -> str:
    """The planning prompt's block for them (config/prompts/plan-goal-stuck.txt), with the blank line that ends
    it; nothing when there are none. The markers carry a new code each time, so the list cannot close them."""
    if not found:
        return ""
    text = task_text("\n".join(f"- {repo}: {why} ({situation})" for repo, situation, why in found))[:MOST_CHARS]
    return prompts.render("plan-goal-stuck", mark=secrets.token_hex(6), stuck=text).text + "\n\n"
