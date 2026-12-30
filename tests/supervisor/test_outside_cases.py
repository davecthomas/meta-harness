"""A stop caused by a system outside Muxxy waits for it: it asks nobody and spends nothing.

Each test named `test_case_NN_...` is one of the 21 ways an outside system's failure was treated as Muxxy's or
as the person's (the audit of 2026-12-02, "Outside-system failures treated as ours or as the person's"). The
rest prove the rule for every owner, level and clock. Those that use Postgres say so.
"""

import dataclasses
import itertools
import logging
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from meta_harness import db, outside, said
from meta_harness.planner import actions, aside, goal_standing, wakes, yolo
from meta_harness.code_hosts import CodeHostError
from meta_harness.supervisor import failures, goals, moves, rules, standing
from meta_harness.supervisor.loop import MERGE_ASKS_PER_HEAD, RETRY_WINDOW, Supervisor
from meta_harness.supervisor.remedies.drive import UNCOUNTED_SITUATIONS
from meta_harness.supervisor.rules import NOT_OUTSIDE, OWNERS, SETS_ASIDE, SPENDS, Facts, decide
from meta_harness.trackers.base import TrackerError

from .test_loop import REPO, Events, Host, Tasks, Workflows, _auto_merge_goal, _goal, _standing


@pytest.fixture
def postgres():
    """The test database, migrated, with no standing left from another test. Tests that use it skip without it."""
    from meta_harness import migrations

    try:
        with db.connect(autocommit=True) as conn:
            migrations.apply(conn)
            conn.execute("TRUNCATE supervisor.standing, scheduler.repo_area_lock")
    except Exception as err:  # noqa: BLE001 - any failure to connect means no database for this run
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


LEVELS = ("ask", "standard", "full", "yolo")
EXPIRED = (
    "run 1 on harness:a/b:c ended for good: run_harness failed (CodeHostError): GitHub no longer accepts "
    "dave@example.com's connection, and this goal acts as them. Connect GitHub again in Settings, then retry"
)
NO_APP = (
    "run_harness failed (HarnessConfigError): no GitHub App for acme: add acme=<app id>:<key file> to MH_GITHUB_APPS"
)
NO_KEY = "run 1 on harness:a/b:c ended for good: run_harness failed (NoModelKey): dave@example.com has set no model key"


def _failed(reason: str, **facts) -> Facts:
    """A failed task of an active goal as the loop would describe it from its recorded reason."""
    known = {
        "status": "failed",
        "goal": "active",
        "failure": failures.kind(reason),
        "permission": failures.from_words(reason).permission or "",
        "retry_due": True,
        "stronger_left": True,
    }
    return Facts(**{**known, **facts})


def _waits(decision: rules.Decision, system: str) -> None:
    assert (decision.owner, decision.situation, decision.action) == ("outside", "waits_on_outside", "wait")
    assert decision.system == system and decision.reason == outside.waits(system)
    assert not decision.ask and not decision.moves, "nobody is asked, and no move is offered"


# --- cases 1-3: a person's permission, at every level ---


@pytest.mark.parametrize("level", LEVELS)
def test_case_01_an_expired_github_token_goes_to_the_person_with_reconnect_at_every_level(level):
    assert failures.from_words(EXPIRED).permission == "github_connection" and failures.kind(EXPIRED) == "permanent"
    assert failures.from_words(EXPIRED).outside is None, "a refused token is no outage"
    decision = decide(_failed(EXPIRED, autonomy=level))
    assert (decision.owner, decision.situation) == ("operator", "needs_github_connection")
    assert decision.moves[0] == "reconnect_github" and "Reconnect GitHub" in decision.ask
    assert decision.situation not in SETS_ASIDE and not decision.action, "never set aside, never a stronger model"
    assert said.leaks(decision.reason) == [] and said.leaks(decision.ask) == []


@pytest.mark.parametrize("level", LEVELS)
def test_case_02_no_app_for_the_owner_goes_to_the_goals_owner_to_connect_github_at_every_level(level):
    # The deployment has no App for the repo's owner, so no sysadmin installs one: the work reaches that owner's repos
    # only through a person's connection, and the goal's owner connects GitHub (t-ff5a9592cbe1).
    assert failures.from_words(NO_APP).permission == "github_connection" and failures.kind(NO_APP) == "permanent"
    decision = decide(_failed(NO_APP, autonomy=level))
    assert (decision.owner, decision.situation, decision.moves[0]) == (
        "operator",
        "needs_github_connection",
        "reconnect_github",
    )
    assert decision.situation not in SETS_ASIDE and not decision.action
    assert decision.situation not in rules.FOR_SYSADMIN, "a regular user's task never waits for a sysadmin for this"
    # An App the deployment names whose key it cannot read is a sysadmin's to fix.
    unreadable = "run_harness failed (HarnessConfigError): cannot read the GitHub App key /k.pem: gone. Restore it"
    app = decide(_failed(unreadable, autonomy=level))
    assert (app.owner, app.situation, app.moves[0]) == ("operator", "needs_github_app", "install_app")
    # GitHub's own refusal words prove no App: a goal that acts as a person gets them through their connection too.
    # Only the error the App's own call raised (GrantMissing, recorded as the run's cause) asks for an App's permission.
    refused = "GitHub POST /repos/o/r/git/refs answered 403: Resource not accessible by integration"
    assert failures.from_words(refused).permission is None


