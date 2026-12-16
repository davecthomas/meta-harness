"""A goal's next steps: what the planner would do next if it carried the work on, each one click from a new goal.

    GET  /v1/goals/{id}/next-steps                 the goal's next steps, and the goals started from them
    POST /v1/goals/{id}/next-steps/{step}/goal     start a new goal from one of them

Many goals end nearly complete, with more that could be done, and some end short of what was meant: a rebrand
met its specification and still left logos too small to read. An ended goal's page says nothing of that by
itself. So the planner writes up to three next steps for a goal: a title, one sentence on why, naming the
record it comes from (a plan gap, a line of the specification, a task's reason, or the issue it builds on), the
statement of a new goal that would do it, the goal's repos the work touches (`repos`), and one or two sentences on
how someone would know it is done (`done`). Steps written before those two fields are served as they were stored.

They are written from facts, never from memory: the facts an update is written from (updates.facts), the goal's
repos and specification, the goals already started from this one, so none is suggested twice, and what is left
(whats_left.py): the goal's follow-ups and, on an ended goal, the issues it left. Each of those already shows with
its own way to start a goal, so the planner suggests no work they cover. The planner reads its records, not the
product: what only a look at the result would show is not something it can suggest.

One call to a model of low cost writes them, and its words go through the writing pass. They are kept with
the digest of their facts and read from storage until those change: a follow-up filed or added to, or an issue the
goal left, writes them again. A read never waits for the model: it
answers with what is stored and `writing: true`, and the page reads again. `?write=false` reads what is
stored and writes nothing: a running goal's page asks that way until the operator asks for suggestions, so an
ended goal gets them by itself and a running one only when asked.

Every read, `?write=false` too, also answers with what Muxxy's records say is left, which needs no model: the
goal's follow-ups and, on an ended goal, the issues it left open (whats_left.py), and what planning a goal started
from one may spend (`planning_usd`). A problem with the suggestions never hides those. When none are stored and
none can be written now (turned off, over the day's limit, or failed), the read answers with no steps and says why
and what to do (`why`).

Starting a goal from a step creates one with the step's statement and the first goal's repos, tracker and
settings, planned from its statement: nothing runs before its plan is approved. A goal with no budget hands
on `DEFAULT_BUDGET_USD`, since a goal made in one click is not left without a limit. The new goal records the
goal and the step it came from, so a step already started shows its goal, and starting it twice makes one goal.

Settings and spend are the narratives' (the planning configuration's `narratives`): whether they are written,
the model, the token limit, and `max_usd` a day, which the two share. Each writing is a `next_steps_written`
event with what it cost.
"""

import asyncio
import hashlib
import json
import logging
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Query
from psycopg.types.json import Jsonb

from meta_harness import spend
from meta_harness import db, goal_repos, outbound
from meta_harness.events.client import stable_event_id
from meta_harness.planner import narratives, overview, plan_api, specs, store, updates, whats_left
from meta_harness import errors
from meta_harness import prompts
from meta_harness import said

log = logging.getLogger("meta_harness.planner")

MAX_STEPS = 3
# How much of a goal's specification the model is given.
SPEC_CHARS = 6000
# The budget of a goal started from a step of a goal that had none.
DEFAULT_BUDGET_USD = Decimal("100")
# The goal's settings a goal started from one of its steps takes over.
HANDED_ON = (
    "repos",
    "tracker",
    "auto_merge",
    "autonomy",
    "budget_mode",
    "budget_overage_percent",
    "max_parallel",
    "priority",
    "strict_issues",
    "provenance",
)
# No maxItems on the array: the model provider refuses a schema that has one. The prompt asks for at most
# MAX_STEPS, and `write` keeps no more.
SCHEMA = {
    "type": "object",
    "properties": {
        "steps": {
            "type": "array",
            "description": "The next steps, most valuable first. Empty when the facts support none.",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "What to do next, in a few words."},
                    "why": {
                        "type": "string",
                        "description": "One sentence on where it comes from: the plan gap, the line of the "
                        "specification, the task's reason, or the issue it builds on.",
                    },
                    "statement": {
                        "type": "string",
                        "description": "The statement of a new goal that does it, in two to four sentences that "
                        "stand by themselves: what to build or fix, and how one would know it is done.",
                    },
                    "repos": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "The goal's repos the work touches, each spelled as in the goal's repos.",
                    },
                    "done": {
                        "type": "string",
                        "description": "One or two sentences on how someone would know the work is done.",
                    },
                },
                "required": ["title", "why", "statement", "repos", "done"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["steps"],
    "additionalProperties": False,
}


