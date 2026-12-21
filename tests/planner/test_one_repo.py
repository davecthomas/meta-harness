"""A Muxxy dev's goal works on Muxxy's own repo alone, or on none but others (planner/muxxy_devs.py why_not_together):
only a repo it adds can be refused, the answer names that repo, a model's pick never makes the pair, and nothing
changes for a goal a sysadmin owns. No model and no GitHub is called."""

import asyncio
import dataclasses

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, work
from meta_harness.planner import actions, label_watch, muxxy_devs, reach, repo_pick, store
from meta_harness.planner.service import create_app

import goal_rows

from .test_label_watch import Tasks, Tracker, _made, budgets_stop, plans_cover  # noqa: F401
from .test_muxxy_devs import _people
from .test_planner import OPERATOR, REPO, Events, _label, _no_title, _number, migrated, registry  # noqa: F401
from .test_repo_pick import _repo, model, offered  # noqa: F401

pytestmark = pytest.mark.db

ROOT, PAT = "root@example.com", "pat@example.com"
OWN, OTHER, THIRD = REPO, "davecthomas/ai-api-unified", "davecthomas/third"
ROOT_KEY = {"Authorization": "Bearer root-key"}
ONE = f"A goal that works on {OWN}, Muxxy's own repo, works on no other repo. Start another goal for "
WORKS = "This goal works on Muxxy's own repo, so it works on no other repo. Start another goal for "


@pytest.fixture
def parts(migrated, registry, monkeypatch):  # noqa: F811
    """A deployment whose own repo is REPO, with a sysadmin and a Muxxy dev. OPERATOR's key is the dev's."""
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: OWN.lower())
    _people((ROOT, "admin", False, "active"), (PAT, "user", True, "active"))
    yield Events(), Tracker(), Tasks()
    _people()


@pytest.fixture
def app(parts):
    events, tracker, tasks = parts
    keys = {"op-key": PAT, "root-key": ROOT}
    made = create_app(events, tracker, tasks, operator_keys=keys, service_keys={}, sweep_seconds=0, titler=_no_title)
    with TestClient(made):
        yield made
    work.Work.from_request(None).begin()


@pytest.fixture
def api(app):
    with TestClient(app) as client:
        yield client


def _goal(owner: str, repos: list[str], **fields: object) -> str:
    with db.connect(autocommit=True) as conn:
        return goal_rows.insert(conn, owner, repos=repos, **{"status": "paused", "label": _label(), **fields})


def _repos(goal_id: str) -> list[str]:
    with db.connect(autocommit=True) as conn:
        return store.get(conn, goal_id)["repos"]


@pytest.mark.parametrize(
    ("held", "wanted", "adding"),
    [
        # A new goal, or new repos in place of the old ones: each is being added.
        ([], [OWN, OTHER], ONE + OTHER),
        ([THIRD], [OTHER, OWN], ONE + OTHER),
        # Beside what the goal works on, only the repo it adds is named.
        ([OWN], [OWN, OTHER], WORKS + OTHER),
        ([OTHER], [OTHER, OWN], ONE + OWN),
        # A goal from before the rule that has both already.
        ([OWN, OTHER], [OWN, OTHER, THIRD], WORKS + THIRD),
        # Nothing added, or no pair: it saves.
        ([OWN, OTHER], [OTHER, OWN], ""),
        ([OWN, OTHER, THIRD], [OWN.upper(), OTHER], ""),
        ([OWN, OTHER], [OWN], ""),
        ([OWN], [OTHER], ""),
        ([OTHER], [OTHER, THIRD], ""),
    ],
)
def test_only_a_new_repo_makes_the_pair_and_the_message_names_the_one_being_added(parts, held, wanted, adding):
    assert muxxy_devs.why_not_together(PAT, wanted, held) == adding
    if adding:
        named = adding.rpartition(" for ")[2]
        assert not set(named.split(", ")) & set(held), "never a repo the goal works on"
    # A sysadmin's goal uses their connection on every repo, and nobody's goal but a dev's has two accesses.
    for owner in (ROOT, "ci", "system", "someone@example.com"):
        assert muxxy_devs.why_not_together(owner, wanted, held) == "", owner


