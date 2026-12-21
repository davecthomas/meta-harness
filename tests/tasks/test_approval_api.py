"""The presses on a change to Muxxy's own repo that waits for a person, who may make each, what ends an approval, and
what the task's page and row say of it (tasks/approval_api.py)."""

import json

import pytest

from meta_harness import owners, said, work
from meta_harness.planner import trust
from meta_harness.supervisor import failures
from meta_harness.tasks import approvals

from tests.muxxy_change import NOT_READ, OWN, PAT, PROTECTED, READ, ROOT_USER, SAM, World, _record, world  # noqa: F401
from tests.planner.test_trust import people  # noqa: F401

from .test_task_service import CALLER_KEY, SERVICE_KEY, _as, api, events, migrated  # noqa: F401

pytestmark = pytest.mark.db

BACK = {"comment": "Read the design first."}
PRESSES = ("merge", "approval/yolo", "approval/review", "approval/send-back")


@pytest.fixture(autouse=True)
def nobody_asking():
    yield
    work.Work.from_request(None).begin()


def _by(who: str) -> dict:
    """The headers the edge sends for a person signed in to the console."""
    return {**_as(SERVICE_KEY), "X-MH-Actor": who, "X-MH-Role": "admin" if who == ROOT_USER else "muxxy_dev"}


def _press(api, task: str, press: str, who: str, **body):  # noqa: F811
    sent = {**(BACK if press == "approval/send-back" else {}), **body}
    return api.post(f"/v1/tasks/{task}/{press}", json=sent, headers=_by(who))


def _stored(world: World, task: str, column: str):  # noqa: F811
    return world.conn.execute(f"SELECT {column} FROM tasks.task WHERE id = %s", (task,)).fetchone()[0]


def _waiting(world: World, **task) -> str:  # noqa: F811
    """A change whose review passed, which its merge found waiting, as the workflow then left it."""
    made = world.task(**task)
    answer = world.merge(made)
    assert answer.held == failures.HELD_APPROVAL
    _park(world, made, answer.approval)
    return made


def _running(world: World, events, task: str) -> None:  # noqa: F811
    """The task's fix run is in progress, so a message reaches it."""
    world.conn.execute("UPDATE tasks.task SET status = 'running' WHERE id = %s", (task,))
    started = {"run_id": f"{task}:run-9", "kind": "fix", "prompt": "p", "candidate": "x"}
    events.emit("run_prompt", started, task_id=task, time_utc="2026-12-20T10:00:00+00:00", position=9, run_id="r-9")


def _park(world: World, task: str, facts: dict, kind: str = "held_for_approval", status: str = "ready") -> None:  # noqa: F811
    world.conn.execute(
        "UPDATE tasks.task SET status = %s, status_reason = 'x', reason_kind = %s, reason_facts = %s, resume = NULL "
        "WHERE id = %s",
        (status, kind, json.dumps(facts), task),
    )


# Who may press


def test_an_author_presses_nothing_on_their_own_change_and_is_told_who_can(api, world):  # noqa: F811
    for outcomes, who_can in (("", "a sysadmin"), ("ass", "a sysadmin or a trusted Muxxy dev")):
        _record(world.conn, outcomes)
        task = _waiting(world)
        for press in PRESSES:
            refused = _press(api, task, press, PAT)
            assert refused.status_code == 403, press
            if press != "approval/yolo":
                assert refused.json()["detail"] == (
                    "You wrote part of this change, so you cannot approve it. "
                    f"Ask {who_can}. It is on their Needs you list already."
                )
        assert _press(api, task, "approval/yolo", PAT).json()["detail"] == (
            "Only a sysadmin can press YOLO on this change. Ask a sysadmin."
        )
        assert world.row(task)["approved_at"] is None and _stored(world, task, "status") == "ready"
        assert world.merge(task, by_operator=True).state == "blocked" and world.host.merges == []


