"""The VM's size over time, and the marks the cost charts draw at each change.

The metadata server is a fake transport and the event service a list: no Google Cloud.
"""

import logging
from datetime import UTC, date, datetime

import httpx
import jsonschema
import psycopg
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from meta_harness import auth, db, migrations, said
from meta_harness.costs import api as costs_api
from meta_harness.costs import compare, machine, restart
from meta_harness.events import types


@pytest.fixture(scope="module", autouse=True)
def migrated():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.fixture
def clean():
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM costs.machine_size")
        conn.execute("DELETE FROM costs.size_ask")


class Events:
    def __init__(self):
        self.emitted: list[tuple[str, dict, dict]] = []

    def emit(self, event_type, payload=None, **fields):
        self.emitted.append((event_type, payload or {}, fields))
        return str(len(self.emitted))


def _vm(machine_type: str) -> httpx.MockTransport:
    """The metadata server of a VM of this machine type."""

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.headers["Metadata-Flavor"] == "Google"
        assert request.url.path == "/computeMetadata/v1/instance/machine-type"
        return httpx.Response(200, text=f"projects/123/machineTypes/{machine_type}")

    return httpx.MockTransport(answer)


def _off_the_vm() -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no metadata server here", request=request)

    return httpx.MockTransport(answer)


def _rows() -> list[tuple]:
    with db.connect(autocommit=True) as conn:
        return conn.execute(
            "SELECT machine_type, slots, from_machine_type, from_slots FROM costs.machine_size ORDER BY changed_at"
        ).fetchall()


def _record(events: Events, machine_type: str, at: datetime) -> machine.Size | None:
    with db.connect(autocommit=True) as conn:
        return machine.record(conn, events, at, _vm(machine_type))


def test_startup_records_a_new_size_once_and_announces_each_change(clean, monkeypatch):
    events = Events()
    monkeypatch.setenv("MH_MAX_SANDBOXES", "12")

    first = _record(events, "e2-highmem-16", datetime(2026, 12, 9, 2, tzinfo=UTC))
    again = _record(events, "e2-highmem-16", datetime(2026, 12, 9, 3, tzinfo=UTC))

    assert first == machine.Size("e2-highmem-16", 12) and again is None
    assert _rows() == [("e2-highmem-16", 12, None, None)], "the same size again records nothing"
    assert events.emitted == [], "the first size recorded changed nothing"

    monkeypatch.setenv("MH_MAX_SANDBOXES", "14")
    assert _record(events, "n2-standard-48", datetime(2026, 12, 10, tzinfo=UTC)) == machine.Size("n2-standard-48", 14)
    assert _rows()[-1] == ("n2-standard-48", 14, "e2-highmem-16", 12)
    [(kind, payload, fields)] = events.emitted
    assert kind == "machine_size_changed" and fields["actor"] == "planner"
    assert payload == {
        "changed_at": "2026-12-10T00:00:00+00:00",
        "machine_type": "n2-standard-48",
        "slots": 14,
        "from_machine_type": "e2-highmem-16",
        "from_slots": 12,
        # Nothing said who asked, or what the VM costs.
        "asked_by": "",
        "usd_per_month": None,
        "from_usd_per_month": None,
    }
    assert fields["schema_version"] == 2

    monkeypatch.setenv("MH_MAX_SANDBOXES", "12")
    assert _record(events, "n2-standard-48", datetime(2026, 12, 11, tzinfo=UTC)), "a change of slots alone counts"
    assert _rows()[-1] == ("n2-standard-48", 12, "n2-standard-48", 14)


def _planner_starts(monkeypatch: pytest.MonkeyPatch, events: Events, machine_type: str, slots: int = 12) -> None:
    """The planner's record of the VM's size as it starts (api.record_size), on a VM of this size."""
    current = machine.current
    with monkeypatch.context() as vm:
        vm.setattr(machine, "current", lambda transport=None: current(_vm(machine_type)))
        vm.setenv("MH_MAX_SANDBOXES", str(slots))
        costs_api.record_size(events)


def _said(events: Events) -> dict:
    """What the last event of a change of size says beside the sizes. Each fits the schema it was sent as."""
    kind, payload, fields = events.emitted[-1]
    jsonschema.validate(payload, types.by_key()[(kind, fields["schema_version"])].json_schema)
    return {name: payload[name] for name in ("asked_by", "usd_per_month", "from_usd_per_month")}


def _a_deploy_takes(machine_type: str, asked_by: str) -> None:
    """An ask for a machine type, and a deploy that reads it from the VM before it plans the VM (restart.for_deploy)."""
    now = datetime.now(UTC)
    with db.connect(autocommit=True) as conn:
        restart.ask(conn, machine_type, asked_by, now)
        assert restart.for_deploy(conn, now) == machine_type


