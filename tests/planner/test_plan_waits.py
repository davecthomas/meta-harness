"""The issues outside a plan that its tasks wait on: Muxxy works each one out before it asks anyone, and each question
that is left has buttons that settle it (planner/plan_waits.py, planner/plan_questions.py)."""

import dataclasses
import logging
from datetime import UTC, datetime, timedelta

import pytest

from meta_harness import db
from meta_harness.config import kinds
from meta_harness.config import store as config_store
from meta_harness.planner import needs, plan_questions, plan_waits, plans, store
from meta_harness.trackers import TrackerError

from .test_planner import OPERATOR, _number, migrated, registry  # noqa: F401
from .test_planning import CHECKS, REPO, _labeled, _plan, draft, planned, untracked  # noqa: F401

pytestmark = pytest.mark.db


class Outside:
    """The tracker's issues that are outside the goal, with every label put on one and every read of one."""

    def __init__(self, github) -> None:
        self.github, self.labeled, self.reads, self.down = github, [], [], set()
        read = github.read

        async def reading(ref):
            self.reads.append(ref)
            if ref in self.down:
                raise TrackerError("503 from the tracker", retryable=True, status=503)
            return await read(ref)

        async def add_label(ref, label):
            self.labeled.append((ref, label))
            self.label(ref, label)

        github.read, github.add_label = reading, add_label

    def issue(self, state: str = "open", labels: tuple[str, ...] = (), after: str = "", title: str = "Sort the table"):
        body = f"Do it.\n\n{after}\n\n{CHECKS}"
        return self.github.add(REPO, _number(), body=body, labels=list(labels), state=state, title=title)

    def label(self, ref: str, label: str) -> None:
        issue = self.github.issues[ref]
        self.github.issues[ref] = dataclasses.replace(issue, labels=[*issue.labels, label])

    def close(self, ref: str) -> None:
        self.github.issues[ref] = dataclasses.replace(self.github.issues[ref], state="closed")


@pytest.fixture
def yolo_offered(monkeypatch):
    """The sysadmin offers YOLO, which a deployment does not until they allow it."""
    current = config_store.current_document
    offered = {"autonomy_modes": list(kinds.AUTONOMY_MODES)}
    monkeypatch.setattr(
        config_store, "current_document", lambda kind: current(kind) | (offered if kind == "task_policy" else {})
    )


@pytest.fixture
def outside(planned):  # noqa: F811
    return Outside(planned[2])


def _kept(ref: str, *after: str) -> tuple[str, dict]:
    return "issue_planned", {"ref": ref, "decision": "keep", "reason": "Ready.", "depends_on": list(after)}


def _drafted(draft_id: str, *after: str) -> tuple[str, dict]:
    return "issue_drafted", draft(draft_id, after)


def _asked(world, waits_on: str, **fields) -> tuple[dict, str, dict]:
    """A goal whose plan keeps one issue and adds one task, `api`, that waits on this issue outside the goal.
    Returns the goal, its own issue and the plan as the page shows it."""
    client, events, github, tasks, _ = world
    goal, (own,) = _labeled(client, github, ["Crash on save"], **fields)
    return goal, own, _plan(client, events, tasks, goal, [_kept(own), _drafted("api", waits_on)])


def _shown(client, goal: dict) -> dict:
    return client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()


def _pass(client, goal: dict, times: int = 1) -> None:
    """The goal's turn in the planner's pass."""
    for _ in range(times):
        with db.session(autocommit=True) as conn:
            now = store.get(conn, goal["id"])
        client.portal.call(client.app.state.plan_turn, now)


def _later(goal: dict) -> None:
    """Enough time passes for Muxxy to look at the plan's waits again."""
    long_ago = datetime.now(UTC) - plan_waits.LOOK_AGAIN - timedelta(seconds=1)
    with db.session(autocommit=True) as conn:
        conn.execute("UPDATE planner.plan SET waits_at = %s WHERE goal_id = %s", (long_ago, goal["id"]))


def _after(shown: dict, name: str = "api") -> list[str]:
    """What a task of the plan waits on."""
    entries = {d["draft_id"]: d for d in shown["plan"]["drafts"]} | {i["ref"]: i for i in shown["plan"]["items"]}
    return entries[name]["depends_on"]


