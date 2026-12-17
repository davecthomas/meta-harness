"""The sysadmin's System health settings: the `system_health` configuration kind (docs/technical-design.md).

They say whether Muxxy suggests fixes for its own defects, where it files their issues, when a defect is high,
and at what level a sysadmin goal that fixes one works. The first version is config/system_health.json, with the
tracker fitted to the deployment (`seed`).

What the system already holds is not repeated here. A fix goes to the repo the deployment runs from (`own_repo`),
and spends what the task policy lets any goal spend (`max_goal_usd`, under its `budget_policy`). Its level is on
the scale every goal uses, and merging follows it as for any goal. `monthly_budget` stays: the hard cap on what
System health spends by itself (health/starting.py). The label of its issues is no setting: it is always LABEL,
which a goal that watches it reads. A stored document that still holds a key in REMOVED loads: the key is ignored,
and the console drops it on the next save.

`check` is the save's check: one reason for each bad value, naming the setting and what it may be. The planner
reads the settings with `current`, at startup and at each pass. A bad value whose default is safe (`suggestions`,
`file_issues`, `high.*`) falls back to it through fallback.py. Any other bad value could spend money, file onto the
wrong person or start the wrong work, so it turns System health off: nothing is filed or started. Both are logged
once and listed in Needs you. Neither stops the planner, which serves the page that fixes them, except a bad
`level`: it could merge work nobody chose to merge, so it stops the planner at startup, naming it (AGENTS.md). An
empty project or assignee keeps System health off too, until a sysadmin picks one, and so does a deployment whose
own repo is not registered.

`check_lists` asks the tracker, in the background after startup, for the issue types and people it lists. A name
it lacks turns System health off the same way. A list it cannot give is checked again at first use.
"""

import asyncio
import json
import logging
import re
import subprocess
import time
from dataclasses import dataclass
from functools import cache
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from meta_harness import fallback
from meta_harness.health import rules
from meta_harness.planner.store import AUTONOMY
from meta_harness.run_service.paths import REPO_ROOT
from meta_harness.trackers.base import ASSIGNEE, TrackerError

log = logging.getLogger("meta_harness.health")

KIND = "system_health"
PATH = REPO_ROOT / "config" / "system_health.json"
FILE_ISSUES = ("ask", "automatic")
AUTO_START = ("off", "high")
# The level a sysadmin goal works at, on the scale every goal uses: Chill, Standard, Assertive and YOLO. At full
# and yolo its pull requests merge by themselves (planner/store.py's MERGES_ITSELF), as any goal's do.
LEVELS = AUTONOMY
LEVEL_NAMES = {"ask": "Chill", "standard": "Standard", "full": "Assertive", "yolo": "YOLO"}
# Settings this kind no longer has, since the system holds them already: a document that names one still loads,
# and the key is ignored. The repo is the deployment's own, the budget the task policy's, and the level replaced
# autonomy and auto_merge.
# starts_per_day went first, and then the schedule: the slots kept for fix goals run them at all times, and a fix
# merges as soon as it is ready. The label went once it was fixed (LABEL).
REMOVED = frozenset(
    {"repo", "autonomy", "auto_merge", "goal_budget", "goal_budget_mode", "starts_per_day", "schedule", "label"}
)
# The label of each issue System health files, unless a sysadmin decides on its fix (store.labeled): a goal that
# watches it fixes them. The one place it is spelled: filing, the Health page's calls and the console read it here.
LABEL = "muxxy:system-health"
# The label System health's issues carried while it was a setting, as it shipped: filing still finds an open issue
# that holds a problem under it, and gives it LABEL.
OLD_LABEL = "muxxy-sysadmin-system-health"
# The most a month of System health may spend: a hard cap, as every spend limit is.
MAX_MONTHLY_USD = Decimal("1000")
LINES = ("per_day", "spread", "hours")
# The settings whose default does no harm: a bad one falls back. Every other bad one turns System health off.
SAFE = ("suggestions", "file_issues", *(f"high.{line}" for line in LINES))
# How long the check after startup waits for the tracker's lists before it leaves them to first use.
LIST_SECONDS = 20.0


