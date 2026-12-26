"""Starting a goal from items of another goal's What's left: follow-ups, left issues and suggestions, in any mix
(planner/start_items.py; docs/technical-design.md, "What's left")."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, remote, work
from meta_harness.planner import follow_ups, planning, start_items, started_items, store, whats_left

from .test_narratives import set_status
from .test_next_steps import STEPS, Writer
from .test_owners import _as, _user
from .test_planner import (  # noqa: F401 - the fixtures these tests run on
    OPERATOR,
    REPO,
    Events,
    FakeTasks,
    _goal,
    _label,
    _no_title,
    _number,
    _sweep,
    migrated,
    registry,
)
from .test_planning import _feature, _planned, draft
from .test_whats_left import Tracker, _issue, _plan_left_out, _shown, _went_on

pytestmark = pytest.mark.db

OTHER_STEPS = [{**STEPS[1], "statement": "Count the exports. Done when a test reads the count.", "title": "Count"}]


@pytest.fixture
def world(monkeypatch, real_plans):
    """The planner as an operator's key reaches it, and as the edge does for a signed-in console user. Goals are
    planned as Muxxy plans them, since how a started goal is planned is what these tests read."""
    from meta_harness.planner.service import create_app

    real = planning.settings
    monkeypatch.setattr(planning, "settings", lambda: {**real(), "narratives": {"max_usd": "1.00"}})
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE planner.narrative_spend")
    events, tracker, tasks, writer = Events(), Tracker(), FakeTasks(), Writer()
    app = create_app(
        events,
        tracker,
        tasks,
        operator_keys={"op-key": "dave"},
        service_keys={"svc": "console"},
        sweep_seconds=0,
        titler=_no_title,
        next_steps_writer=writer,
    )
    with TestClient(app) as client:
        yield client, events, tracker, tasks, writer
    work.Work.from_request(None).begin()


def _start(client: TestClient, goal: dict, *items: str, headers: dict = OPERATOR, **fields):
    return client.post(
        f"/v1/goals/{goal['id']}/whats-left/goal", json={"items": list(items), **fields}, headers=headers
    )


def _started(client: TestClient, goal: dict, *items: str, headers: dict = OPERATOR, **fields) -> dict:
    """The goal those items start, as its page reads it."""
    made = _start(client, goal, *items, headers=headers, **fields)
    assert made.status_code == 201 and made.json()["already"] is False, made.text
    return client.get(f"/v1/goals/{made.json()['goal_id']}", headers=headers).json()


def _follow_up(events: Events, tracker: Tracker, goal: dict, **fields) -> str:
    ref = _issue(tracker, **fields)
    _went_on(events, follow_ups.FILED, goal, ref)
    return ref


def _with_left(client: TestClient, tracker: Tracker, *titles: str) -> tuple[dict, list[str]]:
    """An ended goal, and the issues it left open."""
    refs = [tracker.add(REPO, _number(), labels=[], title=title) for title in titles]
    goal = _feature(client, refs=refs)
    with db.connect(autocommit=True) as conn:
        for ref, title in zip(refs, titles, strict=True):
            # As the goal's sweep keeps it.
            conn.execute("UPDATE planner.issue_link SET title = %s WHERE ref = %s", (title, ref))
    set_status(goal["id"], "canceled")
    return client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json(), refs


def _plan_task(tasks: FakeTasks, goal: dict) -> dict:
    [task] = [t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["task_type"] == "plan"]
    return task


def _continuing(goal: dict) -> list[str]:
    """Every goal started from this one, read past the row rules."""
    with db.connect(autocommit=True) as conn:
        return [r[0] for r in conn.execute("SELECT id FROM planner.goal WHERE from_goal = %s", (goal["id"],))]


def _link(ref: str) -> str | None:
    """The goal an issue's link names, read past the row rules."""
    with db.connect(autocommit=True) as conn:
        row = conn.execute("SELECT goal_id FROM planner.issue_link WHERE ref = %s", (ref,)).fetchone()
    return row[0] if row else None


