# Created by the meta-harness in run t-807c97893332:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A goal with no repos gets them picked by a model before it is planned, over a fake model and a fake list of
the owner's repos. No model, no GitHub and no run is called."""

import asyncio
from collections.abc import Awaitable, Callable
from types import SimpleNamespace

import pytest

from meta_harness import ai, db, errors, github_user
from meta_harness.planner import actions, plan_pass, planning, reach, repo_pick, store
from meta_harness.planner.tracker import Issue

from .test_plan_pass import _MADE, _passes, _planning_tasks
from .test_plan_pass import _only_this_tests_goals  # noqa: F401
from .test_planner import OPERATOR, migrated, registry  # noqa: F401
from .test_planning import REPO, _feature
from .test_planning import world  # noqa: F401
from .test_unusable_answers import gateway  # noqa: F401

OTHER = "davecthomas/ai-api-unified"


def _repo(name: str, access: str = "write", pushed: str = "2026-01-01T00:00:00Z") -> dict:
    return {"name": name, "description": "d", "language": "Python", "pushed_at": pushed, "access": access}


class Model:
    """A fake model: answers what it is told to and counts its calls."""

    def __init__(self) -> None:
        self.answer: list[dict] = []
        self.placed: dict = {"repo": "", "reason": ""}
        self.fail: Exception | None = None
        self.calls: list[tuple] = []

    async def ask(self, who, job, model, system, prompt, schema, **more):
        self.calls.append((who, job, str(prompt)))
        if self.fail:
            raise self.fail
        # One answer serves both questions: the repos a goal needs, and the one repo an issue's work is done in.
        answer = ai.Answer(data={"repos": self.answer, **self.placed}, model=model, usd="0", raw={})
        # An answer the caller's check rejects each time ends as `ai.ask` ends it.
        if check := more.get("check"):
            wrong = check(answer.data)
            if wrong := await wrong if isinstance(wrong, Awaitable) else wrong:
                raise ai.UnusableAnswer(wrong, answer)
        return answer


@pytest.fixture
def model(monkeypatch):
    fake = Model()
    monkeypatch.setattr(repo_pick.ai, "ask", fake.ask)
    return fake


@pytest.fixture
def offered(monkeypatch):
    """The owner's reachable repos, which a test replaces or makes unreadable."""
    state = SimpleNamespace(repos=[_repo(REPO), _repo(OTHER, pushed="2026-02-01T00:00:00Z")], error=None)

    async def fake(identity, transport=None):
        if state.error:
            raise state.error
        return {"repos": state.repos}

    monkeypatch.setattr(reach, "offered", fake)
    return state


def _without_repos(client, tasks, goal: dict) -> dict:
    """The goal as a goal with no repos and no planning run leaves it."""
    for task in _planning_tasks(tasks, goal):
        del tasks.tasks[task["id"]]
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.goal SET repos = '{}', repo_reasons = NULL, plan_task_id = NULL WHERE id = %s",
            (goal["id"],),
        )
    return client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()


def _made(client, tasks) -> dict:
    goal = _feature(client)
    _MADE.add(goal["id"])
    return _without_repos(client, tasks, goal)


def test_pick_keeps_only_the_repos_it_was_offered(model, offered):
    model.answer = [
        {"name": OTHER, "reason": "It holds the library."},
        {"name": "someone/else", "reason": "Not listed."},
    ]

    picked = asyncio.run(repo_pick.pick({"id": "g-1", "title": "t", "statement": "s", "owner": "dave"}))

    assert list(picked) == [OTHER] and picked[OTHER]
    who, job, prompt = model.calls[0]
    assert job == "write" and prompt.index(OTHER) < prompt.index(REPO), "the most recent push is listed first"


UNLISTED, ALSO_UNLISTED = "someone/else", "davecthomas/ai-api-unifed"
GOAL = {"id": "g-1", "title": "t", "statement": "s", "owner": "dave"}
Ask = Callable[[list[dict]], Awaitable[list[str]]]


