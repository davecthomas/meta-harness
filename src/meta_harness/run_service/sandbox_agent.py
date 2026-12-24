"""The sandbox agent: what the main server asks of a server that holds only task sandboxes.

    PUT    /v1/runs/{run_id}/files   the run's files, a tar of its workspace, its clone's git folder and the repos it
                                     reads (run_files.py). Changes nothing when they are here already, with or without
                                     its sandbox, so a run that is taken up again never loses its work
    POST   /v1/runs/{run_id}/start   {"image", "cpus", "memory_gb", "services"}: starts the run's sandbox or finds it.
                                     Answers its name, url, token and proxy. Its files are sent first
    GET    /v1/runs/{run_id}         the run's sandbox, whether it runs, why it cannot be used, whether its files are here
    GET    /v1/runs/{run_id}/watch   why the run cannot go on, when a service it was given stopped, and what it holds on
                                     disk (?services=, ?disk=)
    GET    /v1/runs/{run_id}/files   the run's workspace, a tar sent as it is packed (?limit_bytes=)
    DELETE /v1/runs/{run_id}         removes the sandbox and the run's folder. Answers the harness server's log and the
                                     peak memory of both containers
    POST   /v1/look                  {"runs": [...]}, every run placed on this server: whether it is ready, its room and
                                     its disk. Removes what is here of a run that every look has left out for a while
    GET    /health

Each call can be sent twice: the second changes nothing more and answers the same. The Docker work is sandbox.py's, as
on the main server. This module adds the calls, the lock that keeps two calls about one run apart, and the look.

It is called with this server's own key and no other's (MH_SERVICE_KEYS, clients.server_key). It calls no other Muxxy
service, takes no command, mount or Docker argument, and pulls no image. It stops at startup when it is given a secret
that would let whoever takes over this server do more than run its sandboxes (environment.secrets).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal
from weakref import WeakValueDictionary

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

from meta_harness import auth, environment, errors, inbound, passes, said
from meta_harness.config import kinds
from meta_harness.costs import machine
from meta_harness.run_service import run_files, run_folders, sandbox
from meta_harness.run_service.paths import deployed_commit
from meta_harness.run_service.shared import WORKFLOW_ID_PREFIX, ref_for

log = logging.getLogger("meta_harness.run_service.sandbox_agent")

# A run's id, as shared.run_id_for makes it: its task's workflow id, which is the task's id or the sample's
# run-task-<ref>, and its number. The ref and run-<number> are its two folders, so neither may lead out of one.
RUN_ID = re.compile(rf"(?:{WORKFLOW_ID_PREFIX})?(?P<ref>[A-Za-z0-9][A-Za-z0-9._-]*):run-[0-9]+")
# An image's name, which Docker is given as an argument: it starts with no dash and holds no space.
IMAGE_NAME = r"^[a-z0-9][A-Za-z0-9._/:@-]*$"
# How long every look must have left a run out before what is here of it is removed. One list can be wrong, or older
# than a run that has just been placed here.
LEFT_OVER_SECONDS = 300.0
# How many removals' answers are kept for a call that is sent again. Each holds a whole log.
REMOVALS_KEPT = 20
# What a run's folder is named while it is deleted. No run's folder starts with a dot (RUN_ID).
GONE = ".gone-"


class AgentSettings(errors.SettingError):
    """The sandbox agent may not start as this server's environment is."""


def check_settings() -> dict[str, str]:
    """This server's one key, with its label, once the environment is what the agent may start with.

    Raises:
        AgentSettings: It holds a secret of the main server's, or not exactly one key.
        ConfigError: MH_MAX_SANDBOXES is not a positive whole number.
    """
    if held := [setting.name for setting in environment.secrets() if setting()]:
        raise AgentSettings(
            f"The task sandbox agent does not start while {' and '.join(held)} is set: only the main server may hold it.",
            "Take it out of this server's environment, then start the agent again.",
        )
    keys = auth.keys_from_env("MH_SERVICE_KEYS")
    if len(keys) != 1:
        raise AgentSettings(
            f"MH_SERVICE_KEYS holds {len(keys)} keys, and the task sandbox agent takes one.",
            "Set it to control:<this server's key>, then start the agent again.",
        )
    kinds.sandbox_ceiling()
    return keys