def _by_ref(items: list[dict]) -> dict[str, dict]:
    return {item["ref"]: item for item in items}


def test_making_a_goal_from_another_goals_items_is_no_work_on_that_other_goal(world, monkeypatch):
    """The request's path names the other goal, so a model call made while the new goal is made would be kept as that
    goal's."""
    client, events, tracker, _, _ = world
    goal = _feature(client)
    create, about = store.create, []

    def seen(*args, **fields):
        about.append(work.current().goal_id)
        return create(*args, **fields)

    monkeypatch.setattr(store, "create", seen)
    _started(client, goal, _follow_up(events, tracker, goal))
    assert about == [""]


def test_a_follow_up_starts_a_goal_that_holds_its_issue_stops_after_its_plan_and_has_the_first_goals_settings(world):
    client, events, tracker, tasks, _ = world
    goal = _feature(client, max_usd="40", strict_issues=True, priority=3, auto_merge=True, title="Exports")
    ref = _follow_up(events, tracker, goal)

    new = _started(client, goal, ref)

    assert [issue["ref"] for issue in new["issues"]] == [ref]
    assert new["stop"] == "plan" and new["status"] == "planning"
    assert (new["repos"], new["tracker"], Decimal(new["max_usd"])) == (goal["repos"], goal["tracker"], Decimal(40))
    assert (new["strict_issues"], new["priority"], new["auto_merge"]) == (True, 3, True)
    # It names the issue and the goal it came from, and is planned from the issue it holds.
    assert ref in new["statement"] and f'the goal "Exports" ({goal["id"]})' in new["statement"]
    assert (new["title"], new["modality"]) == ("Follow-ups from: Add exports", "fix")
    asked = _plan_task(tasks, new)["description"]
    assert "The goal already has 1 issue" in asked and f"## {ref} ({REPO}): Follow-ups from: Add exports" in asked
    # Its planning is told of the goal it continues, and so is its page.
    assert "Exports" in asked.replace(new["statement"], "")
    assert _shown(client, new)["continues"] == {"id": goal["id"], "title": "Exports"}


def test_a_follow_up_and_a_suggestion_start_one_goal_that_plans_both(world):
    client, events, tracker, tasks, _ = world
    goal = _feature(client)
    ref = _follow_up(events, tracker, goal)
    step = _shown(client, goal, write=True)["steps"][0]

    new = _started(client, goal, ref, step["id"])

    assert [issue["ref"] for issue in new["issues"]] == [ref] and _continuing(goal) == [new["id"]]
    assert ref in new["statement"] and step["statement"] in new["statement"]
    # The suggestion's work has no issue yet, so the statement is planned too, beside the issue the goal holds.
    assert new["modality"] == "feature"
    asked = _plan_task(tasks, new)["description"]
    assert "The goal already has 1 issue" in asked and f"## {ref}" in asked and step["statement"] in asked
    shown = _shown(client, goal)
    assert shown["follow_ups"][0]["goal"]["id"] == shown["steps"][0]["goal"]["id"] == new["id"]
    assert shown["steps"][1]["goal"] is None


def test_two_left_issues_start_one_goal_that_holds_both(world):
    client, _, tracker, _, _ = world
    goal, refs = _with_left(client, tracker, "Make the export faster", "Name the export")

    new = _started(client, goal, *refs)

    assert {issue["ref"] for issue in new["issues"]} == set(refs) and new["modality"] == "fix"
    assert "Make the export faster" in new["statement"] and "Name the export" in new["statement"]


def test_a_left_out_issue_starts_a_goal_that_holds_it_and_one_waiting_on_an_open_issue_is_refused(world):
    client, _, tracker, _, _ = world
    goal, out, first = _plan_left_out(client, tracker, waits_on="yes")

    refused = _start(client, goal, out)
    assert refused.status_code == 409 and first in refused.text

    tracker.issues[first].state = "closed"
    whats_left._issues.clear()
    new = _started(client, goal, out)
    assert [issue["ref"] for issue in new["issues"]] == [out]
    [left] = _shown(client, goal)["left"]
    assert left["goal"]["id"] == new["id"] and left["can_start"] is False


