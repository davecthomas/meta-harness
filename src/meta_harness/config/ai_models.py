"""Every model Muxxy uses, by job: the `ai_models` configuration kind (docs/specs/ai-models.md).

Each job is something a person recognizes: planning a goal, sizing an issue, cleaning up text before Muxxy
posts it. A job's models are a list tried in order. The document holds:

- `allowed`: every model this deployment may use. No job names a model outside it.
- `router`: the ai-api-unified router section, the classifiers and the coding tiers.
- `jobs`: every other job's models, and the harness profile of a job that runs in a sandbox.

A model is `<engine>:<model>`; a classifier may be an engine alone, which runs its own default model.

Where services read configuration from the database, they read every model from this document: `overlay`
puts its models into the tiers, planning and task policy documents as those are read (store.current_document),
and `call_model` answers the model of a job of single calls. The first version is made from what those
documents and config/planner.json named, so nothing changes when it appears. Their own model fields are
unread from then on. Where services read files, they read the files as before.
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
    # The tool a sandbox job's harness profile must have; "" for a job of single calls, which has no profile.
    tool: str = ""
    # False when a second model cannot follow the first: an embedding model's numbers cannot be compared with
    # another model's.
    fallback: bool = True
    # True when the job may have no model, which turns it off.
    optional: bool = False
    # True when the next model is tried after the first: by the run service for a review, and by the gateway
    # for a job of single calls, from the payer's profile for the job (planner/user_keys_api.job_profile). A
    # job with no second try takes one model, so the page never shows a model that would not be tried.
    many: bool = False


# The jobs, in the order the page lists them. The coding tiers and the classifiers are the router's.
JOBS: tuple[Job, ...] = (
    Job(
        "plan",
        "Plan a goal",
        "Reads the goal and the code, and writes the plan's tasks",
        tool="create_issue",
        many=True,
    ),
    Job(
        "plan_review",
        "Review a plan",
        "Looks for what is wrong with a plan before anyone approves it. Muxxy uses the first one that is not "
        "the planner's own model family",
        tool="submit_review",
        many=True,
    ),
    Job(
        "pr_review",
        "Review a pull request",
        "Reads the change and gives a verdict. Muxxy skips a reviewer that is the model that wrote the change",
        tool="submit_review",
        many=True,
    ),
    Job(
        "size",
        "Size an issue",
        "Says whether an issue is small, medium or large. With none, issues are not sized",
        optional=True,
        many=True,
    ),
    Job(
        "write",
        "Write goals and issues",
        "Drafts and titles a goal, improves its text, fills an issue's missing sections, splits an issue, and "
        "suggests fixes for a plan's gaps",
        many=True,
    ),
    Job(
        "report",
        "Report on work",
        "Status updates, the Overview report, narratives, next steps, task names and a failure's cause",
        many=True,
    ),
    Job("clean_up", "Clean up text", "Rewrites model-written text before Muxxy posts it", many=True),
    # optional: a document made before the file's model was read has none, and the service uses the file's.
    Job(
        "similar_goals",
        "Find similar goals",
        "Turns a goal's text into numbers to compare",
        fallback=False,
        optional=True,
    ),
)
BY_KEY = {job.key: job for job in JOBS}
JOB_KEYS = tuple(BY_KEY)


def _model(engine: Any, model: Any) -> str:
    engine, model = str(engine or "").strip(), str(model or "").strip()
    return f"{engine}:{model}" if model else engine


def split(candidate: Any) -> tuple[str, str]:
    """A harness pair's profile and model: harness:<profile>/<engine>:<model> as (profile, <engine>:<model>)."""
    head, _, model = str(candidate or "").partition("/")
    return head.removeprefix("harness:"), model


def pairs(job: dict[str, Any]) -> list[str]:
    """A sandbox job's models as harness pairs, in order."""
    return [f"harness:{job.get('profile') or ''}/{model}" for model in job.get("models") or []]


def _sandbox(candidates: list[Any]) -> dict[str, Any]:
    """A job run in a sandbox: the first pair's profile, and every pair's model in order."""
    found = [split(c) for c in candidates if c]
    return {"profile": found[0][0] if found else "", "models": [model for _, model in found]}


def _calls(*models: Any) -> dict[str, Any]:
    """A job of single calls: the first model its settings name."""
    first = next((str(m).strip() for m in models if str(m or "").strip() not in ("", "none")), "")
    return {"models": [first] if first else []}


def classifiers(router: dict[str, Any]) -> list[str]:
    """The router's classifiers in the order tried, each as <engine>:<model> or an engine alone."""
    classifier = router.get("classifier") or {}
    named = [classifier, *(classifier.get("fallbacks") or [])]
    return [
        m for m in (_model(c.get("engine"), c.get("model")) for c in named if isinstance(c, dict)) if m and m != "none"
    ]


