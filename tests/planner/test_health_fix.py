"""Fix it: a sysadmin starts a sysadmin goal on a filed problem's issue, and a refusal says why and what to do
(health/fixing.py, planner/health_api.py, VL-15206)."""

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from meta_harness import db, owners
from meta_harness.health import fixing, goals, rules, schedule, store
from meta_harness.health.settings import Settings
from meta_harness.planner import actions
from meta_harness.planner import store as planner_store
from meta_harness.planner.service import create_app

from .test_planner import REPO, Events, FakeTasks, FakeTracker, _no_title, _number, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db

ROOT = {"Authorization": "Bearer svc", "X-MH-Actor": "root@example.com", "X-MH-Role": "admin"}
ANA = {"Authorization": "Bearer svc", "X-MH-Actor": "ana@example.com", "X-MH-Role": "user"}
HEALTH = Settings(
    suggestions=True, file_issues="ask", auto_start="off", tracker="", project="", issue_type="Bug",
    label="muxxy-sysadmin-system-health", assignee="acct-1", repo=REPO, lines=rules.Lines(),
    monthly_budget=Decimal("200"), level="standard",
)  # fmt: skip


@pytest.fixture(autouse=True)
def slots(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two task slots kept for System health, as the task policy ships."""
    from meta_harness.config import store as config_store

    monkeypatch.setattr(config_store, "system_parallel", lambda: 2)


def _clear() -> None:
    """No other test's problems, which would be this one's needs, or open sysadmin goals, which system_parallel
    counts."""
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE planner.health_problem, planner.health_sighting")
        conn.execute(
            "UPDATE planner.goal SET status = 'canceled' WHERE audience = %s AND status = ANY(%s)",
            (owners.SYSADMIN, list(planner_store.OPEN_GOAL_STATUSES)),
        )


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    _clear()
    yield
    _clear()


def _filed(logger: str = "meta_harness.planner", count: int = 30, **row: Any) -> tuple[str, str]:
    """A high defect filed as an issue no other test holds. Returns its signature and the issue's ref."""
    signature = f"{logger}:{uuid.uuid4().hex}"
    ref = row.pop("issue_ref", f"github:{REPO}#{_number()}")
    now = datetime.now(UTC)
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.health_problem (signature, service, logger, level, message, kind, priority, state, "
            "first_seen, last_seen, issue_ref, issue_url) VALUES (%s, 'planner', %s, 'ERROR', "
            "'the update could not be written', 'defect', 'high', 'filed', %s, %s, %s, '')",
            (signature, logger, now - timedelta(hours=2), now, ref),
        )
        conn.execute(
            "INSERT INTO planner.health_sighting (signature, position, at, service, level, count) "
            "VALUES (%s, 1, %s, 'planner', 'ERROR', %s)",
            (signature, now, count),
        )
        for column, value in row.items():
            conn.execute(
                sql.SQL("UPDATE planner.health_problem SET {} = %s WHERE signature = %s").format(
                    sql.Identifier(column)
                ),
                (value, signature),
            )
    return signature, ref


def _row(signature: str) -> dict[str, Any]:
    with db.connect(autocommit=True) as conn:
        return store.one(conn, signature)["row"]


def test_fix_it_starts_a_sysadmin_goal_on_the_issue_with_a_hard_capped_budget_and_records_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from meta_harness.config import store as config_store

    # The goal's budget is the task policy's max_goal_usd, in block mode: a hard cap.
    monkeypatch.setattr(config_store, "goal_spend_ceiling", lambda: Decimal("40"))
    events = Events()
    signature, ref = _filed()
    goal = fixing.start(signature, events, "root@example.com", HEALTH)

    # No plan, no start: the goal is planned first, as a person's goal is (docs/technical-design.md, "Creating a goal").
    assert goal["status"] == "planning" and goal["owner"] == owners.SYSTEM and goal["audience"] == owners.SYSADMIN
    assert goal["source"] == [goals.SOURCE, signature]
    assert Decimal(str(goal["max_usd"])) == Decimal("40") and goal["budget_mode"] == "block"
    # Standard: its pull requests wait for a person, as any Standard goal's do.
    assert (goal["autonomy"], goal["auto_merge"]) == ("standard", False)
    with db.connect(autocommit=True) as conn:
        assert [link["ref"] for link in planner_store.links(conn, goal["id"])] == [ref]
    row = _row(signature)
    assert (row["state"], row["goal_id"], row["goal_started_by"]) == (rules.FIXING, goal["id"], "root@example.com")
    assert [kind for kind, _ in events.events] == ["goal_created", "issue_added", "health_goal_started"]
    assert events.events[0][1]["start"] is True
    assert events.events[-1][1] == {"signature": signature, "goal_id": goal["id"], "ref": ref, "by": "root@example.com"}


@pytest.mark.parametrize(
    ("health", "says"),
    [
        (replace(HEALTH, suggestions=False), "suggestions are off"),
        (replace(HEALTH, enabled=False, off_because=("system_health.assignee is not set yet",)), "assignee"),
    ],
)
def test_fix_it_is_refused_while_the_settings_start_nothing(health: Settings, says: str) -> None:
    events = Events()
    signature, _ = _filed()
    with pytest.raises(store.Refused, match=says):
        fixing.start(signature, events, "root@example.com", health)
    assert _row(signature)["state"] == rules.FILED and events.events == []


def test_fix_it_is_refused_with_no_slot_kept_for_system_health(monkeypatch: pytest.MonkeyPatch) -> None:
    from meta_harness.config import store as config_store

    monkeypatch.setattr(config_store, "system_parallel", lambda: 0)
    signature, _ = _filed()
    with pytest.raises(store.Refused, match="system_parallel above 0"):
        fixing.start(signature, Events(), "root@example.com", HEALTH)


def test_each_problem_a_goal_may_not_start_on_is_refused_with_why() -> None:
    events = Events()
    own, _ = _filed(logger="meta_harness.health")
    with pytest.raises(store.Refused, match="never starts a goal to fix itself"):
        fixing.start(own, events, "root@example.com", HEALTH)
    unfiled, _ = _filed(state="suggested", issue_ref=None)
    with pytest.raises(store.Refused, match="only on a filed one"):
        fixing.start(unfiled, events, "root@example.com", HEALTH)
    no_issue, _ = _filed(issue_ref=None)
    with pytest.raises(store.Refused, match="Press File issue first"):
        fixing.start(no_issue, events, "root@example.com", HEALTH)
    gone, _ = _filed(issue_missing_at=datetime.now(UTC))
    with pytest.raises(store.Refused, match="gone from the tracker"):
        fixing.start(gone, events, "root@example.com", HEALTH)
    closed, _ = _filed(issue_closed_at=datetime.now(UTC))
    with pytest.raises(store.Refused, match="Reopen it there"):
        fixing.start(closed, events, "root@example.com", HEALTH)
    with pytest.raises(store.NotFound):
        fixing.start("no-such-signature", events, "root@example.com", HEALTH)
    # A second press finds the goal the first started.
    signature, _ = _filed()
    goal = fixing.start(signature, events, "root@example.com", HEALTH)
    with pytest.raises(store.Refused, match=f"goal {goal['id']} is already fixing"):
        fixing.start(signature, events, "root@example.com", HEALTH)
    assert [p for k, p in events.events if k == "health_goal_started"] == [
        {"signature": signature, "goal_id": goal["id"], "ref": goal_ref(goal), "by": "root@example.com"}
    ]


def goal_ref(goal: dict[str, Any]) -> str:
    with db.connect(autocommit=True) as conn:
        return planner_store.links(conn, goal["id"])[0]["ref"]


def test_an_issue_another_goal_holds_is_refused_and_nothing_is_kept() -> None:
    signature, ref = _filed()
    with db.connect(autocommit=True) as conn:
        other = planner_store.create(conn, "dave", planner_store.NewGoal(statement="x", repos=[REPO], label=None))
        planner_store.add_refs(conn, other["id"], [(ref, REPO)])
    with pytest.raises(store.Refused, match="belongs to goal"):
        fixing.start(signature, Events(), "root@example.com", HEALTH)
    row = _row(signature)
    assert (row["state"], row["goal_id"]) == (rules.FILED, None)
    with db.connect(autocommit=True) as conn:
        made = conn.execute(
            "SELECT count(*) FROM planner.goal WHERE source = ARRAY[%s, %s]::text[]", (goals.SOURCE, signature)
        ).fetchone()
    assert made == (0,)


def test_a_filed_high_defect_offers_fix_it_on_its_row_and_in_needs_you() -> None:
    signature, ref = _filed()
    own, _ = _filed(logger="meta_harness.health.filing")
    with db.connect(autocommit=True) as conn:
        rows = {r["signature"]: r for r in store.listed(conn)}
    assert rows[signature]["buttons"] == ["fix_it", "dismiss", "open_logs"]
    assert "fix_it" not in rows[own]["buttons"]
    [need] = [n for n in actions.for_health(list(rows.values()), "ask") if n["action"] == "start_health_goal"]
    assert (need["signature"], need["asks"]) == (signature, "Fix it")
    assert "30 times in the last day" in need["what"] and "Start a goal to fix it" in need["what"]
    assert actions.said(need, {}, None, None, None) == need["what"]
    # With filing off, nothing is started, so nothing is asked.
    assert not [n for n in actions.for_health(list(rows.values()), "off") if n["action"] == "start_health_goal"]
    # A normal one waits on the Health page.
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.health_problem SET priority = 'normal' WHERE signature = %s", (signature,))
        rows = {r["signature"]: r for r in store.listed(conn)}
    assert not [n for n in actions.for_health(list(rows.values()), "ask") if n["action"] == "start_health_goal"]


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    from meta_harness.health import settings as health_settings

    monkeypatch.setattr(health_settings, "current", lambda: HEALTH)
    app = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as http:
        yield http


def test_only_a_sysadmin_presses_fix_it_and_it_answers_with_the_goal(client: TestClient) -> None:
    signature, _ = _filed()
    assert client.post(f"/v1/sysadmin/health/{signature}/fix", headers=ANA).status_code == 403
    assert _row(signature)["state"] == rules.FILED
    row = next(p for p in client.get("/v1/sysadmin/health", headers=ROOT).json()["problems"])
    assert row["buttons"] == ["fix_it", "dismiss", "open_logs"] and row["goal_id"] == ""
    needs = client.get("/v1/needs", headers=ROOT).json()["needs"]
    assert [n["signature"] for n in needs if n["action"] == "start_health_goal"] == [signature]
    assert not any(n["action"] == "start_health_goal" for n in client.get("/v1/needs", headers=ANA).json()["needs"])

    done = client.post(f"/v1/sysadmin/health/{signature}/fix", headers=ROOT)
    assert done.status_code == 200, done.text
    goal_id = done.json()["goal_id"]
    assert done.json() == {"signature": signature, "state": rules.FIXING, "goal_id": goal_id}
    row = next(p for p in client.get("/v1/sysadmin/health", headers=ROOT).json()["problems"])
    assert (row["state"], row["goal_id"], row["buttons"]) == (rules.FIXING, goal_id, ["dismiss", "open_logs"])
    assert not any(n["action"] == "start_health_goal" for n in client.get("/v1/needs", headers=ROOT).json()["needs"])
    # Its card says when the fix may merge: empty in off hours, the hour they begin otherwise.
    assert row["merges_at"] == schedule.merge_opens({"audience": owners.SYSADMIN})
    # The goal is the sysadmin's to see, and no other user's.
    assert client.get(f"/v1/goals/{goal_id}", headers=ROOT).status_code == 200
    assert client.get(f"/v1/goals/{goal_id}", headers=ANA).status_code == 404

    again = client.post(f"/v1/sysadmin/health/{signature}/fix", headers=ROOT)
    assert again.status_code == 409 and "Open that goal" in again.json()["detail"]
    assert client.post("/v1/sysadmin/health/sig-none/fix", headers=ROOT).status_code == 404


def test_with_the_settings_off_the_page_offers_no_fix_it_and_a_press_says_why(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from meta_harness.health import settings as health_settings

    monkeypatch.setattr(health_settings, "current", lambda: replace(HEALTH, suggestions=False))
    signature, _ = _filed()
    row = next(p for p in client.get("/v1/sysadmin/health", headers=ROOT).json()["problems"])
    assert "fix_it" not in row["buttons"]
    refused = client.post(f"/v1/sysadmin/health/{signature}/fix", headers=ROOT)
    assert refused.status_code == 409 and "Turn them on under Configuration" in refused.json()["detail"]


def test_fix_it_on_a_suggested_defect_files_it_then_starts_the_goal(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    signature, ref = _filed()
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.health_problem SET state = 'suggested', issue_ref = NULL WHERE signature = %s", (signature,)
        )
    row = next(p for p in client.get("/v1/sysadmin/health", headers=ROOT).json()["problems"])
    assert row["buttons"] == ["fix_it", "file_issue", "dismiss", "open_logs"]
    called: list[str] = []

    async def fake_file(sig: str, *_: Any, **__: Any) -> dict[str, Any]:
        called.append(sig)
        with db.connect(autocommit=True) as conn:
            conn.execute(
                "UPDATE planner.health_problem SET state = 'filed', issue_ref = %s WHERE signature = %s", (ref, sig)
            )
        return {"ref": ref}

    monkeypatch.setattr("meta_harness.health.filing.file", fake_file)
    done = client.post(f"/v1/sysadmin/health/{signature}/fix", headers=ROOT)
    assert done.status_code == 200, done.text
    assert called == [signature] and done.json()["state"] == rules.FIXING


def test_with_filing_off_a_defect_shows_fix_it_off_with_the_reason(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from meta_harness.health import settings as health_settings

    monkeypatch.setattr(health_settings, "current", lambda: replace(HEALTH, suggestions=False))
    signature, _ = _filed()
    row = next(p for p in client.get("/v1/sysadmin/health", headers=ROOT).json()["problems"])
    assert "fix_it" not in row["buttons"] and "Turn them on under Configuration" in row["fix_off"]


def _cancel(goal_id: str) -> None:
    with db.connect(autocommit=True) as conn:
        planner_store.update(conn, goal_id, status="canceled")


def test_a_goal_that_ends_sends_its_problem_back_to_filed_and_fix_it_starts_another() -> None:
    events = Events()
    signature, ref = _filed()
    first = fixing.start(signature, events, "root@example.com", HEALTH)
    assert fixing.close_out() == []
    _cancel(first["id"])
    assert fixing.close_out() == [signature]
    row = _row(signature)
    assert (row["state"], row["goal_id"]) == (rules.FILED, None)
    assert (row["goal_ended_id"], row["goal_ended_status"]) == (first["id"], "canceled")
    assert row["goal_started_by"] == "root@example.com"
    with db.connect(autocommit=True) as conn:
        shown = store.one(conn, signature)
    assert shown["buttons"] == ["fix_it", "dismiss", "open_logs"] and shown["goal_ended"]["status"] == "canceled"
    # The ended goal lets the issue go, and the new goal takes it.
    second = fixing.start(signature, events, "root@example.com", HEALTH)
    assert second["id"] != first["id"] and goal_ref(second) == ref
    assert (_row(signature)["state"], _row(signature)["goal_id"]) == (rules.FIXING, second["id"])


def test_a_press_before_the_sweep_closes_out_an_ended_goal_still_starts_another() -> None:
    signature, _ = _filed()
    first = fixing.start(signature, Events(), "root@example.com", HEALTH)
    _cancel(first["id"])
    assert fixing.start(signature, Events(), "root@example.com", HEALTH)["id"] != first["id"]


def test_a_fixing_problems_issue_is_still_read() -> None:
    from meta_harness.health import filing

    signature, _ = _filed()
    fixing.start(signature, Events(), "root@example.com", HEALTH)
    assert signature in filing._followed()


def test_an_issue_a_users_goal_holds_offers_no_fix_it_and_says_which_goal() -> None:
    signature, ref = _filed()
    with db.connect(autocommit=True) as conn:
        other = planner_store.create(conn, "dave", planner_store.NewGoal(statement="x", repos=[REPO], label=None))
        planner_store.add_refs(conn, other["id"], [(ref, REPO)])
        planner_store.update(conn, other["id"], status="canceled")
        shown = store.one(conn, signature)
    assert shown["issue"]["held_by"] == other["id"] and "fix_it" not in shown["buttons"]
    assert not [n for n in actions.for_health([shown], "ask") if n["action"] == "start_health_goal"]
    with pytest.raises(store.Refused, match=f"belongs to goal {other['id']}, which is canceled. Open that goal"):
        fixing.start(signature, Events(), "root@example.com", HEALTH)


def test_with_no_slot_one_need_names_the_task_policy_instead_of_a_fix_it_that_would_fail() -> None:
    signature, _ = _filed()
    with db.connect(autocommit=True) as conn:
        rows = store.listed(conn)
    needs = actions.for_health(rows, "ask", "the task policy keeps no task slots for System health")
    assert [n["action"] for n in needs] == ["fix_task_policy"]
    assert needs[0]["asks"] == "Fix the task policy" and "no task slots" in needs[0]["what"]
    assert [n["signature"] for n in actions.for_health(rows, "ask")] == [signature]


def test_undoing_a_dismissal_forgets_a_goal_that_ended_and_keeps_an_open_one() -> None:
    signature, _ = _filed()
    goal = fixing.start(signature, Events(), "root@example.com", HEALTH)
    with db.connect(autocommit=True) as conn:
        store.dismiss(conn, signature, "day", "later", "root@example.com")
        store.undismiss(conn, signature)
        assert _row(signature)["goal_id"] == goal["id"]
        store.dismiss(conn, signature, "day", "later", "root@example.com")
    _cancel(goal["id"])
    with db.connect(autocommit=True) as conn:
        store.undismiss(conn, signature)
    assert _row(signature)["goal_id"] is None


class Broken(Events):
    """An event service that refuses every record."""

    def emit(self, event_type: str, payload: dict | None = None, **fields: Any) -> str:
        raise RuntimeError("the event service is down")


def test_a_start_stands_when_its_records_fail(caplog: pytest.LogCaptureFixture) -> None:
    signature, _ = _filed()
    goal = fixing.start(signature, Broken(), "root@example.com", HEALTH)
    assert _row(signature)["goal_id"] == goal["id"]
    assert "was not recorded as started" in caplog.text
    other, _ = _filed()
    assert fixing.start(other, None, "root@example.com", HEALTH)["status"] == "planning"


def test_a_sysadmin_goals_budget_and_repo_come_from_the_system_and_no_change_sets_them(client: TestClient) -> None:
    from meta_harness.config import store as config_store

    signature, _ = _filed()
    goal = fixing.start(signature, Events(), "root@example.com", HEALTH)
    ceiling = config_store.goal_spend_ceiling()
    for change in ({"max_usd": str(ceiling - 1)}, {"budget_overage_percent": 50}):
        refused = client.patch(f"/v1/goals/{goal['id']}", json=change, headers=ROOT)
        assert refused.status_code in (409, 422), refused.text
        assert "Configuration, Task policy" in refused.json()["detail"], refused.text
    with db.connect(autocommit=True) as conn:
        with pytest.raises(planner_store.GoalError, match="`max_usd` come from the system"):
            planner_store.update(conn, goal["id"], max_usd=ceiling - 1)
        with pytest.raises(planner_store.GoalError, match="`repos` come from the system"):
            planner_store.update(conn, goal["id"], repos=["davecthomas/other"])
        assert Decimal(str(planner_store.get(conn, goal["id"])["max_usd"])) == ceiling


def _met(goal_id: str) -> None:
    with db.connect(autocommit=True) as conn:
        # A goal is met once its approved plan's work is done.
        conn.execute("UPDATE planner.goal SET plan_approved_at = now() WHERE id = %s", (goal_id,))
        planner_store.update(conn, goal_id, status="active")
        planner_store.update(conn, goal_id, status="met")


def test_a_goal_met_with_a_merged_pull_request_moves_its_problem_to_fix_merged() -> None:
    events = Events()
    signature, _ = _filed()
    goal = fixing.start(signature, events, "root@example.com", HEALTH)
    merged_at = datetime.now(UTC) - timedelta(minutes=5)
    pr = f"https://github.com/{REPO}/pull/{_number()}"
    events.emit(
        "pull_request_merged", {"pr_url": pr, "head_sha": "h" * 40, "merge_sha": "m" * 40}, task_id="t-1",
        tags={"goal_id": goal["id"]}, goal_id=goal["id"], time_utc=merged_at.isoformat(),
    )  # fmt: skip
    _met(goal["id"])
    # Without the goal's events, a met goal's problem waits for a pass that has them.
    assert fixing.close_out() == [] and _row(signature)["state"] == rules.FIXING
    assert fixing.close_out(events=events) == [signature]
    row = _row(signature)
    assert (row["state"], row["fix_sha"], row["fix_pr_url"], row["fix_task_id"]) == (
        rules.FIX_MERGED, "m" * 40, pr, "t-1",
    )  # fmt: skip
    assert row["fix_merged_at"] == merged_at and row["fix_repo"] == REPO and row["goal_id"] == goal["id"]
    assert events.events[-1] == (
        "health_problem_changed",
        {"signature": signature, "state": rules.FIX_MERGED, "from": rules.FIXING, "reason": f"{pr} merged",
         "goal_id": goal["id"]},
    )  # fmt: skip
    with db.connect(autocommit=True) as conn:
        shown = store.one(conn, signature)
    assert shown["buttons"] == ["dismiss", "open_logs"] and shown["fix"]["sha"] == "m" * 40
    assert not [n for n in actions.for_health([shown], "ask") if n["action"] == "start_health_goal"]


def test_a_goal_met_with_nothing_merged_sends_its_problem_back_to_filed() -> None:
    events = Events()
    signature, _ = _filed()
    goal = fixing.start(signature, events, "root@example.com", HEALTH)
    _met(goal["id"])
    assert fixing.close_out(events=events) == [signature]
    row = _row(signature)
    assert (row["state"], row["goal_ended_status"], row["fix_sha"]) == (rules.FILED, "met", None)


def _merge(events: Events, goal_id: str, repo: str, sha: str, task: str = "t-1") -> str:
    pr = f"https://github.com/{repo}/pull/{_number()}"
    events.emit(
        "pull_request_merged", {"pr_url": pr, "head_sha": "h" * 40, "merge_sha": sha}, task_id=task,
        tags={"goal_id": goal_id}, goal_id=goal_id, time_utc=datetime.now(UTC).isoformat(),
    )  # fmt: skip
    return pr


def test_the_merge_that_counts_is_the_newest_in_the_repo_the_goal_fixes() -> None:
    events = Events()
    signature, _ = _filed()
    goal = fixing.start(signature, events, "root@example.com", HEALTH)
    _merge(events, goal["id"], REPO, "1" * 40)
    _merge(events, goal["id"], "davecthomas/other", "2" * 40)
    _met(goal["id"])
    assert fixing.close_out(events=events) == [signature]
    assert _row(signature)["fix_sha"] == "1" * 40


def test_a_met_goal_opened_again_sends_its_problem_back_to_fixing_and_a_new_merge_replaces_the_kept_one() -> None:
    events = Events()
    signature, _ = _filed()
    goal = fixing.start(signature, events, "root@example.com", HEALTH)
    _merge(events, goal["id"], REPO, "1" * 40)
    _met(goal["id"])
    fixing.close_out(events=events)
    with db.connect(autocommit=True) as conn:
        planner_store.update(conn, goal["id"], status="active")
    assert fixing.close_out(events=events) == [signature]
    row = _row(signature)
    assert (row["state"], row["goal_id"], row["fix_sha"]) == (rules.FIXING, goal["id"], None)
    _merge(events, goal["id"], REPO, "3" * 40)
    _met(goal["id"])
    fixing.close_out(events=events)
    assert (_row(signature)["state"], _row(signature)["fix_sha"]) == (rules.FIX_MERGED, "3" * 40)


def test_a_new_goal_forgets_the_last_fix_and_keeps_its_regressions() -> None:
    signature, _ = _filed(
        fix_sha="1" * 40, fix_merged_at=datetime.now(UTC), regressed_count=2, regressed_at=datetime.now(UTC),
        regressed_seen=4, fix_error="the tracker would not open it",
    )  # fmt: skip
    with db.connect(autocommit=True) as conn:
        assert store.one(conn, signature)["refiled"] == "regressed"
    fixing.start(signature, Events(), "root@example.com", HEALTH)
    row = _row(signature)
    assert (row["fix_sha"], row["regressed_at"], row["regressed_seen"], row["fix_error"]) == (None, None, None, None)
    assert row["regressed_count"] == 2
    # A second goal canceled shows on the row as the goal that ended without a fix.
    _cancel(row["goal_id"])
    fixing.close_out(events=Events())
    with db.connect(autocommit=True) as conn:
        shown = store.one(conn, signature)
    assert shown["goal_ended"]["status"] == "canceled" and shown["fix"] is None and shown["refiled"] == ""


def test_fix_it_is_refused_while_system_parallel_goals_are_open(monkeypatch: pytest.MonkeyPatch) -> None:
    from meta_harness.config import store as config_store

    monkeypatch.setattr(config_store, "system_parallel", lambda: 1)
    first, _ = _filed()
    fixing.start(first, Events(), "root@example.com", HEALTH)
    second, _ = _filed()
    with pytest.raises(store.Refused, match=r"1 System health goal is open, the most system_parallel \(1\) allows"):
        fixing.start(second, Events(), "root@example.com", HEALTH)
    assert _row(second)["state"] == rules.FILED


def test_a_problem_about_the_health_code_offers_no_fix_it() -> None:
    by_path, _ = _filed(path="src/meta_harness/health/filing.py")
    by_api, _ = _filed(path="src/meta_harness/planner/health_api.py")
    by_words, _ = _filed(message="System health could not read the tracker")
    for signature in (by_path, by_api, by_words):
        with db.connect(autocommit=True) as conn:
            assert "fix_it" not in store.one(conn, signature)["buttons"]
        with pytest.raises(store.Refused, match="never starts a goal to fix itself"):
            fixing.start(signature, Events(), "root@example.com", HEALTH)


def test_a_health_needs_title_is_plain_words_and_never_a_cut_log_line() -> None:
    """The Overview once titled a need 'GET 10.10.0.10/v1/admin/users failed after 3 tries in 0.4s: ConnectError:
    [Errno' (2026-12-05): a log line cut at 80 characters."""
    line = "GET 10.10.0.10/v1/admin/users failed after 3 tries in 0.4s: ConnectError: [Errno 111] Connection refused"
    problem = {"service": "console", "message": line, "signature": "s-1", "counts": {"day": 8}}
    for need in (actions.file_need(problem), actions.fix_need(problem)):
        assert need["title"] == "A problem the console logged"
        assert line in need["what"], "the sentence keeps the line, which the page cleans and folds under Details"
    told = {**problem, "summary": "The console could not read the list of users. Sign-ins still work."}
    assert actions.file_need(told)["title"] == "The console could not read the list of users"


def test_a_health_need_says_the_plain_summary_and_counts_a_quiet_problem_by_the_week() -> None:
    """On 2026-12-05 each need read "The tasks logged this 0 times in the last day:" and then a raw log line."""
    line = "task t-4fc68a0b77cf is review_unresolved (was running): the review loop stopped: Blocked: the deslop stage"
    quiet = {"service": "tasks", "message": line, "signature": "s-2", "counts": {"day": 0, "week": 28}}
    for need in (actions.file_need(quiet), actions.fix_need(quiet)):
        assert need["what"].startswith("The tasks logged this 28 times in the last week: ")
    summary = "A review stopped because its summary could not be posted. The task waits for a person"
    told = {**quiet, "summary": summary}
    # The title holds the summary's first sentence, and the sentence goes on from the second.
    assert actions.file_need(told)["title"] == "A review stopped because its summary could not be posted"
    assert actions.file_need(told)["what"] == "The task waits for a person. File it as an issue so it can be fixed."
    assert actions.fix_need(told)["what"] == "The task waits for a person. Its issue is filed. Start a goal to fix it."
    one = {**quiet, "summary": "A review stopped"}
    assert actions.fix_need(one)["what"] == "Its issue is filed. Start a goal to fix it."
    back = actions.fix_need({**told, "refiled": "regressed", "regressed": {"seen": 2}})["what"]
    assert back == (
        f"{summary}. The tasks logged it 2 times after its fix was deployed. Its issue is open again. "
        "Start a goal to fix it."
    )
    for need in (actions.file_need(told), actions.fix_need(told), actions.fix_need({**told, "held": "no slot"})):
        assert line not in need["what"], "the log line stays on the Health page, under Details"


def test_one_failure_several_services_logged_is_asked_about_once() -> None:
    """On 2026-12-05 Needs you asked to file one task's unresolved review twice: the task service's line and the
    run service's, each a problem of its own."""

    def problem(signature: str, service: str, week: int, tasks: list[str], seen: str, **more) -> dict:
        return {
            "signature": signature,
            "service": service,
            "kind": "defect",
            "priority": "high",
            "state": "suggested",
            "message": f"task {tasks[0]} is review_unresolved",
            "counts": {"day": 0, "week": week},
            "tasks": tasks,
            "last_seen": seen,
            "buttons": ["file_issue"],
            **more,
        }

    by_tasks = problem("s-tasks", "tasks", 28, ["t-1", "t-2"], "2026-12-04T15:01:00+00:00")
    by_runs = problem("s-runs", "run service", 15, ["t-1"], "2026-12-04T15:02:10+00:00")
    other = problem("s-other", "planner", 3, ["t-9"], "2026-12-04T15:02:00+00:00")
    later = problem("s-later", "run service", 2, ["t-1"], "2026-12-04T18:00:00+00:00")
    asked = actions.for_health([by_tasks, by_runs, other, later], filing="ask")
    assert [need["signature"] for need in asked] == ["s-tasks", "s-other", "s-later"]
    # The one that stands for it keeps doing so once it is filed, so the other is not asked next.
    filed = {**by_tasks, "state": "filed"}
    assert [need["signature"] for need in actions.for_health([filed, by_runs], filing="ask")] == []
    # A normal problem stands for no high one.
    normal = {**by_tasks, "priority": "normal"}
    assert [need["signature"] for need in actions.for_health([normal, by_runs], filing="ask")] == ["s-runs"]


def test_three_lines_about_one_of_muxxys_own_systems_are_one_ask() -> None:
    """On 2026-12-10 the event record not answering was two outage cards and a defect card, and three asks."""
    from meta_harness import outside

    said = "Muxxy got no answer from its database: OperationalError: connection refused"
    system = outside.classify(said)
    assert system is not None and system.ours

    def row(signature: str, service: str, day: int, kind: str) -> dict:
        return {
            "signature": signature, "service": service, "message": said, "kind": kind, "state": "seen",
            "priority": "normal", "counts": {"hour": 0, "day": day, "week": day}, "tasks": [], "goals": [],
            "buttons": ["open_logs"],
        }  # fmt: skip

    rows = [
        row("sig-b", "planner", 2, "outage"),
        row("sig-a", "tasks", 3, "outage"),
        row("sig-c", "planner", 1, "defect"),
    ]

    needs = [n for n in actions.for_health(rows, "ask") if n["action"] == "check_health"]

    assert [n["signature"] for n in needs] == ["health:sig-a"], "one ask, named the same whichever line is newest"
    assert f"The planner and tasks logged a problem with {system.name} 6 times in the last day" in needs[0]["what"]
    again = [n for n in actions.for_health(list(reversed(rows)), "ask") if n["action"] == "check_health"]
    assert [n["signature"] for n in again] == ["health:sig-a"]
