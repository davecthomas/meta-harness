# Created by the meta-harness in run t-08ea31be07bf:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""Goal enrichment: a model rewrites a goal's statement so it reads one way, and the operator accepts an edited one.

    POST /v1/goals/enrich             {statement, goal_id?, title?, repos, tracker?, project?, label?, issues}
                                      the rewritten statement, what was added and why, and at most
                                      MAX_QUESTIONS questions for the operator
    POST /v1/goals/{id}/enrich/accept {statement}: save the edited statement on the goal

The planner, the plan's review and the repo picker read a goal's statement, so an unclear one costs at each of
them. A proposal asks one model, through the HTTP Gateway's /v1/structured, to say the goal's outcome and what
the input says of its scope, checks and limits. It adds no fact, writes no sentence about what is unsaid and
repeats no field the goal already holds.

This model reads the form and nothing else, and the planner reads the repository next. So the model asks nothing
the planner can find or decide: where the code is, how to build the change, how success is checked, what is out
of scope. A question is for a statement that names no outcome, or that reads two ways that lead to different
work. Most statements get none, and MAX_QUESTIONS is the most one gets. The planner asks the rest on its plan,
with answers to press (plan_questions.py).

The model and its limits are config/planner.json's goal_enrich, checked when the routes are registered at
startup. The call goes through `retrying.async_transport`, and a proposal is safe to send again: it saves
nothing. The proposal then goes through the outbound pipeline, so the writing pass runs on it before the
operator reads it. The statement goes through as an engineer's text (drafting.STATEMENT_READER), and what was added
and the questions as an operator's.

The model call and the writing pass's rewrites are costs of the goal when goal_id is given, else of no goal. A model
that fails after its retries answers 502 with a sentence the console shows; the goal is left as it was.

Accept saves the statement the operator edited while the goal can still change (not met or canceled), and
records goal_changed with the operator as its actor and `enriched: true`.

