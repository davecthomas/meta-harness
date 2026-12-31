"""A few plain sentences on a problem that needs Muxxy (docs/technical-design.md, Summaries).

During comparison, every problem that is not dismissed, of any kind (store.summarized), gets a summary. Once
decisions are live, a summary also needs a current decision for that problem alone. It gives two or
three short sentences in plain words on what broke and who or what it affects. What happens next is code's
(store.next_step), worked out from where the problem stands when it is shown. The card shows the summary above the
log line, and its issue opens with it (health/filing.py). A problem that stops qualifying loses its summary. Once a
problem's code is checked (health/assess.py), what the check says its line reports is its summary, and none is
written for it here.

The `health_issue` job writes it, from scrubbed facts: the facts code writes, the messages as their templates, and
the kind, each fenced as data. Its text is scrubbed again, goes through
`outbound.prepare` (the writing pass, credentials redacted), and is cut at a sentence to SUMMARY_CHARS.

The sweep that finds a problem writes its summary in that same pass, with every other problem still without one. No
more than MOST_PER_DAY calls go out in a day, counted in `planner.health_spend` (health/spend.py): each call sent,
answered or failed; nothing is counted when no call went out. Summaries need the job to have a model; System
health's settings do not hold them. A summary is written again only when its priority rose, its kind changed, it
came back after a fix, or its newest message's template changed. One that fails leaves the card without a summary,
is logged, and is tried again an hour later. An empty summary is first asked for again at once, told what was wrong
(ai.ask), and all of that counts as one call of the day's, though each ask is paid for. While summaries wait, the
Health page says why (`summary_held`), and the planner logs each new reason once.
"""

import asyncio
import hashlib
import logging
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from meta_harness import ai, db, outbound, user_keys
from meta_harness import prompts
from meta_harness.config import skills as shipped_skills
from meta_harness.health import authorization, decision_store, decisions, filing, model_permission, replay_guard
from meta_harness.health import rules, spend, store

log = logging.getLogger("meta_harness.health")

# How many summaries may be tried in a day. One try is up to ai.ASKS paid asks, when the model's answers are empty,
# and each ask is under the spend limits (ai.ask).
MOST_PER_DAY = 100
DAY = timedelta(days=1)
# How long a summary that failed waits before it is tried again.
FAILED_WAIT = timedelta(hours=1)
# The longest summary kept: a few short sentences fit well under it.
SUMMARY_CHARS = 600
# What each failure message ends with.
AGAIN = "It is tried again in an hour"
# Where the Health page sends a sysadmin to lift a hold: the configuration kind, or none.
AI_MODELS = "ai_models"

SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {
            "type": "string",
            "description": "Two or three short sentences: what broke, and who or what it affects.",
        }
    },
    "required": ["summary"],
    "additionalProperties": False,
}

# The prompt a summary is written from, filled by filing.within.
INPUT = "health-summary-input"
# The locked skill whose rules a summary is written to: a person who is no engineer reads it.
SKILL = "speak-simply"


def skill_text() -> str:
    """The plain-language rules: the shipped skill's text, without its frontmatter. Never the stored copy: the
    control plane puts this in a prompt, so a pull request decides what it says."""
    return shipped_skills.shipped_text(SKILL)


def check_settings() -> None:
    """Raises RuntimeError when the summaries' skill is missing or not locked."""
    shipped_skills.check_locked([SKILL])


def system_prompt() -> prompts.Prompt:
    """What the model is told (config/prompts/health-summary.txt): its job, then the plain-language skill to hold
    its summary to."""
    return prompts.render("health-summary", skill=skill_text())


# The reason summaries last waited for, logged once until it changes.
_held: list[str] = [""]


def basis(problem: dict[str, Any]) -> dict[str, Any]:
    """What a summary is written from, kept beside it: what, when it changes, makes the summary worth writing
    again (stale). problem: as the Health page shows it."""
    return {
        "kind": problem["kind"],
        "priority": problem["priority"],
        "regressed": int((problem.get("regressed") or {}).get("count") or 0),
        "refiled": problem.get("refiled") or "",
        "template": filing.template(str(problem.get("message") or "")),
        "rules": rules_mark(),
    }


def rules_mark() -> str:
    """A short mark of what the model is told (system_prompt): when the plain-language rules change, every
    summary written under the old ones is written again."""
    return hashlib.sha256(system_prompt().text.encode()).hexdigest()[:12]


