# Created by the meta-harness in run t-f5bccf551821:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Save a whole change to a goal and plan it once.

    POST /v1/goals/{id}/change   the fields, the issues to add and a described change, saved together

`goal_edits.what_happens` decides what the change does, so the page and the save never differ. The issues and
tasks left in a removed repo are closed or canceled here too.
"""

from meta_harness import spoken
import asyncio
import logging
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Literal

from fastapi import Depends, FastAPI
from pydantic import BaseModel, ConfigDict, Field

from meta_harness import access_levels, code_hosts, db, errors, inbound, outbound, owners, work
from meta_harness.planner import (
    budget_api,
    cancel_issues,
    goal_changes,
    goal_changes_apply,
    goal_edits,
    issue_repo,
    link_changes,
    membership,
    muxxy_devs,
    plan_review,
    self_healing,
    store,
    tracker_progress,
)
from meta_harness.run_service import provenance
from meta_harness.stop_steps import stops
from meta_harness.supervisor import pulls

log = logging.getLogger(__name__)

BUDGET_FIELDS = {"max_usd", "budget_mode", "budget_overage_percent"}
CLEARABLE = ("label", "max_usd", "max_parallel", "provenance")


@dataclass
class Hooks:
    """What the route takes from the planner service."""

    patch_model: type[BaseModel]
    goal_repos: Callable[..., Awaitable[Any]]
    mode_allowed: Callable[[str | None], None]
    load: store.Load
    change_with: Callable[..., tuple[dict, dict]]
    add: Callable[[dict, str, list[str], list[str]], list[str]]
    check_refs: Callable[..., Any]
    # Holds the goal while a save changes it (the planner's goal lock).
    lock: Callable[[str], AbstractAsyncContextManager[None]]
    served: Callable[[str], Awaitable[dict]]
    apply_change: Callable[[str, str, str], Awaitable[list[str]]]
    events: Any
    tasks: Any
    tracker: Any
    drop: Callable[[str, str, bool, str], dict]


def request_models(patch_model: type[BaseModel]) -> type[BaseModel]:
    """The request's model: the PATCH fields and repo_reasons, and nothing else."""

    class SaveFields(patch_model):  # type: ignore[valid-type, misc]
        model_config = ConfigDict(extra="forbid")
        repo_reasons: dict[str, str] | None = None

    class SaveIn(BaseModel):
        model_config = ConfigDict(extra="forbid")
        fields: SaveFields = Field(default_factory=SaveFields)
        refs: list[str] = Field(default_factory=list)
        drop: list[str] = Field(default_factory=list)
        text: str = Field(default="", max_length=goal_changes.MAX_TEXT)
        running: Literal["cancel", "finish"] | None = None
        close_not_started: bool = False

    return SaveIn