# What the VM alone costs per month on two sizes, from the prices as shipped: a price per hour for 24 hours, 30.4 days.
COSTS = {"e2-highmem-16": 527.57, "n2-highmem-32": 1529.39}


@pytest.mark.parametrize("asked_by", [restart.AUTO, "ada@example.com"])
def test_a_resize_says_who_asked_for_it_and_what_the_vm_costs_and_settles_the_ask(clean, monkeypatch, asked_by):
    events = Events()
    _planner_starts(monkeypatch, events, "e2-highmem-16")
    _a_deploy_takes("n2-highmem-32", asked_by)
    _planner_starts(monkeypatch, events, "n2-highmem-32", 24)

    assert len(events.emitted) == 1
    assert _said(events) == {
        "asked_by": asked_by,
        "usd_per_month": COSTS["n2-highmem-32"],
        "from_usd_per_month": COSTS["e2-highmem-16"],
    }
    with db.connect(autocommit=True) as conn:
        [outcome] = conn.execute("SELECT outcome FROM costs.size_ask").fetchall()
    assert outcome == ("done",)


def test_a_resize_nobody_asked_for_says_so_and_so_does_a_change_of_slots_alone(clean, monkeypatch):
    events = Events()
    _planner_starts(monkeypatch, events, "e2-highmem-16")
    _planner_starts(monkeypatch, events, "n2-highmem-32", 24)
    assert _said(events)["asked_by"] == ""

    # An ask for the size the VM runs already did not bring its new run slots, though a deploy took it.
    _a_deploy_takes("n2-highmem-32", restart.AUTO)
    _planner_starts(monkeypatch, events, "n2-highmem-32", 20)
    assert len(events.emitted) == 2
    assert _said(events) == {
        "asked_by": "",
        "usd_per_month": COSTS["n2-highmem-32"],
        "from_usd_per_month": COSTS["n2-highmem-32"],
    }


def test_a_resize_says_auto_scaling_asked_when_its_ask_was_canceled_after_a_deploy_took_it(clean, monkeypatch):
    """A sysadmin turns auto-scaling off while the deploy that took its ask waits for the sandboxes alive: the VM
    moves all the same, and the event says whose ask moved it."""
    events = Events()
    _planner_starts(monkeypatch, events, "e2-highmem-16")
    _a_deploy_takes("n2-highmem-32", restart.AUTO)
    with db.connect(autocommit=True) as conn:
        restart.cancel(conn, datetime.now(UTC))
    _planner_starts(monkeypatch, events, "n2-highmem-32", 24)
    assert _said(events)["asked_by"] == restart.AUTO


def test_a_resize_by_hand_to_the_size_of_an_ask_no_deploy_took_is_nobodys(clean, monkeypatch):
    """Auto-scaling's ask waits for a quiet moment, and a person gives a deploy the same size by hand. That deploy
    never reads the ask, so auto-scaling did not resize the VM."""
    events = Events()
    _planner_starts(monkeypatch, events, "e2-highmem-16")
    with db.connect(autocommit=True) as conn:
        restart.ask(conn, "n2-highmem-32", restart.AUTO, datetime.now(UTC), when_quiet=True)
    _planner_starts(monkeypatch, events, "n2-highmem-32", 24)
    assert _said(events)["asked_by"] == ""


def test_a_price_list_that_cannot_be_read_does_not_keep_the_change_from_being_recorded(clean, monkeypatch, caplog):
    events = Events()
    _planner_starts(monkeypatch, events, "e2-highmem-16")
    _a_deploy_takes("n2-highmem-32", restart.AUTO)

    def unread(machine_type: str) -> float:
        raise psycopg.OperationalError("the database is away")

    monkeypatch.setattr(costs_api.scale, "vm_per_month", unread)
    with caplog.at_level(logging.WARNING, logger="meta_harness.costs"):
        _planner_starts(monkeypatch, events, "n2-highmem-32", 24)
    assert _said(events) == {"asked_by": restart.AUTO, "usd_per_month": None, "from_usd_per_month": None}
    assert [row[0] for row in _rows()] == ["e2-highmem-16", "n2-highmem-32"]
    with db.connect(autocommit=True) as conn:
        assert conn.execute("SELECT outcome FROM costs.size_ask").fetchall() == [("done",)]
    said = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert said == ["the machine prices could not be read for a change of the VM's size: the database is away"] * 2
    assert {getattr(r, "problem", None) for r in caplog.records if r.levelno == logging.WARNING} == {"work"}


def test_a_machine_type_the_price_list_lacks_has_no_cost(clean, monkeypatch):
    events = Events()
    _planner_starts(monkeypatch, events, "z9-huge-1")
    _planner_starts(monkeypatch, events, "e2-highmem-16")
    assert _said(events) == {"asked_by": "", "usd_per_month": COSTS["e2-highmem-16"], "from_usd_per_month": None}


