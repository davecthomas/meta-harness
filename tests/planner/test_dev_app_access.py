"""Whose GitHub access a goal uses on Muxxy's own repo and off it (meta_harness.acting, planner/dev_repo.py): a Muxxy
dev's goal on Muxxy's repo works as the GitHub App and never reads the dev's token, and nobody but a sysadmin works
under a sysadmin's name. No test calls GitHub."""

import asyncio
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meta_harness import acting, code_hosts, db, github_user, outbound, owners, work
from meta_harness.planner import dev_repo, github_api, label_watch, muxxy_devs, reach, store
from meta_harness.planner.service import create_app
from meta_harness.planner.tracker import TrackerError
from meta_harness.trackers import github as github_tracker

from .test_github_connection import Repos, configured  # noqa: F401
from .test_muxxy_devs import OWN, _people
from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker

pytestmark = pytest.mark.db

ROOT, PAT, ANA = "root@example.com", "pat@example.com", "ana@example.com"
OTHER = "acme/api"


class Apps:
    """The GitHub App, which records each call and token it is asked for."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.answers: dict[str, object] = {}

    def app_for(self, repo: str) -> str:
        return "app"

    async def call(self, repo: str, permissions: dict, method: str, path: str, **kwargs: object) -> object:
        self.calls.append(("app", method, path))
        return self.answers.get(f"{method} {path}", {})

    async def token(self, repo: str, permissions: dict) -> str:
        self.calls.append(("app", "TOKEN", repo))
        return "ghs_app"

    async def may(self, repo: str, permission: str) -> bool:
        return permission == "workflows"


class People:
    """The people's own connections, which record each call and token they are asked for."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def token(self, who: str) -> str:
        self.calls.append((who, "TOKEN", ""))
        return f"gho_{who}"

    async def call(self, who: str, method: str, path: str, **kwargs: object) -> object:
        self.calls.append((who, method, path))
        return {}


@pytest.fixture
def team(migrated, registry, configured, monkeypatch):  # noqa: F811
    """A sysadmin, a Muxxy dev and a user, each with a working GitHub connection, on a deployment whose own repo is
    acme/muxxy."""
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: OWN)
    monkeypatch.setattr(dev_repo, "_kept", None)
    acting._held.clear()
    reach._held.clear()
    _people((ROOT, "admin", False, "active"), (PAT, "user", True, "active"), (ANA, "user", False, "active"))
    settings = github_user.settings()
    assert settings is not None
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.github_connection")
        for who, login in ((ROOT, "root-gh"), (PAT, "pat-gh"), (ANA, "ana-gh")):
            conn.execute(
                "INSERT INTO planner.github_connection (identity, login, state, scopes, token) "
                "VALUES (%s, %s, 'connected', 'repo,workflow', %s)",
                (who, login, github_user.encrypt(settings, "gho_secret_token")),
            )
    yield
    acting._held.clear()
    reach._held.clear()


@pytest.fixture
def github(team, monkeypatch):
    """The App and the people's connections, each recording what it was asked."""
    apps, people = Apps(), People()
    monkeypatch.setattr(code_hosts.github, "apps", lambda: apps)
    monkeypatch.setattr(acting, "call", people.call)
    monkeypatch.setattr(acting, "token", people.token)
    return apps, people


@pytest.fixture
def client(team):
    events = Events()
    app = create_app(
        events, WritingTracker(), FakeTasks(), operator_keys={"op-key": ROOT, "ci-key": "ci"},
        service_keys={"svc": "console"}, sweep_seconds=0, titler=_no_title, github_transport=Repos(),
    )  # fmt: skip
    with TestClient(app) as made:
        yield made


def as_person(who: str, role: str = "user") -> dict[str, str]:
    return {"Authorization": "Bearer svc", "X-MH-Actor": who, "X-MH-Role": role}


