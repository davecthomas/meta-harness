"""The Inbox's items that inform: decided on the server, a sysadmin's alone, never a need, gone once read
(planner/informs.py, docs/technical-design.md, Notifications)."""

import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.planner import informs, needs
from meta_harness.planner.service import create_app

from .test_planner import Events, FakeTasks, FakeTracker, _no_title, migrated  # noqa: F401

pytestmark = pytest.mark.db

ISSUE = "https://tracker.example/VL-1"


def _as(who: str, role: str) -> dict[str, str]:
    return {"Authorization": "Bearer svc", "X-MH-Actor": who, "X-MH-Role": role}


ROOT = _as("root@example.com", "admin")
ANA = _as("ana@example.com", "user")
World = tuple[TestClient, Events, str]


def _event(events: Events, event_type: str, payload: dict[str, Any], at: datetime | None = None) -> None:
    events.emit(event_type, payload, time_utc=(at or datetime.now(UTC)).isoformat())


def _app(events: Events) -> Any:
    return create_app(
        events, cast(Any, FakeTracker()), cast(Any, FakeTasks()), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip


@pytest.fixture
def world(migrated: Any) -> Iterator[World]:  # noqa: F811
    signature = f"sig-{uuid.uuid4().hex}"
    now = datetime.now(UTC)
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.health_problem (signature, service, level, message, first_seen, last_seen, "
            "issue_url) VALUES (%s, 'planner', 'ERROR', 'could not write the update', %s, %s, %s)",
            (signature, now, now, ISSUE),
        )
    informs.forget()
    events = Events()
    with TestClient(_app(events)) as http:
        yield http, events, signature
    informs.forget()
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.health_problem WHERE signature = %s", (signature,))
        conn.execute(
            "DELETE FROM planner.inbox_read WHERE operator IN ('root@example.com', 'ana@example.com', 'ops@example.com')"
        )


def _served(http: TestClient, who: dict[str, str]) -> dict[str, Any]:
    response = http.get("/v1/needs", headers=who)
    assert response.status_code == 200, response.text
    return response.json()


def _filed(events: Events, signature: str, **more: Any) -> None:
    _event(events, "health_issue_filed", {"signature": signature, "ref": "VL-1", "by": "automatic", **more})


def test_an_issue_filed_on_its_own_informs_a_sysadmin_with_its_link_and_is_no_notification_and_no_need(
    world: World,
) -> None:
    http, events, signature = world
    _filed(events, signature)
    # One a sysadmin filed by the button is theirs already: it informs nobody.
    _event(events, "health_issue_filed", {"signature": signature, "ref": "VL-1", "by": "root@example.com"})
    served = _served(http, ROOT)
    assert [(i["kind"], i["title"], i["href"], i["to"]) for i in served["informs"]] == [
        ("issue_filed", "could not write the update", ISSUE, "")
    ]
    # Never a notification, never counted, never a need.
    assert [i["notify"] for i in served["informs"]] == [False]
    assert served["count"] == len(served["needs"])
    assert not {i["key"] for i in served["informs"]} & {n["key"] for n in served["needs"]}


def test_the_link_the_filing_recorded_comes_before_the_one_kept_now(world: World) -> None:
    http, events, signature = world
    _filed(events, signature, url="https://tracker.example/VL-2")
    assert [i["href"] for i in _served(http, ROOT)["informs"]] == ["https://tracker.example/VL-2"]


def test_only_a_sysadmin_is_informed_or_marks_an_item_read(world: World) -> None:
    http, events, signature = world
    _filed(events, signature)
    assert _served(http, ANA)["informs"] == []
    key = _served(http, ROOT)["informs"][0]["key"]
    assert http.post("/v1/sysadmin/informs/read", json={"keys": [key]}, headers=ANA).status_code == 403
    assert [i["key"] for i in _served(http, ROOT)["informs"]] == [key]


def test_an_item_read_leaves_that_sysadmins_inbox_alone(world: World) -> None:
    http, events, signature = world
    _filed(events, signature)
    key = _served(http, ROOT)["informs"][0]["key"]
    marked = http.post("/v1/sysadmin/informs/read", json={"keys": [key]}, headers=ROOT)
    assert marked.status_code == 200 and marked.json() == {"read": 1}
    assert _served(http, ROOT)["informs"] == []
    other = _as("ops@example.com", "admin")
    assert [i["key"] for i in _served(http, other)["informs"]] == [key]


def test_a_read_older_than_an_item_is_listed_is_forgotten(world: World) -> None:
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.inbox_read (operator, key, read_at) VALUES ('root@example.com', 'old', %s)",
            (datetime.now(UTC) - informs.KEPT - timedelta(hours=1),),
        )
    informs.mark_read("root@example.com", ["new"])
    with db.connect(autocommit=True) as conn:
        kept = conn.execute("SELECT key FROM planner.inbox_read WHERE operator = 'root@example.com'").fetchall()
    assert kept == [("new",)]


