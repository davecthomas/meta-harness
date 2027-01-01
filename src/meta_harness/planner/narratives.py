"""Narrative summaries of a goal's work, each written for one kind of reader, and one across goals.

    GET /v1/overview/personas             the readers a narrative can be written for
    GET /v1/goals/{id}/narrative?persona= the goal's narrative for that reader
    GET /v1/overview/narrative?persona=   one summary of the running goals' narratives, for that reader

The planner's updates tell the operator where a goal stands as it moves. A narrative is for passing on: a few
paragraphs on what the goal is for, what has been done and what is left, shaped toward its reader. A product
manager is told what users get and what is at risk; a developer what changed in the code and what is open.
The readers are Narrative readers on the Advanced settings, so a deployment names its own.

A narrative is written from facts, never from memory: the same facts an update is written from
(updates.facts), by one call to a model of low cost. It is kept with the digest of those facts and read from
storage until they change, so opening a page spends nothing. The Overview's summary is written from the goals'
stored narratives, and kept the same way against their digests.

Settings are the planning configuration's `narratives` (the model, goal drafting's when it names none, and the token
limit) and three on the Advanced settings (config/advanced.py): whether they are written (Narratives and What's left
suggestions), the readers (Narrative readers), and what they may cost in a day, UTC (Daily cap on narratives and
What's left suggestions). Past that, a narrative that is stored is served as it is, marked as older than the goal,
and one that is not says so. A call that fails does the same. Each writing ends with a `narrative_written` event with
what it cost, whether or not it gave a narrative: the event tells a page to read again, and the read says which.
"""

import asyncio
import hashlib
import json
import logging
import time
from decimal import Decimal, InvalidOperation
from collections.abc import Awaitable, Callable, Coroutine, Hashable
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Query

from meta_harness.config import ai_models
from meta_harness import ai, db, display, outbound, owners
from meta_harness import prompts
from meta_harness.events.client import stable_event_id
from meta_harness.planner import assignees, drafting, overview, planning, plans, store, updates, voice
from meta_harness.supervisor import ledger
from meta_harness import errors
from meta_harness import spoken
from meta_harness import passes
from datetime import datetime

from meta_harness import spend, work
from meta_harness import inbound

log = logging.getLogger("meta_harness.planner")

OVERVIEW = "overview"
# What the planning configuration's `narratives` is when it leaves a setting out.
DEFAULTS: dict[str, Any] = {"model": "", "max_response_tokens": 900}
# The readers of a deployment whose Advanced settings name none: the default of Narrative readers. A deployment that
# keeps its configuration in the database was seeded before narratives existed, so its planning document has no
# `narratives` at all: without these it would have no reader to offer. One that names its own gets only those.
READERS: dict[str, dict[str, str]] = {
    "product": {
        "label": "Product",
        "reader": (
            "A product manager. They care about what users will get, what has shipped, what is at risk and "
            "what is waiting on a decision. Leave out code, file names and pull request numbers."
        ),
    },
    "developer": {
        "label": "Developer",
        "reader": (
            "A developer picking the work up. They care about what changed in the code and where. Say which "
            "pull requests merged or are open, what is blocked and why, and what is left to build."
        ),
    },
}
SCHEMA = {
    "type": "object",
    "properties": {"narrative": {"type": "string", "description": "The narrative, as plain paragraphs."}},
    "required": ["narrative"],
    "additionalProperties": False,
}


class NarrativeError(errors.OutsideError, RuntimeError):
    """A narrative could not be written, and none is stored to serve in its place."""


def settings() -> dict[str, Any]:
    """The planning configuration's `narratives`, with what it leaves out, and the three Advanced settings read now:
    `enabled`, `max_usd` and `personas`. With no model of its own, they are written by the model that drafts and
    names goals."""
    from meta_harness.config import advanced

    config = {**DEFAULTS, **(planning.settings().get("narratives") or {})}
    config["enabled"] = bool(advanced.value("narratives_enabled"))
    config["max_usd"] = advanced.value("narratives_max_usd")
    config["personas"] = advanced.value("narrative_readers") or READERS
    if not config.get("model"):
        drafter = drafting.settings()
        config["model"] = f"{drafter['engine']}:{drafter['model']}"
    # The first of the job's models the payer has a key for (config/ai_models.py).
    config["model"] = ai_models.first_model("report", config["model"])
    return config


