"""A client for the scheduler's sandbox slots, for the run service."""

from __future__ import annotations

from urllib.parse import quote

from meta_harness import environment, fallback, remote, retrying


class SchedulerClient:
    """Asks for a run's sandbox slot and gives it back. Each call can be sent twice and change nothing the second
    time, so one whose answer was lost is sent again.

    Its errors are `remote.Unreachable` and `remote.Refused`."""

    def __init__(self, base_url: str | None = None, api_key: str = "") -> None:
        self.base_url = (base_url or fallback.address(environment.MH_SCHEDULER_URL)).rstrip("/")
        self.http = remote.connect_sync("scheduler", self.base_url, remote.bearer(api_key), repeat=retrying.always)

    def ask_slot(
        self,
        run_id: str,
        task_id: str | None = None,
        workflow_id: str | None = None,
        sandbox_limit_bytes: int | None = None,
        may_wait: bool = False,
    ) -> bool:
        """Asks for the slot of the run's sandbox. Returns whether it is given. may_wait: the run's workflow asks, and
        waits for a slot not given yet. Any other ask is given at once."""
        body = {
            "run_id": run_id,
            "task_id": task_id,
            "workflow_id": workflow_id,
            "sandbox_limit_bytes": sandbox_limit_bytes,
            "may_wait": may_wait,
        }
        return bool(self.http.post("/v1/slots", json=body)["given"])

    def release_slot(
        self, run_id: str, sandbox_peak_bytes: int | None = None, database_peak_bytes: int | None = None
    ) -> None:
        """Gives the run's slot back, with the most memory its sandbox and its database used, when known."""
        body = {"sandbox_peak_bytes": sandbox_peak_bytes, "database_peak_bytes": database_peak_bytes}
        self.http.post(f"/v1/slots/{quote(run_id, safe='')}/release", json=body)
