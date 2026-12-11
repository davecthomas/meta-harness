# Created by the meta-harness in run t-807c97893332:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The repos of a goal that has none, picked by a model before the goal is planned.

A goal with no repos cannot be planned. `pick` asks one model (job `write`) which of the owner's writable repos
the goal needs, and gives each with a reason. `plan_one` (service.py) saves them on the goal as its `repos` and
`repo_reasons`, then plans as it does for any goal: every reader of a goal's repos finds them there.

The repos offered are those `reach.offered` lists for the goal's owner with write access, most recently pushed
first, at most `max_repos`. The model's names are checked against that list, so a repo it made up is dropped.
Its reasons go through the writing pass as the plan's summary does. A saved goal also keeps the repos its picked
issues are in, first, whatever the model names: the store lets go of a picked issue outside the goal's repos. An
answer with no repo is `{}`, so the goal's owner is asked to choose (actions.py `no_repo_found`) and the model is
not asked again.

An issue a label watch takes in from a tracker that holds no repos (Jira) needs one repo. `place` asks the same
model which of the repos offered the issue's work is done in. Beside the repos it gets the goal's own repos, weighed first, and where the owner's
earlier issues of the same tracker project did their work, since a repo's name and description alone sent
issues to the wrong repo.

Settings: config/planner.json's repo_pick (engine, model, max_response_tokens, max_repos).
"""

import asyncio
import json
from functools import cache
from typing import Any

from meta_harness import db, errors, github_user, outbound, owners, prompts, work
from meta_harness import ai
from meta_harness.outbound import rules as writing_rules
from meta_harness.planner import planning, reach, specs, store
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


async def _offered(goal: dict[str, Any], most: int) -> list[dict[str, Any]]:
    """The owner's writable repos, most recently pushed first, at most `most`.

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
    kept = dict.fromkeys(held, HOLDS_PICKED)
    repos = await _offered(goal, int(config["max_repos"]))
    if not repos:
        return kept
    spec = spec_text.strip() if spec_text is not None else await _spec_text(goal)
    named = f"goal {goal['id']}" if goal.get("id") else "the new goal"
    shown = [
        {
            "name": r["name"],
            "description": r.get("description") or "",
            "language": r.get("language") or "",
            "last_push": r.get("pushed_at") or "",
        }
        for r in repos
    ]
    listed = {str(r["name"]) for r in repos}
    block = f"--- specification ---\n{spec}\n--- end of specification ---\n" if spec else ""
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
        )
    except errors.MuxxyError as err:
        raise planning.PlanError(f"the repos for {named} could not be picked: {err}") from err
    chosen: dict[str, str] = {}
    for item in answer.data.get("repos") or []:
        name = str(item.get("name") or "").strip()
        if name in listed and name not in chosen:
            chosen[name] = str(item.get("reason") or "").strip()
    if not chosen:
        return kept
    plain = await outbound.plain(list(chosen.values()))
    spelled = {name.lower(): name for name in kept}
    for (name, reason), made in zip(chosen.items(), plain, strict=True):
        kept[spelled.get(name.lower(), name)] = str(made).strip() or reason
    return kept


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
    them. `repos` are the ones the goal's owner can push to, as the code host lists them; the most recently
    pushed `max_repos` are offered.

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
        )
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