def _questions(shown: dict) -> list[dict]:
    return [q for q in shown["asks"]["questions"] if q["kind"] == "wait"]


def _needs(goal: dict, tasks) -> list[dict]:
    return needs.by_id(goal["id"], tasks)[1]


def _press(client, goal: dict, what: str, ref: str):
    return client.post(f"/v1/goals/{goal['id']}/plan/waits/{what}", headers=OPERATOR, json={"ref": ref})


def _runs(tasks, goal: dict) -> int:
    """How many planning runs the goal has had."""
    return len([t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["task_type"] == "plan"])


def _name(ref: str) -> str:
    return plans.issue_name(ref, [])


# --- Muxxy works a wait out before it asks ------------------------------------------------------------


def test_a_wait_on_a_finished_issue_is_dropped(planned, outside):  # noqa: F811
    done = outside.issue(state="closed")

    goal, _, shown = _asked(planned, done)

    assert _after(shown) == [] and shown["plan"]["waits"] == [] and shown["plan"]["invalid"] == []
    assert _questions(shown) == [] and shown["waits"] == []
    assert [n["action"] for n in _needs(goal, planned[3])] == ["approve_plan"]


def test_a_wait_on_an_issue_with_the_goals_label_stays_and_asks_nothing(planned, outside):  # noqa: F811
    client, events, github, tasks, _ = planned
    goal, (own,) = _labeled(client, github, ["Crash on save"])
    # Labeled after the planning run was given the goal's issues, so the plan does not have it.
    labeled = outside.issue(labels=(goal["label"],))

    shown = _plan(client, events, tasks, goal, [_kept(own), _drafted("api", labeled)])

    assert _questions(shown) == [] and shown["plan"]["invalid"] == []
    assert not any(n["action"] == plan_questions.NEED for n in _needs(goal, tasks))
    assert _after(shown) == [labeled] and shown["waits"] == []
    assert [(w["ref"], w["state"]) for w in shown["plan"]["waits"]] == [(labeled, plan_waits.HERE)]


def test_a_wait_on_another_goals_issue_stays_and_says_which_goal_has_it(planned, outside):  # noqa: F811
    client, _, github, _, _ = planned
    other, (theirs,) = _labeled(client, github, ["Sort the table"])
    client.post(f"/v1/goals/{other['id']}/sweep", headers=OPERATOR)
    with db.session(autocommit=True) as conn:
        store.add_refs(conn, other["id"], [(theirs, REPO)])

    goal, _, shown = _asked(planned, theirs)

    assert _after(shown) == [theirs] and _questions(shown) == [] and shown["plan"]["invalid"] == []
    [wait] = shown["waits"]
    assert wait["says"] == f'"Build api" waits for {_name(theirs)}, which is in the goal "Fix the console".'
    assert wait["links"] == [{"ref": theirs, "name": _name(theirs)}]


def test_another_persons_goal_is_not_named(planned):  # noqa: F811
    plan = {
        "drafts": [draft("api", ("github:o/r#4",))],
        "items": [],
        "issues": [],
        "waits": [{"ref": "github:o/r#4", "state": plan_waits.ELSEWHERE, "title": "Theirs"}],
    }

    [wait] = plan_questions.elsewhere(plan, {"github:o/r#4": {"id": "", "title": ""}})

    assert wait["says"].endswith("which is in another person's goal.") and "Theirs" not in wait["says"]


def test_a_yolo_goal_takes_an_issue_in_no_goal_in_itself_on_the_record_and_once(planned, outside, yolo_offered):  # noqa: F811
    client, events, _, tasks, _ = planned
    free = outside.issue()
    goal, _, shown = _asked(planned, free, autonomy="yolo")
    # Muxxy's own step, so the page asks nothing and the plan's owner is asked nothing.
    assert shown["decision"].get("quiet") is True and shown["decision"]["questions"] == []
    assert _questions(shown) == [] and _needs(goal, tasks) == []

    _pass(client, goal, 3)

    assert outside.labeled == [(free, goal["label"])], "labeled once"
    with db.session(autocommit=True) as conn:
        assert store.link(conn, free)["goal_id"] == goal["id"]
        assert plans.at(conn, goal["id"], 1)["items"][-1] | {"reason": ""} == plans.clean_item(
            {"ref": free, "decision": "keep"}
        )
    steps = [e[1]["action"] for e in events.events if e[0] == "plan_step_taken"]
    assert steps[0] == f"add_issue:{free}" and steps.count(f"add_issue:{free}") == 1
    assert _runs(tasks, goal) == 1, "no planning run starts"


