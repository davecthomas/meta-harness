"""An issue whose code is in a repo its goal does not have is held for its repo, and a change to the goal's
repos places it (planner/issue_repo.py).

A goal took a Jira issue whose code was in another repo. Its plan left the issue out as a step only a person
could take, so its card offered Done, which would have closed the issue as done with nothing built.
"""

import uuid

import pytest
from fastapi.testclient import TestClient

from meta_harness.planner import actions, goal_edits, issue_repo, plans, store
from meta_harness.planner.service import create_app
from meta_harness.trackers import Trackers
from meta_harness.trackers import registry as tracker_registry

from .test_goal_tracker import FakeGitHub, FakeJira
from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import _plan

A, B, C = "o/a", "o/b", "o/c"
WORDS = "The code is in the DevFlow repository."


def _goal(conn, repos: list[str]) -> dict:
    return store.create(conn, "ana", store.NewGoal(statement="Work.", repos=repos, label=f"mh:{uuid.uuid4().hex}"))


def _issue(conn, goal: dict, repo: str = A) -> str:
    ref = f"jira:VL-{uuid.uuid4().int % 10**9}"
    store.save_link(conn, ref, goal["id"], repo, "open", [])
    return ref


def _left_out(ref: str) -> dict:
    return plans.clean_item({"ref": ref, "decision": "leave_out", "reason": f"In another repo: {WORDS}"})


def test_a_reason_that_starts_in_another_repo_is_its_own_kind_and_never_a_persons_step():
    item = _left_out("jira:VL-1")

    assert (item["kind"], item["reason"]) == (plans.OTHER_REPO, WORDS)
    assert plans.left_for_repo(item) and not plans.left_for_person(item)
    assert not plans.left_for_repo({**item, "decision": "keep"})


def test_only_an_issue_whose_repo_comes_from_its_goal_waits_for_a_repo():
    """A GitHub issue is in a repo, and so is one Muxxy keeps itself: its work is done there, and no change of
    the goal's repos could move it. It is left out with the reason, as any issue is."""
    for ref in ("github:o/a#4", "mh:i-4"):
        item = _left_out(ref)
        assert item["kind"] == plans.OTHER_REPO and not plans.left_for_repo(item), ref
        assert not plans.left_for_person(item), "and never left for a person"


def test_a_plan_that_only_leaves_an_issue_for_its_repo_is_a_plan():
    """As with a person's step: no plan, no start, so a plan made only of such issues can be approved."""
    issues = [{"ref": "jira:VL-1", "title": "Send Slack alerts"}]
    plain = plans.clean_item({"ref": "jira:VL-1", "decision": "leave_out", "reason": "Not wanted."})

    assert plans.problems([], [A], [_left_out("jira:VL-1")], issues) == []
    assert [why for _, why, _ in plans.problems([], [A], [plain], issues)] == [plans.DOES_NOTHING]


def test_the_held_issues_buttons_change_the_goals_repos_first_and_offer_no_done():
    found = {"held_reason": issue_repo.reason([A], WORDS), "held_kind": store.NO_REPO, "not_in_repos": [A]}

    assert actions.lifted_by(found) == "choose_repo"
    assert actions.LIFT_BUTTONS["choose_repo"] == ("goal_repos", "remove_issue", "open_issue")
    assert "step_done" not in actions.LIFT_BUTTONS["choose_repo"], "Done closes the issue as done"
    assert actions.ASKS["choose_repo"] == "Choose the issue's repo"


def test_an_issue_whose_own_text_names_no_repo_is_never_offered_the_goals_repos():
    """A change of the goal's repos places only an issue a plan ruled repos out for. For one held by its own
    text it lifts nothing and lets go of the goal's other issues, so its need stays Edit the issue."""
    by_text = {"held_reason": "it names none of the goal's repos (o/a, o/b)", "held_kind": store.NO_REPO}

    assert actions.lifted_by(by_text) == "edit_issue"
    assert actions.held_view(by_text)["held_buttons"] == ["open_issue"]
    assert not issue_repo.ruled_out(by_text) and not issue_repo.ruled_out({**by_text, "not_in_repos": []})


