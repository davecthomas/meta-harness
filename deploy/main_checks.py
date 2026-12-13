"""Main's checks at a merged commit: which of them have nothing left to prove, and the deploy's wait for the rest.

Main skips a check (`settled`, which checks_scope.py asks) in two cases:

- It passed on the pull request that merged the commit, on the same files. A pull request that was up to date with main
  merges exactly the files its last commit held, so running the check again proves nothing new.
- The merged change cannot alter it, as checks_scope.py says, and it passed or was skipped on the commit before.

So a check skipped on main is one that main passes. A check that failed on the commit before, or still runs there, runs
again: a change to the console alone never hides a control plane that an earlier merge broke.

The deploy waits here until each check has passed or been skipped at its commit. `python3 deploy/main_checks.py
<commit>` ends with 1 when one did not, and lists it in failed-checks.txt for the issue the deploy opens.

When in doubt, the check runs: for a commit pushed by hand, when main moved under the pull request, and when GitHub
cannot be read.
"""

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

# The checks main runs and a deploy needs, by their jobs' names.
REQUIRED = (
    "control plane tests",
    "console web app",
    "zero-cost end-to-end check",
    "harness server tests",
    "sandbox runs this repo's checks",
)
# How often GitHub is asked again when it does not answer, the first wait between tries, which doubles, and how long
# one read may take.
TRIES = 4
RETRY_SECONDS = 2.0
READ_SECONDS = 30
# The deploy looks at main's checks this often, this many times: 30 minutes in all.
LOOK_SECONDS = 15
LOOKS = 120
FAILED_CHECKS = Path("failed-checks.txt")

Read = Callable[[str], Any]


class Unread(Exception):
    """GitHub did not answer a read in TRIES tries."""


def say(text: str) -> None:
    """Writes a line to the job's log, apart from the script's answer."""
    print(text, file=sys.stderr, flush=True)


def github(path: str) -> Any:
    """GitHub's answer to a read of its API, under the job's token.

    Raises:
        Unread: No try was answered."""
    for tried in range(TRIES):
        if tried:
            time.sleep(RETRY_SECONDS * 2 ** (tried - 1))
        try:
            done = subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True, timeout=READ_SECONDS)
            return json.loads(done.stdout)
        except (subprocess.SubprocessError, ValueError) as err:
            why = str(getattr(err, "stderr", "") or err).strip()
            say(f"GitHub did not answer {path}, try {tried + 1} of {TRIES}: {why}")
    raise Unread(path)


def check_runs(repo: str, sha: str, read: Read) -> list[dict]:
    """The newest run of each check on a commit, which is the one that counts. GitHub leaves out a run that a rerun
    replaced, but not one from before a pull request was closed and reopened, which starts its checks again."""
    runs = read(f"repos/{repo}/commits/{sha}/check-runs?per_page=100")["check_runs"]
    return list({run["name"]: run for run in sorted(runs, key=lambda run: run["id"])}.values())


def ended(runs: list[dict], *ways: str) -> set[str]:
    """The required checks whose run ended in one of these ways. One still running has no conclusion."""
    return {run["name"] for run in runs if run["conclusion"] in ways} & set(REQUIRED)


def on_the_same_files(repo: str, sha: str, read: Read) -> list[dict]:
    """The check runs of the pull request that merged this commit, at its last commit, when that held exactly the
    merged files. None for a commit pushed by hand, and when main moved under the pull request."""
    pulls = read(f"repos/{repo}/commits/{sha}/pulls")
    head = next((pull["head"]["sha"] for pull in pulls if pull.get("merged_at")), "")
    if not head:
        say("no merged pull request for this commit")
        return []
    merged, tested = (read(f"repos/{repo}/git/commits/{commit}")["tree"]["sha"] for commit in (sha, head))
    if merged != tested:
        say(f"main moved under the pull request, so the merged files are not the ones it tested at {head}")
        return []
    say(f"the pull request held exactly these files at {head}")
    return check_runs(repo, head, read)


def settled(repo: str, sha: str, before: str, unaltered: Collection[str], read: Read = github) -> list[str]:
    """The checks main has no need to run at this commit. before: the commit before it on main. unaltered: the checks
    the merged change cannot alter. None when GitHub cannot be read."""
    try:
        found = ended(on_the_same_files(repo, sha, read), "success")
        if set(unaltered) - found:
            found |= ended(check_runs(repo, before, read), "success", "skipped") & set(unaltered)
    except Unread:
        say("what has passed already could not be read: every check runs")
        return []
    return [name for name in REQUIRED if name in found]


def wait(repo: str, sha: str, read: Read = github, pause: Callable[[float], None] = time.sleep) -> int:
    """Waits until each required check has passed or been skipped at this commit on main. 0 when they all have, and 1
    when one did not pass or they took too long, which FAILED_CHECKS then says."""
    for look in range(LOOKS):
        if look:
            pause(LOOK_SECONDS)
        try:
            runs = check_runs(repo, sha, read)
        except Unread:
            continue  # GitHub is asked again at the next look
        passed = ended(runs, "success", "skipped")
        failed = [r for r in runs if r["name"] in REQUIRED and r["name"] not in passed and r["status"] == "completed"]
        if failed:
            lines = "".join(f"- {run['name']}: {run['conclusion']}, {run['html_url']}\n" for run in failed)
            FAILED_CHECKS.write_text(lines)
            say(f"a check did not pass on main:\n{lines}")
            return 1
        if passed == set(REQUIRED):
            say("every check has passed, here or before this commit")
            return 0
    FAILED_CHECKS.write_text(f"The checks did not finish in {LOOKS * LOOK_SECONDS // 60} minutes.\n")
    say(FAILED_CHECKS.read_text())
    return 1


if __name__ == "__main__":
    sys.exit(wait(os.environ["GITHUB_REPOSITORY"], sys.argv[1]))