def test_a_yolo_goal_asks_about_an_issue_a_person_took_out_of_it_and_is_not_approved_first(
    planned,  # noqa: F811
    outside,
    yolo_offered,
):
    client, events, _, tasks, _ = planned
    free = outside.issue()
    goal, own, _ = _asked(planned, outside.issue(state="closed"), autonomy="yolo")
    with db.session(autocommit=True) as conn:
        store.add_refs(conn, goal["id"], [(free, REPO)])
        conn.execute("UPDATE planner.issue_link SET dropped = true WHERE ref = %s", (free,))
        assert free in store.dropped_refs(conn, goal["id"])
    saved = client.put(
        f"/v1/goals/{goal['id']}/plan",
        headers=OPERATOR,
        json={"drafts": [draft("api", (free,))], "items": [{"ref": own, "decision": "keep", "reason": "Ready."}]},
    ).json()

    _pass(client, goal, 3)

    shown = _shown(client, goal)
    assert outside.labeled == [] and shown["status"] == "planning"
    [question] = shown["decision"]["questions"]
    assert question["says"] == f'"Build api" waits for {_name(free)}, which was removed from this goal.'
    assert [b["action"] for b in question["buttons"]] == ["add_waited", "start_without"]
    assert shown["decision"]["state"] == "asks" and "quiet" not in shown["decision"]
    assert [n["action"] for n in _needs(goal, tasks)] == [plan_questions.NEED]
    assert shown["plan"]["version"] == saved["plan"]["version"], "no new plan, so no run and no review is owed"

    assert _press(client, goal, "without", free).status_code == 200
    _pass(client, goal)
    assert _shown(client, goal)["status"] != "planning", "Muxxy approves the plan once its owner answered"
    assert _runs(tasks, goal) == 1


def test_a_yolo_goal_takes_in_only_so_many_issues_for_one_plan(planned, outside, yolo_offered, monkeypatch):  # noqa: F811
    client, events, github, tasks, _ = planned
    monkeypatch.setattr(plan_waits, "MOST_ADDED", 1)
    first, second = outside.issue(), outside.issue(title="Page the table")
    goal, (own,) = _labeled(client, github, ["Crash on save"], autonomy="yolo")
    _plan(client, events, tasks, goal, [_kept(own), _drafted("api", first, second)])

    _pass(client, goal, 2)

    assert [ref for ref, _ in outside.labeled] == [first]
    [question] = _questions(_shown(client, goal))
    assert question["ref"] == second and "this plan had 1 issues added already" in question["says"]


def test_an_issue_that_cannot_be_added_at_yolo_is_asked_about_with_why(planned, outside, yolo_offered, caplog):  # noqa: F811
    client, _, github, tasks, _ = planned
    free = outside.issue()

    async def refused(ref, label):
        raise TrackerError("403 Resource not accessible by integration", retryable=False, status=403)

    github.add_label = refused
    goal, _, _ = _asked(planned, free, autonomy="yolo")

    with caplog.at_level(logging.WARNING, logger=plan_waits.__name__):
        _pass(client, goal, 3)

    [question] = _questions(_shown(client, goal))
    assert "Muxxy did not add it itself: 403 Resource not accessible by integration" in question["says"]
    [logged] = [r for r in caplog.records if "could not add" in r.getMessage()]
    assert logged.problem == "outside"
    assert [n["action"] for n in _needs(goal, tasks)] == [plan_questions.NEED]


