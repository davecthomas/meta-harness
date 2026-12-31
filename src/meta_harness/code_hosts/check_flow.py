"""Which of a commit's checks is which job of which workflow, and which job waits on which.

GitHub's check runs do not say what a job waits on. The workflow file does, in `needs`. The Checks tab draws
that (console CheckFlow). A check whose name matches no job is left out of every flow, and the tab draws it
with no lines.
"""

import base64
import logging
import re
from collections.abc import Callable, Iterable
from typing import Any

import yaml

from meta_harness.code_hosts.base import CodeHostError
from meta_harness.code_hosts.github import WORKFLOWS_DIR

log = logging.getLogger("meta_harness.code_hosts")

# How many workflow files one commit is read for. A repo's own workflows are a handful. Past this, the rest
# are left out of the diagram rather than letting one directory make the Checks tab wait on all of them.
FILES_MOST = 40
# A warning that a commit's workflows could not be read, once per commit, so a Checks tab that reads every
# few seconds does not say it again each time.
_warned: set[tuple[str, str]] = set()

FileRead = Callable[[str, str, str], Any]


def _warn_once(repo: str, sha: str, err: CodeHostError) -> None:
    key = (repo.lower(), sha)
    if key in _warned:
        return
    if len(_warned) >= 100:
        _warned.clear()
    _warned.add(key)
    log.warning(
        "%s: the workflows at %s could not be read, so its checks are not drawn in order: %s",
        repo,
        sha[:7],
        err,
        extra={"problem": "outside"},
    )


def _text(found: Any) -> str | None:
    """A file's text as the code host gives it, or None when it is not text this can read."""
    if not isinstance(found, dict) or found.get("encoding") != "base64":
        return None
    try:
        return base64.b64decode(found.get("content") or "").decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None


def _paths(listing: Any) -> list[str]:
    """The workflow files in a directory listing, as the code host gives the workflows directory."""
    if not isinstance(listing, list):
        return []
    found = []
    for item in listing:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if item.get("type") not in (None, "file") or not name.endswith((".yml", ".yaml")):
            continue
        found.append(str(item.get("path") or f"{WORKFLOWS_DIR}/{name}"))
    return found[:FILES_MOST]


async def workflow_texts(repo: str, sha: str, read: FileRead | None = None) -> tuple[list[tuple[str, str]], bool]:
    """The text of a commit's workflow files, and whether to keep the answer.

    A repo with no workflows directory is kept as none. A read that fails, of the directory or of one file,
    is not kept, and is warned once (_warn_once): keeping a partial read would draw the workflow without
    that job until the answer expired. read: the code host's `file`, when a test gives one. The commit's
    checks are matched to these by `flows_from`, which does not read anything."""
    from meta_harness import code_hosts

    file = read or code_hosts.of().file
    try:
        listing = await file(repo, WORKFLOWS_DIR, sha)
    except CodeHostError as err:
        if err.status == 404:
            return [], True
        _warn_once(repo, sha, err)
        return [], False
    paths = _paths(listing)

    # A file that could not be read is tried again on the next read. Keeping what did come back would draw
    # the workflow without that job until the kept answer expired.
    missed = False

    async def one(path: str) -> tuple[str, str] | None:
        nonlocal missed
        try:
            found = await file(repo, path, sha)
        except CodeHostError as err:
            _warn_once(repo, sha, err)
            missed = True
            return None
        text = _text(found)
        return (path, text) if text else None

    from meta_harness import passes

    texts = [text for text in await passes.together(*(one(path) for path in paths)) if text]
    return texts, not missed


def _needs(job: dict) -> list[str]:
    raw = job.get("needs") or []
    if isinstance(raw, str):
        raw = [raw]
    return [str(need) for need in raw if isinstance(need, str)] if isinstance(raw, list) else []


def _pattern(name: str, matrix: bool) -> re.Pattern[str]:
    """A check's name matches a job's name. A `${{ }}` in the name is where a matrix fills a part in, so
    each part matches. A matrix job whose name has none gains ` (part)`, which is how GitHub names the parts."""
    body = ".*".join(re.escape(part) for part in re.split(r"\$\{\{.*?\}\}", name))
    if matrix and "${{" not in name:
        body += r"( \(.*\))?"
    return re.compile(f"^{body}$")


