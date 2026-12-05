"""The sysadmin's System health settings: the `system_health` configuration kind (docs/specs/system-health.md).

They say whether Muxxy suggests fixes for its own defects, where it files their issues, when a defect is high,
and what a sysadmin goal that fixes one may spend and do. The first version is config/system_health.json, with
the tracker and repo fitted to the deployment (`seed`).

`check` is the save's check: one reason for each bad value, naming the setting and what it may be. The planner
reads the settings with `current`, at startup and at each pass. A bad value whose default is safe (`suggestions`,
`file_issues`, `high.*`) falls back to it through fallback.py. Any other bad value could spend money, file onto the
wrong person or start the wrong work, so it turns System health off: nothing is filed or started. Both are logged
once and listed in Needs you. Neither stops the planner, which serves the page that fixes them. An empty project,
repo or assignee keeps System health off too, until a sysadmin picks one.

`check_lists` asks the tracker, in the background after startup, for the issue types and people it lists. A name
it lacks turns System health off the same way. A list it cannot give is checked again at first use.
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
from meta_harness.trackers.base import TrackerError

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
# The settings whose default does no harm: a bad one falls back. Every other bad one turns System health off.
SAFE = ("suggestions", "file_issues", *(f"high.{line}" for line in LINES))
# How long the check after startup waits for the tracker's lists before it leaves them to first use.
LIST_SECONDS = 20.0


# Where a sysadmin fixes a setting.
FIX = "Fix it under Configuration, System health"
# The settings left empty until a sysadmin picks one, as a sentence names each.
PICKED = {"project": "a project", "issue_type": "an issue type", "repo": "a repo", "assignee": "an assignee"}
# How a reason that already says what to do starts saying it, so FIX is not said after it as well.
REMEDIES = (". Pick ", ". Remove ", ". Fix ", ". Set ", ". Turn ")


def split_remedy(why: str) -> tuple[str, str]:
    """The reason, and the remedy its last sentence gives: "" when its last sentence gives none. A remedy is only
    ever its last sentence, so nothing before it is cut."""
    at = max(why.rfind(start) for start in REMEDIES)
    if at < 0 or ". " in why[at + 2 :]:
        return why, ""
    return why[:at], why[at + 2 :]


def remedied(why: str) -> str:
    """The reason with one remedy: its own when it says what to do, else where a sysadmin fixes the setting."""
    reason, remedy = split_remedy(why)
    return f"{reason}. {remedy or FIX}"


def off_saying(reasons: tuple[str, ...] | list[str]) -> str:
    """Why System health is off, each reason with its one remedy: what a refusal or an error names."""
    return "; ".join(remedied(why) for why in reasons) or remedied("a setting is bad")


# What the tracker's lists turned off, by setting, as the name checked and why: written by check_lists, read by
# current while the setting still holds that name.
_LISTED: dict[str, tuple[str, str]] = {}
# Sends this process's settings report again (fallback.checked), so Needs you follows a change; None until installed.
_report: Callable[[], object] | None = None


def install_report(report: Callable[[], object]) -> None:
    """How the planner sends its `settings_checked` report again when what System health turned off changes."""
    global _report
    _report = report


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
    # False while a setting that is not safe to default is bad or unset: nothing is filed or started.
    enabled: bool = True
    # Why it is off, a reason for each setting, naming it; a bad one's says what fixes it.
    off_because: tuple[str, ...] = ()
    # The settings of PICKED that are still empty, which keep it off until a sysadmin picks one.
    unset: tuple[str, ...] = ()
    # The settings set to a value it cannot use, by name.
    wrong: tuple[str, ...] = ()


def shipped() -> dict[str, Any]:
    """config/system_health.json as written."""
    return json.loads(PATH.read_text(encoding="utf-8"))


def seed() -> dict[str, Any]:
    """The kind's first version: the shipped file, fitted to this deployment so the save's check passes it. Its
    tracker when that tracker is set up, else the trackers' default; the project, when the file names none, that
    tracker's default project, or none yet; its repo when the registry holds it, else none yet; and its goal budget
    at most the task policy's max_goal_usd. A project or repo left empty keeps System health off until it is set."""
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
    ceiling = _goal_ceiling(store.settled_document("task_policy"))
    budget = _dollars(document.get("goal_budget"))
    if budget is None or budget > ceiling:
        document["goal_budget"] = f"{ceiling:.2f}"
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
    title = spec.title if spec else str(tracker)
    if not takes_project:
        if project:
            found["project"] = f"project must be empty for {title}, which has no projects"
    elif not isinstance(project, str):
        found["project"] = f"project is one of the {title} projects Muxxy works in, or empty until you pick one"
    elif project and listed and project not in listed:
        found["project"] = (
            f"project {project} is not one of the {title} projects Muxxy works in ({', '.join(listed)}). Pick "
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
    issue_type = document.get("issue_type", "")
    if (
        not isinstance(issue_type, str)
        or issue_type != issue_type.strip()
        or "\n" in issue_type
        or len(issue_type) > 255
    ):
        found["issue_type"] = (
            "issue_type is the name of one of the project's issue types, such as Bug, or empty until you pick one"
        )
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


def _turned_off(name: str, value: Any, why: str) -> None:
    """Records a bad setting that turns System health off, logged and listed in Needs you the first time this
    process meets that value."""
    key = f"{KIND}.{name}"
    raw = json.dumps(value)[:200]
    if fallback.DEFAULTED.get(key, {}).get("value") == raw:
        return
    # The log call's template is kept, so the Health page's problem for it, and a dismissal of it, still apply.
    log.error("System health is off: %s. %s", *_said(why), extra={"problem": "setup"})
    fallback.DEFAULTED[key] = {"setting": key, "value": raw, "default": "System health off", "fix": remedied(why)}


def _said(why: str) -> tuple[str, str]:
    reason, remedy = split_remedy(why)
    return reason, remedy or FIX


def _value(document: dict[str, Any], name: str) -> Any:
    if name.startswith("high."):
        high = document.get("high")
        return high.get(name[5:]) if isinstance(high, dict) else high
    return document.get(name)


def read(
    document: dict[str, Any],
    others: dict[str, dict[str, Any]],
    defaulted: Callable[..., Any] = _fell_back,
    off: Callable[[str, Any, str], None] = _turned_off,
    listed: dict[str, str] | None = None,
) -> Settings:
    """The settings from a document, never refused: a bad safe setting as its default (defaulted records it), and
    any other bad one, or a name the tracker's list lacks (listed), as System health off (off records it). A
    setting it turns off reads as the shipped value, which nothing uses while it is off."""
    found = problems(document, others)
    if not isinstance(document, dict):
        document = {}
    found.pop("document", None)
    shipped_values = shipped()
    stopping = {name: why for name, why in found.items() if name not in SAFE and not name.startswith("?")}
    for name, why in (listed or {}).items():
        stopping.setdefault(name, why)
    for name, why in stopping.items():
        off(name, _value(document, name), why)
    unset = [
        name
        for name in PICKED
        if name not in stopping
        and not document.get(name)
        and (name not in ("project", "issue_type") or _takes_project(document))
    ]
    for name in unset:
        off(name, _value(document, name), f"{name} is not set yet")
    default = rules.Lines()

    def value(name: str, given: Any, otherwise: Any, rule: str) -> Any:
        return defaulted(name, given, otherwise, rule) if name in found else given

    def kept(name: str) -> Any:
        return shipped_values.get(name) if name in stopping else document.get(name, shipped_values.get(name))

    given_high = document.get("high")
    high: dict[str, Any] = given_high if isinstance(given_high, dict) else {}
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
        auto_start=kept("auto_start"),
        tracker=str(kept("tracker") or ""),
        project=str(kept("project") or ""),
        issue_type=str(kept("issue_type") or ""),
        label=str(kept("label") or ""),
        assignee=str(kept("assignee") or ""),
        repo=str(kept("repo") or ""),
        lines=lines,
        goal_budget=Decimal(str(kept("goal_budget"))),
        goal_budget_mode=str(kept("goal_budget_mode") or "block"),
        monthly_budget=Decimal(str(kept("monthly_budget"))),
        starts_per_day=kept("starts_per_day"),
        autonomy=kept("autonomy"),
        auto_merge=kept("auto_merge"),
        enabled=not stopping and not unset,
        off_because=tuple([*stopping.values(), *(f"{name} is not set yet" for name in unset)]),
        unset=tuple(unset),
        wrong=tuple(stopping),
    )