class NextStepsError(errors.OutsideError, RuntimeError):
    """The next steps could not be written: the model call failed. A read says why in its answer (`why`)."""


# The texts of a step a person reads, each through the writing pass. A step lacking one is left out.
TEXTS = ("title", "why", "statement", "done")
# What writes the steps: (system prompt, prompt) to (steps, model, cost). Each step has TEXTS and `repos`.
Writer = Callable[[prompts.Prompt, prompts.Prompt], Awaitable[tuple[list[dict[str, Any]], str, str]]]


def system() -> prompts.Prompt:
    """What the model is told (config/prompts/next-steps.txt), in the planner's tone and detail, as in its updates:
    a step's title, why and done are read by a person. The statement of the goal a step starts is what a planner
    reads, and the prompt asks it to stand by itself."""
    return prompts.render("next-steps", max_steps=str(MAX_STEPS), voice=narratives.voiced())


def _prompt_key() -> str:
    """The prompt's part of a goal's steps key: its text with no voice, so the steps stored before the prompt moved
    to config/prompts keep their key, and a change to the prompt writes them again."""
    return hashlib.sha256(prompts.render("next-steps", max_steps=str(MAX_STEPS), voice="").text.encode()).hexdigest()


# What starts a goal: (its fields, who asked) to the goal created.
Starter = Callable[[dict[str, Any], str], Awaitable[dict]]


def step_id(statement: str) -> str:
    """A step's id: a short hash of its statement, so the same step keeps its id while it is suggested."""
    return hashlib.sha256(" ".join(statement.split()).encode()).hexdigest()[:12]


def stored(goal_id: str) -> dict[str, Any] | None:
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT digest, steps, model, written_at FROM planner.goal_next_steps WHERE goal_id = %s", (goal_id,)
        ).fetchone()
    return {"digest": row[0], "steps": row[1], "model": row[2], "written_at": row[3].isoformat()} if row else None


def _save(goal_id: str, digest: str, steps: list[dict[str, Any]], model: str, usd_cost: str) -> str:
    """Stores the steps in place of those kept for the goal. Returns when those were written, or "" for none: it
    tells this write's event from an earlier one for the same facts, as a narrative's does (narratives._save)."""
    with db.session(autocommit=True) as conn, conn.transaction():
        replaced = conn.execute(
            "SELECT written_at FROM planner.goal_next_steps WHERE goal_id = %s FOR UPDATE", (goal_id,)
        ).fetchone()
        conn.execute(
            "INSERT INTO planner.goal_next_steps (goal_id, digest, steps, model, usd_cost) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (goal_id) DO UPDATE SET digest = EXCLUDED.digest, steps = EXCLUDED.steps, "
            "model = EXCLUDED.model, usd_cost = EXCLUDED.usd_cost, written_at = now()",
            (goal_id, digest, Jsonb(steps), model, Decimal(usd_cost)),
        )
    return replaced[0].isoformat() if replaced else ""


def started(goal_id: str) -> list[dict[str, Any]]:
    """The goals started from this goal's steps, oldest first, each with the step it came from."""
    with db.session(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT id, title, statement, status, from_step FROM planner.goal WHERE from_goal = %s ORDER BY created_at",
            (goal_id,),
        ).fetchall()
    return [
        {"id": r[0], "title": store.goal_title(r[1], r[2]), "statement": r[2], "status": r[3], "step": r[4] or ""}
        for r in rows
    ]