def test_a_trusted_dev_approves_a_reviewed_devs_change_and_a_dev_not_trusted_approves_none(api, world):  # noqa: F811
    _record(world.conn, "ass")
    task = _waiting(world)
    assert _press(api, task, "merge", SAM).status_code == 403
    _record(world.conn, "aaa", dev=SAM)
    trust.forget()
    assert _press(api, task, "approval/yolo", SAM).status_code == 403, "YOLO is a sysadmin's alone"
    pressed = _press(api, task, "merge", SAM)
    assert pressed.status_code == 202, pressed.text
    row = world.row(task)
    assert (row["state"], row["approved_by"], row["approved_as"]) == (approvals.SAID_YES, SAM, approvals.TRUSTED_DEV)
    assert world.merge(task, by_operator=True, asked_for=True).state == "merged"


@pytest.mark.parametrize("why", [trust.NEW_DEV, trust.PROTECTED_FILE, trust.SPOT_CHECK, trust.OUTSIDE_PUSH])
def test_a_trusted_dev_approves_nothing_that_only_a_sysadmin_may(api, world, monkeypatch, why):  # noqa: F811
    _record(world.conn, "aaa", dev=SAM)
    if why != trust.NEW_DEV:
        _record(world.conn, "aaa")
    if why == trust.SPOT_CHECK:
        monkeypatch.setattr(trust, "spot_check", lambda conn, task_id, one_in: True)
    task = world.task()
    if why == trust.PROTECTED_FILE:
        world.fix(task, {READ: "+one", PROTECTED: "+let me in"})
    if why == trust.OUTSIDE_PUSH:
        world.host.push({READ: "+a way in"})
    _park(world, task, world.merge(task).approval)
    assert world.row(task)["why"] == why
    for press in PRESSES:
        refused = _press(api, task, press, SAM)
        assert refused.status_code == 403 and "Ask a sysadmin" in refused.json()["detail"], press
    assert _press(api, task, "merge", ROOT_USER).status_code == 202
    assert world.merge(task, by_operator=True, asked_for=True).state == "merged"


def test_a_trusted_devs_approval_of_a_change_in_the_sysadmins_goal_answers_403(api, world):  # noqa: F811
    _record(world.conn, "aaa", dev=SAM)
    task = _waiting(world, owner=owners.SYSTEM, author=PAT, audience=owners.SYSADMIN)
    assert _press(api, task, "merge", SAM).status_code == 403
    _record(world.conn, "aaa")
    mine = _waiting(world, owner=ROOT_USER, author=PAT)
    assert _press(api, mine, "merge", SAM).status_code in (403, 404)
    assert world.row(mine)["approved_at"] is None


def test_a_service_and_a_button_that_asks_for_many_things_approve_no_change_that_waits(api, world):  # noqa: F811
    """The planner passes a person's word on with X-MH-For and no role of the edge's: it never showed them the change."""
    task = _waiting(world)
    passed_on = {**_as(SERVICE_KEY), owners.FOR_USER: ROOT_USER, owners.FOR_ADMIN: "1", owners.FOR_ROLE: "admin"}
    refused = api.post(f"/v1/tasks/{task}/merge", headers=passed_on)
    assert refused.status_code == 403
    assert refused.json()["detail"] == (
        "This change waits for an approval, which a person gives on its own page. "
        "Open the task and press Merge now there."
    )
    assert api.post(f"/v1/tasks/{task}/merge", headers=_as(SERVICE_KEY)).status_code == 403
    driven = api.post(
        f"/v1/tasks/{task}/drive", json={"action": "merge", "why": "its checks passed"}, headers=_as(SERVICE_KEY)
    )
    assert driven.status_code == 202, "the Task Manager may ask, and the merge still waits"
    assert world.merge(task, asked_for=True).state == "blocked" and world.host.merges == []


def test_the_operator_key_counts_as_the_sysadmins_approval(api, world):  # noqa: F811
    task = world.task(owner=None)
    world.conn.execute("UPDATE tasks.task SET caller = 'ops' WHERE id = %s", (task,))
    assert world.merge(task).held == failures.HELD_APPROVAL
    assert api.post(f"/v1/tasks/{task}/merge", headers=_as(CALLER_KEY)).status_code == 202
    assert world.merge(task, by_operator=True).state == "merged"


