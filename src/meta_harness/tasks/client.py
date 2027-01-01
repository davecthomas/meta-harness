"""A Task API client, for callers, the `mh` command line and control-plane services."""

# The class has a method named list, so annotations must not be evaluated inside its body.
from __future__ import annotations

import builtins
from collections.abc import Callable
from datetime import datetime
from typing import Any


from meta_harness import owners
from meta_harness import errors
from meta_harness import environment, remote, spoken_calls
from meta_harness.work import Work
from meta_harness.stop_steps.checked import Seen
from meta_harness.stop_steps.stops import EndedBy
from meta_harness.supervisor.goals import GoalEnd

DEFAULT_URL = "http://127.0.0.1:8302"
# The most tasks one page of the Task API lists.
PAGE = 1000
# The most goals or tasks one read names (of_goals, of_ids), which keeps the request under the list's limit of 8,000
# characters of ids.
NAMED_AT_ONCE = 200


def queue_order(task: dict) -> tuple[int, datetime, str]:
    """What the queue's tasks are sorted by: highest priority, then oldest, then the id. It is the order the task service
    lists them in (tasks/store.py list_tasks), for tasks that were read in more than one request."""
    return -task["priority"], datetime.fromisoformat(task["created_at"]), task["id"]


class TaskApiError(errors.OutsideError, RuntimeError):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"Task API {status}: {detail}")
        self.status = status
        self.detail = detail

    def answers(self) -> int:
        """404 when the task service has no such task; 502 for any other failure of it."""
        return 404 if self.status == 404 else 502


class StartRefused(TaskApiError):
    """The Task API refused a start, since the task is not as it was (stop_steps/checked.py NotOffered). An API of ours
    that asked for one passes it on as the Task API said it, with `next`, the steps the task has now."""

    kind = errors.YOURS
    marks = "person"
    activity_type = "NotOffered"

    def __init__(self, detail: str, steps: builtins.list[dict[str, str]] | None) -> None:
        super().__init__(409, detail)
        self.next = steps

    def __str__(self) -> str:
        return self.detail

    def answers(self) -> int:
        """409, as the Task API answered."""
        return 409


def refusal(err: remote.Refused) -> TaskApiError:
    """The error a refused call to the Task API raises here."""
    said = err.said()
    if said.get("error") == StartRefused.activity_type:
        return StartRefused(err.detail, said.get("next"))
    return TaskApiError(err.status, err.detail)