def continues(goal_id: str) -> dict[str, str] | None:
    """The goal this one was started from, when it was started from a next step."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT first.id, first.title, first.statement FROM planner.goal g JOIN planner.goal first "
            "ON first.id = g.from_goal WHERE g.id = %s",
            (goal_id,),
        ).fetchone()
    return {"id": row[0], "title": store.goal_title(row[1], row[2])} if row else None


def _record_origin(goal_id: str, from_goal: str, step: str) -> None:
    with db.session(autocommit=True) as conn, conn.transaction():
        conn.execute("UPDATE planner.goal SET from_goal = %s, from_step = %s WHERE id = %s", (from_goal, step, goal_id))


def _facts(goal: dict, tasks: Any, events: Any, begun: list[dict[str, Any]]) -> dict[str, Any]:
    """What the steps are written from: the goal's facts and repos, its specification, and the goals already
    started. for_goal adds what is left (_left_for_later), read beside these."""
    found = narratives._goal_facts(goal, tasks, events)
    # The repos a step may name (`repos`).
    found["goal"]["repos"] = list(goal.get("repos") or [])
    spec = specs.of(goal["id"])
    if spec:
        text = spec["text"]
        found["specification"] = text[:SPEC_CHARS] + (" [cut]" if len(text) > SPEC_CHARS else "")
    found["started"] = [{"title": g["title"], "statement": g["statement"][:600]} for g in begun]
    return found


def _left_for_later(groups: dict[str, Any]) -> dict[str, Any]:
    """The goal's follow-ups and the issues it left (whats_left.of_goal), as the planner is given them: enough to
    tell the work each covers, so it suggests none of it. A follow-up the tracker did not answer for has its ref and
    pull requests only. updates.digest reads the refs and pull requests, which come from Muxxy's own records."""
    return {
        "follow_ups": [
            {
                "ref": item["ref"],
                **({} if item["unread"] else {key: item[key] for key in ("title", "status", "closed")}),
                "pull_requests": [pull["url"] for pull in item["pull_requests"]],
            }
            for item in groups["follow_ups"]
        ],
        "left_issues": [
            {
                "ref": item["ref"],
                "title": item["title"],
                "reason": item["why"]["text"],
                **({"recorded": said.capped(item["why"]["raw"])} if item["why"]["raw"] else {}),
            }
            for item in groups["left"]
        ],
    }


def budget_for(goal: dict) -> Decimal:
    """The budget of a goal started from this one: this goal's, or DEFAULT_BUDGET_USD when it has none."""
    budget = goal.get("max_usd")
    return Decimal(str(budget)) if budget is not None else DEFAULT_BUDGET_USD


def fields_for(goal: dict, step: dict[str, Any]) -> dict[str, Any]:
    """The fields of the goal a step starts: the step's statement, and the first goal's repos, tracker and
    settings. It is planned from its statement, so nothing runs before its plan is approved."""
    return {
        **{name: goal[name] for name in HANDED_ON if goal.get(name) is not None},
        "tracker_settings": dict(goal.get("tracker_settings") or {}),
        "title": " ".join(step["title"].split())[:80] or None,
        "statement": step["statement"][:4000],
        "modality": "feature",
        "max_usd": budget_for(goal),
    }


async def write(
    told: prompts.Prompt, prompt: prompts.Prompt, transport: httpx.AsyncBaseTransport | None = None
) -> tuple[list[dict[str, Any]], str, str]:
    """One model call, and the writing pass on each of its texts (TEXTS). told comes from system(). Returns (steps,
    model, cost): each step's repos as the model named them, which NextSteps keeps to the goal's."""
    config = narratives.settings()
    try:
        result = await overview._structured(told, prompt, SCHEMA, transport, narratives.SPEND, config)
    except overview.OverviewError as err:
        raise NextStepsError(str(err)) from err
    where = outbound.for_console()
    steps = []
    for step in list(result["data"].get("steps") or [])[:MAX_STEPS]:
        texts = [str(step.get(key) or "").strip() for key in TEXTS]
        if not all(texts):
            continue
        written = await asyncio.gather(*(outbound.prepare(t, where) for t in texts))
        named = step.get("repos") if isinstance(step.get("repos"), list) else []
        repos = [str(repo).strip() for repo in named if str(repo).strip()]
        steps.append({**{key: str(text) for key, text in zip(TEXTS, written, strict=True)}, "repos": repos})
    return steps, str(config["model"]), str(result.get("usd_cost") or "0")


