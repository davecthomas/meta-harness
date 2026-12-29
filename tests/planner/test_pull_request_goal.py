"""A pull request goal: one pull request Muxxy did not open, which its one task reviews and fixes
(planner/pull_request_goal.py). The code host is a stand-in on
code_hosts.GitHub; no test calls GitHub."""

import random

import pytest

from meta_harness import code_hosts, db, errors, work
from meta_harness.code_hosts import OpenPull
from meta_harness.planner import goal_moves, goal_types, plans, pull_request_goal, store
from meta_harness.tasks import kinds

from .test_muxxy_devs import _people
from .test_planner import OPERATOR, REPO, migrated, registry  # noqa: F401
from .test_planning import world  # noqa: F401

PR = f"https://github.com/{REPO}/pull/12"


def _open(number: int = 12, **fields) -> OpenPull:
    base = {
        "number": number,
        "url": f"https://github.com/{REPO}/pull/{number}",
        "title": "Fix the login",
        "author": "dana",
        "branch": "dana/fix-login",
        "same_repo": True,
        "draft": False,
        "muxxys": False,
        "base": "main",
        "default_branch": "main",
    }
    return OpenPull(**{**base, **fields})


@pytest.fixture
def host(monkeypatch):
    """The repo's open pull requests and its protected branches, as the stand-in code host lists them."""
    state = {"pulls": [_open()], "protected": set(), "read": []}

    async def open_pull_requests(self, repo: str) -> list[OpenPull]:
        return list(state["pulls"])

    async def branch_protected(self, repo: str, branch: str) -> bool:
        return branch in state["protected"]

    async def read_pull_request(self, repo: str, number: int) -> code_hosts.PullRequest:
        # A pull request this stand-in no longer lists was closed without merging.
        url = f"https://github.com/{repo}/pull/{number}"
        state["read"].append(number)
        return code_hosts.PullRequest(repo=repo, number=number, url=url, state="closed", head_sha="h", merge_sha="")

    monkeypatch.setattr(code_hosts.GitHub, "open_pull_requests", open_pull_requests)
    monkeypatch.setattr(code_hosts.GitHub, "branch_protected", branch_protected)
    monkeypatch.setattr(code_hosts.GitHub, "read_pull_request", read_pull_request)
    return state


@pytest.mark.parametrize(
    ("pull", "bases", "reason"),
    [
        (_open(), set(), ""),
        (_open(draft=True), set(), ""),
        (_open(same_repo=False), set(), pull_request_goal.FROM_A_FORK),
        (_open(muxxys=True), set(), pull_request_goal.MUXXYS),
        (_open(base="release/1"), set(), pull_request_goal.NOT_INTO_DEFAULT.format(base="release/1")),
        (_open(branch="main"), set(), pull_request_goal.HEAD_IS_DEFAULT),
        (_open(), {"dana/fix-login"}, pull_request_goal.STACKED),
    ],
)
def test_a_pull_request_is_offered_unless_muxxy_could_not_push_its_fixes_to_it_alone(pull, bases, reason):
    assert pull_request_goal.why_not(pull, bases) == reason
    served = pull_request_goal.served(pull, bases)
    assert (served["offered"], served["why_not"]) == (not reason, reason)


def test_its_task_is_made_from_the_goal_and_the_goal_is_met_only_once_that_task_closed():
    goal = {"id": "g-1", "pull_request": PR, "title": "Review #12: Fix the login", "statement": "Check the errors."}

    fields = pull_request_goal.task_fields(goal)

    assert fields == {
        "repo": REPO,
        "task_type": "feature",
        "title": "Review and fix #12: Fix the login",
        "description": "Check the errors.",
        "acceptance_checks": [],
        "pr_url": PR,
    }
    task = {"id": "t-1", "kind": kinds.PULL_REQUEST, "external_ref": pull_request_goal.task_ref("g-1")}
    assert pull_request_goal.its_task(goal, [{"id": "t-0", "kind": ""}, task]) == task
    assert not pull_request_goal.met(goal, [{**task, "status": "canceled"}])
    assert not pull_request_goal.met(goal, [{**task, "status": "ready"}])
    assert pull_request_goal.met(goal, [{**task, "status": "closed"}])
    assert len(pull_request_goal.goal_title(12, "x" * 200)) == pull_request_goal.GOAL_TITLE_CHARS
    assert pull_request_goal.task_kind({**goal, "goal_type": "pull_request"}) == kinds.PULL_REQUEST