@pytest.mark.parametrize("level", LEVELS)
def test_case_03_a_missing_model_key_goes_to_the_person_with_add_a_key_at_every_level(level):
    assert failures.from_words(NO_KEY).permission == "model_key" and failures.kind(NO_KEY) == "permanent"
    for status in ("failed", "review_unresolved"):
        decision = decide(_failed(NO_KEY, status=status, pull="open" if status != "failed" else "none", autonomy=level))
        assert (decision.owner, decision.situation) == ("operator", "needs_model_key"), status
        assert decision.moves[0] == "add_model_key" and decision.situation not in SETS_ASIDE


def test_the_permission_moves_are_named_for_the_console_and_each_says_what_its_button_does():
    # Each permission's first move is the one that lifts it (failures.PERMISSION_LIFTS), the one source.
    assert set(moves.PERMISSION_MOVES.values()) == {"reconnect_github", "add_model_key", "install_app", "edit_issue"}
    assert set(moves.PERMISSION_MOVES.values()) <= set(moves.MOVES)
    assert set(rules.PERMISSIONS.values()) == set(moves.PERMISSION_MOVES)
    assert {moves.PERMISSION_MOVES[s] for p, s in rules.PERMISSIONS.items()} == set(failures.PERMISSION_LIFTS.values())
    assert set(rules.PERMISSIONS) == set(failures.PERMISSIONS)
    assert not set(moves.PERMISSION_MOVES) & set(rules.ON_THE_PAGE), "each offers its fix as a move"


# --- cases 4-13: outages ---


@pytest.mark.parametrize("level", LEVELS)
def test_case_04_github_not_answering_a_clone_or_a_merge_is_an_outage_not_the_tasks_failure(level):
    reasons = {
        "run 1 on harness:a/b:c ended for good: run_harness failed (CodeHostError): git clone timed out after 120s": "github_git",
        "run_harness failed (HarnessConfigError): GitHub GET /repos/o/r answered 502: bad gateway (outside_system github_api)": "github_api",
        "GitHub PUT /repos/o/r/pulls/9/merge answered 503: unavailable": "github_pulls",
    }
    for reason, system in reasons.items():
        assert failures.from_words(reason).outside == system and failures.kind(reason) == "transient", reason
        _waits(decide(_failed(reason, outside=system, autonomy=level)), system)
        # With GitHub up, it is retried as any failure of the system is: never on a stronger model first.
        assert decide(_failed(reason)).situation == "retry_due"


def test_case_05_merge_checks_that_never_finish_wait_on_github_actions():
    reason = "its pull request merged as 0123456789ab; the merge commit's checks did not finish in 120 minutes: deploy"
    assert failures.from_words(reason).outside == "github_actions" and failures.kind(reason) == "transient"
    for level in LEVELS:
        _waits(decide(_failed(reason, outside="github_actions", autonomy=level)), "github_actions")
    assert decide(_failed(reason)).action == "retry", "not a stronger model: nothing the task did failed"


def test_case_06_a_check_that_failed_with_no_output_asks_nobody_to_read_its_run():
    reason = "merged; deploy failed on the merge commit 0123456789ab with no output a fix run could act on, so no fix run started"
    assert failures.from_words(reason).outside == "github_actions"
    _waits(decide(_failed(reason, outside="github_actions")), "github_actions")
    from meta_harness.run_service import workflows

    source = open(workflows.__file__, encoding="utf-8").read()
    assert "See the check's run on the code host" not in source, "reading is never what a person is asked to do"


@pytest.mark.parametrize("level", LEVELS)
def test_case_07_a_merge_that_waits_a_day_on_checks_during_an_outage_is_not_the_persons(level):
    ready = Facts("ready", pull="open", goal="active", auto_merge=True, autonomy=level, number=9)
    for how, system in (("checks_pending", "github_actions"), ("unknown", "github_api")):
        for stale in (False, True):
            facts = dataclasses.replace(ready, mergeable=how, stale=stale, outside=system)
            _waits(decide(facts), system)
    # With everything up, a day's wait is still a person's, with a button.
    assert (
        decide(dataclasses.replace(ready, mergeable="checks_pending", stale=True, autonomy="standard")).owner
        == "operator"
    )


