"""The areas of Muxxy beyond the goals that a role may read (docs/technical-design.md, "Users"; access_levels.py).

Every service holds each of its routes to the access table, by the same path the edge checks, so the edge and the
service answer alike. A user and a Muxxy dev read each area the table gives them, find no credential in any of it, and
get 403 with who can do it on everything else.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute, APIWebSocketRoute
from fastapi.testclient import TestClient

from meta_harness import access_levels, auth, db, work
from meta_harness.config.kinds import KINDS
from meta_harness.events.service import create_app as events_app
from meta_harness.planner.service import create_app
from meta_harness.scheduler.service import create_app as scheduler_app
from meta_harness.tasks.service import create_app as tasks_app

from .test_planner import Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db

ROLES = ("user", "muxxy_dev")


def _as(role: str) -> dict[str, str]:
    """The headers the edge sends for a signed-in console user in this role."""
    return {"Authorization": "Bearer svc", "X-MH-Actor": f"{role.replace('_', '-')}@example.com", "X-MH-Role": role}


@pytest.fixture(autouse=True)
def nobody_asking() -> Iterator[None]:
    yield
    work.Work.from_request(None).begin()


def _planner() -> FastAPI:
    return create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={"op-key": "dave"}, service_keys={"svc": "console"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip


@pytest.fixture
def planner() -> Iterator[TestClient]:
    with TestClient(_planner()) as client:
        yield client


def _operations(app: FastAPI) -> list[tuple[str, str]]:
    """Each method and path of the app's API, its included routers' too."""
    paths = app.openapi()["paths"]
    return [(method.upper(), path) for path, methods in sorted(paths.items()) for method in sorted(methods)]


def _concrete(path: str) -> list[str]:
    """The paths a route answers to, for its check: one for each configuration kind where the route names a kind,
    and "1" for any other part it names."""
    paths = [path.replace("{kind}", kind) for kind in [*KINDS, "trust"]] if "{kind}" in path else [path]
    filled = []
    for each in paths:
        while "{" in each:
            start = each.index("{")
            each = each[:start] + "1" + each[each.index("}", start) + 1 :]
        filled.append(each)
    return filled


# What a read needs in its query to answer.
QUERIES = {"/v1/sysadmin/health-preview": {"per_day": 1, "spread": 1, "hours": 1}}


def _told(role: str, area: str, answer: Any) -> bool:
    """Whether the answer is the access table's 403 to this role's person, which says who can do it, or its 404 for an
    area nobody else is told of (access_levels.UNSAID)."""
    if area in access_levels.UNSAID:
        return answer.status_code == 404 and answer.json()["detail"].startswith("There is nothing here.")
    who = _as(role)["X-MH-Actor"]
    return answer.status_code == 403 and answer.json()["detail"] in (
        f"{who} can read this, but not change it. Only a sysadmin can change it. Ask a sysadmin.",
        f"{who} cannot see this. Only a sysadmin can see it. Ask a sysadmin.",
    )


def test_every_service_holds_every_route_to_the_access_table():
    """Each service's app holds all its routes, its included routers' too, to the table (auth.held_to_table), so a
    route added to any service is held with the rest."""
    from meta_harness.chatroom.service import create_app as chatroom_app

    apps = {
        "planner": _planner(),
        "tasks": tasks_app(Events(), caller_keys={"op": "ops"}, service_keys={"svc": "planner"}),
        "scheduler": scheduler_app(object(), interval=0, operator_keys={"op": "ops"}, service_keys={}),  # type: ignore[arg-type]
        "events": events_app(service_keys={"svc": "planner"}),
        "chatroom": chatroom_app(service_keys={"svc": "console"}),
    }
    for name, app in apps.items():
        assert any(held.dependency is auth.held_to_table for held in app.router.dependencies), name
        direct = [route for route in app.routes if isinstance(route, APIRoute | APIWebSocketRoute)]
        assert direct and all(
            any(dependency.call is auth.held_to_table for dependency in route.dependant.dependencies)
            for route in direct
        ), name
    assert sum(len(_operations(app)) for app in apps.values()) > 200, "every route of every service is enumerated"


def test_the_planner_answers_each_area_as_the_edge_does(planner):
    """Each of the planner's routes about an area of the table: a user and a Muxxy dev reach what their role reads,
    and get 403 with who can do it on every other request, as the edge answers them. A refused request changes
    nothing, so every route is sent, whatever its method."""
    wrong, seen = [], 0
    for method, route in _operations(planner.app):
        for path in _concrete(route):
            found = access_levels.asks(method, path)
            if found is None:
                continue
            seen += 1
            area, wanted = found
            for role in ROLES:
                answer = planner.request(method, path, json={}, params=QUERIES.get(path), headers=_as(role))
                reads = access_levels.at_least(access_levels.level(role, area, "x"), wanted)
                # A read the table gives is refused by nothing else either, and anything else is the table's 403.
                if (answer.status_code == 403) if reads else not _told(role, area, answer):
                    wrong.append(f"{role} {method} {path}: {answer.status_code} {answer.text[:160]}")
    assert seen > 60, "every area route of the planner is enumerated"
    assert wrong == [], "\n".join(wrong)


def test_scale_and_cost_says_who_added_a_server_only_to_a_reader_of_the_users(planner):
    """Scale and cost is totals alone, which everyone reads. The email of whoever pressed Add a server is a person's."""
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM costs.size_ask")
        conn.execute(
            "INSERT INTO costs.size_ask (asked_at, machine_type, servers, asked_by, tries, settled_at, outcome) "
            "VALUES (%s, '', '{\"mh-server-1\": \"e2-highmem-8\"}', 'ada@example.com', 3, now(), 'failed')",
            (datetime.now(UTC),),
        )
    try:
        admin, *others = [planner.get("/v1/costs/scale", headers=_as(role)) for role in ("admin", *ROLES)]
    finally:
        with db.connect(autocommit=True) as conn:
            conn.execute("DELETE FROM costs.size_ask")
    assert admin.status_code == 200, admin.text
    [asked] = admin.json()["resizes"]
    assert asked["asked_by"] == "ada@example.com" and asked["added"] == ["Server 1"]
    for other in others:
        assert other.status_code == 200, other.text
        [told] = other.json()["resizes"]
        assert "ada@example.com" not in other.text and told["added"] == ["Server 1"]
        assert other.json()["sizes"] == admin.json()["sizes"]


