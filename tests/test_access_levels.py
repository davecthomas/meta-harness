"""The one table of each role's level for each area (access_levels.py), and the three questions that ask it of a goal
(owners.may_read, may_approve, may_change). None of these reads the database."""

import pytest

from meta_harness import access_levels, auth, owners
from meta_harness.access_levels import ADMIN, APPROVE, CHANGE, MUXXY_DEV, NONE, READ, USER
from meta_harness.planner import store
from meta_harness.work import Work

ANA, BO = "ana@example.com", "bo@example.com"
# On a repo that is not Muxxy's own, so no goal here is the team's and nothing reads the database for it.
REPOS = ["acme/widgets"]
SYSTEMS = {"id": "g-sys", "owner": owners.SYSTEM, "audience": owners.SYSADMIN, "repos": REPOS}


def _goal(owner: str) -> dict:
    return {"id": f"g-{owner}", "owner": owner, "created_by": owner, "repos": REPOS}


def test_each_role_has_one_level_for_each_goal_area():
    table = access_levels.TABLE
    assert {role: table[access_levels.OWN_GOAL][role] for role in access_levels.ROLES} == {
        ADMIN: CHANGE,
        MUXXY_DEV: CHANGE,
        USER: CHANGE,
    }
    assert table[access_levels.SYSTEM_GOAL] == {ADMIN: CHANGE, MUXXY_DEV: READ, USER: NONE}
    assert table[access_levels.TEAM_GOAL] == {ADMIN: APPROVE, MUXXY_DEV: APPROVE, USER: NONE}
    assert table[access_levels.OTHERS_GOAL] == {ADMIN: READ, MUXXY_DEV: NONE, USER: NONE}
    assert access_levels.WHILE_READING == {access_levels.OTHERS_GOAL}, "a sysadmin reads another's goal only on a read"


def test_a_sysadmin_reads_another_users_goal_only_while_their_work_reads_widely():
    assert access_levels.level(ADMIN, access_levels.OTHERS_GOAL, ANA, reading=True) == READ
    assert access_levels.level(ADMIN, access_levels.OTHERS_GOAL, ANA) == NONE
    for role in (MUXXY_DEV, USER):
        assert access_levels.level(role, access_levels.OTHERS_GOAL, ANA, reading=True) == NONE
    goal = _goal(BO)
    with Work.from_request(ANA, ADMIN, reading=True).run():
        assert owners.level(goal, on_team=False) == READ and owners.shows_spend(goal, on_team=False)
        assert owners.reads_every_goal()
    with Work.from_request(ANA, ADMIN).run():
        assert owners.level(goal, on_team=False) == NONE and not owners.reads_every_goal()


def test_a_role_that_reads_anyone_elses_goal_reads_every_area_and_its_spend():
    """owners.AREA_SQL reads anyone else's goal as every goal, which holds only while this does."""
    for role in access_levels.readers(access_levels.OTHERS_GOAL):
        for area in access_levels.TABLE:
            assert access_levels.at_least(access_levels.TABLE[area][role], READ), (role, area)
            assert access_levels.sees_spend(role, area), (role, area)


def test_a_muxxy_dev_approves_only_once_trusted_and_no_one_is_trusted_yet():
    assert access_levels.is_trusted(ANA) is False
    assert access_levels.level(MUXXY_DEV, access_levels.TEAM_GOAL, ANA) == READ
    assert access_levels.level(ADMIN, access_levels.TEAM_GOAL, ANA) == APPROVE


def test_each_level_holds_the_ones_below_it():
    assert access_levels.at_least(CHANGE, APPROVE) and access_levels.at_least(APPROVE, READ)
    assert access_levels.at_least(READ, NONE) and not access_levels.at_least(READ, APPROVE)
    assert not access_levels.at_least(NONE, READ)


def test_the_read_rules_let_each_role_read_what_the_table_gives_it():
    assert access_levels.readers(access_levels.SYSTEM_GOAL) == (ADMIN, MUXXY_DEV)
    # Whatever their trust, a Muxxy dev reads the team's goals.
    assert access_levels.readers(access_levels.TEAM_GOAL) == (ADMIN, MUXXY_DEV)
    # A sysadmin reads anyone else's goal while their work reads widely (WHILE_READING).
    assert access_levels.readers(access_levels.OTHERS_GOAL) == (ADMIN,)


