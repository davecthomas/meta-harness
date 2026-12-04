"""The sysadmin's System health settings: the `system_health` configuration kind (docs/specs/system-health.md).

They say whether Muxxy suggests fixes for its own defects, where it files their issues, when a defect is high,
and what a sysadmin goal that fixes one may spend and do. The first version is config/system_health.json, with
the tracker and repo fitted to the deployment (`seed`).

`check` is the save's check: one reason for each bad value, naming the setting and what it may be. The planner
reads the settings with `current` and checks them at startup. A bad value whose default is safe (`suggestions`,
`file_issues`, `high.*`) falls back to it through fallback.py, so the planner logs it and Needs you lists it. Any
other bad value could spend money, file onto the wrong person or start the wrong work, so it stops the planner,
naming the setting. `check_lists` asks the tracker at startup for the issue types and people it lists: a name it
lacks stops the planner too, and a list it cannot give is checked again at first use.
"""

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from meta_harness import fallback
from meta_harness.health import rules
from meta_harness.run_service.paths import REPO_ROOT

log = logging.getLogger("meta_harness.health")

KIND = "system_health"
PATH = REPO_ROOT / "config" / "system_health.json"
FILE_ISSUES = ("ask", "automatic")
AUTO_START = ("off", "high")
# What a sysadmin goal may do without asking. full and yolo would let it approve its own plan or merge unread.
AUTONOMY = ("ask", "standard")
# A goal's budget stops its spending: the planner refuses a goal whose budget only warns (planner/store.py).
BUDGET_MODES = ("block",)
SHIPPED_LABEL = "muxxy-sysadmin-system-health"
# The most a month of System health may spend: a hard cap, as every spend limit is.
MAX_MONTHLY_USD = Decimal("1000")
LINES = ("per_day", "spread", "hours")
# The settings whose default does no harm: a bad one falls back. Every other bad one stops the planner.
SAFE = ("suggestions", "file_issues", *(f"high.{line}" for line in LINES))
# How long startup waits for the tracker to list issue types or people before it leaves them to first use.
LIST_SECONDS = 20.0


class SettingsError(RuntimeError):
    """A System health setting that stops the planner. `reasons` names each one and what it may be."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__(
            "the System health settings cannot be used: "
            + "; ".join(reasons)
            + ". Fix them under Configuration, System health, then restart the planner"
        )
        self.reasons = reasons


@dataclass(frozen=True)
class Settings:
    """The System health settings as the planner uses them."""

    suggestions: bool
    file_issues: str
    auto_start: str
    tracker: str
    project: str
    issue_type: str
    label: str
    # Empty until a sysadmin picks their own tracker account: filing and automatic start wait for it.
    assignee: str
    # Empty while the registry has no repo to pick: filing and automatic start wait for it.
    repo: str
    lines: rules.Lines
    goal_budget: Decimal
    goal_budget_mode: str
    monthly_budget: Decimal
    starts_per_day: int
    autonomy: str
    auto_merge: bool


def shipped() -> dict[str, Any]:
    """config/system_health.json as written."""
    return json.loads(PATH.read_text(encoding="utf-8"))


def seed() -> dict[str, Any]:
    """The kind's first version: the shipped file, fitted to this deployment. Its tracker when that tracker is set
    up, else the trackers' default; the project, when the file names none, that tracker's default project; and its
    repo when the registry holds it, else none yet."""
    from meta_harness.config import store
    from meta_harness.trackers import registry

    document = shipped()
    trackers = store.settled_document("trackers")
    set_up = trackers.get("trackers") or {}
    if document.get("tracker") not in set_up:
        document["tracker"] = str(trackers.get("default") or registry.OWN.scheme) if set_up else registry.OWN.scheme
        document["project"] = ""
    spec = registry.spec(document["tracker"])
    if not document.get("project") and spec:
        document["project"] = spec.goal_defaults(set_up.get(document["tracker"])).get("project", "")
    registered = (store.settled_document("repos").get("repos") or {}).keys()
    wanted = str(document.get("repo") or "").lower()
    document["repo"] = next((name for name in registered if name.lower() == wanted), "")
    return document


def _whole(value: Any, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _dollars(value: Any) -> Decimal | None:
    """An amount above 0, from a string or a number; None for anything else."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount > 0 else None


def _goal_ceiling(task_policy: dict[str, Any]) -> Decimal:
    """The most one goal may spend: the task policy's max_goal_usd, else the default ceiling."""
    from meta_harness.config.kinds import GOAL_SPEND_CEILING_USD, MAX_GOAL_USD

    named = _dollars(task_policy.get("max_goal_usd"))
    return named if named is not None and named <= MAX_GOAL_USD else GOAL_SPEND_CEILING_USD


