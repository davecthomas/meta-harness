"""The gateway's version and its library's, as the console's footer reads them."""

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import said
from meta_harness.planner import gateway_version_api

HEALTH = {"status": "ok", "service_version": "3.2.0", "api_version": "v1", "library_version": "4.22.0"}


def _ask(answer: httpx.Response | None, monkeypatch: pytest.MonkeyPatch, url: str = "http://gateway.test/") -> tuple:
    """The route's answer when the gateway gives `answer`, None for no answer at all, and what the gateway was asked."""
    asked: list[str] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        if answer is None:
            raise httpx.ConnectError("no route", request=request)
        return answer

    monkeypatch.setenv("GATEWAY_URL", url)
    app = FastAPI()
    said.install_scrubber(app)
    gateway_version_api.register(app, lambda: "dave@example.test", httpx.MockTransport(gateway))
    return TestClient(app).get("/v1/version/gateway"), asked


def test_the_versions_are_the_ones_the_running_gateway_names(monkeypatch):
    found, asked = _ask(httpx.Response(200, json=HEALTH), monkeypatch)
    assert found.json() == {"gateway": "3.2.0", "library": "4.22.0"}
    assert asked == ["http://gateway.test/health"]


def test_a_version_the_gateway_does_not_name_is_null(monkeypatch):
    found, _ = _ask(httpx.Response(200, json={"status": "ok", "service_version": "3.2.0"}), monkeypatch)
    assert found.json() == {"gateway": "3.2.0", "library": None}


def test_with_no_gateway_set_up_nothing_is_asked(monkeypatch):
    found, asked = _ask(httpx.Response(200, json=HEALTH), monkeypatch, url="")
    assert (found.status_code, found.json(), asked) == (200, {"gateway": None, "library": None}, [])


def test_a_gateway_that_gives_no_answer_is_a_502_that_names_it(monkeypatch):
    found, _ = _ask(None, monkeypatch)
    assert found.status_code == 502
    assert "HTTP Gateway did not answer" in found.json()["detail"]