def check(document: dict[str, Any]) -> list[str]:
    """Problems with a planning configuration's `narratives`. Its `max_usd`, `enabled` and `personas` moved to the
    Advanced settings, which hold their ranges: here they keep only their type, until a later change removes them."""
    found = document.get("narratives", {})
    if not isinstance(found, dict):
        return ["narratives must be an object: the settings of the narrative summaries"]
    reasons = []
    model = found.get("model", "")
    if not isinstance(model, str) or (model and not all(model.partition(":")[::2])):
        reasons.append("narratives.model must be <engine>:<model>, or left out to use goal drafting's model")
    tokens = found.get("max_response_tokens", 1)
    if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 1:
        reasons.append("narratives.max_response_tokens must be a whole number above 0: the most tokens one may be")
    try:
        if not Decimal(str(found.get("max_usd", "1.00"))).is_finite():
            raise InvalidOperation
    except InvalidOperation:
        reasons.append("narratives.max_usd must be an amount: the most narratives may cost in a day")
    personas = found.get("personas", {})
    if not isinstance(personas, dict):
        return reasons + ["narratives.personas must be an object: each reader by a short id"]
    for name, persona in personas.items():
        ok = isinstance(persona, dict) and all(
            isinstance(persona.get(key), str) and persona[key].strip() for key in ("label", "reader")
        )
        if not ok:
            reasons.append(
                f"narratives.personas.{name} must have a label, the name shown, and a reader, who the "
                "narrative is written for and what they care about"
            )
    return reasons


def check_settings() -> None:
    """Raises RuntimeError naming what is wrong with the planning configuration's `narratives`."""
    if reasons := check(planning.settings()):
        raise RuntimeError(f"the planning configuration's narratives: {'; '.join(reasons)}")


def personas() -> list[dict[str, str]]:
    """The readers a narrative can be written for, in the configuration's order."""
    return [{"id": name, "label": str(p["label"])} for name, p in (settings().get("personas") or {}).items()]


def _persona(name: str) -> dict[str, str]:
    found = (settings().get("personas") or {}).get(name)
    if not found:
        known = ", ".join(p["id"] for p in personas()) or "none are set up"
        raise errors.YoursToFix(f"no reader {name!r}: choose one of {known}")
    return found


def stored(scope: str, persona: str) -> dict[str, Any] | None:
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT digest, body, model, written_at FROM planner.narrative WHERE scope = %s AND persona = %s",
            (scope, persona),
        ).fetchone()
    return {"digest": row[0], "text": row[1], "model": row[2], "written_at": row[3].isoformat()} if row else None


def _save(scope: str, persona: str, digest: str, text: str, model: str, usd_cost: str) -> str:
    """Stores the narrative in place of the one kept for its scope and reader. Returns when that one was written,
    or "" for none. Only the latest is kept, so facts that come back to an earlier state are written again, and
    that time tells the new write's event from the earlier one's (stable_event_id's since)."""
    with db.session(autocommit=True) as conn, conn.transaction():
        replaced = conn.execute(
            "SELECT written_at FROM planner.narrative WHERE scope = %s AND persona = %s FOR UPDATE", (scope, persona)
        ).fetchone()
        conn.execute(
            "INSERT INTO planner.narrative (scope, persona, digest, body, model, usd_cost) "
            "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (scope, persona) DO UPDATE SET digest = EXCLUDED.digest, "
            "body = EXCLUDED.body, model = EXCLUDED.model, usd_cost = EXCLUDED.usd_cost, written_at = now()",
            (scope, persona, digest, text, model, Decimal(usd_cost)),
        )
    return replaced[0].isoformat() if replaced else ""


