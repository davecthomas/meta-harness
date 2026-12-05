"""The repo registry: the repos the meta-harness may change, each with its tracker and default checks.

The registry is deployment data, not code: config/repos.json ships empty.
A deployment supplies its own as MH_REPOS_CONFIG, or locally as
config/repos.local.json (git ignores it; config/repos.example.json shows the
shape). With MH_CONFIG_SOURCE=db the registry is the active `repos` version
an operator edits in the console, seeded from that file.
"""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from meta_harness.run_service.paths import REPO_ROOT
from meta_harness import environment


@dataclass(frozen=True)
class Repo:
    name: str
    tracker: str
    default_checks: list[str]
    # The check on a merge to the base branch that says the change is live, such as a deploy's job; "" for none.
    deploy_check: str = ""


def registry_path() -> Path:
    configured = environment.MH_REPOS_CONFIG()
    if configured:
        return Path(configured)
    local = REPO_ROOT / "config" / "repos.local.json"
    return local if local.is_file() else REPO_ROOT / "config" / "repos.json"


def registry() -> dict[str, Repo]:
    from meta_harness.config import store

    if store.from_database():
        return _parse(store.active_document("repos")[1])
    return _file_registry()


@cache
def _file_registry() -> dict[str, Repo]:
    return _parse(json.loads(registry_path().read_text(encoding="utf-8")))


def _parse(loaded: dict) -> dict[str, Repo]:
    return {
        name.lower(): Repo(
            name,
            spec.get("tracker", "github"),
            list(spec.get("default_checks", [])),
            str(spec.get("deploy_check") or "").strip(),
        )
        for name, spec in loaded["repos"].items()
    }


def get(name: str) -> Repo | None:
    return registry().get(name.lower())


# A check whose name says it deploys: "deploy", "deploy to Google Cloud", "Deploy production".
DEPLOYS = re.compile(r"\bdeploy", re.IGNORECASE)


def found_deploy_check(names: Iterable[str]) -> str:
    """The check among these that deploys the repo, found by its name, for a repo whose settings name none:
    the one check whose name says it deploys. "" when none does, or more than one does, since Muxxy would only
    be guessing which of them says a change is live."""
    deploying = sorted({name for name in names if DEPLOYS.search(name)})
    return deploying[0] if len(deploying) == 1 else ""


def settings(name: str) -> Repo:
    """A repo's settings for the work being done now: the registry's, with the checks and the deploy check the
    user the work is for set for this repo themselves (meta_harness/overrides.py). A repo the registry does not
    list has only what that user set: no checks and no deploy check, where they set none."""
    from meta_harness import overrides

    listed = get(name) or Repo(name, "github", [])
    mine = (overrides.current().get("repos") or {}).get(name.lower()) or {}
    checks, deploy = mine.get("default_checks"), mine.get("deploy_check")
    return Repo(
        listed.name,
        listed.tracker,
        [str(c) for c in checks] if checks is not None else listed.default_checks,
        str(deploy).strip() if deploy is not None else listed.deploy_check,
    )