def test_an_issue_whose_title_is_not_known_is_named_by_its_ref_once_and_the_planner_titles_the_goal(world):
    """The read shows such a left issue by its ref."""
    client, _, tracker, _, _ = world
    goal, [left] = _with_left(client, tracker, "")

    new = _started(client, goal, left)

    assert new["statement"].count(left) == 1 and new["statement"].endswith(f"- {left}") and not new["title"]


def test_a_start_that_names_no_stop_asks_for_plan_it_first():
    assert start_items.StartIn(items=["abc"]).stops_after == "plan"
    assert start_items.StartIn.model_validate({"items": ["abc"], "plan_only": False}).stops_after == "plan"


def test_a_start_stops_after_the_stage_it_sends_and_one_that_names_none_is_plan_it_first(world):
    client, events, tracker, _, _ = world
    goal = _feature(client)
    bodies = [
        # Plan it first and Plan and build, as the console sends them.
        ({"stops_after": "plan"}, "plan"),
        ({"stops_after": "build"}, "build"),
        # A page loaded before this planner sends plan_only beside the stop: the stop decides.
        ({"stops_after": "plan", "plan_only": True}, "plan"),
        ({"stops_after": "build", "plan_only": False}, "build"),
        # A start that names no stop is Plan it first, as it always was, whatever plan_only says: so a page from
        # before stops_after never starts a build its person did not see.
        ({}, "plan"),
        ({"plan_only": True}, "plan"),
        ({"plan_only": False}, "plan"),
    ]

    started = [
        _started(client, goal, _follow_up(events, tracker, goal, title=f"Fix {n}"), **body)
        for n, (body, _) in enumerate(bodies)
    ]

    assert [new["stop"] for new in started] == [stop for _, stop in bodies]
    assert not any("plan_only" in new for new in started)
    # The new goal's type checks the stop: an issues goal never stops after a review.
    refused = _start(client, goal, _follow_up(events, tracker, goal, title="Fix again"), stops_after="review")
    assert refused.status_code == 422 and "can't stop after its review stage" in refused.text
    # A stop of null names no stage, so it is refused, never taken as Plan and build.
    unsaid = _start(client, goal, _follow_up(events, tracker, goal, title="Fix once more"), stops_after=None)
    assert unsaid.status_code == 422


def test_the_same_items_again_answer_with_the_goal_they_started_and_a_different_set_is_refused_by_its_name(world):
    client, events, tracker, _, _ = world
    goal = _feature(client)
    first, second, third = (_follow_up(events, tracker, goal, title=f"Finding {n}") for n in range(3))
    new = _started(client, goal, first, second)

    again = _start(client, goal, second, first, second)
    assert again.status_code == 201 and again.json() == {"goal_id": new["id"], "already": True}

    for items in ([first], [first, third], [first, second, third]):
        refused = _start(client, goal, *items)
        assert refused.status_code == 409, items
        assert new["id"] in refused.json()["detail"] and "already started" in refused.json()["detail"]
    assert _continuing(goal) == [new["id"]] and _link(third) is None


@pytest.mark.parametrize("kind", ["step", "follow_up", "left"])
def test_starts_of_one_item_at_the_same_moment_make_one_goal(world, kind):
    client, events, tracker, _, _ = world
    if kind == "left":
        goal, [key] = _with_left(client, tracker, "Make the export faster")
    else:
        goal = _feature(client)
        key = _follow_up(events, tracker, goal) if kind == "follow_up" else ""
        key = key or _shown(client, goal, write=True)["steps"][0]["id"]

    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda _: _start(client, goal, key), range(4)))

    assert [a.status_code for a in answers] == [201] * 4, [a.text for a in answers]
    assert sorted(a.json()["already"] for a in answers) == [False, True, True, True]
    assert len({a.json()["goal_id"] for a in answers}) == 1 and len(_continuing(goal)) == 1


