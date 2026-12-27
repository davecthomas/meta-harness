"""Every model Muxxy uses, by job: the `ai_models` configuration kind (docs/technical-design.md, "Configuration").

Each job is something a person recognizes: planning a goal, sizing an issue, cleaning up text before Muxxy
posts it. A job's models are a list tried in order. The document holds:

- `allowed`: what every job, coding tier and classifier may use, checked against the gateway's catalog.
- `router`: the ai-api-unified router section, the classifiers and the coding tiers.
- `jobs`: every other job's models, and the harness profile of a job that runs in a sandbox.

`upgraded` joins older lists when the store reads a version. A proposed edit never gains models this way.

A model is `<engine>:<model>`; a classifier may be an engine alone, which runs its own default model.

Where services read configuration from the database, they read every model from this document: `overlay`
puts its models into the tiers, planning and task policy documents as those are read (store.current_document),
and `call_model` answers the model of a job of single calls. The first version is made from what those
documents and config/planner.json named, so nothing changes when it appears. Their own model fields are
unread from then on. Where services read files, they read the files as before.
"""

import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from meta_harness import display
from meta_harness.config import catalog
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
    # The kind of work this job needs from the gateway.
    catalog: str = "completions"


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
        "Looks for what is wrong with a plan before anyone approves it. Muxxy uses the first one from another "
        "model family than the planner's",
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
        "Says whether an issue is small, medium or large. With no model, Muxxy leaves issues unsized",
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
        "Writes status updates, the Overview report, narratives, the suggestions in What's left, task names and why "
        "a task failed",
        many=True,
    ),
    Job("clean_up", "Clean up text", "Rewrites model-written text before Muxxy posts it", many=True),
    # optional: a document saved before this job was added has none, and the service uses the file's model.
    Job(
        "health_issue",
        "Summarize System health problems",
        "Writes the short summary on each problem System health shows, from what Muxxy's services logged",
        optional=True,
        many=True,
    ),
    # optional: a document saved before this job was added has none, and the service uses the file's model. With
    # no model, System health files no issue on its own.
    Job(
        "health_check",
        "Check a System health problem",
        "Reads a logged problem and its code, says whether it is a fault in Muxxy, and writes the issue for one",
        optional=True,
        many=True,
    ),
    # `upgraded` supplies the model an older empty job inherits from Planning.
    Job(
        "similar_goals",
        "Find similar goals",
        "Turns a goal's text into numbers to compare",
        fallback=False,
        catalog="embedding",
    ),
    # One model: two embedding models' numbers cannot be compared. optional: with none, a request is matched by
    # its words. The deployment pays for it (user_keys_api.DEPLOYMENT_PAYS).
    Job(
        "talk_find",
        "Match what a person asks for",
        "Turns what a person asks Muxxy for, and the phrases it can match, into numbers to compare",
        fallback=False,
        optional=True,
        catalog="embedding",
    ),
    # One model and no second: a conversation cannot move to another model halfway. optional: with none,
    # nobody can talk.
    Job(
        "talk",
        "Talk with Muxxy",
        "Hears a person and answers them aloud. With no model, talking with Muxxy is off",
        optional=True,
        catalog="speech",
    ),
    Job(
        "chatroom",
        "Agent Chat",
        "Agents choose names, post findings and reply. They try models in order, skipping providers you have no key for.",
        optional=True,
        many=True,
    ),
    Job(
        "decision",
        "Write an architecture decision",
        "The ADR agent in Agent Chat writes a decision, and the rule it puts into the repo's AGENTS.md. With no model, "
        "a person types each decision",
        optional=True,
        many=True,
    ),
)
BY_KEY = {job.key: job for job in JOBS}
# The jobs added after documents were saved: a saved document may lack them, and `upgraded` adds each with the
# default model config/planner.json names. Every other job must be in a document.
ADDED_LATER = ("health_issue", "health_check", "talk", "talk_find", "chatroom", "decision")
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


def _with_fallbacks(key: str, models: list[str], planner: dict[str, Any]) -> list[str]:
    """Append the file's fallbacks without turning on a job that has no first model."""
    if not models or not BY_KEY[key].many:
        return models
    more = (planner.get("job_fallbacks") or {}).get(key, [])
    return [*models, *(str(m) for m in more if str(m) not in models)]