def test_a_change_whose_facts_cannot_be_read_is_left_for_the_next_start(clean, monkeypatch):
    events = Events()
    _planner_starts(monkeypatch, events, "e2-highmem-16")

    def unread(size: machine.Size, before: machine.Size) -> machine.Facts:
        raise RuntimeError("no price list")

    with db.connect(autocommit=True) as conn, pytest.raises(RuntimeError):
        machine.record(conn, events, datetime.now(UTC), _vm("n2-highmem-32"), unread)
    assert [row[0] for row in _rows()] == ["e2-highmem-16"] and events.emitted == []


def test_off_the_vm_nothing_is_recorded(clean):
    with db.connect(autocommit=True) as conn:
        assert machine.record(conn, Events(), datetime.now(UTC), _off_the_vm()) is None
    assert _rows() == []


def test_the_marks_are_the_changes_in_the_days_asked_for(clean):
    events = Events()
    with db.connect(autocommit=True) as conn:
        machine.add(conn, events, machine.Size("e2-standard-16", 8), datetime(2026, 11, 1, tzinfo=UTC), None, "planner")
        for at, size, before in [
            ("2026-11-29T22:57:43+00:00", ("e2-standard-32", 12), ("e2-standard-16", 8)),
            ("2026-12-04T17:37:49+00:00", ("n2-standard-48", 14), ("e2-standard-32", 12)),
            ("2026-12-09T01:25:12+00:00", ("e2-highmem-16", 12), ("n2-standard-48", 14)),
        ]:
            machine.add(conn, events, machine.Size(*size), datetime.fromisoformat(at), machine.Size(*before), "admin")
        found = machine.marks(conn, date(2026, 11, 1), date(2026, 12, 4))
        late = machine.marks(conn, date(2026, 12, 9), date(2026, 12, 9))

    assert [m["at"] for m in found] == ["2026-11-29T22:57:43+00:00", "2026-12-04T17:37:49+00:00"]
    assert found[0]["label"] == "e2-standard-32, 12 task sandboxes"
    assert found[1]["change"] == "e2-standard-32, 12 task sandboxes to n2-standard-48, 14 task sandboxes"
    assert [m["machine_type"] for m in late] == ["e2-highmem-16"]
    assert len(events.emitted) == 3, "each change is announced, and the first size is no change"


# A regular user, as the edge names one: the access table refuses them every area of these routes.
USER = {"X-MH-Role": "user", "X-MH-Actor": "pat@example.com"}


def _app(events: Events | None = None) -> FastAPI:
    app = FastAPI(dependencies=[Depends(auth.held_to_table)])
    said.install_scrubber(app)
    costs_api.register(app, lambda: "dave@example.com", events or Events(), object(), lambda goal_id: None)
    return app


def test_an_admin_records_an_earlier_change_and_both_charts_get_its_mark(clean):
    change = {
        "changed_at": "2026-12-04T17:37:49Z",
        "machine_type": "n2-standard-48",
        "slots": 14,
        "from_machine_type": "e2-standard-32",
        "from_slots": 12,
    }
    events = Events()
    with TestClient(_app(events), raise_server_exceptions=False) as client:
        recorded = client.post("/v1/costs/sizes", json=change)
        assert recorded.status_code == 200, recorded.text
        assert recorded.json()["recorded"] is True
        assert _said(events) == {"asked_by": "", "usd_per_month": 1700.55, "from_usd_per_month": 782.2}
        assert client.post("/v1/costs/sizes", json=change).json()["recorded"] is False, "once"

        span = {"from": "2026-12-01", "to": "2026-12-05"}
        [mark] = client.get("/v1/costs", params=span).json()["marks"]
        assert mark["label"] == "n2-standard-48, 14 task sandboxes" and mark["at"] == "2026-12-04T17:37:49+00:00"
        assert client.get("/v1/costs", params={"from": "2026-12-05", "to": "2026-12-08"}).json()["marks"] == []

        assert client.post("/v1/costs/sizes", json={**change, "changed_at": "2099-01-01T00:00:00Z"}).status_code == 422
        assert client.post("/v1/costs/sizes", json={**change, "machine_type": "big one"}).status_code == 422
        assert client.post("/v1/costs/sizes", json={**change, "slots": 0}).status_code == 422
        assert client.post("/v1/costs/sizes", json=change, headers=USER).status_code == 403

    app = FastAPI()
    said.install_scrubber(app)
    compare.register(app, lambda: "dave@example.com", lambda: False)
    with TestClient(app) as client:
        compared = client.get("/v1/costs/harnesses", params=span).json()
    assert [m["machine_type"] for m in compared["marks"]] == ["n2-standard-48"]
