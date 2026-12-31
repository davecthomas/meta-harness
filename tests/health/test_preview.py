"""An interruption or an approval for a different preview can never grant permission."""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from meta_harness import errors, migrations
from meta_harness.health import preview, store

pytestmark = pytest.mark.db
NOW = datetime(2026, 12, 31, tzinfo=UTC)
FIRST = {"id": "filing:part 1", "key": "a", "blocked": False, "after": "VL-100"}
LAST = {"id": "filing:part 2", "key": "a", "blocked": False, "after": "VL-101"}
PLAN = preview.Preview(None, False, "v1", {"position": 20}, {"repairs": [FIRST, LAST]}, "")


@pytest.fixture
def staged(conn: psycopg.Connection) -> psycopg.Connection:
    migrations.apply(conn)
    conn.execute("TRUNCATE planner.health_switch, planner.health_disposition")
    return conn


def test_resuming_after_one_part_does_not_write_a_repair_grant(
    staged: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "PAGE", 1)
    run = uuid4()
    initial = staged.execute("SELECT * FROM planner.health_repair_issue ORDER BY ref").fetchall()
    staged.execute(
        "INSERT INTO planner.health_switch (id,rollback,policy,digest,operator,approved_at,approved_cutoffs,counts) "
        "VALUES (%s,false,'v1',%s,'alice',%s,%s,%s)",
        (run, PLAN.digest(), NOW, Jsonb(PLAN.cutoffs), Jsonb(PLAN.counts())),
    )
    staged.execute(
        "INSERT INTO planner.health_disposition VALUES (%s,'repairs',%s,%s)", (run, FIRST["id"], Jsonb(FIRST))
    )
    with pytest.raises(errors.NotNow):
        preview.approved(staged, run, "alice", PLAN)
    preview.prepare(staged, PLAN, run, PLAN.digest(), "alice", NOW)
    preview.prepare(staged, PLAN, run, PLAN.digest(), "alice", NOW)
    with staged.transaction():
        preview.approved(staged, run, "alice", PLAN)
    assert staged.execute("SELECT disposition FROM planner.health_disposition ORDER BY identity").fetchall() == [
        (FIRST,),
        (LAST,),
    ]
    assert staged.execute("SELECT * FROM planner.health_repair_issue ORDER BY ref").fetchall() == initial


@pytest.mark.parametrize(
    "changed",
    [
        replace(PLAN, policy="v2"),
        replace(PLAN, rollback=True),
        replace(PLAN, sources={"repairs": [LAST]}),
        replace(PLAN, sources={"repairs": [FIRST, LAST, {"id": "late:12", "blocked": False}]}),
        replace(PLAN, refusal="The task service has not answered."),
    ],
)
def test_a_changed_preview_needs_new_approval(staged: psycopg.Connection, changed: preview.Preview) -> None:
    run = uuid4()
    preview.prepare(staged, PLAN, run, PLAN.digest(), "alice", NOW)
    with staged.transaction(), pytest.raises(errors.NotNow):
        preview.approved(staged, run, "alice", changed)


def test_the_same_run_id_cannot_replace_an_approval(staged: psycopg.Connection) -> None:
    run = uuid4()
    preview.prepare(staged, PLAN, run, PLAN.digest(), "alice", NOW)
    with pytest.raises(errors.NotNow):
        preview.prepare(staged, PLAN, run, PLAN.digest(), "bob", NOW)


def test_an_ambiguous_link_cannot_be_approved(staged: psycopg.Connection) -> None:
    held = replace(PLAN, sources={"repairs": [{**FIRST, "blocked": True}]})
    with pytest.raises(errors.NotNow, match="still need review"):
        preview.prepare(staged, held, uuid4(), held.digest(), "alice", NOW)
    assert staged.execute("SELECT * FROM planner.health_switch").fetchall() == []