# Where a sysadmin fixes a setting.
FIX = "Fix it under Configuration, System health"
# Where a sysadmin fixes them, for the Health card's button (problems.FIX_AT).
PLACE = f"config:{KIND}"
# The settings left empty until a sysadmin picks one, as a sentence names each.
PICKED = {"project": "a project", "issue_type": "an issue type", "assignee": "an assignee"}
# How a reason that already says what to do starts saying it, so FIX is not said after it as well.
REMEDIES = (". Pick ", ". Remove ", ". Fix ", ". Set ", ". Turn ", ". Register ", ". Run ")
# The name Needs you records Muxxy's own repo under while it keeps System health off: not a setting of this kind.
OWN_REPO = "own_repo"
# A remote's URL, https or ssh, and the owner/name at its end.
_REMOTE = re.compile(r"[:/]([^/:\s]+/[^/\s]+?)(?:\.git)?/*$")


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
# The sysadmin's own tracker account while no assignee is picked, by (tracker, project): the account, "" when no
# account matched, and when it was looked for. Written by match_assignee, read by current.
_MATCHED: dict[tuple[str, str], tuple[str, float]] = {}
# How long a search that matched no account stands before the tracker is asked again.
MATCH_SECONDS = 600.0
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
    # The account picked, or while none is picked the sysadmin's own, matched by email (match_assignee). Empty
    # while none is picked and none matched: filing and automatic start wait for it.
    assignee: str
    # The repo the deployment runs from, as the registry spells it (own_repo): where a fix goes, and where GitHub
    # issues are filed. Not a setting. Empty while it is not registered: filing and automatic start wait for it.
    repo: str
    lines: rules.Lines
    # The hard cap on what System health spends by itself in a month, read through starting.over_monthly_budget.
    monthly_budget: Decimal
    # The level a fix goal works at, one of LEVELS.
    level: str
    # False while a setting that is not safe to default is bad or unset: nothing is filed or started.
    enabled: bool = True
    # Why it is off, a reason for each setting, naming it; a bad one's says what fixes it.
    off_because: tuple[str, ...] = ()
    # The settings of PICKED that are still empty, which keep it off until a sysadmin picks one.
    unset: tuple[str, ...] = ()
    # The settings set to a value it cannot use, by name.
    wrong: tuple[str, ...] = ()
    # Why Muxxy's own repo keeps it off, saying what to do; empty when the registry holds it.
    repo_missing: str = ""
    # Whether the assignee is the sysadmin's matched account, with none picked.
    assignee_matched: bool = False


def told(health: Settings) -> dict[str, str]:
    """What a goal that fixes System health's issues tells its tracker: the project they are in, and who they are
    assigned to, since its owner, system, has no tracker account."""
    return {key: value for key, value in (("project", health.project), (ASSIGNEE, health.assignee)) if value}


def shipped() -> dict[str, Any]:
    """config/system_health.json as written."""
    return json.loads(PATH.read_text(encoding="utf-8"))


def seed() -> dict[str, Any]:
    """The kind's first version: the shipped file, fitted to this deployment so the save's check passes it. Its
    tracker when that tracker is set up, else the trackers' default; and the project, when the file names none, that
    tracker's default project, or none yet. A project left empty keeps System health off until it is set."""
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
    return {key: value for key, value in document.items() if key not in REMOVED}


@cache
def origin() -> str:
    """The repo the deployment runs from, as owner/name: its checkout's origin remote, which the VM clones Muxxy's
    code from (deploy/vm/boot.sh). Read once a process, since it changes only with a new checkout. "" when the
    checkout has no origin remote, or git cannot say."""
    try:
        found = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as err:
        log.warning("System health could not read the checkout's origin remote: %s", err, extra={"problem": "defect"})
        return ""
    match = _REMOTE.search(found.stdout.strip()) if found.returncode == 0 else None
    return match.group(1) if match else ""


