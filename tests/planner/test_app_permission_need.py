"""An issue that waits for a permission of the GitHub App waits for a sysadmin (planner/needs.py for_sysadmins): each one is
asked for it once, with the App's page, whoever's goal it is in. The goal's own person is asked nothing, gets no link,
and reads at the top of the goal that it waits for a sysadmin. No test calls GitHub."""

import json

import pytest

from meta_harness import acting, db
from meta_harness.planner import needs, store

from .test_dev_app_access import ANA, OTHER, PAT, ROOT, as_person, client, goal_of, team  # noqa: F401
from .test_github_connection import configured  # noqa: F401
from .test_muxxy_devs import OWN
from .test_planner import OPERATOR, FakeTasks, _number, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db

PAGE = "https://github.com/organizations/acme/settings/apps/muxxy/permissions"
SAID = (
    "It waits for a sysadmin to give the GitHub App the permission to change workflow files. It goes on by itself after "
    "that."
)


def end_goals() -> None:
    """Ends the open goals these tests made, so another test's list of needs holds none of them."""
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.goal SET status = 'canceled' WHERE created_by = ANY(%s) AND status <> 'met'",
            ([ROOT, PAT, ANA],),
        )


@pytest.fixture(autouse=True)
def the_app(team, monkeypatch):  # noqa: F811
    """An App with a page, and no issue of another test that waits for it."""
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET held_kind = NULL, held_reason = NULL WHERE held_kind = 'access'")
    monkeypatch.setattr(needs, "app_page", lambda goal: "" if acting.of(goal) else PAGE)
    yield
    end_goals()


def _waiting(owner: str, repo: str, status: str = "active", acts_as: str | None = "") -> tuple[str, str]:
    """A goal of this owner with one issue held for workflow access, and the issue. acts_as: "" for its owner, None for the App."""
    goal = goal_of(owner, [repo])
    ref = f"github:{repo}#{_number()}"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.goal SET status = %s, plan_approved_at = now(), acts_as = %s WHERE id = %s",
            (status, owner if acts_as == "" else acts_as, goal["id"]),
        )
        store.add_refs(conn, goal["id"], [(ref, repo)])
        store.set_link_held(conn, ref, "Muxxy may not change a workflow file: .github/workflows/ci.yml", "access")
    return goal["id"], ref


def _asked(client, headers: dict[str, str]) -> list[dict]:  # noqa: ANN001, F811
    return [n for n in client.get("/v1/needs", headers=headers).json()["needs"] if n["action"] == "grant_github"]


def test_a_devs_goal_waits_for_a_sysadmin_who_alone_gets_the_need_and_its_link(client):  # noqa: F811
    goal, ref = _waiting(PAT, OWN)
    pat, root = as_person(PAT, "muxxy_dev"), as_person(ROOT, "admin")

    assert _asked(client, pat) == []
    page = client.get(f"/v1/goals/{goal}", headers=pat).json()
    assert page["standing"]["state"] == "waits_sysadmin" and page["standing"]["said"]["text"] == SAID
    for path in (f"/v1/goals/{goal}", f"/v1/goals/{goal}/issues", "/v1/needs", "/v1/goals"):
        answer = client.get(path, headers=pat)
        assert answer.status_code == 200, (path, answer.text)
        assert PAGE not in json.dumps(answer.json()), path

    [need] = _asked(client, root)
    assert (need["goal_ids"], need["link"], need["issues"]) == ([goal], PAGE, [ref])
    read = client.get(f"/v1/goals/{goal}", headers=root).json()
    assert read["standing"]["state"] == "needs_you", "and the goal's page asks them too"


def test_another_users_goal_that_works_as_the_app_asks_each_sysadmin_once_and_its_owner_nothing(client):  # noqa: F811
    """A sysadmin's list holds no other user's goal, and its owner cannot give the permission."""
    (devs, one), (anas, two) = _waiting(PAT, OWN), _waiting(ANA, OTHER, acts_as=None)
    with db.connect(autocommit=True) as conn:
        # Her goal asks her for something else too, which is hers alone to answer.
        store.add_refs(conn, anas, [(hers := f"github:{OTHER}#{_number()}", OTHER)])
        store.set_link_held(conn, hers, "opened by someone (NONE)", "outsider")
    _waiting(ANA, OTHER, status="paused", acts_as=None)

    [need] = _asked(client, as_person(ROOT, "admin"))
    assert sorted(need["goal_ids"]) == sorted([devs, anas]), "one need, and a goal paused on purpose asks nothing"
    assert sorted(need["issues"]) == sorted([one, two]), "each issue counted once"
    others = client.get("/v1/needs", headers=as_person(ROOT, "admin")).json()["needs"]
    assert [n for n in others if n["goal_id"] == anas and n["action"] != "grant_github"] == []
    mine = client.get("/v1/needs", headers=as_person(ANA)).json()["needs"]
    assert [n["ref"] for n in mine if n["goal_id"] == anas] == [hers] and _asked(client, as_person(ANA)) == []
    assert client.get(f"/v1/goals/{anas}", headers=as_person(ANA)).json()["standing"]["state"] == "needs_you"


def test_work_that_names_nobody_reads_the_need_so_its_change_is_told(client):  # noqa: F811
    """The planner's watch tells each page when a goal's needs change, and an operator's key reads every goal."""
    goal, _ = _waiting(PAT, OWN)
    assert [n["goal_ids"] for n in _asked(client, OPERATOR)] == [[goal]]
    assert [n["goal_id"] for n in needs.gather(FakeTasks()) if needs.for_sysadmins(n)] == [goal]


def test_a_persons_own_connection_that_lacks_the_scope_is_still_theirs_to_fix(client):  # noqa: F811
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.github_connection SET scopes = 'repo' WHERE identity = %s", (ANA,))
    goal, _ = _waiting(ANA, OTHER)
    [need] = _asked(client, as_person(ANA))
    assert need["goal_id"] == goal and "link" not in need
    assert _asked(client, as_person(ROOT, "admin")) == []
    assert client.get(f"/v1/goals/{goal}", headers=as_person(ANA)).json()["standing"]["state"] == "needs_you"


def test_a_goal_whose_issue_no_longer_waits_says_nothing_of_a_sysadmin(client):  # noqa: F811
    goal, _ = _waiting(PAT, OWN)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET held_kind = NULL, held_reason = NULL WHERE goal_id = %s", (goal,))
    standing = client.get(f"/v1/goals/{goal}", headers=as_person(PAT, "muxxy_dev")).json()["standing"]
    assert standing["state"] != "waits_sysadmin"