def test_an_issue_in_no_goal_is_asked_about_with_two_buttons_on_the_page_and_in_needs_you(planned, outside):  # noqa: F811
    client, _, _, tasks, _ = planned
    free = outside.issue()

    goal, _, shown = _asked(planned, free)

    [question] = _questions(shown)
    name = _name(free)
    assert question["says"] == f'"Build api" waits for {name}, which is open and in no goal.'
    assert question["buttons"] == [
        {"action": "add_waited", "label": f"Add {name} to this goal"},
        {"action": "start_without", "label": "Start without it"},
    ]
    assert question["links"] == [{"ref": free, "name": name}]
    assert shown["glance"]["open_questions"] == 1
    first, second = _needs(goal, tasks)
    assert (first["action"], second["action"]) == (plan_questions.NEED, "approve_plan")
    assert first["question"] == question and first["what"] == question["says"]
    # The line at the top of the goal's page names the same need, and draws its buttons.
    standing = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["standing"]
    assert standing["need"] == {"action": first["action"], "key": needs.key_of(first)}
    assert standing["reason"] == question["says"]


def test_an_issue_that_can_never_join_the_goal_offers_only_to_start_without_it(planned, outside):  # noqa: F811
    client, _, github, _, _ = planned
    theirs = github.add("someone/else", _number(), body=CHECKS, title="Change the API")

    goal, _, shown = _asked(planned, theirs)

    [question] = _questions(shown)
    assert "It can't be added to this goal: it " in question["says"]
    assert [b["label"] for b in question["buttons"]] == ["Start without it"]
    refused = _press(client, goal, "add", theirs)
    assert refused.status_code == 422 and "Start the tasks without it" in refused.json()["detail"]
    assert outside.labeled == []


def test_only_a_person_who_may_change_the_goal_settles_a_wait(planned, outside):  # noqa: F811
    client, *_ = planned
    free = outside.issue()
    goal, _, _ = _asked(planned, free)
    for what in ("add", "without"):
        answer = client.post(f"/v1/goals/{goal['id']}/plan/waits/{what}", json={"ref": free})
        assert answer.status_code == 401, answer.text
    assert _press(client, goal, "without", "github:o/r#999999").status_code == 404
    assert outside.labeled == [] and [q["ref"] for q in _questions(_shown(client, goal))] == [free]


# --- What each button does ----------------------------------------------------------------------------


def test_add_labels_the_issue_once_and_the_goal_takes_it_in_on_the_same_request(planned, outside):  # noqa: F811
    client, events, _, tasks, _ = planned
    free = outside.issue()
    goal, own, _ = _asked(planned, free)

    added = _press(client, goal, "add", free)

    assert added.status_code == 200, added.text
    shown = added.json()
    assert outside.labeled == [(free, goal["label"])]
    with db.session(autocommit=True) as conn:
        link = store.link(conn, free)
    assert link["goal_id"] == goal["id"] and not link["dropped"]
    kept = {i["ref"]: i for i in shown["plan"]["items"]}
    assert kept[free]["decision"] == "keep" and kept[free]["reason"] == '"Build api" waits for it.'
    assert _after(shown) == [free], "the task still waits for it, inside the goal now"
    assert _questions(shown) == [] and shown["plan"]["invalid"] == [] and shown["plan"]["version"] == 1
    assert [n["action"] for n in _needs(goal, tasks)] == ["approve_plan"]
    assert ("issue_added", {"ref": free, "goal_id": goal["id"]}) in events.events
    assert _runs(tasks, goal) == 1, "no planning run starts"
    # Pressed again, as two people may: nothing waits for a decision on it now.
    again = _press(client, goal, "add", free)
    assert again.status_code == 404 and "Reload the page" in again.json()["detail"]
    assert len(outside.labeled) == 1