def test_the_preview_the_change_and_the_save_refuse_a_devs_new_repo_and_save_a_list_that_adds_none(api):
    """Each place that takes a goal's repos: the preview, PATCH, the Change goal page's save and the store."""
    goal = _goal(PAT, [OWN])
    at = f"/v1/goals/{goal}"
    said = WORKS + OTHER
    preview = api.get(f"{at}/change", params={"repos": f"{OWN},{OTHER}", "label": "x"}, headers=OPERATOR)
    assert preview.json()["refused"] == [said]
    patched = api.patch(at, json={"repos": [OWN, OTHER]}, headers=OPERATOR)
    assert (patched.status_code, patched.json()["detail"]) == (422, said)
    saved = api.post(f"{at}/change", json={"fields": {"repos": [OWN, OTHER]}}, headers=OPERATOR)
    assert saved.status_code == 422 and said in str(saved.json())
    with db.connect(autocommit=True) as conn, pytest.raises(store.GoalError, match=f"Start another goal for {OTHER}"):
        store.update(conn, goal, repos=[OWN, OTHER])
    assert _repos(goal) == [OWN]

    # A goal that has both from before keeps its other changes, and lets either go.
    for remove, left in ((OTHER, [OWN]), (OWN, [OTHER])):
        both = f"/v1/goals/{_goal(PAT, [OWN, OTHER, THIRD])}"
        two = [name for name in (OWN, OTHER, THIRD) if name != THIRD]
        assert (
            api.get(f"{both}/change", params={"repos": ",".join(two), "label": "x"}, headers=OPERATOR).json()["refused"]
            == []
        )
        assert api.patch(both, json={"repos": two}, headers=OPERATOR).status_code == 200
        assert api.patch(both, json={"repos": two, "max_parallel": 2}, headers=OPERATOR).status_code == 200
        kept = [name for name in two if name != remove]
        answer = api.post(f"{both}/change", json={"fields": {"repos": kept}}, headers=OPERATOR)
        assert answer.status_code == 200, answer.text
        assert _repos(both.rpartition("/")[2]) == left


def test_a_goal_a_sysadmin_owns_names_muxxys_repo_beside_any_other_at_each_place(api):
    made = api.post(
        "/v1/goals", json={"statement": "Fix it", "repos": [OWN, OTHER], "label": _label()}, headers=ROOT_KEY
    )
    assert made.status_code == 201 and made.json()["repos"] == [OWN, OTHER], made.text
    for held, adds in ((OWN, OTHER), (OTHER, OWN)):
        goal = _goal(ROOT, [held])
        at, both = f"/v1/goals/{goal}", [held, adds]
        preview = api.get(f"{at}/change", params={"repos": ",".join(both), "label": "x"}, headers=ROOT_KEY)
        assert preview.json()["refused"] == []
        assert api.patch(at, json={"repos": both}, headers=ROOT_KEY).status_code == 200
        assert _repos(goal) == both
        saved = f"/v1/goals/{_goal(ROOT, [held])}/change"
        assert api.post(saved, json={"fields": {"repos": both}}, headers=ROOT_KEY).status_code == 200
    mine = api.get("/v1/me/settings", headers=ROOT_KEY).json()
    mine["planner"]["repos"] = [OWN, OTHER]
    assert api.put("/v1/me/settings", json=mine, headers=ROOT_KEY).status_code == 200
    # The sysadmin's key changes a dev's goal: whose goal it is decides, not who presses.
    devs = api.patch(f"/v1/goals/{_goal(PAT, [OWN])}", json={"repos": [OWN, OTHER]}, headers=ROOT_KEY)
    assert devs.status_code == 422, devs.text


