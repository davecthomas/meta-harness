"""The servers that hold only task sandboxes, as a deploy works them out (.github/workflows/deploy.yml).

They come and go by an ask alone (src/meta_harness/costs/restart.py). A deploy that answers no ask passes the release
stack the servers Google Cloud lists, so a merge never makes, changes or removes one.

    added_servers.py wanted LISTED ANSWER     the servers there should be. LISTED: a file of vm_servers' lines
                                              (deploy/vm_ssh.sh). ANSWER: what the main server said of the open ask, a
                                              JSON object of names and machine types, or nothing
    added_servers.py vars WANTED KEYS         the release stack's variables for them. KEYS: a file with the key of each
                                              server to make
    added_servers.py guard [WANTED]           reads a plan (terraform show -json) and refuses one that makes or removes
                                              a server that WANTED does not. With no WANTED it may do neither
    added_servers.py there                    reads the state (terraform show -json) and prints the servers in it, each
                                              with its address and machine type

Each prints JSON, but for guard, which prints why it refuses a plan and exits 1. What it says to people goes to stderr.
"""

import json
import re
import sys
from pathlib import Path
from typing import Any

import platform_guard

NAME = re.compile(r"mh-server-[1-9][0-9]*")
MACHINE_TYPE = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)+")
# What clients.server_key makes.
KEY = re.compile(r"[0-9a-f]{64}")
RESOURCE = "google_compute_instance.server["


def wanted(listed: str, answer: str) -> dict[str, Any]:
    """The servers there should be, each with its machine type, and those to make and to remove. A server that is there
    keeps its machine type: another would stop the task sandboxes on it. An answer that names no servers changes
    nothing."""
    there = {line.split("\t")[0]: line.split("\t")[1] for line in listed.splitlines() if line.strip()}
    asked = _servers(answer) if answer.strip() else there
    if asked is None:
        print(
            f"the main server answered {answer!r}, which names no servers, so the ones there are stay", file=sys.stderr
        )
        asked = there
    return {
        "servers": {name: there.get(name, machine_type) for name, machine_type in sorted(asked.items())},
        "makes": sorted(asked.keys() - there.keys()),
        "removes": sorted(there.keys() - asked.keys()),
    }


def _servers(answer: str) -> dict[str, str] | None:
    """The servers an answer names, each with its machine type. None when it is anything else."""
    try:
        asked = json.loads(answer)
    except ValueError:
        return None
    if not isinstance(asked, dict):
        return None
    sound = all(NAME.fullmatch(name) and MACHINE_TYPE.fullmatch(str(kind)) for name, kind in asked.items())
    return asked if sound else None


def variables(want: dict[str, Any], keys: str) -> dict[str, Any]:
    """The release stack's variables. A server to make that has no key is left out, since the main server could not
    call it."""
    try:
        found = json.loads(keys)
    except ValueError:
        found = {}
    found = found if isinstance(found, dict) else {}
    keyless = {name for name in want["makes"] if not KEY.fullmatch(str(found.get(name, "")))}
    for name in sorted(keyless):
        print(f"{name} was not made: the main server did not give its key. Run the deploy again.", file=sys.stderr)
    return {
        "servers": {name: kind for name, kind in want["servers"].items() if name not in keyless},
        "server_keys": {name: found[name] for name in want["makes"] if name not in keyless},
    }


def refusals(plan: dict[str, Any], want: dict[str, Any]) -> list[str]:
    """Why a deploy may not apply the plan: one line for each server, empty when it may. A plan that replaces a server
    is refused whatever was asked, since a replacement removes it. The rule for what a deploy may not delete is
    platform_guard's."""
    reasons = []
    for change in plan.get("resource_changes", []):
        if not change["address"].startswith(RESOURCE):
            continue
        actions, name = change["change"]["actions"], change["index"]
        if actions == ["create"] and name not in want.get("makes", []):
            why = f"the plan makes {name}, which nobody asked for"
            if name in want.get("servers", {}):
                why = f"Google Cloud has {name} and Terraform's state does not. Delete {name} in Google Cloud"
            reasons.append(why)
        elif actions != ["delete"] or name not in want.get("removes", []):
            reasons += platform_guard.refusals({"resource_changes": [change]})
    return reasons


def there(state: dict[str, Any]) -> dict[str, dict[str, str]]:
    """The servers in the state, each with its address and its machine type. Nothing else of the state is read: it holds
    their keys."""
    resources = state.get("values", {}).get("root_module", {}).get("resources", [])
    return {
        one["index"]: {
            "address": one["values"]["network_interface"][0]["network_ip"],
            "machine_type": one["values"]["machine_type"],
        }
        for one in resources
        if one["address"].startswith(RESOURCE)
    }


def main(command: str, *args: str) -> int:
    """Runs the command the module docstring describes."""
    if command == "guard":
        reasons = refusals(json.load(sys.stdin), json.loads(Path(args[0]).read_text()) if args else {})
        for reason in reasons:
            print(f"refused: {reason}")
        return 1 if reasons else 0
    if command == "wanted":
        made: dict[str, Any] = wanted(Path(args[0]).read_text(), args[1])
    elif command == "vars":
        made = variables(json.loads(Path(args[0]).read_text()), Path(args[1]).read_text())
    else:
        made = there(json.load(sys.stdin))
    print(json.dumps(made))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
