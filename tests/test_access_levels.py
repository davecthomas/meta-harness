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


@pytest.fixture(autouse=True)
def no_dev_is_trusted(monkeypatch: pytest.MonkeyPatch) -> None:
    """No Muxxy dev is trusted unless a test says so. The level of a goal the devs share asks for the dev's trust
    record, which is in the database, and these tests need none: they failed in a worker whose database no test had
    set up yet. tests/planner/test_trust.py covers the read of the record."""
    from meta_harness.planner import trust

    monkeypatch.setattr(trust, "is_trusted", lambda user: False)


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
        for area in access_levels.GOAL_AREAS:
            assert access_levels.at_least(access_levels.TABLE[area][role], READ), (role, area)
            assert access_levels.sees_spend(role, area), (role, area)


def test_a_muxxy_dev_approves_only_once_trusted(monkeypatch):
    """The level comes from the dev's trust record (planner/trust.py), whose own tests cover it."""
    from meta_harness.planner import trust

    assert access_levels.level(MUXXY_DEV, access_levels.TEAM_GOAL, ANA) == READ
    monkeypatch.setattr(trust, "is_trusted", lambda user: user == ANA)
    assert access_levels.level(MUXXY_DEV, access_levels.TEAM_GOAL, ANA) == APPROVE
    assert access_levels.level(MUXXY_DEV, access_levels.TEAM_GOAL, "bo@example.com") == READ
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


# Each area beyond the goals, and its level for a Muxxy dev and a user (docs/technical-design.md, "Users"). A sysadmin
# reads each and changes each that has a change.
AREAS = {
    # The four kinds about harness profiles: a Muxxy dev reads them, and a user meets a profile nowhere.
    "ai_models": (READ, NONE),
    "tiers": (READ, NONE),
    "profiles": (READ, NONE),
    "skills": (READ, NONE),
    "repos": (READ, READ),
    "trackers": (READ, READ),
    "planning": (READ, READ),
    "task_policy": (READ, READ),
    "trust": (NONE, NONE),
    "system_health": (READ, NONE),
    "other_harnesses": (NONE, NONE),
    "machine_prices": (READ, READ),
    "advanced": (READ, READ),
    access_levels.HEALTH: (READ, NONE),
    access_levels.HEALTH_SWITCH: (NONE, NONE),
    access_levels.HEALTH_BRIEF: (READ, READ),
    access_levels.LOGS: (NONE, NONE),
    access_levels.REVIEWERS: (READ, READ),
    access_levels.KILL_SWITCH: (READ, READ),
    access_levels.VERSION: (READ, READ),
    access_levels.DEPLOYS: (READ, READ),
    access_levels.CLOUD: (NONE, NONE),
    access_levels.GETTING_STARTED: (NONE, NONE),
    access_levels.USERS: (NONE, NONE),
    access_levels.USER_STATISTICS: (READ, READ),
    access_levels.USER_ACTIVITY: (NONE, NONE),
    access_levels.INFORMS: (NONE, NONE),
    access_levels.INVITES: (READ, READ),
    access_levels.PUBLIC_PAGES: (READ, READ),
    access_levels.AUDIT_CHANGES: (READ, READ),
    access_levels.AUDIT_USERS: (NONE, NONE),
    access_levels.COSTS: (NONE, NONE),
    access_levels.SCALE: (READ, READ),
    access_levels.HARNESS_COMPARISON: (NONE, NONE),
    access_levels.REPOS_AVAILABLE: (NONE, NONE),
    access_levels.CREDENTIALS: (NONE, NONE),
    access_levels.UNLISTED: (NONE, NONE),
}
# The areas with nothing to change: a sysadmin reads them.
READ_ONLY_AREAS = {
    access_levels.LOGS,
    access_levels.REVIEWERS,
    access_levels.VERSION,
    access_levels.HEALTH_BRIEF,
    access_levels.DEPLOYS,
    access_levels.CLOUD,
    access_levels.GETTING_STARTED,
    access_levels.USER_STATISTICS,
    access_levels.USER_ACTIVITY,
    access_levels.AUDIT_CHANGES,
    access_levels.AUDIT_USERS,
    access_levels.HARNESS_COMPARISON,
    access_levels.REPOS_AVAILABLE,
}


def test_each_role_has_the_level_the_spec_gives_it_for_each_area_beyond_the_goals():
    assert set(access_levels.TABLE) == {*access_levels.GOAL_AREAS, *AREAS}, "every area has its row here"
    for area, (dev, user) in AREAS.items():
        assert access_levels.TABLE[area][MUXXY_DEV] == dev, area
        assert access_levels.TABLE[area][USER] == user, area
        if area == access_levels.CREDENTIALS:
            assert access_levels.TABLE[area][ADMIN] == NONE, "no answer holds a credential, a sysadmin's included"
        else:
            assert access_levels.TABLE[area][ADMIN] == (READ if area in READ_ONLY_AREAS else CHANGE), area
    # A role the table does not name, an old console's, reads nothing beyond its own goals.
    assert {access_levels.level("operator", area, ANA) for area in AREAS} == {NONE}