def test_a_goal_with_no_label_picks_the_issue_it_adds(planned, outside):  # noqa: F811
    client, events, github, tasks, _ = planned
    free = outside.issue()
    own = github.add(REPO, _number(), body=f"Do it.\n\n{CHECKS}", labels=[], title="Crash on save")
    goal = client.post(
        "/v1/goals", json={"statement": "Fix the console", "repos": [REPO], "refs": [own]}, headers=OPERATOR
    ).json()
    with db.session(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET label = NULL WHERE id = %s", (goal["id"],))
    _plan(client, events, tasks, goal, [_kept(own), _drafted("api", free)])

    added = _press(client, goal, "add", free)

    assert added.status_code == 200, added.text
    assert outside.labeled == []
    with db.session(autocommit=True) as conn:
        assert store.link(conn, free)["goal_id"] == goal["id"]


def test_start_without_it_holds_when_the_goals_sweep_starts_the_tasks(planned, outside):  # noqa: F811
    client, events, github, tasks, _ = planned
    free = outside.issue()
    number = free.rsplit("#", 1)[1]
    goal, (own,) = _labeled(client, github, ["Crash on save"])
    # The kept issue's own text names the wait, which the sweep reads whatever the plan says.
    text = f"Do it.\n\nDepends on: #{number}\n\n{CHECKS}"
    github.issues[own] = dataclasses.replace(github.issues[own], body=text, depends_on=[free])
    task = next(t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"])
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.goal SET plan_issues = jsonb_set(plan_issues, '{0,depends_on}', to_jsonb(%s::text[])) "
            "WHERE id = %s",
            ([free], goal["id"]),
        )
    shown = _plan(client, events, tasks, goal, [_kept(own), _drafted("api", free)])
    [question] = _questions(shown)
    assert "wait for" in question["says"], "the issue and the new task both wait"

    answered = _press(client, goal, "without", free)

    assert answered.status_code == 200, answered.text
    assert _questions(answered.json()) == [] and _after(answered.json()) == []
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)
    work = {
        t["external_ref"]: t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["id"] != task["id"]
    }
    assert len(work) == 2 and work[own]["status"] == "queued"
    assert all(not t.get("depends_on") and t["status"] == "queued" for t in work.values())
    assert outside.labeled == [] and outside.github.issues[free].state == "open", "the issue is left as it is"
    assert _runs(tasks, goal) == 1


def test_a_later_plan_keeps_the_choice_until_a_person_names_the_wait_again(planned, outside):  # noqa: F811
    client, _, _, _, _ = planned
    free = outside.issue()
    goal, own, _ = _asked(planned, free)
    _press(client, goal, "without", free)
    items = [{"ref": own, "decision": "keep", "reason": "Ready."}]
    save = lambda *drafts: client.put(  # noqa: E731
        f"/v1/goals/{goal['id']}/plan", headers=OPERATOR, json={"drafts": list(drafts), "items": items}
    ).json()

    kept = save(draft("api"), draft("page"))
    assert [w["ref"] for w in kept["plan"]["starts_without"]] == [free]

    named = save(draft("api", (free,)))
    assert named["plan"]["starts_without"] == [] and [q["ref"] for q in _questions(named)] == [free]


# --- A question answers itself, with few reads --------------------------------------------------------


@pytest.mark.parametrize("change", ["closed", "labeled"])
def test_a_question_answers_itself_once_the_issue_is_closed_or_labeled(planned, outside, change):  # noqa: F811
    client, _, _, tasks, _ = planned
    free = outside.issue()
    goal, _, _ = _asked(planned, free)
    outside.close(free) if change == "closed" else outside.label(free, goal["label"])
    outside.reads.clear()

    _pass(client, goal, 3)
    _shown(client, goal)
    assert free not in outside.reads, "neither a page nor each pass reads the tracker"
    _later(goal)
    _pass(client, goal)

    shown = _shown(client, goal)
    assert _questions(shown) == []
    assert _after(shown) == ([] if change == "closed" else [free])
    assert not any(n["action"] == plan_questions.NEED for n in _needs(goal, tasks))


def test_an_issue_that_cannot_be_read_keeps_the_wait_asks_nothing_and_is_read_again(planned, outside, caplog):  # noqa: F811
    client, _, _, tasks, _ = planned
    free = outside.issue()
    outside.down.add(free)

    with caplog.at_level(logging.WARNING, logger=plan_waits.__name__):
        goal, _, shown = _asked(planned, free)
        _later(goal)
        _pass(client, goal)

    assert _after(shown) == [free] and _questions(shown) == [] and shown["plan"]["invalid"] == []
    assert [n["action"] for n in _needs(goal, tasks)] == ["approve_plan"]
    assert "could not read" in shown["waits"][0]["says"]
    [logged] = [r for r in caplog.records if "could not be read" in r.getMessage()]
    assert logged.problem == "outside", "logged once, however often it is read"

    outside.down.clear()
    _later(goal)
    _pass(client, goal)
    assert [q["ref"] for q in _questions(_shown(client, goal))] == [free]