def _pushes_to(monkeypatch, *names: str) -> None:
    async def offers(identity, transport=None):  # noqa: ANN001, ANN202
        return {"repos": [_repo(name) for name in names]}

    monkeypatch.setattr(reach, "offered", offers)


def _turn(app) -> None:  # noqa: ANN001
    asyncio.run(label_watch.turn(app.state.label_watch))


@pytest.fixture
def swept(app, monkeypatch):
    async def sweep_one(goal):  # noqa: ANN001, ANN202
        return type("Result", (), {"errors": []})()

    monkeypatch.setattr(app.state, "label_watch", dataclasses.replace(app.state.label_watch, sweep_one=sweep_one))


@pytest.mark.parametrize(("works_in", "named"), [(OWN, OTHER), (OTHER, OWN)])
def test_a_watched_issue_in_a_repo_a_devs_goal_cannot_add_waits_and_says_a_step_that_works(
    api, app, parts, swept, monkeypatch, works_in, named
):
    _, tracker, _ = parts
    _pushes_to(monkeypatch, OWN, OTHER)
    label = _label()
    goal = _made(api, label, repos=[works_in])
    ref = tracker.jira(f"WATCH-{_number()}", label, body=f"Fix it.\n\nRepo: {named}\n")

    _turn(app)

    with db.connect(autocommit=True) as conn:
        link = store.link(conn, ref)
    assert link is not None and link["goal_id"] == goal["id"]
    assert (link["held_kind"], link["held_repo"]) == (store.NO_REPO, named), "the repo is a fact, not words to match"
    shown = actions.held_view(link)["held_said"]
    said = (
        f"This issue's work is in {named}, and a goal on Muxxy's own repo works on no other repo. Remove the issue "
        f"from this goal, then pick it in a new goal for {named}."
    )
    assert shown["text"] == said, "the card says the step, which it hides for any other reason Muxxy wrote"
    assert set(shown["wordings"].values()) == {said}
    assert _repos(goal["id"]) == [works_in]

    # The step works: the issue is let go, and a new goal for its repo holds it.
    assert api.delete(f"/v1/goals/{goal['id']}/issues/{ref}", headers=OPERATOR).status_code == 200
    with db.connect(autocommit=True) as conn:
        new = store.create(conn, PAT, store.NewGoal(statement="Fix it", repos=[named], label=_label()))
        assert store.add_refs(conn, new["id"], [(ref, named)]) == [ref]
    _turn(app)
    with db.connect(autocommit=True) as conn:
        link = store.link(conn, ref)
    assert link is not None and link["goal_id"] == new["id"], "the first goal's watch leaves it there"


def test_a_devs_watch_pays_for_no_pick_its_goal_cannot_take_and_a_sysadmins_is_offered_every_repo(
    api,
    app,
    parts,
    swept,
    monkeypatch,
    model,  # noqa: F811
):
    _, tracker, _ = parts
    _pushes_to(monkeypatch, OWN, OTHER)
    offers: list[list[str]] = []

    async def place(goal, issue, repos):  # noqa: ANN001, ANN202
        offers.append([r["name"] for r in repos])
        return None

    monkeypatch.setattr(repo_pick, "place", place)
    for owner in (PAT, ROOT):
        label = _label()
        goal = _made(api, label, repos=[OWN])
        with db.connect(autocommit=True) as conn:
            conn.execute("UPDATE planner.goal SET owner = %s WHERE id = %s", (owner, goal["id"]))
        tracker.jira(f"WATCH-{_number()}", label, body="Fix it.")
        _turn(app)
        with db.connect(autocommit=True) as conn:
            conn.execute("UPDATE planner.goal SET status = 'paused' WHERE id = %s", (goal["id"],))
    assert offers == [[OWN], [OWN, OTHER]]


