"""A client for the sandbox agent of one server (sandbox_agent.py), for the run service and the scheduler."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterable, Sequence
from typing import Any
from urllib.parse import quote

import httpx

from meta_harness import remote, retrying

# The port the agent answers on, at its server's private address.
PORT = 8306
# How long the agent may take to start a sandbox, up to two minutes with its database, or to pack or unpack a run's
# files: longer than either.
SLOW_SECONDS = 150.0


class SandboxAgentClient:
    """Asks one server's agent for what a run needs of its sandbox there. Each call can be sent twice and change nothing
    the second time, so one whose answer was lost is sent again. An upload is sent once (remote.Remote.upload), and one
    that fails ends the start: the run then gets a place on another server (activities._lease).

    Its errors are `remote.Unreachable` and `remote.Refused`. Use it in an `async with`."""

    def __init__(
        self,
        address: str,
        api_key: str,
        transport: httpx.AsyncBaseTransport | None = None,
        policy: retrying.Policy | None = None,
    ) -> None:
        self.base_url = f"http://{address}" if ":" in address else f"http://{address}:{PORT}"
        self.http = remote.connect(
            "task sandbox agent",
            self.base_url,
            remote.bearer(api_key),
            transport=transport,
            repeat=retrying.always,
            policy=policy,
        )

    async def __aenter__(self) -> SandboxAgentClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.http.aclose()

    @staticmethod
    def _run(run_id: str, part: str = "") -> str:
        return f"/v1/runs/{quote(run_id, safe='')}{part}"

    async def send_files(self, run_id: str, tar: AsyncIterable[bytes], limit_bytes: int) -> None:
        """Puts the run's files on the server. Changes nothing when they are there already."""
        await self.http.upload(
            self._run(run_id, "/files"), tar, params={"limit_bytes": limit_bytes}, timeout=SLOW_SECONDS
        )

    async def start(
        self, run_id: str, image: str, cpus: float, memory_gb: float, services: Sequence[str]
    ) -> dict[str, Any]:
        """Starts the run's sandbox, or finds it: its name, url, token and proxy, and whether this call created it."""
        body = {"image": image, "cpus": cpus, "memory_gb": memory_gb, "services": list(services)}
        return await self.http.post(self._run(run_id, "/start"), json=body, timeout=SLOW_SECONDS)

    async def run(self, run_id: str) -> dict[str, Any]:
        """The run's sandbox, None when there is none, whether it runs, and why it cannot be used when it is there."""
        return await self.http.get(self._run(run_id))

    async def watch(self, run_id: str, services: Sequence[str] = (), disk: bool = True) -> dict[str, Any]:
        """Why the run cannot go on, for a service it lost, and what it holds on disk. disk: measure that too."""
        asked = {"services": list(services), "disk": disk}
        return await self.http.get(self._run(run_id, "/watch"), params=asked)

    def files(self, run_id: str, limit_bytes: int) -> AsyncGenerator[bytes, None]:
        """The run's workspace as a tar, in pieces."""
        return self.http.download(
            self._run(run_id, "/files"), params={"limit_bytes": limit_bytes}, timeout=SLOW_SECONDS
        )

    async def remove(self, run_id: str) -> dict[str, Any]:
        """Removes the run's sandbox and its files there: whether it was there, its harness server's log and both
        peaks."""
        return await self.http.delete(self._run(run_id))

    async def look(self, runs: Sequence[str]) -> dict[str, Any]:
        """How the server is. runs: every run placed there; the agent removes what it holds of any other."""
        return await self.http.post("/v1/look", json={"runs": list(runs)})