# What the spend limits count a narrative's or a goal's next steps' model call as (meta_harness/spend.py).
SPEND = "narratives"
# The Advanced settings a reason for no narrative names, by key, served beside it as `fix_field` so the console links
# the field for a sysadmin, and the page that holds them (config/advanced.py PLACE).
SWITCH, CAP, PLACE = "narratives_enabled", "narratives_max_usd", "config:advanced"
# Why there is no new narrative, when a sysadmin's setting stops it: narratives are off, or the day's cap is spent.
OFF_SAID = "narratives are off. A sysadmin can turn on Narratives and What's left suggestions"
CAP_SAID = (
    "narratives have used today's {usd} limit. Read this again tomorrow. A sysadmin can raise Daily cap on "
    "narratives and What's left suggestions"
)


def _before(since: datetime) -> Decimal:
    """What the day had spent in this feature's own table, which held it before the one ledger did."""
    with db.session(autocommit=True) as conn:
        row = conn.execute("SELECT usd FROM planner.narrative_spend WHERE day = %s", (since.date(),)).fetchone()
    return Decimal(row[0]) if row else Decimal(0)


# What narratives and the suggestions in What's left (next_steps.py) may cost in a day (UTC): Daily cap on narratives
# and What's left suggestions, on the Advanced settings.
spend.limit(
    spend.Limit(
        name="narratives",
        says="narratives and the suggestions in What's left",
        window_says="today (UTC)",
        raise_it="Read this again tomorrow. A sysadmin can raise Daily cap on narratives and What's left suggestions.",
        purposes=(SPEND,),
        since=spend.day,
        most=lambda: _day_most(),
        before=_before,
        fix_at=PLACE,
        fix_field=CAP,
    )
)


def _day_most() -> Decimal:
    from meta_harness.config import advanced

    return advanced.value("narratives_max_usd")


def over_limit() -> bool:
    """Whether narratives and next steps have used the day's limit."""
    return spend.over(work.current(), SPEND) is not None


def _goal_facts(goal: dict, tasks: Any, events: Any) -> dict[str, Any]:
    """What the planner's records say of the goal: the facts an update is written from (updates.facts). The goal
    was read before its plan, so the plan read decides whether the planner is still writing (planning.as_read)."""
    with db.session(autocommit=True) as conn:
        links, plan = store.links(conn, goal["id"]), plans.latest(conn, goal["id"])
    goal, _ = planning.as_read(goal, plan, None)
    found = updates.facts(
        goal, links, tasks.list(None, goal["id"], None), plan, None, ledger.read(None, goal["id"], 10)
    )
    if unassigned := assignees.not_assigned(events, goal["id"], links):
        found["not_assigned"] = unassigned
    return found


def _key(*parts: str) -> str:
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def voiced() -> prompts.Prompt:
    """The planner's tone and technical detail (voice.py), for writing a person reads that has its own length:
    a narrative and a goal's next steps."""
    return voice.tone_and_detail(planning.settings())


def _reader(persona: dict[str, str]) -> prompts.Prompt:
    """Whom a narrative is for (config/prompts/narrative-reader.txt)."""
    return prompts.render("narrative-reader", reader=persona["reader"])


# What writes a narrative: (system prompt, prompt, reader) to (text, model, cost).
Writer = Callable[[prompts.Prompt, prompts.Prompt, prompts.Prompt], Awaitable[tuple[str, str, str]]]


