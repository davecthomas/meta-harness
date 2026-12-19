"""A spec goal's document review, driven as its run would: for the tests of what comes before and after it."""

from typing import Any

from meta_harness.scheduler.admission import DOCUMENT_REVIEW

from .test_planner import OPERATOR, REPO

CLEAN: dict[str, Any] = {"verdict": "clean", "summary": "Nothing blocks.", "findings": []}

SPEC = "# Exports\n\nUsers export their data as CSV, one row per record.\n"
BLOCKS = {
    "verdict": "changes",
    "summary": "One problem blocks.",
    "findings": [
        {
            "path": "exports.md",
            "line": 3,
            "blocking": True,
            "body": "[completeness] It never says who may export. Fix: Only the data's owner may export it.",
        },
        {"path": "exports.md", "line": 1, "blocking": False, "body": "[quality] Name the format. Question: CSV?"},
    ],
}
# A review whose one blocking finding is a question for the author: on a goal that is not YOLO, no fix runs for it,
# so the goal waits in its review whatever its stop (document_improve.leaves_a_fix).
ASKS = {
    "verdict": "changes",
    "summary": "One question blocks.",
    "findings": [
        {
            "path": "exports.md",
            "line": 3,
            "blocking": True,
            "body": "[completeness] It never says who may export. Question: Who may export it?",
        },
    ],
}


def goal(client: Any, stop: str | None = None, **fields: Any) -> dict:
    """A spec goal made from SPEC, as New goal makes one, stopping after `stop` when given."""
    body = {
        "statement": "Let users export their data",
        "repos": [REPO],
        "title": "Data export",
        "spec": {"name": "exports.md", "text": SPEC},
        **({"stops_after": stop} if stop else {}),
        **fields,
    }
    made = client.post("/v1/goals", json=body, headers=OPERATOR)
    assert made.status_code == 201, made.text
    return made.json()


def read(client: Any, goal: dict) -> dict:
    """The goal as its page reads it."""
    return client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()


def needs(client: Any, goal: dict) -> list[dict]:
    """What the goal needs, as the list of needs serves it."""
    return [n for n in client.get("/v1/needs", headers=OPERATOR).json()["needs"] if n["goal_id"] == goal["id"]]


def reviews(tasks: Any, goal: dict) -> list[dict]:
    """The goal's document review tasks, ended or not."""
    return [t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and is_review(t)]


def is_review(task: dict) -> bool:
    """Whether a planning task is a document's review, by the external ref the scheduler admits it by."""
    return bool(DOCUMENT_REVIEW.search(str(task.get("external_ref") or "")))


def task_of(tasks: Any, goal: dict) -> dict:
    """The goal's document review that has not ended."""
    return next(
        t
        for t in tasks.tasks.values()
        if t.get("goal_id") == goal["id"] and is_review(t) and t["status"] in ("queued", "running")
    )


def turn(client: Any) -> None:
    """The planner's pass: every reviewing goal's turn, then every planning goal's, as the pass runs them."""
    client.portal.call(client.app.state.reviews_turn)
    client.portal.call(client.app.state.plans_turn)


def ends(client: Any, events: Any, tasks: Any, goal: dict, review: dict | None = None, status: str = "closed") -> dict:
    """The goal's document review ends having recorded this (clean when left out), and the planner's pass reads it.
    Returns the goal as its page then reads it."""
    task = task_of(tasks, goal)
    events.emit("review_submitted", review if review is not None else CLEAN, task_id=task["id"])
    task["status"] = status
    turn(client)
    return client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()


def passed(client: Any, events: Any, tasks: Any, goal: dict) -> dict:
    """A spec goal reviews its document first (goal_types.SPEC): its review finds nothing that blocks, and the goal
    goes on to its plan, whose first planning run starts."""
    moved = ends(client, events, tasks, goal)
    assert moved["status"] == "planning", moved["status"]
    return moved
