"""Opens a failed-deploy alert issue once, and comments on repeat failures while it stays open.

Lists open issues with the alert label, matches the exact title, and appends a comment with the new failure
details when one is already open.

Reads GITHUB_REPOSITORY, ISSUE_TITLE, and optional ISSUE_LABEL from the environment, and the issue body from
stdin. Uses the standard library only so the deploy workflow can run it directly under python3.
"""

import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from collections.abc import Callable
from typing import Any

DEFAULT_LABEL = "meta-harness:operations"
COMMENT_PREFIX = "Another deploy run hit the same problem."
TRIES = 4
RETRY_SECONDS = 2.0
MAX_RETRY_WAIT = 60.0
READ_SECONDS = 30
# Responses where GitHub turned a write away unread, so repeating the POST is safe.
TURNED_AWAY = frozenset({429, 503})
HTTP_STATUS = re.compile(r"\(HTTP (\d{3})\)|\bHTTP (\d{3})\b")
RETRY_AFTER = re.compile(r"\bretry-after:\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)
REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")

Api = Callable[..., Any]


class GitHubError(Exception):
    """GitHub refused or did not answer an API call."""

    def __init__(self, message: str, *, status: int | None = None, timed_out: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.timed_out = timed_out


def say(text: str) -> None:
    """Writes a status line to stderr for the workflow log."""
    print(text, file=sys.stderr, flush=True)


def _status_of(text: str) -> int | None:
    """Extracts the HTTP status code from a gh error message, if one is present."""
    match = HTTP_STATUS.search(text)
    return int(match.group(1) or match.group(2)) if match else None


def _retry_wait(detail: str, attempt: int) -> float:
    """Returns Retry-After from the error text when present, else exponential backoff."""
    match = RETRY_AFTER.search(detail)
    if match:
        return min(MAX_RETRY_WAIT, max(0.0, float(match.group(1))))
    return RETRY_SECONDS * 2 ** (attempt - 1)


def _error_detail(err: subprocess.CalledProcessError) -> str:
    """Combines gh stderr and stdout so both the HTTP status and API message are preserved."""
    parts = [part.strip() for part in (err.stderr or "", err.stdout or "") if part and part.strip()]
    return "\n".join(parts) or str(err).strip()


def _is_turned_away(status: int | None, detail: str) -> bool:
    """Returns True when GitHub turned the request away unread (429, 503, or 403 rate limit)."""
    if status in TURNED_AWAY:
        return True
    return status == 403 and "rate limit" in detail.lower()


def _is_valid_repo(repo: str) -> bool:
    """Returns True when repo is a plain owner/name slug safe for a REST path."""
    if not REPO_RE.fullmatch(repo):
        return False
    owner, name = repo.split("/", 1)
    return owner not in (".", "..") and name not in (".", "..")


def github(method: str, path: str, payload: dict[str, Any] | None = None, *, paginate: bool = False) -> Any:
    """Calls GitHub's REST API through gh, retrying only reads and writes turned away unread.

    Raises:
        GitHubError: GitHub rejected the call or did not answer within the retry budget.
    """
    cmd = ["gh", "api"]
    if paginate:
        cmd.extend(["--paginate", "--slurp"])
    if method != "GET":
        cmd.extend(["--method", method])
    cmd.append(path)
    data: str | None = None
    if payload is not None:
        cmd.extend(["--input", "-"])
        data = json.dumps(payload)

    is_read = method == "GET"
    next_wait: float | None = None
    for tried in range(TRIES):
        if tried:
            time.sleep(next_wait if next_wait is not None else RETRY_SECONDS * 2 ** (tried - 1))
            next_wait = None
        try:
            done = subprocess.run(
                cmd,
                input=data,
                capture_output=True,
                text=True,
                check=True,
                timeout=READ_SECONDS,
            )
        except subprocess.TimeoutExpired as err:
            say(f"GitHub timed out on {method} {path}, try {tried + 1} of {TRIES}")
            if not is_read or tried + 1 == TRIES:
                raise GitHubError(f"timed out calling {method} {path}", timed_out=True) from err
            continue
        except subprocess.CalledProcessError as err:
            detail = _error_detail(err)
            status = _status_of(detail)
            say(f"GitHub did not answer {method} {path}, try {tried + 1} of {TRIES}: {detail}")
            can_retry = is_read or _is_turned_away(status, detail)
            if not can_retry or tried + 1 == TRIES:
                raise GitHubError(detail or f"{method} {path} failed", status=status) from err
            next_wait = _retry_wait(detail, tried + 1)
            continue
        except subprocess.SubprocessError as err:
            detail = str(err).strip()
            say(f"GitHub call {method} {path} failed, try {tried + 1} of {TRIES}: {detail}")
            if not is_read or tried + 1 == TRIES:
                raise GitHubError(detail or f"{method} {path} failed") from err
            continue

        try:
            return json.loads(done.stdout) if done.stdout.strip() else {}
        except ValueError as err:
            if not is_read:
                return {}
            say(f"GitHub returned invalid JSON for {path}, try {tried + 1} of {TRIES}: {err}")
            if tried + 1 == TRIES:
                raise GitHubError(f"invalid JSON from {path}") from err

    raise GitHubError(f"{method} {path} failed")


def find_open(pages: Any, title: str) -> int | None:
    """Returns the lowest issue number of an open non-PR issue with the exact title, or None."""
    if not isinstance(pages, list):
        raise ValueError("open issues response is not a list of pages")
    matches: list[int] = []
    for page in pages:
        if not isinstance(page, list):
            raise ValueError("open issues page is not a list")
        for item in page:
            if not isinstance(item, dict) or "pull_request" in item:
                continue
            if item.get("state") != "open" or item.get("title") != title:
                continue
            number = item.get("number")
            if isinstance(number, int) and not isinstance(number, bool) and number > 0:
                matches.append(number)
    return min(matches) if matches else None


def _can_fallback_from_comment(err: GitHubError) -> bool:
    """Returns True when commenting failed because the target issue is gone or locked."""
    if err.status in (404, 410):
        return True
    return err.status == 403 and "locked" in str(err).lower()


def _comment_body(body: str) -> str:
    """Formats the comment posted to an existing open deploy alert issue."""
    return f"{COMMENT_PREFIX}\n\n{body}" if body else COMMENT_PREFIX


def _create_issue(repo: str, title: str, body: str, label: str, api: Api) -> tuple[str, int]:
    """Opens a new deploy alert issue and logs its number and URL."""
    created = api("POST", f"repos/{repo}/issues", {"title": title, "body": body, "labels": [label]})
    number = created.get("number", 0) if isinstance(created, dict) else 0
    url = created.get("html_url", "") if isinstance(created, dict) else ""
    say(f"Opened issue #{number}: {url}" if url else f"Opened issue #{number}")
    return ("opened", number)


def report(repo: str, title: str, body: str, label: str = DEFAULT_LABEL, *, api: Api = github) -> tuple[str, int]:
    """Comments on an existing open alert issue with the exact title, or opens a new one.

    If listing open issues fails or the matched issue is deleted or locked, falls back to opening a new issue
    so a deploy failure is never hidden.
    """
    if not _is_valid_repo(repo):
        raise ValueError(f"invalid repository slug: {repo!r}")
    if not title.strip():
        raise ValueError("issue title is empty")
    if not label.strip():
        raise ValueError("issue label is empty")

    encoded_label = urllib.parse.quote(label, safe="")
    list_path = f"repos/{repo}/issues?state=open&labels={encoded_label}&per_page=100"

    existing: int | None = None
    try:
        pages = api("GET", list_path, paginate=True)
        existing = find_open(pages, title)
    except (GitHubError, ValueError, TypeError) as err:
        say(f"Could not list open issues in {repo}: {err}. Opening a new issue.")

    if existing is not None:
        try:
            commented = api("POST", f"repos/{repo}/issues/{existing}/comments", {"body": _comment_body(body)})
            url = commented.get("html_url", "") if isinstance(commented, dict) else ""
            say(f"Commented on open issue #{existing}: {url}" if url else f"Commented on open issue #{existing}")
            return ("commented", existing)
        except GitHubError as err:
            if not _can_fallback_from_comment(err):
                raise
            say(f"Could not comment on issue #{existing} in {repo}: {err}. Opening a new issue.")

    return _create_issue(repo, title, body, label, api)


def main() -> int:
    """Entry point for the deploy workflow failure step."""
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    title = os.environ.get("ISSUE_TITLE", "").strip()
    label = os.environ.get("ISSUE_LABEL", DEFAULT_LABEL).strip() or DEFAULT_LABEL
    body = sys.stdin.read().rstrip("\n")
    try:
        report(repo, title, body, label)
    except (GitHubError, ValueError) as err:
        say(f"Failed to report deploy issue: {err}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