def test_a_first_sign_in_informs_each_sysadmin_at_once_with_the_users_page_and_no_other_user(world: World) -> None:
    http, events, _ = world
    # Read before it happened: the items worked out then are dropped by the event (kept.py), so it shows at once.
    assert _served(http, ROOT)["informs"] == []
    _event(events, "user_first_sign_in", {"email": "pat@example.com", "first_name": "Pat"})
    _event(events, "user_first_sign_in", {"email": "lee@example.com", "first_name": None})
    served = _served(http, ROOT)
    assert [(i["kind"], i["title"], i["to"], i["href"], i["notify"]) for i in served["informs"]] == [
        ("first_sign_in", "lee@example.com signed in to Muxxy for the first time.", "/sysadmin/users", "", True),
        ("first_sign_in", "Pat (pat@example.com) signed in to Muxxy for the first time.", "/sysadmin/users", "", True),
    ]
    assert served["count"] == len(served["needs"]), "it is never counted with the needs"
    assert _served(http, ANA)["informs"] == [], "a user who is not a sysadmin never gets it"
    # Once each sysadmin opens it, it leaves their Inbox, and stays in another's.
    key = served["informs"][1]["key"]
    assert http.post("/v1/sysadmin/informs/read", json={"keys": [key]}, headers=ROOT).status_code == 200
    assert key not in {i["key"] for i in _served(http, ROOT)["informs"]}
    assert key in {i["key"] for i in _served(http, _as("ops@example.com", "admin"))["informs"]}


def test_a_model_notice_notifies_each_sysadmin_and_opens_ai_models(world: World) -> None:
    http, events, _ = world
    assert _served(http, ROOT)["informs"] == []
    payload = {
        "model": "claude:claude-opus-4-5",
        "standing": "deprecated",
        "was": None,
        "sunset_date": "2027-01-22",
        "replacement": "claude:claude-opus-5-5",
        "used_by": ["Plan a goal", "the complex tier"],
    }
    _event(events, "model_standing_changed", payload, datetime.now(UTC) - timedelta(days=8))
    _event(events, "model_standing_changed", payload)
    [item] = _served(http, ROOT)["informs"]
    assert item["notify"] and item["to"] == "/config?kind=ai_models#models-to-replace"
    assert item["title"] == "claude-opus-4-5 stops working on Jan 22, 2027."
    assert item["what"] == "Plan a goal and the complex tier use it."
    assert _served(http, _as("ops@example.com", "admin"))["informs"] == [item]
    assert _served(http, _as("dev@example.com", "muxxy_dev"))["informs"] == []
    assert _served(http, ANA)["informs"] == []


def test_a_model_notice_with_no_sunset_date_still_names_the_work(world: World) -> None:
    http, events, _ = world
    _event(
        events,
        "model_standing_changed",
        {
            "model": "engine:older",
            "standing": "deprecated",
            "was": None,
            "sunset_date": None,
            "replacement": None,
            "used_by": ["the complex tier"],
        },
    )
    [item] = _served(http, ROOT)["informs"]
    assert item["title"] == "The provider plans to stop offering older but has given no date."
    assert item["what"] == "The complex tier uses it."


def _stopped(events: Events, owner: str, title: str, reason: str = "The task failed.") -> None:
    """A stop as the Task Manager records it (supervisor/stops.py)."""
    task = {"task": f"t-{title.lower().replace(' ', '-')}", "title": title, "goal": "g-1", "goal_owner": owner}
    _event(events, "task_stopped", {**task, "cause": "failed", "reason": reason})


