"""The configuration kinds: where each one's first version comes from, and how a new version is checked.

- `tiers`: the ai-api-unified router's `router` section, as in models.json. Its
  tier candidates are harness pairs, `harness:<profile>/<engine>:<model>`.
- `profiles`: the harness profiles, as in config/harness_profiles.json.
- `repos`: the repo registry, as in config/repos.example.json.
- `task_policy`: the task policy, as in config/task_policy.json: the most
  sandboxes at once (`max_parallel`), the review loop's reviewers and rounds,
  and the most one task or one goal may spend.
- `advanced`: the Advanced settings (advanced.py), such as the spend limit a task
  gets for its issue's size (`max_usd_by_size`), seeded from the task policy.
- `skills`: the skills a harness profile may name, each with its files
  (skills.py), seeded from config/skills/.
- `system_health`: the sysadmin's System health settings, as in
  config/system_health.json (health/settings.py).
- `trust`: the numbers that decide a Muxxy dev's trust level, as in
  config/trust.json (trust.py).

A kind's first version is seeded from the deployment's file. A new version is
refused, with every reason, when the service that reads it would refuse it at
startup: a malformed router, a candidate naming a profile that does not exist,
a profile with no tools, a repo with no tracker, more parallel tasks than the
VM holds.
"""

import json
import logging
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from ai_api_unified.ai_provider_exceptions import AiProviderConfigurationError
from ai_api_unified.ai_provider_registry import get_ai_provider_spec
from ai_api_unified.routing.router_config import AIRouterClassifierConfig, load_router_config

from meta_harness.config.skills import check_skills, seed_skills
from meta_harness.trackers import registry as tracker_registry
from meta_harness.run_service.routing import replaced_engine_reason

from meta_harness.run_service.paths import REPO_ROOT
from meta_harness import display, errors
from meta_harness import environment
from meta_harness import fallback

log = logging.getLogger("meta_harness.settings")

# The tools a harness profile may name: exactly the harness server's BUILT_IN_TOOLS and OWNED_TOOLS
# (images/harness-pi), which tests/config/test_known_tools.py holds it to.
KNOWN_TOOLS = {
    "read",
    "write",
    "edit",
    "ls",
    "find",
    "grep",
    "bash",
    "submit_review",
    "update_plan",
    "create_issue",
    # The rest of a planning run's tools. A profile that names create_issue gets them without naming them.
    "plan_issue",
    "plan_summary",
    # The tools that end a run as blocked, or as needing another change merged first. A profile that names write
    # gets blocked without naming it, and needs_work too when the run's request reads that outcome.
    "blocked",
    "needs_work",
}
THINKING_LEVELS = {"off", "minimal", "low", "medium", "high", "max"}
TRACKERS = {"github"}


class ConfigError(errors.YoursToFix, ValueError):
    """A document the owning service would refuse. `reasons` lists every problem found."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


@dataclass(frozen=True)
class Kind:
    name: str
    title: str
    description: str
    seed: Callable[[], dict[str, Any]]
    # Problems with a document, given the other kinds' active documents.
    check: Callable[[dict[str, Any], dict[str, dict[str, Any]]], list[str]]
    # Where the first version came from, as its note says.
    seeded_from: str = "from the deployment's file"


def _models_path() -> str:
    return environment.AI_MODELS_CONFIG() or str(REPO_ROOT / "config" / "models.json")


def seed_tiers() -> dict[str, Any]:
    """The router section of the deployment's models.json, as written (no environment overlay)."""
    with open(_models_path(), encoding="utf-8") as handle:
        return json.load(handle)["router"]


def seed_profiles() -> dict[str, Any]:
    from meta_harness.run_service.routing import PROFILES_PATH

    return json.loads(PROFILES_PATH.read_text(encoding="utf-8"))


def seed_repos() -> dict[str, Any]:
    from meta_harness.planner.repos import registry_path

    return json.loads(registry_path().read_text(encoding="utf-8"))


def seed_task_policy() -> dict[str, Any]:
    from meta_harness.run_service.routing import TASK_POLICY_PATH

    return json.loads(TASK_POLICY_PATH.read_text(encoding="utf-8"))


# Which goals are planned before their tasks run (planner/planning.py).
PLANNING_GOALS = ("all", "from_description")


def seed_planning() -> dict[str, Any]:
    """The planning section of the deployment's config/planner.json."""
    return dict(json.loads((REPO_ROOT / "config" / "planner.json").read_text(encoding="utf-8"))["planning"])


