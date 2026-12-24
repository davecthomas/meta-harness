"""The task sandboxes on another server: each call of `sandbox.Sandboxes` asked of that server's sandbox agent.

The run's files are its own part. They go out before its sandbox starts, and come back once it has ended, since the
clone, the push and every read of what a run changed stay on the main server (run_files.py)."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Sequence
from typing import Any
from urllib.parse import urlsplit

from meta_harness import clients, code_hosts, remote
from meta_harness.run_service import disk_watch, run_files, sandbox
from meta_harness.run_service.sandbox_agent_client import SandboxAgentClient


def _raised(server: str, err: remote.Refused) -> Exception:
    """The error the agent answered with, as the same call on this machine raises it. server: its name, said first where
    a person has to know which server to look at."""
    try:
        code = json.loads(err.body).get("error")
    except (ValueError, AttributeError):
        code = None
    if code == sandbox.ImageMissing.code():
        return sandbox.ImageMissing(f"{server}: {err.detail}")
    if code == run_files.OverLimit.code():
        return run_files.OverLimit(err.detail)
    if code == run_files.Unpackable.code():
        # A git repository inside the workspace. The main server's own git command refuses it with this error.
        return code_hosts.CodeHostError(err.detail, retryable=False)
    if code == sandbox.SandboxError.code():
        return sandbox.SandboxError(f"{server}: {err.detail}")
    return sandbox.SandboxError(f"{server}: {err}")


class RemoteSandboxes:
    """The sandboxes on one server that holds only task sandboxes (sandbox.Sandboxes)."""

    here = False

    def __init__(self, server: sandbox.Server) -> None:
        self.server = server

    @contextlib.asynccontextmanager
    async def _agent(self) -> AsyncIterator[SandboxAgentClient]:
        """The server's agent, with its failures raised as this machine's own."""
        try:
            async with clients.sandbox_agent(self.server) as agent:
                yield agent
        except remote.Unreachable as err:
            raise sandbox.SandboxError(f"{self.server.name}: {err}") from err
        except remote.Refused as err:
            raise _raised(self.server.name, err) from err
        except run_files.OverLimit:
            raise
        except run_files.FilesError as err:
            raise sandbox.SandboxError(str(err)) from err

    async def ensure(
        self, run_id: str, ref: str, image: str, resources: sandbox.Resources, services: tuple[str, ...]
    ) -> sandbox.Sandbox:
        """The run's sandbox, started there with the files it has here, or found from an earlier attempt.

        Raises:
            SandboxError, ImageMissing: As `sandbox.ensure`.
            StartFailed: The server has no sandbox of the run, and could not take its files or start one.
            OverLimit: The run's files are past its disk limit already.
        """
        async with self._agent() as agent:
            found = await agent.run(run_id)
            # A sandbox that is there and does not answer says why.
            new = found["sandbox"] is None and not found["why"]
            try:
                # Once they are there, the run's agent may have changed them, whether or not its sandbox still runs.
                if not found["files"]:
                    limit = await asyncio.to_thread(disk_watch.limit_bytes)
                    async with run_files.spool(ref, run_id) as tar:
                        await asyncio.to_thread(run_files.pack_out, tar, ref, run_id, limit)
                        await agent.send_files(run_id, run_files.pieces(tar), limit)
                box = await agent.start(run_id, image, resources.cpus, resources.memory_gb, services)
            except remote.Refused as err:
                raised = _raised(self.server.name, err)
                if new and isinstance(raised, sandbox.SandboxError):
                    raise sandbox.StartFailed(str(raised)) from err
                raise raised from err
        return self._box(box)

    async def find(self, run_id: str) -> sandbox.Sandbox | None:
        async with self._agent() as agent:
            found = await agent.run(run_id)
        if found["why"]:
            raise sandbox.SandboxError(f"{self.server.name}: {found['why']}")
        return self._box(found["sandbox"]) if found["sandbox"] else None

    async def is_running(self, run_id: str) -> bool:
        async with self._agent() as agent:
            return bool((await agent.run(run_id))["running"])

    async def lost_service(self, run_id: str, services: Sequence[str]) -> str:
        async with self._agent() as agent:
            return str((await agent.watch(run_id, services, disk=False))["lost"])

    async def used(self, ref: str, run_id: str) -> tuple[int, int]:
        async with self._agent() as agent:
            seen = await agent.watch(run_id)
        return int(seen["files_bytes"]), int(seen["layer_bytes"])

    async def bring_back(self, run_id: str, ref: str, limit: int) -> bool:
        """Puts the workspace the run left there in place of the one here.

        Raises:
            SandboxError: The server did not send it, or it was refused.
            OverLimit: It holds more than the limit.
            CodeHostError: The run left a git repository inside it, so it never can come.
        """
        async with self._agent() as agent, run_files.spool(ref, run_id) as tar:
            if not (await agent.run(run_id))["files"]:
                return False
            await run_files.keep(tar, agent.files(run_id, limit), limit)
            await asyncio.to_thread(run_files.unpack_back, tar, ref, run_id, limit)
        return True

    async def remove(self, run_id: str, ref: str, peaks: bool, within: float | None = None) -> sandbox.Removed:
        """Removes the run's sandbox and its folder there. The agent reads both peaks whether or not they are asked
        for, in the one call, so `within` holds for both."""
        async with asyncio.timeout(within), self._agent() as agent:
            gone = await agent.remove(run_id)
        if gone["existed"]:
            path = sandbox.log_path_for(ref, run_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(gone["log"], encoding="utf-8")
        return sandbox.Removed(gone["existed"], gone["sandbox_peak_bytes"], gone["database_peak_bytes"])

    def _box(self, found: dict[str, Any]) -> sandbox.Sandbox:
        """A sandbox as the agent tells it. An agent of a newer release may say more of one than this code reads.

        Raises:
            SandboxError: Its proxy is at another address than the server's. The run's grant key goes through that
                proxy, so an agent that was taken over may not name one of its own choice.
        """
        box = sandbox.Sandbox(**{name: found[name] for name in ("name", "url", "token", "proxy", "created")})
        if urlsplit(box.proxy).hostname != urlsplit(f"//{self.server.address}").hostname:
            raise sandbox.SandboxError(
                f"{self.server.name}: its egress proxy answers at {box.proxy}, not at the server's own address. Set "
                "EGRESS_CONTROL_PUBLISH there to its private address"
            )
        return box
