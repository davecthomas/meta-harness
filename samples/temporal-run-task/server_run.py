"""The server step of the zero-cost end-to-end check (e2e.sh runs it through stack.sh server-check).

    python server_run.py REF ADDRESS OTHER_RUNS ORIGIN

A run whose task sandbox is on another server. This machine plays both servers: a sandbox agent answers at ADDRESS
with a folder of runs of its own, OTHER_RUNS, and this process is the main server, with RUNS_DIR. They share this
machine's Docker. It makes, over the local bare repo ORIGIN:

  1. each call to the agent, in a run's order, with a database beside the sandbox and changes made in the sandbox;
  2. one whole run of run_harness, against the fake HTTP Gateway, whose change comes back.

It needs MH_SERVERS_KEY, the agent, the gateway, the egress proxy and Postgres, migrated. Exits 0 when all of that happened, and 1 saying
what did not.
"""

import asyncio
import os
import sys
from dataclasses import replace
from pathlib import Path

from temporalio.testing import ActivityEnvironment

from meta_harness import clients, code_hosts, remote
from meta_harness.config.kinds import seed_tiers
from meta_harness.run_service import activities, routing, run_server, sandbox
from meta_harness.run_service.fake_gateway import EXPECTED_TEXT
from meta_harness.run_service.sandbox_agent_client import SandboxAgentClient
from meta_harness.run_service.shared import HarnessRequest, run_id_for, workflow_id_for

GB = 1024**3
# More than an agent takes to act on a look.
LOOK_SECONDS = 3
# What the run's agent would do in its workspace: a new file, one that is run, a twin of it, and one deleted.
CHANGES = "echo made >made.txt && printf '#!/bin/sh\\n' >tool && chmod +x tool && ln tool twin && rm README.md"


def log(text: str) -> None:
    print(f"[server] {text}", flush=True)


def expect(true: object, text: str) -> None:
    """Stops the check unless what text says is true."""
    if not true:
        log(f"expected {text}")
        sys.exit(1)
    log(text)


async def each_call(server: sandbox.Server, ref: str, other_runs: Path, origin: str) -> None:
    run_id, there = run_id_for(workflow_id_for(ref), 1), sandbox.at(server)
    workspace, git_dir = sandbox.workspace_for(ref, run_id), sandbox.git_dir_for(ref, run_id)
    name, folder, services = sandbox.container_name(run_id), other_runs / ref / "run-1", ("postgres",)

    async with clients.sandbox_agent(server) as agent:
        look = await agent.look([run_id])
    # A full disk is this machine's, and no fault of the agent's.
    expect(look["ready"] or look["why"] == "its disk is almost full", f"the look to find the server ready: {look}")
    wrong = SandboxAgentClient(server.address, clients.server_key("mh-server-2"))
    try:
        async with wrong as agent:
            await agent.look([])
        refused = False
    except remote.Refused:
        refused = True
    expect(refused, "another server's key not to open this one's agent")

    await code_hosts.of().clone(origin, workspace, git_dir)
    small = sandbox.Resources(cpus=1, memory_gb=2)
    box = await there.ensure(run_id, ref, sandbox.IMAGE, small, services)
    expect(box.created and (folder / "workspace/README.md").is_file(), f"{name} to start there on the clone")
    again = await there.ensure(run_id, ref, sandbox.IMAGE, small, services)
    expect(not again.created and again.token == box.token, "a second start to find the same sandbox")
    expect(await there.find(run_id) and await there.is_running(run_id), "the sandbox to be found, running")
    expect(await there.lost_service(run_id, services) == "", "its database and its way out to be up")

    code, out = await sandbox.run_in(run_id, CHANGES, 30)
    expect(code == 0, f"the changes to be made in the sandbox {out}")
    files, layer = await there.used(ref, run_id)
    expect(files > 0 and layer >= 0, f"what the run holds on disk: {files} bytes of files, {layer} elsewhere")
    expect((workspace / "README.md").is_file(), "nothing here to change before the files come back")
    expect(await there.bring_back(run_id, ref, GB), "the run's files to come back")
    status = await code_hosts.run_git(git_dir, workspace, "status", "--porcelain")
    changed = sorted(line.split()[-1] for line in status.splitlines())
    expect(changed == ["README.md", "made.txt", "tool", "twin"], f"git to read them as the run's changes: {changed}")
    expect(os.access(workspace / "tool", os.X_OK) and (workspace / "twin").stat().st_nlink == 1, "each file as it was")

    gone = await there.remove(run_id, ref, peaks=True)
    expect(gone.existed and sandbox.log_path_for(ref, run_id).read_text(), "the server's log to be kept here")
    log(f"the most memory used at once: the sandbox {gone.sandbox_peak}, its database {gone.database_peak}")
    expect(not await there.is_running(run_id) and not folder.exists(), "the sandbox and its folder there to be gone")
    async with clients.sandbox_agent(server) as agent:
        expect((await agent.remove(run_id))["existed"], "the removal, sent again, to answer the same")

    left = run_id_for(workflow_id_for(ref), 2)
    await there.ensure(left, ref, sandbox.IMAGE, small, ())
    expect(left in await sandbox.runs_with_containers(), "docker to say which run each container is of")
    async with clients.sandbox_agent(server) as agent:
        await agent.look([])
        await asyncio.sleep(LOOK_SECONDS)
    expect(await there.is_running(left), "one look that leaves a run out to keep its sandbox")
    await there.remove(left, ref, peaks=False)
    expect(not (other_runs / ref / "run-2").exists(), "that run's folder there to be gone")


async def one_run(server: sandbox.Server, ref: str, other_runs: Path, origin: str) -> None:
    env = ActivityEnvironment()
    env.info = replace(env.info, workflow_id=workflow_id_for(ref))
    run_id = run_id_for(env.info.workflow_id, 3)
    first = routing.pinned(seed_tiers()["tiers"][0]["models"][0])
    # What the run's Lease step writes down when the scheduler places it. This check has none to ask.
    await run_server.keep(run_id, server)
    result = await env.run(
        activities.run_harness, HarnessRequest(run_id=run_id, prompt="Write hello.txt.", candidate=first, repo=origin)
    )
    expect(result.status == "FINISHED", f"the run to finish there: {result.status} {result.error or ''}")
    written = sandbox.workspace_for(ref, run_id) / "hello.txt"
    expect(written.is_file() and written.read_text().strip() == EXPECTED_TEXT, "hello.txt to come back")
    expect(not (other_runs / ref / "run-3").exists(), "nothing of the run to be left there")


async def main(ref: str, address: str, other_runs: str, origin: str) -> None:
    server = sandbox.Server("mh-server-1", address)
    await each_call(server, ref, Path(other_runs), origin)
    await one_run(server, ref, Path(other_runs), origin)
    log("a run's files went to another server and came back, and nothing of it is left there")


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:5]))