def test_a_start_that_looked_before_another_saved_makes_no_second_goal(world, monkeypatch):
    """The table's key holds it, whichever service saves: the look before the save said nothing was started."""
    client, _, _, _, _ = world
    goal = _feature(client)
    step = _shown(client, goal, write=True)["steps"][0]
    new = _started(client, goal, step["id"])
    real, looks = start_items._already, []

    def late(goal_id: str, keys: list[str]) -> str | None:
        looks.append(goal_id)
        return None if len(looks) == 1 else real(goal_id, keys)

    monkeypatch.setattr(start_items, "_already", late)

    assert _start(client, goal, step["id"]).json() == {"goal_id": new["id"], "already": True}
    assert len(looks) == 2 and _continuing(goal) == [new["id"]]


def test_started_items_still_show_with_their_goal_once_the_goals_records_change(world):
    """The new goal takes a left issue from the ended goal, and the planner writes its suggestions again without the
    one that was started."""
    client, _, tracker, _, writer = world
    goal, [alone, first, second] = _with_left(client, tracker, "Make the export faster", "Name it", "Sort it")
    before = _shown(client, goal, write=True)
    step, was = before["steps"][0], _by_ref(before["left"])[alone]
    from_issue = _started(client, goal, alone)
    from_step = _started(client, goal, step["id"])
    from_two = _started(client, goal, first, second)
    assert _link(alone) == from_issue["id"], "the ended goal has no record of it now"
    writer.steps = OTHER_STEPS

    shown = _shown(client, goal, write=True)

    left = _by_ref(shown["left"])
    assert {ref: item["goal"]["id"] for ref, item in left.items()} == {
        alone: from_issue["id"],
        first: from_two["id"],
        second: from_two["id"],
    }
    assert left[alone]["title"] == was["title"] == "Make the export faster"
    assert left[alone]["why"] == was["why"] and was["why"]["text"]
    assert (left[alone]["can_start"], left[alone]["why_not"]) == (False, whats_left.STARTED)
    assert left[alone]["can_close"] is False and left[alone]["goal"]["status"] == "planning"
    steps = {item["id"]: item for item in shown["steps"]}
    assert [item["title"] for item in shown["steps"]] == ["Count", step["title"]]
    assert steps[step["id"]] == {**step, "goal": {**steps[step["id"]]["goal"], "id": from_step["id"]}}


def test_plan_it_first_stops_once_its_plan_is_approved_and_starts_no_task_until_build_this_plan(world):
    client, events, tracker, tasks, _ = world
    goal = _feature(client)
    ref = _follow_up(events, tracker, goal)
    step = _shown(client, goal, write=True)["steps"][0]
    new = _started(client, goal, ref, step["id"])
    events.emit(
        "issue_planned", {"ref": ref, "decision": "keep", "reason": "Ready."}, task_id=_plan_task(tasks, new)["id"]
    )
    _planned(client, events, tasks, new, [draft("logo")])

    approved = client.post(f"/v1/goals/{new['id']}/approve", headers=OPERATOR)

    assert approved.status_code == 200, approved.text
    after = client.get(f"/v1/goals/{new['id']}", headers=OPERATOR).json()
    [made] = tracker.created
    assert (
        after["status"] == "paused"
        and after["plan_approved_at"]
        and after["moves"] == ["build", "cancel", "change", "follow_up"]
    )
    assert {issue["ref"] for issue in after["issues"]} == {ref, made.ref}

    def built() -> set[str]:
        return {
            t["external_ref"]
            for t in tasks.tasks.values()
            if t.get("goal_id") == new["id"] and t["task_type"] != "plan"
        }

    assert built() == set()
    assert client.post(f"/v1/goals/{new['id']}/resume", headers=OPERATOR).status_code == 200
    client.post(f"/v1/goals/{new['id']}/sweep", headers=OPERATOR)
    assert built() == {ref, made.ref}