def test_the_edges_own_calls_for_the_users_need_no_role(planner):
    """The edge reads the users and reports a sign-in with its own key and no role, as itself: the table holds a
    console user's requests, and these are none."""
    edge = {"Authorization": "Bearer svc", "X-MH-Actor": "edge"}
    seeded = planner.post("/v1/admin/users/seed", json={"users": []}, headers=edge)
    assert seeded.status_code == 200, seeded.text
    assert planner.get("/v1/admin/users", headers=edge).status_code == 200


# The deployment's credentials, each set to a value no answer may hold (access_levels.CREDENTIALS).
CREDENTIALS = {
    name: f"dummy-not-real-{name.lower()}"
    for name in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GOOGLE_GEMINI_API_KEY",
        "GATEWAY_API_KEY",
        "MH_JIRA_TOKEN",
        "MH_SERVICE_KEY",
        "MH_SESSION_KEY",
        "MH_OPERATOR_KEY",
        "MH_TASK_API_KEY",
    )
}
APP_KEY = "dummy-not-real-" + "github-app-key"


def test_no_area_a_user_or_a_muxxy_dev_reads_holds_a_credential(monkeypatch, tmp_path):
    """Every credential the deployment has is set to a known value, and every area each role reads is read: none of
    the values is in any answer. A setting holds no credential, so reading it exposes none."""
    for name, value in CREDENTIALS.items():
        monkeypatch.setenv(name, value)
    key_file = tmp_path / "app.pem"
    key_file.write_text(f"-----BEGIN RSA PRIVATE KEY-----\n{APP_KEY}\n-----END RSA PRIVATE KEY-----\n")
    monkeypatch.setenv("MH_GITHUB_APPS", f"davecthomas=123:{key_file}")
    secrets = [*CREDENTIALS.values(), APP_KEY]
    with TestClient(_planner()) as planner:
        read: dict[str, int] = {}
        for method, route in _operations(planner.app):
            if method != "GET":
                continue
            for path in _concrete(route):
                found = access_levels.asks("GET", path)
                for role in ROLES:
                    if path != access_levels.CONFIG and (
                        found is None or not access_levels.at_least(access_levels.level(role, found[0], "x"), found[1])
                    ):
                        continue
                    answer = planner.get(path, params=QUERIES.get(path), headers=_as(role))
                    assert answer.status_code == 200, (role, path, answer.text)
                    held = [secret for secret in secrets if secret in answer.text]
                    assert held == [], f"{role} reads {held} at {path}"
                    read[role] = read.get(role, 0) + 1
    assert read["user"] >= 2 * (len(KINDS) - 3) and read["muxxy_dev"] > read["user"], read