class NextSteps:
    """Serves a goal's next steps from storage, and writes them, in the background, only when its facts have
    changed. A read never waits for the model (see narratives.Narratives, which this follows). Each read also
    answers with what the goal's records say is left (whats_left.py), read from the tracker."""

    def __init__(self, tasks: Any, events: Any, writer: Writer | None = None, tracker: Any = None) -> None:
        self.tasks, self.events, self.writer, self.tracker = tasks, events, writer or write, tracker
        # The writing under way for each goal: two readers of one page share the one call.
        self._writing = narratives.Writing()
        # Why the last writing for a goal failed, with the facts it was for: told to the reads of the next minute.
        self._failed = narratives.Failed()

    @spend.records("next_steps_written")
    async def _write(self, goal_id: str, digest: str, prompt: prompts.Prompt, repos: list[str]) -> None:
        """Writes the steps and stores them. repos: the goal's, the only ones a step may name."""
        try:
            steps, model, cost = await self.writer(system(), prompt)
            steps = [
                {**step, "repos": goal_repos.among(repos, step.get("repos") or []), "id": step_id(step["statement"])}
                for step in steps
            ]
            replaced = await asyncio.to_thread(_save, goal_id, digest, steps, model, cost)
            self.events.emit(
                "next_steps_written",
                {"goal_id": goal_id, "digest": digest, "steps": len(steps), "model": model, "usd_cost": cost},
                actor="planner",
                tags={"goal_id": goal_id},
                event_id=stable_event_id("next_steps_written", goal_id, digest, since=replaced),
            )
        except outbound.Blocked as err:
            log.warning("the next steps of goal %s were left out: %s", goal_id, err, extra={"problem": "work"})
            self._failed.keep(goal_id, digest, "what I wrote didn't come out in plain words, so I left it out")
        except Exception as err:  # noqa: BLE001 - nobody awaits this task, so whatever fails is said to the next read
            # Most often the model call failed.
            log.warning(
                "the next steps of goal %s could not be written: %s", goal_id, err, extra={"problem": "outside"}
            )
            # The error is in the log; a person reads what happened and what to do.
            self._failed.keep(goal_id, digest, "they couldn't be written just now. Open this again in a minute")

    def _shown(self, kept: dict[str, Any] | None, begun: list[dict[str, Any]], goal: dict) -> dict[str, Any]:
        """What a read answers with from storage: the stored steps as they were stored (one written before `repos`
        and `done` has neither), each with the goal started from it, if one was, and what a goal started here is
        given."""
        by_step = {g["step"]: g for g in begun}
        steps = [
            {**step, "goal": ({k: g[k] for k in ("id", "title", "status")} if (g := by_step.get(step["id"])) else None)}
            for step in (kept or {}).get("steps") or []
        ]
        return {
            "goal_id": goal["id"],
            "steps": steps,
            "written_at": (kept or {}).get("written_at"),
            "started": [{k: g[k] for k in ("id", "title", "status")} for g in begun],
            "continues": continues(goal["id"]),
            # What a goal started here is given, for the page to say before the button is pressed.
            "budget_usd": f"{budget_for(goal):.2f}",
            # What planning it may spend: the figure the Change goal page names (goal_edits.what_happens).
            "planning_usd": plan_api._planning_usd(),
            "enabled": bool(narratives.settings()["enabled"]),
            "stale": False,
            "why": "",
            "writing": False,
        }

    async def for_goal(self, goal: dict, write_new: bool = True) -> dict[str, Any]:
        """The goal's next steps, with its follow-ups and the issues it left (whats_left.of_goal). write_new False:
        what is stored, with nothing written. Nothing is written either while the follow-ups cannot be read. With
        none stored and none to be written now, no steps, and `why` says why and what to do."""
        goal_id = goal["id"]
        seen = self._writing.seen(goal_id)
        begun = await asyncio.to_thread(started, goal_id)
        kept = await asyncio.to_thread(stored, goal_id)
        shown = await asyncio.to_thread(self._shown, kept, begun, goal)
        # What Muxxy's records say is left, read beside the facts the steps are written from.
        groups = whats_left.of_goal(goal, self.tracker, self.tasks, self.events)
        if not write_new:
            return shown | await groups
        gathered, found = await asyncio.gather(groups, asyncio.to_thread(_facts, goal, self.tasks, self.events, begun))
        shown |= gathered
        if gathered["unread"]:
            # The follow-ups could not be read, so facts without them would write steps that cover them, and write
            # them again once they are read. What is stored shows as it is.
            return shown | ({} if kept else {"why": whats_left.FOLLOW_UPS_UNREAD})
        found |= _left_for_later(gathered)
        repos = found["goal"]["repos"]
        digest = narratives._key(
            # The prompt too: steps written under an earlier prompt are written again under this one.
            _prompt_key(),
            updates.digest(found),
            goal["statement"],
            hashlib.sha256(str(found.get("specification") or "").encode()).hexdigest(),
            json.dumps(sorted(repos)),
            *sorted(g["id"] for g in begun),
        )
        if kept and kept["digest"] == digest:
            self._failed.clear(goal_id)
            return shown
        config = narratives.settings()
        if not config["enabled"]:
            why = "suggestions are turned off. Turn on narratives in Configuration, Planning"
        elif await asyncio.to_thread(narratives.over_limit):
            why = (
                "narratives and the suggestions in What's left have used today's "
                f"${Decimal(str(config['max_usd'])):.2f} limit. Raise it in Configuration, Planning, or look again "
                "tomorrow"
            )
        elif failed := self._failed.why(goal_id, digest):
            why = failed
        else:
            prompt = prompts.render("goal-facts", facts=json.dumps(found, indent=1, default=str))
            self._writing.start(
                goal_id, seen, "writing of next steps", lambda: self._write(goal_id, digest, prompt, repos)
            )
            return shown | {"stale": bool(kept), "writing": True}
        # Stored steps show as from before the goal's latest changes; with none, the read still has the rest.
        return shown | {"stale": bool(kept), "why": why}


