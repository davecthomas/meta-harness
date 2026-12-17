"""Issue sizing: how big an issue is, and what it lacks, before the planner makes it a task.

One issue became 2,100 changed lines across 22 files and a task that spent its
whole limit unresolved. So the sweep sizes each issue the first time it sees
one, with one cheap model call through the HTTP Gateway's /v1/structured: the
engine and model config/planner.json's issue_sizing names, never code. The
engine is one the gateway serves completions on; the router classifier's own
(openai-decisions) is not, and the gateway answers it 503. The model reads the issue's title and body and answers its size (small,
medium or large), its reasons, what it is missing (acceptance checks, paths, a
testable outcome) and, for a large one, the smaller issues it would split
into. Whether an issue lacks acceptance checks or paths is the planner's own
reading, `issue_text.lacking`: no list under an acceptance checks heading (`issue_text.CHECK_HEADINGS`) or no `Paths:`
line. A testable outcome is the model's call. When the model calls checks or paths
missing that the planner reads in the issue, it most likely means they do not
prove or cover the change: the sizing records that as a doubt, with the
model's reason. A doubt is shown on the card and holds nothing.

What the sweep does with a size (sweep.py):

- A large issue is held, not made a task, with the suggested split, until an
  operator runs it anyway or splits it.
- An issue missing something runs, with the gap on its card, unless its goal
  sets strict_issues, which holds it.
- The size is stored on the task as its complexity (small: low, medium:
  medium, large: high), and a task's spend limit is the one its issue names
  on a `Spend limit: $N` line, else the task policy's max_usd_by_size for its
  size.

Sizing calls start at most issue_sizing.max_per_minute a minute (30 when left out), across every goal, and
one the gateway turns away for its rate limit waits as long as the gateway asks, then is sent again: a plan
of fourteen tasks once met the gateway's limit of 60 requests a minute and was shown with none of them sized.

issue_sizing.engine "none" turns sizing off: every issue runs unsized, as
before sizing. A sizing call that fails leaves an issue never sized waiting,
with no task, for the next sweep to size it again: no issue runs unsized
while sizing is on.

Environment: GATEWAY_URL and GATEWAY_API_KEY, the HTTP Gateway the meta-harness calls.
"""

import asyncio
import json
import logging
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from functools import cache
from typing import Any, Awaitable, Callable

import httpx

from meta_harness import spend
from meta_harness import charter, db, issue_text, outbound, retrying
from meta_harness.events.client import Events, stable_event_id
from meta_harness.outbound import rules as writing_rules
from meta_harness.planner import copies, split_rule, store
from meta_harness.planner.tracker import Issue
from meta_harness.run_service.paths import REPO_ROOT
from meta_harness import errors
from meta_harness import ai, prompts, work

PLANNER_CONFIG_PATH = REPO_ROOT / "config" / "planner.json"
log = logging.getLogger("meta_harness.planner")
SIZES = ("small", "medium", "large")
# The size stored on the task, as the Task API's complexity, which also sets the router's floor for it.
COMPLEXITY_FOR_SIZE = {"small": "low", "medium": "medium", "large": "high"}
# What an issue may lack, as the model and the planner name it.
MISSING = ("acceptance_checks", "paths", "testable_outcome")
MISSING_WORDS = {
    "acceptance_checks": "acceptance checks",
    "paths": "a Paths: line",
    "testable_outcome": "a testable outcome",
}
# What the planner itself reads in an issue: the model's word on these is a doubt, never a gap.
READ_BY_PLANNER = ("acceptance_checks", "paths")
# The longest doubt reason kept.
REASON_CHARS = 300
# The most split titles kept, and the longest of each.
MAX_SPLIT = 8
SPLIT_TITLE_CHARS = 200
# "Spend limit: $5" or "Spend limit: 5.00" in an issue body: the task's own spend limit.
SPEND_LINE = re.compile(r"^\s*spend limit:\s*\$?\s*(\d+(?:\.\d+)?)\s*$", re.IGNORECASE | re.MULTILINE)