def named(document: dict[str, Any]) -> list[str]:
    """Every model the document's router and jobs name, each once, in the order met."""
    router = document.get("router") or {}
    found = classifiers(router)
    for tier in router.get("tiers") or []:
        found += [split(c)[1] for c in (tier.get("models") or [])]
    for job in (document.get("jobs") or {}).values():
        found += [str(m) for m in (job.get("models") or [])]
    return list(dict.fromkeys(m for m in found if m))


def derive(
    tiers: dict[str, Any], planning: dict[str, Any], task_policy: dict[str, Any], planner: dict[str, Any]
) -> dict[str, Any]:
    """The models document, from the documents each service read its models from before this kind.

    `planner` is config/planner.json. A job whose model several settings named takes the first one's. Every
    model named is allowed."""
    reviewers = list((task_policy.get("review") or {}).get("reviewers") or [])
    plan_reviewers = list((planning.get("adversarial_review") or {}).get("reviewers") or []) or reviewers

    def filed(name: str) -> str:
        section = planner.get(name) or {}
        return _model(section.get("engine"), section.get("model"))

    def planned(name: str) -> str:
        return str((planning.get(name) or {}).get("model") or "")

    updates = planned("updates") or filed("goal_drafting")
    document = {
        "router": tiers,
        "jobs": {
            "plan": _sandbox([planning.get("candidate")]),
            "plan_review": _sandbox(plan_reviewers),
            "pr_review": _sandbox(reviewers),
            "size": _calls(filed("issue_sizing")),
            "write": _calls(filed("goal_drafting"), filed("goal_enrich"), filed("issue_fixing"), updates),
            "report": _calls(updates, planned("overview"), planned("narratives")),
            "clean_up": _calls(filed("writing_pass")),
            # A planning configuration saved before this setting names none, and uses the deployment's file's.
            "similar_goals": _calls(
                planned("similar_goals"), ((planner.get("planning") or {}).get("similar_goals") or {}).get("model")
            ),
        },
    }
    # The file's second models for the jobs of single calls (`job_fallbacks`), after each job's first.
    for key, more in (planner.get("job_fallbacks") or {}).items():
        job = document["jobs"].get(key)
        if job and job["models"] and BY_KEY[key].many:
            job["models"] += [str(m) for m in more if str(m) not in job["models"]]
    return {"allowed": named(document), **document}


def planner_file() -> dict[str, Any]:
    return json.loads(PLANNER_PATH.read_text(encoding="utf-8"))


def seed() -> dict[str, Any]:
    """The kind's first version: what the services read now. Where they read the database, that is the active
    tiers, planning and task policy versions as saved; otherwise the deployment's files."""
    from meta_harness.config import store
    from meta_harness.config.kinds import KINDS

    def read(kind: str) -> dict[str, Any]:
        return store.active_document(kind)[1] if store.from_database() else KINDS[kind].seed()

    return derive(read("tiers"), read("planning"), read("task_policy"), planner_file())


def known() -> set[str]:
    """Every model the library can run, price or classify with: what the allowed list is picked from."""
    from meta_harness.config.classifiers import classifier_engines
    from meta_harness.config.models import catalog, embedding_catalog

    found = {m["name"] for m in catalog()} | {m["name"] for m in embedding_catalog()}
    for engine in classifier_engines():
        if engine["engine"] == "none":
            continue
        found.add(engine["engine"])
        found |= {f"{engine['engine']}:{model}" for model in engine["models"]}
    return found


def check(document: dict[str, Any], others: dict[str, dict[str, Any]]) -> list[str]:
    """Problems with a models document, each with what to do."""
    from meta_harness.config.kinds import check_tiers

    allowed, router, jobs = document.get("allowed"), document.get("router"), document.get("jobs")
    if not isinstance(allowed, list) or not all(isinstance(m, str) and m for m in allowed):
        return ["allowed must be a list of models, each <engine>:<model>. Add the models this deployment may use"]
    if not isinstance(router, dict) or not isinstance(jobs, dict):
        return ["the document needs a router section and a jobs section. Start again from the active version"]
    reasons = check_tiers(router, others)
    profiles = (others.get("profiles") or {}).get("profiles", {})
    for key in jobs:
        if key not in BY_KEY:
            reasons.append(f"jobs.{key} is not a job. The jobs are {', '.join(JOB_KEYS)}")
    for job in JOBS:
        mine = jobs.get(job.key)
        if not isinstance(mine, dict) or not isinstance(mine.get("models"), list):
            reasons.append(f"{job.name} has no models list. Add at least one model")
            continue
        models = [str(m) for m in mine["models"]]
        if not models and not job.optional:
            reasons.append(f"{job.name} has no model. Add at least one")
        if len(models) != len(set(models)):
            reasons.append(f"{job.name} names a model twice. Remove the repeat")
        if not job.fallback and len(models) > 1:
            reasons.append(
                f"{job.name} takes one model: numbers from two embedding models cannot be compared. Remove all but one"
            )
        elif not job.many and len(models) > 1:
            reasons.append(f"{job.name} takes one model: it has no second model to try. Remove all but one")
        if job.tool:
            profile = str(mine.get("profile") or "")
            if profile not in profiles:
                reasons.append(
                    f"{job.name} names the profile {profile or '(none)'}, which does not exist. Pick a saved profile"
                )
            elif job.tool not in (profiles[profile].get("tools") or []):
                reasons.append(
                    f"{job.name} runs on the profile {profile}, which lacks the {job.tool} tool. Pick a profile that has it"
                )
    permitted, real = set(allowed), known()
    for model in allowed:
        if model not in real:
            reasons.append(f"allowed: the library does not know {model}. Remove it, or pick one of the models listed")
    for model in named(document):
        if model not in permitted:
            reasons.append(
                f"{model} is used and is not in the allowed models. Add it to the allowed models, or stop using it"
            )
    return reasons


