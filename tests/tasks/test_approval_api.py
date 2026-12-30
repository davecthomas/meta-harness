"""The presses on a change to Muxxy's own repo that waits for a person, who may make each, what ends an approval, and
what the task's page and row say of it (tasks/approval_api.py)."""

import asyncio
import json

import pytest

from meta_harness import code_hosts, db, owners, said, work
from meta_harness.config import trust as trust_settings
from meta_harness.outbound import credentials
from meta_harness.planner import muxxy_devs, trust
from meta_harness.run_service import change_gate, security_review
from meta_harness.supervisor import failures
from meta_harness.tasks import approval_api, approvals, refreshing

from muxxy_change import NOT_READ, OWN, PAT, PROTECTED, READ, ROOT_USER, SAM, World, _record, world  # noqa: F401
from planner.test_trust import people  # noqa: F401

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


@pytest.mark.parametrize(
    "author, shown",
    [
        ("github:x#42", "x on GitHub"),
        ("github:x", "x on GitHub"),
        (muxxy_devs.UNNAMED, "Someone Muxxy cannot name"),
        (PAT, PAT),
    ],
)
def test_a_page_names_an_author_by_their_login_and_never_by_a_number(author, shown):
    assert approval_api.shown_author(author) == shown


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


@pytest.mark.parametrize("press", PRESSES)
def test_a_change_muxxy_has_not_read_offers_no_press_and_no_press_approves_it_unnamed(api, world, press):  # noqa: F811
    """Its merge has not found it waiting yet, so Muxxy keeps no commit of it, and GitHub does not answer: the page has
    nothing to show, and a press from it must not approve whatever the pull request holds by then."""
    task = world.task()
    world.host.fails = "the pull request"
    page = api.get(f"/v1/tasks/{task}/approval", headers=_by(ROOT_USER)).json()
    assert (page["head_sha"], page["read_now"], page["needs"], page["presses"]) == ("", False, "sysadmin", [])
    world.host.fails = None
    unnamed = _press(api, task, press, ROOT_USER)
    assert unnamed.status_code == 409 and unnamed.json()["detail"] == (
        "Muxxy could not tell which commit you read. Reload the page, read the change, then press again"
    )
    assert approvals.get(world.conn, task) is None and _stored(world, task, "status") == "ready"
    page = api.get(f"/v1/tasks/{task}/approval", headers=_by(ROOT_USER)).json()
    assert page["head_sha"] == world.host.head and page["presses"] == ["yolo", "merge", "review", "send_back"]
    assert _press(api, task, press, ROOT_USER, head=page["head_sha"]).status_code == 202


def test_a_press_that_names_no_commit_on_an_approved_change_is_for_the_one_that_was_shown(api, world):  # noqa: F811
    task = _waiting(world)
    assert _press(api, task, "merge", ROOT_USER).status_code == 202
    _park(world, task, {}, kind="merge_refused_by_github")
    shown = world.host.head
    world.host.push({READ: "+a way in"})
    refused = _press(api, task, "merge", ROOT_USER)
    assert refused.status_code == 409 and "got a new commit after this page loaded" in refused.text
    assert world.row(task)["approved_head"] == shown and _stored(world, task, "status") == "ready"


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


# A spot check, which nobody is told of before the change waits


def _drawn(monkeypatch, drawn: bool) -> None:
    monkeypatch.setattr(trust, "spot_check", lambda conn, task_id, one_in: drawn)


def _told(api, task: str, headers: dict) -> str:  # noqa: F811
    """Everything this reader is served of the task: its row, the list with it, and what its page shows."""
    reads = (f"/v1/tasks/{task}", f"/v1/tasks?ids={task}", f"/v1/tasks/{task}/approval")
    return json.dumps([api.get(path, headers=headers).json() for path in reads], sort_keys=True)


