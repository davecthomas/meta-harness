"""An app's sign-in and its tools through the real edge and the real planner (docs/specs/connect-apps.md). The other
tests of a connected app stand in for the planner, so only these fail when the two disagree about a route, a field or
who is asking."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from meta_harness import db, inbound
from meta_harness.config import store as config_store
from meta_harness.edge import app as edge
from meta_harness.edge import connect_tools
from meta_harness.events.client import new_event
from meta_harness.planner.service import create_app

from planner.test_planner import REPO, Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401
from planner.test_planning import WritingTracker, draft
from . import connecting
from .connecting import DAVE, FROM_CONSOLE, KEY, ORIGIN, SERVICE_KEY, asked, connected, refreshed, signed_in, tool

pytestmark = pytest.mark.db


class ToPlanner(httpx.MockTransport):
    """The edge's network to the planner. A call the edge awaits runs in a thread, so the edge goes on while the
    planner works, as it does over a network: a tool that stops waiting leaves the planner's request running."""

    def __init__(self, handler: Any) -> None:
        super().__init__(handler)
        self.pool = ThreadPoolExecutor()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        return await asyncio.get_running_loop().run_in_executor(self.pool, self.handler, request)

    def finish(self) -> None:
        """Returns once the planner has answered every request it was sent, whoever still waits for the answer."""
        self.pool.shutdown(wait=True)
        self.pool = ThreadPoolExecutor()


class Recorded(Events):
    """The planner's events, each with the tags the real client gives it (events/client.py new_event)."""

    def emit(self, event_type: str, payload: dict | None = None, **fields: Any) -> str:
        return super().emit(
            event_type, payload, **{**fields, "tags": new_event(event_type, "planner", **fields).get("tags") or {}}
        )


