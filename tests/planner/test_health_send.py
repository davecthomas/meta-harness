"""Send to the self-healing goal: a filed problem that waits for a sysadmin gets System health's label on a press, and
the Self-healing system goal fixes it (health/store.py send, planner/health_api.py). No row offers Fix it: System
health files, and the goal that watches its label fixes."""

import asyncio
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from meta_harness import db, owners
from meta_harness.health import filing, goals, rules, store, verifying
from meta_harness.health.settings import LABEL, Settings
from meta_harness.planner import actions
from meta_harness.planner import goals as making
from meta_harness.planner import store as planner_store
from meta_harness.planner.service import create_app

from .test_planner import REPO, Events, FakeTasks, FakeTracker, _no_title, _number, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db

ROOT = {"Authorization": "Bearer svc", "X-MH-Actor": "root@example.com", "X-MH-Role": "admin"}
ANA = {"Authorization": "Bearer svc", "X-MH-Actor": "ana@example.com", "X-MH-Role": "user"}
HEALTH = Settings(
    suggestions=True, file_issues="ask", tracker="", project="", issue_type="Bug", assignee="acct-1", repo=REPO,
    lines=rules.Lines(),
)  # fmt: skip
# Why a problem whose issue's task ended without a merged change waits for a sysadmin (store.auto_hold).
FAILED = "its last fix ended without a merged change, so a sysadmin decides on the next one"


def _clear() -> None:
    """No other test's problems, which would be this one's needs, and no open sysadmin goal, such as a
    Self-healing system goal another test left watching."""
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
    """A high defect filed as an issue no other test holds, with System health's label on it. Returns its signature
    and the issue's ref."""
    signature = f"{logger}:{uuid.uuid4().hex}"
    ref = row.pop("issue_ref", f"github:{REPO}#{_number()}")
    now = datetime.now(UTC)
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.health_problem (signature, service, logger, level, message, kind, priority, state, "
            "first_seen, last_seen, issue_ref, issue_url, issue_labeled) VALUES (%s, 'planner', %s, 'ERROR', "
            "'the update could not be written', 'defect', 'high', 'filed', %s, %s, %s, '', true)",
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


def _held(**row: Any) -> tuple[str, str]:
    """A filed problem whose issue's task ended without a merged change, so its issue lost the label and it waits
    for a sysadmin (health/verifying.py)."""
    return _filed(auto_failed_at=datetime.now(UTC) - timedelta(hours=1), issue_labeled=False, **row)


def _row(signature: str) -> dict[str, Any]:
    with db.connect(autocommit=True) as conn:
        return store.one(conn, signature)["row"]


def _shown(signature: str) -> dict[str, Any]:
    with db.connect(autocommit=True) as conn:
        shown = store.one(conn, signature)
    store.final(shown, "ask")
    return shown


def _watching() -> str:
    """The Self-healing system goal: Muxxy's own, seen only by a sysadmin, watching System health's label, with its
    plan approved. Returns its id."""
    new = planner_store.NewGoal(
        statement="Fix what System health files", repos=[REPO], label=LABEL, watch={"repos": [REPO]},
        owner=owners.SYSTEM, audience=owners.SYSADMIN,
    )  # fmt: skip
    with db.connect(autocommit=True) as conn:
        goal = planner_store.create(conn, "root@example.com", new)
        conn.execute("UPDATE planner.goal SET status = 'active', plan_approved_at = now() WHERE id = %s", (goal["id"],))
    return str(goal["id"])


def health_goal(signature: str, ref: str) -> dict:
    """A System health goal still open from before the Self-healing system goal, holding the problem's issue, with
    the problem fixing on it, as System health made one."""
    new = planner_store.NewGoal(
        statement="Fix the problem the planner logged: the update could not be written", repos=[REPO], label=None,
        source=[goals.SOURCE, signature], audience=owners.SYSADMIN, owner=owners.SYSTEM,
    )  # fmt: skip
    with db.connect(autocommit=True) as conn:
        goal, _ = making.make(conn, owners.SYSTEM, new, [(ref, REPO)])
        conn.execute(
            "UPDATE planner.health_problem SET state = %s, goal_id = %s, goal_started_at = %s WHERE signature = %s",
            (rules.FIXING, goal["id"], datetime.now(UTC) - timedelta(minutes=1), signature),
        )
    return goal


def _task(goal_id: str, ref: str, status: str = "running", tasks: FakeTasks | None = None) -> str:
    """The goal's sweep makes the issue's task, and the issue's link holds it; the fake Task API knows it too."""
    task_id = f"t-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, "
            "description, acceptance_checks, status) VALUES (%s, 'planner', %s, %s, 'bug', %s, 0, 'Fix it', 'Do it.', "
            "'[]', %s)",
            (task_id, f"{ref}-{task_id}", REPO, goal_id, status),
        )
        conn.execute("UPDATE planner.issue_link SET task_id = %s WHERE ref = %s", (task_id, ref))
    if tasks is not None:
        tasks.tasks[task_id] = {"id": task_id, "goal_id": goal_id, "external_ref": ref, "status": status}
    return task_id


