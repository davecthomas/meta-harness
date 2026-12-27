"""A client for the scheduler's sandbox slots, for the run service."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from meta_harness import environment, fallback, remote, retrying, said, spoken_calls
from meta_harness.work import Work
from meta_harness.run_service.sandbox import Server

# The longest reason for a failed start that the scheduler takes and keeps.
WHY_CHARS = 2000


@dataclass(frozen=True)
class Slot:
    """The scheduler's answer to a run that asked for its sandbox's slot. server: the one the sandbox goes on, None for
    the main server. placed: whether the answer says which, as one of a scheduler from before other servers does not."""

    given: bool
    server: Server | None = None
    placed: bool = True


class SchedulerClient:
    """Asks for a run's sandbox slot and gives it back. Each call can be sent twice and change nothing the second
    time, so one whose answer was lost is sent again.

    Its errors are `remote.Unreachable` and `remote.Refused`."""

    def __init__(self, base_url: str | None = None, api_key: str = "") -> None:
        self.base_url = (base_url or fallback.address(environment.MH_SCHEDULER_URL)).rstrip("/")
        self.http = remote.connect_sync("scheduler", self.base_url, remote.bearer(api_key), repeat=retrying.always)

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

    def ask_slot(
        self,
        run_id: str,
        task_id: str | None = None,
        workflow_id: str | None = None,
        sandbox_limit_bytes: int | None = None,
        may_wait: bool = False,
    ) -> Slot:
        """Asks for the slot of the run's sandbox. Returns whether it is given, and on which server. may_wait: the
        run's workflow asks, and waits for a slot not given yet. Any other ask is given at once."""
        body = {
            "run_id": run_id,
            "task_id": task_id,
            "workflow_id": workflow_id,
            "sandbox_limit_bytes": sandbox_limit_bytes,
            "may_wait": may_wait,
        }
        found = self.http.post("/v1/slots", json=body)
        on = found.get("server")
        return Slot(bool(found["given"]), Server(on["name"], on["address"]) if on else None, "server" in found)

    def start_failed(self, run_id: str, why: str, servers_fault: bool) -> None:
        """Says that the run's sandbox did not start on the added server its slot is on, so the run gives that up.
        servers_fault: the cause is the server's own, so it gets no other run for a while."""
        body = {"why": said.capped(why, WHY_CHARS), "servers_fault": servers_fault}
        self.http.post(f"/v1/slots/{quote(run_id, safe='')}/start-failed", json=body)

    def release_slot(
        self, run_id: str, sandbox_peak_bytes: int | None = None, database_peak_bytes: int | None = None
    ) -> None:
        """Gives the run's slot back, with the most memory its sandbox and its database used, when known."""
        body = {"sandbox_peak_bytes": sandbox_peak_bytes, "database_peak_bytes": database_peak_bytes}
        self.http.post(f"/v1/slots/{quote(run_id, safe='')}/release", json=body)