def goal_of(owner: str, repos: list[str], acts_as: str | None = None) -> dict:
    """A goal with this owner in the store, which records that it acts as acts_as, or its owner."""
    with db.connect(autocommit=True) as conn:
        made = store.create(conn, owner, store.NewGoal(statement="Fix it", repos=repos, label="x"))
        conn.execute("UPDATE planner.goal SET acts_as = %s WHERE id = %s", (acts_as or owner, made["id"]))
        acting._held.clear()
        return store.get(conn, made["id"])


@pytest.mark.parametrize(
    ("owner", "acts_as", "repo", "uses"),
    [
        (PAT, PAT, OWN, ""),
        (PAT, PAT, OTHER, PAT),
        (ANA, ANA, OTHER, ANA),
        # The sysadmin's own goals keep their name on every repo.
        (ROOT, ROOT, OWN, ROOT),
        (ROOT, ROOT, OTHER, ROOT),
        # Nobody else's goal acts as the sysadmin, whatever it recorded.
        (PAT, ROOT, OWN, ""),
        (PAT, ROOT, OTHER, PAT),
        (ANA, ROOT, OTHER, ANA),
        # Nor does the sysadmin's own goal on Muxxy's repo act as anyone else.
        (ROOT, PAT, OWN, ""),
    ],
)
def test_the_one_read_rule_says_whose_github_access_a_goal_uses(team, owner, acts_as, repo, uses):
    goal = {"id": "g-1", "owner": owner, "acts_as": acts_as, "repos": [repo]}
    assert acting.of(goal) == uses
    assert work.Work.for_goal(goal).acts_as == uses
    kept = goal_of(owner, [repo], acts_as)
    assert acting.of(kept) == uses and acting.of_goal(kept["id"]) == uses
    assert acting.of_task_row({"goal_id": kept["id"], "caller": ROOT}) == uses, "a goal's task asks its goal alone"
    assert kept["acts_as"] == acts_as, "the stored value stays as it is"


def test_a_former_devs_goal_on_muxxys_repo_still_never_uses_their_token(team):
    goal = goal_of(PAT, [OWN])
    _people((ROOT, "admin", False, "active"), (PAT, "user", False, "active"))
    acting._held.clear()
    assert acting.of(goal) == "" and acting.of_goal(goal["id"]) == ""


def test_a_task_of_no_goal_acts_as_the_sysadmin_its_operator_key_names_and_as_the_app_for_any_other_label(team):
    assert acting.of_task_row({"goal_id": None, "caller": ROOT}) == ROOT
    assert acting.of_task_row({"goal_id": None, "caller": ROOT.upper()}) == ROOT
    for label in (PAT, ANA, "ci", "planner", "", None):
        assert acting.of_task_row({"goal_id": None, "caller": label}) == "", label
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.github_connection WHERE identity = %s", (ROOT,))
    assert acting.of_task_row({"goal_id": None, "caller": ROOT}) == "", "with no connection, the App"


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


async def _published(tmp_path: Path, goal: dict) -> None:
    """Publishes a change for the goal to its repo, whose git remote is a folder here in place of GitHub."""
    origin, seed = tmp_path / "origin.git", tmp_path / "seed"
    _git("init", "--quiet", "--bare", "--initial-branch=main", str(origin), cwd=tmp_path)
    _git("init", "--quiet", "--initial-branch=main", str(seed), cwd=tmp_path)
    (seed / "README.md").write_text("one\n")
    _git("add", "--all", cwd=seed)
    _git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "--quiet", "-m", "one", cwd=seed)
    _git("push", "--quiet", str(origin), "main", cwd=seed)
    workspace, git_dir = tmp_path / "workspace", tmp_path / "git"
    _git("clone", "--quiet", f"--separate-git-dir={git_dir}", str(origin), str(workspace), cwd=tmp_path)
    (workspace / "README.md").write_text("two\n")
    said = outbound.Context(outbound.GITHUB, outbound.COMMENT, outbound.FIXED)
    with work.Work.for_goal(goal).run():
        made = await code_hosts.of().publish(
            repo=OWN, workspace=workspace, git_dir=git_dir, branch="mh/t-1",
            title=await outbound.prepare("Fix it", outbound.Context(outbound.GITHUB, outbound.TITLE, outbound.FIXED)),
            body=await outbound.prepare("What it does.", said), commit_message="Fix it",
            pr_record=tmp_path / "pull-request.md",
        )  # fmt: skip
    assert made is not None and made.created