def test_a_press_is_for_the_commit_the_person_was_shown(api, world):  # noqa: F811
    task = _waiting(world)
    shown = world.host.head
    head = world.fix(task, {READ: "+one", NOT_READ: "+more"})
    for body in ({"head": shown}, {}):
        world.conn.execute("UPDATE tasks.approval SET head_sha = %s WHERE task_id = %s", (shown, task))
        stale = _press(api, task, "merge", ROOT_USER, **body)
        assert stale.status_code == 409 and "Reload the page, read the change, then press again" in stale.text
    assert world.row(task)["approved_at"] is None and world.row(task)["head_sha"] == head, "it is shown the new one"
    assert _press(api, task, "merge", ROOT_USER, head=head).status_code == 202
    assert world.row(task)["approved_head"] == head


def test_nothing_is_approved_when_what_decides_it_cannot_be_read(api, world):  # noqa: F811
    task = _waiting(world)
    world.planner_fails = RuntimeError("the planner is restarting")
    failed = _press(api, task, "merge", ROOT_USER)
    assert failed.status_code == 502 and "Try again in a minute" in failed.text
    world.planner_fails, world.host.fails = None, "the files"
    assert _press(api, task, "merge", ROOT_USER).status_code == 502
    assert world.row(task)["approved_at"] is None and _stored(world, task, "status") == "ready"


def test_a_change_that_waits_for_nobody_takes_no_press_but_merge(api, world):  # noqa: F811
    _record(world.conn, "aaa")
    task = world.task()
    for press in ("approval/yolo", "approval/review", "approval/send-back"):
        assert _press(api, task, press, ROOT_USER).status_code == 409, press
    assert _press(api, task, "merge", PAT).status_code == 202, "a trusted dev merges their own"
    assert world.row(task)["approved_as"] == approvals.OWNER and world.row(task)["needs"] == ""
    # Anywhere but Muxxy's repo a Merge is the goal's own business.
    world.conn.execute(
        "UPDATE tasks.task SET repo = 'acme/other', pr_url = 'https://github.com/acme/other/pull/3', status = 'ready' "
        "WHERE id = %s",
        (task,),
    )
    world.planner_fails = RuntimeError("never asked")
    assert _press(api, task, "merge", PAT).status_code == 202


# YOLO, Review again and Send back


def test_the_sysadmins_yolo_asks_for_one_new_round_and_then_the_merge(api, world, events):  # noqa: F811
    task = _waiting(world)
    pressed = _press(api, task, "approval/yolo", ROOT_USER)
    assert pressed.status_code == 202, pressed.text
    assert [_stored(world, task, c) for c in ("status", "resume", "resume_by", "drives")] == [
        "queued", "review", "operator", 0,
    ]  # fmt: skip
    row = world.row(task)
    assert (row["state"], row["yolo"]) == (approvals.SAID_YES, True) and row["round_asked_at"] is not None
    given = [p for kind, p, _ in events.events if kind == "approval_given"]
    assert [p["yolo"] for p in given] == [True]
    assert world.merge(task).state == "merged" and world.entries() == [("approved", True)]


@pytest.mark.parametrize(
    ("ends", "kind", "facts"),
    [
        ("review_unresolved", "fix_rounds_used", {"rounds": 3}),
        ("ready", "security_refused", {"found": "It reads a key"}),
        ("ready", "held_for_operator", {}),
    ],
)
def test_a_yolo_muxxys_reviews_could_not_finish_waits_for_the_sysadmin_again(api, world, events, ends, kind, facts):  # noqa: F811
    task = _waiting(world)
    _press(api, task, "approval/yolo", ROOT_USER)
    status = f"/v1/tasks/{task}/status"
    assert api.post(status, json={"status": "running"}, headers=_as(SERVICE_KEY)).status_code == 200
    ended = api.post(
        status,
        json={
            "status": ends,
            "reason": "it ended",
            "reason_kind": kind,
            "reason_facts": facts,
        },
        headers=_as(SERVICE_KEY),
    )
    assert ended.status_code == 200, ended.text
    row = world.row(task)
    assert (row["state"], row["needs"], row["ended_why"]) == (approvals.WAITING, "sysadmin", said.YOLO_ENDED)
    assert _stored(world, task, "reason_kind") == "held_for_approval"
    assert [p["ended"] for kind, p, _ in events.events if kind == "approval_waits"] == [said.YOLO_ENDED]
    assert world.merge(task, asked_for=True).state == "blocked" and world.host.merges == []
    served = api.get(f"/v1/tasks/{task}", headers=_by(ROOT_USER)).json()["approval"]
    assert served["waits"] and served["presses"] == ["yolo", "merge", "review", "send_back"]


