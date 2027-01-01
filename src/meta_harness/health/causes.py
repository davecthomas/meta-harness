"""What a setup or outage problem is about, so the Health page shows one card for each cause.

A problem is one log line in one file (problems.signature), and many lines log one cause: on 2026-12-10 the GitHub
App's missing access to Actions was five cards, and Muxxy's event record not answering was three. A cause is read
from what the problem's record carried: the place its setting is fixed (problems.FIX_AT, which names a missing
permission of the GitHub App), or the system that did not answer (outside.classify). A problem with neither is its
own cause and keeps its own card.

Code writes a cause's title and its remedy. A model writes no summary for it (store.summarized).
"""

from dataclasses import dataclass
from typing import Any

from meta_harness import display, outside
from meta_harness.health import rules
from meta_harness.health.destination import APP, CONFIG, ENVIRONMENT

# Each permission of the GitHub App as its settings page names it. One the list lacks is said by its own name.
PERMISSIONS = {
    "actions": "Actions",
    "administration": "Administration",
    "checks": "Checks",
    "contents": "Contents",
    "issues": "Issues",
    "metadata": "Metadata",
    "pull_requests": "Pull requests",
    "secret_scanning_alerts": "Secret scanning alerts",
    "security_events": "Code scanning alerts",
    "statuses": "Commit statuses",
    "vulnerability_alerts": "Dependabot alerts",
    "workflows": "Workflows",
}
# Each level of a permission as the App's settings page names it.
LEVELS = {"read": "Read-only", "write": "Read and write"}
# Each configuration kind as the console's Configuration page names its tab.
SETTINGS = {
    "ai_models": "AI models",
    "tiers": "AI models",
    "profiles": "Harness profiles",
    "repos": "Repos",
    "trackers": "Issue trackers",
    "skills": "Skills",
    "planning": "Planning",
    "task_policy": "Task policy",
    "system_health": "System health",
    "other_harnesses": "Other harnesses",
}
# The states a problem shares a card in: one that is filed or being fixed has an issue and a goal of its own.
SHARED = (rules.SEEN, rules.DISMISSED)


@dataclass(frozen=True)
class Cause:
    """What a problem is about. key: the same for every problem with this cause. title: what is wrong, as the
    card's heading. remedy: what the sysadmin does about it, or what Muxxy waits for."""

    key: str
    title: str
    remedy: str


def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def grants(place: str) -> dict[str, str]:
    """The permissions a GitHub App place names, each with its level: {} for a place that names none."""
    _, _, named = place.partition(":")
    found = dict(part.split("=", 1) for part in named.split(",") if "=" in part)
    return {name: level for name, level in found.items() if level in LEVELS}


def _permission(name: str) -> str:
    return PERMISSIONS.get(name) or name.replace("_", " ").capitalize()


def _app(wanted: dict[str, str]) -> Cause:
    if not wanted:
        return Cause(
            APP,
            "The GitHub App lacks a permission or a repo",
            "Grant what the message names on the GitHub App's page, then accept it on its installation.",
        )
    # Every permission is asked for with the metadata one, which every App has: it is not what is missing.
    names = sorted(name for name in wanted if name != "metadata" or len(wanted) == 1)
    asked = _listed([f'"{_permission(name)}: {LEVELS[wanted[name]]}"' for name in names])
    return Cause(
        f"{APP}:{','.join(names)}",
        f"The GitHub App has no access to {_listed([_permission(name) for name in names])}",
        f"Grant the GitHub App {asked} on its permissions page, then accept the new permissions on its installation.",
    )


