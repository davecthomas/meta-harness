"""Who may steer the agents that change Muxxy's own code (planner/muxxy_devs.py): a Muxxy dev, whom a sysadmin
marks on the Users page, or an admin."""

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.planner import muxxy_devs, users
from meta_harness.planner.service import create_app
from meta_harness.planner.tracker import Issue

from .test_planner import OPERATOR, Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401
from .test_sizing import CHECKS, REPO, _goal, _number, _shown, _sweep, _task
from .test_sizing import world  # noqa: F401

pytestmark = pytest.mark.db

OWN = "acme/muxxy"


def _issue(ref: str, author: str = "", email: str = "", association: str = "") -> Issue:
    return Issue(
        ref, OWN, 1, "Fix it", "Fix it.", [], "open", author=author, author_association=association, author_email=email
    )


def _people(*rows: tuple[str, str, bool, str]) -> None:
    """The console's users, each (email, role, muxxy dev, status), and nobody else."""
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.console_user")
        for email, role, dev, status in rows:
            conn.execute(
                "INSERT INTO planner.console_user (email, role, muxxy_dev, status, invited_by) VALUES (%s, %s, %s, %s, 'x')",
                (email, role, dev, status),
            )


@pytest.fixture
def users_world():
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.console_user")
        conn.execute("DELETE FROM planner.invite_domain")
        conn.execute("INSERT INTO planner.invite_domain (domain) VALUES ('example.com')")
    events = Events()
    app = create_app(
        events, FakeTracker(), FakeTasks(), operator_keys={"op-key": "dave@example.com"}, service_keys={"svc": "console"},
        sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, events


def _as(who: str, role: str = "user") -> dict:
    return {"Authorization": "Bearer svc", "X-MH-Actor": who, "X-MH-Role": role}


def test_a_sysadmin_makes_a_user_a_muxxy_dev_and_back_and_the_users_list_says_so(users_world):
    client, events = users_world
    made = client.post("/v1/admin/users", json={"email": "pat@example.com", "role": "muxxy_dev"}, headers=OPERATOR)
    assert made.status_code == 201, made.text
    listed = {u["email"]: u["role"] for u in client.get("/v1/admin/users", headers=OPERATOR).json()["users"]}
    assert listed["pat@example.com"] == "muxxy_dev"
    [invited] = [e for e in events.stored.values() if e["event_type"] == "user_invited"]
    assert (invited["payload"]["role"], invited.get("schema_version")) == ("muxxy_dev", 2), "v2 names a Muxxy dev"

    back = client.patch("/v1/admin/users/pat@example.com", json={"role": "user"}, headers=OPERATOR)
    assert back.status_code == 200 and back.json()["role"] == "user"
    [changed] = [payload for kind, payload in events.events if kind == "user_role_changed"]
    assert (changed["from"], changed["to"]) == ("muxxy_dev", "user")


def test_an_admin_and_a_muxxy_dev_steer_muxxy_and_a_user_or_one_who_left_does_not():
    _people(
        ("root@example.com", "admin", False, "active"),
        ("pat@example.com", "user", True, "active"),
        ("ana@example.com", "user", False, "active"),
        ("gone@example.com", "user", True, "deprovisioned"),
    )
    with db.connect(autocommit=True) as conn:
        found = {email: users.is_muxxy_dev(conn, email) for email in ("root@example.com", "PAT@example.com", "ana@example.com", "gone@example.com")}  # fmt: skip
    assert found == {
        "root@example.com": True,
        "PAT@example.com": True,
        "ana@example.com": False,
        "gone@example.com": False,
    }
    devs = muxxy_devs.devs()
    assert {"root@example.com", "pat@example.com"} <= devs.emails and "ana@example.com" not in devs.emails


def test_only_a_muxxy_dev_or_an_admin_names_muxxys_own_repo_for_a_goal(users_world, monkeypatch):
    client, _ = users_world
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: OWN)
    _people(("pat@example.com", "user", True, "active"), ("ana@example.com", "user", False, "active"))
    assert muxxy_devs.may_name(["other/repo"], "ana@example.com")
    assert not muxxy_devs.may_name(["other/repo", "Acme/Muxxy"], "ana@example.com")
    assert muxxy_devs.may_name([OWN], "pat@example.com")

    refused = client.post("/v1/goals", json={"statement": "Fix it", "repos": [OWN]}, headers=_as("ana@example.com"))
    assert refused.status_code == 403, refused.text
    assert "Only a Muxxy dev can start or change a goal that works on acme/muxxy" in refused.json()["detail"]
    # A Muxxy dev passes this check, and meets the usual one of the repos they may push to.
    allowed = client.post("/v1/goals", json={"statement": "Fix it", "repos": [OWN]}, headers=_as("pat@example.com"))
    assert allowed.status_code != 403, allowed.text


