"""Only the planner's probe asks the edge to check the project's log sink."""

from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

from meta_harness import remote
from meta_harness.edge import log_coverage, logs
from meta_harness.edge.app import create_app
from meta_harness.health import edge_logs

KEY = "test-service-key-for-log-coverage"
DESTINATION = "logging.googleapis.com/projects/test-project/locations/global/buckets/_Default"


@pytest.fixture
def cloud(monkeypatch: pytest.MonkeyPatch) -> Mock:
    monkeypatch.setenv("MH_PROJECT", "test-project")
    monkeypatch.setenv("MH_SERVICE_KEY", KEY)
    monkeypatch.setenv("MH_CONSOLE_ORIGIN", "https://edge.test")
    return Mock()


def test_public_and_invalid_probes_do_not_read_the_sink(cloud: Mock) -> None:
    edge = TestClient(create_app(transport=httpx.MockTransport(cloud), logs_transport=httpx.MockTransport(cloud)))
    assert edge.get("/health").json() == {"status": "ok"}
    assert edge.get("/health", headers=log_coverage.headers("wrong-" + KEY)).json() == {"status": "ok"}
    cloud.assert_not_called()


def test_unreadable_sink_keeps_the_edge_up_but_cannot_prove_coverage(cloud: Mock) -> None:
    cloud.side_effect = [
        httpx.Response(200, json={"access_token": "local-token"}),
        httpx.Response(403, text="private"),
    ]
    edge = TestClient(create_app(transport=httpx.MockTransport(cloud), logs_transport=httpx.MockTransport(cloud)))
    result = edge.get("/health", headers=log_coverage.headers(KEY))
    assert result.json() == {"status": "ok", "logs_complete": False}


@pytest.mark.parametrize(
    "change",
    [
        {"filter": "sample(insertId, 0.5)"},
        {"exclusions": [{"filter": "x"}]},
        {"disabled": True},
        {"destination": "another-bucket"},
    ],
)
def test_sink_sampling_and_exclusions_are_not_idle(cloud: Mock, change: dict[str, Any]) -> None:
    cloud.side_effect = [
        httpx.Response(200, json={"access_token": "local-token"}),
        httpx.Response(200, json={"destination": DESTINATION, **change}),
    ]
    edge = TestClient(create_app(transport=httpx.MockTransport(cloud), logs_transport=httpx.MockTransport(cloud)))
    result = edge.get("/health", headers=log_coverage.headers(KEY))
    assert result.json() == {"status": "ok", "logs_complete": False}


async def test_only_the_edge_reads_sink_metadata_for_the_planner(cloud: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    cloud.side_effect = [
        httpx.Response(200, json={"access_token": "edge-token"}),
        httpx.Response(
            200, json={"destination": DESTINATION, "filter": 'NOT LOG_ID("cloudaudit.googleapis.com/activity")'}
        ),
    ]
    app = create_app(transport=httpx.MockTransport(cloud), logs_transport=httpx.MockTransport(cloud))
    connect = remote.connect

    def routed(*args: Any, **kwargs: Any) -> remote.Remote:
        if "each_try" in kwargs:
            kwargs["transport"] = httpx.ASGITransport(app=app)
        return connect(*args, **kwargs)

    monkeypatch.setattr(remote, "connect", routed)
    assert await edge_logs.probe()
    token, lookup = cloud.call_args_list
    assert str(token.args[0].url) == logs.METADATA_TOKEN
    assert str(lookup.args[0].url) == "https://logging.googleapis.com/v2/projects/test-project/sinks/_Default"
    assert lookup.args[0].headers["Authorization"] == "Bearer edge-token"
