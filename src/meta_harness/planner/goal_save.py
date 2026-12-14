# Created by the meta-harness in run t-f5bccf551821:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Save a whole change to a goal and plan it once.

    POST /v1/goals/{id}/change   the fields, the issues to add and a described change, saved together

The route follows docs/specs/change-goal-save.md, without its steps for the issues and tasks left in a removed
repo. `goal_edits.what_happens` decides what the change does, so the page and the save never differ.
"""

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Literal

from fastapi import Depends, FastAPI
from pydantic import BaseModel, ConfigDict, Field

from meta_harness import db, errors, inbound
from meta_harness.planner import (
    budget_api,
    goal_changes,
    goal_changes_apply,
    goal_edits,
    issue_repo,
    plan_review,
    store,
)

log = logging.getLogger(__name__)

BUDGET_FIELDS = {"max_usd", "budget_mode", "budget_overage_percent"}
CLEARABLE = ("label", "max_usd", "max_parallel", "provenance")


@dataclass
class Hooks:
    """What the route takes from the planner service."""

    patch_model: type[BaseModel]
    goal_repos: Callable[..., Awaitable[Any]]
    mode_allowed: Callable[[str | None], None]
    parallel_reason: Callable[[int | None], str | None]
    load: Callable[[str], dict]
    change_with: Callable[..., tuple[dict, dict]]
    add: Callable[[dict, str, list[str], list[str]], list[str]]
    check_refs: Callable[..., Any]
    locks: dict[str, asyncio.Lock]
    served: Callable[[str], Awaitable[dict]]
    apply_change: Callable[[str, str, str], Awaitable[list[str]]]
    events: Any
    tasks: Any


def request_models(patch_model: type[BaseModel]) -> type[BaseModel]:
    """The request's model: the PATCH fields and repo_reasons, and nothing else."""

    class SaveFields(patch_model):  # type: ignore[valid-type, misc]
        model_config = ConfigDict(extra="forbid")
        repo_reasons: dict[str, str] | None = None

    class SaveIn(BaseModel):
        model_config = ConfigDict(extra="forbid")
        fields: SaveFields = Field(default_factory=SaveFields)
        refs: list[str] = Field(default_factory=list)
        text: str = Field(default="", max_length=goal_changes.MAX_TEXT)
        running: Literal["cancel", "finish"] | None = None
        close_not_started: bool = False

    return SaveIn


def note_of(text: str, what: dict, label: str | None, label_changed: bool, added: list[str]) -> str:
    """The note a saved change leaves on the goal: the person's words, then a line for each other part."""
    lines = [text.strip()] if text.strip() else []
    if what["removed"] or what["added"]:
        parts = []
        if what["removed"]:
            parts.append(f"removed {', '.join(what['removed'])}")
        if what["added"]:
            parts.append(f"added {', '.join(what['added'])}")
        lines.append(f"Repos: {', '.join(parts)}.")
    if label_changed:
        lines.append(f"Label: now {label}." if label else "Label: cleared.")
    if added:
        lines.append(f"Issues added: {', '.join(ref.removeprefix('github:') for ref in added)}.")
    return "\n".join(lines)


def resent(note: str, changes: list[dict]) -> bool:
    """Whether the note is a change sent again. The first send saved its text with a line for each part it
    changed. A second send finds those parts saved, so its note holds the text alone."""
    waiting = [c for c in changes if c.get("plan_version") is None]
    return bool(waiting) and waiting[-1].get("text", "").split("\n", 1)[0] == note


def refusals(what: dict, running: str | None) -> list[str]:
    """Each reason the save refuses the change."""
    reasons = list(what["refused"])
    if what["running"] and running is None:
        repos = sorted({task["repo"] for task in what["running"]}, key=str.lower)
        reasons.append(f"Choose what happens to the tasks running in {', '.join(repos)}.")
    return reasons


