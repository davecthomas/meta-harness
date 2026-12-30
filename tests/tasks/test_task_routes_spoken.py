# Created by Muxxy in run t-a19274555c08:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The task service's routes say what they do, or why they do not."""

from meta_harness import spoken
from meta_harness.tasks.service import create_app


class _NoEvents:
    def emit(self, event_type: str, payload: dict | None = None, **fields: object) -> str:
        return "e"


def _routes() -> dict[str, object]:
    app = create_app(_NoEvents(), caller_keys={"key": "ops"}, service_keys={})  # type: ignore[arg-type]
    found = {}
    for route in spoken.api_routes(app):
        for method in sorted((route.methods or set()) - {"HEAD", "OPTIONS"}):
            found[f"{method} {route.path}"] = route
    return found


def _entry(line: str) -> spoken.Spoken | spoken.Unspoken | None:
    return (_routes()[line].openapi_extra or {}).get(spoken.KEY)


def test_every_callable_route_of_the_tasks_app_has_an_entry() -> None:
    bare = [line for line, route in _routes().items() if spoken.callable(route) and _entry(line) is None]
    assert bare == []


def test_the_budget_route_runs_at_once_and_asks_first_to_end() -> None:
    entry = _entry("POST /v1/tasks/{task_id}/budget")
    assert isinstance(entry, spoken.Spoken)
    assert entry.at_once and entry.asks_first == {"action": ("end",)}
    assert {choice.value for choice in entry.takes["action"].choices} == {"raise", "end"}


def test_picking_an_attempt_goes_through_messages_as_a_choice_with_words() -> None:
    entry = _entry("POST /v1/tasks/{task_id}/messages")
    assert isinstance(entry, spoken.Spoken)
    assert entry.takes["text"].kind == "words"
    assert "choose" in {choice.value for choice in entry.takes["when"].choices}
    assert "use the second attempt" in entry.phrases


def test_the_review_round_routes_take_the_round_and_finding_as_numbers() -> None:
    for line in (
        "POST /v1/tasks/{task_id}/reviews/{round_no}/proceed",
        "POST /v1/tasks/{task_id}/reviews/{round_no}/findings/{finding}/dismiss",
    ):
        entry = _entry(line)
        assert isinstance(entry, spoken.Spoken)
        assert entry.takes["round_no"].kind == "number"
    assert (
        _entry("POST /v1/tasks/{task_id}/reviews/{round_no}/findings/{finding}/dismiss").takes["finding"].kind
        == "number"
    )


def test_approving_a_workflow_change_is_unspoken() -> None:
    entry = _entry("POST /v1/tasks/{task_id}/workflow-change/approve")
    assert isinstance(entry, spoken.Unspoken) and "digest" in entry.why