Environment: GATEWAY_URL and GATEWAY_API_KEY, the HTTP Gateway the meta-harness calls.
"""

import asyncio
import json
from dataclasses import dataclass, field
from functools import cache
from typing import Any, Awaitable, Callable

import httpx
from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from meta_harness import spoken
from meta_harness import access_levels, charter, db, goal_repos, outbound
from meta_harness import prompts
from meta_harness.outbound import rules as writing_rules
from meta_harness.planner import drafting, goal_moves, store
from meta_harness.run_service.paths import REPO_ROOT
from meta_harness import errors
from meta_harness import ai, work

PLANNER_CONFIG_PATH = REPO_ROOT / "config" / "planner.json"
# The longest statement a goal takes (service.GoalIn, GoalPatch).
STATEMENT_CHARS = 4000
# The longest issue body the model reads, and the most added items kept.
BODY_CHARS = 2000
MAX_ADDED = 12
# The most questions a proposal asks. They are asked before anything has read the repository, and each is
# reading for a person with no button to press, so only what changes which work gets done is asked here.
MAX_QUESTIONS = 2
# Goals whose statement no longer changes: reopen one first.
ENDED = ("met", "canceled")

ENRICH_SCHEMA = {
    "type": "object",
    "properties": {
        "statement": {
            "type": "string",
            "description": (
                f"The goal statement, rewritten, in plain prose under {STATEMENT_CHARS - 500} characters. It "
                "says the outcome, then what the input says about scope, checks and limits. Only facts the "
                "input gives, and no sentence about what it leaves unsaid."
            ),
        },
        "added": {
            "type": "array",
            "description": "Each thing the new statement says that the old one did not. Empty when it adds nothing.",
            "items": {
                "type": "object",
                "properties": {
                    "what": {"type": "string", "description": "What was added, in a few words."},
                    "why": {"type": "string", "description": "Why it helps, and where in the input it came from."},
                },
                "required": ["what", "why"],
                "additionalProperties": False,
            },
        },
        "questions": {
            "type": "array",
            "items": {"type": "string"},
            "description": (
                f"At most {MAX_QUESTIONS} questions whose answer changes which work gets done, and that the "
                "planner cannot settle by reading the repository: the statement names no outcome, or it reads "
                "two ways that lead to different work. Empty for most statements."
            ),
        },
    },
    "required": ["statement", "added", "questions"],
    "additionalProperties": False,
}


class EnrichError(errors.OutsideError, RuntimeError):
    """A proposal could not be made. The message says why and what to do."""


@dataclass
class Known:
    """What is known about the goal, for the model to read."""

    statement: str
    title: str = ""
    repos: list[str] = field(default_factory=list)
    tracker: str = ""
    project: str = ""
    label: str = ""
    # Each issue the goal would take: {ref, title, body}.
    issues: list[dict[str, str]] = field(default_factory=list)


@dataclass
class Proposal:
    statement: str
    added: list[dict[str, str]]
    questions: list[str]
    model: str
    usd_cost: str


@cache
def _filed() -> dict[str, Any]:
    return json.loads(PLANNER_CONFIG_PATH.read_text(encoding="utf-8"))["goal_enrich"]


def settings() -> dict[str, Any]:
    """config/planner.json's goal_enrich, with the model the AI models configuration names for this job
    where services read configuration from the database (config/ai_models.py)."""
    from meta_harness.config import ai_models

    return ai_models.with_model("write", _filed())


def check_settings() -> None:
    """Raises RuntimeError naming what is wrong with config/planner.json's goal_enrich."""
    try:
        config = settings()
    except (OSError, ValueError, KeyError) as err:
        raise RuntimeError(f"{PLANNER_CONFIG_PATH.name}: no goal_enrich settings ({err})") from err
    if not isinstance(config, dict):
        raise RuntimeError(f"{PLANNER_CONFIG_PATH.name}: goal_enrich must be an object")
    for key in ("engine", "model"):
        if not isinstance(config.get(key), str) or not config[key]:
            raise RuntimeError(f"{PLANNER_CONFIG_PATH.name}: goal_enrich.{key} must name one")
    for key in ("max_response_tokens", "max_issues"):
        value = config.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise RuntimeError(f"{PLANNER_CONFIG_PATH.name}: goal_enrich.{key} must be a positive whole number")


def prompt(known: Known, max_issues: int) -> prompts.Prompt:
    """The model's input: the facts, then the statement, each between markers
    (config/prompts/improve-goal-input.txt). A fact the goal lacks is left out: given an empty title, label and
    list of issues, the model wrote a sentence into the statement saying the goal had none."""
    facts = {
        "title": known.title,
        "repos": known.repos,
        "tracker": known.tracker,
        "project": known.project,
        "label": known.label,
        "issues": [{**issue, "body": (issue.get("body") or "")[:BODY_CHARS]} for issue in known.issues[:max_issues]],
    }
    given = {name: value for name, value in facts.items() if value}
    return prompts.render("improve-goal-input", facts=json.dumps(given, indent=1), statement=known.statement.strip())


def fitted(statement: str) -> str:
    """The statement cut to what a goal takes, at the last paragraph or sentence that fits."""
    text = statement.strip()
    if len(text) <= STATEMENT_CHARS:
        return text
    head = text[:STATEMENT_CHARS]
    cut = max(head.rfind("\n"), head.rfind(". ") + 1)
    return (head[:cut] if cut > 0 else head).rstrip()


def _unusable(data: dict[str, Any]) -> str | None:
    """What is wrong with a proposal (ai.Check): no statement, or a list that is none."""
    if wrong := ai.empty(data, "statement"):
        return wrong
    odd = [name for name in ("added", "questions") if not isinstance(data.get(name) or [], list)]
    return f"Each of these must be a list: {', '.join(odd)}." if odd else None