def check_planning(document: dict[str, Any], others: dict[str, dict[str, Any]] | None = None) -> list[str]:
    """Problems with the planning configuration. The candidate's profile is checked against the profiles when
    others holds them: a planning run records its plan with create_issue, so its profile must have it."""
    from meta_harness.config import ai_models

    reasons = []
    candidate = document.get("candidate")
    profile = ""
    if not isinstance(candidate, str) or not candidate.startswith(ai_models.PAIR) or "/" not in candidate:
        reasons.append(
            "candidate must be harness:<profile>/<engine>:<model>: the profile and model a planning task runs on"
        )
    else:
        profile, pair = ai_models.split(candidate)
        if not profile or ":" not in pair or not all(pair.split(":", 1)):
            reasons.append("candidate must be harness:<profile>/<engine>:<model>: pick a profile and a model")
    known = (others or {}).get("profiles", {}).get("profiles")
    if profile and isinstance(known, dict):
        if profile not in known:
            reasons.append(
                f"candidate names the profile {profile}, which does not exist: pick one of {', '.join(sorted(known))}"
            )
        elif "create_issue" not in (known[profile].get("tools") or []):
            reasons.append(
                f"candidate names the profile {profile}, which has no create_issue tool, and a planning run needs "
                "that tool to record its plan. Pick a planning profile, or add the tool to this one"
            )
    try:
        if Decimal(str(document.get("max_usd"))) <= 0:
            raise InvalidOperation
    except InvalidOperation:
        reasons.append("max_usd must be an amount above 0: the most a planning task may spend")
    try:
        if "max_unasked_usd" in document and Decimal(str(document["max_unasked_usd"])) <= 0:
            raise InvalidOperation
    except InvalidOperation:
        reasons.append(
            "max_unasked_usd must be an amount above 0: the most planning may spend on a goal without asking"
        )
    if document.get("goals", "from_description") not in PLANNING_GOALS:
        reasons.append(
            f"goals must be one of {', '.join(PLANNING_GOALS)}: which goals are planned before their tasks run"
        )
    for key, what in (
        ("max_issues", "issues a planning task is shown"),
        ("issue_chars", "characters of each issue it is shown"),
    ):
        value = document.get(key, 1)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            reasons.append(f"{key} must be a whole number above 0: how many {what}")
    from meta_harness.planner import goal_search, later_work, narratives, overview, split_rule, voice

    reasons += goal_search.check(document)
    reasons += split_rule.check(document)
    reasons += later_work.check(document)
    reasons += voice.check(document)
    reasons += overview.check(document)
    reasons += narratives.check(document)
    updates = document.get("updates", {})
    if not isinstance(updates, dict):
        reasons.append("updates must be an object: the settings of the planner's updates on a goal's page")
    else:
        if not isinstance(updates.get("enabled", True), bool):
            reasons.append("updates.enabled must be true or false: whether the planner writes updates on a goal's page")
        model = updates.get("model", "")
        if not isinstance(model, str) or (model and not all(model.partition(":")[::2])):
            reasons.append("updates.model must be <engine>:<model>, or left out to use goal drafting's model")
        for key, what in (
            ("max_response_tokens", "the most tokens one update may be"),
            ("max_per_goal", "the most updates one goal may have, which bounds what they cost"),
        ):
            value = updates.get(key, 1)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                reasons.append(f"updates.{key} must be a whole number above 0: {what}")
        # Moved to the Advanced settings, which hold its range: here only its type, until a later change removes it.
        seconds = updates.get("min_seconds", 1)
        if isinstance(seconds, bool) or not isinstance(seconds, int):
            reasons.append(
                "updates.min_seconds must be a whole number: the least seconds between two updates of a goal"
            )
    if not isinstance(document.get("suggest_fixes", True), bool):
        reasons.append(
            "suggest_fixes must be true or false: whether the planner drafts fixes to a plan's gaps for you to accept"
        )
    if not isinstance(document.get("track_new_tasks", True), bool):
        reasons.append(
            "track_new_tasks must be true or false: whether a plan's new tasks go to the goal's tracker unless the operator says otherwise"
        )
    return reasons


SANDBOXES_ENV = "MH_MAX_SANDBOXES"


def sandbox_ceiling() -> int | None:
    """The most per-run sandboxes this deployment's machine holds (MH_MAX_SANDBOXES), so the most tasks that can
    run at once; None when the deployment sets no ceiling, as on a laptop.

    Raises:
        ConfigError: MH_MAX_SANDBOXES is set but is not a positive whole number.
    """
    raw = environment.by_name(SANDBOXES_ENV, "").strip()
    if not raw:
        return None
    if not raw.isdigit() or int(raw) < 1:
        raise ConfigError([f"{SANDBOXES_ENV} must be a positive whole number, not {raw!r}"])
    return int(raw)