def test_a_role_the_code_does_not_know_grants_nothing_more_than_a_users():
    assert access_levels.role_of("admin") == ADMIN and access_levels.role_of("muxxy_dev") == MUXXY_DEV
    for odd in ("", None, "Admin", "sysadmin", "root"):
        assert access_levels.role_of(odd) == USER


@pytest.mark.parametrize(
    ("role", "system", "others"),
    [(ADMIN, CHANGE, NONE), (MUXXY_DEV, READ, NONE), (USER, NONE, NONE)],
)
def test_the_three_questions_answer_from_the_table(role: str, system: str, others: str):
    with Work.as_user(ANA, role).run():
        assert owners.level(_goal(ANA)) == CHANGE, "a person's own goal is theirs to change, whatever their role"
        assert owners.level(SYSTEMS) == system
        assert owners.level(_goal(BO)) == others
        assert owners.may_read(SYSTEMS) == access_levels.at_least(system, READ)
        assert owners.may_approve(SYSTEMS) == access_levels.at_least(system, APPROVE)
        assert owners.may_change(SYSTEMS) == (system == CHANGE)


def test_a_goal_the_muxxy_devs_share_is_read_by_a_dev_and_approved_by_an_admin():
    """The team's goals: on Muxxy's own repo and owned by another Muxxy dev or an admin (owners.area)."""
    goal = _goal(BO)
    with Work.as_user(ANA, MUXXY_DEV).run():
        assert owners.level(goal, on_team=True) == READ
        assert owners.level(goal, on_team=False) == NONE
    with Work.as_user(ANA, ADMIN).run():
        assert owners.level(goal, on_team=True) == APPROVE
    with Work.as_user(ANA, USER).run():
        assert owners.level(goal, on_team=True) == NONE, "a user reads no one else's goal, on any repo"
    # A goal Muxxy runs on itself is a system goal, whatever its repos.
    with Work.as_user(ANA, MUXXY_DEV).run():
        assert owners.level(SYSTEMS, on_team=True) == READ


def test_a_sysadmin_stops_any_goal_they_may_not_change_and_no_level_rises():
    """A sysadmin must be able to halt any user's work (access_levels.STOPPERS): they stop another user's goal, in a
    change too, where it does not exist for them, and a goal the devs share that they may approve. One they may change
    they pause instead. No one else stops a goal, and a service's own work changes every goal."""
    assert access_levels.STOPPERS == {ADMIN}
    assert [role for role in access_levels.ROLES if access_levels.may_stop(role)] == [ADMIN]
    others, mine = _goal(BO), _goal(ANA)
    with Work.from_request(ANA, ADMIN).run():
        assert owners.level(others, on_team=False) == NONE, "Stop raises no level"
        assert owners.may_stop(others) and not owners.may_change(others)
        assert owners.may_stop({**others, "access": APPROVE}), "a goal the devs share, which they approve"
        assert not owners.may_stop(mine) and not owners.may_stop(SYSTEMS), "they pause what they may change"
    with Work.from_request(ANA, ADMIN, reading=True).run():
        assert owners.may_stop(others) and owners.level(others, on_team=False) == READ
    for role in (MUXXY_DEV, USER):
        with Work.from_request(ANA, role, reading=True).run():
            assert not owners.stops() and not owners.may_stop(others) and not owners.may_stop(SYSTEMS), role
    with Work.for_deployment("a test").run():
        assert not owners.stops() and not owners.may_stop(others)


def test_a_services_own_work_changes_every_goal():
    with Work.for_deployment("a test").run():
        assert owners.level(SYSTEMS) == CHANGE and owners.level(_goal(BO)) == CHANGE
        assert owners.loose() == CHANGE


def test_what_belongs_to_no_goal_is_an_admins():
    for role, found in ((ADMIN, CHANGE), (MUXXY_DEV, NONE), (USER, NONE)):
        with Work.as_user(ANA, role).run():
            assert owners.loose() == found


def test_a_goal_row_carries_what_whoever_asks_may_do_with_it():
    rows = [_goal(ANA), dict(SYSTEMS), _goal(BO)]
    with Work.as_user(ANA, MUXXY_DEV).run():
        owners.give(rows)
    assert [row["access"] for row in rows] == [CHANGE, READ, NONE]