def test_a_task_that_stops_in_another_users_goal_informs_each_sysadmin_but_the_goals_owner(world: World) -> None:
    http, events, _ = world
    before = _served(http, ROOT)
    assert before["informs"] == []
    _stopped(events, "ana@example.com", "Fix the login page", "The review of its pull request didn't pass.")
    _stopped(events, "Root@example.com", "Mine")
    # A task of no goal, and one of a goal Muxxy runs on itself, are no other user's.
    _stopped(events, "", "Loose")
    _stopped(events, "system", "Muxxys own")
    served = _served(http, ROOT)
    [item] = served["informs"]
    assert (item["kind"], item["title"], item["what"], item["to"], item["href"], item["notify"]) == (
        "task_stopped",
        "ana@example.com's task stopped: Fix the login page",
        "The review of its pull request didn't pass.",
        "/tasks/t-fix-the-login-page",
        "",
        True,
    )
    assert "owner" not in item, "what decides who is served it is not served"
    assert served["needs"] == before["needs"], "it asks nothing of the sysadmin"
    assert _served(http, ANA)["informs"] == [], "the goal's owner is no sysadmin, and has it in what needs them"
    other = {i["title"] for i in _served(http, _as("ops@example.com", "admin"))["informs"]}
    assert other == {"ana@example.com's task stopped: Fix the login page", "root@example.com's task stopped: Mine"}


def _resized(events: Events, asked_by: str = "auto-scaling", **more: Any) -> None:
    """A change of the VM's size as the planner records it (costs/machine.py)."""
    sizes = {"machine_type": "n2-highmem-32", "slots": 24, "from_machine_type": "e2-highmem-16", "from_slots": 12}
    costs = {"usd_per_month": 1529.39, "from_usd_per_month": 527.57}
    payload = {"changed_at": datetime.now(UTC).isoformat(), **sizes, **costs, "asked_by": asked_by, **more}
    _event(events, "machine_size_changed", payload)


def test_a_resize_auto_scaling_asked_for_informs_each_sysadmin_with_both_sizes_and_what_it_costs(world: World) -> None:
    http, events, _ = world
    before = _served(http, ROOT)
    assert before["informs"] == []
    _resized(events)
    served = _served(http, ROOT)
    [item] = served["informs"]
    assert (item["kind"], item["title"], item["what"], item["to"], item["href"], item["notify"]) == (
        "vm_resized",
        "Auto-scaling resized the server from 12 task sandboxes to 24.",
        "The server now costs about $1,002 more per month.",
        "/sysadmin/scale",
        "",
        True,
    )
    assert served["needs"] == before["needs"], "it asks nothing of the sysadmin"
    assert [i["key"] for i in _served(http, _as("ops@example.com", "admin"))["informs"]] == [item["key"]]
    assert _served(http, ANA)["informs"] == [], "a user who is not a sysadmin never gets it"


@pytest.mark.parametrize(
    ("now", "before", "what"),
    [
        (527.57, 1529.39, "The server now costs about $1,002 less per month."),
        (528.07, 527.57, "The server now costs about $1 more per month."),
        # The same to the dollar, either way.
        (528.06, 527.57, ""),
        (527.57, 528.06, ""),
        (527.57, 527.57, ""),
        # A size Machine prices lacks.
        (None, 527.57, ""),
        (527.57, None, ""),
    ],
)
def test_a_resize_says_how_much_more_or_less_the_vm_costs_when_that_is_known(
    world: World, now: float | None, before: float | None, what: str
) -> None:
    http, events, _ = world
    _resized(events, usd_per_month=now, from_usd_per_month=before)
    assert [i["what"] for i in _served(http, ROOT)["informs"]] == [what]


@pytest.mark.parametrize(
    ("before", "now", "sizes"),
    [
        (12, 4, "12 task sandboxes to 4"),
        (1, 12, "1 task sandbox to 12"),
        # Both machine types run as many, or a size has no number.
        (12, 12, "e2-highmem-16 to n2-highmem-32"),
        (None, 24, "e2-highmem-16 to n2-highmem-32"),
        (12, None, "e2-highmem-16 to n2-highmem-32"),
    ],
)
def test_a_resize_says_how_many_task_sandboxes_the_server_ran_and_runs_else_its_machine_types(
    world: World, before: int | None, now: int | None, sizes: str
) -> None:
    http, events, _ = world
    _resized(events, slots=now, from_slots=before)
    assert [i["title"] for i in _served(http, ROOT)["informs"]] == [f"Auto-scaling resized the server from {sizes}."]