def test_a_goal_that_stops_after_comment_makes_a_task_that_only_reviews():
    goal = {
        "id": "g-2",
        "pull_request": PR,
        "title": "Review #12: Fix the login",
        "statement": "",
        "goal_type": "pull_request",
        "stops_after": "comment",
    }

    fields = pull_request_goal.task_fields(goal)

    assert pull_request_goal.task_kind(goal) == kinds.PULL_REQUEST_REVIEW
    assert (fields["title"], fields["description"]) == ("Review #12: Fix the login", "Review pull request #12.")
    task = {"id": "t-2", "kind": kinds.PULL_REQUEST_REVIEW, "external_ref": pull_request_goal.task_ref("g-2")}
    assert pull_request_goal.its_task(goal, [task]) == task
    assert pull_request_goal.met(goal, [{**task, "status": "closed"}]), "met once its review is posted"


def _fresh(host) -> str:
    """A pull request no goal holds yet, open on the stand-in host: the test database outlives a run, and an open goal
    of an earlier run holds its pull request alone."""
    number = random.randint(1000, 10**9)
    host["pulls"].append(_open(number, branch=f"dana/{number}"))
    return f"https://github.com/{REPO}/pull/{number}"


def _made(client, host, pull_request: str | None = None, **fields):
    body = {"statement": "Check the error handling.", "repos": [REPO], "stops_after": "build"}
    body["pull_request"] = pull_request or _fresh(host)
    return client.post("/v1/goals", json={**body, **fields}, headers=OPERATOR)


