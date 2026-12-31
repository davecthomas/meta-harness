"""A client for the planner's goal endpoints, for the `mh` command line and the console web app."""

# The class has a method named list, so annotations must not be evaluated inside its body.
from __future__ import annotations

from typing import Any


from meta_harness.tasks.client import TaskApiError
from meta_harness import environment, remote, spoken_calls
from meta_harness.work import Work

DEFAULT_URL = "http://127.0.0.1:8303"
# How long a caller waits for the planner's look at a task's issue, which gives up a little sooner (refresh.py
# LOOK_SECONDS). A service that asks has a caller of its own, and the Task API's waits 30 seconds.
LOOK_WAIT_SECONDS = 12.0


class GoalsClient:
    def __init__(self, base_url: str | None = None, api_key: str | None = None, timeout: float = 60.0) -> None:
        self.base_url = (base_url or (environment.MH_PLANNER_URL() or DEFAULT_URL)).rstrip("/")
        key = api_key or environment.MH_OPERATOR_KEY()
        self.http = remote.connect_sync("planner", self.base_url, remote.bearer(key), timeout=timeout)

    def _call(self, method: str, path: str, actor: str | None = None, **kwargs: Any) -> Any:
        headers = {"X-MH-Actor": actor} if actor else None
        try:
            return self.http.call(method, path, headers=headers, **kwargs)
        except remote.Refused as err:
            raise TaskApiError(err.status, err.detail) from err

    # `actor` names the operator a service key acts for; the console passes the signed-in operator.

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

    def create(self, actor: str | None = None, **goal: Any) -> dict:
        return self._call("POST", "/v1/goals", actor=actor, json=goal)

    def list(self, statuses: list[str] | None = None) -> list[dict]:
        params = {"status": ",".join(statuses)} if statuses else {}
        return self._call("GET", "/v1/goals", params=params)["goals"]

    def get(self, goal_id: str) -> dict:
        return self._call("GET", f"/v1/goals/{goal_id}")

    def payer(self, task_id: str) -> dict:
        """Whose keys pay for a task's runs: `{owner, profile_id}`. 409 when the goal's owner has set no key."""
        return self._call("GET", "/v1/payer", params={"task_id": task_id})

    def health_start(self, task: dict, operation: str, claim: str | None = None) -> dict:
        """Check the task and attempt the caller actually read. Only a consumed claim permits dispatch."""
        body = {
            "task_id": task["id"],
            "attempt": task["retries"],
            "revision": task["status_revision"],
            "operation": operation,
            "claim": claim,
        }
        return self._call("POST", "/v1/health-start", json=body)

    def health_pending(self) -> list[dict]:
        """Starts to reconcile before the scheduler releases any reservations."""
        return self._call("GET", "/v1/health-start")["starts"]

    def health_outcome(self, claim: str, accepted: bool) -> None:
        """Confirm the result of this dispatch alone."""
        self._call("POST", "/v1/health-start/outcome", json={"claim": claim, "accepted": accepted})

    def change_standing(self, task_id: str) -> dict:
        """Whose change the task's pull request is and who must approve it, worked out afresh for a merge
        (planner/change_authors.py Standing). For a service's own work: a person's request is refused."""
        return self._call("GET", f"/v1/trust/changes/{task_id}")

    def refresh(self, task_id: str, anew: bool, person: bool) -> dict:
        """Has the task take its issue's text as it is now, and says whether it may start (planner/refresh.py Found).
        anew: the start runs the issue's work again. person: a person asked for it. For a service's own work."""
        return self._call(
            "POST", f"/v1/refresh/{task_id}", json={"anew": anew, "person": person}, timeout=LOOK_WAIT_SECONDS
        )

    def repo_guidance_seen(self, repo: str, blob: str, text: str, task_id: str = "") -> list[dict]:
        """Keeps the repo's AGENTS.md as a coding run read it; returns the rules waiting to go into it, with the ones
        already proposed with the run's task."""
        body = {"repo": repo, "blob": blob, "text": text, "task_id": task_id}
        return self._call("POST", "/v1/repo-guidance/seen", json=body)["rules"]

    def repo_guidance_take(self, repo: str, task_id: str, ids: list[int]) -> list[dict]:
        """Proposes waiting rules with the task whose run adds them; returns the ones it took."""
        body = {"repo": repo, "task_id": task_id, "ids": ids}
        return self._call("POST", "/v1/repo-guidance/take", json=body)["rules"]

    def issues(self, goal_id: str) -> list[dict]:
        """Each of the goal's issues with its task status, pull request URL, pull request state and checks."""
        return self._call("GET", f"/v1/goals/{goal_id}/issues")["issues"]

    def plan(self, goal_id: str) -> dict:
        """The goal's planning state and its newest plan version; plan is None for a goal with no plan."""
        return self._call("GET", f"/v1/goals/{goal_id}/plan")

    def updates(self, goal_id: str) -> dict:
        """The planner's updates on the goal, newest first, with `enabled` and `error`."""
        return self._call("GET", f"/v1/goals/{goal_id}/updates")

    def patch(self, goal_id: str, actor: str | None = None, **fields: Any) -> dict:
        return self._call("PATCH", f"/v1/goals/{goal_id}", actor=actor, json=fields)

    def action(self, goal_id: str, name: str, actor: str | None = None) -> dict:
        return self._call("POST", f"/v1/goals/{goal_id}/{name}", actor=actor)

    def repos(self) -> list[dict]:
        return self._call("GET", "/v1/repos")["repos"]