@pytest.mark.parametrize("status", ["ready", "review_unresolved", "running"])
def test_a_spot_check_shows_to_nobody_but_a_sysadmin_before_the_change_waits(api, world, monkeypatch, status):  # noqa: F811
    """An author who saw it could close the change for nothing, and have another drawn for a new one."""
    _record(world.conn, "aaa")
    _record(world.conn, "aaa", dev=SAM)
    task = world.task()
    world.conn.execute("UPDATE tasks.task SET status = %s WHERE id = %s", (status, task))
    readers = {PAT: _by(PAT), SAM: _by(SAM), "a service": _as(SERVICE_KEY)}
    _drawn(monkeypatch, False)
    before = {who: _told(api, task, headers) for who, headers in readers.items()}
    _drawn(monkeypatch, True)
    assert {who: _told(api, task, headers) for who, headers in readers.items()} == before
    assert "spot_check" not in json.dumps(before) and "spot_check" in _told(api, task, _by(ROOT_USER))


def test_before_a_devs_change_waits_only_who_may_approve_it_is_told_why_it_will(api, world):  # noqa: F811
    _record(world.conn, "ass")
    _record(world.conn, "aaa", dev=SAM)
    task = world.task()
    for who, needs, why in (
        (PAT, "", ""),
        (SAM, "trusted", trust.NOT_TRUSTED),
        (ROOT_USER, "trusted", trust.NOT_TRUSTED),
    ):
        row = api.get(f"/v1/tasks/{task}", headers=_by(who)).json()["approval"]
        page = api.get(f"/v1/tasks/{task}/approval", headers=_by(who)).json()
        assert [(told["needs"], told["why"]) for told in (row, page)] == [(needs, why)] * 2, who
        assert row["merges"] is (who != PAT), "its author is offered no Merge all the same"
    refused = _press(api, task, "merge", PAT)
    assert refused.status_code == 403 and "It goes on their Needs you list once its review passes." in refused.text
    _park(world, task, world.merge(task).approval)
    assert json.loads(_told(api, task, _by(PAT)))[0]["approval"]["why"] == trust.NOT_TRUSTED, "it waits, and says why"


def test_an_author_who_asks_for_the_merge_of_a_spot_check_learns_of_it_as_it_waits(api, world, events, monkeypatch):  # noqa: F811
    _record(world.conn, "aaa")
    answers = {}
    for drawn in (False, True):
        _drawn(monkeypatch, drawn)
        task = world.task()
        others = ("approval/yolo", "approval/review", "approval/send-back")
        answers[drawn] = [(a.status_code, a.text) for a in (_press(api, task, press, PAT) for press in others)]
        assert _press(api, task, "merge", PAT).status_code == 202
        row = world.row(task)
        assert (row["needs"], row["why"], row["approved_as"]) == ("", "", approvals.OWNER)
    assert answers[True] == answers[False]
    assert "approval_given" not in [kind for kind, _, _ in events.events]
    # The merge's own gate takes the press for no approval, and the change waits.
    held = world.merge(task, by_operator=True, asked_for=True)
    assert held.held == failures.HELD_APPROVAL and world.host.merges == []
    assert world.row(task)["ended_why"] == f"{PAT} asked for the merge, and someone else has to approve it first."
    _park(world, task, held.approval)
    assert "spot_check" in _told(api, task, _by(PAT))
    assert api.post(f"/v1/tasks/{task}/cancel", json={"reason": "no"}, headers=_by(PAT)).status_code == 200
    assert world.entries()[-1] == ("withdrawn", False), "closing it now counts"


def test_a_sysadmins_press_before_the_change_waits_puts_it_to_wait_first(api, world, monkeypatch):  # noqa: F811
    """The press tells its author that a person decides on it, so closing it from then on counts."""
    _record(world.conn, "aaa")
    _drawn(monkeypatch, True)
    task = world.task()
    assert _press(api, task, "approval/review", ROOT_USER, head=world.host.head).status_code == 202
    row = world.row(task)
    assert (row["state"], row["why"]) == (approvals.WAITING, trust.SPOT_CHECK) and row["waits_since"] is not None
    _park(world, task, {})
    assert api.post(f"/v1/tasks/{task}/cancel", json={"reason": "no"}, headers=_by(PAT)).status_code == 200
    assert world.entries()[-1] == ("withdrawn", False)