def most_sandboxes() -> int | None:
    """The most task sandboxes the servers can run together, which is the most a task policy may ask for: what the main
    server holds and what each added one does. One that does not answer now counts until it is removed, so its trouble
    makes no saved policy too large. None when the deployment sets no ceiling (`sandbox_ceiling`).

    Raises:
        ConfigError: As `sandbox_ceiling`.
    """
    ceiling = sandbox_ceiling()
    if ceiling is None:
        return None
    from meta_harness.scheduler import servers

    return ceiling + servers.added_room().every


def servers_there_are() -> int:
    """How many servers run task sandboxes: the main server, and each added one until it is removed. What a person reads
    of their room says "the server" while there is one."""
    from meta_harness.scheduler import servers

    return 1 + servers.added_room().servers


# How much a goal does without asking, least to most (the planner's store.AUTONOMY), and the levels a user
# may pick when the task policy names none. yolo is left out until the sysadmin allows it: a yolo goal
# approves its own plan, so nobody reads the plan before it spends.
AUTONOMY_MODES = ("ask", "standard", "full", "yolo")
DEFAULT_AUTONOMY_MODES = ("ask", "standard", "full")


def autonomy_modes(document: dict[str, Any]) -> list[str]:
    """The levels a user may pick for a goal, least to most: the task policy's `autonomy_modes`, or the
    default. A list that cannot be used answers the default: check_task_policy refuses it at save."""
    named = document.get("autonomy_modes")
    if not isinstance(named, list) or not named or any(mode not in AUTONOMY_MODES for mode in named):
        return list(DEFAULT_AUTONOMY_MODES)
    return [mode for mode in AUTONOMY_MODES if mode in named]


# What a budget does across the deployment. block: a goal's budget and a task's spend limit stop work, as each
# says. track: nothing is held, refused or ended for either; spend is still recorded and shown against them.
BUDGET_POLICIES = ("block", "track")
# The highest ceiling a task policy may set on one task's spend. A ceiling is a safety limit, so it cannot be
# set out of reach.
MAX_TASK_USD = Decimal("1000")
# The most one goal may spend when the task policy names no max_goal_usd: the owner's rule is that every spend
# limit is a hard cap, about $100. And the highest a task policy may set it.
GOAL_SPEND_CEILING_USD = Decimal("100.00")
MAX_GOAL_USD = Decimal("1000")
# The sizes the planner gives an issue before it becomes a task (meta_harness.planner.sizing).
ISSUE_SIZES = ("small", "medium", "large")


def default_task_ceiling() -> Decimal:
    """The most one task may spend when the task policy names no max_task_usd (TASK_SPEND_CEILING_USD)."""
    from meta_harness.run_service.shared import TASK_SPEND_CEILING_USD

    return Decimal(TASK_SPEND_CEILING_USD)


def usable_task_ceiling(value: Any) -> Decimal | None:
    """A task policy's max_task_usd as an amount, when it is one a save takes: above 0 and at most MAX_TASK_USD.
    None for any other value."""
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    usable = value is not None and not isinstance(value, bool) and amount.is_finite() and 0 < amount <= MAX_TASK_USD
    return amount if usable else None


def task_ceiling(document: dict[str, Any]) -> Decimal:
    """The most one task may spend under a task policy: its own max_task_usd when usable, else the default."""
    found = usable_task_ceiling(document.get("max_task_usd")) if isinstance(document, dict) else None
    return default_task_ceiling() if found is None else found


def check_size_limits(limits: Any) -> list[str]:
    """Problems with a task policy's max_usd_by_size: an object from issue size to a finite dollar amount above 0,
    as a string or a number. The limits moved to the Advanced settings, whose check holds each to the most one
    task may spend (advanced.py), and no code reads this key any more: the task policy keeps only this type check
    of it until a later change removes the key."""
    if limits is None:
        return []
    if not isinstance(limits, dict):
        return ["max_usd_by_size must be an object from issue size (small, medium, large) to a dollar amount"]
    reasons = []
    for size, amount in limits.items():
        if size not in ISSUE_SIZES:
            reasons.append(f"max_usd_by_size: {size} is not an issue size; use {', '.join(ISSUE_SIZES)}")
            continue
        try:
            value = Decimal(str(amount))
            positive = not isinstance(amount, bool) and value.is_finite() and value > 0
        except (InvalidOperation, ValueError):
            positive = False
        if not positive:
            reasons.append(f'max_usd_by_size.{size} must be a dollar amount above 0, such as "5.00"')
    return reasons