class TaskClient:
    def __init__(self, base_url: str | None = None, api_key: str | None = None, timeout: float = 30.0) -> None:
        self.base_url = (base_url or (environment.MH_TASKS_URL() or DEFAULT_URL)).rstrip("/")
        key = api_key or environment.MH_TASK_API_KEY()
        self.http = remote.connect_sync("tasks", self.base_url, remote.bearer(key), timeout=timeout)

    def _call(self, method: str, path: str, actor: str | None = None, **kwargs: Any) -> Any:
        # The console user this call is made for goes with it, so the task service answers with their tasks
        # only (owners.for_headers). A service's own work names nobody and reads every task.
        headers = {**owners.for_headers(), **({"X-MH-Actor": actor} if actor else {})}
        try:
            return self.http.call(method, path, headers=headers or None, **kwargs)
        except remote.Refused as err:
            raise refusal(err) from err

    def spoken(self) -> dict[str, Any]:
        """The service's spoken entries: `{hash, entries}`."""
        return spoken_calls.spoken(self.http)

    def call(self, work: Work, method: str, path: str, query: dict[str, Any] | None = None, body: Any = None) -> Any:
        """A route's answer, called as the person `work` is for (spoken_calls.call).

        Raises:
            spoken_calls.NamesNobody: The work names no person.
            remote.Unreachable, remote.Refused: As the service answers.
        """
        return spoken_calls.call(self.http, work, method, path, query, body)

    def create(self, *, kind: str = "", **task: Any) -> dict:
        """Submit a task. kind: what it is for beside its type (tasks/kinds.py), "" for an ordinary task. renews, among
        the task's fields: why its issue's task starts again when the issue has one already (service.py TaskIn)."""
        return self._call("POST", "/v1/tasks", json=task | {"kind": kind})

    def get(self, task_id: str) -> dict:
        return self._call("GET", f"/v1/tasks/{task_id}")

    def seed(self, task_id: str) -> str | None:
        """The text a document fix's first commit adds (store.seed), None for any other task."""
        return self._call("GET", f"/v1/tasks/{task_id}/seed").get("seed")

    def retry(
        self, task_id: str, max_usd: str | None = None, actor: str | None = None, complexity: str | None = None
    ) -> dict:
        """Send a ready, review_unresolved, failed or canceled task back to the queue, against max_usd when given.
        complexity high: its next runs are on a stronger model."""
        body = {"max_usd": max_usd} | ({"complexity": complexity} if complexity else {})
        return self._call("POST", f"/v1/tasks/{task_id}/retry", actor=actor, json=body)

    def reopen(self, task_id: str, task: dict) -> dict:
        """Put a closed task back in the queue from its issue's current text. The task keeps its id and ref."""
        return self._call("POST", f"/v1/tasks/{task_id}/reopen", json=task)

    def merge(self, task_id: str, actor: str | None = None) -> dict:
        """Ask for a ready or review_unresolved task's pull request to be merged, as an operator's Merge does."""
        return self._call("POST", f"/v1/tasks/{task_id}/merge", actor=actor)

    def restart(self, task_id: str, max_usd: str | None = None, actor: str | None = None) -> dict:
        """Start a task with a pull request over: the pull request is closed and the task runs fresh from the
        current base, as an operator's Start over does."""
        return self._call("POST", f"/v1/tasks/{task_id}/restart", actor=actor, json={"max_usd": max_usd})

    def find(self, external_ref: str) -> dict:
        return self._call("GET", "/v1/tasks", params={"external_ref": external_ref})

    def list(
        self, statuses: list[str] | None = None, goal_id: str | None = None, limit: int | None = 100
    ) -> list[dict]:
        """The first `limit` tasks, by priority then age, or every one with limit None. What is spent, stopped,
        started or asked of a person is worked out from every task: one page leaves the newest out."""
        if limit is not None:
            return self.page(statuses, goal_id, limit, 0)["tasks"]
        return self._every(lambda offset: self.page(statuses, goal_id, PAGE, offset))

    def of_goals(self, goal_ids: builtins.list[str]) -> builtins.list[dict]:
        """Every task of these goals, page after page, read for NAMED_AT_ONCE goals at a time. The planner's list of
        needs reads its open goals' tasks this way: a read for each goal grew with their number, and a read of every
        task grew with the closed history of ended goals."""
        return self._named("goal_ids", goal_ids)

    def of_ids(self, task_ids: builtins.list[str]) -> builtins.list[dict]:
        """These tasks, read for NAMED_AT_ONCE at a time, so in no one order (queue_order). One that is gone, or that
        whoever the call is for may not read, is left out."""
        return self._named("ids", task_ids)

    def health_impact(self, task_ids: builtins.list[str] | None = None) -> builtins.list[dict]:
        """Every current block, or the named tasks' current revisions with cause None for released work."""
        path = "/v1/tasks/health-impact"
        if task_ids is None:
            return self._call("GET", path)["tasks"]
        found: builtins.list[dict] = []
        for start in range(0, len(task_ids), NAMED_AT_ONCE):
            ids = ",".join(task_ids[start : start + NAMED_AT_ONCE])
            found += self._call("GET", path, params={"ids": ids})["tasks"]
        return found

    def _named(self, by: str, ids: builtins.list[str]) -> builtins.list[dict]:
        """Every task the list's filter `by` keeps for these ids."""
        found: builtins.list[dict] = []
        for start in range(0, len(ids), NAMED_AT_ONCE):
            params = {by: ",".join(ids[start : start + NAMED_AT_ONCE]), "limit": PAGE, "smoke": "true"}
            found += self._every(
                lambda offset, named=params: self._call("GET", "/v1/tasks", params=named | {"offset": offset})
            )
        return found

    @staticmethod
    def _every(read: Callable[[int], dict]) -> builtins.list[dict]:
        """Every task that read answers with, page after page. read: one page from an offset."""
        found: dict[str, dict] = {}
        offset = 0
        while True:
            page = read(offset)
            for task in page["tasks"]:
                found.setdefault(task["id"], task)
            offset += len(page["tasks"])
            if not page["tasks"] or offset >= page["total"]:
                return [*found.values()]

    def unnamed(self, limit: int = 60) -> dict:
        """The newest tasks with no short name yet, and the names taken in their goals: {tasks, taken}."""
        return self._call("GET", "/v1/tasks/unnamed", params={"limit": limit})

    def set_name(self, task_id: str, name: str) -> dict:
        return self._call("POST", f"/v1/tasks/{task_id}/name", json={"name": name})

    def set_waits_on(self, task_id: str, refs: list[str] | None) -> dict:
        """Record the issues a blocked or stopped task still waits for (tasks/store.py set_waits_on)."""
        return self._call("POST", f"/v1/tasks/{task_id}/waits_on", json={"refs": refs})

    def message(self, task_id: str, when: str, text: str = "", actor: str | None = None) -> dict:
        """Queues an operator message for a running task: words for its run, stop, or its goal's pause or resume.
        The scheduler hands it to the task's workflow."""
        return self._call("POST", f"/v1/tasks/{task_id}/messages", actor=actor, json={"text": text, "when": when})

    def pending_messages(self) -> list[dict]:
        """Operator messages waiting to be handed to their task's workflow."""
        return self._call("GET", "/v1/messages/pending")["messages"]

    def mark_delivered(self, message_id: int) -> None:
        self._call("POST", f"/v1/messages/{message_id}/delivered")

    def search(self, q: str, limit: int = 10) -> list[dict]:
        """Tasks whose title, id or issue ref holds the text."""
        return self._call("GET", "/v1/tasks", params={"q": q, "limit": limit})["tasks"]

    def page(
        self,
        statuses: list[str] | None = None,
        goal_id: str | None = None,
        limit: int = 25,
        offset: int = 0,
        brief: bool = False,
        pr: bool | None = None,
    ) -> dict:
        """One page of tasks: {tasks, total, offset, limit}. Deploys' smoke tasks included: this client is the
        services', which must see every task; the console's own lists leave them out. brief: each task's own facts
        alone (store.BRIEF), for a count of many. pr: only the tasks with a pull request, or only those without."""
        params: dict[str, Any] = {"limit": limit, "offset": offset, "smoke": "true"}
        if statuses:
            params["status"] = ",".join(statuses)
        if goal_id:
            params["goal_id"] = goal_id
        if brief:
            params["brief"] = "true"
        if pr is not None:
            params["pr"] = "true" if pr else "false"
        return self._call("GET", "/v1/tasks", params=params)

    def newest(self, limit: int, goal_id: str | None = None, stage: str | None = None) -> dict:
        """The tasks whose status changed last, newest first, finished or not: {tasks, total, offset, limit}. It is the
        Tasks page's list in its Last updated order, so it holds no deploy's smoke task, unlike `page`. goal_id: one
        goal's tasks. stage: only the tasks in this stage (shown.STAGES)."""
        params: dict[str, Any] = {"limit": limit, "sort": "last_updated", "descending": "true"}
        if goal_id:
            params["goal_id"] = goal_id
        if stage:
            params["stage"] = stage
        return self._call("GET", "/v1/tasks", params=params)

    def held_by(self, owner: str) -> builtins.list[dict]:
        """Every task the supervisor found this owner to have (operator, supervisor, workflow, scheduler,
        planner or outside), longest in their situation first."""
        params = {"has_it": owner, "limit": PAGE, "smoke": "true"}
        return self._every(lambda offset: self._call("GET", "/v1/tasks", params=params | {"offset": offset}))

    def cancel(
        self,
        task_id: str,
        reason: str = "canceled through the Task API",
        actor: str | None = None,
        goal_ended: GoalEnd = "",
        ended_by: EndedBy | None = None,
    ) -> dict:
        """Cancel a task, or ask its run to stop. goal_ended: how its goal ended, when that is why, which the task
        keeps. ended_by: what cancels it. None: its goal when goal_ended says so, else Muxxy, and the person when a
        person's own key asks."""
        body: dict[str, Any] = {"reason": reason, "goal_ended": goal_ended} | (
            {"ended_by": ended_by} if ended_by else {}
        )
        return self._call("POST", f"/v1/tasks/{task_id}/cancel", actor=actor, json=body)

    def stopped_by_switch(self, task_id: str, retries: int) -> dict:
        """Record that the kill switch stopped this try of the task. The scheduler's."""
        return self._call("POST", f"/v1/tasks/{task_id}/stopped-by-switch", json={"retries": retries})

    def recover(self, task_id: str, why: str, spent_usd: str = "0") -> dict:
        """End the wait of a running or admitted task with no workflow behind it: back to the queue, canceled
        when it was asked to cancel, or failed after too many recoveries. The supervisor's."""
        return self._call(
            "POST", f"/v1/tasks/{task_id}/recover", actor="supervisor", json={"why": why, "spent_usd": spent_usd}
        )

    def drive(
        self,
        task_id: str,
        action: str,
        why: str,
        spent_usd: str = "0",
        counted: bool = True,
        complexity: str | None = None,
        after_restart: bool | None = None,
        seen: Seen | None = None,
    ) -> dict:
        """Send a parked task back to the queue for its merge (action merge) or through its review loop
        (review), or a failed one to run again (retry), with what it has spent carried over. counted False:
        not one of the task's tries. complexity high: its next runs route to the complex tier. after_restart:
        whether the retry follows the worker's own restart, the only one that counts against the task's restart
        retries. seen: the task as the supervisor read it, so one that moved since is refused (StartRefused). The
        supervisor's."""
        body: dict[str, Any] = {"action": action, "why": why, "spent_usd": spent_usd, "counted": counted}
        if complexity:
            body["complexity"] = complexity
        if after_restart is not None:
            body["after_restart"] = after_restart
        if seen is not None:
            body["seen"] = seen.sent()
        return self._call("POST", f"/v1/tasks/{task_id}/drive", actor="supervisor", json=body)

    def budget(self, task_id: str, action: str, max_usd: str | None = None, actor: str | None = None) -> dict:
        """Answer a task held for budget: raise (with a new spend limit, or none when its goal's was raised) or end."""
        return self._call(
            "POST", f"/v1/tasks/{task_id}/budget", actor=actor, json={"action": action, "max_usd": max_usd}
        )

    def set_status(
        self, task_id: str, status: str, reason: str | None = None, seen: Seen | None = None, **fields: Any
    ) -> dict:
        """Move the task. seen: the task as the caller read it, so one that moved since is refused with a 409."""
        body = {"status": status, "reason": reason, **fields} | ({"seen": seen.sent()} if seen is not None else {})
        return self._call("POST", f"/v1/tasks/{task_id}/status", json=body)

    def take_text(self, task_id: str, seen: Seen, **text: Any) -> dict:
        """Give a task that is not running its issue's text as it is now (service.py TextIn). A 409 when the task moved
        since it was read."""
        return self._call("POST", f"/v1/tasks/{task_id}/text", json=text | {"seen": seen.sent()})

    def pull_stands(self, task_id: str, pr_url: str, head: str, work_sha: str) -> None:
        """Keep where a parked task's pull request stands now: its head, and its last commit that changed the work
        (tasks/store.py pull_stands)."""
        body = {"pr_url": pr_url, "pull_head": head, "work_sha": work_sha}
        self._call("POST", f"/v1/tasks/{task_id}/pull_stands", json=body)

    def pressed(self, task_id: str, step: str, actor: str | None = None) -> dict:
        """Note a step a person pressed that starts the task later (stops.NOTED), on the stop it is in. actor: that
        person."""
        return self._call("POST", f"/v1/tasks/{task_id}/pressed", actor=actor, json={"step": step})

    def start_split(self, task_id: str, actor: str | None = None) -> str:
        """Mark a split of the stopped task's issue as under way, and return the attempt's id, which end_split names."""
        body = {"action": "start"}
        return self._call("POST", f"/v1/tasks/{task_id}/splitting", actor=actor, json=body)["splitting_id"]

    def end_split(self, task_id: str, splitting_id: str, actor: str | None = None) -> None:
        """End the split this attempt began. Refused with a 409 when it is not the one under way."""
        body = {"action": "end", "splitting_id": splitting_id}
        self._call("POST", f"/v1/tasks/{task_id}/splitting", actor=actor, json=body)

    def fixed(self, error_key: str, actor: str | None = None) -> builtins.list[str]:
        """Say that the error with this key is fixed, for every task it stopped, and return their ids. A sysadmin's."""
        return self._call("POST", "/v1/stops/fixed", actor=actor, json={"error_key": error_key})["tasks"]