def _names(*names: str) -> dict:
    """An answer that names these repos for a goal, and the first of them for an issue."""
    picked = [{"name": name, "reason": "It holds the library."} for name in names]
    return {"repos": picked, "repo": names[0] if names else "", "reason": "It holds the library."}


async def _picked(repos: list[dict]) -> list[str]:
    return list(await repo_pick.pick(GOAL))


async def _placed(repos: list[dict]) -> list[str]:
    placed = await repo_pick.place(GOAL, _issue("jira:AGAIN-1"), repos)
    return [placed[0]] if placed else []


@pytest.mark.parametrize(
    ("ask", "first", "wrong"),
    [
        (_picked, _names(UNLISTED), f'The list has no repo named "{UNLISTED}".'),
        (
            _picked,
            _names(UNLISTED, REPO, ALSO_UNLISTED, UNLISTED),
            f'The list has no repo named "{UNLISTED}" or "{ALSO_UNLISTED}".',
        ),
        (_placed, _names(UNLISTED), f'The list has no repo named "{UNLISTED}".'),
    ],
    ids=["pick", "pick, some listed", "place"],
)
def test_a_model_that_names_a_repo_not_listed_is_asked_again_with_that_name(
    gateway: Callable,  # noqa: F811
    offered: SimpleNamespace,
    ask: Ask,
    first: dict,
    wrong: str,
) -> None:
    asked, _ = gateway(first, _names(OTHER))

    assert asyncio.run(ask(offered.repos)) == [OTHER]

    assert len(asked) == 2 and wrong not in asked[0]["prompt"]
    assert f"- {wrong} Name a repo exactly as listed, or name none when none fits." in asked[1]["prompt"]


@pytest.mark.parametrize(
    ("ask", "answers", "kept"),
    [
        (_picked, [*[_names(UNLISTED, REPO)] * (ai.ASKS - 1), _names(UNLISTED, OTHER)], [REPO, OTHER]),
        # What one ask gave before the model was asked again: the listed repo of its first answer.
        (_picked, [_names(REPO, UNLISTED), *[_names(ALSO_UNLISTED)] * (ai.ASKS - 1)], [REPO]),
        (_placed, [*[_names(UNLISTED, REPO)] * (ai.ASKS - 1), _names(UNLISTED, OTHER)], []),
    ],
    ids=["pick", "pick, listed only in the first answer", "place"],
)
def test_when_the_asks_run_out_the_listed_repos_of_every_answer_count_for_a_goal_and_none_for_an_issue(
    gateway: Callable,  # noqa: F811
    offered: SimpleNamespace,
    ask: Ask,
    answers: list[dict],
    kept: list[str],
) -> None:
    asked, _ = gateway(*answers)

    assert asyncio.run(ask(offered.repos)) == kept and len(asked) == ai.ASKS


# An answer that says no repo fits: no item, or one item with a blank name.
NONE_FITS = [_names(), {"repos": [{"name": " ", "reason": "No listed repo fits."}], "repo": " ", "reason": "None."}]


@pytest.mark.parametrize("ask", [_picked, _placed], ids=["pick", "place"])
@pytest.mark.parametrize("answer", NONE_FITS, ids=["no item", "a blank name"])
def test_an_answer_that_no_repo_fits_is_taken_at_once(
    gateway: Callable,  # noqa: F811
    offered: SimpleNamespace,
    ask: Ask,
    answer: dict,
) -> None:
    asked, _ = gateway(answer)

    assert asyncio.run(ask(offered.repos)) == [] and len(asked) == 1


def test_the_model_is_told_of_a_few_unlisted_names_each_once_and_cut_short() -> None:
    check = repo_pick._only_listed({REPO}, lambda data: data["names"])
    long = "x" * (repo_pick.NAME_CHARS + 50)

    same = check({"names": [f"{long}{n}" for n in range(60)]})
    many = check({"names": [REPO, "a/1", "a/2", "a/3", "a/4", "a/1"]})

    assert same is not None and same.count('"') == 2 and long[: repo_pick.NAME_CHARS] in same and long not in same
    assert many is not None and many.startswith('The list has no repo named "a/1" or "a/2" or "a/3".')


