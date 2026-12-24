"""Reading a failure the rules cannot: one small model call that sorts it as the system's or the task's own.

failures.kind knows the failures it names. Any other reason used to read as the task's own, so it waited for
a person even when the system was to blame. For a reason that names neither kind, the supervisor asks a model
once which it is, with a one-line why, and records the answer in the ledger (remedy `diagnose`, its kind as
the row's `finding`), keyed by the reason, so the same failure is not read again. So it does for a record whose
cause alone cannot say whose failure it is (failures.UNSETTLED), such as a run the agent's blocked tool ended
before the tool said whether the sandbox refused the work or broke. The answer settles the record in
failures.read (failures.MODEL_READ), which every reader of the task reads: the model classifies, and never picks
an action. A call that fails leaves the failure unread, and it is read again next pass. Each call is a
`failure_diagnosed` event, whose cost counts as planning.
"""

import json
from collections.abc import Awaitable, Callable

import httpx

from meta_harness import said
from meta_harness import charter
from meta_harness import outbound
from meta_harness import prompts
from meta_harness.outbound import rules as writing_rules
from meta_harness.supervisor.failures import PERMANENT, TRANSIENT
from meta_harness import errors
from meta_harness import ai, user_keys, work

SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {
            "type": "string",
            "enum": [TRANSIENT, PERMANENT],
            "description": "transient: the system failed (an outage, a timeout, a service that did not answer, a "
            'sandbox whose commands returned nothing or only "..."), and the same task would likely pass if run '
            "again. permanent: the task itself could not be done as asked (it changed nothing, its checks fail, it "
            "ran out of turns or money, a setting is wrong, the sandbox refuses a host or a tool the work needs).",
        },
        "why": {"type": "string", "description": "Why, in one short plain sentence."},
    },
    "required": ["kind", "why"],
    "additionalProperties": False,
}


def system() -> prompts.Prompt:
    """What the model is told: whose failure it was, as one of the two kinds the code reads back."""
    kinds = (TRANSIENT, PERMANENT)
    return prompts.render(
        "diagnose-failure", transient=prompts.one_of(TRANSIENT, kinds), permanent=prompts.one_of(PERMANENT, kinds)
    )


def prompt(reason: str) -> prompts.Prompt:
    """The failure reason the model reads, quoted as JSON so nothing in it reads as the prompt's own text."""
    return prompts.render("diagnose-failure-input", reason=json.dumps(said.capped(reason)))


class DiagnoseError(errors.OutsideError, RuntimeError):
    """The failure could not be read. The message says why."""


# Reads a failure reason: returns its kind, why, the model that read it and what it cost. Raises DiagnoseError, or
# user_keys.NoKeys when whoever pays has set no key.
Diagnoser = Callable[[str], Awaitable[tuple[str, str, str, str]]]


async def diagnose(reason: str, transport: httpx.AsyncBaseTransport | None = None) -> tuple[str, str, str, str]:
    from meta_harness.planner import updates

    model = updates.settings()["model"]
    engine, _, name = model.partition(":")
    try:
        answer = await ai.ask(
            work.current(),
            "report",
            f"{engine}:{name}",
            writing_rules.after(charter.after(system())),
            prompt(reason),
            SCHEMA,
            max_tokens=200,
            transport=transport,
        )
    except user_keys.NoKeys:
        # No system failed. The one who pays adds a key, and that key's event brings the task back.
        raise
    except errors.MuxxyError as err:
        raise DiagnoseError(str(err)) from err
    result = answer.raw
    data = result.get("data")
    if (
        result.get("finish_reason") != "complete"
        or not isinstance(data, dict)
        or data.get("kind")
        not in (
            TRANSIENT,
            PERMANENT,
        )
    ):
        raise DiagnoseError(f"the model did not finish ({result.get('finish_reason')})")
    # The why is shown on the task's page, in what the supervisor did.
    why = str(data.get("why") or "").strip()
    [plain] = await outbound.plain([why]) if why else [why]
    return data["kind"], str(plain).strip() or why, model, str(result.get("usd_cost") or "0")