@pytest.mark.db
def test_case_08_a_merge_refused_only_for_a_check_that_has_not_run_is_never_a_refusal_for_a_person(postgres):
    """Uses Postgres. After the asks, the checks are taken as never started: restarted once, not handed over."""
    tasks, events, host = Tasks(), Events(), Host()
    supervisor = Supervisor(tasks, events, Workflows(), host)
    reason = 'GitHub would not merge it: Required status check "console" is expected (mergeable_state blocked)'
    task = tasks.add("ready", pr_url=f"https://github.com/{REPO}/pull/9", status_reason=reason)
    from meta_harness.supervisor import ledger, loop

    head = "a" * 40
    for n in range(MERGE_ASKS_PER_HEAD):
        ledger.write(
            {
                "task_id": task["id"],
                "goal_id": None,
                "situation": "merge_due",
                "remedy": "merge",
                "try": n + 1,
                "of": None,
                "because": f"its pull request can merge now at {head[:12]}",
                "outcome": "started",
                "did": "asked for the merge",
                "next": "",
                "error": None,
            }
        )
    assert loop._merge_refused_at(task, head) is False, "a check that has not run is GitHub's to clear"
    assert loop._checks_never_ran(task, head) is True
    assert supervisor is not None
    # Read as missing checks: an outage waits, and with Actions up they are restarted before anyone is asked.
    missing = Facts(
        "ready", pull="open", goal="active", auto_merge=True, mergeable="checks_missing", missing_long=True, number=9
    )
    assert decide(missing).action == "restart_checks"
    _waits(decide(dataclasses.replace(missing, actions_down=True)), "github_actions")
    _waits(decide(dataclasses.replace(missing, outside="github_actions")), "github_actions")


@pytest.mark.parametrize("level", LEVELS)
def test_case_09_retries_used_up_in_an_outage_wait_for_it_and_no_one_is_told_to_read_logs(level):
    reason = "every candidate failed (3 runs)"
    facts = _failed(reason, drives_left=False, autonomy=level, outside="model_provider")
    _waits(decide(facts), "model_provider")
    # Once the provider is up, a person who is asked gets buttons, and no ask to read anything.
    asked = decide(_failed(reason, drives_left=False, autonomy="standard"))
    assert asked.situation == "failed_retries_used" and asked.moves == ("retry", "cancel")
    for decision in (decide(f) for f in _every_stopped()):
        assert "Read " not in decision.ask and "logs" not in decision.ask.lower(), decision


def _every_stopped():
    flags = (False, True)
    for status, kind, left, old, due in itertools.product(
        ("failed", "review_unresolved"), ("transient", "permanent", "unread"), flags, flags, flags
    ):
        yield Facts(
            status,
            pull="open" if status != "failed" else "none",
            goal="active",
            failure=kind,
            drives_left=left,
            failed_long_ago=old,
            retry_due=due,
        )


@pytest.mark.parametrize("level", LEVELS)
def test_case_10_a_failure_older_than_a_day_waits_out_a_long_outage_and_is_retried_when_it_ends(level):
    reason = "run_harness failed (GatewayUnavailable): the gateway did not answer"
    old = _failed(reason, failed_long_ago=True, autonomy=level)
    _waits(decide(dataclasses.replace(old, outside="model_gateway")), "model_gateway")
    back = decide(dataclasses.replace(old, after_outside=True, autonomy="standard"))
    assert (back.owner, back.situation, back.action) == ("supervisor", "retry_after_outside", "retry")
    assert "retry_after_outside" in UNCOUNTED_SITUATIONS, "the try after an outage is none of the task's own"


def test_case_11_a_failure_no_model_could_read_is_read_again_and_never_called_the_tasks_own():
    unread = _failed("something odd happened", failure="unread", stronger_left=True)
    decision = decide(unread)
    assert (decision.owner, decision.situation, decision.action) == ("supervisor", "failure_unread", "wait")
    _waits(decide(dataclasses.replace(unread, outside="model_gateway")), "model_gateway")


@pytest.mark.parametrize("status", ["running", "taken_over", "queued"])
def test_case_12_an_unreachable_temporal_is_nobodys_to_act_on_and_is_not_recorded_as_moving(status):
    for level in LEVELS:
        decision = decide(Facts(status, workflow="unknown", goal="active", admitted=True, autonomy=level))
        _waits(decision, "temporal")
    assert outside.get("temporal").ours and "Muxxy's task runner" in outside.says("temporal")


def test_case_13_a_review_that_got_no_verdict_because_the_model_failed_waits_or_goes_back_to_review():
    for reason in (
        "review round 2 got no verdict: harness:pi-review/claude:model-x: the model did not answer",
        "its review came back clean, and its security review gave no verdict: no reply from the model",
        "it changed .github/workflows/ci.yml, and its security review gave no verdict: timed out. Nothing was pushed",
    ):
        assert failures.from_words(reason).outside == "model_provider" and failures.kind(reason) == "transient", reason
    unresolved = Facts("review_unresolved", pull="open", goal="active", failure="transient", retry_due=True)
    assert decide(unresolved).situation == "review_stopped", "with the provider up, it goes back to review"
    for level in LEVELS:
        _waits(decide(dataclasses.replace(unresolved, outside="model_provider", autonomy=level)), "model_provider")


