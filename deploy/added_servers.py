"""The servers that hold only task sandboxes, as a deploy works them out (.github/workflows/deploy.yml).

They come and go by an ask alone (src/meta_harness/costs/restart.py). A deploy that answers no ask passes the release
stack the servers Google Cloud lists, so a merge never makes, changes or removes one. One server's trouble stays its
own: a deploy leaves that server as it was, says so, and goes on with the rest.

LISTED is a file of vm_servers' lines (deploy/vm_ssh.sh). WANTED is what `wanted` printed.

    added_servers.py wanted LISTED ANSWER     the servers there should be. ANSWER: what the main server said of the
                                              open ask, a JSON object of names and machine types, or nothing
    added_servers.py vars WANTED KEYS         the release stack's variables for them. KEYS: a file with the key of each
                                              server to make
    added_servers.py guard WANTED             reads a plan of them (terraform show -json), and prints the ones to leave
                                              as they are, each with why, and a Terraform target for each other change
    added_servers.py listed LISTED            the servers in the list, each with its address and machine type
    added_servers.py others LISTED STACK...   reads the state (terraform state list), and prints a Terraform target for
                                              each resource of the release stack but the servers. STACK: its files
    added_servers.py said NAME                the server's name for people

Each prints JSON, but for others and said, which print lines. What else it says to people goes to stderr.
"""

import json
import re
import sys
from pathlib import Path
from typing import Any

NAME = re.compile(r"mh-server-[1-9][0-9]*")
MACHINE_TYPE = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)+")
# What clients.server_key makes.
KEY = re.compile(r"[0-9a-f]{64}")
RESOURCE = "google_compute_instance.server"
DECLARED = re.compile(r'^resource "([\w-]+)" "([\w-]+)"', re.MULTILINE)


def said(name: str) -> str:
    """A server's name for people, the same as run_service/shared.py server_said gives. The deploy job signs in to
    Google Cloud, so it runs nothing from src/, which any merged pull request can change."""
    return "Main server" if name == "mh-vm" else f"Server {name.rpartition('-')[2]}"


def wanted(listed: str, answer: str) -> dict[str, Any]:
    """The servers there should be, each with its machine type, and those to make and to remove. A server that is there
    keeps its machine type: another would stop the task sandboxes on it. An answer that names no servers changes
    nothing."""
    there = {name: one["machine_type"] for name, one in rows(listed).items()}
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


def rows(listed: str) -> dict[str, dict[str, str]]:
    """Each server in the list, with its address and its machine type."""
    split = [line.split("\t") for line in listed.splitlines() if line.strip()]
    return {name: {"address": address, "machine_type": kind} for name, kind, address, *_ in split}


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
        print(
            f"{said(name)} was not made: the main server did not give its key. Run the deploy again.", file=sys.stderr
        )
    return {
        "servers": {name: kind for name, kind in want["servers"].items() if name not in keyless},
        "server_keys": {name: found[name] for name in want["makes"] if name not in keyless},
    }


def guard(plan: dict[str, Any], want: dict[str, Any]) -> dict[str, Any]:
    """What of a plan a deploy may apply. refused: each server it leaves as it is, with why and what to do, for the
    issue. targets: each other server the plan changes, as Terraform's targets.

    It makes a server only when an ask adds it, and removes one only when an ask leaves it out. It never makes one
    again, which would stop the task sandboxes on it. Terraform plans that for one that Google Cloud did not make
    whole."""
    refused, targets = {}, []
    for change in plan.get("resource_changes", []):
        actions = change["change"]["actions"]
        if not change["address"].startswith(f"{RESOURCE}[") or actions == ["no-op"]:
            continue
        name = change["index"]
        repair = (
            f"Delete {name} in Google Cloud, then run the deploy again. A task on it starts again on another server."
        )
        if len(actions) == 2:
            # Its removal needs no more than an ask that leaves it out, which a press of Remove makes.
            refused[name] = (
                f"{said(name)} was left as it was, since the deploy could update it only by making it again. Press "
                "Remove beside it on Scale and cost. It goes once its tasks finish."
            )
        elif actions == ["create"] and name not in want["makes"]:
            refused[name] = (
                f"{said(name)} was left as it was: Google Cloud has it, and Terraform's state does not. {repair}"
            )
        elif actions == ["delete"] and name not in want["removes"]:
            refused[name] = (
                f"{said(name)} was left as it was. Google Cloud's list left it out, and Terraform still found it. "
                "Run the deploy again."
            )
        else:
            targets.append(f"-target={change['address']}")
    return {"refused": refused, "targets": targets}


def others(listed: str, state: str, stack: str) -> list[str]:
    """Each resource of the release stack but the servers, as Terraform's targets, so that a plan with them neither
    reads nor changes a server. One that only the state still holds is among them: the plan removes it. Empty when
    there is no server, in the list or in the state: a plan of the whole stack holds none then."""
    held = [line.strip() for line in state.splitlines() if line.strip()]
    if not rows(listed) and not any(one.startswith(f"{RESOURCE}[") for one in held):
        return []
    named = {f"{kind}.{name}" for kind, name in DECLARED.findall(stack)}
    named |= {re.sub(r"\[[^]]*\]$", "", one) for one in held if not one.startswith("data.")}
    return [f"-target={one}" for one in sorted(named - {RESOURCE})]


def main(command: str, *args: str) -> int:
    """Runs the command the module docstring describes."""
    if command == "said":
        print(said(args[0]))
        return 0
    first = Path(args[0]).read_text()
    if command == "others":
        for target in others(first, sys.stdin.read(), "\n".join(Path(path).read_text() for path in args[1:])):
            print(target)
        return 0
    if command == "wanted":
        made: dict[str, Any] = wanted(first, args[1])
    elif command == "vars":
        made = variables(json.loads(first), Path(args[1]).read_text())
    elif command == "guard":
        made = guard(json.load(sys.stdin), json.loads(first))
    elif command == "listed":
        made = rows(first)
    else:
        print(f"no command {command!r}: read the top of {__file__}", file=sys.stderr)
        return 2
    print(json.dumps(made))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