def test_pick_offers_only_writable_repos(model, offered):
    offered.repos = [_repo(REPO, access="read"), _repo(OTHER)]
    model.answer = [{"name": REPO, "reason": "r"}]

    assert asyncio.run(repo_pick.pick({"id": "g-1", "statement": "s", "owner": "dave"})) == {}
    assert REPO not in model.calls[0][2]


def test_an_unreadable_github_connection_says_to_connect_github(model, offered):
    offered.error = github_user.GitHubUserError("you have not connected GitHub", reconnect=True)

    with pytest.raises(planning.PlanError, match="Connect GitHub"):
        asyncio.run(repo_pick.pick({"id": "g-1", "statement": "s", "owner": "dave"}))
    assert model.calls == []


def test_a_step_that_waited_for_the_goal_plans_it_as_it_is_now_and_pays_for_no_second_pick(world, model, offered):  # noqa: F811
    """A request and the turn its change wakes take the goal one at a time, and the second plans the goal as the
    first left it. Planned from the row it was handed before it waited, a goal whose owner was already asked to
    choose its repos had a model paid to pick them again."""
    client, _, _, tasks = world
    goal = _made(client, tasks)
    [before] = [row for row in client.app.state.planning_goals() if row["id"] == goal["id"]]
    assert before["repos"] == [] and before["repo_reasons"] is None
    with db.connect(autocommit=True) as conn:
        # Whoever held the goal first found no repo for it, and asked its owner.
        conn.execute("UPDATE planner.goal SET repo_reasons = '{}' WHERE id = %s", (goal["id"],))

    asyncio.run(client.app.state.plan_turn(before))

    assert model.calls == [] and _planning_tasks(tasks, goal) == []


def test_the_pass_saves_the_picked_repos_before_it_plans_in_them(world, model, offered):  # noqa: F811
    client, events, _, tasks = world
    goal = _made(client, tasks)
    assert goal["repos"] == []
    model.answer = [{"name": OTHER, "reason": "It holds the library."}]

    _passes(client)

    saved = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert saved["repos"] == [OTHER] and list(saved["repo_reasons"]) == [OTHER]
    [task] = _planning_tasks(tasks, goal)
    assert task["repo"] == OTHER
    changed = [p for t, p in events.events if t == "goal_changed" and p["goal_id"] == goal["id"]]
    assert any("repos" in p["changes"] and OTHER in (p["changes"]["repos"]["to"] or "") for p in changed)


def test_a_model_failure_starts_no_planning_task_and_the_next_pass_tries_again(world, model, offered):  # noqa: F811
    client, _, _, tasks = world
    goal = _made(client, tasks)
    model.fail = repo_pick.errors.OutsideError("the model did not answer")

    _passes(client, 2)

    assert _planning_tasks(tasks, goal) == [] and len(model.calls) == 2
    model.fail, model.answer = None, [{"name": REPO, "reason": "It is the product."}]
    _passes(client)
    assert [t["repo"] for t in _planning_tasks(tasks, goal)] == [REPO]


def test_an_answer_with_no_listed_repo_asks_the_owner_and_the_model_is_not_asked_again(world, model, offered):  # noqa: F811
    client, _, _, tasks = world
    goal = _made(client, tasks)
    model.answer = [{"name": "someone/else", "reason": "Not listed."}]

    _passes(client, 3)

    saved = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert saved["repos"] == [] and saved["repo_reasons"] == {}
    assert len(model.calls) == 1 and _planning_tasks(tasks, goal) == []
    found = actions.for_goal({**saved, "label": "mh:x"}, [], [])
    assert [n["action"] for n in found] == ["no_repo_found"]
    assert found[0]["asks"] == actions.ASKS["no_repo_found"] and found[0]["what"]
    assert plan_pass.first_run_missing(saved)


def _picks(model) -> int:
    """How many times the model was asked for a goal's repos: the writing pass over its reasons is another call."""
    return sum("--- repos the owner can push to" in prompt for _, _, prompt in model.calls)


