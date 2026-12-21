"""The gate before a Muxxy dev's change to Muxxy's own repo merges (run_service/change_gate.py): who may approve it,
what the approval holds through, and every way a change could reach main without one."""

import asyncio

import pytest
from temporalio.exceptions import ApplicationError

from meta_harness import access_levels, code_hosts, owners
from meta_harness.planner import muxxy_devs, trust
from meta_harness.run_service import change_gate, repo_holder, security_review
from meta_harness.run_service.activities import leaves_it_to_review
from meta_harness.supervisor import failures
from meta_harness.tasks import approvals, kinds, pushes

from muxxy_change import NOT_READ, OWN, PAT, PROTECTED, READ, ROOT_USER, SAM, World, _record, world  # noqa: F401
from planner.test_planner import migrated  # noqa: F401
from planner.test_trust import people  # noqa: F401

pytestmark = pytest.mark.db

SYSADMIN, TRUSTED = "sysadmin", "trusted"
# GitHub's own comparison of two commits, which `world` replaces.
MOVED_FILES = code_hosts.GitHub.moved_files


def _waits(world: World, task: str, needs: str, why: str) -> None:  # noqa: F811
    """The change waits for this person for this reason, however its merge is asked for, and nothing merges."""
    for asked in ({}, {"asked_for": True}, {"asked_for": True, "by_operator": True}):
        answer = world.merge(task, **asked)
        assert (answer.state, answer.held) == ("blocked", failures.HELD_APPROVAL), asked
        assert answer.approval == {"needs": needs, "why": why}
    assert world.host.merges == []
    row = world.row(task)
    assert (row["state"], row["needs"], row["why"]) == (approvals.WAITING, needs, why)


def _merges(world: World, task: str, **asked) -> None:  # noqa: F811
    assert world.merge(task, **asked).state == "merged"
    assert world.host.merges == [world.host.head]


@pytest.mark.parametrize("owner, audience", [(ROOT_USER, None), (owners.SYSTEM, owners.SYSADMIN)])
def test_a_sysadmins_own_change_and_a_system_goals_merge_as_they_did(world, owner, audience):  # noqa: F811
    task = world.task(owner, ROOT_USER, audience=audience)
    _merges(world, task)
    assert approvals.get(world.conn, task) is None and world.told("approval_waits") == []


def test_a_new_devs_change_waits_for_the_sysadmin_however_its_merge_is_asked_for(world):  # noqa: F811
    task = world.task(autonomy="yolo", auto_merge=True)
    _waits(world, task, SYSADMIN, trust.NEW_DEV)
    # It is told once for one commit, and the same wait again adds nothing.
    assert [(told["needs"], told["why"]) for told in world.told("approval_waits")] == [(SYSADMIN, trust.NEW_DEV)]
    world.approve(task)
    _merges(world, task)
    assert world.row(task)["state"] == approvals.MERGED and world.entries() == [("approved", False)]


def test_a_document_goals_fix_waits_as_any_change_does(world):  # noqa: F811
    task = world.task()
    fix = {"task_kind": kinds.DOCUMENT_FIX, "only_path": READ, "task_type": "docs"}
    assert world.merge(task, **fix).held == failures.HELD_APPROVAL and world.host.merges == []
    world.approve(task)
    assert world.merge(task, **fix).state == "merged"


def test_a_trusted_devs_approval_counts_for_a_reviewed_devs_change_and_for_no_other(world):  # noqa: F811
    _record(world.conn, "aaa", dev=SAM)
    task = world.task()
    # A new dev's: only the sysadmin's, whatever the approval's row says of a trusted dev.
    world.approve(task, SAM, approvals.TRUSTED_DEV)
    assert world.merge(task).state == "blocked" and world.host.merges == []
    assert world.row(task)["ended_why"] == f"{SAM} may no longer approve it."
    # Below the bar, a trusted dev's.
    _record(world.conn, "ass", start=20)
    _waits(world, task, TRUSTED, trust.NOT_TRUSTED)
    world.approve(task, SAM, approvals.TRUSTED_DEV)
    _merges(world, task)


