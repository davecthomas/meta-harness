# Created by the meta-harness in run t-807c97893332:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The repos of a goal that has none, picked by a model before the goal is planned.

A goal with no repos cannot be planned. `pick` asks one model (job `write`) which of the owner's writable repos
the goal needs, and gives each with a reason. `plan_one` (service.py) saves them on the goal as its `repos` and
`repo_reasons`, then plans as it does for any goal: every reader of a goal's repos finds them there.

The repos offered are those `reach.offered` lists for the goal's owner with write access, most recently pushed
first, at most `max_repos`. A model that names a repo outside that list is asked again with what was wrong
(`_only_listed`). When the asks run out, the listed repos of every answer are kept and the rest dropped.
Its reasons go through the writing pass as the plan's summary does. A saved goal also keeps the repos its picked
issues are in, first, whatever the model names: the store lets go of a picked issue outside the goal's repos. An
answer with no repo is `{}`, so the goal's owner is asked to choose (actions.py `no_repo_found`) and the model is
not asked again.

A pick never puts Muxxy's own repo beside another on a Muxxy dev's goal, which the save would refuse
(muxxy_devs.why_not_together). What the goal's picked issues settle is settled before the model is paid: a repo that
cannot stand beside theirs is not offered, and with nothing left to choose no model is asked. Between two repos both
offered, the one the model names first decides, and the reason shown says to start another goal for the rest.

An issue a label watch takes in from a tracker that holds no repos (Jira) needs one repo. `place` asks the same
model which of the repos offered the issue's work is done in. Beside the repos it gets the goal's own repos, weighed first, and where the owner's
earlier issues of the same tracker project did their work, since a repo's name and description alone sent
issues to the wrong repo.

Settings: config/planner.json's repo_pick (engine, model, max_response_tokens, max_repos).
"""

import asyncio
import json
from collections.abc import Callable
from functools import cache
from typing import Any

from meta_harness import db, errors, github_user, outbound, owners, prompts, work
from meta_harness import ai
from meta_harness.outbound import rules as writing_rules
from meta_harness.planner import muxxy_devs, planning, reach, specs, store
from meta_harness.planner.tracker import Issue
from meta_harness.run_service.paths import REPO_ROOT

PLANNER_CONFIG_PATH = REPO_ROOT / "config" / "planner.json"
SCHEMA = {
    "type": "object",
    "properties": {
        "repos": {
            "type": "array",
            "description": "The repos the goal needs, as few as it needs. Empty when no listed repo fits.",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "The repo's name exactly as listed."},
                    "reason": {"type": "string", "description": "One short line on why the goal needs it."},
                },
                "required": ["name", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["repos"],
    "additionalProperties": False,
}

PLACE_SCHEMA = {
    "type": "object",
    "properties": {
        "repo": {"type": "string", "description": "The repo's name exactly as listed. Empty when no listed repo fits."},
        "reason": {"type": "string", "description": "One short line on why the issue's work is done there."},
    },
    "required": ["repo", "reason"],
    "additionalProperties": False,
}
# How much of an issue's text the model is given: where its work is done shows early.
MOST_TEXT = 6000
# What the model reads beside a repo that one goal cannot hold with another it is offered.
ALONE = "A goal that works in this repo works in no other. Name it alone, or leave it out."
# How many names that are not listed the model is told of in one ask, and how much of each.
MOST_NAMED, NAME_CHARS = 3, 100
# Why a goal keeps a repo the model did not name: the person picked issues there.
HOLDS_PICKED = "The goal's picked issues are in this repo."


@cache
def _filed() -> dict[str, Any]:
    return json.loads(PLANNER_CONFIG_PATH.read_text(encoding="utf-8"))["repo_pick"]


def settings() -> dict[str, Any]:
    """config/planner.json's repo_pick, with the model the AI models configuration names for the job `write`."""
    from meta_harness.config import ai_models

    return ai_models.with_model("write", _filed())


def check_settings() -> None:
    """Raises RuntimeError naming what is wrong with config/planner.json's repo_pick."""
    try:
        config = settings()
    except (OSError, ValueError, KeyError) as err:
        raise RuntimeError(f"{PLANNER_CONFIG_PATH.name}: no repo_pick settings ({err})") from err
    if not isinstance(config, dict):
        raise RuntimeError(f"{PLANNER_CONFIG_PATH.name}: repo_pick must be an object")
    for key in ("engine", "model"):
        if not isinstance(config.get(key), str) or not config[key]:
            raise RuntimeError(f"{PLANNER_CONFIG_PATH.name}: repo_pick.{key} must name one")
    for key in ("max_response_tokens", "max_repos"):
        value = config.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise RuntimeError(f"{PLANNER_CONFIG_PATH.name}: repo_pick.{key} must be a positive whole number")