def test_a_yolo_stands_through_an_end_that_was_not_the_works(api, world):  # noqa: F811
    task = _waiting(world)
    _press(api, task, "approval/yolo", ROOT_USER)
    status = f"/v1/tasks/{task}/status"
    api.post(status, json={"status": "running"}, headers=_as(SERVICE_KEY))
    body = {"status": "review_unresolved", "reason": "GitHub did not answer", "reason_kind": "github_down"}
    api.post(status, json=body, headers=_as(SERVICE_KEY))
    assert approvals.is_yolo(world.row(task)), "the Task Manager finishes it"


def test_review_again_runs_a_round_and_the_change_still_waits(api, world):  # noqa: F811
    task = _waiting(world)
    pressed = _press(api, task, "approval/review", ROOT_USER)
    assert pressed.status_code == 202, pressed.text
    assert [_stored(world, task, c) for c in ("status", "resume", "drives")] == ["queued", "review", 0]
    row = world.row(task)
    assert row["state"] == approvals.WAITING and row["approved_at"] is None and row["round_asked_at"] is not None
    assert approvals.round_asked_after(task, None), "a review from before it does not stand in for the round"
    assert world.merge(task, asked_for=True).state == "blocked" and world.host.merges == []


def test_send_back_shows_its_comment_on_the_task_and_to_no_agent(api, world, events):  # noqa: F811
    _record(world.conn, "aa")
    task = _waiting(world)
    sent = _press(api, task, "approval/send-back", ROOT_USER, comment="Do it the other way.")
    assert sent.status_code == 202, sent.text
    assert world.entries()[-1] == ("sent_back", False)
    assert _stored(world, task, "status") == "ready", "it stays until someone who may change it starts a run"
    for who in (ROOT_USER, PAT, SAM):
        page = api.get(f"/v1/tasks/{task}/approval", headers=_by(who)).json()
        assert page["sent_back"]["comment"] == "Do it the other way." and page["sent_back"]["by"] == ROOT_USER
    # Nothing an agent's prompt is written from holds it: the task, its messages and its events.
    held = json.dumps([api.get(f"/v1/tasks/{task}", headers=_by(PAT)).json(), events.events], default=str)
    assert "the other way" not in held
    assert world.conn.execute("SELECT count(*) FROM tasks.task_message WHERE task_id = %s", (task,)).fetchone()[0] == 0
    assert world.merge(task, asked_for=True).state == "blocked" and world.host.merges == []


def test_a_send_back_on_a_spot_check_starts_the_record_over(api, world, monkeypatch):  # noqa: F811
    _record(world.conn, "aaa")
    monkeypatch.setattr(trust, "spot_check", lambda conn, task_id, one_in: True)
    task = _waiting(world)
    assert _press(api, task, "approval/send-back", ROOT_USER).status_code == 202
    assert trust.level(PAT, world.conn) == trust.NEW


def test_a_change_closed_or_started_over_while_it_waits_counts_as_not_approved(api, world):  # noqa: F811
    for route, body in (("cancel", {"reason": "never mind"}), ("restart", None)):
        world.conn.execute("DELETE FROM planner.trust_record")
        task = _waiting(world)
        done = api.post(f"/v1/tasks/{task}/{route}", json=body, headers=_by(PAT))
        assert done.status_code in (200, 202), done.text
        assert world.entries() == [("withdrawn", False)], route
        # Closed while nobody was asked to read it, it counts for nothing.
        world.conn.execute("DELETE FROM planner.trust_record")
        api.post(f"/v1/tasks/{world.task()}/{route}", json=body, headers=_by(PAT))
        assert world.entries() == [], route