# How much more room a sizing answer cut short by its token limit gets, once.
LENGTH_RETRY_FACTOR = 4
# The most sizing calls started in a minute, unless issue_sizing.max_per_minute says. The HTTP Gateway allows a
# key 60 requests a minute, and the planner's other calls (updates, the writing pass, naming) share that key.
DEFAULT_PER_MINUTE = 30
SIZE_SCHEMA = {
    "type": "object",
    "properties": {
        "size": {
            "type": "string",
            "enum": list(SIZES),
            "description": (
                "small: one focused change in a few files. medium: one feature or fix, or one edit repeated "
                "across many files. large: more than one coding run can finish, or more than one review can check."
            ),
        },
        "reasons": {
            "type": "array",
            "items": {"type": "string"},
            "description": "One to three short reasons for the size.",
        },
        "missing": {
            "type": "array",
            "items": {"type": "string", "enum": list(MISSING)},
            "description": (
                "What the issue lacks: acceptance_checks (commands that prove it done), paths (the areas it "
                "changes), testable_outcome (a result a reviewer can check)."
            ),
        },
        "missing_reason": {
            "type": "string",
            "description": (
                "One sentence on what missing names: for checks or paths the issue has, why they do not prove "
                "or cover the change. Empty when missing is empty."
            ),
        },
        "split": {
            "type": "array",
            "items": {"type": "string"},
            "description": "For a large issue, the titles of the smaller issues it splits into; empty otherwise.",
        },
    },
    # missing_reason is listed because the gateway's structured output asks for every property; it may be
    # empty, and parse reads an answer without it.
    "required": ["size", "reasons", "missing", "missing_reason", "split"],
    "additionalProperties": False,
}


def system_prompt() -> prompts.Prompt:
    """What the sizing model is told (config/prompts/size-issue.txt): the task, and the planner's rule for when
    work is too large to be one (split_rule.py), so the sizer and the planner divide work the same way."""
    return prompts.render("size-issue", split_rule=prompts.joined(" ", split_rule.prompt_lines(split_rule.max_parts())))


class SizingError(errors.OutsideError, RuntimeError):
    pass


@dataclass
class Sized:
    size: str
    reasons: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    split: list[str] = field(default_factory=list)
    # The model's doubts about checks or paths the issue has: {"part": "acceptance_checks", "reason": "..."}.
    doubts: list[dict[str, str]] = field(default_factory=list)
    model: str = ""
    usd_cost: str = "0"

    def record(self, issue: Issue) -> dict[str, Any]:
        """What the issue link keeps: the sizing, and the issue's paths and checks, for the split drafts."""
        return {**asdict(self), "paths": list(issue.paths), "checks": list(issue.checks)}


Sizer = Callable[[Issue], Awaitable[Sized | None]]


def emit_sized(events: Events, ref: str, goal_id: str, sized: Sized, task_id: str | None = None) -> None:
    """Records a sizing the model answered as `issue_sized`, the event the cost harvest counts its cost from
    (costs/model_source.py). The sweep, a plan's drafts and Fix with AI each call it once the sizer answers,
    whether or not the issue is still the goal's: the call was paid for either way.

    Each paid sizing is an event of its own. Its id holds when it was recorded (stable_event_id's since), so a
    sizing done again, after a planner restart or once the issue was taken in again, is not dropped as a copy
    of the first. A retry of the same send keeps the id, so it stays one event. task_id: the planning task whose
    drafts were sized, so its page shows the sizing."""
    events.emit(
        "issue_sized",
        {
            "ref": ref,
            "goal_id": goal_id,
            "size": sized.size,
            "reasons": sized.reasons,
            "missing": sized.missing,
            "split": sized.split,
            "model": sized.model,
            "usd_cost": sized.usd_cost,
        },
        actor="planner",
        task_id=task_id,
        tags={"goal_id": goal_id},
        event_id=stable_event_id("issue_sized", ref, goal_id, since=datetime.now(UTC).isoformat()),
    )


async def save(events: Events, goal_id: str, ref: str, repo: str, issue: Issue, sized: Sized) -> dict[str, Any] | None:
    """Saves a sizing the model answered on the goal's link to the issue (REF, in REPO), with the issue's title and
    labels and the hash of the text it read, and records it as `issue_sized`. Returns the record saved; None when
    nothing was saved: another goal holds the issue, or an operator removed it or its repo. The sweep and Fix with
    AI both size an issue and keep the answer this way.

    The event is recorded whether or not the save happened or failed, since the goal paid for the sizing, and after
    the save, so a page the event sends to read again finds the new size."""
    try:
        return await saved(goal_id, ref, repo, issue, sized.record(issue))
    finally:
        emit_sized(events, ref, goal_id, sized)