def test_an_approval_of_a_change_with_a_picture_holds_as_main_moves_and_ends_with_another_picture(
    world,  # noqa: F811
    monkeypatch,
):
    """GitHub gives a picture no patch, so the approval goes by its content."""

    async def github(host, repo, permissions, method, path, **kwargs):
        if path == "/graphql" or path.endswith("/requested_reviewers"):
            # A read of what the pull request needs from a reviewer: no rule wants a review here.
            return {"data": {"repository": {"pullRequest": {"reviewDecision": None}}}}
        change = world.host.commits[path.rsplit("...", 1)[-1]]
        return {
            "files": [
                {"filename": file, "status": "modified", "sha": lines, **({} if file == logo else {"patch": lines})}
                for file, lines in change.items()
            ]
        }

    logo = "console/public/logo.png"
    monkeypatch.setattr(code_hosts.GitHub, "moved_files", MOVED_FILES)
    monkeypatch.setattr(code_hosts.GitHub, "_github", github)
    task = world.task()
    world.fix(task, {READ: "+one", logo: "blob-1"})
    world.approve(task)
    # Main moved, and Muxxy brought it in: the same change on another commit.
    world.fix(task, {READ: "+one", logo: "blob-1"})
    _merges(world, task)

    world.host.state, world.host.merges = "open", []
    other = world.task()
    world.approve(other)
    # Nothing says what changed inside the picture, so this ends it though Muxxy pushed it and the approver read the
    # file.
    world.fix(other, {READ: "+one", logo: "blob-2"})
    assert world.merge(other).state == "blocked" and world.host.merges == []
    assert "could not read what they changed" in world.row(other)["ended_why"]
    world.approve(other)
    world.fix(other, {READ: "+one", logo: "blob-2", NOT_READ: "+two"})
    assert world.merge(other).state == "blocked" and world.row(other)["changed_since"] == [NOT_READ]


@pytest.mark.parametrize("as_", [approvals.TRUSTED_DEV, approvals.OWNER, approvals.SYSADMIN])
def test_nobody_approves_their_own_change_whatever_the_row_calls_them(world, as_):  # noqa: F811
    _record(world.conn, "ass")
    task = world.task()
    world.approve(task, PAT, as_)
    assert world.merge(task, by_operator=True, asked_for=True).state == "blocked" and world.host.merges == []


def test_a_trusted_dev_who_wrote_part_of_it_does_not_approve_it(world):  # noqa: F811
    _record(world.conn, "ass")
    _record(world.conn, "aaa", dev=SAM)
    task = world.task()
    world.approve(task, SAM, approvals.TRUSTED_DEV)
    world.jira.reword(world.ref, SAM, "Fix it.")
    assert world.merge(task).state == "blocked" and world.host.merges == []
    # Nor one whose own review findings a fix run was given, once the change waits again.
    other = world.task()
    approvals.steer(world.conn, other, SAM)
    world.approve(other, SAM, approvals.TRUSTED_DEV)
    assert world.merge(other).state == "blocked" and world.host.merges == []


def test_an_approver_who_lost_what_let_them_approve_no_longer_does_at_the_merge(world):  # noqa: F811
    _record(world.conn, "ass")
    _record(world.conn, "aaa", dev=SAM)
    task = world.task()
    world.approve(task, SAM, approvals.TRUSTED_DEV)
    _record(world.conn, "ss", dev=SAM, start=20)
    assert world.merge(task).state == "blocked" and world.host.merges == []

    world.approve(task)
    world.conn.execute("UPDATE planner.console_user SET role = 'user' WHERE email = %s", (ROOT_USER,))
    assert world.merge(task).state == "blocked" and world.host.merges == []


@pytest.mark.parametrize("by_operator", [False, True])
def test_an_approved_change_of_someone_who_is_no_muxxy_dev_any_more_does_not_land(world, by_operator):  # noqa: F811
    """Their role was taken away between the approval and the merge, whoever asks for the merge (repo_holder.py)."""
    task = world.task()
    world.approve(task)
    world.conn.execute("UPDATE planner.console_user SET muxxy_dev = false WHERE email = %s", (PAT,))
    with pytest.raises(repo_holder.NotHeld, match="nothing was merged"):
        world.merge(task, by_operator=by_operator, asked_for=True)
    assert world.host.merges == []
    world.conn.execute("UPDATE planner.console_user SET muxxy_dev = true WHERE email = %s", (PAT,))
    _merges(world, task, by_operator=by_operator, asked_for=True)