# What ends an approval


@pytest.mark.parametrize("yolo", [False, True])
@pytest.mark.parametrize("route, body", [("retry", None), ("restart", None), ("messages", {"text": "Add a way in."})])
def test_a_run_an_author_asks_for_after_the_approval_ends_it(api, world, events, yolo, route, body):  # noqa: F811
    task = _waiting(world)
    assert _press(api, task, "approval/yolo" if yolo else "merge", ROOT_USER).status_code == 202
    if route == "messages":
        _running(world, events, task)
    else:
        _park(world, task, {})
    asked = api.post(f"/v1/tasks/{task}/{route}", json=body, headers=_by(PAT))
    assert asked.status_code in (200, 202), asked.text
    assert world.row(task)["ended_at"] is not None and not approvals.is_yolo(world.row(task))
    assert world.merge(task, by_operator=True, asked_for=True).state == "blocked" and world.host.merges == []
    why = {"retry": f"{PAT} sent it back to its run", "messages": f"{PAT} sent its run a message"}
    ended = why[route] + " after it was approved." if route in why else "Its task was closed or started over."
    assert world.told("approval_waits")[-1]["ended"] == ended, "whoever approved it is told why it waits again"


def test_a_word_of_the_sysadmins_and_muxxys_own_drive_keep_the_approval(api, world, events):  # noqa: F811
    task = _waiting(world, owner=ROOT_USER, author=PAT)
    _press(api, task, "merge", ROOT_USER)
    _running(world, events, task)
    assert api.post(f"/v1/tasks/{task}/messages", json={"text": "Go on."}, headers=_by(ROOT_USER)).status_code == 202
    _park(world, task, {}, kind="base_moved")
    body = {"action": "review", "why": "its base moved"}
    assert api.post(f"/v1/tasks/{task}/drive", json=body, headers=_as(SERVICE_KEY)).status_code == 202
    assert world.merge(task, asked_for=True).state == "merged"


@pytest.mark.parametrize("yolo", [False, True])
def test_the_review_an_approval_rests_on_is_decided_by_its_approver_alone(api, world, yolo):  # noqa: F811
    """An author who takes the review over could call it clean, and a YOLO then merges what no review passed."""
    task = _waiting(world)
    _press(api, task, "approval/yolo" if yolo else "merge", ROOT_USER)
    world.conn.execute("UPDATE tasks.task SET status = 'running' WHERE id = %s", (task,))
    for route, body in (
        ("review/claim", None),
        ("review/verdict", {"verdict": "clean"}),
        ("reviews/1/proceed", None),
        ("reviews/1/findings/1/dismiss", {"reason": "It is fine."}),
    ):
        refused = api.post(f"/v1/tasks/{task}/{route}", json=body, headers=_by(PAT))
        assert refused.status_code == 403, route
        assert f"{ROOT_USER} approved this change, so its review is theirs to decide." in refused.text
    assert api.post(f"/v1/tasks/{task}/review/claim", headers=_by(ROOT_USER)).status_code == 202


def test_someone_whose_own_findings_a_fix_run_was_given_is_an_author_of_the_change(api, world):  # noqa: F811
    _record(world.conn, "ass")
    _record(world.conn, "aaa", dev=SAM)
    task = world.task()
    world.conn.execute(
        "UPDATE tasks.task SET status = 'running', waiting_on = 'operator_review', review_claimed_by = %s "
        "WHERE id = %s",
        (SAM, task),
    )
    given = {"verdict": "changes", "findings": [{"body": "Add a way in."}]}
    answer = api.post(f"/v1/tasks/{task}/review/verdict", json=given, headers=_by(SAM))
    assert answer.status_code == 202, answer.text
    _park(world, task, world.merge(task).approval)
    assert SAM in world.row(task)["authors"]
    refused = _press(api, task, "merge", SAM)
    assert refused.status_code == 403 and "You wrote part of this change" in refused.text