# The supervisor's remedies whose tries the task policy sets (supervisor/remedies), and their tries when it
# sets none. 0 turns a remedy off.
REMEDY_TRIES = {
    "retry": 1,
    "retry_stronger": 1,
    "fix_again": 1,
    "raise_limit": 1,
    "auto_split": 1,
    # Finding or filing the change a stopped task needs merged first (planner/first_changes.py).
    "first_change": 1,
    "rerun_checks": 1,
    "start_over": 1,
    # Closing and reopening a pull request to start its checks again, once per head commit: the Task Manager's when
    # its required checks never started, and the run's wait's when the base has a workflow change its branch lacks.
    "restart_checks": 1,
}
# The most tries a remedy's setting may give it.
MOST_TRIES = 3
# The remedies the task policy turns on (1) or off (0), with how one runs when on: the rules run it once whatever the
# number, so a higher one would show tries that never come.
ON_OR_OFF = {"restart_checks": "Muxxy restarts a pull request's checks once for each commit"}


# The days the run folder sweep keeps an ended task's run folder when the Advanced settings name none, by setting
# (config/advanced.py, run_service/run_folders.py).
DEFAULT_RUN_DAYS = {"closed_run_days": 2, "failed_run_days": 7, "egress_check_run_days": 2}


def bad_run_days(value: Any) -> bool:
    """Whether a task policy's old run folder days are not a number. The days moved to the Advanced settings, whose
    check holds their range, and no code reads these keys any more: the task policy keeps only their type until a
    later change removes the keys."""
    return isinstance(value, bool) or not isinstance(value, int | float)


# The turns a task may use across all its runs, by its issue's size, before the Task Manager stops sending it
# back by itself: a task that has used several times what its size should take is not converging
# (docs/technical-design.md). A profile's max_turns covers one run; this covers the task.
DEFAULT_MAX_TURNS = {"small": 100, "medium": 200, "large": 400}


def check_turn_limits(limits: Any) -> list[str]:
    """Problems with a task policy's old max_turns_by_size: an object from issue size to a whole number of turns.
    The limit moved to the Advanced settings, which hold its range: here only its type, until a later change
    removes the key."""
    if limits is None:
        return []
    if not isinstance(limits, dict):
        return ["max_turns_by_size must be an object from issue size (small, medium, large) to a number of turns"]
    reasons = []
    for size, turns in limits.items():
        if size not in ISSUE_SIZES:
            reasons.append(f"max_turns_by_size: {size} is not an issue size; use {', '.join(ISSUE_SIZES)}")
        elif isinstance(turns, bool) or not isinstance(turns, int):
            reasons.append(f"max_turns_by_size.{size} must be a whole number of turns, such as 200")
    return reasons


def max_turns_for(size: str | None) -> int | None:
    """The turns a task of this issue size may use across its runs: Turns per task by size, on the Advanced
    settings, read now. None for a task whose issue has no size: it has no turn limit. A stored value the Advanced
    check refuses reads as the default, which is the lower risk: the limit only ends Muxxy's own retries."""
    if size not in ISSUE_SIZES:
        return None
    from meta_harness.config import advanced

    return int(advanced.value("max_turns_by_size")[size])


def remedy_tries(document: dict[str, Any], name: str) -> int:
    """How many tries the task policy gives a remedy: its own setting, else the default. A remedy that is on or off
    (ON_OR_OFF) gives 1 when on, so its ledger rows count what the rules do."""
    found = (document.get("remedies") or {}).get(name)
    tries = found if isinstance(found, int) and not isinstance(found, bool) else REMEDY_TRIES[name]
    return _on_or_off(name, tries) if name in ON_OR_OFF else tries


def _on_or_off(name: str, tries: int) -> int:
    """An on-or-off remedy's setting as the rules use it: 1 when on, 0 when off. A policy saved before the save
    took only 0 or 1 may hold more: it reads as on, and the setting is logged and listed in what needs the operator
    until it is fixed (fallback.note), since a refused read would stop the services that read the policy."""
    setting = f"task_policy.remedies.{name}"
    if tries <= 1:
        fallback.clear(setting)
        return max(tries, 0)
    fix = f"Set remedies.{name} in the task policy (Configuration) to 1, or to 0 to turn it off"
    if fallback.note(setting, {"setting": setting, "value": str(tries), "default": "1", "fix": fix}):
        # A setting set wrong is the sysadmin's to fix, not a defect (docs/technical-design.md).
        log.error(
            "the task policy's remedies.%s is %d, but it is only on (1) or off (0): using 1. %s",
            name,
            tries,
            fix,
            extra={"problem": "setup", "fix_at": "config:task_policy"},
        )
    return 1