def _setting(place: str, wanted: dict[str, str] | None = None) -> Cause | None:
    """The cause of a setup problem, from where it is fixed. wanted: the App's permissions to ask for, when a card
    holds several problems that asked for different levels."""
    if place == APP or place.startswith(f"{APP}:"):
        return _app(wanted if wanted is not None else grants(place))
    if place.startswith(CONFIG):
        kind = place[len(CONFIG) :].split(".", 1)[0]
        name = SETTINGS.get(kind) or kind.replace("_", " ").capitalize()
        return Cause(
            place,
            f"A setting under Configuration, {name} is wrong or missing",
            f"Fix what the message names under Configuration, {name}.",
        )
    if place.startswith(ENVIRONMENT):
        name = place[len(ENVIRONMENT) :]
        return Cause(
            place,
            f"{name} is wrong or missing in the deployment's environment",
            f"Set {name} in the deployment's environment as the message says, then deploy.",
        )
    if place == "users":
        return Cause(
            place,
            "A signed-in person was refused",
            "If they should be let in, add them or raise their role on the Users page.",
        )
    if place.startswith("https://"):
        return Cause(
            place,
            "A setting outside Muxxy is wrong or missing",
            "Open the page and change what the message names.",
        )
    return None


def _system(system: outside.System, since: str = "", met: str = "") -> Cause:
    """The cause of an outage: the system that did not answer. since: when it first failed to answer, as text.
    met: how many tasks and goals met it, as text."""
    began = f" since {since}" if since else ""
    told = f"{system.called} has failed to answer{began}, so {system.holds}."
    if met:
        told = f"{told} {met}"
    if system.ours:
        return Cause(
            f"system:{system.id}",
            f"{system.called} is not answering",
            f"{told} It is Muxxy's own, so no status page reports it: check its service on the main server.",
        )
    return Cause(
        f"system:{system.id}",
        f"{system.called} is not answering",
        f"{told} Muxxy picks up when it answers again.",
    )


def of(problem: dict[str, Any]) -> Cause | None:
    """What a problem is about: None for a problem that is its own cause. problem: its row, or the row as the
    Health page serves it."""
    if problem.get("kind") == rules.SETUP:
        return _setting(str(problem.get("fix_at") or ""))
    if problem.get("kind") == rules.OUTAGE:
        system = outside.classify(str(problem.get("message") or ""))
        return _system(system) if system is not None else None
    return None


def _card(problem: dict[str, Any]) -> str | None:
    """The card a problem shares, or None for one that keeps its own: its cause, apart for the dismissed."""
    if "freshness" in problem:
        # The decision service has already separated stale, dismissed and unrelated members.
        selected = problem.get("selection") or []
        return str(selected) if len(selected) > 1 else None
    found = of(problem)
    if found is None or problem.get("state") not in SHARED:
        return None
    # The dismissed share a card of their own, and so do the ones that no longer apply.
    stands = "dismissed" if problem["state"] == rules.DISMISSED else "open"
    return f"{found.key}|{stands}|{'gone' if problem.get('applies') is False else 'applies'}"


def shares(problem: dict[str, Any]) -> bool:
    """Whether a problem is on a cause's card, whose title and remedy code writes."""
    return _card(problem) is not None


def members(problems: list[dict[str, Any]], signature: str) -> list[str]:
    """The signatures of the problems on the card this one is on, itself first: what a press on the card acts on.
    problems: the Health page's rows. One that shares no card is alone."""
    named = next((p for p in problems if p["signature"] == signature), None)
    key = _card(named) if named is not None else None
    if key is None:
        return [signature]
    return [signature, *(p["signature"] for p in problems if p["signature"] != signature and _card(p) == key)]


def _when(iso: str | None) -> str:
    """A time as a card's sentence says it, in the display setting's time zone, which it names: Dec 9, 2026, 8:05 AM
    CST. "" for none."""
    return display.date_time(iso.replace("Z", "+00:00"), zone_name=True) if iso else ""


def _met(tasks: list[str], goals: list[str]) -> str:
    counted = [
        f"{len(found)} {word if len(found) == 1 else word + 's'}"
        for found, word in ((tasks, "task"), (goals, "goal"))
        if found
    ]
    return f"{_listed(counted)} met it." if counted else ""


def _place(problem: dict[str, Any]) -> dict[str, Any]:
    """One line that logged the cause, as the card's technical details list it."""
    return {
        "signature": problem["signature"],
        "service": problem["service"],
        "level": problem["level"],
        "path": problem["path"],
        "line": problem["line"],
        "message": problem["message"],
        "search": problem["search"],
        "counts": problem["counts"],
        "last_seen": problem["last_seen"],
    }