def _labelless(goal: dict, tracker=None, number: int | None = None) -> str | None:
    """The goal with no label, holding one issue in REPO picked by ref when a number is given."""
    ref = tracker.add(REPO, number) if tracker is not None and number is not None else None
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET label = NULL WHERE id = %s", (goal["id"],))
        if ref:
            store.add_refs(conn, goal["id"], [(ref, REPO)])
    return ref


def test_a_goal_keeps_its_picked_issues_through_its_repo_pick(world, model, offered):  # noqa: F811
    client, _, tracker, tasks = world
    goal = _made(client, tasks)
    ref = _labelless(goal, tracker, 7_000_000 + abs(hash(goal["id"])) % 10**6)
    model.answer = [{"name": OTHER, "reason": "It holds the library."}]

    _passes(client, 2)

    saved = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert saved["repos"] == [REPO, OTHER], "the repo of its picked issue first, then the model's"
    assert saved["repo_reasons"][REPO] == repo_pick.HOLDS_PICKED
    with db.connect(autocommit=True) as conn:
        assert [link["ref"] for link in store.links(conn, goal["id"])] == [ref]
    assert _picks(model) == 1, "a saved pick is not made again"
    assert [t["repo"] for t in _planning_tasks(tasks, goal)] == [REPO]


def test_a_pick_the_store_refuses_asks_the_owner_and_the_model_is_not_asked_again(world, model, offered):  # noqa: F811
    client, _, _, tasks = world
    goal = _made(client, tasks)
    # No label and no picked issue: the store refuses every set of repos for it.
    _labelless(goal)
    model.answer = [{"name": OTHER, "reason": "It holds the library."}]

    _passes(client, 3)

    saved = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert saved["repos"] == [] and saved["repo_reasons"] == {}
    assert _picks(model) == 1 and _planning_tasks(tasks, goal) == []
    assert [n["action"] for n in actions.for_goal(saved, [], [])] == ["no_repo_found"]


def test_a_sysadmin_goal_gets_no_repo_pick(world, model, offered):  # noqa: F811
    client, _, _, tasks = world
    goal = _made(client, tasks)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET audience = 'sysadmin' WHERE id = %s", (goal["id"],))
    model.answer = [{"name": OTHER, "reason": "It holds the library."}]

    _passes(client, 2)

    assert model.calls == [] and _planning_tasks(tasks, goal) == []


def _issue(ref: str, title: str = "The console shows a stale count", body: str = "Fix the count.") -> Issue:
    return Issue(ref=ref, repo="", number=1, title=title, body=body, labels=[], state="open")


def _earlier_issue(goal: dict, ref: str, repo: str, title: str, task_id: str | None) -> None:
    """An issue the goal holds from before, in `repo`, with the task it became when it became one."""
    with db.connect(autocommit=True) as conn:
        store.add_refs(conn, goal["id"], [(ref, repo)])
        conn.execute("UPDATE planner.issue_link SET title = %s, task_id = %s WHERE ref = %s", (title, task_id, ref))


def test_place_names_one_listed_repo_and_shows_where_the_projects_earlier_issues_went(world, model, offered):  # noqa: F811
    client, *_ = world
    goal = _feature(client)
    key = f"PLACE{abs(hash(goal['id'])) % 10**8}"
    _earlier_issue(goal, f"jira:{key}-1", REPO, "The planner counts a task twice", "t-1")
    _earlier_issue(goal, f"jira:{key}-2", REPO, "A page shows an old status", "t-2")
    _earlier_issue(goal, f"jira:{key}-3", OTHER, "Never ran, so it says nothing", None)
    _earlier_issue(goal, f"jira:OTHERS{key}-1", OTHER, "Another project's issue", "t-3")
    model.placed = {"repo": REPO, "reason": "Its project's earlier issues were done there."}

    placed = asyncio.run(repo_pick.place(goal, _issue(f"jira:{key}-9"), offered.repos))

    assert placed == (REPO, "Its project's earlier issues were done there.")
    # The reason then goes through the writing pass, which is another call.
    [prompt] = [prompt for _, job, prompt in model.calls if job == "write"]
    assert "The console shows a stale count" in prompt and "Fix the count." in prompt
    assert prompt.index(OTHER) < prompt.index(REPO), "the most recent push is listed first"
    assert '"issues": 2' in prompt and "The planner counts a task twice" in prompt
    assert "Never ran" not in prompt, "an issue that made no task says nothing of where work belongs"
    assert "Another project's issue" not in prompt