async def _ask(known: Known, transport: httpx.AsyncBaseTransport | None) -> tuple[dict, str]:
    """One /v1/structured call on goal_enrich's model. Returns (the data, what it cost)."""
    config = settings()
    try:
        # A proposal saves nothing, so a call that may have reached the gateway is safe to send again.
        answer = await ai.ask(
            work.current(),
            "write",
            f"{config['engine']}:{config['model']}",
            writing_rules.after(charter.after(prompts.render("improve-goal"))),
            prompt(known, int(config["max_issues"])),
            ENRICH_SCHEMA,
            max_tokens=int(config["max_response_tokens"]),
            transport=transport,
            repeat=True,
            check=_unusable,
        )
    except errors.MuxxyError as err:
        raise EnrichError(err.what, err.do) from err
    return answer.data, answer.usd


async def propose(known: Known, transport: httpx.AsyncBaseTransport | None = None) -> Proposal:
    """One model call that rewrites the statement, then the writing pass on what it wrote. Keeps the first
    MAX_QUESTIONS questions, whatever the model sent.

    Raises:
        EnrichError: The gateway is not set, cannot be reached, refused, or the model gave no usable answer.
    """
    config = settings()
    data, usd = await _ask(known, transport)
    statement = str(data["statement"]).strip()
    added = [
        {"what": " ".join(str(item.get("what") or "").split()), "why": " ".join(str(item.get("why") or "").split())}
        for item in data.get("added") or []
        if isinstance(item, dict)
    ]
    added = [item for item in added if item["what"]][:MAX_ADDED]
    questions = [" ".join(str(q).split()) for q in data.get("questions") or []]
    questions = [q for q in questions if q][:MAX_QUESTIONS]
    # Shown on the console and posted nowhere, and still model-written text for a person to read.
    body = outbound.for_console(outbound.BODY, reader=drafting.STATEMENT_READER)
    line = outbound.for_console()
    texts = [(statement, body)]
    texts += [(text, line) for item in added for text in (item["what"], item["why"])]
    texts += [(q, line) for q in questions]
    try:
        checked = list(await asyncio.gather(*(outbound.prepare(text, where) for text, where in texts)))
    except outbound.Blocked as err:
        raise EnrichError(f"the proposal could not be shown: {err}") from err
    statement = fitted(str(checked[0]))
    pairs = checked[1 : 1 + 2 * len(added)]
    added = [{"what": str(pairs[2 * i]), "why": str(pairs[2 * i + 1])} for i in range(len(added))]
    questions = [str(q) for q in checked[1 + 2 * len(added) :]]
    return Proposal(
        statement=statement,
        added=added,
        questions=questions,
        model=f"{config['engine']}:{config['model']}",
        usd_cost=usd,
    )


class IssueIn(BaseModel):
    ref: str = Field(min_length=1, max_length=300)
    title: str = Field(default="", max_length=300)
    body: str = Field(default="", max_length=60000)


class EnrichIn(BaseModel):
    statement: str = Field(min_length=1, max_length=STATEMENT_CHARS)
    # The goal this statement is for, when it exists: its cost is recorded under it, and what is left out
    # below is read from it.
    goal_id: str | None = Field(default=None, min_length=1, max_length=40)
    title: str | None = Field(default=None, max_length=200)
    repos: list[str] = Field(default_factory=list, max_length=50)
    tracker: str | None = Field(default=None, max_length=40)
    # The tracker's project, for a tracker that has them (Jira).
    project: str | None = Field(default=None, max_length=100)
    label: str | None = Field(default=None, max_length=100)
    # The issues the goal would take.
    issues: list[IssueIn] = Field(default_factory=list, max_length=200)


class AcceptIn(BaseModel):
    statement: str = Field(min_length=1, max_length=STATEMENT_CHARS)