def defaults(key: str, planner: dict[str, Any]) -> list[str]:
    """The order a job uses with files or a saved version from before the job existed."""
    section = planner.get(key)
    if not isinstance(section, dict):
        return []
    first = _calls(_model(section.get("engine"), section.get("model")))
    return _with_fallbacks(key, first["models"], planner)


def classifiers(router: dict[str, Any]) -> list[str]:
    """The router's classifiers in the order tried, each as <engine>:<model> or an engine alone."""
    classifier = router.get("classifier") or {}
    fallbacks = classifier.get("fallbacks")
    named = [classifier, *(fallbacks if isinstance(fallbacks, list) else [])]
    return [
        _model(c.get("engine"), c.get("model"))
        for c in named
        if isinstance(c, dict) and c.get("engine") != "none" and (c.get("engine") or c.get("model"))
    ]


def named(document: dict[str, Any]) -> list[str]:
    """Every model the document's router and jobs name, each once, in the order met."""
    choices = uses(document.get("router") or {}, document.get("jobs") or {})
    return list(dict.fromkeys(m for _, models in choices.values() for m in models if m))


def _tier_models(tier: dict[str, Any]) -> list[str]:
    models = tier.get("models")
    if not isinstance(models, list):
        return []
    return list(dict.fromkeys(m for m in (split(c)[1] for c in models) if m))


def _with_added_jobs(jobs: dict[str, Any]) -> dict[str, Any]:
    """Include the file's order for jobs a version predates. An explicit empty list still means off."""
    missing = [key for key in ADDED_LATER if key not in jobs]
    if not missing:
        return jobs
    planner = planner_file()
    return {**jobs, **{key: {"models": defaults(key, planner)} for key in missing}}


def inherits_embedding(document: dict[str, Any]) -> bool:
    """Whether Find similar goals uses Planning's model because the saved version named none."""
    job = (document.get("jobs") or {}).get("similar_goals")
    return isinstance(job, dict) and not job.get("models")


def _embedding(planning: dict[str, Any], planner: dict[str, Any]) -> dict[str, Any]:
    return _calls(
        (planning.get("similar_goals") or {}).get("model"),
        ((planner.get("planning") or {}).get("similar_goals") or {}).get("model"),
    )