def _under_size_limits(ceiling: Decimal, advanced: dict[str, Any]) -> list[str]:
    """Why a task policy's most one task may spend cannot be ceiling: a spend limit by size that the Advanced
    settings set above it, which would leave no task of that size able to start. Empty when none is above it."""
    limits = advanced.get("max_usd_by_size") if isinstance(advanced, dict) else None
    above: list[tuple[str, Decimal]] = []
    for size in ISSUE_SIZES:
        given = limits.get(size) if isinstance(limits, dict) else None
        try:
            amount = Decimal(str(given))
        except InvalidOperation:
            continue
        if given is not None and not isinstance(given, bool) and amount.is_finite() and amount > ceiling:
            above.append((size, amount))
    if not above:
        return []
    if len(above) == 1:
        size, amount = above[0]
        limits_said = f"the {display.money(amount)} spend limit of a {size} task"
    else:
        sizes = [f"{size} ({display.money(amount)})" for size, amount in above]
        limits_said = f"the spend limits of {', '.join(sizes[:-1])} and {sizes[-1]} tasks"
    highest = max(amount for _, amount in above)
    return [
        f"max_task_usd is {display.money(ceiling)}, below {limits_said} on the Advanced tab. Lower Task spend limit by size "
        f"there first, or keep max_task_usd at {display.money(highest)} or more"
    ]


def check_task_policy(
    document: dict[str, Any],
    others: dict[str, dict[str, Any]] | None = None,
    *,
    fits_vm: bool = True,
    stored: bool = False,
) -> list[str]:
    """Problems with a task policy. Reviewer pairs are checked against the profiles when others holds them. A key
    the policy no longer has, such as `system_parallel` (the slots once kept for System health's goals, whose
    tasks now run in the same slots as every other), is ignored, so a stored document that names one loads.

    fits_vm False leaves out whether max_parallel fits the servers: a save refuses a policy they cannot hold, but one
    saved before they had less room runs at the room they have (store.max_parallel). With auto-scaling on, as others
    says, a save leaves it out too: the limit is then the servers' room, and max_parallel is not used.

    stored True, for a service that reads the saved policy: an on-or-off remedy (ON_OR_OFF) set above 1, which an
    earlier save took, is no problem. It reads as on (remedy_tries), so it stops no service. A new save refuses it."""
    reasons = []
    parallel = document.get("max_parallel")
    if isinstance(parallel, bool) or not isinstance(parallel, int) or parallel < 1:
        reasons.append("max_parallel must be a positive whole number: the most task sandboxes at once")
    else:
        try:
            scales = (others or {}).get("advanced", {}).get("autoscale") is True
            ceiling = most_sandboxes() if fits_vm and not scales else None
        except ConfigError as err:
            ceiling = None
            reasons += err.reasons
        if ceiling is not None and parallel > ceiling:
            servers = "server" if servers_there_are() == 1 else "servers"
            reasons.append(
                f"max_parallel {parallel} is more than the {ceiling} task sandboxes the {servers} can run. Set it to "
                f"{ceiling} or fewer"
            )
    review = document.get("review")
    if not isinstance(review, dict):
        return reasons + ["review must be an object with reviewers and max_rounds"]
    reviewers, max_rounds = review.get("reviewers"), review.get("max_rounds")
    if not (isinstance(reviewers, list) and reviewers and all(isinstance(r, str) for r in reviewers)):
        reasons.append("review.reviewers must list one or more reviewers, each harness:<profile>/<engine>:<model>")
        reviewers = []
    if isinstance(max_rounds, bool) or not isinstance(max_rounds, int) or max_rounds < 0:
        reasons.append("review.max_rounds must be a whole number, 0 or more")
    hold = review.get("hold_minutes")
    if hold is not None and (isinstance(hold, bool) or not isinstance(hold, int) or hold < 0):
        reasons.append("review.hold_minutes must be a whole number of minutes, 0 or more (0: fix runs start at once)")
    modes = document.get("autonomy_modes")
    if modes is not None and (
        not isinstance(modes, list) or not modes or any(mode not in AUTONOMY_MODES for mode in modes)
    ):
        reasons.append(
            f"autonomy_modes must be a list of one or more of {', '.join(AUTONOMY_MODES)}: the levels a user "
            "may pick for a goal"
        )
    budget = document.get("budget_policy")
    if budget is not None and budget not in BUDGET_POLICIES:
        reasons.append(
            f"budget_policy must be one of {', '.join(BUDGET_POLICIES)}: block stops work at a budget or spend "
            "limit, and track only records the spend against it"
        )
    ceiling = document.get("max_task_usd")
    if ceiling is not None and usable_task_ceiling(ceiling) is None:
        reasons.append(
            f"max_task_usd must be an amount above 0 and at most {MAX_TASK_USD}. It is the most one task "
            "may spend, whatever its own limit or the budget policy says"
        )
    elif others is not None and "advanced" in others:
        reasons += _under_size_limits(task_ceiling(document), others["advanced"])
    goal_ceiling = document.get("max_goal_usd")
    if goal_ceiling is not None:
        try:
            amount = Decimal(str(goal_ceiling))
            usable = not isinstance(goal_ceiling, bool) and amount.is_finite() and 0 < amount <= MAX_GOAL_USD
        except InvalidOperation:
            usable = False
        if not usable:
            reasons.append(
                f'max_goal_usd must be an amount above 0 and at most {MAX_GOAL_USD}, such as "100.00". It is '
                "the most one goal may spend: every goal's budget stops at or below it"
            )
    writing = document.get("writing_pass")
    if writing is not None and not isinstance(writing, bool):
        reasons.append(
            "writing_pass must be true or false: false posts what a run wrote without the writing pass's "
            "check and rewrite"
        )
    redaction = document.get("credential_redaction")
    if redaction is not None and not isinstance(redaction, bool):
        reasons.append(
            "credential_redaction must be true or false. True replaces tokens, keys and passwords with "
            "[redacted] in what Muxxy posts. False, or left out, posts the text as it is"
        )
    remedies = document.get("remedies")
    if remedies is not None:
        if not isinstance(remedies, dict):
            reasons.append("remedies must be an object of remedy names and how many tries each makes")
        else:
            for name, tries in remedies.items():
                if name not in REMEDY_TRIES:
                    reasons.append(
                        f"remedies.{name} is no remedy; the remedies with tries are {', '.join(REMEDY_TRIES)}"
                    )
                elif isinstance(tries, bool) or not isinstance(tries, int) or not 0 <= tries <= MOST_TRIES:
                    reasons.append(
                        f"remedies.{name} must be a whole number from 0 to 3: how many tries it makes (0 turns it off)"
                    )
                elif name in ON_OR_OFF and tries > 1 and not stored:
                    reasons.append(f"remedies.{name} must be 0 or 1: {ON_OR_OFF[name]}, or not at all (0)")
    # merge_wait_minutes, the run folder days and max_turns_by_size moved to the Advanced settings, which hold their
    # ranges: here each keeps only its type, until a later change removes the keys.
    wait = document.get("merge_wait_minutes")
    if wait is not None and (isinstance(wait, bool) or not isinstance(wait, int)):
        reasons.append("merge_wait_minutes must be a whole number of minutes (0: the default branch is not repaired)")
    for key in DEFAULT_RUN_DAYS:
        value = document.get(key)
        if value is not None and bad_run_days(value):
            reasons.append(f"{key} must be a number of days: how long an ended run folder is kept")
    reasons += check_size_limits(document.get("max_usd_by_size"))
    reasons += check_turn_limits(document.get("max_turns_by_size"))
    if others is not None:
        profiles = (others.get("profiles") or {}).get("profiles", {})
        from meta_harness.config import ai_models

        for pair in reviewers:
            profile, inner = ai_models.split(pair)
            if not pair.startswith(ai_models.PAIR) or "/" not in pair or ":" not in inner:
                reasons.append(f"reviewer {pair} is not harness:<profile>/<engine>:<model>")
            elif profile not in profiles:
                reasons.append(
                    f"reviewer {pair} names the profile {profile}, which does not exist. Pick a saved profile"
                )
    return reasons


