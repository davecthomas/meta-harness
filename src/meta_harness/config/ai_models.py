"""Every model Muxxy uses, by job: the `ai_models` configuration kind (docs/technical-design.md, "Configuration").

Each job is something a person recognizes: planning a goal, sizing an issue, cleaning up text before Muxxy
posts it. A job's models are a list tried in order. The document holds:

- `router`: the ai-api-unified router section, the classifiers and the coding tiers.
- `jobs`: every other job's models, and the harness profile of a job that runs in a sandbox.
- `allowed`: the models the version uses. Nothing here reads it: `normalized` fills it on every save, for a service
  of the release before, which checked a save against it.

A model is `<engine>:<model>`; a classifier may be an engine alone, which runs its own default model. A tier's model
is saved as a harness pair, `harness:<profile>/<engine>:<model>`, all on the tier's one profile. `split` reads a pair
and `pairs` writes one, and no other module does either (tests/config/test_one_pair_reader.py).

One function answers each question about the models in use, from the document, the gateway's list and the keys
people hold: `uses` (where each model is used), `choices` (what may go in a place), `check` (what stops a save, each
reason with its place), `warnings` (what the sysadmin should know, each with its fix), and in replacements.py `offers`
(what can be replaced) and `swapped` (replace it). `state` is all of it, for the page.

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
    # True when no draft may change the model: a replacement does, saved as a version of its own, and so does making an
    # earlier version active. The page gives the job no menu, and the offer for its model says that it saves alone.
    replace_only: bool = False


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
    # `upgraded` supplies the model an older empty job inherits from Planning. Saved documents and recorded costs hold
    # its key. replace_only: each goal's kept vector was made by this model, so a new one makes them all again
    # (planner/goal_search.py).
    Job(
        "similar_goals",
        "Search goals",
        "Turns a search and each goal's title and description into numbers, to find the goals closest in meaning",
        fallback=False,
        catalog="embedding",
        replace_only=True,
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
)
BY_KEY = {job.key: job for job in JOBS}
# The jobs added after documents were saved: a saved document may lack them, and `upgraded` adds each with the
# default model config/planner.json names. Every other job must be in a document.
ADDED_LATER = ("health_issue", "health_check", "talk", "talk_find")
JOB_KEYS = tuple(BY_KEY)


def _model(engine: Any, model: Any) -> str:
    engine, model = str(engine or "").strip(), str(model or "").strip()
    return f"{engine}:{model}" if model else engine


# How a harness pair starts, as the router's library and the run service read it.
PAIR = "harness:"


def split(candidate: Any) -> tuple[str, str]:
    """A harness pair's profile and model: harness:<profile>/<engine>:<model> as (profile, <engine>:<model>). A bare
    <engine>:<model> has no profile: ("", <engine>:<model>)."""
    text = str(candidate or "")
    if not text.startswith(PAIR):
        return "", text
    profile, _, model = text.removeprefix(PAIR).partition("/")
    return profile, model


def pairs(job: dict[str, Any]) -> list[str]:
    """A sandbox job's models as harness pairs, in order."""
    return [f"{PAIR}{job.get('profile') or ''}/{model}" for model in job.get("models") or []]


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


def tier_models(tier: dict[str, Any]) -> list[str]:
    models = tier.get("models")
    if not isinstance(models, list):
        return []
    return list(dict.fromkeys(m for m in (split(c)[1] for c in models) if m))


def tier_profile(tier: dict[str, Any]) -> str:
    """A tier's one profile: the one it names, as the page sends it, else its first model's."""
    named_here, models = tier.get("profile"), tier.get("models")
    if isinstance(named_here, str) and named_here.strip():
        return named_here.strip()
    return next((profile for profile, _ in map(split, models) if profile), "") if isinstance(models, list) else ""