def _status(task_id: str, status: str) -> None:
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE tasks.task SET status = %s WHERE id = %s", (status, task_id))


def _merge(events: Events, goal_id: str, task_id: str, sha: str) -> str:
    """The task's pull request merged now."""
    pr = f"https://github.com/{REPO}/pull/{_number()}"
    events.emit(
        "pull_request_merged", {"pr_url": pr, "head_sha": "h" * 40, "merge_sha": sha}, task_id=task_id,
        tags={"goal_id": goal_id}, goal_id=goal_id, time_utc=datetime.now(UTC).isoformat(),
    )  # fmt: skip
    return pr


class Tracker(FakeTracker):
    """The planner's fake tracker, which adds and takes off labels as System health asks."""

    async def add_label(self, ref: str, label: str) -> None:
        issue = self.issues[ref]
        self.issues[ref] = replace(issue, labels=list(dict.fromkeys([*issue.labels, label])))

    async def remove_label(self, ref: str, label: str) -> None:
        issue = self.issues[ref]
        self.issues[ref] = replace(issue, labels=[name for name in issue.labels if name != label])


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, Tracker, FakeTasks]]:
    from meta_harness.health import settings as health_settings

    monkeypatch.setattr(health_settings, "current", lambda: HEALTH)
    tracker, tasks = Tracker(), FakeTasks()
    app = create_app(
        Events(), tracker, tasks, operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as http:
        yield http, tracker, tasks


def _issue(tracker: Tracker, labels: tuple[str, ...] = ()) -> str:
    """An open issue in the tracker, with these labels."""
    return tracker.add(REPO, _number(), labels=labels)


def _needs(client: TestClient, headers: dict = ROOT) -> list[dict]:
    return [n for n in client.get("/v1/needs", headers=headers).json()["needs"] if n["action"].endswith("healing")]


def test_a_held_problem_offers_send_on_its_row_and_in_needs_you_and_no_row_offers_fix_it(world) -> None:
    client, _, _ = world
    labeled, _ = _filed()
    held, _ = _held()
    listed = client.get("/v1/sysadmin/health", headers=ROOT).json()
    rows = {row["signature"]: row for row in listed["problems"]}
    # A filed defect with the label asks nothing: the goal that watches the label fixes it.
    assert rows[labeled]["buttons"] == ["dismiss", "open_logs"] and rows[labeled]["held"] == ""
    assert rows[held]["buttons"] == ["send", "dismiss", "open_logs"] and rows[held]["held"] == FAILED
    assert rows[held]["recommended"] == "send"
    # No row offers Fix it, and nothing says what an automatic start would do.
    assert not [row for row in rows.values() if "fix_it" in row["buttons"]]
    assert not {"fix_label", "fix_off", "auto_start"} & {key for row in rows.values() for key in row}
    assert "auto_start" not in listed
    [need] = _needs(client)
    assert (need["signature"], need["asks"]) == (held, "Send to the self-healing goal")
    assert need["what"].endswith(f"Its issue is filed without System health's label: {FAILED}.")
    assert actions.said(need, {}, None, None, None) == need["what"]
    # A user is asked nothing of it.
    assert _needs(client, ANA) == []


def test_each_kind_of_held_problem_offers_send_and_a_pattern_does_not() -> None:
    now = datetime.now(UTC)
    for hold in (
        {"logger": "meta_harness.health.filing"},
        {"regressed_count": 1, "regressed_at": now},
        {"fix_stale_at": now},
        {"first_dismissed_at": now - timedelta(days=2)},
        {"auto_failed_at": now},
    ):
        signature, _ = _filed(**{"issue_labeled": False, **hold})
        shown = _shown(signature)
        assert shown["held"] and shown["buttons"][0] == "send", hold
        assert not store.labeled(_row(signature))
    pattern, _ = _filed(issue_labeled=False, shared_work=True, first_dismissed_at=now)
    assert "send" not in _shown(pattern)["buttons"]


def test_send_gives_the_issue_the_label_and_the_next_read_keeps_it(world) -> None:
    client, tracker, _ = world
    ref = _issue(tracker)
    signature, _ = _held(issue_ref=ref)
    assert client.post(f"/v1/sysadmin/health/{signature}/send", headers=ANA).status_code == 403
    assert LABEL not in tracker.issues[ref].labels

    sent = client.post(f"/v1/sysadmin/health/{signature}/send", headers=ROOT)

    assert sent.status_code == 200, sent.text
    # No goal watches the label: the page opens New goal with the Self-healing system card picked.
    assert sent.json() == {"signature": signature, "state": rules.FILED, "goal_id": "", "retried": []}
    assert LABEL in tracker.issues[ref].labels
    row = _row(signature)
    assert row["sent_at"] is not None and row["auto_failed_at"] is None and row["issue_labeled"] is True
    assert store.labeled(row) and "send" not in _shown(signature)["buttons"]
    assert _needs(client) == []
    # The next read of the issue keeps the label: what the problem decides is what the issue was given.
    asyncio.run(filing.follow(tracker, datetime.now(UTC) + timedelta(hours=2)))
    assert LABEL in tracker.issues[ref].labels and _row(signature)["issue_labeled"] is True
    # A press on a problem that waits for no one is refused, and says why.
    again = client.post(f"/v1/sysadmin/health/{signature}/send", headers=ROOT)
    assert again.status_code == 409 and "it gets System health's label on its own" in again.json()["detail"]
    assert client.post("/v1/sysadmin/health/sig-none/send", headers=ROOT).status_code == 404


def test_a_hold_that_begins_after_a_send_holds_again() -> None:
    now = datetime.now(UTC)
    signature, _ = _filed(issue_labeled=False, regressed_count=1, regressed_at=now - timedelta(days=1))
    with db.connect(autocommit=True) as conn:
        store.send(conn, signature, now)
    assert store.labeled(_row(signature))
    # It came back after the next fix too: a sysadmin decides again.
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.health_problem SET regressed_count = 2, regressed_at = %s WHERE signature = %s",
            (now + timedelta(days=2), signature),
        )
    assert not store.labeled(_row(signature)) and "send" in _shown(signature)["buttons"]
    # Its next task that ends without a merged change holds it again too, as verifying's hold sets it.
    other, _ = _held()
    with db.connect(autocommit=True) as conn:
        store.send(conn, other, now)
        assert store.labeled(_row(other))
        conn.execute(
            f"UPDATE planner.health_problem SET {verifying.HOLD} WHERE signature = %s",
            (now + timedelta(hours=1), other),
        )
    assert not store.labeled(_row(other))