def own_repo(repos: dict[str, Any] | None) -> tuple[str, str]:
    """Muxxy's own repo, where a fix goes: the repo the deployment runs from (origin), as the registry spells it,
    and "" with why it keeps System health off when the registry lacks it. repos: the repos document; None takes
    the name as the remote spells it."""
    name = origin()
    if not name:
        return "", (
            "Muxxy's own repo is not known: its checkout has no origin remote, so a fix has no repo to go to. Run "
            "Muxxy from a clone of its repo"
        )
    registered = (repos or {}).get("repos") if repos is not None else None
    if not isinstance(registered, dict):
        return name, ""
    spelled = next((given for given in registered if given.lower() == name.lower()), "")
    if spelled:
        return spelled, ""
    return (
        "",
        f"Muxxy's own repo {name} is not a registered repo, so a fix has no repo to go to. Register it under Repos",
    )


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
    trackers document to check against; a setting checked against one that is missing is not checked. A key in
    REMOVED is ignored."""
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
        "assignee",
        "high",
        "monthly_budget",
        "level",
        *REMOVED,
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
    if why := check_assignee(document, lambda value: True, "one person the tracker lists, on one line"):
        found["assignee"] = why[0]
    high = document.get("high", {})
    for line, what in (
        ("per_day", "how many times a day a defect is seen before it is high"),
        ("spread", "how many hours of a day it is seen in before it is high"),
        ("hours", "how many hours on end it goes on before it is high"),
    ):
        if not isinstance(high, dict) or not _whole(high.get(line, getattr(rules.Lines(), line)), 1):
            found[f"high.{line}"] = f"high.{line} must be a whole number above 0: {what}"
    monthly = _dollars(document.get("monthly_budget"))
    if monthly is None or monthly > MAX_MONTHLY_USD:
        found["monthly_budget"] = (
            f'monthly_budget must be an amount above 0 and at most {MAX_MONTHLY_USD}, such as "200.00": the most '
            "System health may spend by itself in a month"
        )
    level = document.get("level", "standard")
    if level not in LEVELS:
        named = ", ".join(f"{value} ({LEVEL_NAMES[value]})" for value in LEVELS)
        found["level"] = (
            f"level must be one of {named}, not {level!r}: the level a System health goal works at, as any goal's"
        )
    return found


def check(document: dict[str, Any], others: dict[str, dict[str, Any]] | None) -> list[str]:
    """The save's check: every reason the planner would refuse the settings, or fall back from one."""
    return list(problems(document, others).values())


def _others() -> dict[str, dict[str, Any]]:
    from meta_harness.config import store

    return {kind: store.current_document(kind) for kind in ("trackers", "repos")}


def _fell_back(name: str, value: Any, default: Any, rule: str) -> Any:
    """The default for a bad safe setting, logged and recorded the first time this process meets that value."""
    key = f"{KIND}.{name}"
    raw = json.dumps(value)
    if fallback.DEFAULTED.get(key, {}).get("value") == raw[:200]:
        return default
    # The place names the setting, so System health knows the problem is over once the setting is fixed.
    return fallback.defaulted(key, raw, default, rule, place=f"{PLACE}.{name}")


def _turned_off(name: str, value: Any, why: str) -> None:
    """Records a bad setting that turns System health off, logged and listed in Needs you the first time this
    process meets that value."""
    key = f"{KIND}.{name}"
    raw = json.dumps(value)[:200]
    if fallback.DEFAULTED.get(key, {}).get("value") == raw:
        return
    # The log call's template is kept, so the Health page's problem for it, and a dismissal of it, still apply.
    log.error("System health is off: %s. %s", *_said(why), extra={"problem": "setup", "fix_at": f"{PLACE}.{name}"})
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
    matched: str = "",
) -> Settings:
    """The settings from a document, never refused: a bad safe setting as its default (defaulted records it), and
    any other bad one, or a name the tracker's list lacks (listed), as System health off (off records it). A
    setting it turns off reads as the shipped value, which nothing uses while it is off. The repo is Muxxy's own,
    from others' repos document (own_repo); one the registry lacks turns System health off too. matched: the
    sysadmin's own tracker account, which is the assignee while the document picks none."""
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
        and not (name == "assignee" and matched)
        and (name not in ("project", "issue_type") or _takes_project(document))
    ]
    for name in unset:
        off(name, _value(document, name), _unset_why(name))
    repo, repo_missing = own_repo(others.get("repos"))
    if repo_missing:
        off(OWN_REPO, origin(), repo_missing)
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
        assignee=str(kept("assignee") or "") or ("" if "assignee" in stopping else matched),
        repo=repo,
        lines=lines,
        monthly_budget=Decimal(str(kept("monthly_budget"))),
        level=str(kept("level")),
        enabled=not stopping and not unset and not repo_missing,
        off_because=tuple(
            [
                *stopping.values(),
                *(_unset_why(name) for name in unset),
                *([repo_missing] if repo_missing else []),
            ]
        ),
        unset=tuple(unset),
        wrong=tuple(stopping),
        repo_missing=repo_missing,
        assignee_matched=bool(matched) and not document.get("assignee") and "assignee" not in stopping,
    )


def _unset_why(name: str) -> str:
    """Why an empty setting keeps System health off. The assignee's says what was tried first."""
    if name == "assignee":
        return "assignee is not set yet: no account on the tracker matches a sysadmin's email"
    return f"{name} is not set yet"