async def saved(goal_id: str, ref: str, repo: str, issue: Issue, record: dict[str, Any]) -> dict[str, Any] | None:
    """Saves a sizing RECORD (Sized.record) on the goal's link to the issue, as `save` does, and records no
    `issue_sized`: for a sizing recorded when it was paid for, such as the one the issue builder kept as it filed
    the issue (filings.sizing_of). Returns the record saved; None when nothing was saved."""
    record = {**record, "updated_at": issue.updated_at, "text_hash": copies.text_hash(issue.title, issue.body)}
    title, labels = issue.title[:300], list(dict.fromkeys(issue.labels))
    done = await asyncio.to_thread(
        _save_sizing, ref, goal_id, repo, issue.depends_on, str(record["size"]), record, title, labels
    )
    return record if done else None


def _save_sizing(
    ref: str,
    goal_id: str,
    repo: str,
    depends_on: list[str],
    size: str,
    record: dict[str, Any],
    title: str | None,
    labels: list[str] | None,
) -> bool:
    """Saves the issue's sizing on the goal's link. False when nothing was saved: another goal holds the issue,
    or an operator removed it."""
    with db.session(autocommit=True) as conn:
        return store.save_sizing(conn, ref, goal_id, repo, depends_on, size, record, title, labels)


@cache
def _filed() -> dict[str, Any]:
    return json.loads(PLANNER_CONFIG_PATH.read_text(encoding="utf-8"))["issue_sizing"]


def settings() -> dict[str, Any]:
    """config/planner.json's issue_sizing, with the model the AI models configuration names for this job
    where services read configuration from the database (config/ai_models.py)."""
    from meta_harness.config import ai_models

    return ai_models.with_model("size", _filed())


def enabled() -> bool:
    return settings().get("engine") != "none"


def check_settings() -> None:
    """Raises RuntimeError naming what is wrong with config/planner.json's issue_sizing."""
    try:
        config = settings()
    except (OSError, ValueError, KeyError) as err:
        raise RuntimeError(f"{PLANNER_CONFIG_PATH.name}: no issue_sizing settings ({err})") from err
    if not isinstance(config.get("engine"), str) or not config["engine"]:
        raise RuntimeError(f"{PLANNER_CONFIG_PATH.name}: issue_sizing.engine must name one, or none")
    if config["engine"] == "none":
        return
    if not isinstance(config.get("model"), str) or not config["model"]:
        raise RuntimeError(f"{PLANNER_CONFIG_PATH.name}: issue_sizing.model must name one")
    for key in ("max_response_tokens", "body_chars", "max_per_minute"):
        value = config.get(key, DEFAULT_PER_MINUTE if key == "max_per_minute" else None)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise RuntimeError(f"{PLANNER_CONFIG_PATH.name}: issue_sizing.{key} must be a positive whole number")


class _Pace:
    """Starts sizing calls no closer together than the pace allows, across every goal: a plan's tasks, sized a
    few at once, and each sweep's issues stay under the gateway's request limit."""

    def __init__(self) -> None:
        self.next_at = 0.0

    async def turn(self, per_minute: int) -> None:
        """Returns when the caller may start its call."""
        now = time.monotonic()
        start = max(now, self.next_at)
        self.next_at = start + 60.0 / per_minute
        if start > now:
            await _sleep(start - now)


# Named so tests can take the waiting out.
_sleep = asyncio.sleep
_pace = _Pace()


def size_prompt(issue: Issue, body_chars: int) -> prompts.Prompt:
    """The issue the sizing model sizes, between markers (config/prompts/size-issue-input.txt)."""
    body = (issue.body or "").strip()
    if len(body) > body_chars:
        body = body[:body_chars] + " [cut]"
    return prompts.render("size-issue-input", title=issue.title, body=body or prompts.render("no-description"))


def parse(data: dict[str, Any], issue: Issue, model: str, usd_cost: str) -> Sized:
    """The model's answer as a Sized. SizingError for a bad size.

    Whether checks or paths are missing is what `issue_text.lacking` reads; the model decides only a testable
    outcome. Checks or paths the model calls missing that the issue has become doubts, with its reason.
    """
    size = data.get("size")
    if size not in SIZES:
        raise SizingError(f"the model named size {size!r}")
    said = [str(m) for m in data.get("missing") or [] if str(m) in MISSING]
    known = issue_text.lacking(issue.checks, issue.paths)
    missing = [m for m in MISSING if m in known or (m in said and m not in READ_BY_PLANNER)]
    reason = " ".join(str(data.get("missing_reason") or "").split())[:REASON_CHARS]
    doubts = [{"part": m, "reason": reason} for m in READ_BY_PLANNER if m in said and m not in known]
    split = [" ".join(str(t).split())[:SPLIT_TITLE_CHARS] for t in data.get("split") or []]
    return Sized(
        size=size,
        reasons=[str(r).strip() for r in data.get("reasons") or [] if str(r).strip()][:5],
        missing=missing,
        split=[t for t in split if t][:MAX_SPLIT],
        doubts=doubts,
        model=model,
        usd_cost=usd_cost,
    )


