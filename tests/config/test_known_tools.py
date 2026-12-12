"""The tools a harness profile may name: the config knows exactly the tools the harness serves.

The harness server refuses a profile that names a tool outside pi's built-in tools and its own
(`BUILT_IN_TOOLS` and `OWNED_TOOLS`, images/harness-pi). The config check refuses one outside `KNOWN_TOOLS`. A
tool added to the harness fails here until the config knows it too.
"""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import said as plain_words
from meta_harness.config import api as config_api
from meta_harness.config import kinds
from meta_harness.run_service.paths import REPO_ROOT

HARNESS = REPO_ROOT / "images" / "harness-pi"


class Events:
    def emit(self, event_type: str, payload: dict | None = None, **fields: object) -> str:
        return "id"


@pytest.fixture
def client() -> Iterator[TestClient]:
    """The configuration API with no database: listing the tools reads none."""
    app = FastAPI()
    plain_words.install_scrubber(app)  # as every service does, so an error is text a person reads
    app.include_router(config_api.router(lambda: None, lambda: "op@example.com", Events()))
    with TestClient(app) as test_client:
        yield test_client


def _listed(path: Path, name: str) -> set[str]:
    """The names in a TypeScript `export const <name> = [...] as const;` list."""
    found = re.search(rf"export const {name} = \[([^\]]*)\] as const;", path.read_text())
    assert found, f"{path} has no list named {name}"
    return set(re.findall(r'"([^"]+)"', found.group(1)))


def test_the_config_knows_every_tool_the_harness_serves_and_no_other():
    built_in = _listed(HARNESS / "server" / "harness.ts", "BUILT_IN_TOOLS")
    owned = _listed(HARNESS / "extension" / "owned-tools.ts", "OWNED_TOOLS")

    assert {"read", "bash"} <= built_in and {"submit_review", "blocked", "needs_work"} <= owned
    assert kinds.KNOWN_TOOLS == built_in | owned


def test_a_profile_may_name_the_tools_that_end_a_run_blocked_or_needing_work():
    profile = {"tools": ["read", "write", "bash", "blocked", "needs_work"], "max_turns": 10, "max_minutes": 5}

    assert kinds.check_profiles({"profiles": {"pi-lean": profile}}, {}) == []


def test_the_console_lists_the_tools_a_profile_may_name(client):
    assert client.get("/v1/config/tools").json() == {"tools": sorted(kinds.KNOWN_TOOLS)}