def test_a_new_pull_request_of_a_task_is_a_change_that_has_not_waited(api, world, monkeypatch):  # noqa: F811
    _record(world.conn, "aaa")
    _drawn(monkeypatch, True)
    task = _waiting(world)
    assert "spot_check" in _told(api, task, _by(PAT))
    other = f"https://github.com/{OWN}/pull/99"
    world.conn.execute("UPDATE tasks.task SET pr_url = %s, reason_facts = NULL WHERE id = %s", (other, task))
    assert "spot_check" not in _told(api, task, _by(PAT))
    # Its author's own press keeps what they were shown of it, and still tells nothing.
    assert _press(api, task, "merge", PAT).status_code == 202 and world.row(task)["pr_url"] == other
    assert "spot_check" not in _told(api, task, _by(PAT))


def test_trust_numbers_that_cannot_be_used_hold_one_change_and_leave_every_list_answering(api, world, monkeypatch):  # noqa: F811
    _record(world.conn, "aaa")
    _record(world.conn, "aaa", dev=SAM)
    devs, waits = world.task(), _waiting(world, author=SAM, owner=ROOT_USER)
    mine = world.task(ROOT_USER, ROOT_USER)

    def numbers() -> trust_settings.Numbers:
        raise trust_settings.BadNumbers("the trust settings cannot be used. Fix them under Configuration, Trust")

    monkeypatch.setattr(trust_settings, "numbers", numbers)
    trust.forget()
    for who in (PAT, SAM, ROOT_USER):
        listed = api.get(f"/v1/tasks?ids={devs},{waits},{mine}", headers=_by(who))
        assert listed.status_code == 200, listed.text
        rows = {row["id"]: row["approval"] for row in listed.json()["tasks"]}
        assert (rows[devs]["waits"], rows[devs]["needs"], rows[devs]["why"]) == (True, "sysadmin", "")
        assert rows[devs]["merges"] is (who == ROOT_USER)
        assert api.get(f"/v1/tasks/{devs}/approval", headers=_by(who)).json()["needs"] == "sysadmin"
    assert rows[mine]["waits"] is False, "the sysadmin's own waits for nobody's level"
    assert said.approval_waits(rows[devs], "#7") == "#7 waits for a sysadmin to approve it."
    # Nothing merges until they are fixed, and the press says where.
    refused = _press(api, devs, "merge", ROOT_USER)
    assert refused.status_code in (409, 502) and world.row(waits)["approved_at"] is None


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


def test_a_change_sent_back_keeps_the_commit_and_the_files_its_approver_read(api, world):  # noqa: F811
    """A fix run pushed after the change began to wait, and the page the approver sent it back from showed that push.
    While GitHub does not answer, the page shows the change as Muxxy last kept it."""
    task = _waiting(world)
    head = world.fix(task, {READ: "+one", PROTECTED: "+more"})
    assert _press(api, task, "approval/send-back", ROOT_USER, head=head).status_code == 202

    world.host.fails = "the pull request"
    page = api.get(f"/v1/tasks/{task}/approval", headers=_by(PAT)).json()

    assert (page["read_now"], page["sent_back"]["by"], page["head_sha"]) == (False, ROOT_USER, head)
    assert [file["path"] for file in page["files"]] == [READ, PROTECTED]
    assert page["protected_files"] == [PROTECTED]


def _during_its_read(monkeypatch, press) -> None:
    """Makes this happen while the next press reads GitHub, between its checks and what it saves."""
    read, left = approval_api._read, [press]

    async def reading(task_id: str, pr_url: str):
        change = await read(task_id, pr_url)
        if left:
            await asyncio.to_thread(left.pop())
        return change

    monkeypatch.setattr(approval_api, "_read", reading)


