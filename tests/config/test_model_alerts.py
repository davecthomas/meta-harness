"""A notice records a worse standing only after the event service accepts it."""

from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import Mock

import psycopg
import pytest

from meta_harness import migrations, remote
from meta_harness.config import catalog, model_alerts, store
from meta_harness.events.client import EventClient

pytestmark = pytest.mark.db
OLD = "claude:claude-opus-4-5"
NEW = "claude:claude-opus-5-5"
UNUSED = "claude:claude-opus-4-1"


@pytest.fixture
def events(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> Mock:
    migrations.apply(conn)
    conn.execute("TRUNCATE config.model_told")
    settings = {
        "allowed": [OLD, NEW, UNUSED, "engine:unlisted"],
        "jobs": {"plan": {"models": [OLD, NEW, "engine:unlisted"]}},
        "router": {},
    }
    monkeypatch.setattr(store, "active_document", lambda kind: (1, settings))
    return Mock(spec=EventClient)


def test_the_first_good_read_then_the_date_alone_and_then_retirement_each_send_one_notice(
    events: Mock, model_catalog: catalog.Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as before:
        before.setattr(catalog, "current", lambda: None)
        model_alerts.check(events)
    events.append.assert_not_called()

    clock = Mock()
    monkeypatch.setattr(catalog, "datetime", clock)
    clock.now.return_value = datetime(2027, 1, 22, 23, 59, tzinfo=UTC)
    model_alerts.check(events)
    model_alerts.check(events)
    events.append.assert_called_once()
    [first] = events.append.call_args.args[0]
    assert (first["event_type"], first["schema_version"]) == ("model_standing_changed", 1)
    assert first["payload"] == {
        "model": OLD,
        "standing": "deprecated",
        "was": None,
        "sunset_date": "2027-01-22",
        "replacement": NEW,
        "used_by": ["Plan a goal"],
    }

    clock.now.return_value = datetime(2027, 1, 23, tzinfo=UTC)
    model_alerts.check(events)
    model_catalog.models[OLD] = replace(model_catalog.models[OLD], status="retired")
    model_alerts.check(events)
    model_catalog.models[OLD] = replace(model_catalog.models[OLD], status="deprecated", sunset_date="2027-06-01")
    model_alerts.check(events)
    assert [call.args[0][0]["payload"]["standing"] for call in events.append.call_args_list] == [
        "deprecated",
        "overdue",
        "retired",
    ]
    assert [call.args[0][0]["payload"]["was"] for call in events.append.call_args_list] == [
        None,
        "deprecated",
        "overdue",
    ]


def test_a_refused_notice_is_still_due_next_turn(
    conn: psycopg.Connection, events: Mock, model_catalog: catalog.Catalog
) -> None:
    model_catalog.models[OLD] = replace(model_catalog.models[OLD], sunset_date=None)
    events.append.side_effect = [remote.Refused("events", "append", 422, "refused"), [1]]
    with pytest.raises(remote.Refused):
        model_alerts.check(events)
    assert not conn.execute("SELECT 1 FROM config.model_told").fetchall()
    model_alerts.check(events)
    model_alerts.check(events)
    assert events.append.call_count == 2
    assert conn.execute("SELECT model, standing FROM config.model_told WHERE told_at IS NOT NULL").fetchall() == [
        (OLD, "deprecated")
    ]
