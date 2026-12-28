# Created by Muxxy in run t-920f78c30fb5:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The plan's routes say what they do, and plan review runs at once."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.routing import APIRoute

from meta_harness import spoken
from meta_harness.planner import plan_api

WAITING = Path(__file__).parents[1] / "spoken_waiting" / "planner_parts.txt"


def _routes() -> list[APIRoute]:
    """The routes `plan_api.register` adds, read from a bare app with the collaborators stubbed out."""
    import inspect
    from unittest.mock import MagicMock

    app = FastAPI()
    args = {name: MagicMock() for name in list(inspect.signature(plan_api.register).parameters)[1:]}
    plan_api.register(app, **args)
    return [r for r in app.routes if isinstance(r, APIRoute)]


def test_every_plan_route_a_person_can_call_has_an_entry() -> None:
    """A route still on the waiting list (the enrich routes, which this file does not cover) is left out."""
    waiting = {line.strip() for line in WAITING.read_text().splitlines()}
    bare = [
        f"{method} {r.path}"
        for r in _routes()
        if spoken._entry_of(r) is None and spoken.callable(r)
        for method in sorted(r.methods or set())
        if f"{method} {r.path}" not in waiting
    ]
    assert bare == []


def test_plan_review_runs_at_once() -> None:
    [route] = [r for r in _routes() if r.path == "/v1/goals/{goal_id}/plan/review"]
    entry = spoken._entry_of(route)
    assert isinstance(entry, spoken.Spoken) and entry.at_once


def test_a_route_with_a_path_parameter_no_one_says_is_unspoken() -> None:
    by_path = {r.path: spoken._entry_of(r) for r in _routes()}
    for path in (
        "/v1/goals/{goal_id}/plan/versions/{version}",
        "/v1/goals/{goal_id}/plan/review/findings/{finding_id}/dismiss",
    ):
        assert isinstance(by_path[path], spoken.Unspoken)
