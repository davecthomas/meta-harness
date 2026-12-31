"""Short names for tasks.

A task's id says nothing and its title is a sentence. Its short name is two to four words a person can say
and recognize ("Hint text contrast"), shown wherever the id was. The planner writes it: each pass, the tasks
with no name yet are named a goal at a time, one small model call for a goal's batch (`write`), which is
told the names the goal already has. The Task API keeps a goal's names apart by numbering a repeat.

A task is created without a name and shows its title until it has one. A call that fails is logged and its
tasks are tried again after `RETRY_SECONDS`, not at every pass. Each call is a `task_names_written` event,
whose cost counts as planning.
"""

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from meta_harness import spend
from meta_harness import owners, user_keys
from meta_harness import outbound
from meta_harness.outbound import rules as writing_rules
from meta_harness.planner import updates
from meta_harness.tasks import store as task_store
from meta_harness import errors
from meta_harness import work
from meta_harness import ai, prompts

log = logging.getLogger("meta_harness.planner")

# The most tasks named in one call, and how long a task whose call failed waits for its next.
BATCH = 25
RETRY_SECONDS = 600
SCHEMA = {
    "type": "object",
    "properties": {
        "names": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "The task's id, exactly as given."},
                    "name": {
                        "type": "string",
                        "description": f"Two to four plain words, at most {task_store.NAME_CHARS} characters.",
                    },
                },
                "required": ["id", "name"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["names"],
    "additionalProperties": False,
}


class NamingError(errors.OutsideError, RuntimeError):
    """The names could not be written. The message says why and what to do."""


# Names a batch of tasks: returns each task's name by id, the model that wrote them, and what it cost.
Namer = Callable[[list[dict[str, Any]], list[str]], Awaitable[tuple[dict[str, str], str, str]]]

# When each task's naming last failed, so a pass does not ask again at once.
_failed_at: dict[str, float] = {}


async def write(
    batch: list[dict[str, Any]], taken: list[str], transport: httpx.AsyncBaseTransport | None = None
) -> tuple[dict[str, str], str, str]:
    """One model call that names a batch of tasks. It asks again while no task got a name that fits. A task left with
    none is asked about again later, beside the names the others got.

    Raises:
        NamingError: The model could not be asked, did not finish, or gave no name that fits.
    """
    model = updates.settings()["model"]
    shown = {"tasks": [{"id": t["id"], "title": t["title"]} for t in batch], "names_taken": taken}
    asked = {t["id"] for t in batch}

    def named(data: dict[str, Any]) -> dict[str, str]:
        return {str(n.get("id")): str(n.get("name") or "") for n in data.get("names") or [] if n.get("id") in asked}

    def unusable(data: dict[str, Any]) -> str | None:
        """What is wrong with an answer that names no task (ai.Check)."""
        made = named(data)
        if any(fit(name) for name in made.values()):
            return None
        if not made:
            return "It names none of the tasks it was given, by their ids."
        return (
            f"No name in it fits. A name has at most {task_store.NAME_WORDS} words and {task_store.NAME_CHARS} "
            "characters, and ends on a noun or a verb."
        )

    try:
        answer = await ai.ask(
            work.current(),
            "report",
            model,
            writing_rules.after(prompts.render("name-tasks", name_chars=str(task_store.NAME_CHARS))),
            prompts.render("name-tasks-list", tasks=json.dumps(shown, indent=1)),
            SCHEMA,
            max_tokens=60 * len(batch) + 200,
            transport=transport,
            check=unusable,
        )
    except errors.MuxxyError as err:
        raise NamingError(str(err)) from err
    names = named(answer.data)
    # A short name is shown wherever the task is: it goes through the writing pass like a title.
    plain = await outbound.plain(list(names.values()), outbound.TITLE)
    names = {key: str(made).strip() or name for (key, name), made in zip(names.items(), plain, strict=True)}
    return names, model, answer.usd


def fit(name: str) -> str | None:
    """A model's name as written, when it fits: within the most words and characters a name may have and not
    ending on a joining word. None otherwise, and the task is asked about again. A name is never cut."""
    try:
        return task_store.clean_name(name)
    except task_store.TaskError:
        return None


@spend.records("task_names_written")
async def name_unnamed(tasks: Any, events: Any, namer: Namer | None = None) -> int:
    """Name the tasks that have no name yet, a goal's at a time. Returns how many were named. A goal whose
    call fails is logged with what to do and tried again later; the other goals are still named."""
    found = await asyncio.to_thread(tasks.unnamed)
    now = time.monotonic()
    waiting = [t for t in found["tasks"] if now - _failed_at.get(t["id"], -RETRY_SECONDS) >= RETRY_SECONDS]
    groups: dict[str, list[dict]] = {}
    for task in waiting:
        groups.setdefault(task.get("goal_id") or "", []).append(task)
    named = 0
    for goal_id, group in groups.items():
        batch = group[:BATCH]
        try:
            # The goal's owner's keys pay for naming its tasks. A task of no goal is the deployment's own.
            owner = await asyncio.to_thread(owners.owner_of_goal, goal_id)
            # One call names the batch: it is about a repo only when every task in it is.
            repos = {str(t.get("repo") or "") for t in batch}
            about = repos.pop() if len(repos) == 1 else ""
            with work.current().paid_by(owner or None).about(about).on(goal_id).run():
                names, model, cost = await (namer or write)(batch, found["taken"].get(goal_id, []))
        except (NamingError, user_keys.NoKeys) as err:
            for task in batch:
                _failed_at[task["id"]] = now
            # Most often the model call failed (NamingError); a goal owner with no keys (NoKeys) is rarer.
            log.error(
                "planner: could not name %d tasks of %s: %s. They show their titles until the next try, in %d minutes",
                len(batch),
                f"goal {goal_id}" if goal_id else "no goal",
                err,
                RETRY_SECONDS // 60,
                extra={"problem": "outside"},
            )
            continue
        written = 0
        for task in batch:
            name = fit(names.get(task["id"], ""))
            if name is None:
                _failed_at[task["id"]] = now
                continue
            await asyncio.to_thread(tasks.set_name, task["id"], name)
            written += 1
        events.emit(
            "task_names_written",
            {"goal_id": goal_id, "tasks": written, "model": model, "usd_cost": cost},
            actor="planner",
        )
        named += written
    return named
