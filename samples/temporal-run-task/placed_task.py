"""What the server step's whole task needs of the scheduler (stack.sh run, DEMO=server).

    python placed_task.py add ADDRESS              tell the scheduler of a server whose sandbox agent answers at ADDRESS,
                                                   and wait until the next run goes there
    python placed_task.py ran TASK_ID OTHER_RUNS   check that each run of the task was there, and that nothing of it is
                                                   left in OTHER_RUNS, that server's folder of runs
    python placed_task.py remove                   take the server away again

The scheduler looks at a server once an event says that it is there, and it needs the MH_SERVERS_KEY and the
MH_MAX_SANDBOXES this has.
"""

import asyncio
import sys
import time
from pathlib import Path

from meta_harness import clients
from meta_harness.run_service import run_server
from meta_harness.run_service.shared import run_id_for
from meta_harness.scheduler import servers, slots
from meta_harness.work import Work

NAME = "mh-server-1"
READY_SECONDS = 60


def log(text: str) -> None:
    print(f"[server] {text}", flush=True)


def tell() -> None:
    """Tells the scheduler that the servers changed, as a deploy's command does (mh deploy servers)."""
    events = clients.events("scheduler")
    servers.tell_changes(events)
    events.flush()
    events.close(0)


def remove() -> None:
    servers.remove(NAME)
    tell()


def add(address: str) -> None:
    # A check that was cut off may have left it there, and a server that is there is not added again.
    servers.remove(NAME)
    servers.add(NAME, address)
    tell()
    deadline = time.monotonic() + READY_SECONDS
    while (goes_to := servers.places(slots.standing().on, 100).best()) != NAME:
        if time.monotonic() > deadline:
            log(
                f"the next run still goes to {goes_to} after {READY_SECONDS} seconds. The scheduler has to run with this "
                "check's MH_SERVERS_KEY and MH_MAX_SANDBOXES: stop your own services (make stop), then run it again"
            )
            sys.exit(1)
        time.sleep(1)
    log(f"the scheduler's look found {NAME} ready, and it has the most free places")


def ran(task_id: str, other_runs: str) -> None:
    # Its coding run, then its review's.
    for number in (1, 2):
        run_id = run_id_for(task_id, number)
        server = asyncio.run(run_server.of(run_id))
        if server is None or server.name != NAME:
            log(f"expected {run_id} to be on {NAME}, and its row says {server}")
            sys.exit(1)
    left = [str(path) for path in Path(other_runs).glob("*/*")]
    if left:
        log(f"expected nothing of the task to be left on {NAME}: {left}")
        sys.exit(1)
    log(f"both runs of {task_id} were on {NAME}, and nothing of them is left there")


if __name__ == "__main__":
    with Work.for_deployment("the end-to-end check of a second server").run():
        {"add": add, "ran": ran, "remove": remove}[sys.argv[1]](*sys.argv[2:])
