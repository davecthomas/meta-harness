"""A conversation's tools through the planner's own service: each answers from what the pages are served, as
the person talking. A scripted wire stands in for the HTTP Gateway's socket."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from meta_harness import db, remote
from meta_harness.planner import talk_api
from meta_harness.planner.service import create_app

from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker


class Asking:
    """The gateway's side of a conversation whose model calls these tools one after another, then speaks."""

    def __init__(self, calls: list[tuple[str, dict]]) -> None:
        self.wire = remote.Staged(self.react)
        self.calls, self.results = list(calls), []

    def _next(self) -> list[str]:
        if not self.calls:
            return [json.dumps({"type": "turn_end"})]
        name, given = self.calls.pop(0)
        return [
            json.dumps({"type": "tool_call", "tool_call_id": f"c-{len(self.results)}", "name": name, "input": given})
        ]

    def react(self, frame: str | bytes) -> list[str] | None:
        sent = json.loads(frame)
        if sent["type"] == "session.start":
            return [json.dumps({"type": "session.started", "session_id": "s-1"})]
        if sent["type"] == "text":
            return self._next()
        if sent["type"] == "tool_result":
            self.results.append((sent["result"], sent["is_error"]))
            return self._next()
        if sent["type"] == "session.end":
            self.wire.say(json.dumps({"type": "session.ended", "reason": "client", "usage": {}})).end()
        return None


@pytest.fixture
def world(migrated, registry, monkeypatch):  # noqa: F811
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "k")
    monkeypatch.setattr(talk_api, "_filed", lambda: {"engine": "openai-realtime", "model": "gpt-talk"})
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'canceled' WHERE status <> 'canceled'")
    asking: list[Asking] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        if request.headers.get("upgrade") == "websocket":
            return httpx.Response(101, extensions={remote.WIRE: asking[-1].wire})
        return httpx.Response(404, json={"detail": "not in this test"})

    events, tasks = Events(), FakeTasks()
    app = create_app(
        events, WritingTracker(), tasks, operator_keys={"op-key": "dave"}, service_keys={},
        sweep_seconds=0, titler=_no_title, gateway_transport=httpx.MockTransport(gateway),
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, asking, events, tasks


def _talk(
    client: TestClient, asking: list[Asking], calls: list[tuple[str, dict]], headers: dict[str, str] = OPERATOR
) -> list[tuple[dict, bool]]:
    """One conversation whose model makes these calls: each tool's answer, with whether it was an error. headers: who
    holds it."""
    asking.append(Asking(calls))
    with client.websocket_connect("/v1/me/talk", headers=headers) as ws:
        # A console sends its pages first. One that sends none is waited for.
        ws.send_json({"type": "pages", "pages": []})
        assert [ws.receive_json()["type"] for _ in range(2)] == ["started", "suggest"]
        ws.send_json({"type": "text", "text": "How is it going?"})
        said: list[str] = []
        while (kind := ws.receive_json()["type"]) != "turn_end":
            said.append(kind)
        ws.send_json({"type": "end"})
        assert ws.receive_json()["reason"] == "you"
    assert said == ["understood", "suggest"] * len(calls)
    return asking[-1].results


@pytest.mark.db
def test_the_tools_answer_from_the_planners_own_goal_list_goal_row_plan_and_search(world):
    client, asking, _, _ = world
    made = client.post(
        "/v1/goals",
        json={"statement": "Speed up the build by caching dependencies.", "title": "Speed up the build",
              "repos": ["davecthomas/meta-harness"], "label": "x"},
        headers=OPERATOR,
    )  # fmt: skip
    assert made.status_code == 201, made.text
    title = client.get(f"/v1/goals/{made.json()['id']}", headers=OPERATOR).json()["title"]

    listed, one, its_plan, missing = _talk(
        client, asking, [("goals", {}), ("goal", {"name": title}), ("plan", {}), ("goal", {"name": "no such goal"})]
    )

    assert listed[1] is False and listed[0]["count"] == 1
    served = client.get("/v1/goals", headers=OPERATOR).json()["goals"][0]
    # The tool says what the goal list's row says, and no id.
    assert listed[0]["goals"] == [
        {"title": title, "status": served["status"], "standing": (served["standing"] or {}).get("state") or "",
         "why": (served["standing"] or {}).get("reason") or ""}
    ]  # fmt: skip
    assert one[1] is False and (one[0]["title"], one[0]["status"]) == (title, served["status"])
    assert one[0]["cost_usd"] == served["cost_usd"] and made.json()["id"] not in json.dumps(one[0])
    # "Its plan", with no name, is the plan of the goal just spoken of, as its page shows it.
    shown = client.get(f"/v1/goals/{made.json()['id']}/plan", headers=OPERATOR).json()
    assert its_plan[1] is False
    assert (
        its_plan[0] == {"plan": None, "says": shown["decision"]["says"]} if not shown["plan"] else its_plan[0]["says"]
    )
    assert missing[1] is False and missing[0]["found"] == 0 and "No goal fits that name." in missing[0]["tell"]


@pytest.mark.db
def test_most_recent_finds_an_ended_goal_and_a_tasks_runs_are_the_attempts_tabs(world):
    client, asking, events, tasks = world
    made = client.post(
        "/v1/goals",
        json={"statement": "Split the test job.", "title": "Split the test job",
              "repos": ["davecthomas/meta-harness"], "label": "y"},
        headers=OPERATOR,
    ).json()  # fmt: skip
    assert client.post(f"/v1/goals/{made['id']}/cancel", headers=OPERATOR).status_code == 200
    moment = "2026-12-06T10:00:00+00:00"
    tasks.tasks["t-run"] = {"id": "t-run", "title": "Add a cache", "status": "failed", "pr_url": None, "goal_id": None,
                            "created_at": moment, "status_changed_at": moment}  # fmt: skip
    events.emit(
        "attempt_finished",
        {"attempt": 1, "candidate": "a", "decision": "final", "spent_usd": "1"},
        task_id="t-run",
        run_id="t-run:run-1",
    )

    goal, task = _talk(client, asking, [("goal", {"name": "most recent"}), ("task", {"name": "most recent"})])

    assert goal[1] is False and (goal[0]["title"], goal[0]["status"]) == (made["title"], "canceled")
    assert task[1] is False and task[0]["title"] == "Add a cache"
    shown = client.get("/v1/pulls/t-run/attempts", headers=OPERATOR).json()["attempts"]
    run = next(part for part in task[0]["parts"] if part["kind"] == "run")
    assert run["count"] == len(shown) == 1 and run["newest"][0]["name"] == f"Attempt {shown[0]['attempt']}"