def normalized(document: Any) -> Any:
    """A proposed document as it is checked and saved. Every save, swap, rollback and draft passes through here.

    - A tier's models all run on the tier's one profile. A tier may arrive with a `profile` and bare
      <engine>:<model> names, as the page sends it, or with harness pairs. It leaves with pairs on one profile: the one
      it names, else its first pair's, else the default tier's. The `profile` field is not saved. So a tier saved
      earlier with several profiles runs as saved until the next save.
    - `allowed` is the models the version uses, whatever arrived: a service of the release before checks a save
      against it. A section's own `allowed`, which an earlier release kept, is dropped.

    What is malformed is left as it came, for `check` to say."""
    if not isinstance(document, dict):
        return document
    changed = deepcopy(document)
    router, jobs = changed.get("router"), changed.get("jobs")
    if not isinstance(router, dict) or not isinstance(jobs, dict):
        return changed
    listed = router.get("tiers")
    tiers: list[Any] = listed if isinstance(listed, list) else []
    for section in (router, *tiers, *jobs.values()):
        if isinstance(section, dict):
            section.pop("allowed", None)
    found = [tier for tier in tiers if isinstance(tier, dict)]
    default = next((tier_profile(t) for t in found if t.get("name") == router.get("default_tier")), "")
    for tier in found:
        profile, models = tier_profile(tier) or default, tier.get("models")
        tier.pop("profile", None)
        if profile and isinstance(models, list) and all(isinstance(m, str) for m in models):
            bare = list(dict.fromkeys(split(m)[1] for m in models))
            tier["models"] = pairs({"profile": profile, "models": bare})
    if isinstance(router.get("tiers"), list) and isinstance(router.get("classifier") or {}, dict):
        changed["allowed"] = named(changed)
    return changed


def _with_added_jobs(jobs: dict[str, Any]) -> dict[str, Any]:
    """Include the file's order for jobs a version predates. An explicit empty list still means off."""
    missing = [key for key in ADDED_LATER if key not in jobs]
    if not missing:
        return jobs
    planner = planner_file()
    return {**jobs, **{key: {"models": defaults(key, planner)} for key in missing}}


def inherits_embedding(document: dict[str, Any]) -> bool:
    """Whether Search goals uses Planning's model because the saved version named none."""
    job = (document.get("jobs") or {}).get("similar_goals")
    return isinstance(job, dict) and not job.get("models")


def _embedding(planning: dict[str, Any], planner: dict[str, Any]) -> dict[str, Any]:
    return _calls(
        (planning.get("similar_goals") or {}).get("model"),
        ((planner.get("planning") or {}).get("similar_goals") or {}).get("model"),
    )


