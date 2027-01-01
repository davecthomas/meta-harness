"""`GET /v1/goals` narrowed to one goal type, the newest started first (planner/goal_types.py `only`)."""

from datetime import UTC, datetime, timedelta

import goal_rows
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from meta_harness import db
from meta_harness.planner import goal_types

from .test_owners import _as, _user, console, migrated, registry  # noqa: F401 - fixtures

pytestmark = pytest.mark.db

NEWEST_STARTED = {"sort": "started", "descending": "true"}


def _made(owner: str, created: int, started: int | None = None, **columns: object) -> str:
    """A goal of this person's, created and started this many days ago, or never started."""
    now = datetime.now(UTC)
    at = now - timedelta(days=started) if started is not None else None
    with db.connect(autocommit=True) as conn:
        return goal_rows.insert(conn, owner, created_at=now - timedelta(days=created), started_at=at, **columns)


def _listed(client: TestClient, who: str, **params: object) -> tuple[list[str], int]:
    """The ids on the page this person gets, in order, and how many goals match."""
    answer = client.get("/v1/goals", params=params, headers=_as(who))
    assert answer.status_code == 200, answer.text
    return [goal["id"] for goal in answer.json()["goals"]], answer.json()["total"]


def test_the_newest_goal_from_a_document_is_given_with_a_newer_goal_of_another_type_present(
    console: TestClient,  # noqa: F811
) -> None:
    ana, bo = _user("ana"), _user("bo")
    # Created first and started last, so the order is not the one they were created in.
    newest = _made(ana, 9, 2, goal_type="spec", status="met")
    oldest = _made(ana, 8, 7, goal_type="spec")
    unstarted = _made(ana, 4, goal_type="spec", status="paused")
    canceled = _made(ana, 6, 5, goal_type="spec", status="canceled")
    described = _made(ana, 3, 1, goal_type="describe")
    _made(bo, 1, 0, goal_type="spec")

    assert _listed(console, ana, limit=1, **NEWEST_STARTED) == ([described], 5)
    assert _listed(console, ana, limit=1, type="spec", **NEWEST_STARTED) == ([newest], 4)
    # One that has not started counts from when it was created, and one that ended is in the list.
    whole = [newest, unstarted, canceled, oldest]
    assert _listed(console, ana, type="spec", **NEWEST_STARTED) == (whole, 4)
    assert _listed(console, ana, type="spec", limit=2, offset=1, **NEWEST_STARTED) == (whole[1:3], 4)
    assert _listed(console, ana, type="spec", status="met,canceled", **NEWEST_STARTED) == ([newest, canceled], 2)
    # A sort the service works out from its rows, as the cost is, orders the goals of the type alone.
    assert set(_listed(console, ana, type="spec", sort="cost")[0]) == set(whole)


def test_a_goal_that_stores_no_type_is_listed_by_the_one_its_fields_make_it(console: TestClient) -> None:  # noqa: F811
    ana = _user("ana")
    watching = _made(ana, 2, watch=Jsonb({"repos": [], "stopped_at": None}))
    picked = _made(ana, 1)

    assert _listed(console, ana, type="watch") == ([watching], 1)
    assert _listed(console, ana, type="issues") == ([picked], 1)


def test_a_name_that_is_no_type_is_answered_with_the_types(console: TestClient) -> None:  # noqa: F811
    answer = console.get("/v1/goals", params={"type": "document"}, headers=_as(_user("ana")))

    assert answer.status_code == 422 and answer.json()["error"] == "UnknownType"
    assert answer.json()["detail"] == (
        "'document' is not a goal type. Use one of issues, spec, describe, watch, pull_request, self_healing."
    )
    assert all(kind.name in answer.json()["detail"] for kind in goal_types.TYPES)