async def test_a_muxxy_devs_goal_on_muxxys_repo_pushes_and_opens_its_pull_request_as_the_app(github, tmp_path):
    apps, people = github
    apps.answers[f"POST /repos/{OWN}/pulls"] = {"number": 7, "html_url": f"https://github.com/{OWN}/pull/7"}

    await _published(tmp_path, goal_of(PAT, [OWN]))

    assert ("app", "TOKEN", OWN) in apps.calls, "the push is made with the App's token"
    assert ("app", "POST", f"/repos/{OWN}/pulls") in apps.calls
    assert people.calls == [], "the dev's token is never read"


async def test_the_sysadmins_goal_opens_and_merges_its_pull_request_with_their_connection(
    github, tmp_path, monkeypatch
):
    apps, people = github

    async def call(who: str, method: str, path: str, **kwargs: object) -> object:
        people.calls.append((who, method, path))
        made = {"number": 7, "html_url": f"https://github.com/{OWN}/pull/7", "sha": "m1"}
        return made if method in ("POST", "PUT") else {}

    monkeypatch.setattr(acting, "call", call)
    await _published(tmp_path, goal_of(ROOT, [OWN]))
    for repo in (OWN, OTHER):
        with work.Work.for_goal(goal_of(ROOT, [repo])).run():
            assert (await code_hosts.of().merge_pull_request(repo, 7, "h1", "main"))[0] == "merged"

    assert (ROOT, "TOKEN", "") in people.calls and (ROOT, "POST", f"/repos/{OWN}/pulls") in people.calls
    assert {(ROOT, "PUT", f"/repos/{repo}/pulls/7/merge") for repo in (OWN, OTHER)} <= set(people.calls)
    assert {who for who, *_ in people.calls} == {ROOT} and apps.calls == []


async def test_work_that_names_a_muxxy_dev_reads_muxxys_repo_as_the_app_whatever_started_it(github):
    """A page a dev reads, or a call made for them with no goal behind it, names the person. On Muxxy's repo each
    still goes through the App, at the code host and at the tracker."""
    apps, people = github
    with work.Work.as_user(PAT, "muxxy_dev").acting(PAT).run():
        host = code_hosts.of()
        await host._github(OWN, code_hosts.github.READ_CODE, "GET", "/x")
        await host._token(OWN, code_hosts.github.READ_CODE)
        host.check_repo(OWN)
        await acting.github(apps, OWN, {}, "GET", "/y")
        assert people.calls == [] and [path for _, _, path in apps.calls] == ["/x", OWN, "/y"]
        await host._github(OTHER, code_hosts.github.READ_CODE, "GET", "/z")
    assert people.calls == [(PAT, "GET", "/z")], "their own access elsewhere"


async def test_a_workflow_push_on_muxxys_repo_asks_the_apps_permission_and_not_the_devs(github, monkeypatch):
    apps, people = github

    def never(who: str) -> bool:
        raise AssertionError(f"{who}'s connection was read")

    monkeypatch.setattr(acting, "may_change_workflows", never)
    with work.Work.for_goal(goal_of(PAT, [OWN])).run():
        assert await code_hosts.of().why_no_workflows(OWN) == ""


