"""Who a change to Muxxy's own repo that waits for an approval asks: each person who may give it, and nobody else. Its
author sees that it waits for someone else. The rows are the Task API's own, as each reader is served them."""

import pytest

from meta_harness import access_levels
from meta_harness.planner import actions, goal_standing, needs, store
from meta_harness.supervisor import failures, rules, standing
from meta_harness.work import Work

from muxxy_change import PAT, PROTECTED, ROOT_USER, SAM, World, _record, world  # noqa: F401
from planner.test_trust import people  # noqa: F401

from .test_approval_api import _by, _park, _press, _waiting, nobody_asking  # noqa: F401
from .test_task_service import api, events, migrated  # noqa: F401

pytestmark = pytest.mark.db

DEV = access_levels.MUXXY_DEV
WHO = {PAT: Work.as_user(PAT, DEV), SAM: Work.as_user(SAM, DEV), ROOT_USER: Work.as_user(ROOT_USER, admin=True)}


def _asked(api, world: World, task: str, who: str) -> tuple[list[dict], dict]:  # noqa: F811
    """What this person's Needs you lists of the goal, and the goal's own line, from the rows they are served."""
    row = api.get(f"/v1/tasks/{task}", headers=_by(who)).json()
    goal = {**store.get(world.conn, world.goal), "acts_as": None}
    link = {"ref": row["external_ref"], "task_id": task, "state": "open", "title": "Fix it"}
    with WHO[who].run():
        found = needs.for_reader(goal, actions.for_goal(goal, [link], [row]), [row])
        return found, goal_standing.of("active", [row], lambda: found)


def _seen(world: World, task: str) -> None:  # noqa: F811
    """The Task Manager's pass looked at the task and recorded what it decided."""
    facts = {"needs": "sysadmin", "why": "new_dev"}
    decision = rules.decide(
        rules.Facts("ready", pull="open", goal="active", held=failures.HELD_APPROVAL, approval=facts)
    )
    assert decision.owner == "operator"
    standing.save(world.conn, task, decision)


def test_each_person_who_may_approve_it_is_asked_and_its_author_is_told_it_waits_for_someone_else(api, world):  # noqa: F811
    _record(world.conn, "ass")
    _record(world.conn, "aaa", dev=SAM)
    task = _waiting(world)
    number = world.url(task).rsplit("/", 1)[1]
    # Before the Task Manager's next pass and after it.
    assert [need["action"] for need in _asked(api, world, task, SAM)[0]] == ["approve_change"]
    _seen(world, task)
    for who in (SAM, ROOT_USER):
        found, line = _asked(api, world, task, who)
        assert [need["action"] for need in found] == ["approve_change"], who
        assert found[0]["asks"] == "Approve the change" and found[0]["task_id"] == task
        assert found[0]["what"].endswith(
            f"#{number} waits for a sysadmin or a trusted Muxxy dev to approve it. "
            "Another person reads its author's changes before they merge."
        )
        assert line["state"] == "needs_you"
    found, line = _asked(api, world, task, PAT)
    assert found == [], "an author is asked for nothing on a change only someone else may approve"
    assert (line["state"], line["reason"]) == ("moving", "1 pull request waits for someone else's approval")


def test_a_trusted_dev_is_not_asked_for_what_only_a_sysadmin_may_approve(api, world):  # noqa: F811
    _record(world.conn, "ass")
    _record(world.conn, "aaa", dev=SAM)
    world.host.push({PROTECTED: "+one"})
    task = _waiting(world)
    assert _asked(api, world, task, SAM)[0] == [] and _asked(api, world, task, PAT)[0] == []
    assert [need["action"] for need in _asked(api, world, task, ROOT_USER)[0]] == ["approve_change"]


def test_a_change_sent_back_is_its_owners_and_asks_no_approver(api, world):  # noqa: F811
    task = _waiting(world)
    assert _press(api, task, "approval/send-back", ROOT_USER).status_code == 202
    found, _ = _asked(api, world, task, PAT)
    assert [(need["action"], need["asks"]) for need in found] == [("change_sent_back", "Read why it was sent back")]
    assert "was sent back. The comment on the task's page says why." in found[0]["what"]
    assert _asked(api, world, task, ROOT_USER)[0] == []


def test_an_approved_change_asks_nobody_to_approve_it_again(api, world):  # noqa: F811
    task = _waiting(world)
    assert _press(api, task, "merge", ROOT_USER).status_code == 202
    _park(world, task, {"needs": "sysadmin", "why": "new_dev"}, kind="merge_refused_by_github")
    row = api.get(f"/v1/tasks/{task}", headers=_by(ROOT_USER)).json()
    assert row["approval"]["waits"] is False


def test_no_need_away_from_the_page_merges_a_change_that_a_merge_would_approve(api, world):  # noqa: F811
    """The review of a change to Muxxy's own repo is unsettled, and the change has not waited yet: a merge as it is would
    approve it unread. A change that needs nobody's approval, and one on any other repo, are merged as before."""
    task = world.task()
    world.conn.execute("UPDATE tasks.task SET status = 'review_unresolved' WHERE id = %s", (task,))
    for who in (ROOT_USER, PAT):
        assert actions.for_approver("settle_review", _row(api, task, who)) == "open_task", who
    for approval in (None, {"waits": False, "sent_back": False, "needs": "", "merges": True}):
        assert actions.for_approver("settle_review", {"approval": approval}) == "settle_review"


def _row(api, task: str, who: str) -> dict:  # noqa: F811
    """The task's row as this person is served it."""
    return api.get(f"/v1/tasks/{task}", headers=_by(who)).json()


def test_the_task_managers_record_offers_the_merge_to_its_approver_and_not_to_its_author(api, world):  # noqa: F811
    task = _waiting(world)
    _seen(world, task)
    his = api.get(f"/v1/tasks/{task}", headers=_by(PAT)).json()["standing"]
    hers = api.get(f"/v1/tasks/{task}", headers=_by(ROOT_USER)).json()["standing"]
    assert "merge" not in his["moves"] and "merge" not in his["labels"] and his["recommended"] != "merge"
    assert "open_pull_request" in his["moves"], "he keeps the rest"
    assert hers["moves"][0] == "merge" and hers["recommended"] == "merge"
    # Needs you says the same once the Task Manager has looked.
    assert _asked(api, world, task, PAT)[0] == []
    assert [need["action"] for need in _asked(api, world, task, ROOT_USER)[0]] == ["approve_change"]