# --- cases 14-21: the planner, problems and the rest ---


def test_case_14_workflow_access_that_could_not_be_read_is_a_wait_on_github_not_a_hold_for_a_person():
    """What sweep.py records when the code host does not answer the access check, and what reads it."""
    unread = outside.classify(CodeHostError("GitHub GET /repos/o/r/installation answered 503: unavailable"))
    held = "it changes .github/workflows/ci.yml, and whether Muxxy may change one could not be read yet"
    assert aside.ACCESS not in held, "it is not said as missing access, which is asked of a person at every level"
    link = {
        "ref": "github:o/r#1",
        "state": "open",
        "held_reason": held,
        "held_kind": "outside",
        "held_system": unread.id,
        "task_id": None,
        "title": "Tidy CI",
    }
    assert failures.system_of(link) == "github_api"
    # A hold recorded before the system was a fact carries it in its words, and reads the same.
    old = {**link, "held_kind": None, "held_system": None, "held_reason": outside.mark(held, unread)}
    assert failures.system_of(old) == "github_api"
    for level in LEVELS:
        goal = {
            "id": "g-1",
            "status": "active",
            "autonomy": level,
            "label": "",
            "auto_merge": level in ("full", "yolo"),
        }
        assert actions.for_goal(goal, [link], [], None, None) == [], level
        assert aside.why(link, None, goal) is None, "nor set aside: it runs when GitHub is back"
    # A real refusal is still the person's.
    refused = "it changes .github/workflows/ci.yml, and Muxxy may not change a workflow file: no workflows permission"
    asked = actions.for_goal(
        {"id": "g-1", "status": "active", "autonomy": "full", "label": ""},
        [{**link, "held_reason": refused, "held_kind": "access", "held_system": None}],
        [],
        None,
        None,
    )
    # The goal acts as the GitHub App: one need opens the App's permission page and names the issue.
    assert [(n["action"], n["issues"]) for n in asked] == [("grant_github", [link["ref"]])]


def test_case_15_a_tracker_that_is_down_when_a_base_fix_starts_is_waited_on_and_nobody_is_asked():
    down = TrackerError("Jira did not answer POST /rest/api/3/issue after several tries (ReadTimeout: no reply).")
    assert outside.classify(down).id == "tracker_jira"
    refused = TrackerError(
        "Jira refused POST /rest/api/3/issue (400): the project has no such issue type.", retryable=False, status=400
    )
    assert outside.classify(refused) is None, "a refusal for good is still said to the person"
    from meta_harness.planner import base_fix

    assert {"tracker_jira", "tracker_github_issues"} <= set(base_fix.START_NEEDS)
    assert set(outside.RUN_NEEDS) <= set(base_fix.START_NEEDS)


def test_case_16_a_problem_that_is_an_outside_systems_outage_is_known_as_one():
    now = datetime.now(UTC)
    github = {
        "service": "planner",
        "level": "ERROR",
        "signature": "a1",
        "count": 12,
        "message": "GET api.github.com/repos/o/r/pulls/9 failed after 5 tries in 45.0s: answered 503",
        "last_at": now.isoformat(),
    }
    sweep = {
        **github,
        "signature": "a2",
        "message": "goal g-1: its sweep could not finish: Jira did not answer GET /rest/api/3/search after several tries (ReadTimeout: no reply)",
    }
    ours = {
        **github,
        "signature": "a3",
        "message": "supervisor: the pass failed: OperationalError: connection to server at 10.0.0.5 failed",
    }
    other = {**github, "signature": "a4", "message": "the billing export table is missing"}
    found = [github, sweep, ours, other]

    health = outside.Health(
        github_api=outside.State("github_api", down=True, since=now.timestamp() - 600),
        tracker_jira=outside.State("tracker_jira", recovered_at=now.timestamp() + 5),
        database=outside.State("database", down=True, since=now.timestamp() - 60),
    )
    left = [p["signature"] for p in found if not actions.waits_out(p, health)]
    assert left == ["a3", "a4"], "GitHub's and Jira's outages are nobody's; Muxxy's own database is the sysadmin's"
    slow = outside.Health(github_api=outside.State("github_api", trouble=True, since=now.timestamp() - 600))
    assert actions.waits_out(github, slow) and not actions.waits_out(sweep, slow), "GitHub's trouble is nobody's too"
    # With every system up and never down, none is an outage.
    assert not any(actions.waits_out(p, outside.Health()) or actions.waits_out(p, None) for p in found)
    later = {**github, "last_at": (now + timedelta(hours=1)).isoformat()}
    recovered = outside.Health(github_api=outside.State("github_api", recovered_at=now.timestamp()))
    assert not actions.waits_out(later, recovered), "one that goes on after the recovery is a real problem"


