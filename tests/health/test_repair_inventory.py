"""Replay old repairs without granting a filing, a retry or a new start."""

import json
from collections.abc import Iterator
from dataclasses import replace
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

import goal_rows
from meta_harness import errors, migrations
from meta_harness.events import store as events
from meta_harness.health import decision_store, decisions, dispatch, repair_inventory as repairs, settings
from meta_harness.tasks import store as tasks

from .test_decision_history import FIRST, MINUTE, NOW
from .test_filing import _seed

pytestmark = pytest.mark.db
RECORD = replace(FIRST, signature="sig-loud", issue="jira:VL-2", step=decisions.Step("muxxy", "follow"))
RECORDS = {RECORD.key: RECORD}


@pytest.fixture
def saved(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> Iterator[psycopg.Connection]:
    migrations.apply(conn)
    events.sync_registry(conn)
    monkeypatch.setattr(repairs, "PAGE", 1)
    with conn.transaction(force_rollback=True):
        conn.execute(
            "TRUNCATE planner.health_problem, planner.health_sighting, planner.health_deploy, "
            "planner.health_observation, planner.health_repair_issue, planner.health_repair_task, "
            "planner.health_start, planner.health_tracker_step, planner.health_repair_review, "
            "planner.health_repair_exemption, "
            "planner.filing, planner.goal, tasks.task, events.event CASCADE"
        )
        conn.execute("UPDATE planner.health_cursor SET position=0, deploy_position=0")
        _seed(conn)
        conn.execute("UPDATE planner.health_problem SET issue_ref='jira:VL-2' WHERE signature='sig-loud'")
        decision_store.generation(conn, lock=True)
        yield conn


def test_every_split_part_and_queued_retry_is_linked_but_cannot_start(saved: psycopg.Connection) -> None:
    saved.execute(
        "INSERT INTO planner.filing (key, repo, ref) VALUES "
        "('system-health:template-sig-loud', 'test/repo', NULL),"
        "('system-health:template-sig-loud:part 1', 'test/repo', 'jira:VL-1'),"
        "('system-health:template-sig-loud:part 2', 'test/repo', 'jira:VL-2'),"
        "('ordinary', 'test/repo', 'jira:VL-3')"
    )
    task, _ = tasks.create(saved, "ops", tasks.NewTask("jira:VL-1", "test/repo", "bug", 0, "Fix", "Fix", ["Test"]))
    saved.execute("UPDATE tasks.task SET retries=2 WHERE id=%s", (task["id"],))
    events.append(
        saved,
        [
            events.NewEvent(
                uuid4(),
                "health_issue_filed",
                1,
                NOW,
                "planner",
                payload={"ref": RECORD.issue, "signature": RECORD.signature, "by": "automatic"},
            ),
            events.NewEvent(
                uuid4(),
                "filed_issue_pickup",
                1,
                NOW,
                "planner",
                payload={"ref": "jira:VL-1", "state": "refused", "reason": "No move"},
            ),
        ],
    )
    rows = list(repairs.inventory(saved, RECORDS, NOW))
    assert json.loads(json.dumps(rows)) == list(repairs.inventory(saved, RECORDS, NOW + MINUTE))
    assert len(rows) == 4
    assert rows[1]["ref"] == "jira:VL-1"
    assert rows[1]["sources"][0]["state"] == "refused"
    assert rows[-1]["task"]["retries"] == 2
    assert not saved.execute("SELECT FROM planner.health_repair_issue").fetchall()
    run = uuid4()
    repairs.apply(saved, run, rows, RECORDS, NOW, rollback=False)
    repairs.apply(saved, run, rows, RECORDS, NOW, rollback=False)
    assert saved.execute("SELECT ref, episode FROM planner.health_repair_issue ORDER BY ref").fetchall() == [
        ("jira:VL-1", RECORD.episode),
        ("jira:VL-2", RECORD.episode),
    ]
    assert saved.execute("SELECT task_id, refs FROM planner.health_repair_task").fetchone() == (
        task["id"],
        ["jira:VL-1"],
    )
    saved.execute(
        "UPDATE planner.health_generation SET live=%s, run_id=%s, completed_at=%s, switched_at=%s",
        (decisions.GENERATION, run, NOW, NOW),
    )
    decision_store.save(saved, RECORD, {}, None, live=False)
    assert repairs.held(saved, ["jira:VL-1"])
    assert not dispatch.permitted(saved, "jira:VL-1", now=NOW)
    assert not saved.execute("SELECT FROM planner.health_start").fetchall()
    repairs.apply(saved, uuid4(), repairs.inventory(saved, RECORDS, NOW), RECORDS, NOW, rollback=True)
    assert saved.execute("SELECT inventory_run FROM planner.health_repair_issue WHERE ref='jira:VL-1'").fetchone() == (
        run,
    )


def test_dropped_parts_and_a_child_without_a_goal_keep_their_links(saved: psycopg.Connection) -> None:
    goal = goal_rows.insert(saved, "system", audience="sysadmin", label=settings.LABEL, watch=Jsonb({"interval": 5}))
    saved.execute(
        "INSERT INTO planner.issue_link (ref, goal_id, repo, state, dropped, split_into) VALUES "
        "('jira:VL-2', %s, 'test/repo', 'closed', true, ARRAY['jira:VL-4'])",
        (goal,),
    )
    parent, _ = tasks.create(saved, "ops", tasks.NewTask("jira:VL-4", "test/repo", "bug", 0, "Fix", "Fix", ["Test"]))
    saved.execute("UPDATE planner.health_problem SET fix_task_id=%s WHERE signature='sig-loud'", (parent["id"],))
    child, _ = tasks.create(
        saved,
        "ops",
        tasks.NewTask("child", "test/repo", "fix", 0, "Fix", "Fix", ["Test"], parent_task_id=parent["id"]),
        internal=True,
    )
    repairs.apply(saved, uuid4(), repairs.inventory(saved, RECORDS, NOW), RECORDS, NOW, rollback=False)
    assert saved.execute("SELECT refs FROM planner.health_repair_task WHERE task_id=%s", (child["id"],)).fetchone() == (
        ["jira:VL-4"],
    )


@pytest.mark.parametrize("key", [None, RECORD.key])
def test_a_watch_alone_needs_review_and_a_new_preview(saved: psycopg.Connection, key: str | None) -> None:
    goal = goal_rows.insert(saved, "system", audience="sysadmin", label=settings.LABEL, watch=Jsonb({"interval": 5}))
    saved.execute(
        "INSERT INTO planner.issue_link (ref, goal_id, repo, state) VALUES ('jira:VL-9',%s,'test/repo','open')", (goal,)
    )
    _, held = list(repairs.inventory(saved, RECORDS, NOW))
    assert held["blocked"] and held["key"] == ""
    repairs.resolve(saved, held, key, "admin", NOW)
    assert not repairs.unrelated(saved, ref="jira:VL-9")
    with pytest.raises(errors.NotNow):
        repairs.apply(saved, uuid4(), [held], RECORDS, NOW, rollback=False)
    rows = list(repairs.inventory(saved, RECORDS, NOW))
    assert rows[1]["review"]["actor"] == "admin"
    repairs.apply(saved, uuid4(), rows, RECORDS, NOW, rollback=False)
    assert repairs.unrelated(saved, ref="jira:VL-9") == (key is None)
    assert repairs.held(saved, ["jira:VL-9"]) == (key is not None)


def test_an_ambiguous_signature_cannot_be_assigned_by_order(saved: psycopg.Connection) -> None:
    records = {**RECORDS, "second": replace(RECORD, key="second", episode=uuid4())}
    [row] = repairs.inventory(saved, records, NOW)
    assert row["blocked"] and row["candidates"] == ["k", "second"]
    repairs.resolve(saved, row, "second", "admin", NOW)
    [chosen] = repairs.inventory(saved, records, NOW)
    assert chosen["key"] == "second" and chosen["episode"] == str(records["second"].episode)
    saved.execute("UPDATE planner.health_problem SET issue_closed_at=%s WHERE signature='sig-loud'", (NOW,))
    [changed] = repairs.inventory(saved, records, NOW)
    assert changed["blocked"]


def test_unconfirmed_comments_and_temporal_claims_cannot_be_overridden(saved: psycopg.Connection) -> None:
    saved.execute(
        "INSERT INTO planner.health_tracker_step "
        "(generation, scoped_key, episode, revision, action, target, step, state) "
        "VALUES (%s,'k',%s,1,'follow','jira:VL-2','comment:proof','pending')",
        (decisions.GENERATION, RECORD.episode),
    )
    saved.execute("INSERT INTO planner.health_repair_task VALUES ('task', ARRAY['jira:VL-2'])")
    saved.execute(
        "INSERT INTO planner.health_start (claim,task_id,attempt,task_revision,workflow_id,decisions,state) "
        "VALUES (%s,'task',0,1,'task','[]','sending')",
        (uuid4(),),
    )
    start, comment, *_ = repairs.inventory(saved, RECORDS, NOW)
    assert start["blocked"] and start["start"]["state"] == "sending"
    assert comment["blocked"] and comment["tracker"]["step"] == "comment:proof"
    with pytest.raises(errors.NotNow):
        repairs.resolve(saved, comment, None, "admin", NOW)
    with pytest.raises(errors.NotNow):
        repairs.apply(saved, uuid4(), [start], RECORDS, NOW, rollback=True)
    assert saved.execute("SELECT state FROM planner.health_start").fetchone() == ("sending",)


def test_a_plan_keeps_all_inputs_and_the_parts_of_each_replacement(saved: psycopg.Connection) -> None:
    goal = goal_rows.insert(saved, "system", audience="sysadmin", label=settings.LABEL, watch=Jsonb({"interval": 5}))
    plan, _ = tasks.create(
        saved, "ops", tasks.NewTask("plan:g:1", "test/repo", "plan", 0, "Plan", "Plan", [], goal_id=goal)
    )
    saved.execute(
        "INSERT INTO planner.plan (goal_id,version,drafts,source,task_id,created_by,issues,items,created) "
        "VALUES (%s,1,'[]','planner',%s,'system',%s,%s,%s)",
        (
            goal,
            plan["id"],
            Jsonb([{"ref": "jira:VL-2"}, {"ref": "jira:VL-8"}]),
            Jsonb([{"ref": "jira:VL-2", "decision": "split", "replaced_by": ["d"]}]),
            Jsonb({"d:part 1": "jira:VL-4", "d:part 2": "jira:VL-5", "d": "jira:VL-5"}),
        ),
    )
    records = {
        **RECORDS,
        "other": replace(RECORD, key="other", signature="another", episode=uuid4(), issue="jira:VL-8"),
    }
    repairs.apply(saved, uuid4(), repairs.inventory(saved, records, NOW), records, NOW, rollback=False)
    assert saved.execute("SELECT refs FROM planner.health_repair_task WHERE task_id=%s", (plan["id"],)).fetchone() == (
        ["jira:VL-2", "jira:VL-8"],
    )
    assert saved.execute(
        "SELECT ref FROM planner.health_repair_issue WHERE scoped_key='k' ORDER BY ref"
    ).fetchall() == [("jira:VL-2",), ("jira:VL-4",), ("jira:VL-5",)]


def test_a_verified_link_supersedes_an_unrelated_choice(saved: psycopg.Connection) -> None:
    goal = goal_rows.insert(saved, "system", audience="sysadmin", label=settings.LABEL, watch=Jsonb({"interval": 5}))
    task, _ = tasks.create(
        saved, "ops", tasks.NewTask("jira:VL-9", "test/repo", "bug", 0, "Fix", "Fix", ["Test"], goal_id=goal)
    )
    _, issue, waiting = repairs.inventory(saved, RECORDS, NOW)
    assert issue["blocked"] and waiting["blocked"]
    repairs.resolve(saved, issue, None, "admin", NOW)
    repairs.apply(saved, uuid4(), repairs.inventory(saved, RECORDS, NOW), RECORDS, NOW, rollback=False)
    assert repairs.unrelated(saved, ref="jira:VL-9", task_id=task["id"])
    saved.execute("UPDATE planner.health_generation SET live=%s", (decisions.GENERATION,))
    dispatch.attach_issue(saved, RECORD, "jira:VL-9")
    assert not repairs.unrelated(saved, ref="jira:VL-9", task_id=task["id"])


@pytest.fixture
def plan(saved: psycopg.Connection) -> dict:
    goal = goal_rows.insert(saved, "system", audience="sysadmin", label=settings.LABEL, watch=Jsonb({"interval": 5}))
    task, _ = tasks.create(
        saved, "ops", tasks.NewTask("plan:g:1", "test/repo", "plan", 0, "Plan", "Plan", [], goal_id=goal)
    )
    saved.execute(
        "INSERT INTO planner.plan (goal_id,version,drafts,source,task_id,created_by,issues) "
        "VALUES (%s,1,'[]','planner',%s,'system',%s)",
        (goal, task["id"], Jsonb([{"ref": "jira:VL-8"}, {"ref": "jira:VL-9"}])),
    )
    saved.execute("UPDATE planner.health_generation SET live=%s", (decisions.GENERATION,))
    return task


def test_a_plan_is_ordinary_only_after_applying_all_its_unrelated_reviews(
    saved: psycopg.Connection, plan: dict
) -> None:
    _, first, second, _ = repairs.inventory(saved, RECORDS, NOW)
    repairs.resolve(saved, first, None, "admin", NOW)
    repairs.resolve(saved, second, None, "admin", NOW)
    rows = list(repairs.inventory(saved, RECORDS, NOW))
    assert rows[-1]["after"] == "unrelated"
    assert dispatch.check(saved, plan["id"], 0, plan["status_revision"], "check", now=NOW)["state"] == "held"
    run = uuid4()
    repairs.apply(saved, run, rows, RECORDS, NOW, rollback=False)
    repairs.apply(saved, run, rows, RECORDS, NOW, rollback=False)
    assert dispatch.check(saved, plan["id"], 0, plan["status_revision"], "claim", now=NOW) == {"state": "ordinary"}
    dispatch.attach_issue(saved, RECORD, "jira:VL-8")
    assert dispatch.check(saved, plan["id"], 0, plan["status_revision"], "check", now=NOW)["state"] == "held"


def test_a_plan_cannot_reuse_a_review_after_its_inputs_change(saved: psycopg.Connection, plan: dict) -> None:
    _, first, second, _ = repairs.inventory(saved, RECORDS, NOW)
    repairs.resolve(saved, first, None, "admin", NOW)
    repairs.resolve(saved, second, None, "admin", NOW)
    repairs.apply(saved, uuid4(), repairs.inventory(saved, RECORDS, NOW), RECORDS, NOW, rollback=False)
    assert dispatch.check(saved, plan["id"], 0, plan["status_revision"], "check", now=NOW)["state"] == "ordinary"
    saved.execute(
        "UPDATE planner.plan SET issues=issues || %s WHERE task_id=%s", (Jsonb([{"ref": RECORD.issue}]), plan["id"])
    )
    assert dispatch.check(saved, plan["id"], 0, plan["status_revision"], "check", now=NOW)["state"] == "held"


def test_a_mixed_plan_still_needs_its_repair_permission(saved: psycopg.Connection, plan: dict) -> None:
    _, first, second, _ = repairs.inventory(saved, RECORDS, NOW)
    repairs.resolve(saved, first, None, "admin", NOW)
    repairs.resolve(saved, second, RECORD.key, "admin", NOW)
    repairs.apply(saved, uuid4(), repairs.inventory(saved, RECORDS, NOW), RECORDS, NOW, rollback=False)
    assert saved.execute("SELECT refs FROM planner.health_repair_task WHERE task_id=%s", (plan["id"],)).fetchone() == (
        ["jira:VL-9"],
    )
    assert dispatch.check(saved, plan["id"], 0, plan["status_revision"], "claim", now=NOW)["state"] == "held"


def test_a_plan_requires_the_same_applied_issue_evidence(saved: psycopg.Connection, plan: dict) -> None:
    _, first, second, _ = repairs.inventory(saved, RECORDS, NOW)
    repairs.resolve(saved, first, None, "admin", NOW)
    repairs.resolve(saved, second, None, "admin", NOW)
    repairs.apply(saved, uuid4(), repairs.inventory(saved, RECORDS, NOW), RECORDS, NOW, rollback=False)
    saved.execute("UPDATE planner.health_repair_review SET evidence='changed' WHERE evidence=%s", (first["evidence"],))
    assert dispatch.check(saved, plan["id"], 0, plan["status_revision"], "claim", now=NOW)["state"] == "held"


def test_an_explicit_task_review_stops_at_a_new_link(saved: psycopg.Connection, plan: dict) -> None:
    saved.execute("UPDATE planner.plan SET issues='[]' WHERE task_id=%s", (plan["id"],))
    _, orphan = repairs.inventory(saved, RECORDS, NOW)
    repairs.resolve(saved, orphan, None, "admin", NOW)
    repairs.apply(saved, uuid4(), repairs.inventory(saved, RECORDS, NOW), RECORDS, NOW, rollback=False)
    assert dispatch.check(saved, plan["id"], 0, plan["status_revision"], "check", now=NOW)["state"] == "ordinary"
    dispatch.attach_task(saved, plan["id"], [RECORD.issue])
    assert not repairs.unrelated(saved, task_id=plan["id"])
    assert dispatch.check(saved, plan["id"], 0, plan["status_revision"], "check", now=NOW)["state"] == "held"


def test_a_missing_split_result_cannot_pass_as_a_complete_filing(saved: psycopg.Connection) -> None:
    saved.execute(
        "INSERT INTO planner.filing (key, repo, ref, drafted) VALUES "
        "('system-health:sig-loud','test/repo',NULL,%s),"
        "('system-health:sig-loud:part 1','test/repo','jira:VL-1',NULL)",
        (Jsonb({"split": {"parts": [{}, {}]}}),),
    )
    root, *_ = repairs.inventory(saved, RECORDS, NOW)
    assert root["blocked"] and root["filing"]["parts"] == 2
    with pytest.raises(errors.NotNow):
        repairs.apply(saved, uuid4(), [root], RECORDS, NOW, rollback=False)


def test_a_filing_for_another_episode_is_not_reassigned(saved: psycopg.Connection) -> None:
    saved.execute(
        "INSERT INTO planner.filing (key,repo,ref) VALUES (%s,'test/repo','jira:VL-2')",
        (f"system-health:sig-loud:{uuid4()}",),
    )
    [row] = repairs.inventory(saved, RECORDS, NOW)
    assert row["blocked"] and row["reviewable"]


def test_a_missing_task_never_gets_a_new_receipt(saved: psycopg.Connection) -> None:
    saved.execute("UPDATE planner.health_problem SET fix_task_id='gone' WHERE signature='sig-loud'")
    _, missing = repairs.inventory(saved, RECORDS, NOW)
    assert missing["blocked"] and missing["task_id"] == "gone"
    with pytest.raises(errors.NotNow):
        repairs.resolve(saved, missing, RECORD.key, "admin", NOW)
    assert not saved.execute("SELECT FROM planner.health_repair_task").fetchall()


def test_a_task_missing_its_inputs_needs_an_explicit_link(saved: psycopg.Connection) -> None:
    goal = goal_rows.insert(saved, "system", audience="sysadmin", label=settings.LABEL, watch=Jsonb({"interval": 5}))
    task, _ = tasks.create(
        saved, "ops", tasks.NewTask("plan:g:1", "test/repo", "plan", 0, "Plan", "Plan", [], goal_id=goal)
    )
    _, orphan = repairs.inventory(saved, RECORDS, NOW)
    assert orphan["blocked"] and orphan["refs"] == []
    repairs.resolve(saved, orphan, RECORD.key, "admin", NOW)
    repairs.apply(saved, uuid4(), repairs.inventory(saved, RECORDS, NOW), RECORDS, NOW, rollback=False)
    assert saved.execute("SELECT task_id, refs FROM planner.health_repair_task").fetchone() == (
        task["id"],
        [RECORD.issue],
    )
