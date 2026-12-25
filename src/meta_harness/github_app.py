"""GitHub App authentication for every code-host call the control plane makes.

Each repo owner has one GitHub App, which an operator creates and installs on
that owner's repos. MH_GITHUB_APPS lists them as `owner=app_id:key_file`
pairs separated by commas, for example

    MH_GITHUB_APPS=owner=123456:~/.config/meta-harness/github-app.pem

A call asks for an installation token scoped to one repo and the permissions
it needs: a run's clone gets `contents: read` only, and a push gets
`contents: write`. Tokens are cached until five minutes before they expire.
No token is ever written to disk.
"""

import asyncio
import base64
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from meta_harness import remote
from meta_harness.said import capped
import jwt
from meta_harness import errors
from meta_harness import environment

API = "https://api.github.com"
# Refresh a cached token this long before GitHub expires it.
TOKEN_MARGIN_SECONDS = 300


class GitHubAppError(errors.OutsideError, RuntimeError):
    """A GitHub App call failed. `retryable` is False when repeating it would fail the same way."""

    def __init__(self, message: str, retryable: bool = True, status: int | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status = status


class AppNotSet(errors.SettingError, GitHubAppError):
    """The deployment's GitHub App setting is missing or unreadable: an admin fixes the deployment's settings."""

    fix_at = "environment:MH_GITHUB_APPS"

    def __init__(self, message: str) -> None:
        super().__init__(message, retryable=False)


@dataclass(frozen=True)
class AppConfig:
    owner: str
    app_id: str
    key_file: Path


def permissions_page(app: dict[str, Any]) -> str:
    """The page where an App's permissions are granted, from what `GET /app` answers. An App that an organization
    owns is under that organization's settings, and one a person owns is under their own. "" when the answer
    names no App."""
    slug = str(app.get("slug") or "")
    owner = app.get("owner") or {}
    if not slug:
        return ""
    if owner.get("type") == "Organization" and owner.get("login"):
        return f"https://github.com/organizations/{owner['login']}/settings/apps/{slug}/permissions"
    return f"https://github.com/settings/apps/{slug}/permissions"


def parse_apps(value: str) -> dict[str, AppConfig]:
    """`owner=app_id:key_file,...` to {owner: AppConfig}. A malformed entry raises ValueError."""
    apps: dict[str, AppConfig] = {}
    for entry in filter(None, (part.strip() for part in value.split(","))):
        owner, sep, rest = entry.partition("=")
        app_id, sep2, key_file = rest.partition(":")
        if not (sep and sep2 and owner and app_id.isdigit() and key_file):
            raise ValueError(f"a MH_GITHUB_APPS entry is owner=app_id:key_file, not {entry!r}")
        apps[owner.lower()] = AppConfig(owner, app_id, Path(key_file).expanduser())
    return apps


def apps_from_env() -> dict[str, AppConfig]:
    return parse_apps(environment.MH_GITHUB_APPS())


class GitHubApps:
    """Installation tokens and REST calls for the repos the configured apps are installed on."""

    def __init__(self, apps: dict[str, AppConfig] | None = None, transport: httpx.AsyncBaseTransport | None = None):
        self.apps = apps if apps is not None else apps_from_env()
        self._transport = transport
        self._installations: dict[str, int] = {}
        self._tokens: dict[tuple, tuple[str, float]] = {}
        self._lock = asyncio.Lock()

    def app_for(self, repo: str) -> AppConfig:
        """The App for the repo's owner.

        Raises:
            AppNotSet: The deployment names no App for the owner.
        """
        owner = repo.split("/", 1)[0].lower()
        app = self.apps.get(owner)
        if app is None:
            raise AppNotSet(f"no GitHub App for {owner}: add {owner}=<app id>:<key file> to MH_GITHUB_APPS")
        return app

    def _jwt(self, app: AppConfig) -> str:
        try:
            key = app.key_file.read_text()
        except OSError as err:
            raise AppNotSet(f"cannot read the GitHub App key {app.key_file}: {err}. Restore the key file") from err
        now = int(time.time())
        return jwt.encode({"iat": now - 60, "exp": now + 540, "iss": app.app_id}, key, algorithm="RS256")

    def _client(self, auth: str) -> remote.Remote:
        return client(auth, self._transport)

    async def token(self, repo: str, permissions: dict[str, str]) -> str:
        """An installation token for one repo with exactly these permissions."""
        app = self.app_for(repo)
        key = (repo.lower(), tuple(sorted(permissions.items())))
        async with self._lock:
            cached = self._tokens.get(key)
            if cached and cached[1] - TOKEN_MARGIN_SECONDS > time.time():
                return cached[0]
            async with self._client(f"Bearer {self._jwt(app)}") as http:
                installation = self._installations.get(repo.lower())
                if installation is None:
                    found = await _call(http, "GET", f"/repos/{repo}/installation")
                    installation = int(found["id"])
                    self._installations[repo.lower()] = installation
                name = repo.split("/", 1)[1]
                minted = await _call(
                    http,
                    "POST",
                    f"/app/installations/{installation}/access_tokens",
                    json={"repositories": [name], "permissions": permissions},
                )
            expires = datetime.fromisoformat(minted["expires_at"].replace("Z", "+00:00")).timestamp()
            self._tokens[key] = (minted["token"], expires)
            return minted["token"]

    async def grants(self, repo: str) -> dict[str, str]:
        """What the App's installation on the repo grants now: each permission's level, by its name."""
        async with self._client(f"Bearer {self._jwt(self.app_for(repo))}") as http:
            found = await _call(http, "GET", f"/repos/{repo}/installation")
        return {str(name): str(level) for name, level in (found.get("permissions") or {}).items()}

    async def may(self, repo: str, permission: str) -> bool:
        """Whether the App's installation on the repo grants writing this, such as `workflows`."""
        return (await self.grants(repo)).get(permission) == "write"

    async def pages(self) -> dict[str, str]:
        """Each configured App's permissions page, by the owner whose repos it is configured for. An App that
        cannot be read is left out, so one broken key does not hide the others' pages."""
        found: dict[str, str] = {}
        for owner, app in self.apps.items():
            try:
                async with self._client(f"Bearer {self._jwt(app)}") as http:
                    page = permissions_page((await _call(http, "GET", "/app")) or {})
            except GitHubAppError:
                continue
            if page:
                found[owner] = page
        return found

    async def granted(self) -> dict[str, dict[str, str]]:
        """What each configured App's installation grants, by the owner whose repos it is configured for: each
        permission with its level, as the installation accepted it. An App that cannot be read, or is not
        installed for its owner, is left out, so System health keeps its last answer for it (health/checks.py)."""
        found: dict[str, dict[str, str]] = {}
        for owner, app in self.apps.items():
            try:
                async with self._client(f"Bearer {self._jwt(app)}") as http:
                    installations = await _call(http, "GET", "/app/installations", params={"per_page": 100})
            except GitHubAppError:
                continue
            for installation in installations or []:
                if str((installation.get("account") or {}).get("login") or "").lower() == owner.lower():
                    found[owner] = {str(k): str(v) for k, v in (installation.get("permissions") or {}).items()}
        return found

    async def installed(self) -> list[dict[str, Any]]:
        """Every repo each configured app is installed on, with the page that installs the app on more.

        Each entry is {name, private, install_url}. An app that cannot be read is skipped, so one
        broken key does not hide the other owners' repos.
        """
        found: list[dict[str, Any]] = []
        for app in self.apps.values():
            try:
                async with self._client(f"Bearer {self._jwt(app)}") as http:
                    install_url = ((await _call(http, "GET", "/app")) or {}).get("html_url", "") + "/installations/new"
                    installations = await _call(http, "GET", "/app/installations", params={"per_page": 100})
                    for installation in installations or []:
                        minted = await _call(
                            http,
                            "POST",
                            f"/app/installations/{installation['id']}/access_tokens",
                            json={"permissions": {"metadata": "read"}},
                        )
                        async with self._client(f"token {minted['token']}") as repos_http:
                            page = 1
                            while True:
                                listed = await _call(
                                    repos_http,
                                    "GET",
                                    "/installation/repositories",
                                    params={"per_page": 100, "page": page},
                                )
                                batch = listed.get("repositories", [])
                                found += [
                                    {
                                        "name": r["full_name"],
                                        "private": r.get("private", False),
                                        "install_url": install_url,
                                    }
                                    for r in batch
                                ]
                                if len(batch) < 100:
                                    break
                                page += 1
            except GitHubAppError:
                continue
        return found

    async def call(self, repo: str, permissions: dict[str, str], method: str, path: str, **kwargs: Any) -> Any:
        """A REST call on the repo's installation token."""
        token = await self.token(repo, permissions)
        async with self._client(f"token {token}") as http:
            return await _call(http, method, path, **kwargs)


# GitHub's GraphQL API. Muxxy sends it queries only (code_hosts/github.py review_needed), so a repeat of one changes
# nothing.
GRAPHQL = "/graphql"


def graphql_read(request: httpx.Request) -> bool:
    """Whether a request that may have been acted on is harmless to send again: a POST to GitHub's GraphQL API, which
    Muxxy uses only to read."""
    return request.method == "POST" and request.url.path == GRAPHQL


def client(auth: str, transport: httpx.AsyncBaseTransport | None = None) -> remote.Remote:
    """GitHub's REST API, signed with `auth`: an App's JWT, an installation's token or a person's."""
    signed = {"Authorization": auth, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    return remote.connect("github", API, signed, transport=transport, repeat=graphql_read)


async def _call(http: remote.Remote, method: str, path: str, **kwargs: Any) -> Any:
    try:
        return await http.call(method, path, **kwargs)
    except remote.Unreachable as err:
        raise GitHubAppError(f"GitHub {method} {path}: {err.__cause__}") from err
    except remote.Refused as err:
        rate_limited = err.status in (403, 429) and err.headers.get("x-ratelimit-remaining") == "0"
        raise GitHubAppError(
            f"GitHub {method} {path} answered {err.status}: {capped(err.body)}",
            retryable=err.status >= 500 or rate_limited,
            status=err.status,
        ) from err


def git_auth_env(token: str) -> dict[str, str]:
    """Environment that makes one git command send the token to github.com, without storing it anywhere."""
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
        "GIT_TERMINAL_PROMPT": "0",
    }