@pytest.mark.parametrize("landed", ["merge", "approval/yolo", "approval/send-back", "retry"])
def test_a_send_back_does_not_undo_a_press_that_landed_while_it_read_github(api, world, monkeypatch, landed):  # noqa: F811
    _record(world.conn, "a")
    task = _waiting(world)
    who, body = (PAT, {}) if landed == "retry" else (ROOT_USER, {"comment": "First."} if "back" in landed else {})
    _during_its_read(monkeypatch, lambda: _press(api, task, landed, who, **body))
    late = _press(api, task, "approval/send-back", ROOT_USER, comment="Second.")
    assert late.status_code == 409 and "does not wait for an approval any more. Reload the page" in late.text
    row = world.row(task)
    if landed == "approval/send-back":
        assert (row["state"], row["sent_back_comment"]) == (approvals.SENT_BACK, "First.")
        assert world.entries() == [("approved", False), ("sent_back", False)]
        return
    assert row["sent_back_at"] is None and world.entries() == [("approved", False)]
    assert _stored(world, task, "status") == "queued", "the press that landed goes on"
    if landed != "retry":
        assert row["state"] == approvals.SAID_YES
        assert world.merge(task, by_operator=True, asked_for=True).state == "merged"


def test_an_approved_change_that_is_parked_again_is_not_sent_back(api, world):  # noqa: F811
    task = _waiting(world)
    assert _press(api, task, "merge", ROOT_USER).status_code == 202
    _park(world, task, {}, kind="merge_refused_by_github")
    offered = api.get(f"/v1/tasks/{task}", headers=_by(ROOT_USER)).json()["approval"]["presses"]
    assert offered == ["yolo", "merge", "review"]
    assert api.get(f"/v1/tasks/{task}/approval", headers=_by(ROOT_USER)).json()["presses"] == offered
    assert _press(api, task, "approval/send-back", ROOT_USER).status_code == 409
    assert world.row(task)["state"] == approvals.SAID_YES


@pytest.mark.parametrize("press", PRESSES)
def test_every_press_takes_the_tasks_row_before_its_approvals(api, world, monkeypatch, press):  # noqa: F811
    """Two presses at once that took them in opposite orders would each wait for the other."""
    task = _waiting(world)
    taken: list[bool] = []
    locked = approvals._locked

    def spy(conn, task_id: str):
        free = world.conn.execute("SELECT 1 FROM tasks.task WHERE id = %s FOR UPDATE SKIP LOCKED", (task,)).fetchone()
        taken.append(free is None)
        return locked(conn, task_id)

    monkeypatch.setattr(approvals, "_locked", spy)
    assert _press(api, task, press, ROOT_USER).status_code == 202
    assert taken and all(taken)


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


def test_a_change_closed_because_its_owners_role_ended_counts_for_nothing(api, world):  # noqa: F811
    """Someone added back is New, with none of what they left waiting held against them."""
    _record(world.conn, "ass")
    task = _waiting(world)
    world.conn.execute("UPDATE planner.console_user SET muxxy_dev = false WHERE email = %s", (PAT,))
    trust.start_over(world.conn, PAT, ROOT_USER)
    done = api.post(f"/v1/tasks/{task}/cancel", json={"reason": "its owner left"}, headers=_as(SERVICE_KEY))
    assert done.status_code in (200, 202), done.text
    assert world.entries()[-1] == ("started_over", False)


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


def test_the_page_shows_a_security_reviews_own_words_with_credentials_redacted(monkeypatch):
    monkeypatch.setattr(credentials, "enabled", lambda: True)
    token = "ghp_" + "a1B2" * 9
    finding = {"path": "deploy.yml", "line": 12, "body": f"It prints {token}. The log is public."}
    refused = {"subject": "pull:x", "passed": False, "summary": f"Prints {token}.", "findings": [finding]}

    shown = security_review.for_page([refused], None)

    assert shown is not None and shown["summary"] == "Prints [redacted]."
    assert shown["findings"] == [{**finding, "body": "It prints [redacted]. The log is public."}]


