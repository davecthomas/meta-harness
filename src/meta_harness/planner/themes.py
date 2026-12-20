"""The theme label of an issue Muxxy files with no goal to take it in, so a person finds the work of one area together.

A review's follow-ups and a security alert are filed with no goal to take them in (follow_ups.py,
security_alerts.py). Each goes to its project's pick-up status (issue_builder.py) under one theme label, such as
`muxxy-console`, and a person takes it into a later goal from there. The labels and the paths each one covers are
kept in one file, config/theme_labels.json, never in code:

- `repos`: for each repo, its `themes`, each a `label` and the `paths` it covers (a folder or a file, from the
  repo's root), and an optional `default`, the label of work none of them covers. A repo with no entry gets no
  theme label.
- `security_alerts`: the label of every security alert's issue, in any repo; "" for none. It is the default of Theme
  label of a security alert on the Advanced settings (config/advanced.py), which a sysadmin changes there.

A registered repo's own theme labels, set on the Repos page's Settings tab, come first: the keys `themes` and
`default_theme` of its entry in the repos document (planner/repos.py `own_themes`). The file's entry is the default
for a repo whose entry leaves them out.

A path belongs to the theme that lists the longest path holding it, so `src/meta_harness/planner/security_alerts.py`
can sit in another theme than the rest of `src/meta_harness/planner`. `check_settings` stops the planner at startup
when the file cannot be read or says something it cannot use.
"""

import json
import re
from typing import Any

from meta_harness.run_service.paths import REPO_ROOT

PATH = REPO_ROOT / "config" / "theme_labels.json"
# A label every tracker takes as one: Jira's hold no space, and a comma would split it in a list.
LABEL = re.compile(r"^[^\s,]{1,50}$")


def settings() -> dict[str, Any]:
    """config/theme_labels.json, read on each use."""
    return json.loads(PATH.read_text(encoding="utf-8"))


def _clean(path: str) -> str:
    return path.strip().removeprefix("./").strip("/")


def label_problem(where: str, label: Any) -> str:
    if isinstance(label, str) and LABEL.match(label):
        return ""
    return f"{where} must be one label of up to 50 characters with no space or comma"


def problems(config: Any) -> list[str]:
    """Each thing wrong with the file's settings, said with what to write instead."""
    if not isinstance(config, dict):
        return ["it must be an object with repos and security_alerts"]
    found = []
    alerts = config.get("security_alerts")
    if alerts != "" and (problem := label_problem("security_alerts", alerts)):
        found.append(f'{problem}, or "" for none')
    repos = config.get("repos")
    if not isinstance(repos, dict):
        return [*found, "repos must map each repo, as owner/name, to its themes"]
    for repo, entry in repos.items():
        if not isinstance(repo, str) or repo.count("/") != 1:
            found.append(f"repos names {repo!r}: name each repo as owner/name")
            continue
        if not isinstance(entry, dict) or not isinstance(entry.get("themes"), list):
            found.append(f"repos.{repo} must have themes, a list of a label and the paths it covers")
            continue
        found += entry_problems(entry, f"repos.{repo}.")
    return found


def entry_problems(entry: dict[str, Any], where: str = "", default: str = "default") -> list[str]:
    """Each thing wrong with one repo's themes: `themes`, a list of a label and the paths it covers, and the label of
    work none of them covers under the key `default`. A path may sit in one theme only. where: what each reason
    names the entry by before the key, such as "repos.owner/name."; the repos document's check gives none, and names
    its default `default_theme`."""
    if not isinstance(entry.get("themes"), list):
        return [f"{where}themes must be a list of themes, each a label and the paths it covers"]
    found = []
    if default in entry and (problem := label_problem(f"{where}{default}", entry[default])):
        found.append(problem)
    seen: dict[str, str] = {}
    for n, theme in enumerate(entry["themes"], 1):
        at = f"{where}themes {n}"
        if not isinstance(theme, dict):
            found.append(f"{at} must be a label and the paths it covers")
            continue
        if problem := label_problem(f"{at}'s label", theme.get("label")):
            found.append(problem)
        paths = theme.get("paths")
        if not isinstance(paths, list) or not paths:
            found.append(f"{at} must list the paths it covers")
            continue
        for path in paths:
            if not isinstance(path, str) or not _clean(path) or ".." in path.split("/"):
                found.append(f"{at} lists {path!r}: write a folder or a file from the repo's root")
            elif _clean(path) in seen:
                found.append(f"{at} lists {path!r}, which {seen[_clean(path)]} lists too: keep it in one")
            else:
                seen[_clean(path)] = at
    return found


def check_settings() -> None:
    """Raises RuntimeError naming what is wrong with config/theme_labels.json."""
    try:
        config = settings()
    except (OSError, ValueError) as err:
        raise RuntimeError(f"{PATH.name}: not readable ({err}). Restore config/{PATH.name}") from err
    if found := problems(config):
        raise RuntimeError(f"{PATH.name}: {'; '.join(found)}")


def alerts_label() -> str:
    """The label of a security alert's issue; "" for none: Theme label of a security alert, on the Advanced settings,
    whose default is the file's `security_alerts`."""
    from meta_harness.config import advanced

    return str(advanced.value("security_alert_label") or "")


def _entry(repo: str) -> dict[str, Any]:
    """The repo's themes and default label: its own, from its entry in the repos document, else the file's entry."""
    from meta_harness.planner import repos as registry

    own = registry.own_themes(repo)
    if own is not None:
        return own
    filed = settings().get("repos") or {}
    return next((entry for name, entry in filed.items() if name.lower() == repo.lower()), {})


def themed(repo: str) -> bool:
    """Whether the repo has themes."""
    return bool(_entry(repo).get("themes"))


def _of(entry: dict[str, Any], path: str) -> str:
    wanted = _clean(path or "")
    best, label = -1, ""
    for theme in entry.get("themes") or []:
        for covered in map(_clean, theme["paths"]):
            if (wanted == covered or wanted.startswith(covered + "/")) and len(covered) > best:
                best, label = len(covered), theme["label"]
    return label


def of(repo: str, path: str) -> str:
    """The label of the theme that covers the path most closely; "" when no theme of the repo covers it."""
    return _of(_entry(repo), path)


def each_of(repo: str, paths: list[str]) -> dict[str, str]:
    """The label of the theme that covers each path most closely, "" for a path none covers, reading the repo's
    themes once for all of them."""
    entry = _entry(repo)
    return {path: _of(entry, path) for path in paths}


def label_for(repo: str, paths: list[str]) -> str:
    """The label of the theme that covers the most of the paths, the first listed on a tie. With none covered,
    the repo's default; "" for a repo with no themes."""
    entry = _entry(repo)
    counted: dict[str, int] = {}
    for path in paths:
        if label := _of(entry, path):
            counted[label] = counted.get(label, 0) + 1
    if not counted:
        return str(entry.get("default") or "")
    order = [theme["label"] for theme in entry.get("themes") or []]
    return max(counted, key=lambda label: (counted[label], -order.index(label)))