def known_of(body: EnrichIn, goal: dict | None) -> Known:
    """What the request says, with what it leaves out read from the goal when there is one."""
    goal = goal or {}
    settings_of_goal = goal.get("tracker_settings") or {}
    return Known(
        statement=body.statement,
        title=body.title or goal.get("title") or "",
        repos=body.repos or list(goal.get("repos") or []),
        tracker=body.tracker or goal.get("tracker") or "",
        project=body.project or settings_of_goal.get("project") or "",
        label=body.label or goal.get("label") or "",
        issues=[issue.model_dump() for issue in body.issues],
    )


ENRICH_SPOKEN = spoken.Spoken(
    "Suggests a richer statement for a goal, with what was added and questions for you. Saves nothing.",
    ("enrich the goal statement", "suggest a better statement for the goal", "improve the goal's statement"),
    takes={"statement": spoken.Input.words(), "goal_id": spoken.Input.goal()},
    question=True,
)

ACCEPT_ENRICH_SPOKEN = spoken.Spoken(
    "Saves the richer statement you accepted as the goal's statement.",
    ("accept the richer statement", "save the suggested statement", "use the enriched statement for the goal"),
    takes={"goal_id": spoken.Input.goal(), "statement": spoken.Input.words()},
)


def register(
    app: FastAPI,
    operator: Callable[..., str],
    load: store.Load,
    events: Any,
    served: Callable[[str], Awaitable[dict]],
) -> None:
    """Adds the enrichment routes, after checking goal_enrich's settings: a bad one stops the service.
    served(goal_id): the goal as its own read serves it (service.py), which Accept answers."""
    check_settings()

    @app.post("/v1/goals/enrich", openapi_extra=spoken.route(ENRICH_SPOKEN))
    async def enrich_goal(body: EnrichIn, who: str = Depends(operator)) -> dict:
        """The goal's statement rewritten to read one way, what was added and why, and the few questions the
        planner cannot settle. Saves nothing. A named goal carries its cost, so only whoever may change that goal asks.
        404 for an unknown goal_id; 502 when the model fails, saying what to do."""
        goal = await asyncio.to_thread(load, body.goal_id, access_levels.CHANGE) if body.goal_id else None
        known = known_of(body, goal)
        try:
            with work.current().about(goal_repos.item_repo(known.repos)).on(body.goal_id).run():
                proposal = await propose(known)
        except EnrichError as err:
            raise errors.OutsideError(
                f"could not propose a statement: {err.what.rstrip('.')}. Try again, or write the statement yourself"
            ) from err
        return {
            "goal_id": body.goal_id,
            "statement": proposal.statement,
            "added": proposal.added,
            "questions": proposal.questions,
            "model": proposal.model,
            "usd_cost": proposal.usd_cost,
        }

    @app.post("/v1/goals/{goal_id}/enrich/accept", openapi_extra=spoken.route(ACCEPT_ENRICH_SPOKEN))
    async def accept(goal_id: str, body: AcceptIn, who: str = Depends(operator)) -> dict:
        """Save the statement the operator accepted and edited, and record goal_changed by them. Answers the goal
        as its own read serves it, so a page shows it at once in every list. 409 for a met or canceled goal, or
        one whose status moved while the statement was saved."""

        def save() -> None:
            goal = load(goal_id, access_levels.CHANGE)
            if goal["status"] in ENDED:
                raise errors.NotNow(f"the goal is {goal['status']}: reopen it to change it")
            statement = body.statement.strip()
            if not statement:
                raise errors.YoursToFix("the statement is empty. Write the goal's statement, then accept")
            with db.session(autocommit=True) as conn:
                saved, changed = store.update(conn, goal_id, only_if=goal["status"], statement=statement)
            if not changed and saved.get("statement") != statement:
                raise errors.NotNow(f"the goal became {saved['status']} meanwhile: look at it, then accept again")
            goal_moves.record_change(events, saved, changed, who, enriched=True)

        await asyncio.to_thread(save)
        return await served(goal_id)
