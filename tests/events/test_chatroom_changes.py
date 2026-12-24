"""Chatroom announces a revision once, even if it loses the event service's answer."""

import threading
from unittest.mock import Mock

import jsonschema
import psycopg
import pytest

from meta_harness import access_levels, clients, db, migrations, remote
from meta_harness.chatroom import changes
from meta_harness.events import store, types
from meta_harness.events.client import EventClient, stable_event_id
from meta_harness.work import Work

from .test_event_owners import _user
from .test_event_service import _Server, _service_key  # noqa: F401


def test_a_room_change_can_carry_only_its_owner_and_revision() -> None:
    schema = types.by_key()["chatroom_changed", 1].json_schema
    valid = {"owner": "ana@example.com", "revision": 3}
    jsonschema.validate(valid, schema)
    for bad in ({"owner": valid["owner"]}, {"revision": 3}, {**valid, "text": "private"}, {**valid, "goal_id": "g"}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(bad, schema)


@pytest.fixture
def owner(conn: psycopg.Connection) -> str:
    migrations.apply(conn)
    user = _user("ana")
    conn.execute("INSERT INTO chatroom.chat_room (owner, revision) VALUES (%s, 3)", (user,))
    return user


def _revisions(owner: str) -> tuple[int, int]:
    with db.session() as conn:
        row = conn.execute(
            "SELECT revision, announced_revision FROM chatroom.chat_room WHERE owner = %s", (owner,)
        ).fetchone()
        assert row is not None
        return row[0], row[1]


@pytest.mark.db
async def test_only_the_owner_reads_the_announcement_and_only_the_room_refreshes(
    owner: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _Server() as server, Work.as_user(owner).run():
        monkeypatch.setenv("MH_EVENTS_URL", server.url)
        await changes.announce(owner)
        assert _revisions(owner) == (3, 3)
        filters = {"event_type": "chatroom_changed"}
        with db.session() as conn:
            [event] = store.read(conn, filters, 0, 100)
            assert event["source"] == "chatroom" and event["schema_version"] == 1
            assert event["payload"] == {"owner": owner, "revision": 3}
            assert not event["tags"] and event["task_id"] is None and event["run_id"] is None
            [line] = store.changed(conn, filters, 0, 100)
            assert line["changes"] == ["chatroom"] and line["goal_id"] is None and "payload" not in line
    for role in access_levels.ROLES:
        with Work.from_request(_user("other"), role, reading=True).run(), db.session() as conn:
            assert store.read(conn, filters, event["position"] - 1, 100) == []
            assert store.changed(conn, filters, event["position"] - 1, 100) == []


@pytest.mark.db
async def test_a_lost_confirmation_retries_the_same_snapshot_then_goes_quiet(
    owner: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = Mock(spec=EventClient)
    sent.append.side_effect = [remote.Unreachable("events", "append"), [], [42]]
    monkeypatch.setattr(clients, "events", lambda source: sent)
    with Work.as_user(owner).run():
        with pytest.raises(remote.Unreachable):
            await changes.announce(owner)
        assert _revisions(owner) == (3, 0)
        await changes.announce(owner)
        assert _revisions(owner) == (3, 0)
        await changes.announce(owner)
        await changes.announce(owner)
        assert _revisions(owner) == (3, 3)
    ids = [call.args[0][0]["event_id"] for call in sent.append.call_args_list]
    assert ids == [stable_event_id(owner, "chatroom_changed", 3)] * 3


@pytest.mark.db
@pytest.mark.parametrize("already, expected", [(0, 3), (5, 5)])
async def test_a_confirmation_covers_only_its_snapshot_and_never_goes_back(
    owner: str, monkeypatch: pytest.MonkeyPatch, already: int, expected: int
) -> None:
    loop_thread = threading.current_thread()

    def meanwhile(batch: list[dict]) -> list[int]:
        assert threading.current_thread() is not loop_thread
        assert batch[0]["payload"] == {"owner": owner, "revision": 3}
        with db.session() as conn:
            conn.execute(
                "UPDATE chatroom.chat_room SET revision = 5, announced_revision = %s WHERE owner = %s",
                (already, owner),
            )
        return [42]

    sent = Mock(spec=EventClient)
    sent.append.side_effect = meanwhile
    monkeypatch.setattr(clients, "events", lambda source: sent)
    with Work.as_user(owner).run():
        await changes.announce(owner)
        assert _revisions(owner) == (5, expected)


@pytest.mark.db
async def test_neither_deployment_work_nor_another_user_announces_a_room(
    owner: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = Mock()
    monkeypatch.setattr(clients, "events", factory)
    with Work.for_deployment("find due rooms").run():
        await changes.announce(owner)
    with Work.from_request(_user("admin"), "admin", reading=True).run():
        await changes.announce(owner)
    factory.assert_not_called()