def _tracker_problems(document: dict[str, Any], trackers: dict[str, Any]) -> dict[str, str]:
    from meta_harness.trackers import registry

    found: dict[str, str] = {}
    set_up = trackers.get("trackers") or {}
    allowed = [*sorted(set_up), registry.OWN.scheme]
    tracker = document.get("tracker")
    if tracker not in allowed:
        found["tracker"] = (
            f"tracker must be one of the issue trackers set up ({', '.join(allowed)}), not {tracker!r}. Pick one, "
            "or set it up under Issue trackers first"
        )
        return found
    spec = registry.spec(str(tracker))
    takes_project = bool(spec) and any(s.name == "project" for s in spec.goal_settings)
    project = document.get("project", "")
    site = set_up.get(tracker) or {}
    listed = sorted(site.get("projects") or {}) if isinstance(site.get("projects"), dict) else []
    if not takes_project:
        if project:
            found["project"] = f"project must be empty for {spec.title if spec else tracker}, which has no projects"
    elif not isinstance(project, str) or not project:
        found["project"] = f"project is required for {spec.title}: pick one of {', '.join(listed) or 'its projects'}"
    elif listed and project not in listed:
        found["project"] = (
            f"project {project} is not one of the {spec.title} projects Muxxy works in ({', '.join(listed)}). Pick "
            "one of those, or add it under Issue trackers"
        )
    return found


def problems(document: dict[str, Any], others: dict[str, dict[str, Any]] | None = None) -> dict[str, str]:
    """Each bad setting by its name (`high.per_day` for a line), with why and what it may be. others: the
    trackers, repos and task policy documents to check against; a setting checked against one that is missing
    is not checked."""
    from meta_harness.trackers.base import check_assignee

    others = others or {}
    if not isinstance(document, dict):
        return {"document": "the System health settings must be an object of settings"}
    found: dict[str, str] = {}
    known = {
        "suggestions",
        "file_issues",
        "auto_start",
        "tracker",
        "project",
        "issue_type",
        "label",
        "assignee",
        "repo",
        "high",
        "goal_budget",
        "goal_budget_mode",
        "monthly_budget",
        "starts_per_day",
        "autonomy",
        "auto_merge",
    }
    for key in document:
        if key not in known:
            found[f"?{key}"] = f"{key} is not a System health setting. Remove it"
    if not isinstance(document.get("suggestions", True), bool):
        found["suggestions"] = "suggestions must be true or false: whether Muxxy suggests fixes for its own defects"
    if document.get("file_issues", "ask") not in FILE_ISSUES:
        found["file_issues"] = (
            f"file_issues must be one of {', '.join(FILE_ISSUES)}: whether filing an issue waits for you"
        )
    if document.get("auto_start", "off") not in AUTO_START:
        found["auto_start"] = (
            f"auto_start must be one of {', '.join(AUTO_START)}: off waits for you to start each fix, high starts one "
            "for each high defect"
        )
    if "trackers" in others:
        found.update(_tracker_problems(document, others["trackers"]))
    issue_type = document.get("issue_type")
    if not isinstance(issue_type, str) or not issue_type.strip() or "\n" in issue_type or len(issue_type) > 255:
        found["issue_type"] = "issue_type is the name of one of the project's issue types, such as Bug"
    label = document.get("label")
    if not isinstance(label, str) or not label or len(label) > 50 or re.search(r"[\s,]", label):
        found["label"] = (
            "label is the one label each System health issue gets: up to 50 characters with no space or comma, "
            f"such as {SHIPPED_LABEL}"
        )
    if why := check_assignee(document, lambda value: True, "one person the tracker lists, on one line"):
        found["assignee"] = why[0]
    repo = document.get("repo", "")
    registered = (others.get("repos") or {}).get("repos")
    if not isinstance(repo, str):
        found["repo"] = "repo is one of the registered repos, as owner/name"
    elif repo and isinstance(registered, dict) and repo not in registered:
        names = ", ".join(sorted(registered)) or "none yet"
        found["repo"] = f"repo {repo} is not a registered repo ({names}). Pick one, or register it under Repos first"
    high = document.get("high", {})
    for line, what in (
        ("per_day", "how many times a day a defect is seen before it is high"),
        ("spread", "how many hours of a day it is seen in before it is high"),
        ("hours", "how many hours on end it goes on before it is high"),
    ):
        if not isinstance(high, dict) or not _whole(high.get(line, getattr(rules.Lines(), line)), 1):
            found[f"high.{line}"] = f"high.{line} must be a whole number above 0: {what}"
    ceiling = _goal_ceiling(others.get("task_policy") or {})
    budget = _dollars(document.get("goal_budget"))
    if budget is None or budget > ceiling:
        found["goal_budget"] = (
            f'goal_budget must be an amount above 0 and at most {ceiling:.2f}, such as "25.00". It is the most one '
            "System health goal may spend, and the task policy's max_goal_usd caps it"
        )
    mode = document.get("goal_budget_mode", "block")
    if mode not in BUDGET_MODES:
        found["goal_budget_mode"] = (
            f"goal_budget_mode must be block, not {mode!r}: a goal's budget stops its spending, and the planner "
            "refuses a goal whose budget only warns"
        )
    monthly = _dollars(document.get("monthly_budget"))
    if monthly is None or monthly > MAX_MONTHLY_USD:
        found["monthly_budget"] = (
            f'monthly_budget must be an amount above 0 and at most {MAX_MONTHLY_USD}, such as "200.00": the most '
            "System health goals may spend in a month"
        )
    if not _whole(document.get("starts_per_day"), 0):
        found["starts_per_day"] = (
            "starts_per_day must be a whole number, 0 or more: how many fixes may start on their own in a day"
        )
    autonomy = document.get("autonomy")
    if autonomy not in AUTONOMY:
        found["autonomy"] = (
            f"autonomy must be ask or standard, not {autonomy!r}: full and yolo would let a System health goal "
            "approve its own plan"
        )
    if not isinstance(document.get("auto_merge"), bool):
        found["auto_merge"] = (
            "auto_merge must be true or false: whether a System health goal's pull request merges on its own"
        )
    return found