def test_every_configuration_kind_is_an_area_of_its_own():
    from meta_harness.config.kinds import KINDS

    assert set(KINDS) <= set(access_levels.CONFIG_KINDS) <= set(access_levels.TABLE)


@pytest.mark.parametrize(
    ("method", "path", "asked"),
    [
        ("GET", "/v1/config/tiers", ("tiers", READ)),
        ("GET", "/v1/config/tiers/versions", ("tiers", READ)),
        ("PUT", "/v1/config/tiers", ("tiers", CHANGE)),
        ("POST", "/v1/config/tiers/rollback", ("tiers", CHANGE)),
        ("GET", "/v1/config/ai-models", ("ai_models", READ)),
        ("POST", "/v1/config/ai-models/preview", ("ai_models", CHANGE)),
        # It saves nothing, and still only a sysadmin sends a draft: its answer counts the keys other people hold.
        ("POST", "/v1/config/ai-models/draft", ("ai_models", CHANGE)),
        ("POST", "/v1/config/ai-models/replace", ("ai_models", CHANGE)),
        # It reads any git URL it is given, so it is a change though it is a GET.
        ("GET", "/v1/config/skills/source", ("skills", CHANGE)),
        ("POST", "/v1/config/skills/read", ("skills", CHANGE)),
        ("GET", "/v1/config/nothing-yet", (access_levels.UNLISTED, READ)),
        ("GET", "/v1/config", None),
        ("GET", "/v1/config/models", None),
        ("GET", "/v1/config/catalog", None),
        ("GET", "/v1/config/embedding-models", None),
        ("GET", "/v1/config/classifiers", None),
        ("GET", "/v1/config/images", None),
        ("GET", "/v1/config/images/programs", None),
        ("GET", "/v1/config/tools", None),
        ("GET", "/v1/sysadmin/health", (access_levels.HEALTH, READ)),
        ("GET", "/v1/sysadmin/health-preview", (access_levels.HEALTH, READ)),
        ("GET", "/v1/sysadmin/health-switch", (access_levels.HEALTH_SWITCH, READ)),
        ("POST", "/v1/sysadmin/health-switch/apply", (access_levels.HEALTH_SWITCH, CHANGE)),
        ("GET", "/v1/sysadmin/health-brief", (access_levels.HEALTH_BRIEF, READ)),
        ("POST", "/v1/sysadmin/health/abc/file", (access_levels.HEALTH, CHANGE)),
        ("GET", "/v1/sysadmin/self-healing", (access_levels.SYSTEM_GOAL, READ)),
        ("GET", "/v1/sysadmin/users", (access_levels.USER_STATISTICS, READ)),
        ("GET", "/v1/sysadmin/users/activity", (access_levels.USER_ACTIVITY, READ)),
        ("POST", "/v1/sysadmin/informs/read", (access_levels.INFORMS, CHANGE)),
        ("GET", "/v1/sysadmin/anything-new", (access_levels.UNLISTED, READ)),
        ("GET", "/v1/admin/users", (access_levels.USERS, READ)),
        ("PATCH", "/v1/admin/users/ana@example.com", (access_levels.USERS, CHANGE)),
        ("GET", "/v1/admin/invite-email", (access_levels.INVITES, READ)),
        ("PUT", "/v1/admin/invite-domains", (access_levels.INVITES, CHANGE)),
        ("GET", "/v1/admin/pages", (access_levels.PUBLIC_PAGES, READ)),
        ("POST", "/v1/admin/pages/privacy/preview", (access_levels.PUBLIC_PAGES, CHANGE)),
        ("GET", "/v1/admin/logs", (access_levels.LOGS, READ)),
        ("GET", "/v1/admin/deploys", (access_levels.DEPLOYS, READ)),
        ("GET", "/v1/admin/cloud", (access_levels.CLOUD, READ)),
        ("GET", "/v1/version", (access_levels.VERSION, READ)),
        ("GET", "/v1/version/gateway", (access_levels.VERSION, READ)),
        ("GET", "/v1/kill-switch", (access_levels.KILL_SWITCH, READ)),
        ("POST", "/v1/kill-switch", (access_levels.KILL_SWITCH, CHANGE)),
        ("GET", "/v1/reviewers", (access_levels.REVIEWERS, READ)),
        ("POST", "/v1/costs/harvest", (access_levels.COSTS, CHANGE)),
        ("GET", "/v1/costs/scale", (access_levels.SCALE, READ)),
        ("GET", "/v1/costs/scale/now", (access_levels.SCALE, READ)),
        ("GET", "/v1/costs/scale/servers", (access_levels.SCALE, READ)),
        ("POST", "/v1/costs/scale/servers", (access_levels.SCALE, CHANGE)),
        ("GET", "/v1/costs/harnesses", (access_levels.HARNESS_COMPARISON, READ)),
        ("GET", "/v1/repos/available", (access_levels.REPOS_AVAILABLE, READ)),
        # Each reader's own share of these, which their routes decide.
        ("GET", "/v1/costs", None),
        ("GET", "/v1/costs/goals", None),
        ("GET", "/v1/goals/g-1", None),
        ("POST", "/v1/tasks/t-1/merge", None),
        ("GET", "/v1/repos", None),
    ],
)
def test_each_request_names_its_area_by_its_path_and_its_level_by_its_method(method: str, path: str, asked):
    assert access_levels.asks(method, path) == asked