@dataclass(frozen=True)
class Run:
    """The run a call is about. Its id holds its task's ref (shared.run_id_for)."""

    id: str
    ref: str

    @property
    def folder(self) -> Path:
        return run_files.folder_of(self.ref, self.id)


def _run(run_id: str) -> Run:
    # The ref is read as every part of the run service reads it (shared.ref_for), then held to the pattern.
    ref = ref_for(run_id.rpartition(":")[0])
    if not (found := RUN_ID.fullmatch(run_id)) or found["ref"] != ref:
        raise errors.YoursToFix(f"{run_id!r} is not a run's id.", "Send it as <task id>:run-<number>.")
    return Run(run_id, ref)


class StartIn(BaseModel):
    """What a run's sandbox is started with. Everything else about it is sandbox.py's."""

    image: str = Field(max_length=300, pattern=IMAGE_NAME)
    cpus: float = Field(gt=0, le=1024)
    memory_gb: float = Field(gt=0, le=4096)
    services: list[Literal["postgres"]] = []


class LookIn(BaseModel):
    """Every run placed on this server. The list has no default: one that was left out is not an empty one."""

    runs: list[str]


Limit = Annotated[int, Query(gt=0)]


def create_app(
    service_keys: dict[str, str] | None = None, size: Callable[[], machine.Size | None] = machine.current
) -> FastAPI:
    """The agent. service_keys: this server's key, from the environment when left out. size: reads the machine type."""
    keys = check_settings() if service_keys is None else service_keys
    locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
    # What each of the last DELETEs answered, so one that is sent again answers the same, however many looks came in
    # between. A run whose files come here again is no longer among them.
    removed: dict[str, dict[str, Any]] = {}
    # When each run here that the last look left out was first left out, by its folder. In memory, so an agent that
    # starts again counts from its first look.
    missing: dict[Path, float] = {}
    # What does not change while the agent runs, once a look has read it.
    known: dict[str, str] = {}

    def one_at_a_time(run_id: str) -> asyncio.Lock:
        """The run's lock: a call sent again must not meet the first one half done."""
        return locks.setdefault(run_id, asyncio.Lock())

    async def remove(run: Run) -> dict[str, Any]:
        """Removes a run's sandbox, then its folder, and says what is known only now. The folder stays while the sandbox
        does, so a later look finds both.

        Raises:
            SandboxError: Docker did not remove the sandbox.
        """
        gone = await sandbox.at().remove(run.id, run.ref, peaks=True)
        if await sandbox.exists(run.id):
            raise sandbox.SandboxError(f"docker did not remove {sandbox.container_name(run.id)}")
        kept = sandbox.log_path_for(run.ref, run.id)
        text = await asyncio.to_thread(kept.read_text, encoding="utf-8") if gone.existed else ""
        await asyncio.to_thread(_delete, run.folder)
        return {
            "existed": gone.existed,
            "log": text,
            "sandbox_peak_bytes": gone.sandbox_peak,
            "database_peak_bytes": gone.database_peak,
        }

    async def remove_left_over(placed: set[Path]) -> None:
        """Removes what is here of each run that every look has left out for LEFT_OVER_SECONDS. A run that a call is
        about is left for the next look. placed: the folders of the runs placed on this server."""
        now = time.monotonic()
        await passes.part("delete what a removed run left", partial(asyncio.to_thread, _delete_what_was_left))
        here = await asyncio.to_thread(_folders)
        for folder in [folder for folder in missing if folder in placed or folder not in here]:
            del missing[folder]
        over = [folder for folder in here - placed if now - missing.setdefault(folder, now) >= LEFT_OVER_SECONDS]
        # A folder does not say whether its run's id has the sample's prefix, and the run's containers are named by it.
        ids = await sandbox.runs_with_containers() if over else set()
        runs = {run.folder: run for run in map(_run, filter(RUN_ID.fullmatch, ids))}
        for folder in over:
            run = runs.get(folder) or _run(f"{folder.parent.name}:{folder.name}")
            lock = one_at_a_time(run.id)
            if lock.locked():
                continue
            async with lock:
                if await passes.part("remove a left over task sandbox", partial(remove, run)):
                    log.info("removed the task sandbox and files of run %s, which is not placed here", run.id)

    app = FastAPI(title="Muxxy task sandbox agent", dependencies=[Depends(auth.held_to_table)])
    said.install_scrubber(app)
    api = APIRouter(prefix="/v1", dependencies=[Depends(inbound.identify(keys))])

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @api.put("/runs/{run_id}/files")
    async def put_files(request: Request, limit_bytes: Limit, run: Run = Depends(_run)) -> dict:
        async with one_at_a_time(run.id):
            if run_files.are_here(run.ref, run.id):
                async for _ in request.stream():
                    pass
                return {"kept": False}
            removed.pop(run.id, None)
            async with run_files.spool(run.ref, run.id) as tar:
                try:
                    await run_files.keep(tar, request.stream())
                except ClientDisconnect as err:
                    raise run_files.FilesError("The run's files stopped arriving.", "Send them again.") from err
                await asyncio.to_thread(run_files.unpack_out, tar, run.ref, run.id, limit_bytes)
            return {"kept": True}

    @api.post("/runs/{run_id}/start")
    async def start(body: StartIn, run: Run = Depends(_run)) -> dict:
        async with one_at_a_time(run.id):
            # On no files its sandbox would start in an empty folder, which would come back as all of them deleted.
            inbound.found(run if run_files.are_here(run.ref, run.id) else None, "run")
            removed.pop(run.id, None)
            # Docker pulls a run's database image when it is missing (sandbox.database_args), and here it may not.
            if "postgres" in body.services and not await sandbox.has_image(sandbox.DATABASE_IMAGE):
                raise sandbox.ImageMissing(
                    f"the image {sandbox.DATABASE_IMAGE} is not on this server. Start mh-images on it, which pulls it"
                )
            resources = sandbox.Resources(cpus=body.cpus, memory_gb=body.memory_gb)
            return asdict(await sandbox.at().ensure(run.id, run.ref, body.image, resources, tuple(body.services)))

    @api.get("/runs/{run_id}")
    async def read(run: Run = Depends(_run)) -> dict:
        box, why = None, ""
        try:
            box = await sandbox.at().find(run.id)
        except sandbox.SandboxError as err:
            why = str(err)
        return {
            "sandbox": asdict(box) if box else None,
            "running": await sandbox.at().is_running(run.id),
            "why": why,
            "files": run_files.are_here(run.ref, run.id),
        }

    @api.get("/runs/{run_id}/watch")
    async def watch(
        run: Run = Depends(_run),
        services: Annotated[list[Literal["postgres"]], Query()] = [],
        disk: bool = True,
    ) -> dict:
        lost = await sandbox.at().lost_service(run.id, services)
        files, layer = await sandbox.at().used(run.ref, run.id) if disk else (None, None)
        return {"lost": lost, "files_bytes": files, "layer_bytes": layer}

    @api.get("/runs/{run_id}/files")
    async def get_files(limit_bytes: Limit, run: Run = Depends(_run)) -> StreamingResponse:
        async def packed() -> AsyncGenerator[bytes, None]:
            # Until the last piece has gone: a removal in between would send a tar with files left out, and whole.
            async with one_at_a_time(run.id):
                inbound.found(run if run_files.are_here(run.ref, run.id) else None, "run")
                async with contextlib.aclosing(run_files.pack_back(run.ref, run.id, limit_bytes)) as pieces:
                    async for piece in pieces:
                        yield piece

        tar = packed()
        # What the files cannot come back for is found before the first piece, so it is this call's own answer.
        return _Sent(await anext(tar), tar, run.id)

    @api.delete("/runs/{run_id}")
    async def delete(run: Run = Depends(_run)) -> dict:
        async with one_at_a_time(run.id):
            if run.id not in removed:
                removed[run.id] = await remove(run)
                for oldest in list(removed)[:-REMOVALS_KEPT]:
                    del removed[oldest]
            return removed[run.id]

    @api.post("/look")
    async def look(body: LookIn) -> dict:
        placed = {_run(run_id).folder for run_id in body.runs}
        passes.once("left over task sandboxes", remove_left_over(placed))
        if "commit" not in known:
            known["commit"] = await asyncio.to_thread(deployed_commit) or ""
        if "machine_type" not in known:
            # Not known off Google Cloud, nor when its metadata server does not answer: the next look asks again.
            with contextlib.suppress(errors.OutsideError):
                if found := await asyncio.to_thread(size):
                    known["machine_type"] = found.machine_type
        total, _, free = await asyncio.to_thread(shutil.disk_usage, _disk())
        why = await sandbox.not_ready()
        if not why and free / total < run_folders.LOW_FREE:
            why = "its disk is almost full"
        return {
            "ready": not why,
            "why": why,
            "room": kinds.sandbox_ceiling(),
            "machine_type": known.get("machine_type", ""),
            "commit": known["commit"],
            "disk_free_bytes": free,
            "disk_bytes": total,
        }

    app.include_router(api)
    return app


