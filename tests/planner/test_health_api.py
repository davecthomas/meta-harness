"""The Health page's calls: a sysadmin's alone, and what they decide is kept (planner/health_api.py, VL-15202)."""

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from meta_harness import ai, db, errors, kept
from meta_harness.events import following
from meta_harness.health import decision_store, decisions, filing, policy, rules, store
from meta_harness.health import settings as health_settings
from meta_harness.health.settings import Settings
from meta_harness.planner.service import create_app
import goal_rows

from .test_planner import Events, FakeTasks, FakeTracker, _no_title, migrated  # noqa: F401

pytestmark = pytest.mark.db


def _as(user: str, role: str = "user") -> dict:
    return {"Authorization": "Bearer svc", "X-MH-Actor": user, "X-MH-Role": role}


ROOT = _as("root@example.com", "admin")
# System health set up to file: a tracker, a project, an issue type, an assignee and a repo.
HEALTH = Settings(
    suggestions=True, file_issues="ask", tracker="jira", project="VL", issue_type="Bug",
    assignee="acct-1", repo="o/muxxy", lines=rules.Lines(),
)  # fmt: skip


def _limit_passed() -> None:
    """What drops System health's kept needs after a change no event says, such as a row a test writes itself:
    their time limit (HEALTH_KEPT_SECONDS in planner/needs.py)."""
    kept.drop("health")