def test_the_page_says_whether_the_security_review_read_the_change_as_it_is_now(api, world):  # noqa: F811
    task = _waiting(world)

    def judged(passed: bool, subject: str = "") -> None:
        files = asyncio.run(world.host.pull_request_files(OWN, 1))
        verdict = security_review.Verdict(passed, "It read it.", reviewer="x")
        security_review.keep(world.conn, task, subject or security_review.pull_subject(files), verdict)

    def shown() -> tuple | None:
        found = api.get(f"/v1/tasks/{task}/approval", headers=_by(ROOT_USER)).json()["security_review"]
        return found and (found["passed"], found["current"])

    assert shown() is None
    judged(True, subject="0f3a")
    assert shown() == (True, None), "it read a workflow change before the push, which nothing here compares"
    judged(True)
    assert shown() == (True, True)
    world.fix(task, {READ: "+one", PROTECTED: "+let me in"})
    assert shown() == (True, False), "what it passed is not what would merge"
    judged(False)
    assert shown() == (False, True)
    # A fix that takes the change back to what the first review read has that review's word, not the newest one.
    world.fix(task, {READ: "+one"})
    assert shown() == (True, True)
    world.host.fails = "the pull request"
    assert shown() == (False, None), "GitHub did not answer, so nothing says which change this is"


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


@pytest.mark.parametrize("press", ["merge", "approval/yolo", "approval/review"])
def test_no_other_system_is_asked_while_the_changes_task_is_locked(api, world, monkeypatch, press):  # noqa: F811
    """A press reads GitHub, the planner and the task's issue, each before it takes the task's row."""
    task = _waiting(world)
    asked = []

    def free(name, answers):
        def read(*args, **kwargs):
            with db.connect(autocommit=True) as conn:
                conn.execute("SELECT 1 FROM tasks.task WHERE id = %s FOR UPDATE NOWAIT", (task,))
            asked.append(name)
            return answers(*args, **kwargs)

        return read

    monkeypatch.setattr(
        code_hosts.GitHub, "read_pull_request", staticmethod(free("GitHub", world.host.read_pull_request))
    )
    monkeypatch.setattr(change_gate, "ask_standing", free("the planner", change_gate.ask_standing))
    monkeypatch.setattr(refreshing, "ask", free("the issue", refreshing.ask))
    assert _press(api, task, press, ROOT_USER).status_code == 202
    assert set(asked) == {"GitHub", "the planner"} | (set() if press == "merge" else {"the issue"})


@pytest.mark.parametrize("press", ["merge", "approval/yolo", "approval/review"])
def test_a_press_on_a_change_whose_task_was_started_meanwhile_starts_no_second_run(api, world, monkeypatch, press):  # noqa: F811
    """GitHub is read between the press and its lock, and the task starts and parks again in that time."""
    task = _waiting(world)
    read = world.host.read_pull_request
    started = []

    async def slow(*args):
        if not started:
            started.append(task)
            await asyncio.to_thread(_press, api, task, "approval/review", ROOT_USER)
            await asyncio.to_thread(_park, world, task, {})
        return await read(*args)

    monkeypatch.setattr(code_hosts.GitHub, "read_pull_request", staticmethod(slow))
    refused = _press(api, task, press, ROOT_USER)
    assert refused.status_code == 409 and "next" in refused.json(), refused.text
    assert (_stored(world, task, "status"), _stored(world, task, "retries")) == ("ready", 1)


APPROVAL_ROUTES = {
    ("GET", "/v1/tasks/{task_id}/approval"),
    ("POST", "/v1/tasks/{task_id}/approval/review"),
    ("POST", "/v1/tasks/{task_id}/approval/send-back"),
    ("POST", "/v1/tasks/{task_id}/approval/yolo"),
}


def test_each_approval_route_says_what_it_does_and_none_that_changes_runs_at_once(api):  # noqa: F811
    from meta_harness import spoken

    routes = {
        (method, one.path): spoken._entry_of(one)
        for one in spoken.api_routes(api.app)
        for method in (one.methods or set()) - {"HEAD", "OPTIONS"}
        if (method, one.path) in APPROVAL_ROUTES
    }
    assert set(routes) == APPROVAL_ROUTES
    for (method, _), entry in routes.items():
        assert isinstance(entry, spoken.Spoken | spoken.Unspoken)
        if method != "GET" and isinstance(entry, spoken.Spoken):
            assert not entry.at_once