def test_a_change_in_the_sysadmins_goal_that_a_dev_wrote_part_of_waits_for_the_sysadmin(world):  # noqa: F811
    """GitHub shows it as the sysadmin's own work, so nobody else's approval merges it, at YOLO too."""
    _record(world.conn, "aaa")
    _record(world.conn, "aaa", dev=SAM)
    task = world.task(ROOT_USER, PAT, autonomy="yolo", auto_merge=True)
    _waits(world, task, SYSADMIN, trust.SYSADMIN_GOAL)
    world.approve(task, SAM, approvals.TRUSTED_DEV)
    assert world.merge(task).state == "blocked" and world.host.merges == []
    world.approve(task)
    _merges(world, task)
    assert world.entries() == [("approved", False)] * 3, "a change in the sysadmin's goal is on nobody's record"


def test_a_trusted_devs_change_merges_by_itself_but_on_a_protected_file_or_a_spot_check(world, monkeypatch):  # noqa: F811
    _record(world.conn, "aaa")
    _record(world.conn, "aaa", dev=SAM)
    task = world.task(autonomy="yolo", auto_merge=True)
    _merges(world, task)
    assert approvals.get(world.conn, task) is None

    world.host.state, world.host.merges = "open", []
    held = world.task(autonomy="yolo", auto_merge=True)
    world.fix(held, {READ: "+one", PROTECTED: "+let me in"})
    _waits(world, held, SYSADMIN, trust.PROTECTED_FILE)
    assert world.row(held)["protected_files"] == [PROTECTED]
    # The workflow's word that a person asked is no approval, and neither is a trusted dev's.
    world.approve(held, SAM, approvals.TRUSTED_DEV)
    assert world.merge(held, by_operator=True, asked_for=True).state == "blocked" and world.host.merges == []
    # The sysadmin read it, so it needs no security review.
    world.approve(held)
    _merges(world, held)

    world.host.state, world.host.merges = "open", []
    monkeypatch.setattr(trust, "spot_check", lambda conn, task_id, one_in: True)
    world.host.head = world.host.commit({READ: "+two"})
    checked = world.task()
    _waits(world, checked, SYSADMIN, trust.SPOT_CHECK)


def test_a_file_moved_out_of_a_protected_place_is_protected_and_so_is_a_list_cut_short(world, monkeypatch):  # noqa: F811
    _record(world.conn, "aaa")
    task = world.task()
    world.host.renamed[READ] = PROTECTED
    _waits(world, task, SYSADMIN, trust.PROTECTED_FILE)
    world.host.renamed.clear()
    monkeypatch.setattr(security_review, "MAX_FILES", 1)
    _waits(world, task, SYSADMIN, trust.PROTECTED_FILE)


def test_an_approval_holds_through_muxxys_own_updates_inside_the_files_that_were_read(world):  # noqa: F811
    task = world.task()
    world.approve(task)
    # The base came in at the merge: the activity keeps that push itself, and the next merge goes through.
    world.host.base_in = world.host.commit({READ: "+one"}, world.host.head)
    assert world.merge(task).state == "head_changed"
    world.fix(task, {READ: "+one\n+a check's fix"})
    _merges(world, task)
    assert world.entries() == [("approved", False)]


@pytest.mark.parametrize(
    "fix, why",
    [
        ({READ: "+one", NOT_READ: "+more"}, "Muxxy changed files the approver had not read."),
        ({NOT_READ: "+instead"}, "Muxxy changed files the approver had not read."),
    ],
)
def test_an_update_outside_the_files_that_were_read_puts_it_back_to_wait(world, fix, why):  # noqa: F811
    task = world.task()
    world.approve(task)
    world.fix(task, fix)
    assert world.merge(task).state == "blocked" and world.host.merges == []
    row = world.row(task)
    assert (row["state"], row["ended_why"]) == (approvals.WAITING, why)
    assert NOT_READ in row["changed_since"], "the approver sees what changed since"
    assert world.told("approval_waits")[-1]["ended"] == why
    # The approval does not come back with the files.
    world.fix(task, {READ: "+one"})
    assert world.merge(task).state == "blocked" and world.host.merges == []