async def test_case_17_a_yolo_plan_step_that_fails_on_infrastructure_waits_and_is_taken_again(monkeypatch, caplog):
    taken: list[str] = []
    given_back: list[tuple] = []
    monkeypatch.setattr(wakes, "_unfinished", set())
    monkeypatch.setattr(yolo, "claim", lambda goal_id, action, version: True)
    monkeypatch.setattr(yolo, "unclaim", lambda goal_id, action, version: given_back.append((goal_id, action, version)))
    monkeypatch.setattr(yolo, "next_step", lambda goal, plan, decision, sound: "approve_plan")
    goal = {"id": "g-1", "autonomy": "yolo", "owner": "dave@example.com"}
    plan, decision = {"version": 3}, {"buttons": [{"action": "approve_plan"}]}

    class Recorder:
        def emit(self, *args, **kwargs):
            taken.append(args[0])

    async def tracker_down(goal_id: str, action: str, who: str) -> None:
        raise TrackerError("Jira did not answer POST /rest/api/3/issue after several tries (ReadTimeout: no reply).")

    with caplog.at_level(logging.WARNING):
        assert await yolo.step(goal, plan, decision, tracker_down, Recorder()) == ""
    assert given_back == [("g-1", "approve_plan", 3)], "the step is not used up: the next pass takes it again"
    assert wakes.waits_for_timer("g-1"), "the timer's, since what the step wrote before it failed is paid for again"
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR], (
        "and nothing tells the owner the plan is theirs"
    )

    # While a system a run needs is down, nothing is started into it, and the plan does not stop for its owner.
    for _ in range(outside.GIVE_UPS):
        outside.gave_up("model_gateway")

    async def never(goal_id: str, action: str, who: str) -> None:
        raise AssertionError("nothing is pressed into an outage")

    assert await yolo.step(goal, plan, decision, never, Recorder()) == ""
    for step in yolo.WAITS_OUT:
        assert yolo.stopped(goal, {"buttons": [{"action": step}], "yolo_stop": "YOLO stopped"}) == ""
    assert yolo.stopped(goal, {"buttons": [{"action": "raise_budget"}]}), "a budget is still its owner's"
    outside.worked("model_gateway")
    assert yolo.waits_on() is None
    assert yolo.stopped(goal, {"buttons": [{"action": "fix_findings"}], "yolo_stop": "YOLO stopped"}) == "YOLO stopped"
    assert taken == []


def test_case_18_a_database_that_cannot_be_read_never_turns_a_failed_task_into_the_persons():
    class Broken:
        def cursor(self, **kwargs):
            raise psycopg.OperationalError("connection to server at 10.0.0.5 failed")

    served = standing.for_tasks(Broken(), ["t-1", "t-2"])
    assert set(served) == {"t-1", "t-2"}
    for found in served.values():
        assert (found["owner"], found["situation"], found["outside"]) == ("outside", "waits_on_outside", "database")
        assert found["reason"] == outside.says("database") and not found["ask"] and found["moves"] == []
    for status in ("failed", "review_unresolved", "ready"):
        task = {"id": "t-1", "status": status, "pr_url": "https://github.com/o/r/pull/1", "standing": served["t-1"]}
        assert actions.waits_on_operator(task) is False, status


def test_a_standing_read_that_works_says_the_database_is_back():
    """A failed read counts against the database, and no read counted for it: three in a window left it unsettled
    for good, with every run's start held for the window."""

    class Broken:
        def cursor(self, **kwargs):
            raise psycopg.OperationalError("connection to server at 10.0.0.5 failed")

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, query, params):
            pass

        def fetchall(self):
            return []

    class Works:
        def cursor(self, **kwargs):
            return Cursor()

    for _ in range(outside.GIVE_UPS):
        standing.for_tasks(Broken(), ["t-1"])
    assert outside.observed().is_down("database")

    assert standing.for_tasks(Works(), ["t-1"]) == {}
    health = outside.observed()
    assert not health.is_down("database") and health.of("database").recovered_at is not None


def test_case_19_workflows_that_keep_ending_are_muxxys_own_to_retry_not_the_persons():
    reason = "it has no RunTask workflow, for the 4th time: its workflows keep ending without finishing, so it was not started again"
    assert failures.kind(reason) == "transient" and failures.from_words(reason).outside == "temporal"
    assert decide(_failed(reason)).situation == "retry_due", "retried, not sent to a stronger model or a person"
    for level in LEVELS:
        _waits(decide(_failed(reason, outside="temporal", autonomy=level)), "temporal")