def check_classifiers(config: AIRouterClassifierConfig) -> list[str]:
    """A newer gateway may list engines the worker's installed library cannot build."""
    reasons = []
    for classifier in (config, *config.fallbacks):
        if not classifier.engine or classifier.engine == "none":
            continue
        try:
            get_ai_provider_spec("classification", classifier.engine)
        except AiProviderConfigurationError as err:
            reasons.append(f"the classifiers: {err}. Pick an engine the worker supports.")
    return reasons


# Where a reason about the router belongs on the AI models page: the classifiers, or nowhere in particular.
AT_CLASSIFIER, AT_NONE = "classifier", ""


def tier_place(name: Any) -> str:
    """The place a reason about one coding tier belongs, as the AI models page names it (ai_models.places)."""
    return f"tier:{name}"


def tier_problems(document: dict[str, Any], others: dict[str, dict[str, Any]]) -> list[tuple[str, str]]:
    """What is wrong with the router section, each reason with the place it is about: a tier (tier_place), the
    classifiers (AT_CLASSIFIER) or the section as a whole (AT_NONE). The AI models page shows each reason at its
    place, so nothing reads a sentence's first words to find it."""
    try:
        config = load_router_config(json.dumps(document))
    except ValueError as err:
        return [(AT_NONE, f"the router configuration could not be read: {err}. Fix that and save again")]
    found = [(AT_CLASSIFIER, reason) for reason in (check_classifiers(config.classifier) if config.classifier else [])]
    if config.default_tier is None:
        found.append(
            (AT_NONE, "default_tier is required: the router needs a tier for a task the classifier cannot place")
        )
    profiles = (others.get("profiles") or {}).get("profiles", {})
    for tier in config.tiers:
        reasons = []
        thinking = getattr(tier.thinking, "value", tier.thinking)
        if thinking is not None and thinking not in THINKING_LEVELS:
            reasons.append(
                f"tier {tier.name}: thinking {thinking} is not allowed. Use one of {', '.join(sorted(THINKING_LEVELS))}"
            )
        if not tier.candidates:
            reasons.append(f"tier {tier.name} has no models: add at least one")
        for candidate in tier.candidates:
            label = f"{candidate.engine}:{candidate.model}"
            profile, slash, inner = candidate.model.partition("/")
            engine, colon, model = inner.partition(":")
            if candidate.engine != "harness" or not (slash and colon and profile and engine and model):
                reasons.append(f"tier {tier.name}: {label} is not harness:<profile>/<engine>:<model>")
            elif profile not in profiles:
                reasons.append(
                    f"tier {tier.name}: {label} names the profile {profile}, which does not exist. Pick a saved profile"
                )
            elif why := replaced_engine_reason(label, engine):
                reasons.append(f"tier {tier.name}: {why}")
        found += [(tier_place(tier.name), reason) for reason in reasons]
    return found