def _only_listed(
    listed: set[str], named: Callable[[dict[str, Any]], list[str]]
) -> Callable[[dict[str, Any]], str | None]:
    """The check (ai.Check) of an answer that names repos: each must be one the model was offered. Without it, a
    misspelled name reads as "no repo fits". An answer that names none passes, since that is what it says, and so
    does a blank name. The model is told of a few names at most, each once and cut short.

    listed: the names offered. named: reads the names an answer gives."""

    def unusable(data: dict[str, Any]) -> str | None:
        odd = list(dict.fromkeys(f'"{name[:NAME_CHARS]}"' for name in named(data) if name and name not in listed))
        if not odd:
            return None
        return (
            f"The list has no repo named {' or '.join(odd[:MOST_NAMED])}. "
            "Name a repo exactly as listed, or name none when none fits."
        )

    return unusable


async def _offered(goal: dict[str, Any], most: int, held: list[str]) -> list[dict[str, Any]]:
    """The owner's writable repos the goal may take beside the ones it holds, most recently pushed first, at most
    `most`.

    Raises:
        planning.PlanError: The owner's GitHub connection cannot be read.
    """
    try:
        found = await reach.offered(owners.owner_of(goal))
    except github_user.GitHubUserError as err:
        raise planning.PlanError(
            f"the repos for {goal.get('id') and 'goal ' + goal['id'] or 'the new goal'} cannot be picked because the owner's GitHub connection cannot be "
            f"read: {err}. Connect GitHub in Settings, or choose the repos on the goal's page"
        ) from err
    writable = [r for r in found.get("repos") or [] if r.get("access") == "write"]
    names = [str(r["name"]) for r in writable]
    fits = set(await asyncio.to_thread(muxxy_devs.fitting, owners.owner_of(goal), names, held))
    writable = [r for r in writable if str(r["name"]) in fits]
    writable.sort(key=lambda r: str(r.get("pushed_at") or ""), reverse=True)
    return writable[:most]


async def pick(goal: dict[str, Any], spec_text: str | None = None, request: work.Work | None = None) -> dict[str, str]:
    """The repos the goal needs, each with a reason: {name: reason}. Empty when the model found none listed and
    the goal holds no picked issue.

    A saved goal keeps the repos its picked issues are in, first, with the model's reason when it named one too.
    Saving repos without them would let those issues go (store.update), and a goal with no label could not be
    saved at all, so the pick would run again at every pass.

    A goal not saved yet has no id: it gives its title, statement and owner, and `spec_text` for the
    specification it will save, and `request` is the work the model call is made under (default: the goal's).

    Raises:
        planning.PlanError: The repos cannot be listed or the model call failed.
    """
    config = settings()
    held = await asyncio.to_thread(_picked_repos, goal["id"]) if goal.get("id") else []
    owner = owners.owner_of(goal)
    if await asyncio.to_thread(muxxy_devs.why_not_together, owner, held):
        # Its picked issues are in Muxxy's own repo and in another, which one goal cannot hold: its owner chooses.
        return {}
    kept = dict.fromkeys(held, HOLDS_PICKED)
    repos = await _offered(goal, int(config["max_repos"]), held)
    # A goal whose picked issues are in Muxxy's own repo has that repo alone to choose from.
    settled = muxxy_devs.on_muxxy(held) and {str(r["name"]).lower() for r in repos} <= {name.lower() for name in held}
    if not repos or settled:
        return kept
    spec = spec_text.strip() if spec_text is not None else await _spec_text(goal)
    named = f"goal {goal['id']}" if goal.get("id") else "the new goal"
    listed = {str(r["name"]) for r in repos}
    # Muxxy's own repo is marked for the model when the goal could not hold it with another it is offered.
    alone = bool(await asyncio.to_thread(muxxy_devs.why_not_together, owner, listed, held))
    shown = [
        {
            "name": r["name"],
            "description": r.get("description") or "",
            "language": r.get("language") or "",
            "last_push": r.get("pushed_at") or "",
            **({"note": ALONE} if alone and muxxy_devs.on_muxxy([str(r["name"])]) else {}),
        }
        for r in repos
    ]
    block = f"--- specification ---\n{spec}\n--- end of specification ---\n" if spec else ""
    # Every answer the check read: when the asks run out, a listed repo that any of them named still counts.
    answers: list[dict[str, Any]] = []
    only_listed = _only_listed(
        listed, lambda data: [str(item.get("name") or "").strip() for item in data.get("repos") or []]
    )

    def usable(data: dict[str, Any]) -> str | None:
        answers.append(data)
        return only_listed(data)

    try:
        answer = await ai.ask(
            request or work.Work.for_goal(goal),
            "write",
            f"{config['engine']}:{config['model']}",
            writing_rules.after(prompts.render("pick-repos")),
            prompts.render(
                "pick-repos-input",
                title=str(goal.get("title") or ""),
                statement=str(goal.get("statement") or ""),
                specification=block,
                repos=json.dumps(shown, indent=1),
            ),
            SCHEMA,
            max_tokens=int(config["max_response_tokens"]),
            check=usable,
        )
        given = list(answer.data.get("repos") or [])
    except ai.UnusableAnswer:
        # Each answer named a repo that is not listed. The listed ones of every answer still count, so a repo the
        # first answer named is kept, as it was when the model was asked once.
        given = [item for data in answers for item in data.get("repos") or []]
    except errors.MuxxyError as err:
        raise planning.PlanError(f"the repos for {named} could not be picked: {err}") from err
    chosen: dict[str, str] = {}
    for item in given:
        name = str(item.get("name") or "").strip()
        if name in listed and name not in chosen:
            chosen[name] = str(item.get("reason") or "").strip()
    if not chosen:
        return kept
    chosen, left_out = await asyncio.to_thread(_one_side, owner, chosen, held)
    plain = await outbound.plain(list(chosen.values()))
    spelled = {name.lower(): name for name in kept}
    for (name, reason), made in zip(chosen.items(), plain, strict=True):
        kept[spelled.get(name.lower(), name)] = str(made).strip() or reason
    if left_out:
        first = spelled.get(next(iter(chosen)).lower(), next(iter(chosen)))
        kept[first] = f"{kept[first]} {muxxy_devs.LEFT_OUT.format(adding=', '.join(left_out))}"
    return kept


