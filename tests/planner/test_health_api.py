"""The Health page's calls: a sysadmin's alone, and what they decide is kept (planner/health_api.py, VL-15202)."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.health import rules, store
from meta_harness.planner.service import create_app

from .test_planner import Events, FakeTasks, FakeTracker, _no_title, migrated  # noqa: F401

pytestmark = pytest.mark.db


def _as(user: str, role: str = "user") -> dict:
    return {"Authorization": "Bearer svc", "X-MH-Actor": user, "X-MH-Role": role}


ROOT = _as("root@example.com", "admin")


@pytest.fixture
def client() -> Iterator[TestClient]:
    now = datetime.now(UTC)
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE planner.health_problem, planner.health_sighting")
        for signature, level, mark in (("sig-err", "ERROR", None), ("sig-setup", "WARNING", "setup")):
            conn.execute(
                "INSERT INTO planner.health_problem (signature, service, logger, level, path, line, message, mark, "
                "first_seen, last_seen) VALUES (%s, 'planner', 'meta_harness.planner', %s, 'src/x.py', 7, "
                "'could not write the update', %s, %s, %s)",
                (signature, level, mark, now - timedelta(hours=2), now - timedelta(hours=1)),
            )
            conn.execute(
                "INSERT INTO planner.health_sighting (signature, position, at, service, level, count, named) "
                "VALUES (%s, 1, %s, 'planner', %s, 2, '{}')",
                (signature, now - timedelta(hours=1), level),
            )
        store.refresh(conn)
    app = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as http:
        yield http
    # Its rows would be another test's System health needs.
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE planner.health_problem, planner.health_sighting")


def test_only_a_sysadmin_reads_or_changes_the_problems(client: TestClient) -> None:
    ana = _as("ana@example.com")
    assert client.get("/v1/sysadmin/health", headers=ana).status_code == 403
    dismissed = client.post("/v1/sysadmin/health/sig-err/dismiss", json={"for": "day", "reason": "x"}, headers=ana)
    assert dismissed.status_code == 403
    assert client.put("/v1/sysadmin/health/sig-err/kind", json={"kind": "work"}, headers=ana).status_code == 403
    assert client.post("/v1/sysadmin/health/sig-err/undismiss", headers=ana).status_code == 403
    # Nothing changed.
    with db.connect(autocommit=True) as conn:
        assert conn.execute("SELECT state FROM planner.health_problem WHERE signature = 'sig-err'").fetchone() == (
            rules.SUGGESTED,
        )


def test_the_sysadmin_reads_each_problem_with_its_buttons_and_what_its_choices_are_picked_from(
    client: TestClient,
) -> None:
    body = client.get("/v1/sysadmin/health", headers=ROOT)
    assert body.status_code == 200, body.text
    found = body.json()
    assert [p["signature"] for p in found["problems"]] == ["sig-err", "sig-setup"]
    err = found["problems"][0]
    assert (err["kind"], err["state"], err["buttons"]) == (rules.DEFECT, rules.SUGGESTED, ["dismiss", "open_logs"])
    assert err["counts"] == {"hour": 0, "day": 2, "week": 2} and err["search"] == "could not write the update"
    assert found["kinds"] == list(rules.KINDS) and found["dismiss_for"] == ["day", "week", "good"]


def test_a_dismissal_and_a_kind_change_are_kept_through_the_next_sweep(client: TestClient) -> None:
    dismissed = client.post(
        "/v1/sysadmin/health/sig-err/dismiss", json={"for": "week", "reason": "waits on another team"}, headers=ROOT
    )
    assert dismissed.status_code == 200, dismissed.text
    changed = client.put("/v1/sysadmin/health/sig-setup/kind", json={"kind": "defect"}, headers=ROOT)
    assert changed.status_code == 200, changed.text
    with db.connect(autocommit=True) as conn:
        store.refresh(conn)
        rows = {r["signature"]: r for r in store.listed(conn)}
    assert rows["sig-err"]["state"] == rules.DISMISSED
    assert rows["sig-err"]["dismissed"]["by"] == "root@example.com"
    assert (rows["sig-setup"]["kind"], rows["sig-setup"]["state"]) == (rules.DEFECT, rules.SUGGESTED)
    # A second dismissal of one already dismissed, an unknown kind and an unknown problem are refused with why.
    again = client.post("/v1/sysadmin/health/sig-err/dismiss", json={"for": "day", "reason": "x"}, headers=ROOT)
    assert again.status_code == 409 and "Read the Health page again" in again.json()["detail"]
    assert client.put("/v1/sysadmin/health/sig-err/kind", json={"kind": "bug"}, headers=ROOT).status_code == 422
    gone = client.post("/v1/sysadmin/health/sig-none/dismiss", json={"for": "day", "reason": "x"}, headers=ROOT)
    assert gone.status_code == 404


def test_a_dismissal_is_undone_and_a_kind_given_back_to_the_rules(client: TestClient) -> None:
    client.post("/v1/sysadmin/health/sig-err/dismiss", json={"for": "good", "reason": "known"}, headers=ROOT)
    undone = client.post("/v1/sysadmin/health/sig-err/undismiss", headers=ROOT)
    assert undone.status_code == 200, undone.text
    assert client.post("/v1/sysadmin/health/sig-err/undismiss", headers=ROOT).status_code == 409
    client.put("/v1/sysadmin/health/sig-setup/kind", json={"kind": "defect"}, headers=ROOT)
    back = client.put("/v1/sysadmin/health/sig-setup/kind", json={"kind": None}, headers=ROOT)
    assert back.status_code == 200, back.text
    rows = {p["signature"]: p for p in client.get("/v1/sysadmin/health", headers=ROOT).json()["problems"]}
    assert rows["sig-err"]["state"] == rules.SUGGESTED
    assert (rows["sig-setup"]["kind"], rows["sig-setup"]["kind_chosen"]) == (rules.SETUP, False)


def test_a_high_problem_and_one_with_muxxys_own_database_are_a_sysadmins_needs_alone(client: TestClient) -> None:
    now = datetime.now(UTC)
    with db.connect(autocommit=True) as conn:
        for signature, message, count in (
            ("sig-loud", "could not write the update", 30),
            ("sig-db", "supervisor: the pass failed: OperationalError: connection to server at 10.0.0.5 failed", 3),
        ):
            conn.execute(
                "INSERT INTO planner.health_problem (signature, service, level, message, first_seen, last_seen) "
                "VALUES (%s, 'planner', 'ERROR', %s, %s, %s)",
                (signature, message, now - timedelta(hours=1), now - timedelta(hours=1)),
            )
            conn.execute(
                "INSERT INTO planner.health_sighting (signature, position, at, service, level, count) "
                "VALUES (%s, 2, %s, 'planner', 'ERROR', %s)",
                (signature, now - timedelta(hours=1), count),
            )
        store.refresh(conn)
    needs = client.get("/v1/needs", headers=ROOT).json()["needs"]
    health = {n["signature"]: n for n in needs if n["action"] == "check_health"}
    # sig-err is a normal defect: it waits on the Health page and is no need.
    assert set(health) == {"health:high", "health:sig-db"}
    assert health["health:high"]["what"].startswith("System health has 1 high problem.")
    assert health["health:high"]["asks"] == "Decide on system problems"
    assert "Muxxy's database" in health["health:sig-db"]["what"]
    assert not any(
        n["action"] == "check_health" for n in client.get("/v1/needs", headers=_as("ana@example.com")).json()["needs"]
    )
    # A dismissed one asks nothing.
    client.post("/v1/sysadmin/health/sig-loud/dismiss", json={"for": "day", "reason": "known"}, headers=ROOT)
    needs = client.get("/v1/needs", headers=ROOT).json()["needs"]
    assert {n["signature"] for n in needs if n["action"] == "check_health"} == {"health:sig-db"}