def upgraded(document: dict[str, Any], planning: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read a saved version with one list of everything it allowed or ran, including inherited models. A job an
    earlier release had, which this one does not, is left out: `check` would refuse every save that lists it."""
    changed = deepcopy(document)
    jobs = _with_added_jobs({key: job for key, job in (changed.get("jobs") or {}).items() if key in BY_KEY})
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


REQUIRED = {
    "completions": "text model",
    "embedding": "embedding model",
    "speech": "voice model",
    "classification": "classifier",
}
EMBEDDING_CHANGE = (
    "Search goals can't change its model in a draft. Put the saved model back, or discard your changes. When the "
    "model's provider is retiring it, replace it in the panel at the top of AI models."
)
# A changed use cannot be checked before the gateway's list arrives.
NO_LIST = "Muxxy needs the gateway's first complete model list. Try again after it arrives."
# The classifiers' place. A job's is job:<key> and a tier's tier:<name> (kinds.tier_place).
CLASSIFIER = "classifier"
CLASSIFIERS_DO = "Read each task and say which kind it is. Muxxy tries them in order"


@dataclass(frozen=True)
class Snapshot:
    """The active document and gateway list a single change was made against."""

    active: dict[str, Any]
    current: catalog.Catalog | None


@dataclass(frozen=True)
class Place:
    """One place that chooses models: a coding tier, a job or the classifiers."""

    # What a problem, a warning and an offer point to: tier:<name>, job:<key> or classifier.
    at: str
    # Its name for people, and what its models do.
    name: str
    does: str
    # How a sentence about it starts. An older console finds the place of a reason by these words.
    label: str
    # The kind of work it needs from the gateway.
    kind: str
    # Its models in the order tried, each <engine>:<model>, or an engine alone for a classifier.
    models: list[str]
    # The harness profile its models run on. None: it runs in no task sandbox.
    profile: str | None = None
    # Whether a second model is tried after the first, and whether it may have none.
    many: bool = True
    optional: bool = False
    # Whether its model changes only through a replacement (Job.replace_only).
    replace_only: bool = False


@dataclass(frozen=True)
class Problem:
    """One reason a version cannot be saved, with the place it is about: a Place's `at`, or "" for the version as a
    whole."""

    at: str
    says: str


def job_place(key: str) -> str:
    """The place of one job."""
    return f"job:{key}"


def places(router: dict[str, Any], jobs: dict[str, Any]) -> list[Place]:
    """Each place that chooses models, in the order the page shows them: the coding tiers, the jobs, the
    classifiers."""
    from meta_harness.config.kinds import tier_place

    found = []
    for tier in router.get("tiers") or []:
        if isinstance(tier, dict):
            name = str(tier.get("name"))
            found.append(
                Place(
                    tier_place(name),
                    f"{name[:1].upper()}{name[1:]} tasks",
                    str(tier.get("description") or ""),
                    f"tier {name}",
                    "completions",
                    tier_models(tier),
                    tier_profile(tier),
                )
            )
    for job in JOBS:
        mine = jobs.get(job.key)
        if isinstance(mine, dict) and isinstance(mine.get("models"), list):
            profile = str(mine.get("profile") or "") if job.tool else None
            models = [str(m) for m in mine["models"]]
            found.append(
                Place(
                    job_place(job.key),
                    job.name,
                    job.does,
                    job.name,
                    job.catalog,
                    models,
                    profile,
                    job.many,
                    job.optional,
                    job.replace_only,
                )
            )
    found.append(
        Place(
            CLASSIFIER,
            "Classifiers",
            CLASSIFIERS_DO,
            "the classifiers",
            "classification",
            classifiers(router),
            None,
            True,
            True,
        )
    )
    return found


def uses(router: dict[str, Any], jobs: dict[str, Any]) -> dict[str, tuple[str, list[str]]]:
    """Each place that chooses models, its kind of work and the order it tries them in. The classifiers come first,
    as they have since the first version: `named` lists a version's models in this order."""
    found = sorted(places(router, jobs), key=lambda place: place.at != CLASSIFIER)
    return {place.label: (place.kind, place.models) for place in found}


def _unavailable(model: catalog.Model) -> str:
    if model.selectable:
        return f"{model.name}, but this deployment has no key for {model.provider}. Pick another provider."
    if model.status != "retired":
        return f"{model.name}, which has no price. Pick another."
    suggestion = f" The gateway suggests {model.replacement}." if model.replacement else ""
    return f"{model.name}, which its provider no longer runs. Pick another.{suggestion}"


def _check_uses(router: dict[str, Any], jobs: dict[str, Any], before: Snapshot) -> list[Problem]:
    """Check each model in the place that uses it. An unavailable model in use must not block an unrelated repair."""
    was = uses(before.active.get("router", {}), before.active.get("jobs", {}))
    current = before.current
    if current is None:
        return [Problem("", NO_LIST)] if uses(router, jobs) != was else []
    found = []
    for place in places(router, jobs):
        label, kind, names = place.label, place.kind, place.models
        subject = f"{label} use" if place.at == CLASSIFIER else f"{label} uses"
        prior = was.get(label, ("", []))[1]
        reasons = []
        for name in dict.fromkeys(names):
            if not name.strip():
                position = display.number(names.index(name) + 1)
                reasons.append(f"{label}: model {position} is blank. Pick a model or remove that entry.")
                continue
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
        found += [Problem(place.at, reason) for reason in reasons]
    return found


def check(
    document: dict[str, Any],
    others: dict[str, dict[str, Any]],
    before: Snapshot | None = None,
    *,
    replace_embedding: bool = False,
) -> list[Problem]:
    """What stops a save of a proposed version, each reason with the place it is about. It reads the models the
    version uses and never `allowed`, so a job that may be off can be, and a return to an older version never fails
    over a model that version lists and does not use. Only a stored version may inherit an embedding model."""
    from meta_harness.config.kinds import tier_place, tier_problems

    router, jobs = document.get("router"), document.get("jobs")
    if not isinstance(router, dict) or not isinstance(jobs, dict):
        whole = "the document needs a router section and a jobs section. Start again from the active version"
        return [Problem("", whole)]
    jobs = _with_added_jobs(jobs)
    found = [Problem(at, says) for at, says in tier_problems(router, others)]
    if not isinstance(router.get("tiers"), list) or not isinstance(router.get("classifier") or {}, dict):
        return found
    for tier in router["tiers"]:
        if isinstance(tier, dict) and not isinstance(tier.get("models"), list):
            says = f"tier {tier.get('name')} needs a models list. Add at least one model."
            found.append(Problem(tier_place(tier.get("name")), says))
    found += _check_uses(router, jobs, before or Snapshot({}, catalog.current()))
    profiles = (others.get("profiles") or {}).get("profiles", {})
    for key in jobs:
        if key not in BY_KEY:
            found.append(Problem("", f"jobs.{key} is not a job. The jobs are {', '.join(JOB_KEYS)}"))
    for job in JOBS:
        found += [
            Problem(job_place(job.key), says)
            for says in _check_job(job, jobs.get(job.key), profiles, before, replace_embedding)
        ]
    return found


def _check_job(
    job: Job, mine: Any, profiles: dict[str, Any], before: Snapshot | None, replace_embedding: bool
) -> list[str]:
    """What is wrong with one job's own settings: its list, how many models it takes, and its profile."""
    if (
        not isinstance(mine, dict)
        or not isinstance(mine.get("models"), list)
        or not all(isinstance(m, str) for m in mine["models"])
    ):
        return [f"{job.name} has no models list. Add at least one model"]
    reasons = []
    models = mine["models"]
    if (
        job.replace_only
        and before
        and before.active
        and not replace_embedding
        and len(models) == 1
        and models != before.active["jobs"][job.key]["models"]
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
    return reasons


def offered(model: catalog.Model) -> bool:
    """Whether a model is offered for new work: its provider runs it with no end planned, the deployment has the
    provider's key, and it is not a name kept only for a saved classifier."""
    return model.available and not model.hidden and model.standing == "active"


def choices(kind: str, current: catalog.Catalog | None) -> list[dict[str, Any]]:
    """What may go in a place that needs this kind of work: each active model that can do it and whose provider the
    deployment has a key for. The newest version of each model comes first. `older` marks an earlier version of one
    in the list, which the page folds under "Show older versions". Empty until the gateway's first list arrives."""
    if current is None:
        return []
    fit = [model for model in current.models.values() if kind in model.kinds and offered(model)]
    newest: dict[tuple[str, str, str], tuple[int, ...]] = {}
    versions = {}
    for model in fit:
        if model.model and (named_as := catalog.family(model.model)):
            key = (model.provider, model.engine, named_as[0])
            versions[model.name] = (key, named_as[1])
            newest[key] = max(newest.get(key, named_as[1]), named_as[1])
    rows = [
        {
            "name": model.name,
            "older": model.name in versions and versions[model.name][1] < newest[versions[model.name][0]],
        }
        for model in fit
    ]
    return sorted(rows, key=lambda row: (row["older"], row["name"]))


def _keys_said(count: int, keys: frozenset[str]) -> str:
    """Who a warning is about: "1 person has only a Google key." or "2 people have only Google and OpenAI keys."."""
    from meta_harness import user_keys

    names = [user_keys.NAMES.get(key, key) for key in sorted(keys)]
    people = "1 person has" if count == 1 else f"{display.number(count)} people have"
    article = "an" if names[0][:1].lower() in "aeiou" else "a"
    held = f"{article} {names[0]} key" if len(names) == 1 else f"{display.listed(names)} keys"
    return f"{people} only {held}."


def _tiers(document: dict[str, Any]) -> list[Place]:
    from meta_harness.config.kinds import tier_place

    found = places(document.get("router") or {}, document.get("jobs") or {})
    return [place for place in found if place.at.startswith(tier_place(""))]


def _reviewers(document: dict[str, Any]) -> list[str]:
    review = (document.get("jobs") or {}).get("pr_review")
    models = review.get("models") if isinstance(review, dict) else None
    return [str(m) for m in models] if isinstance(models, list) else []


def _lacks(document: dict[str, Any], keys: frozenset[str]) -> tuple[list[Place], bool]:
    """What people who hold exactly these providers' keys lack in a version: the tiers with no model they can run,
    and whether a tier's model they run has no reviewer. A pull request is reviewed by a model other than the one
    that wrote it, so each such model needs another among the reviewers they can run."""
    mine = sorted(keys)
    reviewers = for_providers(_reviewers(document), mine)
    stuck, unreviewed = [], False
    for tier in _tiers(document):
        runs = for_providers(tier.models, mine)
        if not runs:
            stuck.append(tier)
        for model in runs:
            wrote = display.model_name(model)
            unreviewed = unreviewed or not any(display.model_name(r) != wrote for r in reviewers)
    return stuck, unreviewed


def _with_reviewers(document: dict[str, Any], added: list[str]) -> dict[str, Any]:
    changed = deepcopy(document)
    changed["jobs"]["pr_review"]["models"] = [*_reviewers(document), *added]
    return normalized(changed)


def _fix(label: str, document: dict[str, Any] | None = None) -> dict[str, Any]:
    """What a warning's button does: its label, and the version with the fix applied, which the page stages. With
    no document the page opens the place's picker."""
    return {"label": label, "document": document}


def _review_fix(document: dict[str, Any], keys: frozenset[str], current: catalog.Catalog | None) -> dict[str, Any]:
    """Add one of the coding models these people can run to Review a pull request when that is enough, otherwise all
    of them: a model never reviews its own work."""
    review = BY_KEY["pr_review"]
    reviewers = _reviewers(document)
    if current is None or not isinstance((document.get("jobs") or {}).get("pr_review"), dict):
        return _fix(f"Add a model to {review.name}")
    coding = dict.fromkeys(m for tier in _tiers(document) for m in for_providers(tier.models, sorted(keys)))
    can_review = [m for m in coding if m not in reviewers and (found := current.resolve(m)) and offered(found)]
    one = next((m for m in can_review if not _lacks(_with_reviewers(document, [m]), keys)[1]), None)
    added = [one] if one else can_review
    if not added or _lacks(_with_reviewers(document, added), keys)[1]:
        return _fix(f"Add a model to {review.name}")
    names = display.listed([display.model_name(m) for m in added])
    return _fix(f"Add {names} to {review.name}", _with_reviewers(document, added))


def _tier_fix(
    document: dict[str, Any], tier: Place, keys: frozenset[str], current: catalog.Catalog | None
) -> dict[str, Any]:
    """Add the newest active model that another tier uses and these people can run."""
    others = dict.fromkeys(m for other in _tiers(document) if other.at != tier.at for m in other.models)
    usable = [
        m
        for m in for_providers(list(others), sorted(keys))
        if current is not None and (found := current.resolve(m)) and offered(found)
    ]
    if not usable:
        return _fix(f"Add a model to {tier.name}")
    newest = max(usable, key=lambda m: (catalog.family(display.model_name(m)) or ("", ()))[1])
    changed = deepcopy(document)
    for mine in changed["router"]["tiers"]:
        if isinstance(mine, dict) and f"tier {mine.get('name')}" == tier.label:
            mine.update(profile=tier_profile(mine), models=[*tier_models(mine), newest])
    return _fix(f"Add {display.model_name(newest)} to {tier.name}", normalized(changed))


def warnings(
    document: dict[str, Any], current: catalog.Catalog | None, holders: dict[frozenset[str], int]
) -> list[dict[str, Any]]:
    """What the sysadmin should know about a version that saves all the same, each with the place it is about and
    its fix. A person runs their work on their own keys, so for each set of providers that people hold keys for, it
    says when a tier has no model they can run, and when a model they run has no reviewer. Nobody affected: nothing
    said.

    holders: how many people hold exactly each set of providers' keys (planner/user_keys_api.key_sets)."""
    found = []
    for keys in sorted(holders, key=sorted):
        if not keys or holders[keys] <= 0:
            continue
        who = _keys_said(holders[keys], keys)
        stuck, unreviewed = _lacks(document, keys)
        for tier in stuck:
            tasks = f"{tier.name[:1].lower()}{tier.name[1:]}"
            found.append(
                {
                    "at": tier.at,
                    "says": f"{who} Muxxy can't run their {tasks}.",
                    "fix": _tier_fix(document, tier, keys, current),
                }
            )
        if unreviewed:
            says = f"{who} Their pull requests would get no reviews."
            found.append({"at": job_place("pr_review"), "says": says, "fix": _review_fix(document, keys, current)})
    return found


def state(
    document: dict[str, Any],
    others: dict[str, dict[str, Any]],
    current: catalog.Catalog | None,
    holders: dict[frozenset[str], int],
    before: Snapshot | None = None,
) -> dict[str, Any]:
    """Everything the AI models page shows and checks for one version, saved or draft, so the page draws it and
    keeps no rule of its own:

    - places: each coding tier, each job and the classifiers, with its models in order and what may go there.
    - problems: what would stop a save, each with its place.
    - warnings: what the sysadmin should know, each with its place and its fix.
    - offers: what can be replaced, and replace_all, what Replace all sends.

    before: what a save of this version would replace, which decides whether a model is newly used."""
    from meta_harness.config import replacements

    problems = [{"at": problem.at, "says": problem.says} for problem in check(document, others, before)]
    router, jobs = document.get("router"), document.get("jobs")
    if (
        not isinstance(router, dict)
        or not isinstance(jobs, dict)
        or not isinstance(router.get("tiers"), list)
        or not isinstance(router.get("classifier") or {}, dict)
    ):
        return {"places": [], "problems": problems, "warnings": [], "offers": [], "replace_all": {}}
    by_kind = {kind: choices(kind, current) for kind in REQUIRED}
    rows = replacements.offers(document, current)
    return {
        "places": [
            {
                "at": place.at,
                "name": place.name,
                "does": place.does,
                "kind": place.kind,
                "models": place.models,
                "profile": place.profile,
                "many": place.many,
                "optional": place.optional,
                "replace_only": place.replace_only,
                "choices": by_kind[place.kind],
            }
            for place in places(router, _with_added_jobs(jobs))
        ],
        "problems": problems,
        "warnings": warnings(document, current, holders),
        "offers": [row.served() for row in rows],
        "replace_all": replacements.replace_all(rows),
    }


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
    """Each job and its kind of work, with the model lists the console page shown before this release reads. It
    stays for a page opened before the deploy, and a later pull request removes it: the page now draws `state`."""
    by_kind = {
        kind: sorted(name for name in current.known(kind) if current.models[name].available) if current else []
        for kind in REQUIRED
    }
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
        "router_known": {"classifiers": by_kind["classification"], "tiers": by_kind["completions"]},
        # The embedding model in use when the document names none: the deployment's file's.
        "embedding": str(((planner_file().get("planning") or {}).get("similar_goals") or {}).get("model") or ""),
    }