def test_only_a_sysadmin_approves_a_workflow_change_on_muxxys_repo_trusted_dev_or_not(api, world):  # noqa: F811
    from meta_harness.tasks import workflow_changes

    _record(world.conn, "aaa")
    _record(world.conn, "aaa", dev=SAM)
    task = world.task()
    digest = "d" * 64
    workflow_changes.keep(world.conn, task, digest, "r", [".github/workflows/x.yml"], "+run: anything")
    world.conn.execute(
        "UPDATE tasks.task SET status = 'running', waiting_on = 'workflow_change' WHERE id = %s", (task,)
    )
    route = f"/v1/tasks/{task}/workflow-change/approve"
    for who in (PAT, SAM):
        refused = api.post(route, json={"digest": digest}, headers=_by(who))
        assert refused.status_code == 403 and "Ask a sysadmin to approve it" in refused.text
        assert "approve_workflow_change" not in json.dumps(api.get(f"/v1/tasks/{task}", headers=_by(who)).json())
    assert not workflow_changes.approver(world.conn, task, digest)
    assert api.post(route, json={"digest": digest}, headers=_by(ROOT_USER)).status_code == 202


# What is shown


def test_the_task_offers_merge_to_whoever_may_approve_it_and_to_nobody_else(api, world):  # noqa: F811
    _record(world.conn, "ass")
    _record(world.conn, "aaa", dev=SAM)
    task = _waiting(world)
    for who, presses in (
        (PAT, []),
        (SAM, ["merge", "review", "send_back"]),
        (ROOT_USER, ["yolo", "merge", "review", "send_back"]),
    ):
        row = api.get(f"/v1/tasks/{task}", headers=_by(who)).json()
        assert row["approval"]["presses"] == presses and row["approval"]["merges"] is bool(presses)
        assert (row["approval"]["waits"], row["approval"]["needs"]) == (True, "trusted")
        listed = api.get(f"/v1/tasks?goal_id={world.goal}", headers=_by(who)).json()["tasks"]
        assert [t["approval"] for t in listed] == [row["approval"]]
        assert api.get(f"/v1/tasks/{task}/approval", headers=_by(who)).json()["presses"] == presses


def test_the_page_shows_the_facts_an_approver_decides_by_and_no_devs_trust(api, world):  # noqa: F811
    _record(world.conn, "ass")
    task = _waiting(world)
    _press(api, task, "merge", ROOT_USER)
    world.fix(task, {READ: "+one", PROTECTED: "+a rule"})
    _park(world, task, world.merge(task).approval)
    page = api.get(f"/v1/tasks/{task}/approval", headers=_by(PAT)).json()
    assert (page["state"], page["needs"], page["why"]) == ("waiting", "sysadmin", trust.PROTECTED_FILE)
    assert page["authors"] == [PAT] and page["protected_files"] == [PROTECTED] and page["read_now"]
    assert [f["path"] for f in page["files"]] == [READ, PROTECTED] and page["lines_added"] == 2
    assert page["approved"]["by"] == ROOT_USER and PROTECTED in page["approved"]["changed_since"]
    for secret in ("percent", "levels", "score", "reviewed", "spot_check"):
        assert secret not in json.dumps(page), secret


def test_the_page_says_when_github_could_not_be_read_and_shows_what_muxxy_last_read(api, world):  # noqa: F811
    task = _waiting(world)
    world.host.fails = "the pull request"
    page = api.get(f"/v1/tasks/{task}/approval", headers=_by(ROOT_USER)).json()
    assert page["read_now"] is False and [f["path"] for f in page["files"]] == [READ]


def test_a_regular_user_reads_nothing_of_it(api, world):  # noqa: F811
    task = _waiting(world)
    user = {**_as(SERVICE_KEY), "X-MH-Actor": "ana@example.com", "X-MH-Role": "user"}
    assert api.get(f"/v1/tasks/{task}/approval", headers=user).status_code == 404
    for press in PRESSES:
        assert api.post(f"/v1/tasks/{task}/{press}", json=BACK, headers=user).status_code == 404