@pytest.mark.db
def test_the_plans_save_holds_the_issue_for_its_repo_with_the_repos_it_is_not_in(conn, real_plans):
    goal = _goal(conn, [A])
    ref, other = _issue(conn, goal), _issue(conn, goal)

    items = [_left_out(ref), plans.clean_item({"ref": other, "decision": "keep"})]

    held = issue_repo.hold(conn, goal, items, [], [A])

    link = store.link(conn, ref)
    assert held == [ref]
    assert (link["held_kind"], link["not_in_repos"]) == (store.NO_REPO, [A])
    assert link["held_reason"] == f"{issue_repo.FOUND} ({A}). {WORDS}"
    assert store.link(conn, other)["held_kind"] is None
    # A second plan that reads another repo adds to what is ruled out, once each.
    issue_repo.hold(conn, goal, [_left_out(ref)], [], [B, A.upper()])
    assert store.link(conn, ref)["not_in_repos"] == [A, B]


@pytest.mark.db
def test_no_earlier_plan_covers_an_issue_once_a_plan_holds_it_for_its_repo(conn, real_plans):
    """An earlier plan kept it. Were that to stand, the issue would start as a task from the old plan the moment
    a change of repos placed it, before any plan made with the repo it runs in."""
    goal = _goal(conn, [A, B])
    ref = _issue(conn, goal)
    conn.execute("UPDATE planner.issue_link SET planned_at = now() WHERE ref = %s", (ref,))
    assert store.plan_covers(conn, goal["id"], ref)

    issue_repo.hold(conn, goal, [_left_out(ref)], [], [A])

    assert not store.plan_covers(conn, goal["id"], ref)
    changed, _ = store.update(conn, goal["id"], repos=[B])
    assert issue_repo.place(conn, changed) == [(ref, B)]
    assert not store.plan_covers(conn, goal["id"], ref), "it waits for a plan made after it had its repo"


@pytest.mark.db
def test_a_labels_issue_the_goal_has_not_swept_in_is_the_goals_from_the_hold_on(conn, real_plans):
    """A label goal's issues have no link until a plan settles them. Held at the plan's save, the issue's card
    shows before the plan is approved, with the repo its tracker gave it as the stand-in."""
    goal = _goal(conn, [A, B])
    ref = f"jira:VL-{uuid.uuid4().int % 10**9}"

    assert issue_repo.hold(conn, goal, [_left_out(ref)], [{"ref": ref, "repo": B}], [A, B]) == [ref]

    link = store.link(conn, ref)
    assert (link["goal_id"], link["repo"], link["held_kind"]) == (goal["id"], B, store.NO_REPO)
    assert link["planned_at"] is None, "no plan covers it: it runs only once a later plan keeps it"


def test_the_repos_a_planning_run_read_are_its_own_and_the_ones_it_read_besides():
    assert issue_repo.read_by({"repo": A, "reads": [B, C]}) == [A, B, C]
    assert issue_repo.read_by({"repo": A}) == [A] and issue_repo.read_by({"repo": "", "reads": None}) == []


@pytest.mark.db
def test_an_issue_another_open_goal_holds_is_left_to_that_goal(conn, real_plans):
    theirs, mine = _goal(conn, [A]), _goal(conn, [A])
    ref = _issue(conn, theirs)

    assert issue_repo.hold(conn, mine, [_left_out(ref)], [], [A]) == []
    assert (store.link(conn, ref)["goal_id"], store.link(conn, ref)["held_kind"]) == (theirs["id"], None)


@pytest.mark.db
def test_an_issue_with_a_task_is_not_held(conn, real_plans):
    goal = _goal(conn, [A])
    ref = f"jira:VL-{uuid.uuid4().int % 10**9}"
    store.save_link(conn, ref, goal["id"], A, "open", [], task_id=f"t-{uuid.uuid4().hex[:12]}")

    assert issue_repo.hold(conn, goal, [_left_out(ref)], [], [A]) == []
    assert store.link(conn, ref)["held_kind"] is None


@pytest.mark.db
def test_a_change_of_repos_keeps_the_held_issue_and_places_it_in_the_one_repo_left(conn, real_plans):
    """Before, a change of the goal's repos let go of every unstarted issue outside them: the one way to give the
    issue its repo dropped it from the goal."""
    goal = _goal(conn, [A])
    ref, plain = _issue(conn, goal), _issue(conn, goal)
    issue_repo.hold(conn, goal, [_left_out(ref)], [], [A])

    changed, _ = store.update(conn, goal["id"], repos=[B])

    assert store.link(conn, plain) is None, "an issue with no hold for its repo is let go, as before"
    kept = store.link(conn, ref)
    assert (kept["repo"], kept["held_kind"]) == (B, store.NO_REPO), "kept, with the goal's repo as its stand-in"
    assert issue_repo.place(conn, changed) == [(ref, B)]
    placed = store.link(conn, ref)
    assert (placed["repo"], placed["held_kind"], placed["held_reason"]) == (B, None, None)
    assert placed["repo_reason"] == f"A plan found its code is not in {A}, which leaves this repo."
    assert issue_repo.place(conn, changed) == [], "placed once"


