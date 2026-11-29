"""The owner's keys pay for every model call made for their work, in every service (docs/specs/multi-user.md).

A security review found three calls that named no payer, so the deployment's keys paid: the run service's
writing pass, the planner's task naming and the Task Manager's reading of a failure.
"""

import httpx
import pytest

from meta_harness import user_keys


@pytest.fixture(autouse=True)
def clean():
    before = user_keys._resolve
    yield
    user_keys._resolve = before
    user_keys._told.clear()


def _stamped(monkeypatch, payer: str | None) -> str | None:
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw")
    request = httpx.Request("POST", "http://gateway.test/v1/structured", headers={"Authorization": "Bearer gw"})
    with user_keys.paying_for(payer):
        user_keys.stamp(request)
    return request.headers.get(user_keys.PROFILE_HEADER)


def test_a_service_told_who_pays_sends_their_profile_and_nobody_elses(monkeypatch):
    user_keys.install(None)
    assert _stamped(monkeypatch, "ana@example.com") is None, "a service that knows no payers stamps nothing"

    user_keys.told("Ana@Example.com", "u-ana")
    user_keys.told("root@example.com", None)

    assert _stamped(monkeypatch, "ana@example.com") == "u-ana"
    assert _stamped(monkeypatch, "root@example.com") is None, "an admin with no key: the deployment's keys"
    assert _stamped(monkeypatch, "bo@example.com") is None, "a payer nobody told this service about"
    assert _stamped(monkeypatch, None) is None, "the deployment's own work"


def test_being_told_does_not_replace_a_services_own_way_of_finding_a_profile():
    user_keys.install(lambda email: "from-the-database")
    user_keys.told("ana@example.com", "u-ana")
    assert user_keys._resolve("ana@example.com") == "from-the-database"
