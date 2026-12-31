"""Goals from labels: which labels a repo's open issues carry, and a goal drafted from one label's issues.

count_labels tallies the labels on open issues, from one read of each repo's
open issues: GitHub's search API would count them too, but it allows 30 calls
a minute. draft_goal asks one model, through the HTTP Gateway's /v1/structured,
for a goal that fits the issues: a title, a statement, the theme they share,
and a modality. The model and its limits are config/planner.json's
goal_drafting, never code. A draft is a suggestion the operator edits; the
planner saves nothing from it.

Environment: GATEWAY_URL and GATEWAY_API_KEY, the HTTP Gateway the meta-harness calls.
"""

import asyncio
import json
from collections import Counter
from dataclasses import dataclass
from functools import cache
from typing import Any

import httpx

from meta_harness import charter, outbound
from meta_harness.outbound import rules as writing_rules
from meta_harness.planner.tracker import Issue
from meta_harness.run_service.paths import REPO_ROOT
from meta_harness import errors
from meta_harness import ai, prompts, work

PLANNER_CONFIG_PATH = REPO_ROOT / "config" / "planner.json"
MODALITIES = ("fix", "feature")
DRAFT_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "The goal's name, under 80 characters."},
        "statement": {
            "type": "string",
            "description": "What the goal achieves, in two to four sentences an engineer can act on.",
        },
        "theme": {"type": "string", "description": "One sentence on what the issues have in common."},
        "modality": {
            "type": "string",
            "enum": list(MODALITIES),
            "description": "fix: the issues are defects in code that exists. feature: they add capability.",
        },
    },
    "required": ["title", "statement", "theme", "modality"],
    "additionalProperties": False,
}


TITLE_WORDS = 8
TITLE_CHARS = 80
TITLE_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {
            "type": "string",
            "description": f"The goal's name: at most {TITLE_WORDS} words and {TITLE_CHARS} characters, no full stop.",
        },
    },
    "required": ["title"],
    "additionalProperties": False,
}


class DraftError(errors.OutsideError, RuntimeError):
    """A goal's title or its draft could not be written. `what` says why, for a caller that says its own next step."""


@dataclass
class Title:
    title: str
    model: str
    usd_cost: str
    # The model call that wrote it (ai.Answer.call), for the event that holds its cost.
    request_id: str = ""


@dataclass
class Draft:
    title: str
    statement: str
    theme: str
    modality: str
    model: str
    usd_cost: str
    request_id: str = ""


@cache
def _filed() -> dict[str, Any]:
    return json.loads(PLANNER_CONFIG_PATH.read_text(encoding="utf-8"))["goal_drafting"]


def settings() -> dict[str, Any]:
    """config/planner.json's goal_drafting, with the model the AI models configuration names for this job
    where services read configuration from the database (config/ai_models.py)."""
    from meta_harness.config import ai_models

    return ai_models.with_model("write", _filed())


def check_settings() -> None:
    """Raises RuntimeError naming what is wrong with config/planner.json's goal_drafting."""
    try:
        config = settings()
    except (OSError, ValueError, KeyError) as err:
        raise RuntimeError(f"{PLANNER_CONFIG_PATH.name}: no goal_drafting settings ({err})") from err
    for key in ("engine", "model"):
        if not isinstance(config.get(key), str) or not config[key]:
            raise RuntimeError(f"{PLANNER_CONFIG_PATH.name}: goal_drafting.{key} must name one")
    for key in ("max_response_tokens", "body_chars", "max_issues"):
        value = config.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise RuntimeError(f"{PLANNER_CONFIG_PATH.name}: goal_drafting.{key} must be a positive whole number")