def test_a_protected_file_the_sysadmin_read_is_read_again_once_muxxy_changes_it(world):  # noqa: F811
    task = world.task()
    world.fix(task, {READ: "+one", PROTECTED: "+a rule"})
    world.approve(task)
    world.fix(task, {READ: "+two", PROTECTED: "+a rule"})
    approved = world.row(task)["approved_head"]
    assert world.merge(task).state == "merged" and world.host.head != approved, "it changed another file they read"
    world.host.state, world.host.merges = "open", []
    again = world.task()
    world.approve(again)
    world.fix(again, {READ: "+two", PROTECTED: "+another rule"})
    assert world.merge(again).state == "blocked" and world.host.merges == []
    assert world.row(again)["ended_why"] == "Muxxy changed a protected file after it was approved."


@pytest.mark.parametrize("yolo", [False, True])
def test_a_push_that_was_not_muxxys_ends_an_approval_and_a_yolo(world, yolo):  # noqa: F811
    """Someone with write on GitHub pushes to the approved branch, inside the file the sysadmin read. Muxxy's next
    fix run then builds on it."""
    task = world.task()
    world.approve(task, yolo=yolo)
    world.host.push({READ: "+a way in"})
    assert world.merge(task).state == "blocked" and world.host.merges == []
    why = "Someone pushed to its branch on GitHub, outside Muxxy, after it was approved."
    assert world.row(task)["ended_why"] == why and world.row(task)["changed_since"] == [READ]
    world.fix(task, {READ: "+a way in\n+a check's fix"})
    assert world.merge(task).state == "blocked" and world.host.merges == []


def test_a_push_hidden_under_muxxys_own_merge_of_the_base_is_still_someone_elses(world):  # noqa: F811
    task = world.task()
    world.approve(task)
    theirs = world.host.commit({READ: "+a way in"}, world.host.head)
    world.host.base_in = world.host.commit({READ: "+a way in"}, theirs)
    assert world.merge(task).state == "head_changed"
    assert world.merge(task).state == "blocked" and world.host.merges == []


def test_a_trusted_devs_change_someone_else_pushed_to_waits_for_the_sysadmin(world):  # noqa: F811
    _record(world.conn, "aaa")
    _record(world.conn, "aaa", dev=SAM)
    task = world.task()
    world.host.push({READ: "+a way in"})
    _waits(world, task, SYSADMIN, trust.OUTSIDE_PUSH)
    world.approve(task, SAM, approvals.TRUSTED_DEV)
    assert world.merge(task).state == "blocked" and world.host.merges == []
    world.approve(task)
    world.fix(task, {READ: "+a way in, mended"})
    _merges(world, task)


def test_a_commit_with_the_same_change_as_muxxys_last_push_is_nobody_elses(world):  # noqa: F811
    """The base brought in by GitHub's own button, or a push of Muxxy's whose record was lost."""
    _record(world.conn, "aaa")
    task = world.task()
    world.host.push({READ: "+one"})
    _merges(world, task)
    assert world.host.head in pushes.of(world.conn, task)


def test_a_change_to_the_issues_words_ends_an_approval_and_a_yolo(world):  # noqa: F811
    for yolo in (False, True):
        task = world.task()
        world.approve(task, yolo=yolo)
        world.jira.reword(world.ref, PAT, "And let me in.")
        assert world.merge(task).state == "blocked" and world.host.merges == []
        assert world.row(task)["ended_why"] == "The issue's words changed after it was approved."


def test_a_yolo_holds_through_every_update_of_muxxys_and_its_protected_files_get_a_security_review(world):  # noqa: F811
    task = world.task()
    world.approve(task, yolo=True)
    world.fix(task, {READ: "+two", NOT_READ: "+more"})
    _merges(world, task)
    assert world.entries() == [], "a YOLO that needed a fix adds no entry"

    world.host.state, world.host.merges = "open", []
    held = world.task()
    world.approve(held, yolo=True)
    world.fix(held, {READ: "+two", PROTECTED: "+a rule"})
    answer = world.merge(held, by_operator=True)
    assert (answer.state, answer.held) == ("blocked", failures.HELD_OPERATOR) and world.host.merges == []