def _jobs(loaded: Any, path: str) -> tuple[str, list[dict]] | None:
    if not isinstance(loaded, dict):
        return None
    jobs = loaded.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        return None
    name = loaded.get("name")
    title = name.strip() if isinstance(name, str) and name.strip() else path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    found = []
    for index, (key, job) in enumerate(jobs.items()):
        if not isinstance(job, dict):
            continue
        job_name = job.get("name")
        shown = job_name.strip() if isinstance(job_name, str) and job_name.strip() else str(key)
        found.append(
            {
                "id": str(key),
                "name": shown,
                "needs": _needs(job),
                "matrix": isinstance(job.get("strategy"), dict) and "matrix" in job["strategy"],
                "index": index,
            }
        )
    return (title, found) if found else None


def _specificity(name: str) -> int:
    """How much of a job's name is written out, so `tests part (...)` is tried before `tests`."""
    return len(re.sub(r"\$\{\{.*?\}\}", "", name))


def parse_files(files: Iterable[tuple[str, str]]) -> list[dict]:
    """The jobs of each workflow file. A file that is not a workflow is left out.

    This is the slow part of drawing a commit's checks: PyYAML's loader is pure Python. The Checks tab asks
    again every few seconds, so the read that keeps a commit's files parses them once (`workflow_jobs`) and
    `match` only pairs the kept jobs with the check names."""
    parsed = []
    for path, text in files:
        try:
            loaded = yaml.safe_load(text)
        except yaml.YAMLError as err:
            # The file is the repo's, and the checks are still listed. It is not a failure of Muxxy or of the
            # code host, so it is not a warning System health would have to judge.
            log.info("%s is not a workflow that can be drawn: %s", path, err)
            continue
        jobs = _jobs(loaded, path)
        if jobs:
            parsed.append({"path": path, "name": jobs[0], "jobs": jobs[1]})
    return parsed


async def workflow_jobs(repo: str, sha: str, read: FileRead | None = None) -> tuple[list[dict], bool]:
    """A commit's workflow jobs, already parsed, and whether to keep them.

    The text is read by `workflow_texts`. Parsing happens here, inside the read the planner keeps, so the next
    read of the same commit does not parse the files again."""
    texts, keep = await workflow_texts(repo, sha, read)
    return parse_files(texts), keep


def match(parsed: Iterable[dict], names: Iterable[str]) -> list[dict]:
    """One flow per parsed workflow that ran a check, in the workflows' order.

    A flow's jobs are the ones a check matched, in the file's order. `needs` names the other job ids, whether
    or not those ran. A check matches the job whose name fits it most closely, and only one job, so a part's
    name is not also claimed by the job that gathers the parts."""
    wanted = [str(name) for name in names]
    workflows = [item for item in parsed if item.get("jobs")]
    # The longest written name first, and for a tie the earlier job in the earlier file.
    ranked = [(item["path"], job, file_index) for file_index, item in enumerate(workflows) for job in item["jobs"]]
    ranked.sort(key=lambda item: (-_specificity(item[1]["name"]), item[2], item[1]["index"]))
    patterns = [(path, job, _pattern(job["name"], job["matrix"])) for path, job, _ in ranked]
    claimed: dict[str, tuple[str, str]] = {}
    for name in wanted:
        for path, job, pattern in patterns:
            if pattern.match(name):
                claimed[name] = (path, job["id"])
                break
    flows = []
    for item in workflows:
        path, title, jobs = item["path"], item["name"], item["jobs"]
        kept = []
        for job in jobs:
            matched = [name for name in wanted if claimed.get(name) == (path, job["id"])]
            if matched:
                kept.append({"id": job["id"], "needs": job["needs"], "checks": matched})
        if kept:
            flows.append({"name": title, "path": path, "jobs": kept})
    return flows


def flows_from(files: Iterable[tuple[str, str]], names: Iterable[str]) -> list[dict]:
    """One flow per workflow that ran a check. Parses the files, then matches (`parse_files`, `match`)."""
    return match(parse_files(files), names)