def _takes_project(document: dict[str, Any]) -> bool:
    """Whether the document's tracker names a project for its issues (Jira does)."""
    from meta_harness.trackers import registry

    spec = registry.spec(str(document.get("tracker") or ""))
    return bool(spec) and any(s.name == "project" for s in spec.goal_settings)


def current() -> Settings:
    """The settings in use: the active version where services read the database, else the deployment's file.
    Never raises for a bad setting: it turns System health off. Needs you follows what it turned off."""
    from meta_harness.config import store

    before = {k: v for k, v in fallback.DEFAULTED.items() if k.startswith(f"{KIND}.")}
    marked: set[str] = set()

    def defaulted(name: str, value: Any, default: Any, rule: str) -> Any:
        marked.add(f"{KIND}.{name}")
        return _fell_back(name, value, default, rule)

    def off(name: str, value: Any, why: str) -> None:
        marked.add(f"{KIND}.{name}")
        _turned_off(name, value, why)

    document = store.current_document(KIND)
    listed = {
        name: why
        for name, (given, why) in _LISTED.items()
        if isinstance(document, dict) and document.get(name) == given
    }
    settings = read(document, _others(), defaulted, off, listed)
    # A setting fixed since it was recorded leaves Needs you.
    for key in set(before) - marked:
        fallback.DEFAULTED.pop(key, None)
    after = {k: v for k, v in fallback.DEFAULTED.items() if k.startswith(f"{KIND}.")}
    if after != before and _report is not None:
        try:
            _report()
        except Exception as err:  # noqa: BLE001 - the report is a notice; the next change sends it again
            log.warning("System health could not report its settings again: %s", err, extra={"problem": "setup"})
    return settings


