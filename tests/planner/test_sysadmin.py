"""The sysadmin's user statistics: counts of each user's use, and nothing of their work (planner/sysadmin.py)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from meta_harness import code_hosts, db
from meta_harness.planner import pull_history, sysadmin
from meta_harness.planner.service import create_app
from meta_harness.run_service import provenance

from .test_planner import REPO, Events, FakeTasks, FakeTracker, _label, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db


def _as(user: str, role: str = "user") -> dict:
    return {"Authorization": "Bearer svc", "X-MH-Actor": user, "X-MH-Role": role}


def test_the_sysadmin_sees_each_users_counts_and_anyone_else_the_totals_and_their_own_row():
    ana, admin = f"ana-{uuid.uuid4().hex[:6]}@example.com", f"admin-{uuid.uuid4().hex[:6]}@example.com"
    word = f"walrus{uuid.uuid4().hex[:8]}"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.console_user (email, role, status, invited_by, last_sign_in_at) VALUES "
            "(%s, 'user', 'active', 'test', now()), (%s, 'admin', 'active', 'test', now())",
            (ana, admin),
        )
        conn.execute(
            "INSERT INTO planner.user_key (email, provider, credential_ref, hint) VALUES (%s, 'openai', 'ref', 'WXYZ')",
            (ana,),
        )
    app = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        body = {"statement": f"Count every {word}.", "repos": [REPO], "label": _label(), "start": False}
        goal = client.post("/v1/goals", json=body, headers=_as(ana)).json()
        with db.connect(autocommit=True) as conn:
            conn.execute(
                "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
                "description, acceptance_checks, status) VALUES (%s, 'planner', %s, %s, 'bug', %s, 0, 'A task', "
                "'Do it.', '[]', 'running')",
                (f"t-{uuid.uuid4().hex[:12]}", f"ref-{uuid.uuid4().hex[:8]}", REPO, goal["id"]),
            )
            conn.execute(
                "INSERT INTO costs.daily_cost (day, source, item, goal_id, operator, usd) VALUES "
                "(current_date, 'model', %s, %s, %s, 2.50)",
                (uuid.uuid4().hex, goal["id"], ana),
            )

        seen = client.get("/v1/sysadmin/users", headers=_as(admin, "admin"))
        assert seen.status_code == 200, seen.text
        assert seen.json()["scope"] == "all" and seen.json()["system"]
        hers = next(u for u in seen.json()["users"] if u["email"] == ana)
        assert (hers["goals"], hers["open_goals"], hers["tasks"], hers["running_tasks"]) == (1, 1, 1, 1)
        assert hers["spent_usd"] == "2.50" and hers["key_providers"] == ["openai"] and hers["last_sign_in_at"]
        assert seen.json()["totals"]["running_tasks"] >= 1
        assert word not in seen.text and goal["id"] not in seen.text, "counts only: nothing of her work"

        # A regular user and a Muxxy dev get the same totals and their own row, and learn of no other person.
        for role in ("user", "muxxy_dev"):
            own = client.get("/v1/sysadmin/users", headers=_as(ana.upper(), role))
            assert own.status_code == 200, own.text
            assert own.json()["scope"] == "own" and own.json()["users"] == [hers] and "system" not in own.json()
            assert own.json()["totals"] == seen.json()["totals"]
            assert own.json()["capacity"] == seen.json()["capacity"]
            assert admin not in own.text
        nobody = client.get("/v1/sysadmin/users", headers=_as("not-a-user@example.com"))
        assert nobody.json()["users"] == [] and ana not in nobody.text


def test_a_goal_reviewing_its_document_or_stalled_counts_as_open():
    from meta_harness.planner import store, sysadmin

    ana, admin = f"ana-{uuid.uuid4().hex[:6]}@example.com", f"admin-{uuid.uuid4().hex[:6]}@example.com"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.console_user (email, role, status, invited_by) VALUES "
            "(%s, 'user', 'active', 'test'), (%s, 'admin', 'active', 'test')",
            (ana, admin),
        )
        before = sysadmin.system(conn)
    app = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        body = {"statement": "Count reviewing goals.", "repos": [REPO], "label": _label(), "start": False}
        mine = client.post("/v1/goals", json=body, headers=_as(ana)).json()
        theirs = client.post("/v1/goals", json=body, headers=_as(ana)).json()
        stalled = client.post("/v1/goals", json=body, headers=_as(ana)).json()
        with db.connect(autocommit=True) as conn:
            conn.execute(
                "UPDATE planner.goal SET status = 'reviewing' WHERE id = ANY(%s)", ([mine["id"], theirs["id"]],)
            )
            conn.execute("UPDATE planner.goal SET audience = 'sysadmin' WHERE id = %s", (theirs["id"],))
            # A stalled goal has tasks left: it is open too.
            conn.execute(
                "UPDATE planner.goal SET status = 'stalled', plan_approved_at = now() WHERE id = %s", (stalled["id"],)
            )
            after = sysadmin.system(conn)

        seen = client.get("/v1/sysadmin/users", headers=_as(admin, "admin")).json()

    assert "reviewing" in store.OPEN_GOAL_STATUSES
    hers = next(u for u in seen["users"] if u["email"] == ana)
    assert hers["open_goals"] == 2, "her reviewing goal and her stalled one are open"
    assert after["open_goals"] == before["open_goals"] + 1, "so is a sysadmin goal reviewing"


def test_the_sysadmin_sees_sandboxes_in_use_and_the_work_waiting_only_for_one(monkeypatch):
    from meta_harness import local_repos
    from meta_harness.config import store as config_store
    from meta_harness.planner import sysadmin

    # The most at once, as the Scale and cost page says it: the task policy's, and never more than the servers hold.
    monkeypatch.setenv("MH_MAX_SANDBOXES", "8")
    running, between, waiting, other, smoke = (f"t-{uuid.uuid4().hex[:12]}" for _ in range(5))
    with db.connect(autocommit=True) as conn:
        before = sysadmin.capacity(conn)
        conn.execute(
            "INSERT INTO scheduler.repo_area_lock (repo, area, task_id, expires_at) VALUES "
            "(%s, 'a', %s, now() + interval '1 hour'), (%s, 'a', %s, now() + interval '1 hour'), "
            "(%s, %s, %s, now() + interval '1 hour')",
            (
                *(f"test/cap-{running}", running, f"test/cap-{between}", between),
                *(str(local_repos.smoke_repo()).lower(), smoke, smoke),
            ),
        )
        # Its two attempts at once hold a slot each, its third waits, and its first gave its slot back.
        conn.execute(
            "INSERT INTO scheduler.sandbox_slot (run_id, task_id, asked_at, given_at, released_at) VALUES "
            "(%s, %s, now(), now(), NULL), (%s, %s, now(), now(), NULL), (%s, %s, now(), NULL, NULL), "
            "(%s, %s, now(), now(), now()), (%s, %s, now(), now(), NULL)",
            (
                *(f"{running}:b", running, f"{running}:c", running, f"{running}:d", running),
                *(f"{running}:a", running, f"{smoke}:a", smoke),
            ),
        )
        conn.execute(
            "INSERT INTO scheduler.task_hold (task_id, kind, reason) VALUES (%s, 'system_parallel', 'full'), "
            "(%s, 'goal_status', 'paused')",
            (waiting, other),
        )
        after = sysadmin.capacity(conn)
        conn.execute("DELETE FROM scheduler.sandbox_slot WHERE task_id IN (%s, %s)", (running, smoke))
        conn.execute("DELETE FROM scheduler.repo_area_lock WHERE task_id IN (%s, %s, %s)", (running, between, smoke))
        conn.execute("DELETE FROM scheduler.task_hold WHERE task_id IN (%s, %s)", (waiting, other))

    assert after["sandboxes"] == 8
    assert after["sandboxes_in_use"] - before["sandboxes_in_use"] == 2, (
        "the slots held: none for a task between its runs, and a deploy's smoke task is left out"
    )
    assert after["waiting_for_sandbox"] - before["waiting_for_sandbox"] == 2, (
        "the run that waits for a slot and the queued task held only for one; a paused goal's task is not"
    )
    monkeypatch.setenv("MH_MAX_SANDBOXES", "200")
    with db.connect(autocommit=True) as conn:
        assert sysadmin.capacity(conn)["sandboxes"] == config_store.max_parallel() < 200
    monkeypatch.setenv("MH_MAX_SANDBOXES", "many")
    with db.connect(autocommit=True) as conn:
        assert sysadmin.capacity(conn)["sandboxes"] is None


def test_the_sysadmin_sees_each_users_activity_over_time_and_system_apart_and_a_regular_user_is_refused():
    from datetime import datetime, timezone

    ana, admin = f"ana-{uuid.uuid4().hex[:6]}@example.com", f"admin-{uuid.uuid4().hex[:6]}@example.com"
    word = f"walrus{uuid.uuid4().hex[:8]}"
    now = datetime.now(timezone.utc)
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.console_user (email, role, status, invited_by) VALUES "
            "(%s, 'user', 'active', 'test'), (%s, 'admin', 'active', 'test')",
            (ana, admin),
        )
    events = Events()
    app = create_app(
        events, FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        body = {"statement": f"Count every {word}.", "repos": [REPO], "label": _label(), "start": False}
        mine = client.post("/v1/goals", json=body, headers=_as(ana)).json()
        muxxys = client.post("/v1/goals", json=body, headers=_as(ana)).json()
        merged, open_, fixing = (f"t-{uuid.uuid4().hex[:12]}" for _ in range(3))
        with db.connect(autocommit=True) as conn:
            conn.execute("UPDATE planner.goal SET started_at = now(), goal_type = 'spec' WHERE id = %s", (mine["id"],))
            # Muxxy's own goal, though she made it: it counts for System and not for her.
            conn.execute(
                "UPDATE planner.goal SET started_at = now(), audience = 'sysadmin' WHERE id = %s", (muxxys["id"],)
            )
            for task_id, goal_id, pr_url in (
                (merged, mine["id"], f"https://github.com/{REPO}/pull/1"),
                (open_, mine["id"], None),
                (fixing, muxxys["id"], None),
            ):
                conn.execute(
                    "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
                    "description, acceptance_checks, status, pr_url) VALUES (%s, 'planner', %s, %s, 'bug', %s, 0, "
                    "%s, 'Do it.', '[]', 'running', %s)",
                    (task_id, f"ref-{uuid.uuid4().hex[:8]}", REPO, goal_id, f"Task {word}", pr_url),
                )
            conn.execute(
                "INSERT INTO costs.daily_cost (day, source, item, goal_id, operator, usd) VALUES "
                "(%s, 'model', %s, %s, %s, 2.50)",
                (now.date(), uuid.uuid4().hex, mine["id"], ana),
            )
        tagged = {"tags": {"goal_id": mine["id"]}, "time_utc": now.isoformat()}
        events.emit("pull_request_merged", {"pr_url": f"https://github.com/{REPO}/pull/1"}, task_id=merged, **tagged)
        events.emit("goal_met", {"goal_id": mine["id"]}, **tagged)
        events.emit("document_review_finished", {"goal_id": mine["id"], "state": "done"}, **tagged)

        refused = client.get("/v1/sysadmin/users/activity", headers=_as(ana))
        assert refused.status_code == 403
        seen = client.get("/v1/sysadmin/users/activity", headers=_as(admin, "admin"))

    assert seen.status_code == 200, seen.text
    found = seen.json()
    hers = next(u for u in found["users"] if u["user"] == ana)
    assert {key: sum(values) for key, values in hers["values"].items()} == {
        "merged": 1,
        "goals_started": 1,
        "documents_reviewed": 1,
        "goals_met": 1,
        "tasks_run": 2,
        "spend": 2.5,
        "active_users": 1,
    }
    assert {kind: sum(values) for kind, values in hers["by_type"]["goals_started"].items()} == {"spec": 1}
    muxxy = next(u for u in found["users"] if u["user"] == "system")
    assert sum(muxxy["values"]["goals_started"]) >= 1 and sum(muxxy["values"]["tasks_run"]) >= 1
    assert not any(u["user"] == admin for u in found["users"]), "one with nothing to count is left out"
    for name in (word, mine["id"], muxxys["id"], merged, open_, fixing):
        assert name not in seen.text, "users and counts only: nothing of her work"


def test_only_sysadmins_see_the_rolling_summary_and_a_merge_changes_only_the_open_count() -> None:
    ana = f"ana-{uuid.uuid4().hex[:8]}@example.com"
    admin = _as("admin@example.com", "admin")
    task = f"t-{uuid.uuid4().hex[:12]}"
    pull = f"https://github.com/{REPO}/pull/4"
    now = datetime.now(UTC)
    created = (now - timedelta(hours=1)).isoformat()
    events = Events()
    app = create_app(
        events, FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    path = "/v1/sysadmin/users/activity?window=24h"
    with TestClient(app) as client:
        assert client.get(path, headers=_as(ana)).status_code == 403
        assert client.get(path, headers=_as(ana, "muxxy_dev")).status_code == 403
        assert client.get("/v1/sysadmin/users/activity?window=1h", headers=admin).status_code == 422
        body = {"statement": "Count private work.", "repos": [REPO], "label": _label(), "start": False}
        with db.connect(autocommit=True) as conn:
            conn.execute(
                "INSERT INTO planner.console_user (email, role, status, invited_by) VALUES (%s, 'user', 'active', 'test')",
                (ana,),
            )
            goal = client.post("/v1/goals", json=body, headers=_as(ana)).json()
            conn.execute(
                "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
                "description, acceptance_checks, status, pr_url, created_at) VALUES "
                "(%s, 'planner', %s, %s, 'bug', %s, 0, 'Private task', 'Do it.', '[]', 'canceled', %s, "
                "now() - interval '2 days')",
                (task, task, REPO, goal["id"], pull),
            )
        events.emit(
            "pull_request_created", {"pr_url": pull, "created_at": created}, task_id=task, time_utc=now.isoformat()
        )
        response = client.get(path, headers=admin)
        assert response.status_code == 200, response.text
        summary = response.json()
        assert set(summary) == {"since", "count", "users", "totals"}
        assert summary["count"] == len(summary["users"])
        assert now <= datetime.fromisoformat(summary["since"]) + timedelta(hours=24) <= datetime.now(UTC)
        hers = next(row for row in summary["users"] if row["user"] == ana)
        assert hers == {"user": ana, "last_at": created, "open_goals": 1, "open_prs": 1, "created_prs": 1}
        assert task not in response.text and goal["id"] not in response.text and pull not in response.text
        events.emit("pull_request_merged", {"pr_url": pull}, task_id=task, time_utc=now.isoformat())
        again = client.get(path, headers=admin).json()
        assert next(row for row in again["users"] if row["user"] == ana) == {
            **hers,
            "last_at": now.isoformat(),
            "open_prs": 0,
        }


class TimedEvents(Events):
    """Give recovered events their recording time, as the event service does."""

    def emit(self, event_type: str, payload: dict | None = None, **fields: Any) -> str:
        fields.setdefault("time_utc", datetime.now(UTC).isoformat())
        return super().emit(event_type, payload, **fields)


@pytest.mark.parametrize("end", ["merged", "closed"])
def test_recover_an_opening_before_deployment_even_after_the_task_finished(
    monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    ana = f"ana-{uuid.uuid4().hex[:8]}@example.com"
    task = f"t-{uuid.uuid4().hex[:12]}"
    number = int(uuid.uuid4().hex[:8], 16)
    url = f"https://github.com/{REPO}/pull/{number}"
    opened = datetime.now(UTC) - timedelta(hours=7)
    ended = opened + timedelta(minutes=11)
    events = TimedEvents()
    app = create_app(
        events, FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    run = f"{task}:run-1"
    body = provenance.stamp(
        provenance.summary_end(run), provenance.Provenance(provenance.PULL_REQUEST, task=task, run=run)
    )
    github = AsyncMock(
        return_value={"html_url": url, "created_at": opened.isoformat(), "body": body, "state": "closed"}
    )
    monkeypatch.setattr(code_hosts.GitHub, "_github", github)
    with TestClient(app) as client:
        with db.connect(autocommit=True) as conn:
            conn.execute(
                "INSERT INTO planner.console_user (email, role, status, invited_by) VALUES (%s, 'user', 'active', 'test')",
                (ana,),
            )
            goal = client.post(
                "/v1/goals",
                json={"statement": "Count PRs.", "repos": [REPO], "label": _label(), "start": False},
                headers=_as(ana),
            ).json()
            conn.execute(
                "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
                "description, acceptance_checks, status, pr_url, created_at) VALUES "
                "(%s, 'planner', %s, %s, 'bug', %s, 0, 'Private task', 'Do it.', '[]', %s, %s, now() - interval '2 days')",
                (
                    task,
                    task,
                    REPO,
                    goal["id"],
                    "closed" if end == "merged" else "canceled",
                    url if end == "merged" else None,
                ),
            )
        events.emit(
            "pull_request_opened", {"pr_url": url}, task_id=task, time_utc=(opened + timedelta(seconds=5)).isoformat()
        )
        events.emit(f"pull_request_{end}", {"pr_url": url}, task_id=task, time_utc=ended.isoformat())
        assert client.portal is not None
        client.portal.call(pull_history.turn, app.state.pool, events, {})
        client.portal.call(pull_history.turn, app.state.pool, events, {})
        calls = [c for c in github.await_args_list if c.args[-1] == f"/repos/{REPO}/pulls/{number}"]
        assert len(calls) == 1, "a restart must not fetch the same PR again"
        github.reset_mock()
        response = client.get("/v1/sysadmin/users/activity?window=24h", headers=_as("admin@example.com", "admin"))
        github.assert_not_awaited()
        row = next(row for row in response.json()["users"] if row["user"] == ana)
        assert row == {
            "user": ana,
            "last_at": (ended if end == "merged" else opened).isoformat(),
            "open_goals": 1,
            "open_prs": 0,
            "created_prs": 1,
        }
        later = sysadmin.summary(app.state.pool, events, opened + timedelta(hours=24, seconds=1))
        assert not any(user["created_prs"] for user in later["users"] if user["user"] == ana)


def test_timestamped_spend_counts_before_harvest_but_daily_costs_and_free_calls_do_not() -> None:

    paid, idle = f"paid-{uuid.uuid4().hex[:8]}@example.com", f"idle-{uuid.uuid4().hex[:8]}@example.com"
    at = datetime.now(UTC) - timedelta(hours=23, minutes=59)
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.console_user (email, role, status, invited_by, last_sign_in_at) VALUES "
            "(%s, 'user', 'active', 'test', NULL), (%s, 'user', 'active', 'test', now())",
            (paid, idle),
        )
        conn.execute(
            "INSERT INTO planner.model_spend (at, purpose, payer, usd) VALUES "
            "(%s, 'talk', %s, 0.01), (%s, 'talk', %s, 0.02), (now(), 'talk', %s, 0)",
            (at, paid.upper(), at - timedelta(minutes=2), idle, idle),
        )
        conn.execute(
            "INSERT INTO costs.daily_cost (day, source, item, operator, usd) VALUES (current_date, 'model', %s, %s, 1)",
            (uuid.uuid4().hex, idle),
        )
    app = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        response = client.get("/v1/sysadmin/users/activity?window=24h", headers=_as("admin@example.com", "admin"))
    assert response.status_code == 200, response.text
    assert idle not in response.text
    assert next(row for row in response.json()["users"] if row["user"] == paid)["last_at"] == at.isoformat()
