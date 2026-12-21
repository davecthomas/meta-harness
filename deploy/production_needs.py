"""Says whether a merge to main has anything to deploy.

Every merge deployed, so a change to a document alone rebuilt the edge and restarted every service on the VM,
under whatever was running. One restarted the planner while it approved a plan, and the goal waited 15 minutes.

Documentation alone needs no deploy: no image is built from it and no service reads it. What counts is
everything that changed since the commit production runs, not since the merge before: a documentation merge
can replace the deploy of a code merge that was still waiting, and then it is the one that must deploy it.

A deploy is skipped only when every answer is known and says so:

- The VM and the edge both run the same commit, and a deploy of that commit passed, its smoke task included.
- No deploy that started after it failed: a failed one may have changed part of what is deployed.
- That commit is an ancestor of this one, and everything changed between them is documentation.

Anything else deploys: when in doubt, it deploys. `docs` reads changed paths on stdin and prints `true` when
all of them are documentation. `needed COMMIT` reads what production runs from the environment (BOOT, IMAGE,
RUNS) and prints `needed=` and `why=` as a job's outputs. `back` prints, the same way, `commit=` and `why=`: the
commit a deploy goes back to when its commit fails its smoke task or its boot (BOOT and IMAGE, read before it moved).
`runs` prints the commit the VM's report (BOOT) says it runs, or nothing.
"""

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable

# Not other Markdown: a skill under config/ is read by the running services. Give both paths of a moved file
# (git diff --no-renames), so one moved here from the code counts as a change to the code.
PREFIXES = ("docs/",)
FILES = ("README.md", "AGENTS.md")
SHA = re.compile(r"[0-9a-f]{40}")
# How a report that failed ends when the VM runs a commit again with every service healthy (deploy/vm/startup.sh).
ROLLED_BACK = re.compile(r"rolled back to ([0-9a-f]{40})$")


def only_docs(paths: list[str]) -> bool:
    """True only for at least one changed path, when every one is documentation that nothing deployed reads."""
    changed = [path.strip() for path in paths if path.strip()]
    return bool(changed) and all(path.startswith(PREFIXES) or path in FILES for path in changed)


def running(boot: str, image: str) -> str:
    """The commit that both the VM (its last boot or update report) and the edge (its image's tag) run. "" when
    either is unknown or failed, or they differ."""
    status, _, vm = boot.strip().partition(" ")
    edge = image.strip().rpartition(":")[2]
    return vm if status == "ok" and SHA.fullmatch(vm) and vm == edge else ""


def vm_runs(boot: str) -> str:
    """The commit the VM runs by its last boot or update report: the one it booted or updated to, or the one a
    failed update or a failed smoke task put it back on. "" when the report names none for certain."""
    status, _, rest = boot.strip().partition(" ")
    if status == "ok":
        return rest if SHA.fullmatch(rest) else ""
    back = ROLLED_BACK.search(rest) if status == "failed" else None
    return back.group(1) if back else ""


def back_to(boot: str, image: str) -> tuple[str, str]:
    """The commit to go back to when a deploy's commit fails, and why. The edge moves only once the VM's commit has
    passed its smoke task, so the edge's commit is the last one that did. The VM's is used only when the edge's is not
    known. ("", why) when neither is."""
    edge = image.strip().rpartition(":")[2]
    edge = edge if SHA.fullmatch(edge) else ""
    vm = vm_runs(boot)
    if edge and vm and vm != edge:
        return edge, f"the VM ran {vm[:8]} and the edge {edge[:8]}: back to the edge's, the last to pass its smoke task"
    if edge:
        ran = "the edge and the VM ran" if vm else "the edge ran"
        return edge, f"back to {edge[:8]}, which {ran}, the last to pass its smoke task"
    if vm:
        return vm, f"the edge's commit could not be read, so back to {vm[:8]}, which the VM ran"
    return "", "neither the edge nor the VM names a commit to go back to"


def deployed(commit: str, runs: list[dict]) -> bool:
    """True when a deploy of the commit passed and none that started later failed. A canceled one counts as
    neither: it was replaced while it waited, before it changed anything. runs: the deploy workflow's completed
    runs on main."""
    passed = [str(run["created_at"]) for run in runs if run["head_sha"] == commit and run["conclusion"] == "success"]
    if not passed:
        return False
    fine = ("success", "cancelled", "skipped")
    return all(run["conclusion"] in fine for run in runs if str(run["created_at"]) > max(passed))


def needed(boot: str, image: str, runs: list[dict], changed: Callable[[str], list[str] | None]) -> tuple[bool, str]:
    """Whether to deploy, and why. changed: the paths changed since a commit, or None when it is not an
    ancestor or cannot be compared."""
    commit = running(boot, image)
    if not commit:
        return True, "which commit production runs is not known, so this deploys"
    if not deployed(commit, runs):
        return True, f"no deploy of {commit[:8]} is known to have passed with none failing since, so this deploys"
    paths = changed(commit)
    if paths is None:
        return True, f"what changed since {commit[:8]}, which production runs, is not known, so this deploys"
    if paths and not only_docs(paths):
        return True, f"more than documentation changed since {commit[:8]}, which production runs, so this deploys"
    return False, f"only documentation changed since {commit[:8]}, which production runs, so nothing deploys"


def changed_since(commit: str, head: str) -> list[str] | None:
    """The paths changed from the commit to head, both of a moved file's. None when the commit is not head's
    ancestor, or git cannot say."""
    if subprocess.run(["git", "merge-base", "--is-ancestor", commit, head], capture_output=True).returncode:
        return None
    diff = ["git", "-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", commit, head]
    found = subprocess.run(diff, capture_output=True, text=True)
    return None if found.returncode else found.stdout.splitlines()


def main(args: list[str]) -> None:
    if args[:1] == ["docs"]:
        print("true" if only_docs(sys.stdin.read().splitlines()) else "false")
        return
    if args[:1] == ["runs"]:
        print(vm_runs(os.environ.get("BOOT", "")))
        return
    if args[:1] == ["back"]:
        commit, why = back_to(os.environ.get("BOOT", ""), os.environ.get("IMAGE", ""))
        print(f"commit={commit}\nwhy={why}")
        return
    try:
        runs = json.loads(os.environ.get("RUNS") or "[]")
        answer, why = needed(
            os.environ.get("BOOT", ""), os.environ.get("IMAGE", ""), runs, lambda since: changed_since(since, args[1])
        )
    except (ValueError, KeyError, TypeError, IndexError) as err:
        answer, why = True, f"what production needs could not be worked out ({type(err).__name__}), so this deploys"
    print(f"needed={'true' if answer else 'false'}\nwhy={why}")


if __name__ == "__main__":
    main(sys.argv[1:])