def register(
    app: FastAPI, operator: Callable[..., str], load: Callable[[str], dict], next_steps: NextSteps, start: Starter
) -> None:
    """Adds the routes. load(goal_id) reads the goal or answers 404. start(fields, who) creates a goal as
    POST /v1/goals does."""
    # One start per step at a time: two clicks make one goal.
    starting: dict[tuple[str, str], asyncio.Lock] = {}

    @app.get("/v1/goals/{goal_id}/next-steps")
    async def read(goal_id: str, write: bool = Query(True), who: str = Depends(operator)) -> dict:
        """The goal's next steps, from storage, written again only when the goal has changed, with its follow-ups
        and the issues it left. write=false reads what is stored and writes nothing."""
        goal = await asyncio.to_thread(load, goal_id)
        return await next_steps.for_goal(goal, write)

    @app.post("/v1/goals/{goal_id}/next-steps/{step}/goal", status_code=201)
    async def start_goal(goal_id: str, step: str, who: str = Depends(operator)) -> dict:
        """Start a new goal from one of the goal's next steps: its statement, and this goal's repos, tracker
        and settings. It is planned first. A step already started answers with its goal, and makes no other."""
        goal = await asyncio.to_thread(load, goal_id)
        async with starting.setdefault((goal_id, step), asyncio.Lock()):
            begun = next((g for g in await asyncio.to_thread(started, goal_id) if g["step"] == step), None)
            if begun:
                return {"goal_id": begun["id"], "already": True}
            kept = await asyncio.to_thread(stored, goal_id)
            chosen = next((s for s in (kept or {}).get("steps") or [] if s["id"] == step), None)
            if chosen is None:
                raise errors.NotNow(
                    "that next step is no longer suggested: the goal has changed since. Reload the page "
                    "to see the steps suggested now"
                )
            made = await start(fields_for(goal, chosen), who)
            await asyncio.to_thread(_record_origin, made["id"], goal_id, step)
        return {"goal_id": made["id"], "already": False}