def _match_key(document: Any) -> tuple[str, str]:
    """What a matched account holds for: the document's tracker and project."""
    if not isinstance(document, dict):
        return "", ""
    return str(document.get("tracker") or ""), str(document.get("project") or "")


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
    matched = _MATCHED.get(_match_key(document), ("", 0.0))[0]
    settings = read(document, _others(), defaulted, off, listed, matched)
    # A setting fixed since it was recorded leaves Needs you.
    for key in set(before) - marked:
        fallback.DEFAULTED.pop(key, None)
    after = {k: v for k, v in fallback.DEFAULTED.items() if k.startswith(f"{KIND}.")}
    if after != before and _report is not None:
        try:
            _report()
        except Exception as err:  # noqa: BLE001 - the report is a notice; the next change sends it again
            log.warning("System health could not report its settings again: %s", err, extra={"problem": "outside"})
    return settings


def check_settings() -> None:
    """At startup: records each System health setting that fell back or turned System health off, for the
    planner's settings report. The planner starts, since it serves the page that fixes them, unless the level is
    bad: a level could merge work nobody chose to merge, so it stops the service, naming it (AGENTS.md).

    Raises:
        RuntimeError: The level is not one of LEVELS. The message names system_health.level and its rule.
    """
    try:
        health = current()
    except Exception as err:  # noqa: BLE001 - an unreadable configuration is reported; the planner still starts
        log.error(
            "System health's settings could not be read: %s. %s", err, FIX, extra={"problem": "setup", "fix_at": PLACE}
        )
        return
    if "level" in health.wrong:
        why = next((r for r in health.off_because if r.startswith("level ")), "level is bad")
        raise RuntimeError(f"{KIND}.level: {why}. {FIX}")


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
    if health.repo_missing:
        waits.append("Muxxy's own repo is registered")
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
                    extra={"problem": "setup", "fix_at": PLACE},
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
                    extra={"problem": "outside"},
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
        log.warning(
            "System health could not check the tracker's lists: %s", err, extra={"problem": "setup", "fix_at": PLACE}
        )


async def _account(adapter: Any, email: str, scope: dict[str, str]) -> str:
    """The tracker account with this email, as `assign` takes it: the adapter's own search when it has one
    (Jira's finds an address it hides), else the person `choices("assignee")` lists by that email."""
    search = getattr(adapter, "account_for", None)
    if search is not None:
        return str(await asyncio.wait_for(search(email, scope), LIST_SECONDS) or "")
    people = await asyncio.wait_for(adapter.choices("assignee", scope), LIST_SECONDS) or []
    wanted = email.lower()
    for person in people:
        value, label = str(person.get("value") or ""), str(person.get("label") or "")
        if value.lower() == wanted or f"({wanted})" in label.lower():
            return value
    return ""


async def match_assignee(trackers: Any, sysadmins: Callable[[], list[str]]) -> None:
    """While no assignee is picked, finds the sysadmin's own account on the tracker by email, so issues go to
    them with nothing to set. sysadmins: reads the sysadmins' emails, the first that has an account wins. A match
    stands until the tracker or project changes; no match is looked for again after MATCH_SECONDS. A tracker
    that cannot answer is asked again at the next pass. Never raises."""
    from meta_harness.config import store

    try:
        document = await asyncio.to_thread(store.current_document, KIND)
        if not isinstance(document, dict) or document.get("assignee"):
            return
        key = _match_key(document)
        account, at = _MATCHED.get(key, ("", 0.0))
        if account or (at and time.monotonic() - at < MATCH_SECONDS):
            return
        adapter = trackers.adapter(key[0]) if hasattr(trackers, "adapter") else None
        if adapter is None or not hasattr(adapter, "choices"):
            return
        repo, _ = own_repo(None)
        scope = {"project": key[1]} if key[1] else {"repo": repo}
        found = ""
        for email in await asyncio.to_thread(sysadmins):
            found = await _account(adapter, email, scope)
            if found:
                break
        _MATCHED[key] = (found, time.monotonic())
        await asyncio.to_thread(current)
    except Exception as err:  # noqa: BLE001 - the match is a convenience; the next pass looks again
        log.warning(
            "System health could not look for the sysadmin's tracker account, so it looks again at its next "
            "pass: %s: %s",
            type(err).__name__,
            err,
            extra={"problem": "work"},
        )