def upgraded(document: dict[str, Any], planning: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read a saved version with one list of everything it allowed or ran, including inherited models."""
    changed = deepcopy(document)
    jobs = _with_added_jobs(changed.get("jobs") or {})
    changed["jobs"] = jobs
    if inherits_embedding(changed):
        jobs["similar_goals"].update(_embedding(planning or {}, planner_file()))
    router = changed.get("router") or {}
    allowed = list(changed.get("allowed") or [])
    for section in (router, *router.get("tiers", []), *jobs.values()):
        allowed.extend(section.pop("allowed", None) or [])
    changed["allowed"] = list(dict.fromkeys([*allowed, *named(changed)]))
    return changed


def derive(
    tiers: dict[str, Any], planning: dict[str, Any], task_policy: dict[str, Any], planner: dict[str, Any]
) -> dict[str, Any]:
    """The models document, from the documents each service read its models from before this kind.

    `planner` is config/planner.json. A job whose model several settings named takes the first one's. Every
    model a job names joins the allowed list."""
    reviewers = list((task_policy.get("review") or {}).get("reviewers") or [])
    plan_reviewers = list((planning.get("adversarial_review") or {}).get("reviewers") or []) or reviewers

    def filed(name: str) -> str:
        section = planner.get(name) or {}
        return _model(section.get("engine"), section.get("model"))

    def planned(name: str) -> str:
        return str((planning.get(name) or {}).get("model") or "")

    updates = planned("updates") or filed("goal_drafting")
    document = {
        "router": deepcopy(tiers),
        "jobs": {
            "plan": _sandbox([planning.get("candidate")]),
            "plan_review": _sandbox(plan_reviewers),
            "pr_review": _sandbox(reviewers),
            "size": _calls(filed("issue_sizing")),
            "write": _calls(filed("goal_drafting"), filed("goal_enrich"), filed("issue_fixing"), updates),
            "report": _calls(updates, planned("overview"), planned("narratives")),
            "clean_up": _calls(filed("writing_pass")),
            "health_issue": _calls(filed("health_issue")),
            "health_check": _calls(filed("health_check")),
            "talk": _calls(filed("talk")),
            "talk_find": _calls(filed("talk_find")),
            "chatroom": _calls(filed("chatroom")),
            "decision": _calls(filed("decision")),
            # A planning configuration saved before this setting names none, and uses the deployment's file's.
            "similar_goals": _embedding(planning, planner),
        },
    }
    for key, job in document["jobs"].items():
        job["models"] = _with_fallbacks(key, job["models"], planner)
    document["allowed"] = named(document)
    return document


def planner_file() -> dict[str, Any]:
    return json.loads(PLANNER_PATH.read_text(encoding="utf-8"))


def seed() -> dict[str, Any]:
    """The kind's first version: what the services read now. Where they read the database, that is the active
    tiers, planning and task policy versions as saved; otherwise the deployment's files.

    Read with store.settled_document, which seeds nothing and takes no lock. GET /v1/config and a save seed the kinds
    in their order (kinds.KINDS), and those three come before this one: a read that seeded them again, on another
    connection, would wait forever on the locks of the seeds not yet committed."""
    from meta_harness.config import store

    read = store.settled_document
    return derive(read("tiers"), read("planning"), read("task_policy"), planner_file())


def known_classifiers() -> set[str]:
    """Classifier models and engines with defaults, including ones hidden from new pickers."""
    return _known(catalog.current(), "classification")


def known_for(job: Job) -> set[str]:
    """The models the gateway lists for a job's kind of work."""
    return _known(catalog.current(), job.catalog)


def known_for_tiers() -> set[str]:
    """The text models with their own coding output limits."""
    return _tier_choices(catalog.current())


def _tier_choices(current: catalog.Catalog | None) -> set[str]:
    if current is None:
        return set()
    return {name for name in _known(current, "completions") if current.models[name].coding_output_limit is not None}


def known() -> set[str]:
    """Every model the gateway lists for work Muxxy does."""
    current = catalog.current()
    return {name for kind in REQUIRED for name in _known(current, kind)}


def _known(current: catalog.Catalog | None, kind: str) -> set[str]:
    if current is None:
        return set()
    return {name for name in current.known(kind) if current.models[name].available}


REQUIRED = {
    "completions": "text model",
    "embedding": "embedding model",
    "speech": "voice model",
    "classification": "classifier",
}
EMBEDDING_CHANGE = "Find similar goals uses a single embedding model. Change it under Models to replace."


@dataclass(frozen=True)
class Snapshot:
    """The active document and gateway list a single change was made against."""

    active: dict[str, Any]
    current: catalog.Catalog | None


def uses(router: dict[str, Any], jobs: dict[str, Any]) -> dict[str, tuple[str, list[str]]]:
    """Each place that chooses models, its kind of work and the order it tries them in."""
    found = {"the classifiers": ("classification", classifiers(router))}
    for tier in router.get("tiers") or []:
        if isinstance(tier, dict):
            found[f"tier {tier.get('name')}"] = ("completions", _tier_models(tier))
    for job in JOBS:
        mine = jobs.get(job.key)
        if isinstance(mine, dict) and isinstance(mine.get("models"), list):
            found[job.name] = (job.catalog, [str(m) for m in mine["models"]])
    return found


def _usable(current: catalog.Catalog, allowed: set[str]) -> set[str]:
    """Kinds with at least one allowed model this deployment can use."""
    return {kind for name in allowed if (model := current.resolve(name)) and model.available for kind in model.kinds}


def _unavailable(model: catalog.Model) -> str:
    if model.selectable:
        return f"{model.name}, but this deployment has no key for {model.provider}. Pick another provider."
    if model.status != "retired":
        return f"{model.name}, which has no price. Pick another."
    suggestion = f" The gateway suggests {model.replacement}." if model.replacement else ""
    return f"{model.name}, which its provider no longer runs. Pick another.{suggestion}"


def check_list(current: catalog.Catalog, allowed: set[str], previous: set[str] | None) -> list[str]:
    """Check additions and the kinds left after every addition and removal."""
    reasons = []
    for name in sorted(allowed - (previous or set())):
        model = current.resolve(name)
        if not model:
            reasons.append(f"Allowed models: the gateway does not list {name}. Pick a model it lists.")
        elif not model.available:
            reasons.append(f"Allowed models: you picked {_unavailable(model)}")
    lost = (_usable(current, previous) if previous is not None else set(REQUIRED)) - _usable(current, allowed)
    for kind, label in REQUIRED.items():
        if kind in lost:
            reasons.append(f"Muxxy needs at least one {label}. Leave one on.")
    return reasons


def _check_allowed(proposed: Any, router: dict[str, Any], jobs: dict[str, Any], before: Snapshot) -> list[str]:
    """Check the whole edit. An unavailable model in use must not block an unrelated repair."""
    if not isinstance(proposed, list) or not all(isinstance(m, str) and m.strip() == m and m for m in proposed):
        return ["Allowed models: give a list of model names. Use engine:model or a classifier engine with a default."]
    allowed = set(proposed)
    previous = set(before.active["allowed"]) if before.active else None
    was = uses(before.active.get("router", {}), before.active.get("jobs", {}))
    proposed_uses = uses(router, jobs)
    current = before.current
    if current is None:
        if allowed != previous or proposed_uses != was:
            return ["Allowed models: Muxxy needs the gateway's first complete model list. Try again after it arrives."]
        return []
    reasons = check_list(current, allowed, previous)
    for label, (kind, names) in proposed_uses.items():
        subject = f"{label} use" if label == "the classifiers" else f"{label} uses"
        prior = was.get(label, ("", []))[1]
        for name in dict.fromkeys(names):
            if not name.strip():
                position = display.number(names.index(name) + 1)
                reasons.append(f"{label}: model {position} is blank. Pick a model or remove that entry.")
                continue
            if name not in allowed:
                reasons.append(f"{subject} {name}, which is not an allowed model. Allow it, or pick another.")
            model = current.resolve(name)
            already = name in prior
            if model and not model.available:
                # A saved fallback can stay, but making it the first try needs the provider's key.
                promoted = name == names[0] and name not in prior[:1]
                if not already or (promoted and not catalog.configured(model.provider)):
                    reasons.append(f"{subject} {_unavailable(model)}")
                if not model.selectable:
                    continue
            if (model and kind not in model.kinds) or (not model and not already):
                article = "an" if kind == "embedding" else "a"
                reasons.append(f"{subject} {name}. Pick {article} {REQUIRED[kind]} for this job.")
    return reasons


def check(
    document: dict[str, Any],
    others: dict[str, dict[str, Any]],
    before: Snapshot | None = None,
    *,
    replace_embedding: bool = False,
) -> list[str]:
    """Problems with a proposed edit. Only a stored version may inherit an allowed or embedding model."""
    from meta_harness.config.kinds import check_tiers

    router, jobs = document.get("router"), document.get("jobs")
    if not isinstance(router, dict) or not isinstance(jobs, dict):
        return ["the document needs a router section and a jobs section. Start again from the active version"]
    jobs = _with_added_jobs(jobs)
    reasons = check_tiers(router, others)
    if not isinstance(router.get("tiers"), list) or not isinstance(router.get("classifier") or {}, dict):
        return reasons
    for tier in router["tiers"]:
        if isinstance(tier, dict) and not isinstance(tier.get("models"), list):
            reasons.append(f"tier {tier.get('name')} needs a models list. Add at least one model.")
    if any(isinstance(s, dict) and "allowed" in s for s in (router, *router["tiers"], *jobs.values())):
        reasons.append("Allowed models: use one list for all jobs, tiers and classifiers. Remove the separate lists.")
    reasons += _check_allowed(document.get("allowed"), router, jobs, before or Snapshot({}, catalog.current()))
    profiles = (others.get("profiles") or {}).get("profiles", {})
    for key in jobs:
        if key not in BY_KEY:
            reasons.append(f"jobs.{key} is not a job. The jobs are {', '.join(JOB_KEYS)}")
    for job in JOBS:
        mine = jobs.get(job.key)
        if (
            not isinstance(mine, dict)
            or not isinstance(mine.get("models"), list)
            or not all(isinstance(m, str) for m in mine["models"])
        ):
            reasons.append(f"{job.name} has no models list. Add at least one model")
            continue
        models = mine["models"]
        if (
            job.key == "similar_goals"
            and before
            and before.active
            and not replace_embedding
            and len(models) == 1
            and models != before.active["jobs"]["similar_goals"]["models"]
        ):
            reasons.append(EMBEDDING_CHANGE)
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
    return reasons + one_provider(router, jobs)


def one_provider(router: dict[str, Any], jobs: dict[str, Any]) -> list[str]:
    """What a user with one provider's key would lack: a tier with no model of that provider, or a tier's
    model that no other model of that provider reviews. Users may set one key only (docs/technical-design.md, "Users"),
    and a pull request is reviewed by a model other than the one that wrote it."""
    from meta_harness import user_keys
    from meta_harness.run_service import routing

    def provider(model: str) -> str | None:
        return routing.provider_of(model.partition(":")[0])

    tiers = [t for t in router.get("tiers") or [] if isinstance(t, dict)]
    review = jobs.get("pr_review")
    models = review.get("models") if isinstance(review, dict) else None
    reviewers = [str(m) for m in models] if isinstance(models, list) else []
    found = {p for t in tiers for m in _tier_models(t) if (p := provider(m))}
    reasons = []
    for each in sorted(found):
        name = user_keys.NAMES.get(each, each)
        for tier in tiers:
            mine = [m for m in _tier_models(tier) if provider(m) == each]
            if not mine:
                reasons.append(
                    f"tier {tier.get('name')} has no {name} model, so a user with only {name}'s key cannot run "
                    f"its tasks. Add one of {name}'s models to it"
                )
            for model in mine:
                others = [
                    r for r in reviewers if provider(r) == each and r.partition(":")[2] != model.partition(":")[2]
                ]
                if not others:
                    # Starts with the job's name, as every reason about a job does: the console shows it on that job.
                    reasons.append(
                        f"{BY_KEY['pr_review'].name} has no other {name} model to review {model}. A user with only "
                        f"{name}'s key gets no review of tier {tier.get('name')}'s work. Add a second {name} model to it"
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
    they read files, or the document was saved before the job was added, and the caller keeps its file's model."""
    from meta_harness.config import store

    if not store.from_database():
        return None
    jobs = store.active_document("ai_models")[1].get("jobs") or {}
    if job not in jobs:
        return None
    return [str(m) for m in (jobs.get(job) or {}).get("models") or []]


def for_providers(models: list[str], providers: list[str]) -> list[str]:
    """Keep a job's order, skipping providers the payer cannot use."""
    from meta_harness.run_service import routing

    return [m for m in models if routing.provider_of(m.partition(":")[0]) in (None, *providers)]


def usable_models(job: str) -> list[str] | None:
    """A job's models that the payer of a call made now can use, in order: those of a provider they have a
    key for. Every model when the deployment's keys pay, and when they have a key for none of them: the
    gateway then refuses the call and says which key is missing. None where services read files."""
    from meta_harness import user_keys

    models = call_models(job)
    mine = user_keys.payer_providers()
    if models is None or mine is None:
        return models
    return for_providers(models, mine) or models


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


def page(current: catalog.Catalog | None) -> dict[str, Any]:
    """Each job and its kind of work, plus the model lists an older console reads."""
    by_kind = {kind: sorted(_known(current, kind)) for kind in REQUIRED}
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
                "catalog": j.catalog,
                "known": by_kind[j.catalog],
            }
            for j in JOBS
        ],
        "known": sorted({name for names in by_kind.values() for name in names}),
        "router_known": {"classifiers": by_kind["classification"], "tiers": sorted(_tier_choices(current))},
        # The embedding model in use when the document names none: the deployment's file's.
        "embedding": str(((planner_file().get("planning") or {}).get("similar_goals") or {}).get("model") or ""),
    }