def check_tiers(document: dict[str, Any], others: dict[str, dict[str, Any]]) -> list[str]:
    return [reason for _, reason in tier_problems(document, others)]


def check_profiles(document: dict[str, Any], others: dict[str, dict[str, Any]]) -> list[str]:
    from meta_harness.config import ai_models
    from meta_harness.run_service.routing import profile_errors

    profiles = document.get("profiles")
    if not isinstance(profiles, dict) or not profiles:
        return ["profiles must be an object of at least one harness profile, by name"]
    reasons = []
    for name, profile in profiles.items():
        if not isinstance(profile, dict):
            reasons.append(f"{name}: a harness profile is an object")
            continue
        reasons += profile_errors(name, profile)
        unknown = [t for t in profile.get("tools") or [] if t not in KNOWN_TOOLS]
        if unknown:
            reasons.append(
                f"{name}: unknown tools {', '.join(unknown)}. Remove them, or use one of {', '.join(sorted(KNOWN_TOOLS))}"
            )
        named = profile.get("skills")
        if named is not None and not (isinstance(named, list) and all(isinstance(s, str) for s in named)):
            reasons.append(f"{name}: skills must be a list of skill names, or left out")
        elif named:
            known = (others.get("skills") or {}).get("skills", {})
            missing = [s for s in named if s not in known]
            if missing:
                reasons.append(f"{name}: no skill named {', '.join(missing)}; import it on the Skills page first")
            if "read" not in (profile.get("tools") or []):
                reasons.append(f"{name}: a profile with skills needs the read tool, which is how a run opens one")
    # A profile a tier or a job still names cannot go. They are the models document's where it exists, and
    # the tiers document's before it.
    models = others.get("ai_models") or {}
    tiers = models.get("router") or others.get("tiers") or {}
    for tier in tiers.get("tiers", []):
        for model in tier.get("models", []):
            on, bare = ai_models.split(model)
            name = on or bare.split("/", 1)[0]
            if name not in profiles:
                reasons.append(
                    f"tier {tier.get('name')} still uses the profile {name}. Change the tier first, then remove the profile"
                )
    for key, job in (models.get("jobs") or {}).items():
        name = str((job or {}).get("profile") or "")
        if name and name not in profiles:
            reasons.append(
                f"{key} still runs on the profile {name}. Change it under AI models first, then remove the profile"
            )
    return reasons


def check_repos(document: dict[str, Any], others: dict[str, dict[str, Any]]) -> list[str]:
    repos = document.get("repos")
    if not isinstance(repos, dict):
        return ["repos must be an object of repos, by owner/name"]
    reasons = []
    for name, spec in repos.items():
        if name.count("/") != 1 or not all(name.split("/")):
            reasons.append(f"{name}: a repo is owner/name")
        if not isinstance(spec, dict):
            reasons.append(f"{name}: a repo's entry is an object")
            continue
        if spec.get("tracker", "github") not in TRACKERS:
            reasons.append(f"{name}: tracker must be one of {', '.join(sorted(TRACKERS))}")
        checks = spec.get("default_checks", [])
        if not isinstance(checks, list) or not all(isinstance(c, str) and c for c in checks):
            reasons.append(f"{name}: default_checks must be a list of commands")
        if not isinstance(spec.get("deploy_check", ""), str):
            reasons.append(f"{name}: deploy_check must be the name of one check, or left out")
        # The settings of this repo alone: its File headers and its theme labels (planner/repos.py).
        from meta_harness.planner import repos as registry

        reasons += registry.own_problems(name, spec)
    return reasons