def _serve(tracker, events: Events | None = None) -> Iterator[TestClient]:
    now = datetime.now(UTC)
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE planner.health_problem, planner.health_sighting, planner.health_deploy")
        # A run before this one filed these problems, and filing them once (planner/filings.py) would find that.
        conn.execute("DELETE FROM planner.filing WHERE key LIKE %s", (f"{filing.FILING_KEY}sig-%",))
        conn.execute("UPDATE planner.health_cursor SET summary_held = NULL, summary_held_config = NULL")
        for signature, level, mark in (("sig-err", "ERROR", "defect"), ("sig-setup", "WARNING", "setup")):
            conn.execute(
                "INSERT INTO planner.health_problem (signature, service, logger, level, path, line, message, mark, "
                "first_seen, last_seen) VALUES (%s, 'planner', 'meta_harness.planner', %s, 'src/x.py', 7, "
                "'could not write the update', %s, %s, %s)",
                (signature, level, mark, now - timedelta(hours=2), now - timedelta(hours=1)),
            )
            conn.execute(
                "INSERT INTO planner.health_sighting (signature, position, at, service, level, count, named) "
                "VALUES (%s, 1, %s, 'planner', %s, 2, '{}')",
                (signature, now - timedelta(hours=1), level),
            )
        store.refresh(conn)
    app = create_app(
        events or Events(), tracker, FakeTasks(), operator_keys={}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as http:
        yield http
    # Its rows would be another test's System health needs.
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE planner.health_problem, planner.health_sighting, planner.health_deploy")


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield from _serve(FakeTracker())


@pytest.fixture
def heard() -> Iterator[tuple[TestClient, Events]]:
    """The planner with the events it records."""
    events = Events()
    for http in _serve(FakeTracker(), events):
        yield http, events


def _moves(events: Events) -> list[dict]:
    return [payload for kind, payload in events.events if kind == "health_problem_changed"]


@pytest.fixture
def comparison(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    # No test starts the event stream. While the planner does not hear it, every decision reads Unknown.
    monkeypatch.setattr(following, "hears", lambda: True)
    now = datetime.now(UTC)
    answer = policy.Decision(1, "active", "block", now, "high")
    record = decisions.result(
        "worker:build",
        "worker",
        "defect",
        answer,
        None,
        now,
        now + timedelta(minutes=1),
        row={},
        signature="sig-err",
        filing="off",
        blocked=("t-111111111111",),
    )
    [grouped] = decisions.grouped({record.key: record}, {})
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE planner.health_decision, planner.health_transition")
        decision_store.save(conn, grouped, {}, None, live=False)
        conn.execute("UPDATE planner.health_generation SET live=%s, completed_at=%s", (decisions.GENERATION, now))
        _limit_passed()
        try:
            yield client
        finally:
            conn.execute("UPDATE planner.health_generation SET live='legacy', completed_at=NULL, complete_since=NULL")
            conn.execute("TRUNCATE planner.health_decision, planner.health_transition")
            _limit_passed()


def test_the_current_selection_works_once_and_an_old_client_cannot_choose_for_it(comparison: TestClient) -> None:
    [card] = comparison.get("/v1/sysadmin/health", headers=ROOT).json()["problems"]
    assert card["freshness"] == "active" and card["attention"] is False
    assert card["blocked"] == ["t-111111111111"]
    url = "/v1/sysadmin/health/sig-err/dismiss"
    dismissal = {"for": "day", "reason": "The team is checking it."}
    assert comparison.post(url, headers=ROOT, json=dismissal).status_code == 409
    body = {**dismissal, "selection": card["selection"]}
    assert comparison.post(url, headers=ROOT, json=body).status_code == 200
    assert comparison.post(url, headers=ROOT, json=body).status_code == 409


def test_change_kind_uses_the_decision_the_operator_saw(comparison: TestClient) -> None:
    [card] = comparison.get("/v1/sysadmin/health", headers=ROOT).json()["problems"]
    assert "kind" in card["buttons"]
    url = "/v1/sysadmin/health/sig-err/kind"
    body = {"kind": "setup", "selection": card["selection"]}
    assert comparison.put(url, headers=ROOT, json=body).status_code == 200
    assert comparison.put(url, headers=ROOT, json=body).status_code == 409


@pytest.mark.parametrize(
    ("method", "action", "fields"),
    [
        ("POST", "dismiss", {"for": "day", "reason": "Checking the worker."}),
        ("POST", "undismiss", {}),
        ("PUT", "kind", {"kind": "setup"}),
    ],
)
def test_a_signature_shared_with_an_unselected_service_cannot_change_either_problem(
    comparison: TestClient, method: str, action: str, fields: dict[str, str]
) -> None:
    path = "/v1/sysadmin/health"
    with db.connect(autocommit=True) as conn:
        worker = decision_store.load(conn)["worker:build"]
        if action == "undismiss":
            store.dismiss(conn, worker.signature, "good", "Known issue", "root@example.com")
            worker = replace(worker, dismissed=True)
            decision_store.save(conn, worker, {}, None, live=False)
        [card] = comparison.get(path, headers=ROOT).json()["problems"]
        assert action in card["buttons"]
        planner = replace(
            worker, key="planner:build", source="planner", episode=uuid.uuid4(), members=("planner:build",)
        )
        decision_store.save(conn, planner, {}, None, live=False)
        before = store._row(conn, worker.signature)
        response = comparison.request(
            method, f"{path}/sig-err/{action}", headers=ROOT, json={**fields, "selection": card["selection"]}
        )
        assert response.status_code == 409
        assert store._row(conn, worker.signature) == before
        assert decision_store.load(conn) == {worker.key: worker, planner.key: planner}


def test_a_scoped_choice_cannot_follow_a_legacy_alias(comparison: TestClient) -> None:
    path = "/v1/sysadmin/health"
    [card] = comparison.get(path, headers=ROOT).json()["problems"]
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.health_sighting WHERE signature='sig-err'")
        conn.execute(
            "UPDATE planner.health_problem SET signature='replacement', split_from='sig-err' WHERE signature='sig-err'"
        )
        response = comparison.put(
            f"{path}/sig-err/kind", headers=ROOT, json={"kind": "setup", "selection": card["selection"]}
        )
        assert response.status_code == 404
        assert store._row(conn, "replacement")["kind_chosen"] is None


def test_an_empty_brief_reports_missing_coverage_without_naming_a_problem(
    comparison: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "/v1/sysadmin/health-brief"
    user = _as("pat@example.com", "user")
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.health_generation SET completed_at=now(), complete_since=now()")
        with monkeypatch.context() as unheard:
            unheard.setattr(following, "hears", lambda: False)
            assert comparison.get(url, headers=user).json() == {"lines": [], "incomplete": True}
        conn.execute("TRUNCATE planner.health_decision")
        conn.execute("UPDATE planner.health_generation SET completed_at=now(), complete_since=NULL")
        assert comparison.get(url, headers=user).json() == {"lines": [], "incomplete": True}
        conn.execute("UPDATE planner.health_generation SET complete_since=now()")
        assert comparison.get(url, headers=user).json() == {"lines": [], "incomplete": False}


def test_an_event_stream_the_planner_does_not_hear_removes_actions(
    comparison: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    [before] = comparison.get("/v1/sysadmin/health", headers=ROOT).json()["problems"]
    monkeypatch.setattr(following, "hears", lambda: False)
    cards = comparison.get("/v1/sysadmin/health", headers=ROOT).json()["problems"]
    assert [p["freshness"] for p in cards] == ["unknown", "unknown"]
    after = next(p for p in cards if p["signature"] == "sig-err")
    assert after["last_known"]["priority"] == "high" and not after["attention"]
    assert after["buttons"] == ["open_logs"]
    assert (
        comparison.post(
            "/v1/sysadmin/health/sig-err/dismiss", headers=ROOT, json={"for": "day", "selection": before["selection"]}
        ).status_code
        == 409
    )


def test_only_a_sysadmin_reads_or_changes_the_problems(client: TestClient) -> None:
    ana = _as("ana@example.com")
    assert client.get("/v1/sysadmin/health", headers=ana).status_code == 403
    dismissed = client.post("/v1/sysadmin/health/sig-err/dismiss", json={"for": "day", "reason": "x"}, headers=ana)
    assert dismissed.status_code == 403
    assert client.put("/v1/sysadmin/health/sig-err/kind", json={"kind": "work"}, headers=ana).status_code == 403
    assert client.post("/v1/sysadmin/health/sig-err/undismiss", headers=ana).status_code == 403
    # Nothing changed.
    with db.connect(autocommit=True) as conn:
        assert conn.execute("SELECT state FROM planner.health_problem WHERE signature = 'sig-err'").fetchone() == (
            rules.SUGGESTED,
        )


def test_everyone_reads_the_brief_which_holds_nothing_that_was_logged(client: TestClient) -> None:
    """A problem's line may name another person's goal, repo or account, so the brief says only how many problems
    there are, in which service, and how far the fix is."""
    logged = "could not push ana@example.com's branch of o/private for g-123456789abc"
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.health_problem SET message = %s, summary = %s", (logged, logged))
    for role in ("user", "muxxy_dev", "admin"):
        answer = client.get("/v1/sysadmin/health-brief", headers=_as("pat@example.com", role))
        assert answer.status_code == 200, answer.text
        lines = answer.json()["lines"]
        assert [(line["kind"], line["service"], line["state"], line["count"]) for line in lines] == [
            (rules.DEFECT, "planner", rules.SEEN, 1),
            (rules.SETUP, "", rules.SEEN, 1),
        ]
        assert all(set(line) == {"kind", "service", "state", "count", "last_seen"} for line in lines)
        for hidden in ("ana@", "o/private", "g-123456789abc", "could not", "sig-err", "src/x.py"):
            assert hidden not in answer.text, hidden


def test_the_sysadmin_reads_each_problem_with_its_buttons_and_what_its_choices_are_picked_from(
    client: TestClient,
) -> None:
    body = client.get("/v1/sysadmin/health", headers=ROOT)
    assert body.status_code == 200, body.text
    found = body.json()
    assert [p["signature"] for p in found["problems"]] == ["sig-err", "sig-setup"]
    err = found["problems"][0]
    assert (err["kind"], err["state"], err["buttons"]) == (rules.DEFECT, rules.SUGGESTED, ["dismiss", "open_logs"])
    assert err["counts"] == {"hour": 0, "day": 2, "week": 2} and err["search"] == "could not write the update"
    assert found["kinds"] == list(rules.KINDS) and found["dismiss_for"] == ["day", "week", "good"]
    # The label of each issue System health files, which the settings page shows: no setting holds it.
    assert found["label"] == health_settings.LABEL
    # The message is served as it was logged, ids and all: the sysadmin reads it on the card.
    assert err["message"] == "could not write the update" and found["titles"] == {}
    # Why summaries wait, as the last sweep recorded it: nothing here.
    assert found["summaries_wait"] == {"why": "", "config": ""}


def test_the_health_page_and_preview_ignore_deploy_noise_for_priority_but_keep_history(client: TestClient) -> None:
    # The seeded problem spans two hours ago through one hour ago. Only the last record is outside the restart.
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.health_deploy (deploy_id, commit, started_at, ended_at) "
            "SELECT 'mixed', 'abc', first_seen, first_seen + interval '1 minute' "
            "FROM planner.health_problem WHERE signature = 'sig-err'"
        )
        conn.execute("UPDATE planner.health_sighting SET count = 1 WHERE signature = 'sig-err'")
        conn.execute(
            "INSERT INTO planner.health_sighting (signature, position, at, service, level, count) "
            "SELECT signature, -1, first_seen, service, level, 19 FROM planner.health_problem WHERE signature = 'sig-err'"
        )
        store.refresh(conn)

    page = client.get("/v1/sysadmin/health", headers=ROOT).json()
    row = next(p for p in page["problems"] if p["signature"] == "sig-err")
    assert (row["priority"], row["counts"]["day"]) == (rules.NORMAL, 20)
    preview = "/v1/sysadmin/health-preview?spread=3&hours=6&per_day="
    assert client.get(preview + "2", headers=ROOT).json()["high"] == []
    [high] = client.get(preview + "1", headers=ROOT).json()["high"]
    assert (high["signature"], high["high_now"]) == ("sig-err", False)


def test_the_page_finds_a_problem_by_the_titles_of_what_it_names(client: TestClient) -> None:
    goal, task = "g-" + uuid.uuid4().hex[:12], "t-" + uuid.uuid4().hex[:12]
    with db.connect(autocommit=True) as conn:
        goal_rows.insert(conn, "root", goal_id=goal, title="Export reports", repos=["o/muxxy"])
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, name, "
            "description, acceptance_checks, status) VALUES (%s, 'planner', %s, 'o/muxxy', 'bug', %s, 0, "
            "'Retry the export', 'Export retry', 'Do it.', '[]', 'running')",
            (task, f"ref-{uuid.uuid4().hex[:8]}", goal),
        )
        conn.execute(
            "INSERT INTO planner.health_sighting (signature, position, at, service, level, count, named) "
            "VALUES ('sig-err', 2, now(), 'planner', 'ERROR', 1, %s)",
            ([goal, task, "t-000000000000"],),
        )
    try:
        found = client.get("/v1/sysadmin/health", headers=ROOT).json()
    finally:
        with db.connect(autocommit=True) as conn:
            conn.execute("DELETE FROM tasks.task WHERE id = %s", (task,))
            conn.execute("DELETE FROM planner.goal WHERE id = %s", (goal,))
    # A task that cannot be read is left out; a goal by its title, a task by its title and short name.
    assert found["problems"][0]["goals"] == [goal]
    assert found["titles"] == {goal: "Export reports", task: "Retry the export · Export retry"}


def test_a_dismissal_and_a_kind_change_are_kept_through_the_next_sweep(client: TestClient) -> None:
    dismissed = client.post(
        "/v1/sysadmin/health/sig-err/dismiss", json={"for": "week", "reason": "waits on another team"}, headers=ROOT
    )
    assert dismissed.status_code == 200, dismissed.text
    changed = client.put("/v1/sysadmin/health/sig-setup/kind", json={"kind": "defect"}, headers=ROOT)
    assert changed.status_code == 200, changed.text
    with db.connect(autocommit=True) as conn:
        store.refresh(conn)
        rows = {r["signature"]: r for r in store.listed(conn)}
    assert rows["sig-err"]["state"] == rules.DISMISSED
    assert rows["sig-err"]["dismissed"]["by"] == "root@example.com"
    assert (rows["sig-setup"]["kind"], rows["sig-setup"]["state"]) == (rules.DEFECT, rules.SUGGESTED)
    # A second dismissal of one already dismissed, an unknown kind and an unknown problem are refused with why.
    again = client.post("/v1/sysadmin/health/sig-err/dismiss", json={"for": "day", "reason": "x"}, headers=ROOT)
    assert again.status_code == 409 and "Read the Muxxy Health page again" in again.json()["detail"]
    assert client.put("/v1/sysadmin/health/sig-err/kind", json={"kind": "bug"}, headers=ROOT).status_code == 422
    gone = client.post("/v1/sysadmin/health/sig-none/dismiss", json={"for": "day", "reason": "x"}, headers=ROOT)
    assert gone.status_code == 404


def test_a_dismissal_is_undone_and_a_kind_given_back_to_the_rules(client: TestClient) -> None:
    client.post("/v1/sysadmin/health/sig-err/dismiss", json={"for": "good", "reason": "known"}, headers=ROOT)
    undone = client.post("/v1/sysadmin/health/sig-err/undismiss", headers=ROOT)
    assert undone.status_code == 200, undone.text
    assert client.post("/v1/sysadmin/health/sig-err/undismiss", headers=ROOT).status_code == 409
    client.put("/v1/sysadmin/health/sig-setup/kind", json={"kind": "defect"}, headers=ROOT)
    back = client.put("/v1/sysadmin/health/sig-setup/kind", json={"kind": None}, headers=ROOT)
    assert back.status_code == 200, back.text
    rows = {p["signature"]: p for p in client.get("/v1/sysadmin/health", headers=ROOT).json()["problems"]}
    assert rows["sig-err"]["state"] == rules.SUGGESTED
    assert (rows["sig-setup"]["kind"], rows["sig-setup"]["kind_chosen"]) == (rules.SETUP, False)


def test_a_high_problem_and_one_with_muxxys_own_database_are_a_sysadmins_needs_alone(client: TestClient) -> None:
    now = datetime.now(UTC)
    with db.connect(autocommit=True) as conn:
        for signature, message, count in (
            ("sig-loud", "could not write the update", 30),
            ("sig-db", "supervisor: the pass failed: OperationalError: connection to server at 10.0.0.5 failed", 3),
        ):
            conn.execute(
                "INSERT INTO planner.health_problem (signature, service, level, message, first_seen, last_seen) "
                "VALUES (%s, 'planner', 'ERROR', %s, %s, %s)",
                (signature, message, now - timedelta(hours=1), now - timedelta(minutes=30)),
            )
            # Seen in the last hour: an outage with Muxxy's own database still applies (rules.applies).
            conn.execute(
                "INSERT INTO planner.health_sighting (signature, position, at, service, level, count) "
                "VALUES (%s, 2, %s, 'planner', 'ERROR', %s)",
                (signature, now - timedelta(minutes=30), count),
            )
        store.refresh(conn)
    needs = client.get("/v1/needs", headers=ROOT).json()["needs"]
    health = {n["signature"]: n for n in needs if n["action"] == "check_health"}
    # sig-err is a normal defect: it waits on the Health page and is no need.
    assert set(health) == {"health:high", "health:sig-db"}
    assert health["health:high"]["what"].startswith("System health has 1 high-priority problem.")
    assert health["health:high"]["asks"] == "Decide on system problems"
    assert "Muxxy's database" in health["health:sig-db"]["what"]
    assert not any(
        n["action"] == "check_health" for n in client.get("/v1/needs", headers=_as("ana@example.com")).json()["needs"]
    )
    # A dismissed one asks nothing, from the next read on.
    client.post("/v1/sysadmin/health/sig-loud/dismiss", json={"for": "day", "reason": "known"}, headers=ROOT)
    needs = client.get("/v1/needs", headers=ROOT).json()["needs"]
    assert {n["signature"] for n in needs if n["action"] == "check_health"} == {"health:sig-db"}


def test_each_change_a_sysadmin_makes_to_a_problem_is_recorded_and_needs_you_shows_it_at_once(heard) -> None:
    client, events = heard
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.health_sighting SET count = 30 WHERE signature = 'sig-err'")
        store.refresh(conn)
    high = lambda: [  # noqa: E731
        n["signature"] for n in client.get("/v1/needs", headers=ROOT).json()["needs"] if n["action"] == "check_health"
    ]
    assert high() == ["health:high"]
    client.post("/v1/sysadmin/health/sig-err/dismiss", json={"for": "day", "reason": "known"}, headers=ROOT)
    assert high() == []
    client.post("/v1/sysadmin/health/sig-err/undismiss", headers=ROOT)
    assert high() == ["health:high"]
    client.put("/v1/sysadmin/health/sig-err/kind", json={"kind": "work"}, headers=ROOT)
    assert high() == []
    client.put("/v1/sysadmin/health/sig-err/kind", json={"kind": None}, headers=ROOT)
    assert high() == ["health:high"]
    assert _moves(events) == [
        {"signature": "sig-err", "state": rules.DISMISSED, "from": rules.SUGGESTED, "reason": "a sysadmin dismissed it"},
        {"signature": "sig-err", "state": rules.SUGGESTED, "from": rules.DISMISSED,
         "reason": "a sysadmin undid its dismissal"},
        {"signature": "sig-err", "state": rules.SEEN, "from": rules.SUGGESTED,
         "reason": "a sysadmin set its kind to work"},
        {"signature": "sig-err", "state": rules.SUGGESTED, "from": rules.SEEN,
         "reason": "a sysadmin gave its kind back to the rules"},
    ]  # fmt: skip
    # A change that is refused records nothing.
    assert client.post("/v1/sysadmin/health/sig-err/undismiss", headers=ROOT).status_code == 409
    assert len(_moves(events)) == 4


def test_muxxys_own_system_failing_only_while_a_deploy_restarted_it_asks_nothing(client: TestClient) -> None:
    """Review of VL-15388: a deploy restarting the database is the deploy's, never a sysadmin's need."""
    now = datetime.now(UTC)
    with db.connect(autocommit=True) as conn:
        message = "supervisor: the pass failed: OperationalError: connection to server at 10.0.0.5 failed"
        conn.execute(
            "INSERT INTO planner.health_problem (signature, service, level, message, first_seen, last_seen) "
            "VALUES ('sig-cut', 'planner', 'ERROR', %s, %s, %s)",
            (message, now - timedelta(hours=1), now - timedelta(hours=1)),
        )
        conn.execute(
            "INSERT INTO planner.health_sighting (signature, position, at, service, level, count) "
            "VALUES ('sig-cut', 2, %s, 'planner', 'ERROR', 3)",
            (now - timedelta(hours=1),),
        )
        conn.execute(
            "INSERT INTO planner.health_deploy (deploy_id, commit, started_at, ended_at, outcome) "
            "VALUES ('d-1', 'c1', %s, %s, 'updated')",
            (now - timedelta(minutes=65), now - timedelta(minutes=58)),
        )
        store.refresh(conn)
        assert store.one(conn, "sig-cut", now)["kind"] == rules.DEPLOY
    needs = client.get("/v1/needs", headers=ROOT).json()["needs"]
    assert not any(n.get("signature") == "health:sig-cut" for n in needs)


class Filed:
    """The System health settings' tracker, as File issue meets it: what it was asked to create."""

    scheme = "jira"

    def __init__(self) -> None:
        self.created: list[str] = []

    def bound(self, source):
        return self

    async def list_open(self, repo, label):
        return []

    async def ensure_label(self, repo, label):
        pass

    async def create_issue(self, repo, title, body, labels):
        from meta_harness.trackers.base import Issue

        self.created.append(str(body))
        return Issue("jira:VL-9", repo, 9, str(title), str(body), labels, "open")

    async def make_ready(self, ref):
        from meta_harness.trackers.base import MOVED, Ready

        return Ready(MOVED, "trackers.jira.projects.VL.pickup_status")

    async def assign(self, ref, person):
        return True

    def url(self, ref):
        return "https://example.atlassian.net/browse/VL-9"


@pytest.fixture
def filing_on(monkeypatch) -> Iterator[tuple[TestClient, Filed]]:
    """File issue on, by the button, with a tracker and a check that call nothing outside."""
    from dataclasses import replace

    from meta_harness.health import assess, filing
    from meta_harness.health import settings as health_settings
    from meta_harness.run_service import writing

    monkeypatch.setattr(health_settings, "current", lambda: replace(HEALTH))

    async def checked(system, shown, schema, transport, again, job=filing.JOB, config=None, check=None):
        data = {"verdict": "bug", "reports": "The planner reports the update failed.", "reason": "It fails.",
                "cites": [], "title": "The update cannot be written", "problem": "It fails.", "fix": "Write it.",
                "tests": "A test."}  # fmt: skip
        return data, "claude:m", "0.01"

    async def check_all(texts, transport=None, **how):
        return [None for _ in texts]

    monkeypatch.setattr(filing, "structured", checked)
    # No test reads this repo's history: the check's git reads find nothing.
    monkeypatch.setattr(assess, "git", lambda *args: "")
    monkeypatch.setattr(writing, "check_all", check_all)
    tracker = Filed()
    for http in _serve(tracker):
        yield http, tracker


def test_only_a_sysadmin_files_a_problem(client: TestClient) -> None:
    assert client.post("/v1/sysadmin/health/sig-err/file", headers=_as("ana@example.com")).status_code == 403


def test_with_filing_off_the_page_says_why_and_offers_no_file_issue(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from meta_harness.health import settings as health_settings

    # The shipped settings name no project or assignee, and the registry lacks the repo Muxxy runs from, so
    # System health is off.
    monkeypatch.setattr(health_settings, "origin", lambda: "o/muxxy")
    found = client.get("/v1/sysadmin/health", headers=ROOT).json()
    # One sentence beside the page's button to the settings: each reason once, and no remedy of its own.
    assert found["filing"]["mode"] == "off"
    assert found["filing"]["off_because"] == (
        "Muxxy files no issues until an assignee is set and Muxxy's own repo is registered."
    )
    assert "file_issue" not in found["problems"][0]["buttons"]
    # No row offers Fix it: the Self-healing system goal fixes what System health files.
    assert not [p for p in found["problems"] if "fix_it" in p["buttons"] or "fix_off" in p]
    # With File issue taken off, a normal suggested defect is no call to act: it waits in All open. A setup
    # problem is the sysadmin's alone to fix, so it needs them.
    attention = {p["signature"]: p["attention"] for p in found["problems"]}
    assert attention == {"sig-err": False, "sig-setup": True}
    refused = client.post("/v1/sysadmin/health/sig-err/file", headers=ROOT)
    assert refused.status_code == 409 and "System health is off" in refused.json()["detail"]


@pytest.mark.parametrize(("mode", "priority"), [("ask", "normal"), ("automatic", "normal"), ("automatic", "high")])
def test_a_suggestion_with_an_old_unsure_check_is_optional_on_both_lists_unless_approval_is_due(
    filing_on, monkeypatch, mode: str, priority: str
) -> None:
    from dataclasses import replace

    client, tracker = filing_on
    monkeypatch.setattr(health_settings, "current", lambda: replace(HEALTH, file_issues=mode))
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.health_problem SET priority = %s, assessment = %s WHERE signature = 'sig-err'",
            (priority, '{"verdict":"unsure","at":"2026-01-01T00:00:00Z"}'),
        )

    rows = client.get("/v1/sysadmin/health", headers=ROOT).json()["problems"]
    row = next(p for p in rows if p["signature"] == "sig-err")
    assert row["priority"] == priority and row["check"]["verdict"] == "unsure"
    assert "file_issue" in row["buttons"] and not row["attention"]
    assert bool(row["recommended"]) == (priority == "normal")
    needs = client.get("/v1/needs", headers=ROOT).json()["needs"]
    assert not any(n.get("signature") == "sig-err" for n in needs)
    assert tracker.created == []


def test_a_sysadmin_files_a_high_problem_from_its_need_or_its_row(filing_on) -> None:
    client, tracker = filing_on
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.health_sighting SET count = 30 WHERE signature = 'sig-err'")
        store.refresh(conn)
    row = client.get("/v1/sysadmin/health", headers=ROOT).json()["problems"][0]
    assert row["buttons"] == ["file_issue", "dismiss", "open_logs"] and row["issue"] is None
    assert row["attention"]
    # The high defect is asked of the sysadmin alone: its button files it, with System health's label, so the goal
    # that watches the label fixes it.
    assert row["why_first"].endswith(
        "Its issue gets System health's label, so the goal that watches the label fixes it."
    )
    needs = client.get("/v1/needs", headers=ROOT).json()["needs"]
    [need] = [n for n in needs if n["action"] == "file_health_issue"]
    assert (need["signature"], need["asks"]) == ("sig-err", "File an issue")
    assert "30 times in the last day" in need["what"]
    assert not any(n["action"] == "check_health" and n["signature"] == "health:high" for n in needs)
    ana = client.get("/v1/needs", headers=_as("ana@example.com")).json()["needs"]
    assert not any(n["action"] == "file_health_issue" for n in ana)
    done = client.post("/v1/sysadmin/health/sig-err/file", headers=ROOT)
    assert done.status_code == 200, done.text
    assert (done.json()["ref"], done.json()["state"]) == ("jira:VL-9", "filed")
    assert len(tracker.created) == 1 and "`sig-err`" in tracker.created[0]
    row = client.get("/v1/sysadmin/health", headers=ROOT).json()["problems"][0]
    assert row["issue"] == {
        "ref": "jira:VL-9", "url": "https://example.atlassian.net/browse/VL-9", "closed_as": "", "missing": False,
        "held_by": "",
    }  # fmt: skip
    assert row["state"] == "filed" and "file_issue" not in row["buttons"]
    assert not any(n["action"] == "file_health_issue" for n in client.get("/v1/needs", headers=ROOT).json()["needs"])
    # Filing it again is refused with why, and an unknown problem is gone.
    again = client.post("/v1/sysadmin/health/sig-err/file", headers=ROOT)
    assert again.status_code == 409 and "only a suggested one is filed" in again.json()["detail"]
    assert client.post("/v1/sysadmin/health/sig-none/file", headers=ROOT).status_code == 404


def test_automatic_filing_asks_about_a_refusal_but_not_the_queue(filing_on, monkeypatch) -> None:
    from dataclasses import replace

    from meta_harness.health import settings as health_settings

    client, _ = filing_on
    monkeypatch.setattr(health_settings, "current", lambda: replace(HEALTH, file_issues="automatic"))
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.health_sighting SET count = 30 WHERE signature = 'sig-err'")
        store.refresh(conn)
    needs = client.get("/v1/needs", headers=ROOT).json()["needs"]
    assert not any(n["action"] in ("file_health_issue", "check_health") for n in needs)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.health_problem SET auto_seen_at = now() WHERE signature = 'sig-err'")
    _limit_passed()
    rows = client.get("/v1/sysadmin/health", headers=ROOT).json()["problems"]
    queued = next(p for p in rows if p["signature"] == "sig-err")
    assert queued["priority"] == "high" and queued["filing_waits"] and not queued["attention"]
    assert "file_issue" in queued["buttons"]
    needs = client.get("/v1/needs", headers=ROOT).json()["needs"]
    assert not any(n["action"] in ("file_health_issue", "check_health") for n in needs)
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.health_problem SET filing_error = 'the tracker refused the issue: "
            "no such project' WHERE signature = 'sig-err'"
        )
    _limit_passed()
    [need] = [n for n in client.get("/v1/needs", headers=ROOT).json()["needs"] if n["action"] == "file_health_issue"]
    assert "Muxxy could not file it: the tracker refused the issue: no such project." in need["what"]


def test_health_needs_still_show_when_the_settings_cannot_be_read(filing_on, monkeypatch) -> None:
    from meta_harness.health import settings as health_settings

    client, _ = filing_on

    def broken():
        raise RuntimeError("no configuration")

    monkeypatch.setattr(health_settings, "current", broken)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.health_sighting SET count = 30 WHERE signature = 'sig-err'")
        store.refresh(conn)
    needs = client.get("/v1/needs", headers=ROOT).json()["needs"]
    assert [n["signature"] for n in needs if n["action"] == "check_health"] == ["health:high"]


def test_a_filing_that_fails_in_an_unforeseen_way_answers_with_what_to_do(filing_on, monkeypatch) -> None:
    from meta_harness.health import filing

    client, _ = filing_on

    async def broken(*args, **kwargs):
        raise KeyError("boom")

    monkeypatch.setattr(filing, "file", broken)
    failed = client.post("/v1/sysadmin/health/sig-err/file", headers=ROOT)
    assert failed.status_code == 500 and "Try File issue again later" in failed.json()["detail"]


@pytest.mark.parametrize(
    ("cause", "status"),
    [
        # An answer Muxxy could not use is a fault of its own, which no other system's return fixes.
        (ai.UnusableAnswer("Its verdict is 'maybe'.", ai.Answer({"verdict": "maybe"}, "claude:m", "0.01", {})), 500),
        (errors.OutsideError("the HTTP Gateway did not answer"), 502),
    ],
    ids=["an answer Muxxy could not use", "an outage"],
)
def test_a_check_that_fails_answers_by_what_made_it_fail(
    filing_on, monkeypatch, cause: errors.MuxxyError, status: int
) -> None:
    from meta_harness.health import filing

    client, _ = filing_on

    async def failed(*args, **kwargs):
        raise filing.FilingError("Muxxy could not check the problem. Try File issue again later") from cause

    monkeypatch.setattr(filing, "file", failed)
    answer = client.post("/v1/sysadmin/health/sig-err/file", headers=ROOT)
    assert answer.status_code == status and "Try File issue again later" in answer.json()["detail"]


def test_a_press_on_a_causes_card_acts_on_every_line_that_logged_it(client: TestClient) -> None:
    """Five lines met one missing permission: one card, and dismissing it dismisses all five."""
    now = datetime.now(UTC)
    said = "o/muxxy: the GitHub App lacks a permission (actions: read): Resource not accessible by integration"
    with db.connect(autocommit=True) as conn:
        for n in range(5):
            conn.execute(
                "INSERT INTO planner.health_problem (signature, service, logger, level, path, line, message, mark, "
                "fix_at, first_seen, last_seen) VALUES (%s, 'worker', 'meta_harness.run_service', 'WARNING', %s, 7, "
                "%s, 'setup', %s, %s, %s)",
                (f"sig-app-{n}", f"src/a{n}.py", said, "github_app:actions=read", now - timedelta(hours=3), now),
            )
            conn.execute(
                "INSERT INTO planner.health_sighting (signature, position, at, service, level, count, named) "
                "VALUES (%s, %s, %s, 'worker', 'WARNING', 2, '{}')",
                (f"sig-app-{n}", 10 + n, now - timedelta(minutes=5)),
            )
        store.refresh(conn)

    found = client.get("/v1/sysadmin/health", headers=ROOT).json()["problems"]
    [card] = [p for p in found if p.get("cause", {}).get("key") == "github_app:actions"]
    assert len(card["signatures"]) == 5 and card["counts"]["day"] == 10
    assert card["cause"]["title"] == "The GitHub App has no access to Actions"
    assert card["buttons"] == ["open_fix", "dismiss", "open_logs"]

    lead = card["signature"]
    pressed = client.post(
        f"/v1/sysadmin/health/{lead}/dismiss", json={"for": "week", "reason": "its owner is asked"}, headers=ROOT
    )
    assert pressed.status_code == 200, pressed.text
    with db.connect(autocommit=True) as conn:
        states = conn.execute(
            "SELECT state, dismissed_reason FROM planner.health_problem WHERE signature LIKE 'sig-app-%'"
        ).fetchall()
    assert states == [(rules.DISMISSED, "its owner is asked")] * 5

    found = client.get("/v1/sysadmin/health", headers=ROOT).json()["problems"]
    [card] = [p for p in found if p.get("cause", {}).get("key") == "github_app:actions"]
    assert card["state"] == rules.DISMISSED and len(card["signatures"]) == 5

    undone = client.post(f"/v1/sysadmin/health/{card['signature']}/undismiss", headers=ROOT)
    assert undone.status_code == 200, undone.text
    with db.connect(autocommit=True) as conn:
        states = conn.execute("SELECT state FROM planner.health_problem WHERE signature LIKE 'sig-app-%'").fetchall()
    assert states == [(rules.SEEN,)] * 5