def test_send_brings_back_an_issue_the_self_healing_goal_held_with_a_failed_task(world) -> None:
    client, tracker, tasks = world
    goal_id = _watching()
    ref = _issue(tracker)
    with db.connect(autocommit=True) as conn:
        planner_store.add_refs(conn, goal_id, [(ref, REPO)], picked=False)
    task = _task(goal_id, ref, "failed", tasks)
    signature, _ = _held(issue_ref=ref, goal_ended_id=goal_id, goal_ended_status="failed", fix_task_id=task)
    # The goal that watches the label holds the issue, and is no other goal that works on it.
    shown = _shown(signature)
    assert shown["issue"]["held_by"] == "" and shown["buttons"][0] == "send"

    sent = client.post(f"/v1/sysadmin/health/{signature}/send", headers=ROOT)

    assert sent.status_code == 200, sent.text
    assert sent.json() == {"signature": signature, "state": rules.FILED, "goal_id": goal_id, "retried": [task]}
    # Its task goes back to work, as the sysadmin's Retry on it would send it.
    assert tasks.retried == [(task, "root@example.com")] and LABEL in tracker.issues[ref].labels
    # Once the task runs again, the problem is fixing on it.
    _status(task, "queued")
    assert verifying.follow_tasks(Events()) == [signature]
    assert (_row(signature)["state"], _row(signature)["goal_id"]) == (rules.FIXING, goal_id)