def _seed_advanced() -> dict[str, Any]:
    from meta_harness.config import advanced

    return advanced.seed()


def _check_advanced(document: dict[str, Any], others: dict[str, dict[str, Any]]) -> list[str]:
    from meta_harness.config import advanced

    return advanced.check(document, others)


def _seed_system_health() -> dict[str, Any]:
    from meta_harness.health import settings

    return settings.seed()


def _check_system_health(document: dict[str, Any], others: dict[str, dict[str, Any]]) -> list[str]:
    from meta_harness.health import settings

    return settings.check(document, others)


def _seed_models() -> dict[str, Any]:
    from meta_harness.config import ai_models

    return ai_models.seed()


def _check_models(document: dict[str, Any], others: dict[str, dict[str, Any]]) -> list[str]:
    from meta_harness.config import ai_models

    return [problem.says for problem in ai_models.check(document, others)]


def _seed_other_harnesses() -> dict[str, Any]:
    from meta_harness.costs import compare

    return compare.seed()


def _check_other_harnesses(document: dict[str, Any], others: dict[str, dict[str, Any]]) -> list[str]:
    from meta_harness.costs import compare

    return compare.check(document, others)


def _seed_machine_prices() -> dict[str, Any]:
    from meta_harness.costs import scale

    return scale.seed()


def _check_machine_prices(document: dict[str, Any], others: dict[str, dict[str, Any]]) -> list[str]:
    from meta_harness.costs import scale

    return scale.check(document, others)


def _seed_trust() -> dict[str, Any]:
    from meta_harness.config import trust

    return trust.seed()


def _check_trust(document: dict[str, Any], others: dict[str, dict[str, Any]]) -> list[str]:
    from meta_harness.config import trust

    return trust.check(document, others)


# The kinds in the order a goal runs, which is the order of the Configuration page's tabs and the order GET /v1/config
# reads them in. On a new deployment that read saves each kind's first version, and a first version may read only a
# kind before it (tests/config/test_kind_order.py). A kind with no tab sits beside its tab: Repositories after
# Issue trackers, and Router tiers just before AI models, whose first version reads it.
KINDS: dict[str, Kind] = {
    "trackers": Kind(
        "trackers",
        "Issue trackers",
        "Where goals find their issues.",
        tracker_registry.seed,
        tracker_registry.check,
    ),
    "repos": Kind(
        "repos",
        "Repositories",
        "The repositories goals may change.",
        seed_repos,
        check_repos,
    ),
    "planning": Kind(
        "planning",
        "Planning",
        "How the planner plans a goal and talks to you.",
        seed_planning,
        check_planning,
    ),
    "task_policy": Kind(
        "task_policy",
        "Task policy",
        "Limits on running tasks: how many at once, what they may spend, and who reviews them.",
        seed_task_policy,
        check_task_policy,
    ),
    "tiers": Kind(
        "tiers",
        "Router tiers",
        "Which profile and model a task runs on, by how hard it is.",
        seed_tiers,
        check_tiers,
    ),
    "ai_models": Kind(
        "ai_models",
        "AI models",
        "Every model Muxxy uses, by job, and the models it may use.",
        _seed_models,
        _check_models,
        "from the models each service was reading",
    ),
    "profiles": Kind(
        "profiles",
        "Harness profiles",
        "What an agent may use and how long it may run.",
        seed_profiles,
        check_profiles,
    ),
    "skills": Kind(
        "skills",
        "Skills",
        "Instructions an agent loads for a kind of work.",
        seed_skills,
        check_skills,
    ),
    "system_health": Kind(
        "system_health",
        "System health",
        "How Muxxy files and fixes its own defects, and what those fixes may spend.",
        _seed_system_health,
        _check_system_health,
    ),
    "trust": Kind(
        "trust",
        "Trust",
        "When a Muxxy dev's changes to Muxxy's own repo merge with no second person.",
        _seed_trust,
        _check_trust,
    ),
    "machine_prices": Kind(
        "machine_prices",
        "Machine prices",
        "The servers Muxxy can run on and what each costs per hour, for the Scale and cost page.",
        _seed_machine_prices,
        _check_machine_prices,
    ),
    "other_harnesses": Kind(
        "other_harnesses",
        "Other harnesses",
        "The coding harnesses the Costs page compares Muxxy with: the model each one runs and what its seats cost.",
        _seed_other_harnesses,
        _check_other_harnesses,
    ),
    "advanced": Kind(
        "advanced",
        "Advanced",
        "Spend limits and other settings a sysadmin tunes, each with its default.",
        _seed_advanced,
        _check_advanced,
        "from the task policy",
    ),
}