@pytest.mark.db
def test_a_goal_on_a_pull_request_starts_at_once_with_one_task_on_it_and_no_planning(world, host):  # noqa: F811
    client, events, _, tasks = world

    pr = _fresh(host)
    made = _made(client, host, pr)

    assert made.status_code == 201, made.text
    goal = made.json()
    assert (goal["status"], goal["pull_request"]) == ("active", pr)
    assert goal["title"].startswith("Review #") and goal["title"].endswith(": Fix the login")
    assert goal["stages"] == ["comment", "build", "merge"] and goal["stop"] == "build"
    assert goal["stage_labels"] == {
        "comment": "Review and comment",
        "build": "Review, comment, and fix",
        "merge": "Merge",
    }
    assert goal["tracker"] is None and goal["source"] == ["pull request"]
    with db.connect() as conn:
        plan = plans.latest(conn, goal["id"])
    assert plan is not None and plan["source"] == plans.PULL_REQUEST and plan["drafts"] == []
    made_tasks = [t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"]]
    assert [(t["kind"], t["pr_url"], t["task_type"]) for t in made_tasks] == [(kinds.PULL_REQUEST, pr, "feature")]
    assert "plan_approved" in [e[0] for e in events.events]
    assert not goal_moves.replannable(goal), "it never plans"
    added = client.post(f"/v1/goals/{goal['id']}/issues", json={"refs": [f"github:{REPO}#3"]}, headers=OPERATOR)
    assert added.status_code == 422, "it holds no issue"
    made_tasks[0]["status"] = "canceled"
    assert client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR).status_code == 200
    assert len([t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"]]) == 1, "never a second task"
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "active", "not met unmerged"
    assert host["read"], "a canceled task's pull request is read, in case a person reopened and merged it"
    made_tasks[0]["status"] = "closed"
    client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "met", "met once it merged"


@pytest.mark.db
def test_its_stop_decides_whether_muxxy_merges_it_whatever_its_autonomy(world, host, monkeypatch):  # noqa: F811
    client, *_ = world
    monkeypatch.setattr(pull_request_goal.muxxy_devs, "on_muxxy", lambda repos: False)

    merges = _made(client, host, stops_after="merge", autonomy="standard").json()
    leaves = _made(client, host, autonomy="full").json()

    assert merges["auto_merge"] is True, "Merge merges at Standard"
    assert leaves["auto_merge"] is False, "Review, comment, and fix leaves the merge to a person at Assertive"
    with db.connect() as conn:
        moved, _ = store.update(conn, leaves["id"], autonomy="yolo")
        assert moved["auto_merge"] is False, "autonomy leaves its merge alone"
        moved, _ = store.update(conn, leaves["id"], stops_after="merge")
        assert moved["auto_merge"] is True, "its stop moves it"


@pytest.mark.db
@pytest.mark.parametrize(
    ("stop", "words"),
    [("comment", "Review pull request #{number}."), ("build", "Review and fix pull request #{number}.")],
)
def test_a_pull_request_goal_may_leave_its_statement_out(world, host, stop, words):  # noqa: F811
    """A connected app sends only the pull request: the planner writes the words New goal sends for its stop."""
    client, _, _, _ = world
    pr = _fresh(host)
    body = {"pull_request": pr, "repos": [REPO], "stops_after": stop}

    made = client.post("/v1/goals", json=body, headers=OPERATOR)

    assert made.status_code == 201, made.text
    assert made.json()["statement"] == words.format(number=pr.rsplit("/", 1)[1])
    # An address that names no pull request is refused for what it is, not for the words it lacks.
    bad = client.post("/v1/goals", json={**body, "pull_request": "https://example.com/x"}, headers=OPERATOR)
    assert bad.status_code == 422 and "is not a GitHub pull request's address" in bad.text


@pytest.mark.db
def test_a_described_goal_still_needs_a_statement(world):  # noqa: F811
    client, _, _, _ = world
    refused = client.post("/v1/goals", json={"repos": [REPO], "modality": "feature"}, headers=OPERATOR)
    assert refused.status_code == 422 and "statement" in refused.text
    labeled = client.post("/v1/goals", json={"repos": [REPO], "label": "mh:some"}, headers=OPERATOR)
    assert labeled.status_code == 422 and "statement" in labeled.text


@pytest.mark.db
def test_a_goal_that_stops_after_comment_reviews_once_and_is_met_once_its_review_is_posted(world, host):  # noqa: F811
    client, events, _, tasks = world

    pr = _fresh(host)
    made = _made(client, host, pr, stops_after="comment", statement="Review pull request.")

    assert made.status_code == 201, made.text
    goal = made.json()
    assert (goal["stop"], goal["stage"], goal["auto_merge"]) == ("comment", "comment", False)
    assert goal["stage_labels"]["comment"] == "Review and comment"
    made_tasks = [t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"]]
    assert [(t["kind"], t["pr_url"]) for t in made_tasks] == [(kinds.PULL_REQUEST_REVIEW, pr)]
    assert made_tasks[0]["title"].startswith("Review #") and not made_tasks[0]["title"].startswith("Review and fix")
    with db.connect() as conn:
        kept, _ = store.update(conn, goal["id"], auto_merge=True)
        conn.commit()
    assert (kept["stops_after"], kept["auto_merge"]) == ("comment", False), "an older caller's merge never moves it"
    made_tasks[0].update(status="closed", reason_kind="pull_reviewed")
    client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "met"
    met = [e[1] for e in events.events if e[0] == "goal_met" and e[1]["goal_id"] == goal["id"]]
    assert [m["reason"] for m in met] == ["Muxxy posted its review"]


@pytest.mark.db
def test_a_pull_request_it_cannot_work_on_alone_is_refused_with_why(world, host, monkeypatch):  # noqa: F811
    client, *_ = world

    fork = _fresh(host)
    host["pulls"][-1] = _open(int(fork.rsplit("/", 1)[1]), same_repo=False)
    assert pull_request_goal.FROM_A_FORK in _made(client, host, fork).text
    guarded = _fresh(host)
    host["protected"] = {host["pulls"][-1].branch}
    assert pull_request_goal.PROTECTED in _made(client, host, guarded).text
    assert "not among the open pull requests" in _made(client, host, f"https://github.com/{REPO}/pull/99").text
    assert "leave out the label" in _made(client, host, label="bugs").text
    pr = _fresh(host)
    first = _made(client, host, pr)
    assert first.status_code == 201, first.text
    second = _made(client, host, pr)
    assert second.status_code == 422 and "already working on this pull request" in second.text
    assert goal_types.adopts(first.json())


@pytest.mark.parametrize(
    ("role", "merges"),
    [
        ("admin", "When it's ready, you can merge it yourself."),
        ("muxxy_dev", "When it's ready, Muxxy asks a sysadmin to merge it."),
        ("user", "When it's ready, Muxxy asks a sysadmin to merge it."),
    ],
)
@pytest.mark.parametrize(
    ("made", "stops"),
    [
        (False, "Stop after Review, comment, and fix instead."),
        (True, "This goal still stops after Review, comment, and fix."),
    ],
)
def test_on_muxxys_own_repo_it_never_merges_and_says_who_can(monkeypatch, role, merges, made, stops):
    monkeypatch.setattr(pull_request_goal.muxxy_devs, "on_muxxy", lambda repos: True)

    with work.Work.as_user("pat@example.com", role).run():
        pull_request_goal.refuse_merge_on_own([REPO], "comment", made)
        pull_request_goal.refuse_merge_on_own([REPO], "build", made)
        with pytest.raises(errors.YoursToFix) as refused:
            pull_request_goal.refuse_merge_on_own([REPO], "merge", made)

    assert str(refused.value) == (
        "Sorry, Muxxy can't merge this pull request by itself, because Muxxy didn't open it and it changes Muxxy's own "
        f"code. {stops} {merges}"
    )


@pytest.fixture
def on_muxxys_own_repo(monkeypatch):
    """REPO is Muxxy's own repo, and the operator is a sysadmin, so nothing else refuses them a goal there."""
    monkeypatch.setattr(pull_request_goal.muxxy_devs, "own_repo", lambda: REPO)
    _people(("dave", "admin", False, "active"))
    yield
    _people()


@pytest.mark.db
def test_a_pull_request_goal_on_muxxys_own_repo_is_made_only_with_a_stop_before_the_merge(
    world,  # noqa: F811
    host,
    on_muxxys_own_repo,
):
    client, *_ = world
    pr = _fresh(host)

    refused = _made(client, host, pr, stops_after="merge")

    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"].startswith("Sorry, Muxxy can't merge this pull request by itself")
    with db.connect() as conn:
        saved = conn.execute("SELECT id FROM planner.goal WHERE pull_request = %s", (pr,)).fetchall()
    assert saved == [], "a refused request saves no goal"
    made = _made(client, host, pr, stops_after="build")
    assert made.status_code == 201, made.text


@pytest.mark.db
def test_no_edit_turns_merging_on_for_a_pull_request_on_muxxys_own_repo(world, host, on_muxxys_own_repo):  # noqa: F811
    client, *_ = world
    goal = _made(client, host, stops_after="build").json()

    refused = client.patch(f"/v1/goals/{goal['id']}", json={"auto_merge": True, "title": "New"}, headers=OPERATOR)

    assert refused.status_code == 422, refused.text
    assert "This goal still stops after Review, comment, and fix." in refused.json()["detail"]
    with db.connect() as conn:
        with pytest.raises(errors.YoursToFix):
            store.update(conn, goal["id"], stops_after="merge")
        # The pull request is still on Muxxy's own repo, whatever repos the goal names since.
        conn.execute("UPDATE planner.goal SET repos = '{acme/other}' WHERE id = %s", (goal["id"],))
        with pytest.raises(errors.YoursToFix):
            store.update(conn, goal["id"], auto_merge=True)
        conn.rollback()
    now = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert (now["stop"], now["auto_merge"], now["title"]) == ("build", False, goal["title"]), "nothing of it is saved"
    renamed = client.patch(f"/v1/goals/{goal['id']}", json={"auto_merge": False, "title": "New"}, headers=OPERATOR)
    assert renamed.status_code == 200, "any other change is saved"
    with db.connect() as conn:
        conn.execute("UPDATE planner.goal SET auto_merge = true, stops_after = 'merge' WHERE id = %s", (goal["id"],))
        kept, _ = store.update(conn, goal["id"], auto_merge=True, title="Newer")
        assert kept["title"] == "Newer", "a save that turns nothing on is no request to merge"
        off, _ = store.update(conn, goal["id"], auto_merge=False)
        assert (off["stops_after"], off["auto_merge"]) == ("build", False), "merging can always be turned off"


@pytest.mark.db
def test_the_list_serves_the_repos_open_pull_requests_with_why_each_cannot_be_picked(world, host):  # noqa: F811
    client, *_ = world
    host["pulls"] = [_open(), _open(14, branch="other/fork", same_repo=False)]

    listed = client.get(f"/v1/repos/{REPO}/pulls", headers=OPERATOR)

    assert listed.status_code == 200, listed.text
    assert [(p["number"], p["offered"], p["why_not"]) for p in listed.json()["pulls"]] == [
        (12, True, ""),
        (14, False, pull_request_goal.FROM_A_FORK),
    ]


@pytest.mark.db
def test_a_goal_reopened_after_another_took_its_pull_request_is_refused_with_why(world, host):  # noqa: F811
    client, *_ = world
    pr = _fresh(host)
    first = _made(client, host, pr).json()
    with db.connect() as conn:
        store.update(conn, first["id"], status="canceled")
        conn.commit()
    second = _made(client, host, pr)
    assert second.status_code == 201, second.text

    reopened = client.post(f"/v1/goals/{first['id']}/reopen", headers=OPERATOR)

    assert reopened.status_code == 422 and "already working on this pull request" in reopened.text, reopened.text


def test_only_a_branch_muxxy_opened_counts_as_muxxys_whole_change():
    assert code_hosts.github.muxxys_branch("mh/VL-12-t-1") and not code_hosts.github.muxxys_branch("dana/fix-login")
    refused = "! [rejected]        dana/fix-login -> dana/fix-login (stale info)"
    assert code_hosts.github.STALE_LEASE.search(refused)
    assert not code_hosts.github.STALE_LEASE.search("refusing to allow a GitHub App to create or update workflow")