def count_project_labels(
    found: list[tuple[str, list[str]]], held: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    """count_labels for a tracker whose labels belong to a project, not to a repo: each of its open issues by
    ref with its labels. A row is `everywhere`, with no repos: it is suggested whichever repos are picked."""
    issues = [
        Issue(ref=ref, repo="", number=0, title="", body="", labels=labels, state="open") for ref, labels in found
    ]
    return [{**row, "repos": {}, "everywhere": True} for row in count_labels({"": issues}, held)]


def count_labels(issues_by_repo: dict[str, list[Issue]], held: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Each label on the open issues, with its count in total and per repo, most issues first.

    held maps an issue ref to the open goal holding it. Each row counts its held issues and names
    their goals, so the console can tell when a new goal on the label would find nothing.
    """
    held = held or {}
    per_repo: dict[str, Counter] = {
        repo: Counter(name for issue in issues for name in set(issue.labels)) for repo, issues in issues_by_repo.items()
    }
    holders: dict[str, Counter] = {}
    for issues in issues_by_repo.values():
        for issue in issues:
            if issue.ref in held:
                for name in set(issue.labels):
                    holders.setdefault(name, Counter())[held[issue.ref]] += 1
    labels = {label for counts in per_repo.values() for label in counts}
    rows = [
        {
            "label": label,
            "total": sum(counts[label] for counts in per_repo.values()),
            "repos": {repo: counts[label] for repo, counts in per_repo.items() if counts[label]},
            "held": sum(holders.get(label, Counter()).values()),
            "held_by": sorted(holders.get(label, Counter())),
        }
        for label in labels
    ]
    return sorted(rows, key=lambda row: (-row["total"], row["label"]))


def draft_prompt(label: str, issues: list[Issue], body_chars: int) -> prompts.Prompt:
    """The issues a goal is drafted from, between markers (config/prompts/draft-goal-issues.txt)."""
    if "," in label:
        labeled = prompts.render("draft-goal-labels", labels=label)
    else:
        labeled = prompts.render("draft-goal-label", label=repr(label))
    entries = []
    for issue in issues:
        body = (issue.body or "").strip()
        if len(body) > body_chars:
            body = body[:body_chars] + " [cut]"
        shown = body or prompts.render("no-description")
        entries.append(prompts.render("draft-goal-issue", ref=issue.ref, title=issue.title, body=shown) + "\n\n")
    return prompts.render("draft-goal-issues", labeled=labeled, issues=prompts.joined("", entries))


async def _structured(
    system_prompt: prompts.Prompt,
    prompt: prompts.Prompt,
    schema: dict,
    transport: httpx.AsyncBaseTransport | None,
    check: ai.Check,
) -> ai.Answer:
    """One /v1/structured call on goal_drafting's model. check: what makes an answer one a goal can take (ai.ask)."""
    config = settings()
    try:
        answer = await ai.ask(
            work.current(),
            "write",
            f"{config['engine']}:{config['model']}",
            writing_rules.after(charter.after(system_prompt)),
            prompt,
            schema,
            max_tokens=int(config["max_response_tokens"]),
            transport=transport,
            check=check,
        )
    except errors.MuxxyError as err:
        raise DraftError(err.what, err.do) from err
    return answer


# Who the writing pass cleans a goal's description for, wherever a model writes or rewrites one (here, enrich.py,
# spec_draft.py). The form shows it, and then the planner and the coding agents work from it. So it is an engineer's
# text: clean text stays as it is, and a rewrite keeps every sentence, each name of code and the words it was given.
# As an operator's text it came back in the console's own voice, with other words for what the person had named, and
# without each sentence that named code.
STATEMENT_READER = outbound.ENGINEER


async def cleaned(title: str, *texts: str) -> list[str]:
    """A model's title and texts for a goal after the writing pass, in order: the console shows them, and a
    goal's title names its epic and its issues. The texts are a goal's description and its theme, an engineer's
    (STATEMENT_READER). A text the pass leaves nothing of stays as the model wrote it."""
    [made], bodies = await asyncio.gather(
        outbound.plain([title], outbound.TITLE), outbound.plain(list(texts), outbound.BODY, STATEMENT_READER)
    )
    return [str(new).strip() or old for new, old in zip([made, *bodies], [title, *texts], strict=True)]


def title_of(data: dict[str, Any]) -> str:
    """The title in a model's answer, on one line and with no full stop: "" for none."""
    return " ".join(str(data.get("title") or "").split()).rstrip(".")


def _untitled(data: dict[str, Any]) -> str | None:
    """What is wrong with a goal's title (ai.Check)."""
    return ai.empty({"title": title_of(data)}, "title")


def _undrafted(data: dict[str, Any]) -> str | None:
    """What is wrong with a goal's draft (ai.Check): a modality no goal has, or a text left empty."""
    if (modality := data.get("modality")) not in MODALITIES:
        return f"Its modality is {str(modality)[:40]!r}, which is not one of {', '.join(MODALITIES)}."
    return ai.empty(data, "title", "statement", "theme")


async def title_goal(statement: str, transport: httpx.AsyncBaseTransport | None = None) -> Title:
    """One model call that names a goal from its statement, for the lists that show it."""
    config = settings()
    text = statement.strip()[: int(config["body_chars"])]
    answer = await _structured(
        prompts.render("name-goal"),
        prompts.render("name-goal-description", description=text),
        TITLE_SCHEMA,
        transport,
        _untitled,
    )
    [title] = await cleaned(title_of(answer.data))
    return Title(
        title=title[:TITLE_CHARS],
        model=f"{config['engine']}:{config['model']}",
        usd_cost=answer.usd,
        request_id=answer.call.request_id,
    )


async def draft_goal(label: str, issues: list[Issue], transport: httpx.AsyncBaseTransport | None = None) -> Draft:
    """One model call that drafts the goal these issues add up to."""
    if not issues:
        raise DraftError(f"no open issues carry the label {label!r}")
    config = settings()
    chosen = issues[: int(config["max_issues"])]
    answer = await _structured(
        prompts.render("draft-goal"),
        draft_prompt(label, chosen, int(config["body_chars"])),
        DRAFT_SCHEMA,
        transport,
        _undrafted,
    )
    data = answer.data
    title, statement, theme = await cleaned(str(data["title"]), str(data["statement"]), str(data["theme"]))
    return Draft(
        title=title[:TITLE_CHARS],
        statement=statement,
        theme=theme,
        modality=str(data["modality"]),
        model=f"{config['engine']}:{config['model']}",
        usd_cost=answer.usd,
        request_id=answer.call.request_id,
    )