async def write(
    system: prompts.Prompt,
    prompt: prompts.Prompt,
    reader: prompts.Prompt,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[str, str, str]:
    """One model call and the writing pass on its words. The model reads the task in the planner's voice
    (config/prompts/narrative-*.txt), then the writing rules, then the reader. The reader comes last because it
    decides what to leave out (a product manager's leaves out code), and an instruction buried under the rules
    was ignored: the Product narrative talked about code. Returns (text, model, cost)."""
    config = settings()
    answer = await overview._structured(
        system, prompt, SCHEMA, transport, SPEND, config, last=reader, check=lambda data: ai.empty(data, "narrative")
    )
    text = str(answer.data["narrative"]).strip()
    where = outbound.for_console()
    return str(await outbound.prepare(text, where)), str(config["model"]), answer.usd


class Writing:
    """The background write under way for each key: a narrative, or a goal's next steps (next_steps.py).

    A read looks at storage, then decides whether to start a write. A write that saved and ended between the
    two was taken for none at all, and the same words were written again: a second model call for the same
    facts. So a read takes `seen` before it looks at storage, and `start` goes by what it saw then."""

    def __init__(self) -> None:
        self._under_way: dict[Hashable, asyncio.Task[Any]] = {}

    def seen(self, key: Hashable) -> tuple[asyncio.Task[Any] | None, bool]:
        """What a read takes before it looks at storage: the latest write, and whether it was under way then."""
        latest = self._under_way.get(key)
        return latest, latest is not None and not latest.done()

    def start(
        self,
        key: Hashable,
        seen: tuple[asyncio.Task[Any] | None, bool],
        name: str,
        write: Callable[[], Coroutine[Any, Any, Any]],
    ) -> None:
        """Starts write() in the background, unless a write was under way when the read looked at storage, or
        another read has started one since. What that write stores, the next read finds."""
        latest, under_way = seen
        if not under_way and self._under_way.get(key) is latest:
            self._under_way[key] = passes.once(name, write())


# How long the reason a write failed is told to every read of the same facts. The reason asks the person to look
# again in a minute, and the console tries a refused read again at once: a reason told to one read only went to
# that try unseen, and the try after it started another model call.
FAILED_FOR_S = 60.0


def _now() -> float:
    """The clock a failure's age is told by: a test moves it on."""
    return time.monotonic()


class Failed:
    """Why the last background write for each key failed, with the facts it was for: a narrative, or a goal's next
    steps (next_steps.py). Every read of those facts says why for FAILED_FOR_S, and the first read after that
    writes again. So the read that follows a failed write's event says the reason, and asks for no new model call."""

    def __init__(self) -> None:
        self._why: dict[Hashable, tuple[str, str, float]] = {}

    def keep(self, key: Hashable, digest: str, why: str) -> None:
        """Keeps why the write for these facts failed."""
        self._why[key] = (digest, why, _now())

    def why(self, key: Hashable, digest: str) -> str | None:
        """Why the last write for these facts failed, when it failed less than FAILED_FOR_S ago. None when it did
        not fail, failed for other facts, or failed long enough ago to try again."""
        found = self._why.get(key)
        if found is None:
            return None
        facts, why, at = found
        if facts != digest or _now() - at >= FAILED_FOR_S:
            del self._why[key]
            return None
        return why

    def clear(self, key: Hashable) -> None:
        """Forgets the failure: what is stored was written from the facts as they are."""
        self._why.pop(key, None)


def tried(tries: list[spend.Try]) -> dict[str, str]:
    """The model and the cost that the event of a failed write holds, from the calls it made: no model and no cost when
    it made none. The writing pass's calls are left out, as from a narrative that was written: they have an event of
    their own."""
    calls = [one for one in tries if one.purpose == SPEND]
    return {
        "model": calls[-1].model if calls else "",
        "usd_cost": str(sum((one.usd for one in calls), Decimal(0))),
    }


class Narratives:
    """Serves each narrative from storage, and writes one, in the background, only when its facts have changed.

    A narrative takes a model call and the writing pass, which together can outlast what a browser, or the
    proxy in front of the edge, waits for an answer. So a read never waits for one: it answers at once with
    what is stored and `writing: true`, the write goes on by itself, and its event tells the page to read again.
    """

    def __init__(self, tasks: Any, events: Any, writer: Writer | None = None) -> None:
        self.tasks, self.events, self.writer = tasks, events, writer or write
        # The write under way for each narrative: two readers of one page share the one call.
        self._writing = Writing()
        # Why the last write of a narrative failed, with the facts it was for: told to the reads of the next minute.
        self._failed = Failed()

    @spend.records("narrative_written")
    async def _write(
        self,
        key: tuple[str, str],
        digest: str,
        system: prompts.Prompt,
        prompt: prompts.Prompt,
        reader: prompts.Prompt,
    ) -> None:
        """Writes and stores one narrative. A failure is kept for the next read to say, and then recorded as the same
        event as a narrative that was written: it tells the page to read again."""
        scope, name = key
        started = time.monotonic()
        about = "" if scope.startswith(OVERVIEW) else scope
        with spend.counted() as tries:
            try:
                # The Overview has its goals' narratives written, and its request names none of them.
                with work.current().on(about).run():
                    text, model, cost = await self.writer(system, prompt, reader)
                replaced = await asyncio.to_thread(_save, scope, name, digest, text, model, cost)
                self.events.emit(
                    "narrative_written",
                    {"scope": scope, "persona": name, "digest": digest, "model": model, "usd_cost": cost},
                    actor="planner",
                    tags={"goal_id": about} if about else {},
                    event_id=stable_event_id("narrative_written", scope, name, digest, since=replaced),
                )
                log.info("the narrative of %s for %s was written in %.0f s", scope, name, time.monotonic() - started)
                return
            except outbound.Blocked as err:
                log.warning("the narrative of %s for %s was left out: %s", scope, name, err, extra={"problem": "work"})
                self._failed.keep(key, digest, "what I wrote didn't come out in plain words, so I left it out")
            except Exception as err:  # noqa: BLE001 - nobody awaits this task: whatever fails is said to the next read
                # Most often the model call failed.
                log.warning(
                    "the narrative of %s for %s could not be written: %s",
                    scope,
                    name,
                    err,
                    extra={"problem": "outside"},
                )
                # The error is in the log; a person reads what happened and what to do.
                self._failed.keep(key, digest, "it couldn't be written just now. Open this again in a minute")
        # Each failure has an event id of its own: the stable one belongs to the narrative written after it.
        self.events.emit(
            "narrative_written",
            {"scope": scope, "persona": name, "digest": digest, **tried(tries)},
            actor="planner",
            tags={"goal_id": about} if about else {},
        )

    async def _fresh(
        self,
        scope: str,
        name: str,
        digest: str,
        system: prompts.Prompt,
        prompt: prompts.Prompt,
        persona: dict,
        writes: bool = True,
    ) -> dict[str, Any]:
        """The stored narrative when it was written from these facts. Else what is stored, marked `writing`,
        with a new one started in the background. One that cannot be written is served as stored, marked older
        than the facts, with why. writes: whether this reader may have it written, on their keys; one who may not
        gets what is stored."""
        key = (scope, name)
        seen = self._writing.seen(key)
        kept = await asyncio.to_thread(stored, scope, name)
        shown = {"scope": scope, "persona": name, "label": persona["label"], "writing": False}
        if kept and kept["digest"] == digest:
            self._failed.clear(key)
            return shown | kept | {"stale": False, "why": ""}
        config = settings()
        why, field = "", ""
        if not writes:
            why = "Muxxy writes it again when the goal's owner opens the goal"
        elif not config["enabled"]:
            why, field = OFF_SAID, SWITCH
        elif await asyncio.to_thread(over_limit):
            why, field = CAP_SAID.format(usd=display.money(config["max_usd"])), CAP
        elif failed := self._failed.why(key, digest):
            why = failed
        else:
            self._writing.start(
                key, seen, "writing of a narrative", lambda: self._write(key, digest, system, prompt, _reader(persona))
            )
            none_yet = {"digest": "", "text": "", "model": "", "written_at": None}
            return shown | (kept or none_yet) | {"stale": bool(kept), "why": "", "writing": True}
        if kept:
            return shown | kept | {"stale": True, "why": why} | ({"fix_field": field} if field else {})
        missing = NarrativeError(why)
        missing.fix_field = field or None
        raise missing

    async def for_goal(self, goal: dict, name: str) -> dict[str, Any]:
        persona = _persona(name)
        found = await asyncio.to_thread(_goal_facts, goal, self.tasks, self.events)
        digest = _key(updates.digest(found), name, persona["reader"], goal["statement"])
        system = prompts.render("narrative-goal", voice=voiced())
        prompt = prompts.render("goal-facts", facts=json.dumps(found, indent=1, default=str))
        # Only whoever may change the goal has it written: the model is paid by whoever asks.
        return await self._fresh(goal["id"], name, digest, system, prompt, persona, owners.may_change(goal))

    async def for_overview(self, name: str) -> dict[str, Any]:
        persona = _persona(name)
        # One summary for each owner, over their own running goals: a console user never reads another's.
        mine = owners.asking()
        scope = f"{OVERVIEW}:{mine}" if mine else OVERVIEW
        goals = await asyncio.to_thread(overview.running_goals)
        if not goals:
            return {
                "scope": scope, "persona": name, "label": persona["label"], "text": "", "written_at": None,
                "stale": False, "why": "", "goals": 0, "writing": False,
            }  # fmt: skip
        each = []
        for goal in goals:
            try:
                each.append((goal, await self.for_goal(goal, name)))
            except NarrativeError as err:
                log.warning(
                    "goal %s has no narrative for the Overview's summary: %s",
                    goal["id"],
                    err,
                    extra={"problem": "outside"},
                )
        if not each:
            raise NarrativeError("no running goal has a narrative yet, and none could be written just now")
        if any(n["writing"] for _, n in each):
            # A goal's own narrative is being written: the summary over them waits for it, and is not written
            # from one that is about to change.
            kept = await asyncio.to_thread(stored, scope, name)
            none_yet = {"digest": "", "text": "", "model": "", "written_at": None}
            return (
                {"scope": scope, "persona": name, "label": persona["label"], "goals": len(each)}
                | (kept or none_yet)
                | {"stale": bool(kept), "why": "", "writing": True}
            )
        digest = _key(name, persona["reader"], *sorted(f"{g['id']}:{n['digest']}" for g, n in each))
        told = [{"goal": g.get("title") or g["statement"][:80], "narrative": n["text"]} for g, n in each]
        system = prompts.render("narrative-overview", voice=voiced())
        prompt = prompts.render("narrative-overview-input", narratives=json.dumps(told, indent=1))
        return await self._fresh(scope, name, digest, system, prompt, persona) | {"goals": len(each)}


def register(app: FastAPI, operator: Callable[..., str], load: Callable[[str], dict], narratives: Narratives) -> None:
    """Adds the routes. load(goal_id) reads the goal or answers 404."""

    def refused(err: NarrativeError) -> errors.MuxxyError:
        # Its reason says what to do when it knows, or names the setting a sysadmin changes; else the refusal does.
        then = "" if "again" in str(err) or err.fix_field else ". Try again in a minute"
        found = inbound.NotReady(f"there is no narrative to show yet: {err}{then}")
        found.fix_field = err.fix_field
        return found

    @app.get(
        "/v1/overview/personas",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the readers a narrative can be written for.",
                (
                    "who can the narrative be written for",
                    "list the narrative readers",
                    "show the narrative readers",
                ),
            )
        ),
    )
    def readers(who: str = Depends(operator)) -> dict:
        """The readers a narrative can be written for, for a page to offer."""
        return {"personas": personas(), "enabled": bool(settings()["enabled"])}

    @app.get(
        "/v1/goals/{goal_id}/narrative",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Tells the story of the goal so far, written for the reader named.",
                (
                    "tell me the story of the goal",
                    "write the goal's narrative for {persona}",
                    "give me the goal's narrative",
                ),
                takes={"goal_id": spoken.Input.goal(), "persona": spoken.Input.words()},
            )
        ),
    )
    async def goal_narrative(goal_id: str, persona: str = Query(min_length=1), who: str = Depends(operator)) -> dict:
        """The goal's narrative for that reader: from storage, written again only when the goal has changed."""
        goal = await asyncio.to_thread(load, goal_id)
        try:
            return owners.spend_shown(goal, await narratives.for_goal(goal, persona))
        except NarrativeError as err:
            raise refused(err) from err

    @app.get(
        "/v1/overview/narrative",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Sums up the running goals as one story, written for the reader named.",
                (
                    "tell me the story of the running goals",
                    "write the overview narrative for {persona}",
                    "give me the overview narrative",
                ),
                takes={"persona": spoken.Input.words()},
            )
        ),
    )
    async def overview_narrative(persona: str = Query(min_length=1), who: str = Depends(operator)) -> dict:
        """One summary of the running goals' narratives for that reader, kept until one of them changes."""
        try:
            return await narratives.for_overview(persona)
        except NarrativeError as err:
            raise refused(err) from err