@pytest.mark.db
def test_an_issue_is_placed_only_when_exactly_one_repo_is_left(conn, real_plans):
    """Muxxy never guesses where work runs: with two repos left, or none, the issue stays held."""
    goal = _goal(conn, [A])
    ref = _issue(conn, goal)
    issue_repo.hold(conn, goal, [_left_out(ref)], [], [A])

    two, _ = store.update(conn, goal["id"], repos=[A, B, C])
    assert issue_repo.place(conn, two) == [] and store.link(conn, ref)["held_kind"] == store.NO_REPO
    none, _ = store.update(conn, goal["id"], repos=[A])
    assert issue_repo.place(conn, none) == [] and store.link(conn, ref)["held_kind"] == store.NO_REPO
    one, _ = store.update(conn, goal["id"], repos=[A, C])
    assert issue_repo.place(conn, one) == [(ref, C)]


@pytest.mark.db
def test_an_issue_held_for_its_repo_by_its_own_text_is_left_for_its_text(conn, real_plans):
    """No plan ruled a repo out for it, so nothing says which of the goal's repos its work is in."""
    goal = _goal(conn, [A, B])
    ref = _issue(conn, goal)
    store.set_link_held(conn, ref, "it names none of the goal's repos (o/a, o/b)", store.NO_REPO)

    changed, _ = store.update(conn, goal["id"], repos=[B])

    assert store.link(conn, ref)["held_kind"] == store.NO_REPO, "kept through the change"
    assert issue_repo.place(conn, changed) == []


def test_no_plan_is_given_an_issue_while_every_repo_of_the_goal_is_ruled_out_for_it():
    held = {"held_kind": store.NO_REPO, "not_in_repos": [A, B]}

    assert issue_repo.elsewhere(held, [A.upper(), B]) and issue_repo.left(held, [A, B]) == []
    assert not issue_repo.elsewhere(held, [A, B, C]) and issue_repo.left(held, [C, A, B]) == [C]
    # Held for its repo by its own text, or not held: the plan decides on it as before.
    assert not issue_repo.elsewhere({"held_kind": store.NO_REPO, "not_in_repos": None}, [A])
    assert not issue_repo.elsewhere({"held_kind": None, "not_in_repos": [A]}, [A])
    assert not issue_repo.elsewhere(None, [A])


def test_the_repo_muxxy_gave_an_issue_is_its_links_while_the_goal_names_it():
    given = {"repo": B, "repo_reason": "It changes the client."}

    assert issue_repo.given(given, [A, B.upper()]) == B
    assert issue_repo.given(given, [A]) == "", "the goal no longer names it"
    # No reason: its repo only stands in for one, as the goal's first does for an issue added by key.
    assert issue_repo.given({"repo": A, "repo_reason": None}, [A]) == "" and issue_repo.given(None, [A]) == ""


def test_the_change_the_plan_is_asked_to_take_in_names_each_issue_and_its_repo():
    assert issue_repo.note([("jira:VL-1", B)]) == "The goal's repos changed: plan VL-1 in o/b."
    assert issue_repo.note([("jira:VL-1", B), ("jira:VL-2", C)]) == (
        "The goal's repos changed: plan VL-1 in o/b and VL-2 in o/c."
    )


REPO, OTHER = "davecthomas/meta-harness", "davecthomas/ai-api-unified"


@pytest.fixture
def jira_world(monkeypatch, real_plans):
    """A planner whose default tracker is Jira, with goals planned as Muxxy plans them."""
    document = {"default": "jira", "trackers": {"github": {}, "jira": {"site": "https://example.atlassian.net"}}}
    monkeypatch.setattr(tracker_registry, "document", lambda: document)
    events, jira, tasks = Events(), FakeJira(), FakeTasks()
    app = create_app(
        events,
        Trackers([FakeGitHub(), jira]),
        tasks,
        operator_keys={"op-key": "dave"},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
    )
    with TestClient(app) as client:
        yield client, events, jira, tasks