@pytest.fixture
def accounts():
    """Pat, a Muxxy dev, connected GitHub before Muxxy kept account numbers, and Sam, another, connected account 42."""
    _people(("pat@example.com", "user", True, "active"), ("sam@example.com", "user", True, "active"))
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.github_connection")
        conn.execute(
            "INSERT INTO planner.github_connection (identity, login, user_id, state) VALUES "
            "('pat@example.com', 'Pat-GH', NULL, 'connected'), ('sam@example.com', 'sam-old', 42, 'connected')"
        )
    yield
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.github_connection")


def test_who_wrote_an_issue_is_its_trackers_author_and_one_it_does_not_name_is_an_outsiders(accounts):
    found = muxxy_devs.Devs(frozenset({"pat@example.com"}))
    assert muxxy_devs.wrote(_issue("jira:VL-1", email="Pat@example.com"), found)
    assert not muxxy_devs.wrote(_issue("jira:VL-2", author="Pat Dev", email="mallory@example.com"), found)
    assert not muxxy_devs.wrote(_issue("jira:VL-3", author="Pat Dev"), found), "a hidden email names nobody"
    assert muxxy_devs.wrote(_issue(f"github:{OWN}#4", author="Pat-GH"), found)
    # On Muxxy's own repo, write access to it is not enough: only a Muxxy dev steers its agents.
    assert not muxxy_devs.wrote(_issue(f"github:{OWN}#5", author="owner-gh", association="OWNER"), found)
    assert muxxy_devs.wrote(_issue("mh:7"), found), "Muxxy's own tracker is written by its goals' plans"


async def test_a_renamed_accounts_old_login_writes_no_issue_as_the_dev_who_connected_it(accounts, monkeypatch):
    """Sam renamed their account, and someone else took its old login: they steer nothing, and Sam still does."""
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: OWN)
    found, goal = muxxy_devs.devs(), {"repos": [OWN]}
    theirs, other = _issue(f"github:{OWN}#81", author="Sam-New"), _issue(f"github:{OWN}#82", author="sam-old")
    theirs.author_number, other.author_number = 42, 99
    assert muxxy_devs.wrote(theirs, found) and not await muxxy_devs.outsider(theirs, goal, found)
    assert not muxxy_devs.wrote(other, found) and await muxxy_devs.outsider(other, goal, found)
    assert await muxxy_devs.authors(theirs, None, found) == ("sam@example.com",)
    assert await muxxy_devs.authors(other, None, found) == ("github:sam-old#99",)


async def test_a_goal_on_muxxys_own_repo_reads_a_non_devs_issue_as_an_outsiders_and_any_other_goal_as_before(
    monkeypatch,
):
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: OWN)
    found = muxxy_devs.Devs(frozenset({"pat@example.com"}))
    on_muxxy, elsewhere = {"repos": [OWN]}, {"repos": ["acme/web"]}
    collaborator = _issue("github:acme/web#1", author="someone", association="COLLABORATOR")
    assert await muxxy_devs.outsider(_issue("jira:VL-9", email="ana@example.com"), on_muxxy, found)
    assert not await muxxy_devs.outsider(_issue("jira:VL-9", email="pat@example.com"), on_muxxy, found)
    assert not await muxxy_devs.outsider(collaborator, elsewhere, found)
    assert await muxxy_devs.outsider(_issue("github:acme/web#2", author="x", association="NONE"), elsewhere, found)


def test_a_goal_on_muxxys_own_repo_holds_an_issue_no_muxxy_dev_wrote_and_takes_in_a_devs(
    world,  # noqa: F811
    accounts,
    monkeypatch,
):
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: REPO.lower())
    monkeypatch.setattr(muxxy_devs, "devs", lambda: muxxy_devs.Devs(frozenset({"pat@example.com"})))
    theirs = tracker.add(REPO, _number(), body=f"Fix the footer.\n\n{CHECKS}", labels=[goal["label"]])
    tracker.issues[theirs].author, tracker.issues[theirs].author_association = "ana-gh", "COLLABORATOR"
    mine = tracker.add(REPO, _number(), body=f"Fix the header.\n\n{CHECKS}", labels=[goal["label"]])
    tracker.issues[mine].author, tracker.issues[mine].author_association = "pat-gh", "COLLABORATOR"

    swept = _sweep(client, goal)

    assert swept["held"] == [theirs] and _task(tasks, theirs) is None
    assert _shown(client, goal)[theirs]["held_reason"].startswith("written by ana-gh, who is not a Muxxy dev")
    assert _task(tasks, mine) is not None, "a Muxxy dev's issue is taken in as before"
    ran = client.post(f"/v1/goals/{goal['id']}/issues/run-anyway", json={"ref": theirs}, headers=OPERATOR)
    assert ran.status_code == 200, ran.text
    _sweep(client, goal)
    assert _task(tasks, theirs) is not None, "once a person read it and pressed Run as written, it runs"