def test_an_item_the_read_says_cannot_start_is_refused_with_the_reason_the_read_gives(world):
    client, events, tracker, tasks, _ = world
    goal, [pending] = _with_left(client, tracker, "One")
    task = tasks.create(goal_id=goal["id"], external_ref=pending, repo=REPO, task_type="bugfix", description="One")
    task.update(status="ready", pr_url=f"https://github.com/{REPO}/pull/9")
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET task_id = %s WHERE ref = %s", (task["id"], pending))
    closed = _follow_up(events, tracker, goal, state="closed")
    held = _follow_up(events, tracker, goal)
    other = _feature(client, statement="Take it in")
    with db.connect(autocommit=True) as conn:
        store.add_refs(conn, other["id"], [(held, REPO)])
    shown = _shown(client, goal)
    items = {**_by_ref(shown["follow_ups"]), **_by_ref(shown["left"])}

    reasons = {closed: whats_left.CLOSED, held: whats_left.HELD, pending: whats_left.PULL_OPEN}
    for ref, why in reasons.items():
        refused = _start(client, goal, ref)
        assert items[ref]["why_not"] == why and items[ref]["can_start"] is False
        assert refused.status_code == 409 and refused.json()["detail"].endswith(why), refused.text
    assert _continuing(goal) == []


@pytest.mark.parametrize("group", ["follow_ups", "left"])
@pytest.mark.parametrize("now", ["closed", "gone", "unread"])
def test_an_issue_closed_gone_or_unread_since_the_page_read_it_starts_no_goal(world, group, now):
    """The read keeps a follow-up's state for a minute, and a left issue's from the goal's last look. A start reads
    it again: a goal of a closed issue alone would stop with nothing to plan."""
    client, events, tracker, _, _ = world
    goal, refs = _with_left(client, tracker, "One")
    ref = refs[0] if group == "left" else _follow_up(events, tracker, goal)
    assert _by_ref(_shown(client, goal)[group])[ref]["can_start"] is True
    if now == "closed":
        tracker.issues[ref].state = "closed"
    elif now == "gone":
        del tracker.issues[ref]
    else:
        tracker.down = {ref}

    refused = _start(client, goal, ref)

    why = whats_left.CLOSED if now == "closed" else whats_left.ISSUE_UNREAD
    assert refused.status_code == 409 and refused.json()["detail"].endswith(why), refused.text
    assert _continuing(goal) == []


def test_once_its_tracker_answers_again_an_unread_follow_up_starts_a_goal(world):
    client, events, tracker, _, _ = world
    goal = _feature(client)
    ref = _follow_up(events, tracker, goal)
    tracker.down = {ref}
    assert _shown(client, goal)["follow_ups"][0]["can_start"] is False
    assert _start(client, goal, ref).status_code == 409
    tracker.down = False

    assert [issue["ref"] for issue in _started(client, goal, ref)["issues"]] == [ref]


def test_an_issue_the_new_goal_could_not_hold_says_so_in_the_read_and_the_start(world):
    """A follow-up filed in a repo that is not one of the goal's: the new goal has the first goal's repos."""
    client, events, tracker, _, _ = world
    goal = _feature(client)
    ref = tracker.add("davecthomas/ai-api-unified", _number(), labels=[], title="Elsewhere")
    _went_on(events, follow_ups.FILED, goal, ref)

    [item] = _shown(client, goal)["follow_ups"]
    refused = _start(client, goal, ref)

    assert item["can_start"] is False and "not one of the goal's repos" in item["why_not"]
    assert refused.status_code == 409 and item["why_not"] in refused.json()["detail"]