def _one_side(owner: str, chosen: dict[str, str], held: list[str]) -> tuple[dict[str, str], list[str]]:
    """The model's repos that one goal of this owner may hold together, in its order, and the ones left out. The first
    it named decides between Muxxy's own repo and the rest."""
    if not muxxy_devs.why_not_together(owner, [*held, *chosen], held):
        return chosen, []
    keep: dict[str, str] = {}
    for name, reason in chosen.items():
        beside = [*held, *keep]
        if not muxxy_devs.why_not_together(owner, [*beside, name], beside):
            keep[name] = reason
    return keep, [name for name in chosen if name not in keep]


def _picked_repos(goal_id: str) -> list[str]:
    """The repos the goal's picked issues are in, the oldest issue's first, each once whatever its case."""
    with db.session(autocommit=True) as conn:
        links = store.links(conn, goal_id)
    found: dict[str, str] = {}
    for link in links:
        if link.get("picked") and link.get("repo"):
            found.setdefault(str(link["repo"]).lower(), str(link["repo"]))
    return list(found.values())


def project_prefix(ref: str) -> str:
    """How the refs of an issue's tracker project start: `jira:VL-` for `jira:VL-12`, and the scheme alone for a
    ref with no project key."""
    scheme, _, rest = ref.partition(":")
    key, dash, _ = rest.rpartition("-")
    return f"{scheme}:{key}{dash}"


def _earlier(goal: dict[str, Any], ref: str, listed: set[str]) -> list[dict[str, Any]]:
    """Where the owner's earlier issues of the issue's tracker project did their work, among the repos listed.
    Read as the goal's owner, so the row rules give only their own goals' issues: a goal's own work reads every
    row, and another person's issue titles are not this owner's model's to read."""
    with db.session(work.Work.as_user(owners.owner_of(goal)), autocommit=True) as conn:
        return [found for found in store.repos_of_earlier(conn, project_prefix(ref)) if found["repo"] in listed]


async def place(goal: dict[str, Any], issue: Issue, repos: list[dict[str, Any]]) -> tuple[str, str] | None:
    """The one repo of `repos` the issue's work is done in, with a reason; None when the model named none of
    them, or still names another when its asks run out. `repos` are the ones the goal's owner can push to, as the
    code host lists them; the most recently pushed `max_repos` are offered.

    Raises:
        planning.PlanError: The model call failed.
    """
    config = settings()
    offered = sorted(repos, key=lambda r: str(r.get("pushed_at") or ""), reverse=True)[: int(config["max_repos"])]
    if not offered:
        return None
    listed = {str(r["name"]) for r in offered}
    shown = [
        {
            "name": r["name"],
            "description": r.get("description") or "",
            "language": r.get("language") or "",
            "last_push": r.get("pushed_at") or "",
        }
        for r in offered
    ]
    goal_repos = [str(name) for name in goal.get("repos") or [] if str(name) in listed]
    earlier = await asyncio.to_thread(_earlier, goal, issue.ref, listed)
    try:
        answer = await ai.ask(
            work.Work.for_goal(goal),
            "write",
            f"{config['engine']}:{config['model']}",
            writing_rules.after(prompts.render("place-issue-goal")),
            prompts.render(
                "place-issue-goal-input",
                title=issue.title,
                body=(issue.body or "")[:MOST_TEXT],
                repos=json.dumps(shown, indent=1),
                goal_repos=json.dumps(goal_repos),
                earlier=json.dumps(earlier, indent=1),
            ),
            PLACE_SCHEMA,
            max_tokens=int(config["max_response_tokens"]),
            check=_only_listed(listed, lambda data: [name] if (name := str(data.get("repo") or "").strip()) else []),
        )
    except ai.UnusableAnswer:
        return None
    except errors.MuxxyError as err:
        raise planning.PlanError(
            f"the repo for {issue.ref} could not be picked: {err}. The watch picks it again at its next look"
        ) from err
    name = str(answer.data.get("repo") or "").strip()
    if name not in listed:
        return None
    reason = str(answer.data.get("reason") or "").strip()
    plain = await outbound.plain([reason])
    return name, str(plain[0]).strip() or reason


async def _spec_text(goal: dict[str, Any]) -> str:
    spec = await asyncio.to_thread(specs.of, goal["id"])
    return str((spec or {}).get("text") or "").strip()