def test_a_goal_on_muxxys_own_repo_is_held_only_by_a_muxxy_dev_whatever_route_gives_it_the_repo(world, monkeypatch):  # noqa: F811
    """The goals' store asks it of every save with repos, so a model's pick of the repos and a label watch's are
    held to it too, not only a person's choice."""
    from meta_harness.planner import store

    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: OWN)
    _people(("pat@example.com", "user", True, "active"), ("ana@example.com", "user", False, "active"))
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET owner = 'ana@example.com' WHERE id = %s", (goal["id"],))
        with pytest.raises(
            store.GoalError, match="Only a Muxxy dev can start or change a goal that works on acme/muxxy"
        ):
            store.update(conn, goal["id"], repos=[OWN])
        conn.execute("UPDATE planner.goal SET owner = 'pat@example.com' WHERE id = %s", (goal["id"],))
        changed, _ = store.update(conn, goal["id"], repos=[OWN])
    assert changed["repos"] == [OWN]


def test_only_a_muxxy_dev_runs_or_adds_an_issue_on_a_goal_on_muxxys_own_repo_though_they_own_it(world, monkeypatch):  # noqa: F811
    """A goal on Muxxy's own repo kept by someone who is no longer a Muxxy dev: Run as written and adding an issue
    by hand both say a person read it, and only a Muxxy dev's reading counts there."""
    from meta_harness import auth, work
    from meta_harness.planner import store

    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    one, two, three = (f"github:{OWN}#{_number()}" for _ in range(3))
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: OWN)
    _people(("pat@example.com", "user", True, "active"), ("ana@example.com", "user", False, "active"))
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET owner = 'ana@example.com', repos = %s WHERE id = %s", ([OWN], goal["id"]))
        with work.Work.as_user("ana@example.com").run():
            with pytest.raises(auth.NotAllowed, match="Only a Muxxy dev can run or add an issue"):
                store.add_refs(conn, goal["id"], [(one, OWN)])
            with pytest.raises(auth.NotAllowed):
                store.run_anyway(conn, goal["id"], one)
        with work.Work.as_user("pat@example.com").run():
            assert store.add_refs(conn, goal["id"], [(two, OWN)]) == [two]
        # The label watch's intake is no person's reading, and takes the issue in to be held as before.
        assert store.add_refs(conn, goal["id"], [(three, OWN)], picked=False) == [three]


class _History:
    """A goal's tracker as the rule asks it who changed a Jira issue's words."""

    def __init__(self, editors: list[str]):
        self.asked = 0
        self.found = editors

    async def editors(self, ref: str) -> list[str]:
        self.asked += 1
        return self.found


async def test_a_devs_jira_issue_another_person_reworded_is_read_first_and_muxxys_own_filings_are_trusted(monkeypatch):
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: OWN)
    monkeypatch.setattr(muxxy_devs, "_edited", {})
    found = muxxy_devs.Devs(frozenset({"pat@example.com"}), frozenset({"jira:VL-50"}))
    goal = {"repos": [OWN]}
    assert not await muxxy_devs.outsider(
        _issue("jira:VL-10", email="pat@example.com"), goal, found, _History(["pat@example.com"])
    )
    assert await muxxy_devs.outsider(
        _issue("jira:VL-13", email="pat@example.com"), goal, found, _History(["pat@example.com", "mallory@example.com"])
    )
    assert await muxxy_devs.outsider(_issue("jira:VL-11", email="pat@example.com"), goal, found, _History([""])), (
        "an editor whose email is hidden is no Muxxy dev"
    )
    # Muxxy filed it for work on its own repo, from a Muxxy dev's issue or from System health: its own words.
    assert not await muxxy_devs.outsider(_issue("jira:VL-50", email="bot@example.com"), goal, found, _History([]))
    # An issue's history is read once until the issue changes again.
    history = _History(["pat@example.com"])
    again = _issue("jira:VL-12", email="pat@example.com")
    await muxxy_devs.outsider(again, goal, found, history)
    await muxxy_devs.outsider(again, goal, found, history)
    assert history.asked == 1


async def test_the_jira_history_names_who_changed_an_issues_words_and_leaves_muxxys_own_changes_out(monkeypatch):
    from meta_harness.trackers import jira
    from meta_harness.trackers.base import Account

    tracker = jira.JiraTracker(
        "muxxy@example.com",
        "t",
        site=lambda: jira.Site(site="https://example.atlassian.net"),
        sign_ins=jira.SignIns(former=set),
    )
    # Muxxy's own account is told by its id: a service account's history shows no email to match.
    pages = [
        {
            "values": [
                {"author": {"accountId": "p1", "emailAddress": "pat@example.com"}, "items": [{"field": "description"}]},
                {"author": {"accountId": "a1", "emailAddress": "ana@example.com"}, "items": [{"field": "labels"}]},
                {"author": {"accountId": "muxxy-1"}, "items": [{"field": "description"}]},
            ],
            "isLast": False,
        },
        {"values": [{"author": {}, "items": [{"field": "summary"}, {"field": "status"}]}], "isLast": True},
    ]

    async def call(method, path, **kwargs):
        assert path == "/issue/VL-7/changelog"
        return pages.pop(0)

    async def account():
        return Account("muxxy-1", "Muxxy")

    monkeypatch.setattr(tracker, "_call", call)
    monkeypatch.setattr(tracker, "account", account)
    assert await tracker.editors("jira:VL-7") == ["pat@example.com", ""]