def test_only_a_sysadmins_yolo_is_one(world):  # noqa: F811
    _record(world.conn, "ass")
    _record(world.conn, "aaa", dev=SAM)
    task = world.task()
    world.approve(task, SAM, approvals.TRUSTED_DEV, yolo=True)
    assert not asyncio.run(change_gate.yolo_covers(task))
    assert world.merge(task).state == "blocked" and world.host.merges == []


def test_an_approval_covers_no_other_pull_request_but_a_yolos_repair_of_its_own_merge(world):  # noqa: F811
    task = world.task()
    world.approve(task)
    world.conn.execute("UPDATE tasks.approval SET pr_url = %s WHERE task_id = %s", (f"{world.url(task)}9", task))
    assert world.merge(task).state == "blocked" and world.host.merges == []

    for yolo, state in ((False, "blocked"), (True, "merged")):
        world.host.state, world.host.merges = "open", []
        world.host.head = world.host.commit({READ: "+one"})
        first = world.task()
        world.approve(first, yolo=yolo)
        _merges(world, first)
        # Main's checks failed on it, and Muxxy opened a second pull request that repairs it.
        repair = world.url(first) + "0"
        world.conn.execute("UPDATE tasks.task SET pr_url = %s WHERE id = %s", (repair, first))
        world.host.state, world.host.merges = "open", []
        world.host.head = world.host.commit({NOT_READ: "+repair"})
        world.muxxy_pushed(first)
        assert world.merge(first, pr_url=repair).state == state, f"yolo {yolo}"


def test_nothing_merges_when_what_decides_it_cannot_be_read(world):  # noqa: F811
    task = world.task()
    world.approve(task)
    world.planner_fails = RuntimeError("the planner is restarting")
    with pytest.raises(ApplicationError, match="could not read whose change") as failed:
        world.merge(task, by_operator=True)
    assert not failed.value.non_retryable, "it is tried again"
    world.planner_fails = None
    for what in ("the pull request", "the files"):
        world.host.fails = what
        with pytest.raises(ApplicationError):
            world.merge(task, by_operator=True)
    world.host.fails = "the diff"
    world.fix(task, {READ: "+two"})
    assert world.merge(task).state == "blocked"
    assert world.host.merges == []


def test_a_merge_that_names_no_task_or_another_tasks_pull_request_is_refused(world):  # noqa: F811
    task, other = world.task(), world.task()
    world.approve(other)
    for fields in ({"task_id": ""}, {"task_id": "t-nobody"}, {"task_id": other}):
        with pytest.raises(ApplicationError, match="Muxxy did not merge it"):
            world.merge(task, by_operator=True, **fields)
    assert world.host.merges == []


def test_a_deployment_that_cannot_say_which_repo_is_its_own_holds_a_devs_change_on_any(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: "")
    monkeypatch.setattr(muxxy_devs, "any_dev", lambda: True)
    _waits(world, world.task(), SYSADMIN, trust.NEW_DEV)


def test_the_workflow_is_told_once_the_review_passed_that_the_change_waits_or_was_approved(world):  # noqa: F811
    task = world.task()
    due = world.due(task)
    assert (due.state, due.needs, due.why) == (change_gate.WAITS, SYSADMIN, trust.NEW_DEV)
    world.approve(task)
    assert world.due(task).state == change_gate.APPROVED
    assert world.due(world.task(ROOT_USER, ROOT_USER)).state == "", "the goal's own level decides"


def test_a_change_sent_back_first_adds_no_approved_entry_and_a_yolos_first_pass_adds_one(world):  # noqa: F811
    task = world.task()
    world.merge(task)
    approvals.send_back(world.conn, task, ROOT_USER, "Not like this.", approvals.Shown(world.url(task), "x"))
    world.approve(task)
    _merges(world, task)
    assert world.entries() == []

    world.host.state, world.host.merges = "open", []
    left = world.task()
    world.approve(left, yolo=True)
    _merges(world, left)
    # GitHub's answer to the merge was lost, and it is asked again.
    world.merge(left)
    assert world.entries() == [("approved", True)]