def test_an_issue_another_open_goal_holds_offers_no_send_and_says_which_goal() -> None:
    signature, ref = _held()
    with db.connect(autocommit=True) as conn:
        other = planner_store.create(conn, "dave", planner_store.NewGoal(statement="x", repos=[REPO], label=None))
        planner_store.add_refs(conn, other["id"], [(ref, REPO)])
    shown = _shown(signature)
    assert shown["issue"]["held_by"] == other["id"] and "send" not in shown["buttons"]
    assert not [n for n in actions.for_health([shown], "ask") if n["action"] == actions.SEND_TO_SELF_HEALING]
    with pytest.raises(store.Refused, match=f"belongs to goal {other['id']}, which works on it. Open that goal"):
        with db.connect(autocommit=True) as conn:
            store.send(conn, signature)
    # A goal that ended holds nothing: the label watch takes its issue.
    with db.connect(autocommit=True) as conn:
        planner_store.update(conn, other["id"], status="canceled")
    assert _shown(signature)["issue"]["held_by"] == ""


def test_with_the_settings_off_send_is_offered_nowhere_and_a_press_says_why(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    from meta_harness.health import settings as health_settings

    client, _, _ = world
    monkeypatch.setattr(health_settings, "current", lambda: replace(HEALTH, suggestions=False))
    signature, _ = _held()
    row = next(p for p in client.get("/v1/sysadmin/health", headers=ROOT).json()["problems"])
    assert row["buttons"] == ["dismiss", "open_logs"]
    assert _needs(client) == []
    refused = client.post(f"/v1/sysadmin/health/{signature}/send", headers=ROOT)
    assert refused.status_code == 409 and "Turn them on under Configuration" in refused.json()["detail"]
    assert _row(signature)["sent_at"] is None


def test_a_system_health_goal_still_open_runs_to_its_end_and_its_fix_is_followed_as_any_goals_is() -> None:
    events = Events()
    signature, ref = _filed()
    goal = health_goal(signature, ref)
    # Its plan makes the issue's task: the problem stays fixing, and names it.
    task = _task(goal["id"], ref)
    assert verifying.follow_tasks(events) == [] and _row(signature)["fix_task_id"] == task
    pr = _merge(events, goal["id"], task, "m" * 40)
    _status(task, "closed")
    assert verifying.follow_tasks(events) == [signature]
    row = _row(signature)
    assert (row["state"], row["fix_sha"], row["fix_pr_url"], row["goal_id"]) == (
        rules.FIX_MERGED, "m" * 40, pr, goal["id"],
    )  # fmt: skip
    # Its record names the goal, which only a sysadmin sees.
    assert events.events[-1][1]["goal_id"] == goal["id"]
    shown = _shown(signature)
    assert shown["buttons"] == ["dismiss", "open_logs"] and shown["task_id"] == task


def test_undoing_a_dismissal_forgets_a_goal_that_ended_and_keeps_an_open_one() -> None:
    signature, ref = _filed()
    goal = health_goal(signature, ref)
    with db.connect(autocommit=True) as conn:
        store.dismiss(conn, signature, "day", "later", "root@example.com")
        store.undismiss(conn, signature)
        assert _row(signature)["goal_id"] == goal["id"]
        store.dismiss(conn, signature, "day", "later", "root@example.com")
        planner_store.update(conn, goal["id"], status="canceled")
        store.undismiss(conn, signature)
    assert _row(signature)["goal_id"] is None


def test_a_health_needs_title_is_plain_words_and_never_a_cut_log_line() -> None:
    """The Overview once titled a need 'GET 10.10.0.10/v1/admin/users failed after 3 tries in 0.4s: ConnectError:
    [Errno' (2026-12-05): a log line cut at 80 characters."""
    line = "GET 10.10.0.10/v1/admin/users failed after 3 tries in 0.4s: ConnectError: [Errno 111] Connection refused"
    problem = {"service": "console", "message": line, "signature": "s-1", "counts": {"day": 8}, "held": FAILED}
    for need in (actions.file_need(problem), actions.send_need(problem)):
        assert need["title"] == "A problem the console logged"
        assert line in need["what"], "the sentence keeps the line, which the page cleans and folds under Details"
    told = {**problem, "summary": "The console could not read the list of users. Sign-ins still work."}
    assert actions.file_need(told)["title"] == "The console could not read the list of users"


def test_a_health_need_says_the_plain_summary_and_counts_a_quiet_problem_by_the_week() -> None:
    """On 2026-12-05 each need read "The tasks logged this 0 times in the last day:" and then a raw log line."""
    line = "task t-4fc68a0b77cf is review_unresolved (was running): the review loop stopped: Blocked: the deslop stage"
    quiet = {"service": "tasks", "message": line, "signature": "s-2", "counts": {"day": 0, "week": 28}, "held": FAILED}
    for need in (actions.file_need(quiet), actions.send_need(quiet)):
        assert need["what"].startswith("The tasks logged this 28 times in the last week: ")
    summary = "A review stopped because its summary could not be posted. The task waits for a person"
    told = {**quiet, "summary": summary}
    # The title holds the summary's first sentence, and the sentence goes on from the second.
    assert actions.file_need(told)["title"] == "A review stopped because its summary could not be posted"
    assert actions.file_need(told)["what"] == "The task waits for a person. File it as an issue so it can be fixed."
    assert actions.send_need(told)["what"] == (
        f"The task waits for a person. Its issue is filed without System health's label: {FAILED}."
    )
    back = actions.send_need({**told, "refiled": "regressed", "regressed": {"seen": 2}})["what"]
    assert back == (
        "The task waits for a person. The tasks logged it 2 times after its fix was deployed. Its issue is open again, "
        "without System health's label."
    )
    for need in (actions.file_need(told), actions.send_need(told)):
        assert line not in need["what"], "the log line stays on the Health page, under Details"


def test_a_health_needs_title_is_a_long_first_sentence_whole_and_no_row_says_it_twice() -> None:
    """On 2026-12-31 a title ended "in `app/node_modules/ws/package.json`, be": it was cut at 120 characters."""
    summary = (
        "Muxxy could not file the issue for code scanning alert 285, 4 high advisories in "
        "`app/node_modules/ws/package.json`, because the drafted `paths` part came out empty."
    )
    problem = {"service": "planner", "signature": "s-3", "summary": summary, "held": FAILED}
    back = {**problem, "refiled": "regressed", "regressed": {"seen": 1}}
    stale = {**problem, "refiled": "stale"}
    for need in (actions.file_need(problem), *(actions.send_need(each) for each in (problem, back, stale))):
        assert need["title"] == summary.rstrip(".")
        assert "could not file the issue for" not in need["what"], "the title says it"
    assert actions.send_need(back)["what"].startswith("The planner logged it once after its fix was deployed. ")
    assert actions.send_need(stale)["what"].startswith("Its fix merged, and its deploy did not pass within 7 days. ")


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
    filed = {**by_tasks, "state": "filed", "buttons": [], "issue": {"ref": "jira:VL-7"}}
    assert [need["signature"] for need in actions.for_health([filed, by_runs], filing="ask")] == []
    less_frequent = {**filed, "counts": {"day": 1, "week": 2}}
    assert actions.for_health([by_runs, less_frequent], filing="ask") == []
    fixing = {**less_frequent, "state": "fixing"}
    assert actions.for_health([by_runs, fixing], filing="ask") == []
    missing = {**filed, "issue": {"ref": "jira:VL-7", "missing": True}, "buttons": ["file_issue"]}
    assert [need["signature"] for need in actions.for_health([by_runs, missing], filing="ask")] == ["s-runs"]
    expired = {**by_tasks, "applies": False}
    assert [need["signature"] for need in actions.for_health([expired, by_runs], filing="ask")] == ["s-runs"]
    # A normal problem stands for no high one.
    normal = {**by_tasks, "priority": "normal"}
    assert [need["signature"] for need in actions.for_health([normal, by_runs], filing="ask")] == ["s-runs"]


@pytest.mark.parametrize("mode", ["ask", "automatic"])
def test_a_frequent_optional_suggestion_cannot_hide_a_repair_for_the_same_task(mode: str) -> None:
    suggestion = {
        "signature": "s-tasks", "service": "tasks", "kind": "defect", "priority": "normal",
        "state": "suggested", "message": "The review stopped", "counts": {"day": 8, "week": 28},
        "tasks": ["t-1"], "last_seen": "2026-12-04T15:01:00+00:00",
        "buttons": ["file_issue"], "check": {"verdict": "unsure"},
    }  # fmt: skip
    repair = {
        **suggestion, "signature": "s-runs", "service": "run service", "state": "filed",
        "counts": {"day": 1, "week": 2}, "last_seen": "2026-12-04T15:02:10+00:00",
    }  # fmt: skip
    held = {**repair, "buttons": ["send"], "held": FAILED, "issue": {"ref": "jira:VL-1"}}
    closed = {**repair, "issue": {"ref": "jira:VL-2", "closed_as": "done"}}
    [send] = actions.for_health([suggestion, held], mode)
    assert (send["signature"], send["action"]) == ("s-runs", actions.SEND_TO_SELF_HEALING)
    internal = {**held, "message": "Muxxy got no answer from its database: OperationalError: connection refused"}
    assert actions.for_health([internal], mode)[0]["action"] == actions.SEND_TO_SELF_HEALING
    [reopen] = actions.for_health([closed, suggestion], mode)
    assert (reopen["signature"], reopen["action"]) == ("s-runs", "file_health_issue")
    missing = {**suggestion, "state": "filed", "check": None, "issue": {"ref": "jira:VL-4", "missing": True}}
    assert store.attention(missing, mode)
    assert [n["signature"] for n in actions.for_health([missing, closed], mode)] == ["s-runs"]
    other = {**held, "signature": "s-planner", "issue": {"ref": "jira:VL-3"}}
    assert [n["signature"] for n in actions.for_health([held, other], mode)] == ["s-runs", "s-planner"]
    restored = {**closed, "state": "suggested", "priority": "high"}
    assert [n["signature"] for n in actions.for_health([restored, other], mode)] == ["s-runs", "s-planner"]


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