class _Sent(StreamingResponse):
    """A run's tar, sent as it is packed, and closed however the sending ends, since the run's lock is held until then.
    Files that change while they are read stop it with no end to the tar, which the main server reads as cut short."""

    def __init__(self, first: bytes, rest: AsyncGenerator[bytes, None], run_id: str) -> None:
        async def pieces() -> AsyncIterator[bytes]:
            yield first
            try:
                async for piece in rest:
                    yield piece
            except run_files.FilesError as err:
                log.warning("the files of run %s stopped on their way: %s", run_id, err, extra={"problem": "work"})

        super().__init__(pieces(), media_type="application/x-tar")
        self.rest = rest

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async with contextlib.aclosing(self.rest):
            await super().__call__(scope, receive, send)


def _disk() -> Path:
    """A folder on the disk the runs' files are on, before the first run made theirs too."""
    folder = sandbox.RUNS_DIR
    while not folder.is_dir():
        folder = folder.parent
    return folder


def _delete(folder: Path) -> None:
    """Deletes a run's folder, and its task's when that was the last run in it. The folder first gets a name that is no
    run's, in one step: a deletion that is cut off half way must not leave part of a workspace that counts as the run's
    files (run_files.are_here), since its sandbox would start in it and the rest would come back as deleted.

    Raises:
        SandboxError: It could not be deleted.
    """
    if folder.is_dir():
        gone = folder.with_name(f"{GONE}{folder.name}-{uuid.uuid4().hex[:8]}")
        try:
            folder.rename(gone)
            # Its age says when the deletion began (_delete_what_was_left).
            os.utime(gone)
            run_files.delete(gone)
        except OSError as err:
            raise sandbox.SandboxError(f"the files of the run could not be deleted: {err}") from err
    with contextlib.suppress(OSError):
        folder.parent.rmdir()


def _delete_what_was_left() -> None:
    """Deletes what a deletion that was cut off, or that failed, left behind, once it is old enough that none is still
    at work on it.

    Raises:
        SandboxError: Some of it could not be deleted. The rest was.
    """
    before = time.time() - LEFT_OVER_SECONDS
    kept = []
    for gone in sandbox.RUNS_DIR.glob(f"*/{GONE}*"):
        try:
            if gone.stat().st_mtime < before:
                run_files.delete(gone)
                with contextlib.suppress(OSError):
                    gone.parent.rmdir()
        except FileNotFoundError:
            # Another deletion ended it.
            continue
        except OSError as err:
            kept.append(f"{gone.parent.name}/{gone.name}: {str(err)[: run_files.NAME_SHOWN]}")
    if kept:
        raise sandbox.SandboxError(f"what a removed run left could not be deleted: {'; '.join(kept[:3])}")


def _folders() -> set[Path]:
    """The folder of each run that has one here."""
    return {
        folder
        for folder in sandbox.RUNS_DIR.glob("*/*")
        if folder.is_dir() and RUN_ID.fullmatch(f"{folder.parent.name}:{folder.name}")
    }
