"""The repo registry: the repos the meta-harness may change, each with its tracker and default checks.

The registry is deployment data, not code: config/repos.json ships empty.
A deployment supplies its own as MH_REPOS_CONFIG, or locally as
config/repos.local.json (git ignores it; config/repos.example.json shows the
shape). With MH_CONFIG_SOURCE=db the registry is the active `repos` version
an operator edits in the console, seeded from that file.

A repo's entry may also hold the settings a sysadmin sets for that repo alone, on the Repos page's Settings tab:
`file_headers` (whether a run's new files there take a header) and its theme labels, `themes` and `default_theme`.
Each is left out for "as the deployment": the files under config/ and the Advanced settings then decide
(provenance_headers.wanted, themes._entry). A key under a repo's name registers that repo, so Muxxy copies nothing
into the document: a repo gets these keys only when a sysadmin sets them. A stored value Muxxy cannot use reads as
left out: it is logged and listed in what needs the operator until a sysadmin saves one it can (fallback.py), and
stops no service. The planner checks every repo's at startup (`check_settings`).
"""

import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from meta_harness.run_service.paths import REPO_ROOT
from meta_harness import environment, fallback

log = logging.getLogger("meta_harness.settings")

# The keys of a repo's entry a sysadmin sets for that repo alone, beside its checks.
FILE_HEADERS, THEMES, DEFAULT_THEME = "file_headers", "themes", "default_theme"
# Where a sysadmin fixes one (problems.FIX_AT): the repos page of Configuration, which the Repos page's Settings tab
# shows. A repo's name cannot sit in a place, so the place names no setting.
PLACE = "config:repos"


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
    return _parse(_file_document())


def _file_document() -> dict[str, Any]:
    return json.loads(registry_path().read_text(encoding="utf-8"))


def _document() -> dict[str, Any]:
    """The repos document as services read it: the active version, or the deployment's file, read on each use."""
    from meta_harness.config import store

    return store.active_document("repos")[1] if store.from_database() else _file_document()


def _listed() -> dict[str, Any]:
    """The repos the document lists, by name, for reading a repo's own settings: {} when the document cannot be read,
    so the deployment's settings apply, as they do for a setting left out. Never raises."""
    try:
        listed = _document().get("repos") or {}
    except Exception:  # noqa: BLE001 - an unreadable document reads as no repo setting of its own
        return {}
    return listed if isinstance(listed, dict) else {}


def entry(name: str) -> dict[str, Any]:
    """A registered repo's entry in the repos document, as stored; {} for a repo it does not list, or when the
    document cannot be read."""
    listed = _listed()
    found = next((spec for key, spec in listed.items() if key.lower() == name.lower()), {})
    return found if isinstance(found, dict) else {}


def own_problems(name: str, spec: dict[str, Any]) -> list[str]:
    """What is wrong with the settings a repo's entry holds for that repo alone (FILE_HEADERS, THEMES,
    DEFAULT_THEME), each reason starting with the repo's name, as the repos check says it."""
    from meta_harness.planner import themes

    found = []
    if FILE_HEADERS in spec and not isinstance(spec[FILE_HEADERS], bool):
        found.append(f"{name}: file_headers must be true or false, or left out for the deployment's")
    found += [f"{name}: {problem}" for problem in _theme_problems(spec, themes)]
    return found


def _theme_problems(spec: dict[str, Any], themes: Any) -> list[str]:
    if THEMES not in spec and DEFAULT_THEME not in spec:
        return []
    if THEMES not in spec:
        return ["default_theme names the label of work no theme covers, so it needs themes. Add a theme, or remove it"]
    return themes.entry_problems(spec, default=DEFAULT_THEME)


