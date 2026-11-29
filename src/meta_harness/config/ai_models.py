"""Every model Muxxy uses, by job: what the AI models page shows (docs/specs/ai-models.md).

Each job is something a person recognizes: planning a goal, sizing an issue, cleaning up text before Muxxy
posts it. A job's models are a list tried in order. Today each job's models are read from where the service
that does it keeps them: the tiers, the planning configuration, the task policy and config/planner.json. This
module reads all of them into one document, so a person sees every model in one place.

A model is `<engine>:<model>`. A job whose model runs in a sandbox also names its harness profile.
"""

import json
from dataclasses import dataclass
from typing import Any

from meta_harness.run_service.paths import REPO_ROOT

PLANNER_PATH = REPO_ROOT / "config" / "planner.json"


@dataclass(frozen=True)
class Job:
    key: str
    name: str
    # What the model does, in the words the page shows.
    does: str
    # Where the job's models are set today, for the page's "Edit" link: a configuration tab, or "file".
    edited_in: str
    # False when a second model cannot follow the first: an embedding model's numbers cannot be compared with
    # another model's.
    fallback: bool = True


# The jobs, in the order the page lists them. The coding tiers and the classifier are the router's, and the
# page draws them from the router section.
JOBS: tuple[Job, ...] = (
    Job("plan", "Plan a goal", "Reads the goal and the code, and writes the plan's tasks", "planning"),
    Job("plan_review", "Review a plan", "Looks for what is wrong with a plan before anyone approves it", "task_policy"),
    Job("pr_review", "Review a pull request", "Reads the change and gives a verdict", "task_policy"),
    Job("size", "Size an issue", "Says whether an issue is small, medium or large", "file"),
    Job(
        "write",
        "Write goals and issues",
        "Drafts and titles a goal, improves its text, fills an issue's missing sections, splits an issue, and "
        "suggests fixes for a plan's gaps",
        "file",
    ),
    Job(
        "report",
        "Report on work",
        "Status updates, the Overview report, narratives, next steps, task names and a failure's cause",
        "planning",
    ),
    Job("clean_up", "Clean up text", "Rewrites model-written text before Muxxy posts it", "file"),
    Job("similar_goals", "Find similar goals", "Turns a goal's text into numbers to compare", "planning", False),
)
JOB_KEYS = tuple(job.key for job in JOBS)


def _model(engine: Any, model: Any) -> str:
    engine, model = str(engine or "").strip(), str(model or "").strip()
    return f"{engine}:{model}" if model else engine


def _pair(candidate: Any) -> tuple[str, str]:
    """A harness pair's profile and model: harness:<profile>/<engine>:<model> as (profile, <engine>:<model>)."""
    text = str(candidate or "")
    head, _, model = text.partition("/")
    return head.removeprefix("harness:"), model


def _pairs(candidates: list[Any]) -> dict[str, Any]:
    """A job run in a sandbox: the first pair's profile, and every pair's model in order."""
    split = [_pair(c) for c in candidates if c]
    return {"profile": split[0][0] if split else "", "models": [model for _, model in split]}


def _single(*settings: tuple[str, Any]) -> dict[str, Any]:
    """A job of single calls, from the settings that set its model today, the first one deciding: the job's
    models, and every setting with the model it names, so the page can show where they disagree."""
    named = [(where, str(model or "").strip()) for where, model in settings]
    first = next((model for _, model in named if model), "")
    return {
        "models": [first] if first else [],
        "set_by": [{"setting": where, "model": model} for where, model in named],
    }


def derive(
    tiers: dict[str, Any], planning: dict[str, Any], task_policy: dict[str, Any], planner: dict[str, Any]
) -> dict[str, Any]:
    """The models document, from the documents each service reads its models from today.

    `planner` is config/planner.json. A job whose model several settings name takes the first one's; the
    others are listed under `set_by`."""
    reviewers = list((task_policy.get("review") or {}).get("reviewers") or [])
    plan_reviewers = list((planning.get("adversarial_review") or {}).get("reviewers") or []) or reviewers

    def section(name: str) -> dict[str, Any]:
        return planner.get(name) or {}

    def planned(name: str) -> str:
        return str((planning.get(name) or {}).get("model") or "")

    updates = planned("updates") or _model(
        section("goal_drafting").get("engine"), section("goal_drafting").get("model")
    )
    jobs: dict[str, Any] = {
        "plan": _pairs([planning.get("candidate")]),
        "plan_review": _pairs(plan_reviewers),
        "pr_review": _pairs(reviewers),
        "size": _single(
            (
                "config/planner.json issue_sizing",
                _model(section("issue_sizing").get("engine"), section("issue_sizing").get("model")),
            )
        ),
        "write": _single(
            (
                "config/planner.json goal_drafting",
                _model(section("goal_drafting").get("engine"), section("goal_drafting").get("model")),
            ),
            (
                "config/planner.json goal_enrich",
                _model(section("goal_enrich").get("engine"), section("goal_enrich").get("model")),
            ),
            (
                "config/planner.json issue_fixing",
                _model(section("issue_fixing").get("engine"), section("issue_fixing").get("model")),
            ),
            ("Planning, status updates (splits and plan gaps)", updates),
        ),
        "report": _single(
            ("Planning, status updates", updates),
            ("Planning, Overview report", planned("overview") or updates),
            ("Planning, narratives", planned("narratives") or updates),
        ),
        "clean_up": _single(
            (
                "config/planner.json writing_pass",
                _model(section("writing_pass").get("engine"), section("writing_pass").get("model")),
            )
        ),
        "similar_goals": _single(("Planning, similar goals", planned("similar_goals"))),
    }
    return {"router": tiers, "jobs": jobs}


def planner_file() -> dict[str, Any]:
    return json.loads(PLANNER_PATH.read_text(encoding="utf-8"))


def store_seed(kind: str) -> dict[str, Any]:
    """A kind's document as the deployment's file has it."""
    from meta_harness.config.kinds import KINDS

    return KINDS[kind].seed()


def live() -> dict[str, Any]:
    """The models document as the services use it now: each kind's document as they read it, and the
    planner file."""
    from meta_harness.config import store

    return derive(
        store.current_document("tiers"),
        store.current_document("planning"),
        store.current_document("task_policy"),
        planner_file(),
    )


def page() -> dict[str, Any]:
    """What the AI models page draws: the document, and each job's name, what it does, where it is edited and
    whether it may have a fallback."""
    return {
        "document": live(),
        "jobs": [
            {"key": j.key, "name": j.name, "does": j.does, "edited_in": j.edited_in, "fallback": j.fallback}
            for j in JOBS
        ],
    }