@pytest.mark.db
def test_a_jira_issue_whose_code_is_in_another_repo_waits_for_its_repo_and_a_change_of_repos_runs_it_there(jira_world):
    """A goal took a Jira issue whose code was in a repo it did not have. Its plan left the issue for a person,
    so its card offered Done, which closes the issue as done, and Plan again never read it again. It is held for
    its repo as the plan is saved, its first button is the goal's Repos field, and a change there plans it and
    runs it in the repo that is left."""
    client, events, jira, tasks = jira_world
    label = f"mh:{uuid.uuid4().hex[:8]}"
    ref = jira.add_key(f"VL-{1_000_000 + uuid.uuid4().int % 10**12}", [label], title="Send Slack alerts")
    made = client.post(
        "/v1/goals",
        json={
            "statement": "Alert on cost changes",
            "repos": [REPO],
            "label": label,
            "tracker_settings": {"project": "VL"},
        },
        headers=OPERATOR,
    )
    assert made.status_code == 201, made.text
    goal = made.json()

    def card() -> dict:
        issues = client.get(f"/v1/goals/{goal['id']}/issues", headers=OPERATOR).json()["issues"]
        return next(i for i in issues if i["ref"] == ref)

    def mine() -> list[dict]:
        needs = client.get("/v1/needs", headers=OPERATOR).json()
        return [n for n in needs.get("needs", needs) if n.get("goal_id") == goal["id"] and n.get("ref") == ref]

    reason = "In another repo: the alerts code is in the DevFlow repository, in costs/alerts.py."
    shown = _plan(
        client, events, tasks, goal, [("issue_planned", {"ref": ref, "decision": "leave_out", "reason": reason})]
    )

    # Held as the plan is saved, before anyone approves it. A plan that only does this is a plan.
    assert shown["plan"]["invalid"] == []
    assert [(i["decision"], i["kind"]) for i in shown["plan"]["items"]] == [("leave_out", "other_repo")]
    held = card()
    assert (held["held_kind"], held["lifted_by"]) == ("no_repo", "choose_repo")
    assert held["held_buttons"] == ["goal_repos", "remove_issue", "open_issue"], "no Done: nobody did this work"
    found = f"a plan found its code is not in the goal's repos ({REPO}). the alerts code is in the DevFlow"
    assert held["held_reason"].startswith(found), held["held_reason"]

    # Approving the plan keeps the issue the goal's, the sweep leaves the plan's reason, and nothing runs it.
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)
    assert (card()["held_kind"], card()["held_reason"]) == ("no_repo", held["held_reason"])
    assert not [t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["task_type"] != "plan"]
    assert [(n["action"], n["asks"]) for n in mine()] == [("choose_repo", "Choose the issue's repo")]

    # The goal's owner adds the repo. One repo is left for the issue, so it goes there and the goal is planned
    # again. As the adapter reads it now: an issue that names none of a goal's two repos has none (jira.repo_for).
    jira.issues[ref].repo = ""
    before = set(tasks.tasks)
    changed = client.patch(f"/v1/goals/{goal['id']}", json={"repos": [REPO, OTHER]}, headers=OPERATOR)
    assert changed.status_code == 200, changed.text
    placed = card()
    assert (placed["held_kind"], placed["repo"]) == (None, OTHER)
    [again] = [tasks.tasks[t] for t in set(tasks.tasks) - before]
    assert again["task_type"] == "plan" and f"## {ref} ({OTHER})" in again["description"]
    assert f"The goal's repos changed: plan {ref.removeprefix('jira:')} in {OTHER}." in again["description"]

    # The new plan keeps it, and its task runs in the repo Muxxy gave it, not held again for naming none.
    _plan(client, events, tasks, goal, [("issue_planned", {"ref": ref, "decision": "keep", "reason": "Ready."})])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)
    [task] = [t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["task_type"] != "plan"]
    assert (task["external_ref"], task["repo"]) == (ref, OTHER)
    assert mine() == []


def _person_held(conn, goal: dict, repo: str = A) -> str:
    ref = _issue(conn, goal, repo)
    assert store.plan_for_person(conn, goal["id"], ref, repo, "Needs a person: grant access", "config:github")
    return ref


