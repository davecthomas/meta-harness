# Created by the meta-harness in run t-d6aea830ffc4:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Asking Muxxy about a task between its runs: `POST /v1/tasks/{id}/questions`.

Between agent runs nobody answers questions about a task. This route does, from the task's record alone: its
issue, its status, the events and summaries of its runs and reviews, and its pull request. One model call
answers (`ai.ask`, for the task's work, so its payer pays and the spend limits apply). The question and the
answer are each a task event, recorded together once the answer exists, so the terminal and the task's page show
them. The model's name comes from the planner's updates settings in config/planner.json.
"""

import asyncio
import json
from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import ai, errors, outbound, owners, prompts, spoken
from meta_harness.events.client import Events
from meta_harness.inbound import Caller
from meta_harness.outbound import rules as writing_rules
from meta_harness.tasks import store
from meta_harness.work import Work

# The events that tell a task's story, oldest first. Each run's and review's own summary is among them.
RECORD_EVENT_TYPES = (
    "task_created",
    "task_status_changed",
    "task_routed",
    "run_finished",
    "turn_finished",
    "attempt_finished",
    "pull_request_opened",
    "pull_request_summary",
    "pull_request_checks",
    "pull_request_reviewed",
    "review_submitted",
    "pull_request_merged",
    "merge_checks",
    "budget_hold",
    "review_hold",
    "sandbox_wait",
    "run_moved",
    "operator_message",
    "task_question_answered",
)
# How many of the newest of those the model reads, and how much of each one's payload.
MOST_EVENTS = 60
# A position past every event: a read before it gives the newest.
NEWEST = 2**62
MAX_DETAIL = 600
MAX_ISSUE = 4000

SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string", "description": "The answer, in a few plain sentences."},
        "in_record": {
            "type": "boolean",
            "description": "False when the record does not hold the whole answer.",
        },
    },
    "required": ["answer", "in_record"],
    "additionalProperties": False,
}


class QuestionIn(BaseModel):
    question: str = Field(max_length=2000)


def facts(task: dict[str, Any], recorded: list[dict[str, Any]]) -> dict[str, Any]:
    """What the model reads of a task: its issue, its state, its pull request and its newest events."""
    return {
        "issue": {
            "ref": task.get("external_ref"),
            "title": task.get("title"),
            "description": str(task.get("description") or "")[:MAX_ISSUE],
            "acceptance_checks": task.get("acceptance_checks"),
        },
        "task": {
            "status": task.get("status"),
            "status_reason": task.get("status_reason"),
            "waiting_on": task.get("waiting_on"),
            "repo": task.get("repo"),
            "retries": task.get("retries"),
        },
        "pull_request": task.get("pr_url"),
        "events": [
            {
                "what": e["event_type"],
                "at": e.get("time_utc"),
                "run": e.get("run_id"),
                "detail": json.dumps(e.get("payload") or {}, default=str)[:MAX_DETAIL],
            }
            for e in recorded[-MOST_EVENTS:]
        ],
    }


async def answer(task: dict[str, Any], recorded: list[dict[str, Any]], question: str) -> tuple[ai.Answer, str]:
    """One model call that answers the question from the task's record, for the task's work. The question goes
    in as a JSON string, so nothing in it can close its section of the prompt. Returns the answer and its model."""
    from meta_harness.planner import updates

    config = updates.settings()
    work = (
        Work.for_task(task["id"], task.get("goal_id"))
        .paid_by(owners.owner_of_goal(task.get("goal_id")) or None)
        .about(task.get("repo"))
    )
    result = await ai.ask(
        work,
        "report",
        str(config["model"]),
        writing_rules.after(prompts.render("task-question")),
        prompts.render(
            "task-question-input",
            facts=json.dumps(facts(task, recorded), indent=1, default=str),
            question=json.dumps(question),
        ),
        SCHEMA,
        max_tokens=int(config["max_response_tokens"]),
    )
    return result, str(config["model"])


def routes(app: FastAPI, events: Events, caller: Callable[..., Any], visible: Callable[..., dict]) -> None:
    """Adds the questions route to the Task API."""

    def record(task_id: str, who: Caller) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """The task and its newest MOST_EVENTS record events, oldest first, read once the task's row is read. A
        question is a change of the task: its goal's owner pays for the answer, and both go into its history."""
        with app.state.pool.connection() as conn:
            task = visible(store.get_to_change(conn, task_id), who)
        newest = events.read(
            0, MOST_EVENTS, before_position=NEWEST, task_id=task_id, event_type=",".join(RECORD_EVENT_TYPES)
        )
        return task, newest["events"]

    @app.post(
        "/v1/tasks/{task_id}/questions",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Asks Muxxy a question about the task, which it answers from the task's record.",
                ("ask Muxxy about the task", "why did the task stop", "what happened to the task"),
                takes={"task_id": spoken.Input.task(), "question": spoken.Input.words()},
                question=True,
            )
        ),
    )
    async def ask(task_id: str, body: QuestionIn, who: Caller = Depends(caller)) -> dict:
        """Answers an operator's question about a task from its record, and records both as task events.

        The question is recorded only with its answer, just before it. A question the model never answered,
        because of a spend limit or a failed call, leaves nothing in the task's history, which shows only what
        happened. The caller gets the error."""
        question = body.question.strip()
        if not question:
            raise errors.YoursToFix("a question needs text. Write what you want to know about the task, then send it")
        task, recorded = await asyncio.to_thread(record, task_id, who)
        result, model = await answer(task, recorded, question)
        text = str(result.data.get("answer") or "").strip()
        [written] = await outbound.plain([text]) if text else [text]
        said = {
            "question": question,
            "answer": str(written).strip(),
            "in_record": result.data.get("in_record") is not False,
            "model": model,
            "usd_cost": result.usd,
        }
        events.emit("task_question_asked", {"question": question}, task_id=task_id, actor=who.actor)
        kept = {**said, "request_id": result.call.request_id}
        events.emit("task_question_answered", kept, task_id=task_id, actor="muxxy")
        return said