def test_a_change_of_size_muxxy_did_not_ask_for_or_of_run_slots_alone_informs_nobody(world: World) -> None:
    http, events, _ = world
    _resized(events, asked_by="ada@example.com")
    _resized(events, asked_by="")
    _resized(events, machine_type="e2-highmem-16", slots=14)
    _resized(events, from_machine_type=None)
    # Version 1 of the event does not say who asked.
    sizes = {"machine_type": "n2-highmem-32", "slots": 24, "from_machine_type": "e2-highmem-16", "from_slots": 12}
    _event(events, "machine_size_changed", {"changed_at": datetime.now(UTC).isoformat(), **sizes})
    assert _served(http, ROOT)["informs"] == []


def _servers(events: Events, now: list[str], before: list[str], asked_by: str = "auto-scaling", **more: Any) -> None:
    """A change of the added servers as the planner records it (costs/autoscale.py). Each server runs 7 task sandboxes and
    costs $278.82 per month beside the main server's 12 and $527.57."""
    servers = {name: {"machine_type": "e2-highmem-8", "slots": 7} for name in {*now, *before}}
    payload = {
        "changed_at": datetime.now(UTC).isoformat(),
        "machine_type": "e2-highmem-16",
        "from_machine_type": "e2-highmem-16",
        "slots": 12 + 7 * len(now),
        "from_slots": 12 + 7 * len(before),
        "servers": {name: servers[name] for name in now},
        "from_servers": {name: servers[name] for name in before},
        "usd_per_month": 527.57 + 278.82 * len(now),
        "from_usd_per_month": 527.57 + 278.82 * len(before),
        "asked_by": asked_by,
    }
    _event(events, "machine_size_changed", {**payload, **more})


def test_a_server_auto_scaling_added_informs_each_sysadmin_with_what_muxxy_can_run_and_what_it_costs(
    world: World,
) -> None:
    http, events, _ = world
    before = _served(http, ROOT)
    _servers(events, ["mh-server-1"], [])
    served = _served(http, ROOT)
    [item] = served["informs"]
    assert (item["kind"], item["title"], item["what"], item["to"], item["href"], item["notify"]) == (
        "servers_changed",
        "Auto-scaling added a server. Muxxy can now run 19 task sandboxes, up from 12.",
        "The servers now cost about $279 more per month.",
        "/sysadmin/scale",
        "",
        True,
    )
    assert served["needs"] == before["needs"], "it asks nothing of the sysadmin"
    assert _served(http, ANA)["informs"] == [], "a user who is not a sysadmin never gets it"


ONE, TWO, THREE = "mh-server-1", "mh-server-2", "mh-server-3"


@pytest.mark.parametrize(
    ("now", "before", "more", "title", "what"),
    [
        (
            [],
            [ONE],
            {},
            "Muxxy removed a server. It can now run 12 task sandboxes, down from 19.",
            "The servers now cost about $279 less per month.",
        ),
        (
            [ONE, TWO, THREE],
            [ONE],
            {},
            "Auto-scaling added 2 servers. Muxxy can now run 33 task sandboxes, up from 19.",
            "The servers now cost about $558 more per month.",
        ),
        # A new server took the place of one that stayed down.
        ([TWO], [ONE], {}, "Muxxy replaced a server. It can still run 19 task sandboxes.", ""),
        (
            [THREE],
            [ONE, TWO],
            {},
            "Muxxy added a server and removed 2 servers. It can now run 19 task sandboxes, down from 26.",
            "The servers now cost about $279 less per month.",
        ),
        # The main server sets no number of its own, and a server has no price.
        ([ONE], [], {"slots": None, "usd_per_month": None}, "Auto-scaling added a server.", ""),
    ],
)
def test_the_item_says_how_many_servers_were_added_and_removed(
    world: World, now: list[str], before: list[str], more: dict[str, Any], title: str, what: str
) -> None:
    http, events, _ = world
    _servers(events, now, before, **more)
    assert [(i["title"], i["what"]) for i in _served(http, ROOT)["informs"]] == [(title, what)]


def test_a_change_of_the_servers_muxxy_did_not_ask_for_informs_nobody(world: World) -> None:
    http, events, _ = world
    _servers(events, [ONE], [], asked_by="ada@example.com")
    # Somebody deleted the server on Google Cloud.
    _servers(events, [], [ONE], asked_by="")
    assert _served(http, ROOT)["informs"] == []