def _pick(owner: str, **goal: object) -> dict[str, str]:
    return asyncio.run(repo_pick.pick({"title": "t", "statement": "s", "owner": owner, **goal}, spec_text=""))


@pytest.mark.parametrize(("first", "second"), [(OWN, OTHER), (OTHER, OWN)])
def test_a_pick_of_both_keeps_the_first_repo_and_says_what_to_do_for_the_other(parts, model, offered, first, second):  # noqa: F811
    offered.repos = [_repo(OWN), _repo(OTHER)]
    model.answer = [{"name": first, "reason": "It holds the check."}, {"name": second, "reason": "It uses it."}]

    picked = _pick(PAT)

    assert list(picked) == [first]
    assert picked[first].endswith(
        f"Start another goal for {second}: a goal on Muxxy's own repo works on no other repo."
    )
    assert muxxy_devs.why_not_together(PAT, list(picked)) == ""
    assert repo_pick.ALONE in model.calls[0][2], "the model reads the rule beside the repo"
    # The sysadmin's pick keeps both, and its model reads no such rule.
    assert list(_pick(ROOT)) == [first, second] and repo_pick.ALONE not in model.calls[1][2]


def _with_picked(*repos: str) -> str:
    """A dev's goal that holds an issue picked in each of these."""
    goal = _goal(PAT, [OWN], status="planning")
    with db.connect(autocommit=True) as conn:
        for name in repos:
            ref = f"github:{name}#{_number()}"
            conn.execute(
                "INSERT INTO planner.issue_link (ref, goal_id, repo, state, picked) VALUES (%s, %s, %s, 'open', true)",
                (ref, goal, name),
            )
    return goal


def test_what_a_devs_picked_issues_settle_is_settled_before_a_model_is_paid(parts, model, offered):  # noqa: F811
    offered.repos = [_repo(OWN), _repo(OTHER), _repo(THIRD)]
    model.answer = [{"name": OTHER, "reason": "It holds it."}, {"name": OWN, "reason": "It does too."}]

    assert _pick(PAT, id=_with_picked(OWN)) == {OWN: repo_pick.HOLDS_PICKED}
    assert _pick(PAT, id=_with_picked(OWN, OTHER)) == {}, "its owner is asked to choose"
    assert model.calls == [], "nothing was left to pick, so nothing was paid"

    # Issues in another repo leave Muxxy's own out of what the model is offered.
    assert list(_pick(PAT, id=_with_picked(THIRD))) == [THIRD, OTHER]
    assert OWN not in model.calls[0][2]


def test_a_pick_is_never_offered_muxxys_repo_for_a_person_who_may_not_work_in_it(parts, model, offered):  # noqa: F811
    """Their own GitHub account can push there, and the store would refuse the pick once it was paid for."""
    offered.repos = [_repo(OWN), _repo(OTHER)]
    model.answer = [{"name": OWN, "reason": "It holds it."}, {"name": OTHER, "reason": "It uses it."}]
    assert list(_pick("someone@example.com")) == [OTHER]
    assert OWN not in model.calls[0][2]


def test_a_goal_that_moves_to_the_issues_repo_takes_the_issue_and_keeps_no_mark_of_the_hold(
    api, app, parts, swept, monkeypatch
):
    _, tracker, _ = parts
    _pushes_to(monkeypatch, OWN, OTHER)
    label = _label()
    goal = _made(api, label, repos=[OWN])
    ref = tracker.jira(f"WATCH-{_number()}", label, body=f"Fix it.\n\nRepo: {OTHER}\n")
    _turn(app)
    assert api.patch(f"/v1/goals/{goal['id']}", json={"repos": [OTHER]}, headers=OPERATOR).status_code == 200
    _turn(app)
    with db.connect(autocommit=True) as conn:
        link = store.link(conn, ref)
    assert link is not None and (link["repo"], link["held_kind"], link["held_repo"]) == (OTHER, None, None)