def stale(then: dict[str, Any] | None, now: dict[str, Any]) -> bool:
    """Whether a summary written from `then` is to be written again: there is none, the priority rose, the kind
    changed, the problem came back after a fix, its newest message's template changed, or the rules it was
    written to changed."""
    if not then:
        return True
    rose = now["priority"] == rules.HIGH and then.get("priority") != rules.HIGH
    back = now["regressed"] > int(then.get("regressed") or 0) or (now["refiled"] and not then.get("refiled"))
    changed = now["kind"] != then.get("kind") or now["template"] != then.get("template")
    return bool(rose or back or changed or now.get("rules") != then.get("rules"))


def prompt(problem: dict[str, Any], named: dict[str, str], chars: int) -> prompts.Prompt:
    """The model's prompt (config/prompts/health-summary-input.txt): the facts and the kind, and the messages as
    templates, each fenced and labeled as data, scrubbed, and cut inside its fences to chars. problem: as the Health
    page shows it, with its row (`row`)."""
    facts = filing.scrub("\n".join([*filing.facts(problem), f"- Kind: {problem['kind']}"]), named)
    messages = filing.scrub("\n".join(filing.templates(problem, named)), named)
    return filing.within(INPUT, chars, facts=facts, messages=messages)


def cut(text: str, chars: int = SUMMARY_CHARS) -> str:
    """The text cut to at most chars at the end of a sentence, or, with none in reach, at the end of a word."""
    text = text.strip()
    if len(text) <= chars:
        return text
    head = text[:chars]
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", head)]
    if ends:
        return head[: ends[-1]].strip()
    space = head.rfind(" ")
    return head[:space].rstrip(" ,;:") if space > 0 else ""


def _picked(now: datetime) -> list[tuple[dict[str, Any], authorization.Permit]]:
    """Pick summaries and their decisions from one snapshot. A later switch cannot retarget queued calls."""
    with db.session(autocommit=True) as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        generation = decision_store.generation(conn)
        if generation.live not in ("legacy", decisions.GENERATION):
            return []
        records = decision_store.load(conn) if generation.live == decisions.GENERATION else {}
        eligible = replay_guard.eligible(conn, generation) if generation.live == "legacy" else None
        shown = [*store.listed(conn, now), *store.listed(conn, now, quiet=True)]
        with conn.cursor(row_factory=dict_row) as cur:
            rows = {r["signature"]: r for r in cur.execute("SELECT * FROM planner.health_problem").fetchall()}
    counts = Counter(item.signature for item in records.values())
    unique = {
        item.signature: item
        for item in records.values()
        if counts[item.signature] == 1
        and not item.dismissed
        and replay_guard.fresh(item, generation)
        and item.current(now, generation.completed_at).decision.status == "active"
    }
    due, cleared = [], []
    for problem in shown:
        signature = problem["signature"]
        row = rows.get(signature)
        if row is None or eligible is not None and signature not in eligible:
            continue
        if not store.summarized(problem):
            if row.get("summary") and generation.live == "legacy":
                cleared.append(signature)
            continue
        record = unique.get(signature)
        if generation.live != "legacy" and not record:
            continue
        permit = authorization.Permit(signature, "summary", record, run_id=generation.run_id)
        if record:
            problem = {**problem, "priority": record.decision.priority}
        if (answer := store.checked(row)) and model_permission.matches(permit, answer):
            # Its check says what its line reports, which is its summary now.
            continue
        failed = row.get("summary_failed_at")
        if failed is not None and now - failed < FAILED_WAIT:
            continue
        prior = row.get("summary_basis")
        if row.get("summary") and model_permission.matches(permit, prior) and not stale(prior, basis(problem)):
            continue
        due.append(({**problem, "row": row}, permit))
    if cleared:
        with db.session() as conn:
            current = decision_store.generation(conn, lock=True)
            if current.live != "legacy" or current.run_id != generation.run_id:
                return []
            conn.execute(
                "UPDATE planner.health_problem SET summary = NULL, summary_at = NULL, summary_basis = NULL "
                "WHERE signature = ANY(%s)",
                (cleared,),
            )
    return due


def _hold(why: str, config: str = "") -> None:
    """Keeps why summaries wait, for the Health page, and logs a reason once, when it starts. Empty: none waits."""
    if why and why != _held[0]:
        log.info("system health writes no summaries now: %s", why)
    _held[0] = why
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.health_cursor SET summary_held = %s, summary_held_config = %s WHERE id = 1",
            (why or None, config or None),
        )


def held() -> dict[str, str]:
    """Why summaries wait now, as the Health page shows it, and the configuration that lifts it; empty when none
    waits."""
    with db.session(autocommit=True) as conn:
        row = conn.execute(
            "SELECT summary_held, summary_held_config FROM planner.health_cursor WHERE id = 1"
        ).fetchone()
    return {"why": (row[0] if row else None) or "", "config": (row[1] if row else None) or ""}


def _tried_today(now: datetime) -> int:
    with db.session(autocommit=True) as conn:
        return spend.tries_since(conn, (spend.SUMMARY, spend.SUMMARY_FAILED), now - DAY)