def test_every_picker_offers_a_muxxy_dev_muxxys_repo_and_a_user_still_does_not_see_it(client, monkeypatch):
    async def about(self: code_hosts.GitHub, repo: str) -> dict:
        assert self.acts_as == "", "the App reads it"
        return {"description": "Muxxy", "default_branch": "main", "pushed_at": "2026-11-26T10:00:00Z"}

    monkeypatch.setattr(code_hosts.GitHub, "about", about)
    dev, user = as_person(PAT), as_person(ANA)

    found = client.get("/v1/repos/reachable", headers=dev).json()["repos"]
    assert [(r["name"], r["access"]) for r in found] == [(OWN, "write"), (OTHER, "write"), ("acme/docs", "read")]
    assert found[0]["description"] == "Muxxy" and found[0]["default_branch"] == "main"
    offered = client.get("/v1/repos?pushable=1", headers=dev).json()["repos"]
    assert OWN in [r["name"] for r in offered], "the goal form's picker"
    assert reach.can_push(PAT, OWN) is True

    assert OWN not in [r["name"] for r in client.get("/v1/repos/reachable", headers=user).json()["repos"]]
    assert OWN not in [r["name"] for r in client.get("/v1/repos?pushable=1", headers=user).json()["repos"]]
    assert reach.can_push(ANA, OWN) is False
    # The role is the permission: taken away, the repo leaves the list at the next read, held or not.
    _people((ROOT, "admin", False, "active"), (PAT, "user", False, "active"), (ANA, "user", False, "active"))
    assert OWN not in [r["name"] for r in client.get("/v1/repos/reachable", headers=dev).json()["repos"]]
    assert reach.can_push(PAT, OWN) is False


async def test_the_list_holds_muxxys_repo_though_github_cannot_be_read(team, monkeypatch):
    asked: list[str] = []

    async def about(self: code_hosts.GitHub, repo: str) -> dict:
        asked.append(repo)
        raise code_hosts.CodeHostError("GitHub answered 502")

    monkeypatch.setattr(code_hosts.GitHub, "about", about)
    found = await reach.reachable(PAT, transport=Repos())
    assert (OWN, "write") in [(r["name"], r["access"]) for r in found["repos"]]
    await reach.reachable(PAT, transport=Repos())
    assert asked == [OWN], "a failed read is not tried again at every list"


async def test_a_labels_issues_in_muxxys_repo_are_listed_as_the_app_and_the_rest_searched_as_the_dev(
    github, monkeypatch
):
    apps, people = github
    listed, searched = [], []

    async def list_open(self: object, repo: str, label: str) -> list:
        listed.append((repo, acting.for_repo(work.current().acts_as, repo)))
        return []

    async def search(self: object, repo: str, *args: object, **kwargs: object) -> list:
        searched.append(repo)
        return []

    async def about(self: object, repo: str) -> dict:
        return {}

    monkeypatch.setattr(code_hosts.GitHub, "about", about)
    monkeypatch.setattr(github_tracker.GitHubTracker, "list_open", list_open)
    monkeypatch.setattr(github_tracker.GitHubTracker, "_search", search)
    reach._held[PAT] = (time.time(), [{"name": OTHER, "access": "write", "pushed_at": ""}])
    with work.Work.as_user(PAT, "muxxy_dev").acting(PAT).run():
        await github_tracker.GitHubTracker().list_labeled("x", [])
    assert listed == [(OWN, "")] and searched == [OTHER]


def test_a_goal_that_names_muxxys_repo_names_no_other_and_the_answer_says_what_to_do(client):
    said = "A goal that works on acme/muxxy, Muxxy's own repo, works on no other repo. Start another goal for acme/api"
    for who, headers in ((PAT, as_person(PAT)), (ROOT, as_person(ROOT, "admin")), ("the operator key", OPERATOR)):
        both = {"statement": "Fix it", "repos": [OWN, OTHER], "label": "x"}
        refused = client.post("/v1/goals", json=both, headers=headers)
        assert refused.status_code == 422 and refused.json()["detail"] == said, who

    made = goal_of(PAT, [OWN])
    changed = client.patch(f"/v1/goals/{made['id']}", json={"repos": [OWN, OTHER]}, headers=as_person(PAT))
    assert changed.status_code == 422 and changed.json()["detail"] == said
    alone = client.patch(f"/v1/goals/{made['id']}", json={"repos": [OTHER]}, headers=as_person(PAT))
    assert alone.status_code == 200, alone.text
    added = client.patch(f"/v1/goals/{made['id']}", json={"repos": [OTHER, OWN]}, headers=as_person(PAT))
    assert added.status_code == 422, "a repo added beside the ones it has is refused the same"
    # A person's default repos are no one goal's: each may be there.
    mine = client.get("/v1/me/settings", headers=as_person(PAT)).json()
    saved = client.put(
        "/v1/me/settings", json={**mine, "planner": {**mine["planner"], "repos": [OWN, OTHER]}}, headers=as_person(PAT)
    )
    assert saved.status_code == 200, saved.text


