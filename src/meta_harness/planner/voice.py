"""How the planner talks to the operator: its tone of voice, and how much technical detail it shares.

The planner exists to take friction out of the operator's decisions and to earn their trust. Words the
operator does not read do neither, so what the planner writes for the operator (its updates on a goal, and
its summary of a plan) follows two settings of the planning configuration's `voice`:

- `tone`: casual (as shipped), balanced or formal.
- `detail`: low (as shipped), medium or high. Low names no file, route, function or command, and keeps to what
  the operator needs to know and decide.

`instructions` turns the two into what a model is told. They shape only what is written for the operator: a
task's own description, which an agent works from, stays as exact as the work needs.
"""

from typing import Any

from meta_harness import prompts

TONES = ("casual", "balanced", "formal")
DETAILS = ("low", "medium", "high")
DEFAULT = {"tone": "casual", "detail": "low"}

# The kinds of writing whose length the voice sets: an update on a goal's page, and a plan's summary and gaps.
WRITINGS = ("update", "plan")
# Its text, in config/prompts: a file for each tone, each detail, and each length of each kind of writing.
PROMPTS = (
    *(f"voice-tone-{tone}" for tone in TONES),
    *(f"voice-detail-{detail}" for detail in DETAILS),
    *(f"voice-length-{writing}-{detail}" for writing in WRITINGS for detail in DETAILS),
)


def of(planning: dict[str, Any]) -> dict[str, str]:
    """The planner's voice from the planning configuration, with what it leaves out."""
    voice = {**DEFAULT, **(planning.get("voice") or {})}
    return {
        "tone": voice["tone"] if voice["tone"] in TONES else DEFAULT["tone"],
        "detail": voice["detail"] if voice["detail"] in DETAILS else DEFAULT["detail"],
    }


def check(document: dict[str, Any]) -> list[str]:
    """Problems with a planning configuration's `voice`."""
    voice = document.get("voice", {})
    if not isinstance(voice, dict):
        return ["voice must be an object: the planner's tone and how much technical detail it shares"]
    reasons = []
    if voice.get("tone", DEFAULT["tone"]) not in TONES:
        reasons.append(f"voice.tone must be one of {', '.join(TONES)}: how the planner sounds to the operator")
    if voice.get("detail", DEFAULT["detail"]) not in DETAILS:
        reasons.append(
            f"voice.detail must be one of {', '.join(DETAILS)}: how much technical detail the planner shares"
        )
    return reasons


def tone_and_detail(planning: dict[str, Any]) -> prompts.Prompt:
    """What a model is told about the planner's tone and how much technical detail it shares, with no length."""
    voice = of(planning)
    return prompts.joined(
        " ", [prompts.render(f"voice-tone-{voice['tone']}"), prompts.render(f"voice-detail-{voice['detail']}")]
    )


def instructions(planning: dict[str, Any], writing: str) -> prompts.Prompt:
    """What a model is told about how to write for the operator. writing: `update`, for an update on a goal's
    page, or `plan`, for a plan's summary and gaps."""
    length = prompts.render(f"voice-length-{writing}-{of(planning)['detail']}")
    return prompts.joined(" ", [tone_and_detail(planning), length])