def overlay(kind: str, document: dict[str, Any], models: dict[str, Any]) -> dict[str, Any]:
    """A kind's document with every model taken from the models document: what a service reads. A job with
    no model leaves the kind's own setting as it is, so a service's default still applies."""
    jobs = models.get("jobs") or {}

    def first(job: str) -> str:
        return next(iter((jobs.get(job) or {}).get("models") or []), "")

    if kind == "tiers":
        return models.get("router") or document
    if kind == "task_policy":
        reviewers = pairs(jobs.get("pr_review") or {})
        if not reviewers:
            return document
        return {**document, "review": {**(document.get("review") or {}), "reviewers": reviewers}}
    if kind == "planning":
        changed = dict(document)
        if planners := pairs(jobs.get("plan") or {}):
            changed["candidate"], changed["candidates"] = planners[0], planners
        if reviewers := pairs(jobs.get("plan_review") or {}):
            changed["adversarial_review"] = {**(document.get("adversarial_review") or {}), "reviewers": reviewers}
        if first("similar_goals"):
            changed["similar_goals"] = {**(document.get("similar_goals") or {}), "model": first("similar_goals")}
        if first("report"):
            for section in ("updates", "overview", "narratives"):
                changed[section] = {**(document.get(section) or {}), "model": first("report")}
        return changed
    return document


def call_models(job: str) -> list[str] | None:
    """A job's models where services read configuration from the database, in the order tried; None where
    they read files, and the caller keeps its file's model."""
    from meta_harness.config import store

    if not store.from_database():
        return None
    return [
        str(m) for m in ((store.active_document("ai_models")[1].get("jobs") or {}).get(job) or {}).get("models") or []
    ]


def usable_models(job: str) -> list[str] | None:
    """A job's models that the payer of a call made now can use, in order: those of a provider they have a
    key for. Every model when the deployment's keys pay, and when they have a key for none of them: the
    gateway then refuses the call and says which key is missing. None where services read files."""
    from meta_harness import user_keys
    from meta_harness.run_service import routing

    models = call_models(job)
    mine = user_keys.payer_providers()
    if models is None or mine is None:
        return models
    return [m for m in models if routing.provider_of(m.partition(":")[0]) in (None, *mine)] or models


def first_model(job: str, otherwise: str = "") -> str:
    """The model a call for a job asks for, <engine>:<model>: the first the payer can use. `otherwise` where
    services read files, or the job has none."""
    return next(iter(usable_models(job) or []), "") or otherwise


def with_model(job: str, settings: dict[str, Any]) -> dict[str, Any]:
    """A single-call job's file settings with the job's model as `engine` and `model`: the first the payer
    can use. A job with no model gets the engine `none`, which is how its file turns it off."""
    models = usable_models(job)
    if models is None:
        return settings
    engine, _, model = (models[0] if models else "none").partition(":")
    return {**settings, "engine": engine, "model": model}


def page() -> dict[str, Any]:
    """What the AI models page needs beside the document: each job's name, what it does, whether it runs in
    a sandbox, whether it may have a fallback and whether it may have no model; and every model the allowed
    list can be picked from."""
    return {
        "jobs": [
            {
                "key": j.key,
                "name": j.name,
                "does": j.does,
                "tool": j.tool,
                "fallback": j.fallback,
                "optional": j.optional,
                "many": j.many,
            }
            for j in JOBS
        ],
        "known": sorted(known()),
        # The embedding model in use when the document names none: the deployment's file's.
        "embedding": str(((planner_file().get("planning") or {}).get("similar_goals") or {}).get("model") or ""),
    }