def _merged(found: list[dict[str, Any]]) -> dict[str, Any]:
    """One card for the problems of one cause. found: as the Health page serves them, the newest first. The card
    is the newest, with the counts added up, every line that logged it, and the cause's title and remedy."""
    lead = found[0]
    tasks = list(dict.fromkeys(t for p in found for t in p["tasks"]))
    goals = list(dict.fromkeys(g for p in found for g in p["goals"]))
    first_seen = min((p["first_seen"] for p in found if p["first_seen"]), default=lead["first_seen"])
    if lead.get("slowdown"):
        cause = Cause("slow:" + lead["slowdown"], "Several pages are slow", "Check the response times for each page.")
    elif lead["kind"] == rules.OUTAGE:
        system = outside.classify(str(lead.get("message") or ""))
        cause = _system(system, _when(first_seen), _met(tasks, goals)) if system is not None else None
    else:
        # The highest level any of its lines asked for is what the sysadmin grants.
        wanted: dict[str, str] = {}
        for problem in found:
            for name, level in grants(str(problem.get("fix_at") or "")).items():
                wanted[name] = "write" if "write" in (level, wanted.get(name)) else level
        cause = _setting(str(lead.get("fix_at") or ""), wanted or None)
    assert cause is not None, "a problem on a shared card has a cause"
    offered = {move for p in found for move in p["buttons"]}
    card = {
        **lead,
        "cause": {"key": cause.key, "title": cause.title, "remedy": cause.remedy},
        "signatures": [p["signature"] for p in found],
        "places": [_place(p) for p in found],
        "counts": {k: sum(int(p["counts"][k]) for p in found) for k in ("hour", "day", "week")},
        "first_seen": first_seen,
        "last_seen": max((p["last_seen"] for p in found if p["last_seen"]), default=lead["last_seen"]),
        "tasks": tasks,
        "goals": goals,
        "attention": any(p["attention"] for p in found),
        # The lead's own moves, and a dismissal or its undoing when any line offers one: the press acts on all.
        "buttons": [
            move
            for move in ("open_fix", "dismiss", "undismiss", "open_logs", "kind")
            if move in offered
            and (move != "open_fix" or lead.get("open_fix"))
            and (move != "kind" or all(move in p["buttons"] for p in found))
        ],
        # Code wrote what it is and what to do: no summary beside them, and no dismissal filled as the first move.
        "summary": "",
        # A card that no longer applies says why in place of what to do.
        "next_step": cause.remedy if lead.get("applies") is not False else "",
        "recommended": "open_fix" if lead.get("open_fix") else "",
        "why_first": "",
    }
    if lead.get("slowdown"):
        # Only the route rows carry links and commands. The heading cannot stand in for the first route.
        card.update(
            routes=found,
            buttons=[],
            selection=[],
            decision_owner=None,
            decision_action=None,
            issue=None,
            evidence=None,
            peak_priority=None,
        )
    if len(found) > 1:
        # One line's graph and its tasks' spend say nothing of the others'.
        card["trend"] = None
        card["tasks_usd"] = "0"
        if "freshness" in lead:
            from meta_harness.health.decisions import LEVELS

            card["priority"] = max((p["priority"] for p in found), key=LEVELS.index)
            card["valid_until"] = min((at for p in found if (at := p["valid_until"])), default=None)
        elif "selection" in lead:
            # Rollback rows each name one problem. A press must confirm every row on the card.
            card["selection"] = [member for row in found for member in row["selection"]]
    return card


def grouped(problems: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The Health page's cards: one for each cause, where its first problem stood, and every other problem as it
    was. problems: as the page serves them, after their buttons are settled (store.final, moves.rank,
    destination.apply)."""
    shared: dict[str, list[dict[str, Any]]] = {}
    order: list[tuple[str | None, dict[str, Any]]] = []
    for problem in problems:
        key = "slow:" + problem["slowdown"] if problem.get("slowdown") else _card(problem)
        if key is None:
            order.append((None, problem))
        elif key in shared:
            shared[key].append(problem)
        else:
            shared[key] = [problem]
            order.append((key, problem))
    return [problem if key is None else _merged(shared[key]) for key, problem in order]