@pytest.mark.db
def test_a_change_of_repos_lifts_a_persons_hold_and_clears_what_it_set(conn, real_plans):
    goal = _goal(conn, [A])
    ref = _person_held(conn, goal)

    changed, _ = store.update(conn, goal["id"], repos=[A, B])

    assert store.link(conn, ref)["held_kind"] == "person"
    assert issue_repo.lift_person_holds(conn, changed) == [ref]
    lifted = store.link(conn, ref)
    assert (lifted["held_kind"], lifted["held_reason"], lifted["held_fix_at"]) == (None, None, None)
    assert issue_repo.lift_person_holds(conn, changed) == [], "lifted once"
    assert issue_repo.note([], [ref]).startswith("The goal's repos changed: plan again ")


@pytest.mark.db
def test_a_plan_that_still_leaves_the_issue_for_a_person_holds_it_again(conn, real_plans):
    goal = _goal(conn, [A])
    ref = _person_held(conn, goal)
    issue_repo.lift_person_holds(conn, goal)

    assert store.plan_for_person(conn, goal["id"], ref, A, "Needs a person: grant access", None), "newly held"
    assert store.link(conn, ref)["held_kind"] == "person"


@pytest.mark.db
def test_a_persons_hold_in_a_removed_repo_stays_held_and_the_save_lists_the_issue(conn, real_plans):
    goal = _goal(conn, [A])
    ref = _person_held(conn, goal)
    gone = {**goal, "repos": [B]}

    what = goal_edits.what_happens(conn, goal, goal_edits.Change([B]))

    assert [i["ref"] for i in what["not_started"]] == [ref]
    assert issue_repo.lift_person_holds(conn, gone) == []
    assert store.link(conn, ref)["held_kind"] == "person"


@pytest.mark.db
def test_a_persons_hold_with_a_task_or_dropped_is_left_alone(conn, real_plans):
    goal = _goal(conn, [A])
    tasked, dropped = _person_held(conn, goal), _person_held(conn, goal)
    conn.execute("UPDATE planner.issue_link SET task_id = 't-1' WHERE ref = %s", (tasked,))
    conn.execute("UPDATE planner.issue_link SET dropped = true WHERE ref = %s", (dropped,))

    assert issue_repo.lift_person_holds(conn, goal) == []
    assert not issue_repo.lift_person_hold(conn, goal["id"], tasked)
    assert not issue_repo.lift_person_hold(conn, goal["id"], dropped)
    assert {store.link(conn, r)["held_kind"] for r in (tasked, dropped)} == {"person"}


@pytest.mark.db
def test_a_change_of_repos_lifts_a_persons_hold_and_the_goal_plans_the_issue_again(jira_world):
    """A plan left the issue for a person under one set of repos. Adding a repo lifts the hold, the next plan
    is given the issue (`issues_found`), and a plan that leaves it for a person again holds it again."""
    client, events, jira, tasks = jira_world
    label = f"mh:{uuid.uuid4().hex[:8]}"
    ref = jira.add_key(f"VL-{1_000_000 + uuid.uuid4().int % 10**12}", [label], title="Grant access")
    made = client.post(
        "/v1/goals",
        json={"statement": "Alert", "repos": [REPO], "label": label, "tracker_settings": {"project": "VL"}},
        headers=OPERATOR,
    )
    assert made.status_code == 201, made.text
    goal = made.json()
    step = "Needs a person: grant the app access to the DevFlow repository."

    def held() -> str | None:
        issues = client.get(f"/v1/goals/{goal['id']}/issues", headers=OPERATOR).json()["issues"]
        return next(i for i in issues if i["ref"] == ref)["held_kind"]

    _plan(client, events, tasks, goal, [("issue_planned", {"ref": ref, "decision": "leave_out", "reason": step})])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert held() == "person"

    before = set(tasks.tasks)
    changed = client.patch(f"/v1/goals/{goal['id']}", json={"repos": [REPO, OTHER]}, headers=OPERATOR)
    assert changed.status_code == 200, changed.text

    assert held() is None
    [again] = [tasks.tasks[t] for t in set(tasks.tasks) - before]
    assert again["task_type"] == "plan" and f"## {ref}" in again["description"]
    assert "plan again" in again["description"]

    _plan(client, events, tasks, goal, [("issue_planned", {"ref": ref, "decision": "leave_out", "reason": step})])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert held() == "person"