def check_settings() -> None:
    """At startup: records each System health setting that fell back or turned System health off, for the
    planner's settings report. Never raises: the planner starts, since it serves the page that fixes them."""
    try:
        current()
    except Exception as err:  # noqa: BLE001 - an unreadable configuration is reported; the planner still starts
        log.error("System health's settings could not be read: %s. %s", err, FIX, extra={"problem": "setup"})


def stopped(health: Settings) -> str:
    """Why System health files and starts nothing, as one short sentence for a page that offers a button to the
    settings beside it: what to set and which settings to fix, by name, with no remedy of its own. Needs you holds
    each reason in full. Empty while it is on."""
    if health.enabled:
        return ""
    unset = [PICKED[name] for name in health.unset if name in PICKED]
    waits = []
    if unset:
        named = unset[0] if len(unset) == 1 else f"{', '.join(unset[:-1])} and {unset[-1]}"
        waits.append(f"{named} {'is' if len(unset) == 1 else 'are'} set")
    if len(health.wrong) == 1:
        waits.append(f"the {health.wrong[0]} setting is fixed")
    elif health.wrong:
        waits.append(f"{len(health.wrong)} settings are fixed: {', '.join(health.wrong)}")
    return f"Muxxy files no issues until {' and '.join(waits) or 'its settings are fixed'}."


async def check_lists(trackers: Any, settings: Settings | None = None) -> None:
    """After startup: checks the issue type and the assignee against what the tracker lists for the project, both
    lists read at once. A name the list lacks turns System health off. A list the tracker cannot give, or one it
    keeps empty, checks nothing: the name is checked again when it is used. Never raises."""
    try:
        settings = settings or current()
        adapter = trackers.adapter(settings.tracker) if hasattr(trackers, "adapter") else None
        choices = getattr(adapter, "choices", None)
        if choices is None:
            return
        scope = {"project": settings.project} if settings.project else {"repo": settings.repo}
        asked = [
            (name, given)
            for name, given in (("issue_type", settings.issue_type), ("assignee", settings.assignee))
            if given
        ]
        answers = await asyncio.gather(
            *(asyncio.wait_for(choices(name, scope), LIST_SECONDS) for name, _ in asked), return_exceptions=True
        )
        where = settings.project or settings.repo or settings.tracker
        lacking: dict[str, tuple[str, str]] = {}
        for (name, given), found in zip(asked, answers, strict=True):
            if isinstance(found, TrackerError) and not found.retryable:
                # The tracker refused the question, as for a project it does not have: a setting to fix.
                log.warning(
                    "System health's %s %r could not be checked against %s's list, so it is checked when it is "
                    "first used: %s",
                    name,
                    given,
                    settings.tracker,
                    found,
                    extra={"problem": "setup"},
                )
                continue
            if isinstance(found, BaseException):
                # A timeout, a 5xx or a network error: the tracker's outage, which the health rules sort.
                log.warning(
                    "System health could not read %s's list for its %s, so it is checked when it is first used: %s: %s",
                    settings.tracker,
                    name,
                    type(found).__name__,
                    found,
                )
                continue
            values = {str(choice.get("value")) for choice in found or []}
            if values and given not in values:
                lacking[name] = (given, f"{name} {given} is not one {where} lists. Pick one from the list")
        _LISTED.clear()
        _LISTED.update(lacking)
        # current() reads the database and may send a report: off the event loop, so no request waits on it.
        await asyncio.to_thread(current)
    except Exception as err:  # noqa: BLE001 - the check is a notice; the names are checked again at first use
        log.warning("System health could not check the tracker's lists: %s", err, extra={"problem": "setup"})