@spend.records("issue_sized")
async def size_issue(
    issue: Issue, transport: httpx.AsyncBaseTransport | None = None, policy: retrying.Policy = retrying.PATIENT
) -> Sized | None:
    """One model call that sizes an issue. None when sizing is off.

    Calls are paced (issue_sizing.max_per_minute). A call the gateway turns away for its rate limit waits as
    the gateway asks and is sent again. policy: how long to keep trying. A sweep's or a plan's sizing waits
    on no person, so it outlasts the limit's window; a caller with an operator waiting passes the default.

    Raises:
        SizingError: The gateway is not set, cannot be reached, refused, or the model gave no usable answer.
    """
    if not enabled():
        return None
    config = settings()
    per_minute = int(config.get("max_per_minute", DEFAULT_PER_MINUTE))
    limit = int(config["max_response_tokens"])
    # An answer cut short by its token limit is asked for once more with room to finish: asked the same way at
    # the next sweep it would be cut short again, and the issue would wait forever.
    answer: ai.Answer | None = None
    for most in (limit, limit * LENGTH_RETRY_FACTOR):
        await _pace.turn(per_minute)
        try:
            answer = await ai.ask(
                work.current(),
                "size",
                f"{config['engine']}:{config['model']}",
                writing_rules.after(charter.after(system_prompt())),
                size_prompt(issue, int(config["body_chars"])),
                SIZE_SCHEMA,
                max_tokens=most,
                transport=transport,
                policy=policy,
            )
        except ai.AiError as err:
            if err.finish == "length" and most == limit:
                # The sizing's max_response_tokens is too low for this answer; the sysadmin raises it.
                log.warning(
                    "sizing %s: the answer was cut short at %s tokens",
                    issue.ref,
                    most,
                    extra={"problem": "setup", "fix_at": "config:planning"},
                )
                continue
            raise SizingError(str(err)) from err
        except errors.MuxxyError as err:
            raise SizingError(str(err)) from err
        break
    if answer is None:
        raise SizingError("the model did not finish (length)")
    data, result = answer.data, answer.raw
    sized = parse(data, issue, f"{config['engine']}:{config['model']}", str(result.get("usd_cost") or "0"))
    return await _written(sized)


async def _written(sized: Sized) -> Sized:
    """The sizing's reasons, through the writing pass, which ends with `said.checked`: a sentence with a commit
    hash or a prediction is left out, and a reason with nothing left is dropped. A reason the outbound pipeline
    stops is dropped too. Doubts' reasons are model-written and go through it as well."""
    where = outbound.for_console()

    async def one(text: str) -> str:
        try:
            return str(await outbound.prepare(text, where)).strip()
        except outbound.Blocked:
            return ""

    sized.reasons = [r for r in await asyncio.gather(*(one(t) for t in sized.reasons)) if r]
    for doubt in sized.doubts:
        doubt["reason"] = await one(doubt["reason"])
    return sized


def hold_reason(size: str | None, sizing: dict[str, Any] | None, strict: bool) -> str | None:
    """Why an issue of this size and sizing waits for an operator instead of becoming a task; None when it runs."""
    sizing = sizing or {}
    if size == "large":
        # Each as the model wrote it, less its own full stop: they are joined into one sentence here.
        reasons = "; ".join(str(r).strip().rstrip(".") for r in sizing.get("reasons") or [])
        split = "; ".join(str(s).strip().rstrip(".") for s in sizing.get("split") or [])
        why = "sized large" + (f": {reasons}" if reasons else "")
        return why + (f". Suggested split: {split}" if split else "") + ". Split it, or run it anyway"
    missing = sizing.get("missing") or []
    if strict and missing:
        words = ", ".join(MISSING_WORDS.get(m, m) for m in missing)
        return f"the goal is strict and the issue is missing {words}. Add them, or run it anyway"
    return None


def issue_limit(body: str) -> str | None:
    """The spend limit an issue names on a `Spend limit:` line, as a dollar string; None when it names none."""
    for amount in SPEND_LINE.findall(body or ""):
        try:
            if Decimal(amount) > 0:
                return amount
        except InvalidOperation:
            continue
    return None