# --- What a planning run may ask ----------------------------------------------------------------------


def _summed(world, gaps: list[str], notes: list[str] | None = None, choices: dict | None = None, **fields) -> tuple:
    client, events, github, tasks, _ = world
    goal, (own,) = _labeled(client, github, ["Crash on save"], **fields)
    said = {"summary": "Fix it.", "gaps": gaps, **({"notes": notes} if notes is not None else {})}
    if choices:
        said["choices"] = [{"gap": gap, "options": options} for gap, options in choices.items()]
    return goal, own, _plan(client, events, tasks, goal, [_kept(own), ("plan_summarized", said)])


CAP = "Scoring is capped at $1 per day."


def test_a_plan_that_can_be_approved_offers_its_answers_as_planned_first(planned):  # noqa: F811
    _, _, shown = _summed(planned, [CAP, "No task covers the export."], choices={CAP: ["$1 per day", "$5 per day"]})

    offered, plain = shown["asks"]["questions"]
    assert [b["label"] for b in offered["buttons"]] == ["$1 per day, as planned", "$5 per day", "Something else"]
    assert [b["label"] for b in plain["buttons"]] == ["Fine as planned", "Change it"]
    assert shown["asks"]["settle_all"] == "All fine as planned"
    assert "up to $" in offered["note"] and "up to $" in plain["send"], "a button that spends says what it may spend"


def test_a_plan_that_cannot_be_approved_never_offers_an_answer_as_planned(planned):  # noqa: F811
    client, *_ = planned
    goal, own, _ = _summed(planned, [CAP, "No task covers the export."], choices={CAP: ["$1 per day", "$5 per day"]})

    broken = client.put(
        f"/v1/goals/{goal['id']}/plan",
        headers=OPERATOR,
        json={"drafts": [draft("api", ("nobody-made-this",))], "items": [{"ref": own, "decision": "keep"}]},
    ).json()

    assert broken["plan"]["invalid"], "the plan cannot be approved"
    labels = [b["label"] for q in broken["asks"]["questions"] for b in q["buttons"]]
    assert labels == ["$5 per day", "Something else", "Change it"]
    assert broken["asks"]["settle_all"] == ""
    assert not any("as planned" in label for label in labels)


def test_a_note_for_after_the_release_has_no_button_and_adds_nothing_to_needs_you(planned):  # noqa: F811
    client, _, _, tasks, _ = planned
    note = "Check the Table view in Chrome."

    goal, own, shown = _summed(planned, [], notes=[note, note])

    assert shown["plan"]["notes"] == [note]
    assert shown["asks"]["questions"] == [] and shown["glance"]["open_questions"] == 0 and shown["plan"]["gaps"] == []
    [need] = _needs(goal, tasks)
    assert need["action"] == "approve_plan" and note not in need["what"]
    # A person's edit says nothing of the notes, so the next version keeps them.
    edited = client.put(
        f"/v1/goals/{goal['id']}/plan",
        headers=OPERATOR,
        json={"drafts": [draft("api")], "items": [{"ref": own, "decision": "keep"}]},
    ).json()
    assert edited["plan"]["version"] == 2 and edited["plan"]["notes"] == [note]


def test_a_run_of_an_older_harness_image_has_no_notes(planned):  # noqa: F811
    _, _, shown = _summed(planned, [])
    assert shown["plan"]["notes"] == []


# --- A wait on a task of an earlier plan --------------------------------------------------------------


def _revised(world, split: bool = False) -> tuple[dict, str, list[str]]:
    """A goal whose first plan made a task, `sort`, that became an issue, or two parts, and that is planned again.
    Returns the goal, its first issue and the refs `sort` became."""
    client, events, github, tasks, _ = world
    goal, (own,) = _labeled(client, github, ["Crash on save"])
    _plan(client, events, tasks, goal, [_kept(own), _drafted("sort")])
    approved = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)
    assert approved.status_code == 200, approved.text
    made = [approved.json()["plan"]["created"]["sort"]]
    if split:
        second = github.add(REPO, _number(), body=CHECKS, labels=[goal["label"]], title="Sort, part 2")
        with db.session(autocommit=True) as conn:
            store.add_refs(conn, goal["id"], [(second, REPO)])
            for key, ref in ((plans.part_key("sort", 0), made[0]), (plans.part_key("sort", 1), second)):
                plans.record_created(conn, goal["id"], 1, key, ref)
            plans.record_created(conn, goal["id"], 1, "sort", second)
        made.append(second)
    client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)
    # Only the new planning run is waiting to end.
    for task in tasks.tasks.values():
        task["status"] = "running" if task["status"] == "queued" else task["status"]
    again = client.post(f"/v1/goals/{goal['id']}/replan", headers=OPERATOR, json={"note": "Add a page."})
    assert again.status_code == 202, again.text
    return goal, own, made


