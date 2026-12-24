"""How many runs the machine holds at once, worked out from its memory: the one place that rule lives.

    python3 -I src/meta_harness/capacity.py           the run slots of the machine it runs on
    python3 -I src/meta_harness/capacity.py server    the same for a server that holds only task sandboxes

The VM's boot (deploy/vm/boot.sh) runs it and writes the answer into MH_MAX_SANDBOXES, the most runs the scheduler
admits. So a change of machine type in deploy/terraform/release/variables.tf is the one edit a resize needs: no
count is written down anywhere else, and none goes stale when the machine changes.

The rule: the machine keeps CONTROL_PLANE_GB for Postgres, Temporal, Redis, the HTTP Gateway, the egress proxy and
the services. Each run takes its sandbox, at the largest harness profile's memory cap, and its own Postgres
(DATABASE_GB). A deploy's smoke task runs beside the most runs the scheduler admits, so one run more must fit.

A server that holds only task sandboxes keeps SYSTEM_GB and no place for a smoke task, which runs on the main server
(`server_room`). Its boot is deploy/vm/boot-server.sh.

It reads only the standard library, so boot runs it with the system's Python before any release is installed.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

# What the machine keeps for everything but the runs.
CONTROL_PLANE_GB = 16
# What a server that holds only task sandboxes keeps: the system, Docker, its sandbox agent and its egress proxy.
SYSTEM_GB = 4
# A run's database: its data is in memory, so this is its disk too (run_service/sandbox.py).
DATABASE_GB = 2
# A run's sandbox when its harness profile names no memory cap.
SANDBOX_GB = 4
# What the kernel reports of a machine type's memory, for a machine this code is not running on: e2-highmem-16's
# 128 GiB showed a MemTotal of 125.8 GiB (2026-12-08). The Scale and cost page works out each size's slots with it.
KERNEL_SHARE = 0.98
PROFILES = Path(__file__).resolve().parents[2] / "config" / "harness_profiles.json"
MEMINFO = Path("/proc/meminfo")


def slots(memory_gib: float, sandbox_gb: float) -> int:
    """The runs a machine with memory_gib holds at once when a sandbox may use sandbox_gb: what the services leave,
    divided by a run's sandbox and database, less one for a deploy's smoke task. Never below 0."""
    per_run = sandbox_gb + DATABASE_GB
    return max(0, math.floor((memory_gib - CONTROL_PLANE_GB) / per_run) - 1)


def server_room(memory_gib: float, sandbox_gb: float) -> int:
    """The runs a server that holds only task sandboxes runs at once, by the same rule: what the system leaves, divided
    by a run's sandbox and database. Never below 0."""
    return max(0, math.floor((memory_gib - SYSTEM_GB) / (sandbox_gb + DATABASE_GB)))


def largest_sandbox_gb(profiles: dict[str, Any]) -> float:
    """The largest memory cap any harness profile gives its sandbox, since any run may use any profile."""
    caps = [float((p.get("resources") or {}).get("memory_gb", SANDBOX_GB)) for p in profiles.values()]
    return max(caps, default=float(SANDBOX_GB))


def machine_gib(meminfo: str) -> float:
    """The machine's memory in GiB, from /proc/meminfo's MemTotal: what the kernel can give, a little under the
    machine type's figure."""
    for line in meminfo.splitlines():
        if line.startswith("MemTotal:"):
            return int(line.split()[1]) / (1024 * 1024)
    raise ValueError("/proc/meminfo has no MemTotal line")


def main(kind: str = "") -> int:
    """Prints the run slots of this machine, for boot.sh, or with "server" the room of one that holds only task
    sandboxes, for boot-server.sh."""
    profiles = json.loads(PROFILES.read_text())["profiles"]
    rule = server_room if kind == "server" else slots
    print(rule(machine_gib(MEMINFO.read_text()), largest_sandbox_gb(profiles)))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:2]))