def test_a_resize_from_before_servers_were_added_keeps_its_words(world: World) -> None:
    """The last version of the event names the added servers, and had none to name when the main server was resized."""
    http, events, _ = world
    size = {"machine_type": "n2-highmem-32", "slots": 24, "usd_per_month": 1529.39, "from_usd_per_month": 527.57}
    _servers(events, [], [], **size)
    [item] = _served(http, ROOT)["informs"]
    assert (item["kind"], item["title"], item["what"]) == (
        "vm_resized",
        "Auto-scaling resized the server from 12 task sandboxes to 24.",
        "The server now costs about $1,002 more per month.",
    )


def test_many_stopped_tasks_do_not_hide_an_issue_filed(world: World) -> None:
    http, events, signature = world
    _filed(events, signature)
    for n in range(informs.NEWEST):
        _stopped(events, "system", f"Muxxys own {n}")
    assert [i["kind"] for i in _served(http, ROOT)["informs"]] == ["issue_filed"]


def test_a_goal_system_health_started_before_the_self_healing_goal_informs_nobody(world: World) -> None:
    http, events, signature = world
    _event(events, "health_goal_started", {"signature": signature, "goal_id": "g-1", "by": "auto_start"})
    assert _served(http, ROOT)["informs"] == []


def test_an_item_older_than_a_week_or_of_no_time_is_not_listed(world: World) -> None:
    http, events, signature = world
    _filed(events, signature)
    events.stored[next(iter(events.stored))]["time_utc"] = (datetime.now(UTC) - informs.KEPT * 2).isoformat()
    events.emit("health_issue_filed", {"signature": signature, "ref": "VL-1", "by": "automatic"})
    assert _served(http, ROOT)["informs"] == []


def test_the_items_are_worked_out_once_for_every_poll_in_a_while(world: World) -> None:
    http, events, signature = world
    reads: list[dict[str, Any]] = []
    first = events.read

    def counted(*args: Any, **kwargs: Any) -> dict[str, Any]:
        if "health_issue_filed" in str(kwargs.get("event_type")):
            reads.append(kwargs)
        return first(*args, **kwargs)

    events.read = counted  # type: ignore[method-assign]
    _filed(events, signature)
    _served(http, ROOT)
    _served(http, _as("ops@example.com", "admin"))
    assert len(reads) == 1 and reads[0]["since"]


def test_an_unreadable_event_service_informs_of_nothing_and_is_logged_once(
    migrated: Any,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Broken(Events):
        def read(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("down")

    informs.forget()
    needs._informs_down.clear()
    with TestClient(_app(Broken())) as http, caplog.at_level(logging.INFO, "meta_harness.planner"):
        served = _served(http, ROOT)
        _served(http, ROOT)
    assert served["informs"] == []
    assert "check_events" in {n["action"] for n in served["needs"]}
    said = [r for r in caplog.records if "what informs a sysadmin could not be read" in r.getMessage()]
    assert [r.levelno for r in said] == [logging.INFO]
    needs._informs_down.clear()


def test_an_event_from_before_signatures_held_the_file_names_the_row_moved_from_it_or_none(migrated: Any) -> None:  # noqa: F811
    """Review of VL-15223: an older event's signature is the template two files' rows now share. The row moved
    from it holds its problem; failing that, the row whose issue the event names; else the item shows no row."""
    moved, shared = uuid.uuid4().hex[:16], uuid.uuid4().hex[:16]
    now = datetime.now(UTC)
    rows = [
        (f"{moved}-a", moved, moved, "moved row", None),
        (f"{moved}-b", moved, None, "other file", None),
        (f"{shared}-a", shared, None, "first file", "VL-2"),
        (f"{shared}-b", shared, None, "second file", None),
    ]
    with db.connect(autocommit=True) as conn:
        for signature, template, split_from, message, ref in rows:
            conn.execute(
                "INSERT INTO planner.health_problem (signature, template_signature, split_from, service, level, "
                "message, first_seen, last_seen, issue_ref) VALUES (%s, %s, %s, 'planner', 'ERROR', %s, %s, %s, %s)",
                (signature, template, split_from, message, now, now, ref),
            )
    try:
        found = informs._problems({moved, shared, f"{moved}-b"})
        assert found({"signature": moved})["message"] == "moved row"
        assert found({"signature": f"{moved}-b"})["message"] == "other file"
        assert found({"signature": shared, "ref": "VL-2"})["message"] == "first file"
        assert found({"signature": shared}) == {}, "two rows share it, and the event names no issue"
    finally:
        with db.connect(autocommit=True) as conn:
            conn.execute("DELETE FROM planner.health_problem WHERE signature = ANY(%s)", ([r[0] for r in rows],))