def check(document: dict[str, Any], others: dict[str, dict[str, Any]] | None) -> list[str]:
    """The save's check: every reason the planner would refuse the settings, or fall back from one."""
    return list(problems(document, others).values())


def _others() -> dict[str, dict[str, Any]]:
    from meta_harness.config import store

    return {kind: store.current_document(kind) for kind in ("trackers", "repos", "task_policy")}


def _fell_back(name: str, value: Any, default: Any, rule: str) -> Any:
    """The default for a bad safe setting, logged and recorded the first time this process meets that value."""
    key = f"{KIND}.{name}"
    raw = json.dumps(value)
    if fallback.DEFAULTED.get(key, {}).get("value") == raw[:200]:
        return default
    return fallback.defaulted(key, raw, default, rule)


def read(
    document: dict[str, Any], others: dict[str, dict[str, Any]], defaulted: Callable[..., Any] = _fell_back
) -> Settings:
    """The settings from a document: a bad safe setting as its default (defaulted records it).

    Raises:
        SettingsError: A setting whose default is not safe is bad. It names each one.
    """
    found = problems(document, others)
    stopping = [why for name, why in found.items() if name not in SAFE and not name.startswith("?")]
    if stopping:
        raise SettingsError(stopping)
    default = rules.Lines()

    def value(name: str, given: Any, otherwise: Any, rule: str) -> Any:
        return defaulted(name, given, otherwise, rule) if name in found else given

    high = document.get("high") if isinstance(document.get("high"), dict) else {}
    lines = rules.Lines(
        **{
            line: value(
                f"high.{line}", high.get(line, getattr(default, line)), getattr(default, line), "a whole number above 0"
            )
            for line in LINES
        }
    )
    return Settings(
        suggestions=value("suggestions", document.get("suggestions", True), True, "true or false"),
        file_issues=value("file_issues", document.get("file_issues", "ask"), "ask", " or ".join(FILE_ISSUES)),
        auto_start=document.get("auto_start", "off"),
        tracker=document["tracker"],
        project=str(document.get("project") or ""),
        issue_type=document["issue_type"],
        label=document["label"],
        assignee=str(document.get("assignee") or ""),
        repo=str(document.get("repo") or ""),
        lines=lines,
        goal_budget=Decimal(str(document["goal_budget"])),
        goal_budget_mode=document.get("goal_budget_mode", "block"),
        monthly_budget=Decimal(str(document["monthly_budget"])),
        starts_per_day=document["starts_per_day"],
        autonomy=document["autonomy"],
        auto_merge=document["auto_merge"],
    )


def current() -> Settings:
    """The settings in use: the active version where services read the database, else the deployment's file.

    Raises:
        SettingsError: A setting whose default is not safe is bad.
    """
    from meta_harness.config import store

    return read(store.current_document(KIND), _others())


def check_settings() -> None:
    """Stops the planner at startup on a setting whose default is not safe, and records each that fell back.

    Raises:
        SettingsError: Naming each such setting.
    """
    current()


async def check_lists(trackers: Any, settings: Settings | None = None) -> None:
    """Checks the issue type and the assignee against what the tracker lists for the project, at startup. A list
    the tracker cannot give, or one it keeps empty, checks nothing: the name is checked again when it is used.

    Raises:
        SettingsError: The tracker lists the setting and the name is not in the list.
    """
    settings = settings or current()
    adapter = trackers.adapter(settings.tracker) if hasattr(trackers, "adapter") else None
    choices = getattr(adapter, "choices", None)
    if choices is None:
        return
    scope = {"project": settings.project} if settings.project else {"repo": settings.repo}
    stopping = []
    for name, given in (("issue_type", settings.issue_type), ("assignee", settings.assignee)):
        if not given:
            continue
        try:
            found = await asyncio.wait_for(choices(name, scope), LIST_SECONDS)
        except Exception as err:  # noqa: BLE001 - an unread list is checked at first use; the planner starts
            log.warning(
                "System health's %s %r could not be checked against %s's list, so it is checked when it is first "
                "used: %s: %s",
                name,
                given,
                settings.tracker,
                type(err).__name__,
                err,
                extra={"problem": "setup"},
            )
            continue
        values = {str(choice.get("value")) for choice in found or []}
        if values and given not in values:
            where = settings.project or settings.repo or settings.tracker
            stopping.append(f"{name} {given} is not one {where} lists. Pick one from the list")
    if stopping:
        raise SettingsError(stopping)
