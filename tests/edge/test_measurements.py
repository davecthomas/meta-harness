"""The edge's stdout feed uses the start of an answer, never the lifetime of its body."""

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.responses import Response
from test_spoken_routes import every_route

from meta_harness import inbound, problems
from meta_harness.edge import measurements, read_routes, slow
from meta_harness.edge.app import create_app, service_only, target_for

TRACE = "0123456789abcdef0123456789abcdef"


def edge(
    upstream: Callable[[httpx.Request], httpx.Response], *, wait: float = 0, dist: Path | None = None
) -> TestClient:
    """The edge in front of `upstream`. A test that asks for a page of the console gives the built console's folder
    (dist), since a clean checkout has none."""
    return TestClient(
        create_app(
            dist,
            operators={"reader@example.org"},
            identity="reader@example.org",
            service_key="test",
            transport=httpx.MockTransport(upstream),
            restart_wait_seconds=wait,
        )
    )


def one(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    [line] = capsys.readouterr().out.splitlines()
    assert len(line) < 1024
    return json.loads(line)


def test_a_reportable_error_uses_the_same_request_id_in_both_feeds(capsys: pytest.CaptureFixture[str]) -> None:
    emit = Mock()
    reporter = problems.Reporter("console", emit)
    fault = logging.LogRecord("edge", logging.ERROR, "edge.py", 1, "Failed for private@example.org", (), None)

    def upstream(request: httpx.Request) -> httpx.Response:
        reporter.emit(fault)
        return httpx.Response(500)

    client = TestClient(inbound.answered_at_stop(edge(upstream).app))
    client.get("/v1/tasks")
    measured = one(capsys)
    assert measured["errors"] == [problems.signature(fault)]
    assert "private@example.org" not in json.dumps(measured)
    assert UUID(emit.call_args.kwargs["tags"]["health_operation"]).hex == measured["observation_id"]


def test_every_forwarded_read_and_local_api_read_has_a_safe_template() -> None:
    declared = {
        re.sub(r"\{(goal_id|task_id|email)\}", "{id}", route.path)
        for service, route in every_route()
        if "GET" in route.methods
        and route.path.startswith("/v1/")
        and route.path != "/v1/{rest:path}"
        and (service == "edge" or target_for(route.path))
        and not service_only("GET", route.path)
    }
    assert set(read_routes.READS) == declared
    assert {read_routes.route_of(path) for path in declared} == declared


@pytest.mark.parametrize(
    ("path", "route"),
    [
        ("/v1/goals/types", "/v1/goals/types"),
        ("/v1/goals/secret/plan/versions/13", "/v1/goals/{id}/plan/versions/{version}"),
        ("/v1/tasks/v123", "/v1/tasks/{id}"),
        ("/v1/repos/health", "/v1/repos/health"),
        ("/v1/repos/health/private/checks", "/v1/repos/{owner}/{name}/checks"),
        ("/v1/admin/users/name@example.com/trust", "/v1/admin/users/{id}/trust"),
        ("/v1/trackers/private/choices/private", "/v1/trackers/{scheme}/choices/{setting}"),
        ("/v1/config/account/versions", "/v1/config/{kind}/versions"),
        ("/v1/tasks/mine/private", slow.OTHER),
        ("/v1/goals/" + "x" * 20_000 + "/private", slow.OTHER),
    ],
)
def test_only_a_known_template_can_name_a_route(path: str, route: str) -> None:
    assert read_routes.route_of(path) == route


def test_each_read_has_its_own_id_even_on_a_shared_cloud_trace(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("MH_PROJECT", "edge-trial")
    monkeypatch.setenv("K_REVISION", "mh-edge-00001-abc")
    ticks = iter((100, 500_000_100, 500_000_101, 1_000_000_102))
    monkeypatch.setattr(measurements, "monotonic_ns", lambda: next(ticks))
    monkeypatch.setenv("MH_EDGE_SLOW_READ_SECONDS", "0.5")
    start = datetime(2026, 12, 31, 0, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(measurements, "datetime", SimpleNamespace(now=lambda tz: start.astimezone(tz)))
    client = edge(lambda req: httpx.Response(200))
    headers = {"X-Cloud-Trace-Context": f"{TRACE.upper()}/42;o=0", "X-Request-ID": "private"}
    client.get("/v1/goals/private/plan?ticket=private", headers=headers)
    first = one(capsys)
    assert UUID(first["observation_id"]).version == 4
    assert UUID(first["source_id"]).version == 4
    assert first == {
        "logging.googleapis.com/labels": {"mh_measurement": "edge_request"},
        "event": "edge_request",
        "measurement_version": 1,
        "source_id": first["source_id"],
        "source_sequence": first["source_sequence"],
        "request_id": TRACE,
        "span_id": "000000000000002a",
        "logging.googleapis.com/trace": f"projects/edge-trial/traces/{TRACE}",
        "observation_id": first["observation_id"],
        "revision": "mh-edge-00001-abc",
        "occurred_at": start.isoformat(),
        "method": "GET",
        "route": "/v1/goals/{id}/plan",
        "status": 200,
        "outcome": "response",
        "duration_ns": 500_000_000,
        "probe": False,
        "overflow": False,
    }
    assert "ran over" not in caplog.text
    client.get("/v1/goals/private/plan", headers=headers)
    second = one(capsys)
    assert second["duration_ns"] == 500_000_001
    assert second["observation_id"] != first["observation_id"]
    assert second["source_id"] == first["source_id"]
    assert second["source_sequence"] > first["source_sequence"]
    assert "Reads of /v1/goals/{id}/plan ran over" in caplog.text
    assert "private" not in caplog.text


@pytest.mark.parametrize(
    "values",
    [[], ["0" * 32], [f"{TRACE}/18446744073709551616"], [f"{TRACE}/1;o=1 private"], [TRACE, TRACE]],
)
def test_unmatchable_requests_stay_visible_without_echoing_bad_headers(
    values: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    client = edge(lambda req: httpx.Response(200))
    client.get("/v1/me", headers=[("X-Cloud-Trace-Context", value) for value in values])
    record = one(capsys)
    assert record["request_id"] is record["span_id"] is None
    assert "logging.googleapis.com/trace" not in record
    assert "private" not in json.dumps(record)


def test_probe_receipt_identifies_the_actual_get_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "index.html").write_text("<div id=root></div>")
    client = edge(lambda req: httpx.Response(200), dist=tmp_path)
    response = client.get("/health?token=secret", headers={measurements.PROBE_HEADER: "secret"})
    probe = one(capsys)
    assert probe["probe"] and probe["route"] == "/health"
    assert response.headers[measurements.PROBE_HEADER] == probe["observation_id"]
    assert "secret" not in json.dumps(probe)
    assert response.headers["cache-control"] == "no-store"
    assert measurements.PROBE_HEADER not in client.post("/health").headers
    assert not one(capsys)["probe"]
    assert client.get("/health/secret?ticket=secret").status_code == 200
    console = one(capsys)
    assert not console["probe"] and "secret" not in json.dumps(console)


def test_method_and_deployment_fields_are_bounded(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("K_REVISION", "a" * 2000)
    monkeypatch.setenv("MH_PROJECT", "private/path")
    client = edge(lambda req: httpx.Response(200))
    client.request("PRIVATE", "/v1/private", headers={"X-Cloud-Trace-Context": TRACE})
    record = one(capsys)
    assert record["method"] == "OTHER" and record["revision"] is None
    assert "private" not in json.dumps(record).lower()
    assert "logging.googleapis.com/trace" not in record


def test_unknown_paths_and_overflow_are_diagnostic_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    client = edge(lambda req: httpx.Response(200))
    monkeypatch.setattr(slow, "MOST_PAGES", 1)
    client.get("/v1/private")
    unknown = one(capsys)
    assert unknown["overflow"] and unknown["status"] == 404 and "private" not in json.dumps(unknown)
    client.get("/v1/goals/alpha")
    excess = one(capsys)
    assert excess["overflow"] and excess["route"] == slow.OTHER and excess["status"] == 200
    client.get("/v1/activity")
    assert not one(capsys)["overflow"]


@pytest.mark.parametrize(
    ("status", "outcome"), [(304, "response"), (403, "refused"), (408, "timeout"), (500, "failure"), (504, "timeout")]
)
def test_final_status_counts_even_without_an_upstream_log(
    status: int, outcome: str, capsys: pytest.CaptureFixture[str]
) -> None:
    client = edge(lambda req: httpx.Response(status))
    assert client.get("/v1/tasks/secret").status_code == status
    record = one(capsys)
    assert (record["status"], record["outcome"], record["route"]) == (status, outcome, "/v1/tasks/{id}")


@pytest.mark.parametrize(("method", "status"), [("GET", 503), ("POST", 502)])
def test_a_final_proxy_timeout_keeps_the_status_the_edge_sent(
    method: str, status: int, capsys: pytest.CaptureFixture[str]
) -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("secret")

    assert edge(timeout).request(method, "/v1/goals/secret").status_code == status
    record = one(capsys)
    assert record["status"] == status and record["outcome"] == "timeout"
    assert "secret" not in json.dumps(record)


def test_a_successful_retry_leaves_one_success(capsys: pytest.CaptureFixture[str]) -> None:
    upstream = Mock(side_effect=[httpx.ReadTimeout("secret"), httpx.Response(200)])
    assert edge(upstream, wait=1).get("/v1/needs").status_code == 200
    assert upstream.call_count == 2
    assert one(capsys)["outcome"] == "response"


def test_exceptions_leave_a_record_without_changing_the_error(capsys: pytest.CaptureFixture[str]) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("secret")

    with pytest.raises(RuntimeError, match="secret"):
        edge(fail).get("/v1/goals/secret")
    record = one(capsys)
    assert record["status"] is None and record["outcome"] == "exception"
    assert "secret" not in json.dumps(record)


@pytest.mark.parametrize(("error", "outcome"), [(TimeoutError(), "timeout"), (asyncio.CancelledError(), "cancelled")])
async def test_a_request_cut_short_before_headers(
    error: BaseException, outcome: str, capsys: pytest.CaptureFixture[str]
) -> None:
    async def fail(request: Request) -> Response:
        raise error

    request = Request({"type": "http", "method": "GET", "path": "/v1/needs", "headers": []})
    with pytest.raises(type(error)):
        await measurements.measure(request, fail, slow.SlowReads(0))
    assert one(capsys)["outcome"] == outcome


def test_a_stream_records_its_start_before_it_ends_and_never_twice(capsys: pytest.CaptureFixture[str]) -> None:
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"data: {}\n\n"
            record = one(capsys)
            assert record["route"] == "/v1/events/tail" and record["status"] == 200
            raise RuntimeError("failed after start")

    client = edge(lambda req: httpx.Response(200, stream=Stream(), headers={"content-type": "text/event-stream"}))
    with pytest.raises(RuntimeError, match="failed after start"):
        client.get("/v1/events/tail?ticket=secret")
    assert not capsys.readouterr().out


def test_broken_stdout_does_not_break_an_answer_or_replace_an_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(line: str) -> None:
        raise BrokenPipeError

    def fail(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("original error")

    monkeypatch.setattr(measurements, "sys", SimpleNamespace(stdout=SimpleNamespace(write=broken)))
    assert edge(lambda req: httpx.Response(200)).get("/v1/needs").status_code == 200
    with pytest.raises(RuntimeError, match="original error"):
        edge(fail).get("/v1/needs")