@contextlib.contextmanager
def edge_over_planner(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, events: Any, tracker: Any, tasks: Any
) -> Iterator[TestClient]:
    """An edge with Google sign-in on, whose planner is the real one over Postgres, with this tracker and these
    tasks behind it."""
    monkeypatch.setattr(config_store, "budget_policy", lambda fresh=False: "block")
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.app_connection")
    planner = create_app(
        events, tracker, tasks, operator_keys={}, service_keys={SERVICE_KEY: "console"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    (tmp_path / "index.html").write_text("<div id=root></div>")
    with TestClient(planner) as behind:
        # Every goal needs a saved budget (connect_goals.NO_BUDGET).
        person = {"Authorization": f"Bearer {SERVICE_KEY}", "X-MH-Actor": DAVE, "X-MH-Role": "user"}
        settings = behind.get("/v1/me/settings", headers=person).json()
        settings["planner"] = {**(settings.get("planner") or {}), "max_usd": "50"}
        saved = behind.put("/v1/me/settings", json=settings, headers=person)
        assert saved.status_code == 200, saved.text

        def network(request: httpx.Request) -> httpx.Response:
            sent = behind.request(
                request.method, request.url.raw_path.decode(), content=request.content, headers=dict(request.headers)
            )
            return httpx.Response(sent.status_code, content=sent.content, headers={"content-type": "application/json"})

        to_planner = ToPlanner(network)
        app = edge.create_app(
            dist=tmp_path, service_key=SERVICE_KEY, transport=to_planner, operators={DAVE},
            google_client_id="client-1", session_key=KEY, console_origin=ORIGIN, verify_google=lambda token: token,
            stream_origin="https://edge-123.us-central1.run.app", identity="",
        )  # fmt: skip
        app.state.to_planner = to_planner
        try:
            with TestClient(app, base_url="https://testserver", follow_redirects=False) as front:
                yield front
        finally:
            to_planner.pool.shutdown(wait=True)


@pytest.fixture
def client(migrated: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:  # noqa: F811
    with edge_over_planner(tmp_path, monkeypatch, Events(), FakeTracker(), FakeTasks()) as front:
        yield front


@pytest.fixture
def world(migrated: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple]:  # noqa: F811
    """The same edge and planner, with a tracker that creates issues, and what the planner emitted and started."""
    events, tracker, tasks = Events(), WritingTracker(), FakeTasks()
    with edge_over_planner(tmp_path, monkeypatch, events, tracker, tasks) as front:
        yield front, events, tracker, tasks
    with db.connect(autocommit=True) as conn:
        # No test leaves an approval claimed: a planner that starts in a later test would carry it on.
        conn.execute(
            "UPDATE planner.goal SET approving_at = NULL, approving_by = NULL, approving_track = NULL, "
            "approving_version = NULL WHERE approving_at IS NOT NULL"
        )


def _planning_tasks(tasks: Any, goal: str) -> list[dict]:
    return [each for each in tasks.tasks.values() if each.get("goal_id") == goal and each["task_type"] == "plan"]


def _goal_with_a_plan(client: TestClient, token: str, events: Any, tasks: Any) -> str:
    """A goal the app made, whose plan, version 1, waits for approval. The goal's planning task ends having drafted
    two tasks, and the planner's own code makes them the plan: no planning run is needed."""
    made = tool(
        client,
        token,
        "create_goal",
        {"start": "description", "statement": "Add exports", "repos": [REPO], "max_usd": 5},
    )
    assert not made["refused"], made["text"]
    goal = made["facts"]["id"]
    (task,) = _planning_tasks(tasks, goal)
    for each in (draft("store"), draft("api", ("store",))):
        events.emit("issue_drafted", each, task_id=task["id"])
    task["status"] = "closed"
    # The first read makes the ended task's drafts the plan.
    tool(client, token, "get_plan", {"goal": goal})
    return goal


def test_an_app_signs_in_makes_a_goal_refreshes_and_is_disconnected(client: TestClient) -> None:
    app = connected(client)
    token = app["access_token"]

    assert REPO in tool(client, token, "list_repos")["text"]
    made = tool(
        client, token, "create_goal", {"start": "description", "statement": "Tidy it", "repos": [REPO], "max_usd": 5}
    )
    assert not made["refused"], made["text"]
    assert made["facts"]["started"] is True and made["facts"]["max_usd"] == "5"
    assert made["facts"]["id"] in [each["id"] for each in tool(client, token, "list_goals")["facts"]["goals"]]

    renewed = refreshed(client, app["client_id"], app["refresh_token"]).json()
    assert asked(client, renewed["access_token"], "tools/list").status_code == 200

    # The person disconnects it on Settings, and both access tokens stop at once, an hour before they end.
    signed_in(client)
    (listed,) = client.get("/v1/me/connections").json()["connections"]
    assert client.delete(f"/v1/me/connections/{listed['id']}", headers=FROM_CONSOLE).json() == {"connections": []}
    client.cookies.clear()
    assert asked(client, token, "tools/list").status_code == 401
    assert asked(client, renewed["access_token"], "tools/list").status_code == 401
    assert refreshed(client, app["client_id"], renewed["refresh_token"]).json()["error"] == "invalid_grant"


def test_an_app_makes_a_goal_that_merges_itself_only_once_the_person_turned_that_on(client: TestClient) -> None:
    asked_for = {
        "start": "description", "statement": "Tidy it", "repos": [REPO], "max_usd": 5, "autonomy": "assertive",
    }  # fmt: skip
    token = connected(client)["access_token"]
    refused = tool(client, token, "create_goal", asked_for)
    assert refused["refused"] and "The person can allow them for apps in Settings" in refused["text"]

    signed_in(client)
    settings = client.get("/v1/me/settings").json()
    assert settings["apps_may_merge"] is False, "off until the person turns it on"
    saved = client.put("/v1/me/settings", json={**settings, "apps_may_merge": True}, headers=FROM_CONSOLE)
    assert saved.status_code == 200, saved.text
    client.cookies.clear()

    try:
        made = tool(client, token, "create_goal", asked_for)
    finally:
        signed_in(client)
        client.put("/v1/me/settings", json=settings, headers=FROM_CONSOLE)
        client.cookies.clear()
    assert not made["refused"], made["text"]
    assert made["facts"]["autonomy"] == "full"
    # Turned off again, the app approves nothing for the goal it made.
    held = tool(client, token, "approve_plan", {"goal": made["facts"]["id"], "version": 1})
    assert held["refused"] and "merges its pull requests with nobody asked" in held["text"]


def test_a_code_used_twice_ends_the_connection_the_planner_keeps(client: TestClient) -> None:
    verifier, challenge = connecting.pkce()
    app_id = connecting.client_id(client)
    code = connecting.allowed(signed_in(client), connecting.sealed(client, app_id, challenge))["code"]
    client.cookies.clear()
    first = connecting.traded(client, app_id, code, verifier).json()
    assert asked(client, first["access_token"], "tools/list").status_code == 200

    assert connecting.traded(client, app_id, code, verifier).json()["error"] == "invalid_grant"
    assert asked(client, first["access_token"], "tools/list").status_code == 401


def test_an_app_reads_a_plan_edits_a_task_is_held_to_the_newest_version_and_approves_it(world: tuple) -> None:
    client, events, tracker, tasks = world
    token = connected(client)["access_token"]
    goal = _goal_with_a_plan(client, token, events, tasks)

    read = tool(client, token, "get_plan", {"goal": goal})
    assert not read["refused"], read["text"]
    assert read["facts"]["version"] == 1 and [each["id"] for each in read["facts"]["tasks"]] == ["store", "api"]
    assert read["facts"]["goal"]["max_usd"] == "5" and read["facts"]["cannot_approve"] == []

    edited = tool(
        client,
        token,
        "edit_plan",
        {"goal": goal, "version": 1, "change": [{"id": "api", "title": "Serve the exports"}]},
    )
    assert not edited["refused"], edited["text"]
    assert edited["facts"]["version"] == 2 and edited["facts"]["changed"]["changed"] == ["api"]
    assert edited["facts"]["cannot_approve"] == []
    again = tool(client, token, "get_plan", {"goal": goal})["facts"]
    assert {each["id"]: each["title"] for each in again["tasks"]} == {
        "store": "Build store",
        "api": "Serve the exports",
    }
    kept = tool(client, token, "get_plan", {"goal": goal, "task": "store"})["facts"]["task"]
    assert kept["text"] == draft("store")["body"], "the task the edit did not name is as it was"

    # The version the app read first is no longer the newest: neither an edit nor an approval of it goes through.
    old = tool(client, token, "edit_plan", {"goal": goal, "version": 1, "remove": ["store"]})
    assert old["refused"] and "Version 1 is no longer this plan's newest: version 2 is." in old["text"]
    stale = tool(client, token, "approve_plan", {"goal": goal, "version": 1})
    assert stale["refused"], stale["text"]
    assert "version 1 is no longer the plan's newest: version 2 is" in stale["text"], "the planner's own refusal"
    assert tracker.created == [] and tool(client, token, "get_plan", {"goal": goal})["facts"]["version"] == 2

    done = tool(client, token, "approve_plan", {"goal": goal, "version": 2})
    assert not done["refused"], done["text"]
    assert done["facts"]["approved"] is True and done["facts"]["goal"]["status"] == "active"
    assert sorted(each.title for each in tracker.created) == ["Build store", "Serve the exports"]
    assert "Its 2 new tasks are issues now" in done["text"]

    # Where each task stands, as the goal's Board has it: the store first, and the API waiting for it by name.
    went = tool(client, token, "get_progress", {"goal": goal})
    assert not went["refused"], went["text"]
    by_title = {each["title"]: each for each in went["facts"]["tasks"]}
    assert {"Build store", "Serve the exports"} <= set(by_title) and went["facts"]["standing"]
    assert by_title["Serve the exports"]["group"] == by_title["Build store"]["group"] == "queued"
    assert by_title["Serve the exports"]["waits_for"] == [by_title["Build store"]["ref"]]

    # Its work has started: an app plans it again no more, and approves nothing twice.
    late = tool(client, token, "plan_again", {"goal": goal, "version": 2, "note": "Add CSV too."})
    assert late["refused"] and "an app plans a goal again only while its plan waits for approval" in late["text"]
    twice = tool(client, token, "approve_plan", {"goal": goal, "version": 2})
    assert twice["refused"] and len(tracker.created) == 2
    assert len(_planning_tasks(tasks, goal)) == 1


def test_an_app_has_a_goal_planned_again_from_the_version_it_read(world: tuple) -> None:
    client, events, tracker, tasks = world
    token = connected(client)["access_token"]
    goal = _goal_with_a_plan(client, token, events, tasks)

    old = tool(client, token, "plan_again", {"goal": goal, "version": 7, "note": "Use CSV, not JSON."})
    assert old["refused"] and "version 1" in old["text"] and len(_planning_tasks(tasks, goal)) == 1

    started = tool(client, token, "plan_again", {"goal": goal, "version": 1, "note": "Use CSV, not JSON."})
    assert not started["refused"], started["text"]
    assert started["facts"]["planning"] is True and started["facts"]["from_version"] == 1
    first, second = _planning_tasks(tasks, goal)
    assert second["status"] == "queued" and "Use CSV, not JSON." in second["description"]

    # While that run drafts, the app can start no second one, and approves nothing.
    drafting = tool(client, token, "plan_again", {"goal": goal, "version": 1, "note": "And XML."})
    assert drafting["refused"] and len(_planning_tasks(tasks, goal)) == 2
    waiting = tool(client, token, "approve_plan", {"goal": goal, "version": 1})
    assert waiting["refused"] and "still drafting" in waiting["text"] and tracker.created == []


def test_an_app_starts_no_planning_run_for_a_goal_that_spent_its_budget(world: tuple) -> None:
    client, events, tracker, tasks = world
    token = connected(client)["access_token"]
    goal = _goal_with_a_plan(client, token, events, tasks)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET spent_usd = 100 WHERE id = %s", (goal,))

    refused = tool(client, token, "plan_again", {"goal": goal, "version": 1, "note": "Use CSV, not JSON."})

    assert refused["refused"] and "has spent its budget" in refused["text"], refused["text"]
    assert len(_planning_tasks(tasks, goal)) == 1, "no planning task was made"


@pytest.mark.overlapping
def test_an_approval_slower_than_the_tools_wait_answers_with_its_progress_and_still_finishes(
    world: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tracker holds the approval's first issue. The tool stops waiting and says how far the approval is, a
    second press says the same and starts nothing, and the planner finishes the approval once the tracker goes on:
    each task becomes one issue. The requests overlap on purpose (`overlapping`)."""
    client, events, tracker, tasks = world
    token = connected(client)["access_token"]
    goal = _goal_with_a_plan(client, token, events, tasks)
    create = tracker.create_issue
    writing, go_on = threading.Event(), threading.Event()

    async def slow(*args: Any, **kwargs: Any) -> Any:
        writing.set()
        while not go_on.is_set():
            await asyncio.sleep(0.01)
        return await create(*args, **kwargs)

    tracker.create_issue = slow
    asks = connect_tools.AsThePerson.ask

    async def wait_runs_out_once_the_approval_writes(
        self: Any, caller: Any, method: str, path: str, **sent: Any
    ) -> Any:
        """The tool's wait for the approval ends while the tracker holds the first issue, as it does after
        APPROVE_WAIT_SECONDS of a long approval (test_connect_plans.py runs the real wait out)."""
        if method != "POST" or not path.endswith("/approve") or writing.is_set():
            return await asks(self, caller, method, path, **sent)
        sending = asyncio.ensure_future(asks(self, caller, method, path, **sent))
        while not writing.is_set() and not sending.done():
            await asyncio.sleep(0.01)
        if sending.done():
            return sending.result()
        raise TimeoutError

    monkeypatch.setattr(connect_tools.AsThePerson, "ask", wait_runs_out_once_the_approval_writes)

    going = tool(client, token, "approve_plan", {"goal": goal, "version": 1})
    again = tool(client, token, "approve_plan", {"goal": goal, "version": 1})

    for answer in (going, again):
        assert not answer["refused"], answer["text"]
        assert answer["facts"]["approved"] is False and answer["facts"]["approving"] == {"created": 0, "of": 2}
        assert "The approval of version 1 is running: 0 of its 2 tasks exist so far." in answer["text"]
    assert tracker.created == []

    go_on.set()
    client.app.state.to_planner.finish()  # type: ignore[attr-defined]
    assert [each.title for each in tracker.created] == ["Build store", "Build api"], "each task once"
    after = tool(client, token, "get_plan", {"goal": goal})["facts"]
    assert (after["goal"]["status"], after["approving"], after["approve_error"]) == ("active", None, None)


def test_the_history_tells_what_an_app_did_from_what_its_person_did(
    migrated: Any,  # noqa: F811
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The goal, the plan edit and the approval an app made carry the name it gave, in the events and in what the
    console shows. The person's own edit carries none, and a browser cannot send the name."""
    events, tracker, tasks = Recorded(), WritingTracker(), FakeTasks()
    with edge_over_planner(tmp_path, monkeypatch, events, tracker, tasks) as client:
        token = connected(client)["access_token"]
        goal = _goal_with_a_plan(client, token, events, tasks)
        change = {"goal": goal, "version": 1, "change": [{"id": "api", "title": "Serve the exports"}]}
        assert not tool(client, token, "edit_plan", change)["refused"]
        signed_in(client)
        drafts = client.get(f"/v1/goals/{goal}/plan").json()["plan"]["drafts"]
        from_console = {**FROM_CONSOLE, **inbound.app_header("Claude")}
        own = client.put(f"/v1/goals/{goal}/plan", json={"drafts": drafts}, headers=from_console)
        assert own.status_code == 200, own.text
        client.cookies.clear()
        done = tool(client, token, "approve_plan", {"goal": goal, "version": 3})
        assert not done["refused"], done["text"]
        signed_in(client)
        assert client.get(f"/v1/goals/{goal}").json()["created_by_app"] == "Claude"
        versions = client.get(f"/v1/goals/{goal}/plan/versions").json()["versions"]
        assert [each["created_by_app"] for each in versions] == [None, "Claude", None]
        shown = client.get(f"/v1/goals/{goal}/plan").json()
        assert (shown["approved_by"], shown["approved_by_app"]) == (DAVE, "Claude")

    told = [
        (each["event_type"], each["actor"], each["tags"].get("app"))
        for each in events.stored.values()
        if each["event_type"] in ("goal_created", "plan_saved", "plan_approved")
    ]
    assert told == [
        ("goal_created", DAVE, "Claude"),
        ("plan_saved", "planner", None),
        ("plan_saved", DAVE, "Claude"),
        ("plan_saved", DAVE, None),
        ("plan_approved", DAVE, "Claude"),
    ]