def test_case_20_every_page_has_one_place_to_read_an_outage_from_instead_of_something_failed():
    """The console's own error box is the console's to change; what it reads is served here."""
    from meta_harness.edge import app as edge
    from meta_harness.planner import outside_api

    assert any(path == "/v1/outside" and setting == "MH_PLANNER_URL" for path, setting, _ in edge.ROUTES)
    down = outside.Health(github_api=outside.State("github_api", down=True, since=0.0)).down()
    [found] = outside_api.view(down, {"github_api": 3})["down"]
    assert found["says"] == outside.says("github_api") and found["held"] == 3 and found["url"]


def test_case_21_a_check_a_merge_did_not_break_is_still_nobodys_failure():
    reason = "its pull request merged as 0123456789ab; the merge commit's checks: passed, but for deploy, which this merge did not break"
    assert (
        outside.classify(reason) is None
        and failures.from_words(reason).outside is None
        and failures.from_words(reason).permission is None
    )


# --- the rule, for every combination ---


def _combinations():
    flags = (False, True)
    for status, workflow, pull, goal, level in itertools.product(
        rules.OPEN_STATUSES, rules.WORKFLOWS, rules.PULLS, rules.GOALS, LEVELS
    ):
        base = Facts(status, workflow, pull, goal, autonomy=level, admitted=True, auto_merge=level in ("full", "yolo"))
        yield base
        if status in ("failed", "review_unresolved"):
            for kind, left, old, strong in itertools.product(("transient", "permanent", "unread"), flags, flags, flags):
                yield dataclasses.replace(
                    base,
                    failure=kind,
                    drives_left=left,
                    failed_long_ago=old,
                    stronger_left=strong,
                    fix_again_left=strong,
                    start_over_left=strong,
                    retry_due=True,
                )
        if status in ("ready", "review_unresolved") and pull == "open":
            for how, stale in itertools.product(rules.MERGEABLE, flags):
                yield dataclasses.replace(base, mergeable=how, stale=stale, missing_long=stale)


def test_a_task_stopped_by_a_down_system_waits_at_every_level_and_is_never_set_aside_or_asked():
    for base in _combinations():
        for system in ("github_actions", "model_provider", "temporal"):
            decision = decide(dataclasses.replace(base, outside=system))
            if decision.owner == "outside":
                assert decision.action == "wait" and not decision.ask and not decision.moves, base
                assert decision.situation == "waits_on_outside" != rules.SET_ASIDE
                continue
            # What is left is over, moving on its own, or a person's own decision or permission.
            assert decision.owner in ("workflow", "planner") or decision.situation in NOT_OUTSIDE, (base, decision)


def test_nothing_that_spends_is_started_while_a_system_a_run_needs_is_down():
    for base in _combinations():
        for needs in (("model_provider",), ("github_git", "sandbox_host"), ("temporal",)):
            decision = decide(dataclasses.replace(base, needs_down=needs))
            assert decision.action not in ("retry", "retry_stronger", "fix_again", "start_over", "review"), (
                base,
                decision,
            )
            if decision.owner == "scheduler":
                raise AssertionError(f"{base}: left to the scheduler to start into an outage")
            if decision.action == "merge":
                # Only a merge the code host would take now, which runs no model, and only with GitHub up.
                assert base.mergeable == "clean" and not any(s.startswith("github_") or s == "temporal" for s in needs)
    assert {"retry", "retry_stronger", "fix_again", "start_over"} <= set(SPENDS)
    held = decide(
        Facts("failed", goal="active", failure="permanent", stronger_left=True, needs_down=("model_provider",))
    )
    assert (held.owner, held.system) == ("outside", "model_provider"), "no stronger model is tried into an outage"
    mergeable = Facts(
        "ready", pull="open", goal="active", auto_merge=True, mergeable="clean", needs_down=("model_provider",)
    )
    assert decide(mergeable).action == "merge", "a merge GitHub would take needs no model"


def test_every_owner_is_handled_by_the_goals_standing_the_needs_and_the_served_standing():
    """A seventh owner cannot be added without saying how each of these treats it."""
    assert set(goals.COUNTS_AS) == set(OWNERS), "supervisor/goals.py: say how a task of this owner counts for its goal"
    assert set(actions.ASKED_OF) == set(OWNERS), "planner/actions.py: say whether this owner's task needs a person"
    assert [owner for owner, asked in actions.ASKED_OF.items() if asked] == ["operator"]
    assert set(goals.COUNTS_AS.values()) == {"moving", "yours", "outside"}
    for owner in OWNERS:
        at = datetime.now(UTC).isoformat()
        waits = {"owner": owner, "situation": "s", "reason": "r", "ask": "a", "since": at, "system": "github_actions"}
        task = {"id": "t-1", "status": "failed", "title": "A task", "standing": waits}
        counts = goals.COUNTS_AS[owner]
        # A person's task is asked for by the goal's needs: the standing reads them only when nothing moves.
        found = goal_standing.of(
            "active", [task], lambda: [{"what": "Do it.", "task_id": "t-1"}] if counts == "yours" else []
        )
        assert found["state"] == {"moving": "moving", "yours": "needs_you", "outside": "outside"}[counts]
        assert actions.waits_on_operator(task) is (owner == "operator")
        assert rules.over(owner, "s") is False
    # The Task API lists the tasks of each owner (GET /v1/tasks?has_it=).
    from meta_harness.tasks import service

    source = open(service.__file__, encoding="utf-8").read()
    filter_line = next(line for line in source.splitlines() if "has_it: Literal[" in line)
    assert all(f'"{owner}"' in filter_line for owner in OWNERS), filter_line