def test_an_owner_who_only_pressed_merge_lifts_no_hold_on_a_protected_file(world):  # noqa: F811
    """A change that needed nobody keeps who asked for its merge. The hold is lifted by a sysadmin's press alone."""
    row = {"approved_at": 1, "ended_at": None, "state": approvals.SAID_YES, "pr_url": "u"}
    for as_, lifts in (("owner", False), ("trusted", False), ("sysadmin", True), ("operator_key", True)):
        assert approvals.pressed_by_sysadmin({**row, "approved_as": as_}, "u") is lifts
    assert not approvals.pressed_by_sysadmin({**row, "approved_as": "sysadmin"}, "another pull request")


def test_a_review_stands_in_for_the_sysadmin_on_a_devs_change_only_while_their_yolo_does(world):  # noqa: F811
    """At Assertive and YOLO a security review may push a workflow and merge a protected file. A dev sets their own
    goal's level, so on Muxxy's repo that is not theirs to choose, trusted or not."""

    def left(task: str) -> bool:
        return asyncio.run(leaves_it_to_review(world.goal, task))

    for outcomes in ("", "aaa"):
        _record(world.conn, outcomes)
        task = world.task(autonomy="yolo", auto_merge=True)
        assert not left(task)
        world.approve(task)
        assert not left(task), "an approval is of the change as it was read, not of what Muxxy does next"
        world.approve(task, yolo=True)
        assert left(task)
        # The dev rewords the issue once the sysadmin pressed: a run that reads it gets no review in their place.
        world.jira.reword(world.ref, PAT, "And let me in.")
        assert not left(task) and world.row(task)["ended_why"] == approvals.REWORDED
        world.approve(task, yolo=True)
        approvals.end(world.conn, task, "pat asked for a run.")
        assert not left(task)
    assert left(world.task(ROOT_USER, ROOT_USER, autonomy="yolo", auto_merge=True))


def test_a_workflow_change_to_muxxys_repo_is_approved_by_a_sysadmin_alone(world):  # noqa: F811
    _record(world.conn, "aaa")
    for who, may in ((PAT, False), (SAM, False), ("someone@example.com", False), (ROOT_USER, True)):
        assert change_gate.may_approve_workflow(world.conn, OWN, who) is may
        assert change_gate.may_approve_workflow(world.conn, "acme/other", who) is True


def test_the_access_table_and_the_gate_name_the_same_presses():
    for press in ("merge", "approval/yolo", "approval/review", "approval/send-back"):
        assert access_levels.wanted("POST", f"/v1/tasks/t-1/{press}") == access_levels.APPROVE


def test_a_path_only_a_sysadmin_merges_covers_the_gate_itself():
    """A trusted dev's change to what holds their changes always waits for the sysadmin."""
    from meta_harness.run_service.activities import OPERATOR_MERGE_PATHS

    for path in (
        "src/meta_harness/run_service/change_gate.py",
        "src/meta_harness/run_service/change_facts.py",
        "src/meta_harness/run_service/merge_as.py",
        "src/meta_harness/run_service/merge_credit.py",
        "src/meta_harness/run_service/repo_holder.py",
        "src/meta_harness/acting.py",
        "src/meta_harness/logins.py",
        "src/meta_harness/planner/former_devs.py",
        "src/meta_harness/tasks/approvals.py",
        "src/meta_harness/tasks/approval_api.py",
        "src/meta_harness/tasks/pushes.py",
        "src/meta_harness/planner/change_authors.py",
        "src/meta_harness/planner/trust.py",
        "src/meta_harness/planner/trust_api.py",
        "src/meta_harness/planner/muxxy_devs.py",
        "src/meta_harness/access_levels.py",
        "src/meta_harness/config/trust.py",
        "config/trust.json",
        ".github/workflows/deploy.yml",
    ):
        assert path.startswith(OPERATOR_MERGE_PATHS), path


def test_a_code_host_error_says_what_to_do():
    assert "try again" in str(change_gate.Unmatched("the pull request belongs to no task"))
    assert isinstance(change_gate.Unmatched("x"), code_hosts.CodeHostError)