def test_a_team_goals_spend_stays_its_owners_and_a_system_goals_reaches_its_readers():
    """Spend stays the owner's for another Muxxy dev on a goal the devs share; a reader of a system goal sees its
    spend, and a sysadmin sees what every goal they read spent (access_levels.SPEND_HIDDEN)."""
    assert access_levels.SPEND_HIDDEN == {access_levels.TEAM_GOAL: {MUXXY_DEV}}
    team = _goal(BO)
    with Work.as_user(ANA, MUXXY_DEV).run():
        assert not owners.shows_spend(team, on_team=True)
        assert owners.shows_spend(SYSTEMS)
        assert owners.shows_spend(_goal(ANA), on_team=True), "an owner sees their own goal's spend"
    with Work.as_user(ANA, ADMIN).run():
        assert owners.shows_spend(team, on_team=True), "a sysadmin sees every goal's spend they read"
    with Work.as_user(BO, MUXXY_DEV).run():
        assert owners.shows_spend(team, on_team=True)
    with Work.for_deployment("a test").run():
        assert owners.shows_spend(team, on_team=True)
    assert owners.why_no_spend(team) == ("Only the goal's owner sees what it spent.", f"Ask its owner, {BO}.")


def test_a_reader_who_may_not_see_a_goals_spend_is_served_none_of_its_figures(monkeypatch):
    goal = {**_goal(BO), "spent_usd": "3.50", "max_usd": "10", "cost_usd": "3.5", "cost_unknown": None}
    goal |= {"budget_state": "ok", "budget_alert": {"state": "ok"}, "title": "Fix it", "status": "active"}
    goal["tasks"] = [{"id": "t-1", "max_usd": "2", "spent_carried_usd": "0", "status": "ready"}]
    plan = {"glance": {"may_spend_usd": "4", "budget_usd": "10", "open_questions": 0}, "drafts": [{"title": "A"}]}
    assert owners.drop_spend(plan) == {"glance": {"open_questions": 0}, "drafts": [{"title": "A"}]}
    mine, systems = _goal(ANA) | {"spent_usd": "1"}, dict(SYSTEMS) | {"spent_usd": "2"}
    rows = [goal, mine, systems]
    monkeypatch.setattr(owners, "_teams", lambda goals: {str(g["id"]): g["id"] == goal["id"] for g in goals})
    with Work.as_user(ANA, MUXXY_DEV).run():
        hidden = owners.give(rows)
    assert hidden == {goal["id"]} and [row["access"] for row in rows] == [READ, CHANGE, READ]
    owners.hide_spend(rows, hidden)
    assert goal == {
        **_goal(BO),
        "title": "Fix it",
        "status": "active",
        "access": READ,
        "tasks": [{"id": "t-1", "status": "ready"}],
    }
    assert mine["spent_usd"] == "1" and systems["spent_usd"] == "2"


def test_the_events_that_carry_spend_are_those_whose_schemas_name_it_and_the_run_reports():
    found = owners.spend_events()
    assert {"attempt_finished", "goal_budget_reached", "run_finished", "writing_checked"} <= set(found)
    assert not {"debug_ping", "task_status_changed", "goal_changed"} & set(found)


def test_a_reader_is_told_who_can_change_the_goal():
    assert owners.why_not(SYSTEMS) == (
        "You can read this goal, but you cannot change it.",
        "Only a sysadmin can do that. Ask a sysadmin.",
    )
    assert owners.why_not(_goal(BO)) == (
        "You can read this goal, but you cannot change it.",
        f"Only its owner, {BO}, can do that. Ask them.",
    )
    assert owners.why_not(_goal(BO), APPROVE) == (
        "You can read this goal, but you cannot approve its changes.",
        f"Only its owner, {BO}, or a sysadmin can do that. Ask one of them.",
    )


def test_a_stores_load_refuses_a_change_to_a_goal_its_asker_only_reads():
    with Work.as_user(ANA, MUXXY_DEV).run():
        assert store.held_to(dict(SYSTEMS), "g-sys", READ)["id"] == "g-sys"
        with pytest.raises(auth.NotAllowed, match="Only a sysadmin can do that") as refused:
            store.held_to(dict(SYSTEMS), "g-sys", CHANGE)
        assert refused.value.answers() == 403
        with pytest.raises(auth.NotAllowed, match="cannot approve its changes"):
            store.held_to(dict(SYSTEMS), "g-sys", APPROVE)
        with pytest.raises(store.NotFound):
            store.held_to(_goal(BO), "g-bo", READ)
        with pytest.raises(store.NotFound):
            store.held_to(None, "g-none", CHANGE)
    with Work.as_user(ANA, ADMIN).run():
        assert store.held_to(dict(SYSTEMS), "g-sys", CHANGE)["id"] == "g-sys"
