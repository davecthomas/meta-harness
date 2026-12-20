"""GET /v1/display: every signed-in person reads the locale and the time zone the services write in, defaults
included, so the console writes numbers, money and dates as the services' messages do. No database is needed."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import fallback
from meta_harness.config import api as config_api
from meta_harness.config import store


class Events:
    def emit(self, *args, **kwargs) -> str:
        return "id"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", lambda: None)
    app = FastAPI()
    app.include_router(config_api.router(lambda: None, lambda: "ana@example.com", Events()))
    with TestClient(app) as test_client:
        yield test_client


def _advanced(monkeypatch, document: dict) -> None:
    monkeypatch.setattr(store, "current_document", lambda kind: document if kind == "advanced" else {})


def test_a_person_who_is_no_admin_reads_the_defaults_until_a_sysadmin_saves_others(client, monkeypatch):
    _advanced(monkeypatch, {})
    shown = client.get("/v1/display", headers={"X-MH-Role": "operator"})
    assert shown.status_code == 200, shown.text
    assert shown.json() == {"locale": "en-US", "time_zone": "America/Chicago"}

    _advanced(monkeypatch, {"locale": "de-DE", "time_zone": "Europe/Berlin"})
    assert client.get("/v1/display", headers={"X-MH-Role": "operator"}).json() == {
        "locale": "de-DE",
        "time_zone": "Europe/Berlin",
    }


def test_a_stored_value_off_the_list_reads_as_the_default(client, monkeypatch):
    _advanced(monkeypatch, {"locale": "xx-NOPE"})
    assert client.get("/v1/display").json()["locale"] == "en-US"
    assert "advanced.locale" in fallback.DEFAULTED