def _fell_back(name: str, key: str, given: Any, default: str, reasons: list[str]) -> None:
    """Records a stored value of a repo's own setting that reads as left out, logged and listed in what needs the
    operator the first time this process meets it (fallback.note)."""
    setting = f"repos.{name.lower()}.{key}"
    raw = json.dumps(given, default=str)[:200]
    fix = f"Set {key} for {name} again on Repos, Settings. It applies at once, with no restart"
    if not fallback.note(setting, {"setting": setting, "value": raw, "default": default, "fix": fix}):
        return
    # A setting set wrong is the sysadmin's to fix, not a defect (docs/technical-design.md).
    log.error(
        "the repo setting %s of %s is %s, which Muxxy cannot use (%s): using %s. %s",
        key,
        name,
        raw,
        "; ".join(reasons),
        default,
        fix,
        extra={"problem": "setup", "fix_at": PLACE},
    )


def own_file_headers(name: str) -> bool | None:
    """Whether a run's new files in the repo take a header, as its entry says: None when its entry leaves it out, or
    holds what Muxxy cannot use (logged and listed in what needs the operator), so the deployment's applies."""
    spec = entry(name)
    setting = f"repos.{name.lower()}.{FILE_HEADERS}"
    if FILE_HEADERS not in spec:
        fallback.clear(setting)
        return None
    given = spec[FILE_HEADERS]
    if not isinstance(given, bool):
        _fell_back(name, FILE_HEADERS, given, "the deployment's File headers", ["it must be true or false"])
        return None
    fallback.clear(setting)
    return given


def own_themes(name: str) -> dict[str, Any] | None:
    """The repo's theme labels as its entry sets them, in the shape of an entry of config/theme_labels.json:
    `themes`, and `default` for the label of work none of them covers. None when its entry has no themes, or ones
    Muxxy cannot use (logged and listed in what needs the operator), so the file's apply."""
    from meta_harness.planner import themes

    spec = entry(name)
    setting = f"repos.{name.lower()}.{THEMES}"
    if THEMES not in spec and DEFAULT_THEME not in spec:
        fallback.clear(setting)
        return None
    if reasons := _theme_problems(spec, themes):
        given = {key: spec[key] for key in (THEMES, DEFAULT_THEME) if key in spec}
        _fell_back(name, THEMES, given, "the theme labels in config/theme_labels.json", reasons)
        return None
    fallback.clear(setting)
    found: dict[str, Any] = {"themes": spec[THEMES]}
    if spec.get(DEFAULT_THEME):
        found["default"] = spec[DEFAULT_THEME]
    return found


def as_deployment(advanced_document: dict[str, Any], names: Iterable[str]) -> dict[str, dict[str, Any]]:
    """What each repo gets where its entry leaves its own settings out, by its name in lower case, for the Repos page
    to show as the default: File headers from the repo's entry in config/provenance.json, else File headers in this
    Advanced document, else that setting's default (provenance_headers.wanted); and the repo's themes and default
    label in config/theme_labels.json, none for a repo the file does not name (themes._entry)."""
    from meta_harness.config import advanced
    from meta_harness.planner import themes
    from meta_harness.run_service import provenance_headers

    headers, _ = advanced.resolved(advanced.SETTINGS["file_headers"], advanced_document, {})
    filed_headers = provenance_headers.settings().get("repos") or {}
    filed_themes = themes.settings().get("repos") or {}
    found = {}
    for name in names:
        theme = next((spec for key, spec in filed_themes.items() if key.lower() == name.lower()), {})
        found[name.lower()] = {
            FILE_HEADERS: bool(filed_headers[name]) if name in filed_headers else bool(headers),
            THEMES: list(theme.get("themes") or []),
            DEFAULT_THEME: str(theme.get("default") or ""),
        }
    return found


def check_settings() -> None:
    """Reads every registered repo's own settings once, as the planner starts, so a stored value Muxxy cannot use is
    logged and listed in what needs the operator from the start. Never raises: the deployment's settings apply."""
    for name in _listed():
        own_file_headers(name)
        own_themes(name)


def saved(kind: str) -> None:
    """Reads every repo's own settings again after a save or rollback of the repos, so a fixed value leaves what
    needs the operator at the save. The planner's configuration API calls it."""
    if kind == "repos":
        check_settings()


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