def note_of(
    text: str, what: dict, label: str | None, label_changed: bool, added: list[str], dropped: list[str] | None = None
) -> str:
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
    if dropped:
        lines.append(f"Issues removed: {', '.join(ref.removeprefix('github:') for ref in dropped)}.")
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
        # The Self-healing system goal changes only its budget and level, and no other goal takes its label.
        parts = {
            "adversarial_review": sent.adversarial_review is not None,
            "refs": bool(body.refs),
            "drop": bool(body.drop),
            "text": bool(body.text.strip()),
        }
        self_healing.refuse_change(goal, {*fields, *(name for name, on in parts.items() if on)}, fields.get("label"))
        hooks.mode_allowed(fields.get("autonomy") or ("full" if fields.get("auto_merge") else None))
        store.check_budget(fields.get("budget_mode"), fields.get("budget_overage_percent"), fields.get("max_usd"))
        unreachable = None
        if "repos" in fields:
            have = {name.lower() for name in goal["repos"]}
            new = [name for name in fields["repos"] if name.lower() not in have]
            if new:
                try:
                    # Only the new repos are checked for reach. What they may stand beside is read from the whole list.
                    checked_new = await hooks.goal_repos(new, who, goal, together=False)
                    kept = [name for name in fields["repos"] if name.lower() in have]
                    fields["repos"] = [*kept, *checked_new]
                    owner = owners.owner_of(goal)
                    unreachable = (
                        await asyncio.to_thread(muxxy_devs.why_not_together, owner, fields["repos"], goal["repos"])
                        or None
                    )
                except (errors.YoursToFix, errors.SettingError) as err:
                    unreachable = str(err)
        return fields, unreachable

    def place(goal: dict, who: str) -> None:
        changed: list[link_changes.Change] = []
        with db.session(autocommit=True) as conn:
            issue_repo.place(conn, goal, changed)
        link_changes.record(hooks.events, changed, who)

    def outside(goal_id: str, what: str, err: Exception, done: dict) -> None:
        log.warning("goal %s: %s: %s", goal_id, what, err, extra={"problem": "outside"})
        done["errors"].append(f"{what}: {err}")

    async def close_pull_request(task: dict, goal: dict, who: str) -> str | None:
        """Close the task's open pull request with the comment that says why. Returns the pull request's URL when
        this call closed it: one already closed, or merged, is left as it is and not counted."""
        url, repo = str(task.get("pr_url") or ""), str(task.get("repo") or "")
        if not url or code_hosts.is_local(repo) or not pulls.closes(task):
            return None
        said = f"Closed because {who} moved the goal {goal.get('title') or goal['id']} off {repo}."
        body = await outbound.prepare(said, outbound.Context(outbound.GITHUB, outbound.COMMENT, outbound.FIXED))
        pull_repo, number = code_hosts.pr_number(url)
        signed = provenance.Provenance(provenance.COMMENT, task=task["id"])
        did = await code_hosts.of(work.current()).close_pull_request(
            pull_repo, number, body, tracker_progress.branch_of(task), provenance=signed
        )
        return url if "closed the pull request" in did else None

    def link_of_task(goal_id: str, task_id: str) -> str | None:
        with db.session(autocommit=True) as conn:
            row = conn.execute(
                "SELECT ref FROM planner.issue_link WHERE goal_id = %s AND task_id = %s AND NOT dropped",
                (goal_id, task_id),
            ).fetchone()
        return row[0] if row else None

    async def leave(goal_id: str, ref: str, force: bool, who: str, done: dict) -> None:
        """Take an issue out of the goal through the drop function, which cancels its task."""
        try:
            dropped = await asyncio.to_thread(hooks.drop, goal_id, ref, force, who)
        except errors.NotThere:
            return  # already out of the goal: a change sent again
        except Exception as err:  # noqa: BLE001 - the change is saved; the person can remove the issue by hand
            outside(goal_id, f"Muxxy could not remove {ref} from the goal", err, done)
            return
        if dropped.get("task_canceled"):
            done["tasks_canceled"].append(dropped["task_canceled"])

    async def end_running(goal: dict, running: list[dict], who: str, done: dict) -> None:
        """Cancel each started task in a removed repo and close its pull request."""
        goal_id = goal["id"]
        for found in running:
            task_id = found["task_id"]
            try:
                task = await asyncio.to_thread(hooks.tasks.get, task_id)
                ref = await asyncio.to_thread(link_of_task, goal_id, task_id)
                if ref:
                    await leave(goal_id, ref, True, who, done)
                elif ended := await asyncio.to_thread(
                    membership.end_task,
                    hooks.tasks,
                    task,
                    f"{who} moved goal {goal_id} off its repo",
                    who,
                    stops.PERSON,
                    "cancel",
                ):
                    done["tasks_canceled"].append(ended)
                if closed := await close_pull_request({**task, **{"pr_url": found["pr_url"]}}, goal, who):
                    done["pull_requests_closed"].append(closed)
            except Exception as err:  # noqa: BLE001 - the change is saved; the person can end the task by hand
                outside(goal_id, f"Muxxy could not end task {task_id}", err, done)

    async def close_issues(goal: dict, not_started: list[dict], who: str, done: dict) -> None:
        """Close, as not planned, the issues the goal created in a removed repo."""
        from meta_harness.planner.sweep import goal_tracker

        made = {issue["ref"]: issue["repo"] for issue in not_started if issue["created"]}
        if not made:
            return
        try:
            closed = await cancel_issues.close_created(
                goal, goal_tracker(hooks.tracker, goal), who, [], hooks.events, only=set(made), moved_off=made
            )
        except Exception as err:  # noqa: BLE001 - nothing is saved yet, and the issues stay open
            outside(goal["id"], "Muxxy could not close the issues", err, done)
            return
        done["issues_closed"] += closed["closed"]
        for line in closed["errors"]:
            outside(goal["id"], "Muxxy could not close an issue", ValueError(line), done)

    @app.post(
        "/v1/goals/{goal_id}/change",
        openapi_extra=spoken.route(
            spoken.Unspoken("It saves the whole Edit goal form at once, and that page does it.")
        ),
    )
    async def save(goal_id: str, body: save_in, who: str = Depends(operator)) -> dict:  # type: ignore[valid-type]
        """Save the whole change under the goal's sweep lock, and plan the goal once when the change needs it.
        Refuses, and saves nothing, a change `what_happens` refuses. Answers the goal, `said` and `done`."""
        goal = await asyncio.to_thread(hooks.load, goal_id, access_levels.CHANGE)
        fields, unreachable = await checked(goal, body, who)
        sent = body.fields
        done: dict[str, Any] = {"tasks_canceled": [], "pull_requests_closed": [], "issues_closed": [], "errors": []}
        said: list[str] = []
        async with hooks.lock(goal_id):
            goal = await asyncio.to_thread(hooks.load, goal_id)
            label = (fields["label"] or "") if "label" in fields else (goal.get("label") or "")
            change = goal_edits.Change(
                fields.get("repos") or list(goal["repos"]),
                label,
                list(body.refs),
                bool(body.text.strip()),
                list(body.drop),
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

            if body.close_not_started:
                await close_issues(goal, what["not_started"], who, done)

            saved, changed = goal, {}
            if fields:
                saved, changed = await asyncio.to_thread(hooks.change_with, goal_id, who, **fields)
            if sent.adversarial_review is not None:
                await asyncio.to_thread(plan_review.set_enabled, goal_id, sent.adversarial_review)
            if "repos" in changed:
                await asyncio.to_thread(place, saved, who)
            if BUDGET_FIELDS & set(changed):
                try:
                    await budget_api.changed(saved, hooks.tasks, hooks.events, who)
                except Exception as err:  # noqa: BLE001 - the change is saved; the next sweep looks at the budget
                    log.warning(
                        "goal %s: could not look at its new budget: %s", goal_id, err, extra={"problem": "outside"}
                    )
                    done["errors"].append(f"Muxxy could not look at the new budget yet: {err}")
            for issue in what["not_started"]:
                await leave(goal_id, issue["ref"], False, who, done)
            for issue in what["dropped"]:
                await leave(goal_id, issue["ref"], True, who, done)
            if body.running == "cancel":
                await end_running(goal, what["running"], who, done)
            added: list[str] = []
            if body.refs:
                current = await asyncio.to_thread(hooks.load, goal_id)
                added = await asyncio.to_thread(hooks.add, current, who, list(body.refs), said)

            current = await asyncio.to_thread(hooks.load, goal_id)
            change.refs = added
            plan = goal_edits.plan_of(current, change, same)
            if plan["plan"] != "none":
                note = note_of(body.text, what, label, label_changed, added, [i["ref"] for i in what["dropped"]])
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