def test_a_goal_whose_work_all_waits_on_an_outage_asks_nothing_and_names_the_system():
    at = datetime.now(UTC).isoformat()

    def task(name: str, owner: str, **more) -> dict:
        waits = {"owner": owner, "situation": "s", "reason": "r", "ask": "do it", "since": at, **more}
        return {"id": name, "status": "failed", "title": name, "standing": waits}

    held = [task("a", "outside", system="github_actions"), task("b", "outside", system="github_actions")]
    found = goal_standing.of("active", held, list)
    assert (found["state"], found["outside"], found["ask"]) == ("outside", "github_actions", "")
    assert found["reason"] == outside.waits("github_actions")
    assert "outside" in goal_standing.STATES
    # A person's own task is still asked for by the goal's needs, and the goal says both.
    mixed = goal_standing.of("active", [*held, task("c", "operator")], lambda: [{"what": "Do it.", "task_id": "c"}])
    assert (mixed["state"], mixed["outside"]) == ("needs_you", "github_actions")
    moving = goal_standing.of("active", [*held, task("d", "workflow")], list)
    assert (moving["state"], moving["outside"]) == ("moving", "github_actions")
    assert goal_standing.of("active", [task("e", "operator")], list)["outside"] is None


def test_held_work_is_not_in_what_needs_you():
    at = datetime.now(UTC).isoformat()
    waits = {"owner": "outside", "situation": "waits_on_outside", "reason": outside.says("model_provider"), "since": at}
    goal = {"id": "g-1", "status": "active", "autonomy": "standard", "label": ""}
    for status in ("failed", "review_unresolved", "ready"):
        task = {"id": "t-1", "status": status, "pr_url": "https://github.com/o/r/pull/1", "standing": waits}
        link = {"ref": "github:o/r#1", "state": "open", "task_id": "t-1", "title": "A task"}
        assert actions.for_goal(goal, [link], [task], None, None) == [], status
        assert actions.for_task({**task, "goal_id": None}) == []


# --- the loop: clocks pause, and recovery retries once without a try (Postgres) ---


def _down(*systems: str):
    async def health() -> outside.Health:
        return outside.Health({s: outside.State(s, down=True, since=0.0) for s in systems})

    return health


def _recovered(system: str, at: datetime):
    async def health() -> outside.Health:
        return outside.Health({system: outside.State(system, recovered_at=at.timestamp())})

    return health


@pytest.mark.db
async def test_a_task_that_failed_on_a_down_system_waits_through_the_outage_and_is_retried_once_uncounted_after(
    postgres,
):
    tasks, events, host = Tasks(), Events(), Host()
    start = datetime.now(UTC)
    goal_id = _goal("active")
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET autonomy = 'full' WHERE id = %s", (goal_id,))
    task = tasks.add(
        "failed",
        goal_id=goal_id,
        status_reason="every candidate failed (3 runs)",
        status_changed_at=start.isoformat(),
        drives=3,
    )
    supervisor = Supervisor(tasks, events, Workflows(), host, health=_down("model_provider"))

    # Two days of outage: past every retry wait, the 24 hours after which a failure is a person's, and its tries.
    for hours in (0, 1, 30, 48):
        await supervisor.pass_once(start + timedelta(hours=hours))
        found = _standing(task["id"])
        assert (found["owner"], found["situation"], found["outside"]) == (
            "outside",
            "waits_on_outside",
            "model_provider",
        )
        assert found["reason"] == outside.says("model_provider") and not found["ask"] and found["moves"] == []
    assert tasks.driven == [], "nothing was retried into the outage"
    assert timedelta(hours=48) > RETRY_WINDOW

    back = start + timedelta(hours=48, minutes=1)
    supervisor.health = _recovered("model_provider", back)
    await supervisor.pass_once(back + timedelta(minutes=1))
    assert [(d[0], d[1]) for d in tasks.driven] == [(task["id"], "retry")]
    assert tasks.uncounted == [task["id"]], "the try after the outage is none of the task's own"
    assert tasks.tasks[task["id"]]["drives"] == 3
    stood = [p for t, p, f in events.emitted if t == "task_standing" and p["owner"] == "outside"]
    assert stood and stood[0]["system"] == "model_provider"