def test_place_shows_only_the_owners_own_earlier_issues(world, model, offered):  # noqa: F811
    client, *_ = world
    mine, theirs = _feature(client), _feature(client)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET owner = 'someone@example.com' WHERE id = %s", (theirs["id"],))
    key = f"OWN{abs(hash(mine['id'])) % 10**8}"
    _earlier_issue(theirs, f"jira:{key}-1", OTHER, "Another person's issue", "t-1")
    model.placed = {"repo": REPO, "reason": "It fits."}

    asyncio.run(repo_pick.place(mine, _issue(f"jira:{key}-9"), offered.repos))

    [prompt] = [prompt for _, job, prompt in model.calls if job == "write"]
    assert "Another person's issue" not in prompt, "a goal's own work reads every row, so this read is the owner's"


def test_place_answers_none_for_a_repo_that_was_not_offered_or_no_repo(model, offered):
    goal = {"id": "g-1", "title": "t", "statement": "s", "owner": "dave"}
    model.placed = {"repo": "someone/else", "reason": "Not listed."}
    assert asyncio.run(repo_pick.place(goal, _issue("jira:NONE-1"), offered.repos)) is None
    model.placed = {"repo": "", "reason": ""}
    assert asyncio.run(repo_pick.place(goal, _issue("jira:NONE-1"), offered.repos)) is None
    asked = len(model.calls)
    assert asyncio.run(repo_pick.place(goal, _issue("jira:NONE-1"), [])) is None and len(model.calls) == asked, (
        "with no repo to offer, no model is asked"
    )


def test_a_model_failure_while_placing_names_the_issue(model, offered):
    model.fail = errors.OutsideError("the model did not answer")
    with pytest.raises(planning.PlanError, match="jira:NONE-2"):
        asyncio.run(repo_pick.place({"id": "g-1", "owner": "dave"}, _issue("jira:NONE-2"), offered.repos))


def test_a_refs_project_is_how_its_trackers_refs_start():
    assert repo_pick.project_prefix("jira:VL-15546") == "jira:VL-"
    assert repo_pick.project_prefix("jira:MY-TEAM-7") == "jira:MY-TEAM-"
    assert repo_pick.project_prefix("other:12") == "other:"


def test_check_settings_accepts_the_shipped_settings():
    repo_pick.check_settings()
    assert repo_pick.settings()["max_repos"] == 200


def test_place_gives_the_model_the_goals_repos(model, offered):  # noqa: F811
    goal = {"id": "g-1", "title": "t", "statement": "s", "owner": "dave", "repos": [REPO]}
    model.placed = {"repo": REPO, "reason": "The goal works there."}
    placed = asyncio.run(repo_pick.place(goal, _issue("jira:GOAL-1"), offered.repos))
    assert placed is not None and placed[0] == REPO
    [prompt] = [prompt for _, job, prompt in model.calls if job == "write"]
    assert f'the repos the goal already works in, as JSON; empty when it has none ---\n["{REPO}"]' in prompt


def test_place_sends_an_empty_list_for_a_goal_with_no_repos(model, offered):  # noqa: F811
    goal = {"id": "g-1", "title": "t", "statement": "s", "owner": "dave", "repos": []}
    model.placed = {"repo": REPO, "reason": "It fits."}
    assert asyncio.run(repo_pick.place(goal, _issue("jira:GOAL-2"), offered.repos)) is not None
    [prompt] = [prompt for _, job, prompt in model.calls if job == "write"]
    assert "empty when it has none ---\n[]\n" in prompt