def _keep(permit: authorization.Permit, text: str, made_from: dict[str, Any], now: datetime) -> None:
    with db.session() as conn:
        model_permission.require(conn, permit)
        conn.execute(
            "UPDATE planner.health_problem SET summary = %s, summary_at = %s, summary_basis = %s, "
            "summary_failed_at = NULL WHERE signature = %s",
            (text, now, Jsonb({**made_from, **model_permission.identity(permit)}), permit.signature),
        )


def _failed(permit: authorization.Permit, err: BaseException, now: datetime) -> None:
    """Holds the problem's summary back an hour, and logs why."""
    signature = permit.signature
    try:
        with db.session() as conn:
            model_permission.require(conn, permit)
            conn.execute(
                "UPDATE planner.health_problem SET summary_failed_at = %s WHERE signature = %s", (now, signature)
            )
    except authorization.Stale:
        return
    log.warning(
        "system health could not summarize problem %s: %s: %s", signature, type(err).__name__, err,
        extra={"problem": "defect"},
    )  # fmt: skip


def _said(data: dict[str, Any], named: dict[str, str]) -> str:
    """The summary an answer holds, on one line and scrubbed; "" for none. Its check and what is kept both read it."""
    return filing.scrub(" ".join(str(data.get("summary") or "").split()), named)


async def _one(
    problem: dict[str, Any], permit: authorization.Permit, transport: httpx.AsyncBaseTransport | None, now: datetime
) -> bool:
    """Writes one problem's summary, recording what it cost. Returns whether it was kept. A failure is logged and
    holds the problem back an hour."""
    signature = problem["signature"]
    try:
        named = await asyncio.to_thread(filing.titles, [*problem["tasks"], *problem["goals"]])
        chars = int(filing.settings()["body_chars"])
        system, shown = system_prompt(), prompt(problem, named, chars)
        await asyncio.to_thread(model_permission.check, permit)
    except authorization.Stale:
        return False
    except Exception as err:  # noqa: BLE001 - preparation failed before a call went out
        await asyncio.to_thread(_failed, permit, err, now)
        return False
    try:
        data, _, usd_cost = await filing.structured(
            system,
            shown,
            SCHEMA,
            transport,
            AGAIN,
            check=lambda data: ai.empty({"summary": _said(data, named)}, "summary"),
        )
    except Exception as err:  # noqa: BLE001 - one problem's failure never ends the pass
        # A call refused before it left (no payer named, no key) is not counted.
        if getattr(err, "sent", not isinstance(err, (user_keys.NoPayer, user_keys.NoKeys))):
            # Only the count: what a failed call cost is recorded where every cost is (ai.ask).
            await asyncio.to_thread(spend.record, signature, spend.SUMMARY_FAILED, 0, now)
        await asyncio.to_thread(_failed, permit, err, now)
        return False
    # The call answered, so it counts, whatever happens to its text.
    await asyncio.to_thread(spend.record, signature, spend.SUMMARY, usd_cost, now)
    try:
        await asyncio.to_thread(model_permission.check, permit)
        checked = await outbound.prepare(_said(data, named), outbound.for_console(redact=True))
        kept = cut(str(checked))
        if not kept:
            raise filing.FilingError(f"the summary has no sentence or word to keep. {AGAIN}")
        await asyncio.to_thread(_keep, permit, kept, basis(problem), now)
    except authorization.Stale:
        return False
    except Exception as err:  # noqa: BLE001 - one problem's failure never ends the pass
        await asyncio.to_thread(_failed, permit, err, now)
        return False
    return True


async def run(transport: httpx.AsyncBaseTransport | None = None, now: datetime | None = None) -> list[str]:
    """Writes the summaries due this pass, within the day's cap, and clears those whose problem stopped qualifying.
    Returns the signatures written. Records why summaries wait, when they do."""
    now = now or datetime.now(UTC)
    due = await asyncio.to_thread(_picked, now)
    if filing.settings().get("engine") == "none":
        await asyncio.to_thread(
            _hold, "the job Summarize System health problems has no model. Pick one under AI models", AI_MODELS
        )
        return []
    if not due:
        await asyncio.to_thread(_hold, "")
        return []
    room = MOST_PER_DAY - await asyncio.to_thread(_tried_today, now)
    if room <= 0:
        why = f"{MOST_PER_DAY} summaries were tried in the last day, the most a day allows. More are written tomorrow"
        await asyncio.to_thread(_hold, why)
        return []
    written: list[str] = []
    for problem, permit in due[:room]:
        if await _one(problem, permit, transport, now):
            written.append(problem["signature"])
    await asyncio.to_thread(_hold, "")
    return written