def register(app: FastAPI, operator: Callable[..., str], hooks: Hooks) -> None:
    """Adds the route."""
    save_in = request_models(hooks.patch_model)

    async def checked(goal: dict, body: Any, who: str) -> tuple[dict, str | None]:
        """The fields as PATCH checks them, and why a repo cannot be used."""
        sent = body.fields
        fields = {k: v for k, v in sent.model_dump().items() if v is not None}
        fields.pop("adversarial_review", None)
        for name in CLEARABLE:
            if name in sent.model_fields_set:
                fields[name] = getattr(sent, name)
        if "max_parallel" in fields and (why := hooks.parallel_reason(sent.max_parallel)):
            raise errors.YoursToFix(why)
        hooks.mode_allowed(fields.get("autonomy") or ("full" if fields.get("auto_merge") else None))
        store.check_budget(fields.get("budget_mode"), fields.get("budget_overage_percent"), fields.get("max_usd"))
        unreachable = None
        if "repos" in fields:
            have = {name.lower() for name in goal["repos"]}
            new = [name for name in fields["repos"] if name.lower() not in have]
            if new:
                try:
                    checked_new = await hooks.goal_repos(new, who)
                    kept = [name for name in fields["repos"] if name.lower() in have]
                    fields["repos"] = [*kept, *checked_new]
                except (errors.YoursToFix, errors.SettingError) as err:
                    unreachable = str(err)
        return fields, unreachable

    def place(goal: dict) -> None:
        with db.session(autocommit=True) as conn:
            issue_repo.place(conn, goal)

    def outside(goal_id: str, what: str, err: Exception, done: dict) -> None:
        log.warning("goal %s: %s: %s", goal_id, what, err, extra={"problem": "outside"})
        done["errors"].append(f"{what}: {err}")

    @app.post("/v1/goals/{goal_id}/change")
    async def save(goal_id: str, body: save_in, who: str = Depends(operator)) -> dict:  # type: ignore[valid-type]
        """Save the whole change under the goal's sweep lock, and plan the goal once when the change needs it.
        Refuses, and saves nothing, a change `what_happens` refuses. Answers the goal, `said` and `done`."""
        goal = await asyncio.to_thread(hooks.load, goal_id)
        fields, unreachable = await checked(goal, body, who)
        sent = body.fields
        done: dict[str, Any] = {"tasks_canceled": [], "pull_requests_closed": [], "issues_closed": [], "errors": []}
        said: list[str] = []
        async with hooks.locks.setdefault(goal_id, asyncio.Lock()):
            goal = await asyncio.to_thread(hooks.load, goal_id)
            label = (fields["label"] or "") if "label" in fields else (goal.get("label") or "")
            change = goal_edits.Change(
                fields.get("repos") or list(goal["repos"]), label, list(body.refs), bool(body.text.strip())
            )

            def decide() -> dict:
                with db.session(autocommit=True) as conn:
                    return goal_edits.what_happens(conn, goal, change, unreachable)

            what = await asyncio.to_thread(decide)
            if reasons := refusals(what, body.running):
                raise inbound.Refused(reasons)
            if body.refs:
                hooks.check_refs(
                    list(body.refs), change.repos, goal.get("tracker") or "github", goal.get("tracker_settings")
                )
            same = not (what["removed"] or what["added"]) and label == (goal.get("label") or "")
            label_changed = label != (goal.get("label") or "")

            saved, changed = goal, {}
            if fields:
                saved, changed = await asyncio.to_thread(hooks.change_with, goal_id, who, **fields)
            if sent.adversarial_review is not None:
                await asyncio.to_thread(plan_review.set_enabled, goal_id, sent.adversarial_review)
            if "repos" in changed:
                await asyncio.to_thread(place, saved)
            if BUDGET_FIELDS & set(changed):
                try:
                    await budget_api.changed(saved, hooks.tasks, hooks.events, who)
                except Exception as err:  # noqa: BLE001 - the change is saved; the next sweep looks at the budget
                    log.warning(
                        "goal %s: could not look at its new budget: %s", goal_id, err, extra={"problem": "outside"}
                    )
                    done["errors"].append(f"Muxxy could not look at the new budget yet: {err}")
            added: list[str] = []
            if body.refs:
                current = await asyncio.to_thread(hooks.load, goal_id)
                added = await asyncio.to_thread(hooks.add, current, who, list(body.refs), said)

            current = await asyncio.to_thread(hooks.load, goal_id)
            change.refs = added
            plan = goal_edits.plan_of(current, change, same)
            if plan["plan"] != "none":
                note = note_of(body.text, what, label, label_changed, added)
                if note and not resent(note, await asyncio.to_thread(goal_changes.changes_of, goal_id)):
                    try:
                        asked = await asyncio.to_thread(goal_changes.add, goal_id, note, who, hooks.events)
                        if plan["plan"] == "now":
                            said += await hooks.apply_change(goal_id, who, asked["text"])
                    except Exception as err:  # noqa: BLE001 - the change is saved; the next planning run takes it in
                        outside(goal_id, "Muxxy could not start the planning run", err, done)
                if plan["plan"] != "now" and plan["why"]:
                    said.append(goal_changes_apply.unstarted(plan["why"]))
        answer = await hooks.served(goal_id)
        return {**answer, "said": said, "done": done}