def test_a_post_listed_as_a_read_asks_only_to_read(monkeypatch: pytest.MonkeyPatch) -> None:
    listed = "/v1/sysadmin/health/search"
    assert access_levels.asks("POST", listed) == (access_levels.HEALTH, CHANGE)
    monkeypatch.setattr(access_levels, "READS_ON_POST", frozenset({listed}))
    assert access_levels.asks("POST", listed) == (access_levels.HEALTH, READ)
    assert access_levels.asks("PUT", listed) == (access_levels.HEALTH, CHANGE), "only a POST carries a read's words"
    assert access_levels.asks("POST", "/v1/sysadmin/health/abc/file") == (access_levels.HEALTH, CHANGE)


def test_the_task_routes_that_approve_ask_approve_and_every_other_write_asks_change():
    assert access_levels.wanted("POST", "/v1/tasks/t-1/merge") == APPROVE
    assert access_levels.wanted("POST", "/v1/tasks/t-1/workflow-change/approve") == APPROVE
    assert access_levels.wanted("POST", "/v1/tasks/t-1/cancel") == CHANGE
    assert access_levels.wanted("GET", "/v1/tasks/t-1/merge") == READ


def test_each_role_is_told_who_can_do_what_the_table_refuses_it():
    assert auth.table_refusal(ANA, ADMIN, "PUT", "/v1/config/tiers") is None
    assert auth.table_refusal(ANA, USER, "GET", "/v1/config/task_policy") is None
    assert auth.table_refusal(ANA, USER, "GET", "/v1/goals") is None
    refused = auth.table_refusal(ANA, USER, "PUT", "/v1/config/task_policy")
    assert refused is not None and refused.answers_with == 403
    assert str(refused) == f"{ANA} can read this, but not change it. Only a sysadmin can change it. Ask a sysadmin."
    hidden = auth.table_refusal(ANA, MUXXY_DEV, "GET", "/v1/admin/users")
    assert str(hidden) == f"{ANA} cannot see this. Only a sysadmin can see it. Ask a sysadmin."


@pytest.mark.parametrize(
    "path",
    [
        "/v1/config/ai_models",
        "/v1/config/ai-models",
        "/v1/config/tiers",
        "/v1/config/profiles",
        "/v1/config/skills",
        "/v1/config/profiles/versions",
    ],
)
def test_a_user_is_refused_the_kinds_about_harness_profiles_which_a_dev_and_a_sysadmin_read(path: str):
    refused = auth.table_refusal(ANA, USER, "GET", path)
    assert refused is not None and refused.answers_with == 403
    assert str(refused) == f"{ANA} cannot see this. Only a sysadmin can see it. Ask a sysadmin."
    assert auth.table_refusal(ANA, MUXXY_DEV, "GET", path) is None
    assert auth.table_refusal(ANA, ADMIN, "GET", path) is None


@pytest.mark.parametrize("path", ["/v1/config/catalog", "/v1/me/defaults", "/v1/config"])
def test_what_settings_draws_a_users_coding_models_from_stays_open_to_every_user(path: str):
    """Settings reads a person's choices from /v1/me/defaults and the prices from the catalog, and the Configuration
    page lists the kinds a person reads: none is an area of the table, so no role is refused one."""
    assert access_levels.asks("GET", path) is None
    assert auth.table_refusal(ANA, USER, "GET", path) is None


def test_each_persons_levels_are_served_for_their_role():
    """GET /v1/me serves these, so the console reads access and never works it out from a role."""
    user = access_levels.levels_of(USER, ANA)
    assert set(user) == set(access_levels.TABLE) - {access_levels.UNLISTED}
    assert user["task_policy"] == READ and user["tiers"] == NONE and user[access_levels.HEALTH] == NONE
    assert user[access_levels.OWN_GOAL] == CHANGE
    assert access_levels.levels_of(MUXXY_DEV, ANA)["tiers"] == READ
    assert access_levels.levels_of(MUXXY_DEV, ANA)[access_levels.HEALTH] == READ
    admin = access_levels.levels_of(ADMIN, ANA)
    assert admin["tiers"] == CHANGE and admin[access_levels.OTHERS_GOAL] == READ, "on a read, the Goals list's own"