def test_an_item_that_is_gone_and_follow_ups_that_cannot_be_read_say_what_to_do(world, monkeypatch):
    client, events, tracker, _, _ = world
    goal = _feature(client)
    ref = _follow_up(events, tracker, goal)

    for gone in ("github:o/r#1", "nosuchstep00"):
        refused = _start(client, goal, gone)
        assert refused.status_code == 409 and "Reload the page" in refused.json()["detail"]
    assert _start(client, goal).status_code == 422, "no items"

    def down(*args, **kwargs):
        raise remote.Unreachable("events", "connection refused")

    monkeypatch.setattr(events, "read", down)
    unread = _start(client, goal, ref)
    assert unread.status_code == 502 and unread.json()["detail"] == whats_left.FOLLOW_UPS_UNREAD


def test_items_too_long_for_one_goal_are_refused_and_start_nothing(world):
    client, _, _, _, writer = world
    goal = _feature(client)
    writer.steps = [{**STEPS[0], "statement": f"{n} " + "word " * 500} for n in range(2)]
    keys = [step["id"] for step in _shown(client, goal, write=True)["steps"]]

    refused = _start(client, goal, *keys)

    assert refused.status_code == 422 and "Pick fewer of them" in refused.json()["detail"]
    assert _continuing(goal) == []


def test_the_old_route_records_its_step_and_starts_it_planned_and_built(world):
    client, _, _, _, writer = world
    goal = _feature(client)
    step = _shown(client, goal, write=True)["steps"][0]

    made = client.post(f"/v1/goals/{goal['id']}/next-steps/{step['id']}/goal", headers=OPERATOR)

    assert made.status_code == 201 and made.json() == {"goal_id": made.json()["goal_id"], "already": False}
    new = client.get(f"/v1/goals/{made.json()['goal_id']}", headers=OPERATOR).json()
    assert (new["stop"], new["title"], new["statement"]) == ("build", step["title"], step["statement"])
    assert started_items.of(goal["id"])[step["id"]].goal_id == new["id"]
    writer.steps = OTHER_STEPS
    shown = _shown(client, goal, write=True)
    assert {s["id"]: s["goal"] and s["goal"]["id"] for s in shown["steps"]}[step["id"]] == new["id"]
    # The same step by the new route is the same goal.
    assert _start(client, goal, step["id"]).json() == {"goal_id": new["id"], "already": True}


def test_a_step_started_before_the_table_still_shows_with_its_goal_and_starts_no_second(world):
    """A goal the release before this one started names its step in its own row only."""
    client, _, _, _, writer = world
    goal = _feature(client)
    step = _shown(client, goal, write=True)["steps"][0]
    new = _started(client, goal, step["id"])
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.started_item WHERE goal_id = %s", (goal["id"],))

    assert _start(client, goal, step["id"]).json() == {"goal_id": new["id"], "already": True}
    writer.steps = OTHER_STEPS
    shown = {s["id"]: s for s in _shown(client, goal, write=True)["steps"]}
    assert shown[step["id"]]["goal"]["id"] == new["id"] and shown[step["id"]]["title"] == new["title"]


# Issues held by another person's goal.


def _users_goal(client: TestClient, user: str, **fields) -> dict:
    body = {"statement": f"Work of {user}", "repos": [REPO], "modality": "feature", **fields}
    made = client.post("/v1/goals", json=body, headers=_as(user))
    assert made.status_code == 201, made.text
    return made.json()