def test_the_goals_store_refuses_a_second_repo_from_any_save_but_not_from_muxxys_own_goals(team):
    """A model's pick and a label watch's save through the store alone."""
    made = goal_of(PAT, [OWN])
    with db.connect(autocommit=True) as conn:
        with pytest.raises(store.GoalError, match="Start another goal for acme/api") as refused:
            store.update(conn, made["id"], repos=[OWN, OTHER])
        assert refused.value.answers() == 422
        with pytest.raises(store.GoalError, match="works on no other repo"):
            store.create(conn, ROOT, store.NewGoal(statement="Fix it", repos=[OTHER, OWN], label="y"))
        ours = store.create(conn, owners.SYSTEM, store.NewGoal(statement="Fix it", repos=[OTHER, OWN], label="z"))
        assert ours["repos"] == [OTHER, OWN]
        # A goal that names both from before keeps them until its repos change, so its other settings still save.
        conn.execute("UPDATE planner.goal SET repos = %s WHERE id = %s", ([OWN, OTHER], made["id"]))
        kept, _ = store.update(conn, made["id"], repos=[OWN, OTHER], statement="Fix it all")
        assert kept["statement"] == "Fix it all"


def test_act_as_me_is_refused_for_a_muxxy_dev_on_muxxys_repo_and_offered_to_the_sysadmin_on_their_own(client):
    dev = as_person(PAT)
    made = goal_of(PAT, [OWN])
    at = f"/v1/goals/{made['id']}"
    refused = client.post(f"{at}/act-as-me", headers=dev)
    assert refused.status_code == 422
    assert refused.json()["detail"] == (
        "This goal works on acme/muxxy, Muxxy's own repo, as Muxxy's GitHub App, so it needs no one's GitHub access. "
        "Leave it as it is"
    )
    shown = client.get(f"{at}/acts-as", headers=dev).json()
    assert (shown["acts_as"], shown["login"], shown["can_take"]) == (None, None, False), "it works as the App"
    # The operator's key is labeled with the sysadmin's email. It opens any goal, and gives no one else its name.
    for goal in (made, goal_of(ANA, [OTHER], ANA)):
        others = client.post(f"/v1/goals/{goal['id']}/act-as-me", headers=OPERATOR)
        assert others.status_code == 422, others.text
        assert client.get(f"/v1/goals/{goal['id']}/acts-as", headers=OPERATOR).json()["can_take"] is False
    with db.connect(autocommit=True) as conn:
        assert store.get(conn, made["id"])["acts_as"] == PAT, "nothing was saved"


def test_the_label_watch_on_muxxys_repo_reads_that_repo_alone_as_the_app(github, monkeypatch):
    """With no account to search as, a search as the App would find no issue, or another repo's."""
    asked: list[tuple[str, list[str], str]] = []

    class Watched:
        async def list_labeled(self, label: str, repos: list[str]) -> list:
            asked.append((label, list(repos), work.current().acts_as))
            raise TrackerError("not now")

    monkeypatch.setattr(label_watch, "goal_tracker", lambda tracker, goal: Watched())
    goal = goal_of(PAT, [OWN])

    class Hooks:
        tracker = None

        def __getattr__(self, name: str) -> object:
            return lambda *args, **kwargs: None

    with work.Work.for_goal(goal).run():
        asyncio.run(label_watch._watch_goal(Hooks(), goal))  # type: ignore[arg-type]
    assert asked == [("x", [OWN], "")]


def test_a_connection_is_never_read_for_a_devs_goal_on_muxxys_repo(team, monkeypatch):
    """The needs a goal shows and the page's own line read no connection for it either."""
    from meta_harness.planner import needs

    monkeypatch.setattr(github_api, "row_of", lambda who: pytest.fail(f"{who}'s connection was read"))
    assert needs.missing_scopes(goal_of(PAT, [OWN])) == []
