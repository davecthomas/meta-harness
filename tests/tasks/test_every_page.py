"""Every task and every event is read, however many pages they take."""

from decimal import Decimal

import httpx

from meta_harness.events import pages
from meta_harness.planner import planning_spend
from meta_harness.tasks import client as task_client
from meta_harness.tasks.client import TaskClient
from meta_harness import remote


def _client(held: list[dict]) -> tuple[TaskClient, list[dict]]:
    """A client of a Task API that holds these tasks and, like the real one, refuses a page over 1,000."""
    asked: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        asked.append(params)
        limit, offset = int(params["limit"]), int(params["offset"])
        if limit > 1000:
            return httpx.Response(422, json={"detail": "limit is at most 1000"})
        return httpx.Response(200, json={"tasks": held[offset : offset + limit], "total": len(held)})

    tasks = TaskClient(base_url="http://tasks.test", api_key="k")
    tasks.http = remote.SyncRemote(
        "tasks", httpx.Client(base_url="http://tasks.test", transport=httpx.MockTransport(answer))
    )
    return tasks, asked


def test_a_list_with_no_limit_reads_every_page_and_one_with_a_limit_reads_one():
    held = [{"id": f"t-{n}"} for n in range(2 * task_client.PAGE + 1)]
    tasks, asked = _client(held)

    assert tasks.list(["queued"], "g-1", None) == held
    assert [a["offset"] for a in asked] == ["0", "1000", "2000"]
    assert all(a["status"] == "queued" and a["goal_id"] == "g-1" for a in asked)
    assert tasks.held_by("operator") == held and asked[-1]["has_it"] == "operator"

    before = len(asked)
    assert len(tasks.list(None, None, 5)) == 5 and len(asked) == before + 1


def test_a_page_asks_for_brief_rows_and_for_pull_requests_only_when_told_to():
    tasks, asked = _client([])
    tasks.page()
    tasks.page(brief=True, pr=True)
    assert asked[0] == {"limit": "25", "offset": "0", "smoke": "true"}, "every task, in the queue's order"
    assert not {"brief", "pr"} & asked[0].keys() and (asked[1]["brief"], asked[1]["pr"]) == ("true", "true")


def test_the_tasks_of_many_goals_are_read_every_page_in_batches_of_goals():
    """The planner's list of needs reads its open goals' tasks this way: a request names at most NAMED_AT_ONCE."""
    held = [{"id": f"t-{n}"} for n in range(task_client.PAGE + 1)]
    tasks, asked = _client(held)
    goals = [f"g-{n}" for n in range(task_client.NAMED_AT_ONCE + 1)]

    assert len(tasks.of_goals(goals)) == 2 * len(held)
    batches = [(a["goal_ids"].split(",")[0], len(a["goal_ids"].split(",")), a["offset"]) for a in asked]
    last = goals[-1]
    assert batches == [("g-0", 200, "0"), ("g-0", 200, "1000"), (last, 1, "0"), (last, 1, "1000")]
    assert tasks.of_goals([]) == [] and len(asked) == 4, "no goals, no read"


def test_tasks_are_read_by_their_ids_in_one_request():
    held = [{"id": "t-1"}, {"id": "t-2"}]
    tasks, asked = _client(held)
    assert tasks.of_ids(["t-1", "t-2"]) == held and [a["ids"] for a in asked] == ["t-1,t-2"]
    assert tasks.of_ids([]) == [] and len(asked) == 1, "no ids, no read: an empty filter would still be a request"


def test_a_list_with_no_tasks_ends():
    tasks, asked = _client([])
    assert tasks.list(None, None, None) == [] and len(asked) == 1


class Events:
    """An event service that answers with one page at a time."""

    def __init__(self, count: int) -> None:
        self.events = [{"position": n, "payload": {"spent_usd": "0.01"}} for n in range(1, count + 1)]

    def read(self, from_position: int, limit: int, **filters: str) -> dict:
        if filters.get("event_type") == ",".join(planning_spend.REQUESTS):
            # Who asked for each planning run (planning_spend.requesters): no one recorded it here.
            assert filters == {"goal_id": "g-1", "event_type": ",".join(planning_spend.REQUESTS)}
            return {"events": []}
        assert filters == {"task_id": "t-new", "event_type": "attempt_finished"}
        return {"events": [e for e in self.events if e["position"] > from_position][:limit]}


def test_every_event_is_read_past_a_full_page():
    for count in (0, pages.PAGE, pages.PAGE + 1):
        events = Events(count)
        found = pages.every(events.read, task_id="t-new", event_type="attempt_finished")
        assert found == events.events


def test_planning_counts_a_run_past_the_first_page_of_tasks_and_of_events():
    others = [{"id": f"t-{n}", "task_type": "bug"} for n in range(task_client.PAGE)]
    newest = {"id": "t-new", "task_type": "plan", "external_ref": "plan-fix:g-1:2", "created_at": "2026-11-30"}
    tasks, _ = _client([*others, newest])

    assert planning_spend.unasked("g-1", tasks, Events(pages.PAGE + 1)) == Decimal("50.01")


def test_the_events_of_many_tasks_are_read_in_batches_of_ids_not_one_read_a_task():
    asked: list[dict] = []

    def read(from_position: int, limit: int, **filters: str) -> dict:
        asked.append(filters)
        return {"events": [{"position": 1, "task_id": filters["task_id"].split(",")[0]}]}

    ids = [f"t-{n}" for n in range(pages.IDS_PER_READ * 2 + 50)]
    found = pages.for_tasks(read, [*ids, "", ids[0]], event_type="attempt_finished")
    assert [len(a["task_id"].split(",")) for a in asked] == [pages.IDS_PER_READ, pages.IDS_PER_READ, 50]
    assert all(a["event_type"] == "attempt_finished" for a in asked) and len(found) == 3
    assert pages.for_tasks(read, []) == [] and len(asked) == 3, "no tasks, no read"