def _finish(world, goal: dict, refs: list[str]) -> None:
    github = world[2]
    for ref in refs:
        github.issues[ref] = dataclasses.replace(github.issues[ref], state="closed")
    with db.session(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET state = 'closed' WHERE ref = ANY(%s)", (refs,))


def test_a_wait_on_an_earlier_plans_finished_task_leaves_a_plan_with_no_wait(planned, outside):  # noqa: F811
    client, events, _, tasks, _ = planned
    goal, _, made = _revised(planned)
    _finish(planned, goal, made)

    shown = _plan(client, events, tasks, goal, [_drafted("page", "sort")])

    assert shown["plan"]["version"] == 2 and shown["plan"]["invalid"] == [], shown["plan"]["invalid"]
    assert _after(shown, "page") == [] and _questions(shown) == []


def test_a_wait_on_an_earlier_plans_running_task_is_on_its_issue(planned, outside):  # noqa: F811
    client, events, _, tasks, _ = planned
    goal, _, made = _revised(planned)

    shown = _plan(client, events, tasks, goal, [_drafted("page", "sort")])

    assert shown["plan"]["invalid"] == [], shown["plan"]["invalid"]
    assert _after(shown, "page") == made and _questions(shown) == []


def test_a_wait_on_an_earlier_plans_split_task_is_on_each_part(planned, outside):  # noqa: F811
    client, events, _, tasks, _ = planned
    goal, _, made = _revised(planned, split=True)

    shown = _plan(client, events, tasks, goal, [_drafted("page", "sort")])

    assert len(made) == 2 and _after(shown, "page") == made and shown["plan"]["invalid"] == []


def test_a_wait_on_a_name_no_plan_made_still_cannot_be_approved(planned, outside):  # noqa: F811
    client, events, _, tasks, _ = planned
    goal, _, _ = _revised(planned)

    shown = _plan(client, events, tasks, goal, [_drafted("page", "never-made")])

    assert _after(shown, "page") == ["never-made"]
    [reason] = shown["plan"]["invalid"]
    assert "never-made" in reason
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 409


def test_a_persons_edit_and_a_plan_saved_before_name_an_earlier_task_too(planned, outside):  # noqa: F811
    client, events, _, tasks, _ = planned
    goal, own, made = _revised(planned)
    shown = _plan(client, events, tasks, goal, [_drafted("page")])
    items = [{k: i[k] for k in ("ref", "decision", "reason", "depends_on")} for i in shown["plan"]["items"]]
    for item in items:
        item["depends_on"] = ["sort"] if item["ref"] == own else item["depends_on"]

    edited = client.put(
        f"/v1/goals/{goal['id']}/plan",
        headers=OPERATOR,
        json={"drafts": [draft("page", ("sort",))], "items": items},
    ).json()

    assert edited["plan"]["invalid"] == [] and _after(edited, "page") == made
    if own in {i["ref"] for i in edited["plan"]["items"]}:
        assert _after(edited, own) == made

    # As production had it: saved by an older planner, with the draft's name and the reason it could not be approved.
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.plan SET drafts = jsonb_set(drafts, '{0,depends_on}', '[\"sort\"]'), waits_at = NULL, "
            "invalid = '[\"page waits on something that is not in the plan\"]' WHERE goal_id = %s AND version = %s",
            (goal["id"], edited["plan"]["version"]),
        )
    _pass(client, goal)
    repaired = _shown(client, goal)
    assert repaired["plan"]["invalid"] == [] and _after(repaired, "page") == made
    assert repaired["plan"]["version"] == edited["plan"]["version"]
