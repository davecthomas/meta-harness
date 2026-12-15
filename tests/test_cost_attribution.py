"""Each model call names the user and the repo it is for, so the gateway's cost records split by both.

The gateway writes the caller (X-Caller-Id) and the project (X-Project-Id) on every cost record, and its cost
summary groups and filters by them (ai-api-unified-http's caller_context.py and cost_rollup.py). A run's calls are
named by its grant.
"""

import asyncio

import httpx
import pytest

from meta_harness import user_keys
from meta_harness import work
from meta_harness.run_service import run_grants

ANA = "ana@example.com"


@pytest.fixture(autouse=True)
def gateway(monkeypatch):
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw")
    before = user_keys._resolve, user_keys._job_profile, user_keys._providers
    user_keys.install(None)
    yield
    user_keys._resolve, user_keys._job_profile, user_keys._providers = before


def _stamped(doing: work.Work, url: str = "http://gateway.test/v1/structured", **headers: str) -> httpx.Headers:
    request = httpx.Request("POST", url, headers={"Authorization": "Bearer gw", **headers})
    with doing.run():
        user_keys.stamp(request)
    return request.headers


def test_a_call_for_a_goal_names_its_owner_by_id_and_its_only_repo():
    headers = _stamped(work.Work.for_goal({"created_by": ANA, "repos": ["acme/web"]}))

    assert headers[user_keys.CALLER_HEADER] == user_keys.user_id(ANA)
    assert ANA not in headers[user_keys.CALLER_HEADER], "the gateway writes the caller into its logs: never an address"
    assert headers[user_keys.PROJECT_HEADER] == "acme/web"


def test_a_goal_of_several_repos_names_no_repo_until_its_work_names_one():
    goal = work.Work.for_goal({"created_by": ANA, "repos": ["acme/web", "acme/api"]})

    assert user_keys.PROJECT_HEADER not in _stamped(goal)
    assert _stamped(goal.about("acme/api"))[user_keys.PROJECT_HEADER] == "acme/api"


def test_the_deployments_own_work_names_no_user_and_a_header_set_by_the_caller_stays():
    assert user_keys.CALLER_HEADER not in _stamped(work.Work.for_deployment("health"))
    kept = _stamped(work.Work.for_goal({"created_by": ANA, "repos": ["acme/web"]}), **{"X-Project-Id": "acme/docs"})
    assert kept[user_keys.PROJECT_HEADER] == "acme/docs"


def test_a_call_elsewhere_for_a_grant_or_for_many_goals_is_left_alone():
    """A grant names its run's user and repo itself; a call to anywhere else carries neither. An embeddings call
    reads many goals at once, such as the similar-goals check, and the deployment pays for it: the person signed in
    is not named on it."""
    goal = work.Work.for_goal({"created_by": ANA, "repos": ["acme/web"]})

    for url in (
        "http://elsewhere.test/v1/structured",
        "http://gateway.test/v1/run-grants",
        "http://gateway.test/v1/embeddings",
    ):
        headers = _stamped(goal, url)
        assert user_keys.CALLER_HEADER not in headers and user_keys.PROJECT_HEADER not in headers, url


def test_work_in_effect_keeps_its_repo():
    with work.Work.for_deployment("test").about("acme/web").run():
        assert work.current().repo == "acme/web"
    assert work.current().repo == ""


def test_a_run_grant_names_the_runs_user_and_its_repo(monkeypatch):
    sent: list[dict] = []

    class Gateway:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, path, json):
            sent.append(json)
            return {"created": True}

    monkeypatch.setattr(run_grants, "_client", Gateway)
    asyncio.run(
        run_grants.issue(
            "r-1", "claude", "m", "1.00", 60, "t-1", {"profile": "p", "project": "acme/web"}, caller_id="u-ana"
        )
    )
    asyncio.run(run_grants.issue("r-2", "claude", "m", "1.00", 60, "t-2", {"profile": "p"}))

    assert sent[0]["caller_id"] == "u-ana" and sent[0]["tags"]["project"] == "acme/web"
    assert "caller_id" not in sent[1], "the deployment's own run names no user"


def test_a_goals_repo_is_its_only_repo_and_one_rule_decides_it():
    """Work.for_goal and the planner's loops that keep their own reader read the same rule."""
    assert work.goal_repo({"repos": ["acme/web"]}) == "acme/web"
    assert work.goal_repo({"repos": ["acme/web", "acme/web"]}) == "acme/web"
    assert work.goal_repo({"repos": ["acme/web", "acme/api"]}) == ""
    assert work.goal_repo({}) == ""
    assert work.Work.for_goal({"created_by": ANA, "repos": ["acme/web"]}).repo == work.goal_repo(
        {"repos": ["acme/web"]}
    )