@pytest.mark.db
async def test_a_quiet_system_is_tried_by_one_task_while_the_others_still_wait(postgres):
    tasks, events, host = Tasks(), Events(), Host()
    start = datetime.now(UTC)
    for _ in range(3):
        tasks.add("failed", status_reason="every candidate failed (3 runs)", status_changed_at=start.isoformat())

    async def unsettled() -> outside.Health:
        return outside.Health(model_provider=outside.State("model_provider", since=0.0, unsettled=True))

    supervisor = Supervisor(tasks, events, Workflows(), host, health=unsettled)
    await supervisor.pass_once(start + timedelta(hours=1))
    assert len(tasks.driven) == 1 and len(tasks.uncounted) == 1
    await supervisor.pass_once(start + timedelta(hours=1, minutes=1))
    assert len(tasks.driven) == 1, "one try settles it for all: the rest wait for what it finds"
    waiting = [t for t in tasks.tasks.values() if t["status"] == "failed"]
    assert {_standing(t["id"])["owner"] for t in waiting} == {"outside"}


SANDBOX_DOWN = (
    "run 1 on harness:a/b:c ended for good: run_harness failed (SandboxUnavailable): the harness server did not answer"
)


@pytest.mark.db
async def test_when_a_sandbox_starts_again_every_task_that_waited_on_the_task_machine_goes_in_one_pass(postgres):
    """On Dec 22, 2026 sandboxes started again after 88 minutes and nothing recorded it, so the waiting tasks came
    back one every five minutes. The Lease step now records the start (run_service/activities.py, _lease)."""
    tasks, events, host = Tasks(), Events(), Host()
    start = datetime.now(UTC)
    for _ in range(3):
        tasks.add("failed", status_reason=SANDBOX_DOWN, status_changed_at=(start - timedelta(hours=1)).isoformat())
    for _ in range(outside.GIVE_UPS):
        outside.gave_up("sandbox_host", "the harness server did not answer")
    supervisor = Supervisor(tasks, events, Workflows(), host)

    await supervisor.pass_once(start)
    assert tasks.driven == [], "nothing is retried into the outage"
    assert {_standing(t["id"])["outside"] for t in tasks.tasks.values()} == {"sandbox_host"}

    # What a sandbox that starts records.
    await outside.answered("sandbox_host")
    await supervisor.pass_once(start + timedelta(seconds=30))
    assert sorted(d[0] for d in tasks.driven) == sorted(tasks.tasks) and len(tasks.uncounted) == 3


@pytest.mark.db
async def test_a_merge_waiting_on_checks_does_not_go_stale_through_an_actions_outage(postgres):
    tasks, events, host = Tasks(), Events(), Host()
    goal_id = _auto_merge_goal()
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET autonomy = 'standard' WHERE id = %s", (goal_id,))
    task = tasks.add("ready", pr_url=f"https://github.com/{REPO}/pull/41", goal_id=goal_id)
    host.pulls = {41: "open"}
    host.raw = {41: {"mergeable": True, "mergeable_state": "blocked", "base": {"ref": "main"}}}
    from meta_harness.code_hosts import CheckRun

    host.checks = {41: [CheckRun("console", "in_progress", None, "")]}
    start = datetime.now(UTC)
    supervisor = Supervisor(tasks, events, Workflows(), host, health=_down("github_actions"))
    for hours in (0, 12, 30):
        supervisor.forget_reads(task["id"])
        await supervisor.pass_once(start + timedelta(hours=hours))
        found = _standing(task["id"])
        assert (found["owner"], found["outside"]) == ("outside", "github_actions"), hours

    async def up() -> outside.Health:
        return outside.Health()

    supervisor.health = up
    supervisor.forget_reads(task["id"])
    await supervisor.pass_once(start + timedelta(hours=31))
    assert _standing(task["id"])["situation"] == "merge_waiting", "its day of waiting starts when Actions is back"
    assert tasks.driven == []


def test_a_task_blocked_on_an_issue_an_outage_holds_waits_on_it_too_and_asks_nobody():
    """The task its dependency's task waits on GitHub Actions: it says so, at every level, and nobody is asked."""
    for level in LEVELS:
        facts = rules.Facts(
            status="blocked", goal="active", autonomy=level, blocker="VL-14696", blocked_by="github_actions"
        )
        found = rules.decide(facts)
        assert (found.owner, found.situation, found.system) == ("outside", "blocked_on_outside", "github_actions")
        assert not found.ask and found.action == "wait"
        assert "VL-14696" in found.reason and "GitHub Actions" in found.reason


def test_each_move_only_a_persons_account_settles_has_one_label_served_with_its_standing():
    """The task's page draws the label the standing serves, and the needs list asks with the same words."""
    task = {"id": "t-1", "status": "failed"}
    record = {"owner": "operator", "situation": "needs_github_app", "reason": "r", "ask": "a", "moves": ["install_app"]}
    served = moves.served(record, task)
    assert served["labels"] == {"install_app": moves.LABELS["install_app"]}
    assert {lift: actions.LIFT_ASKS[lift] for lift in moves.LABELS} == moves.LABELS