def _read_as(client: TestClient, user: str, goal: dict) -> dict:
    answer = client.get(f"/v1/goals/{goal['id']}/next-steps?write=false", headers=_as(user))
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_an_issue_another_persons_open_goal_holds_is_refused_everywhere_and_that_goal_is_never_named(world):
    client, events, tracker, _, _ = world
    ana, bo = _user("ana"), _user("bo")
    goal = _users_goal(client, bo)
    ref = _follow_up(events, tracker, goal)
    theirs = _users_goal(client, ana, refs=[ref])

    [item] = _read_as(client, bo, goal)["follow_ups"]
    started = _start(client, goal, ref, headers=_as(bo))
    picked = client.post(
        "/v1/goals", json={"statement": "Mine", "repos": [REPO], "modality": "feature", "refs": [ref]}, headers=_as(bo)
    )
    added = client.post(f"/v1/goals/{goal['id']}/issues", json={"refs": [ref]}, headers=_as(bo))

    assert (item["can_start"], item["why_not"], item["held_by"]) == (False, whats_left.HELD_BY_ANOTHER, None)
    assert started.status_code == 409 and whats_left.HELD_BY_ANOTHER in started.json()["detail"]
    # A goal made from picked issues is saved without it, and says so.
    assert picked.status_code == 201 and picked.json()["said"] == [f"{ref} was left out: another person's goal has it."]
    assert added.status_code < 500, added.text
    for answer in (item, started.text, picked.text, added.text):
        assert theirs["id"] not in str(answer) and ana not in str(answer)
    assert _link(ref) == theirs["id"]
    # Ana, and an operator, are told which goal it is.
    assert _shown(client, goal)["follow_ups"][0]["held_by"]["id"] == theirs["id"]


def test_an_issue_another_persons_ended_goal_held_can_be_taken(world):
    client, events, tracker, _, _ = world
    ana, bo = _user("ana"), _user("bo")
    goal = _users_goal(client, bo)
    ref = _follow_up(events, tracker, goal)
    theirs = _users_goal(client, ana, refs=[ref])
    set_status(theirs["id"], "met")

    assert _read_as(client, bo, goal)["follow_ups"][0]["can_start"] is True
    new = _started(client, goal, ref, headers=_as(bo))

    assert new["owner"] == bo and _link(ref) == new["id"]
    assert client.get(f"/v1/goals/{theirs['id']}", headers=_as(bo)).status_code == 404, "her goal is still hers alone"


def test_a_start_that_fails_after_it_took_the_issue_leaves_the_ended_goal_its_record(world, monkeypatch):
    client, _, tracker, _, _ = world
    goal, [ref] = _with_left(client, tracker, "Make the export faster")

    def full(*args, **kwargs):
        raise started_items.Taken("a start that lost")

    monkeypatch.setattr(started_items, "record", full)

    assert _start(client, goal, ref).status_code == 409
    assert _link(ref) == goal["id"] and _continuing(goal) == []
    assert _by_ref(_shown(client, goal)["left"])[ref]["can_start"] is True


def test_a_plan_that_settles_on_an_issue_another_persons_open_goal_holds_is_refused_and_takes_one_that_ended(world):
    client, events, tracker, _, _ = world
    ana, bo = _user("ana"), _user("bo")
    ref = _issue(tracker)
    theirs, mine = _users_goal(client, ana, refs=[ref]), _users_goal(client, bo)

    def settle() -> dict | None:
        with work.Work.from_request(bo, "user").run(), db.session(autocommit=True) as conn, conn.transaction():
            with conn.cursor(row_factory=store.dict_row) as cur:
                return store._plan_row(cur, mine["id"], ref, REPO)

    with pytest.raises(store.GoalError, match="another person's goal. Leave it out until that goal ends"):
        settle()
    set_status(theirs["id"], "canceled")
    assert settle() == {"task_id": None} and _link(ref) == mine["id"]


def test_a_waiting_goal_whose_issue_another_persons_goal_took_says_whose_and_not_which(world):
    client, _, tracker, _, _ = world
    ana, bo = _user("ana"), _user("bo")
    ref = _issue(tracker)
    first = _users_goal(client, bo, refs=[ref])
    waits = _users_goal(client, bo, refs=[ref], start_after=[first["id"]])
    set_status(first["id"], "canceled")
    theirs = _users_goal(client, ana, refs=[ref])

    read = client.get(f"/v1/goals/{waits['id']}", headers=_as(bo))

    [_, holder] = read.json()["waits_for"]
    assert (holder["id"], holder["title"], holder["holds"]) == ("", store.ANOTHERS, [ref])
    assert theirs["id"] not in read.text and ana not in read.text
