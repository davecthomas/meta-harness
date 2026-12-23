# Created by the meta-harness in run t-4b63ab993d53:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A described change is saved on the goal with who asked and when, and Plan again with a note saves one too."""

import pytest
from fastapi.testclient import TestClient

from meta_harness.planner.service import create_app

from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker, _feature, _planned, draft


@pytest.fixture
def world():
    events, tracker, tasks = Events(), WritingTracker(), FakeTasks()
    app = create_app(
        events, tracker, tasks, operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0, titler=_no_title
    )
    with TestClient(app) as client:
        yield client, events, tasks


def _ask(client, goal_id: str, text: str):
    return client.post(f"/v1/goals/{goal_id}/changes", json={"text": text}, headers=OPERATOR)


def test_a_change_is_saved_with_who_and_when_and_one_event(world):
    client, events, _ = world
    goal = _feature(client)

    answer = _ask(client, goal["id"], "Also export to CSV.")

    assert answer.status_code == 200, answer.text
    [change] = answer.json()["changes"]
    assert change["text"] == "Also export to CSV." and change["by"] == "dave" and change["at"]
    assert change["plan_version"] is None
    assert events.types().count("goal_change_asked") == 1


def test_the_goal_read_returns_its_changes_oldest_first(world):
    client, _, _ = world
    goal = _feature(client)
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["changes"] == []
    for text in ("first", "second", "third"):
        assert _ask(client, goal["id"], text).status_code == 200

    read = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()

    assert [c["text"] for c in read["changes"]] == ["first", "second", "third"]


def test_a_paused_goal_takes_a_change(world):
    client, _, _ = world
    goal = _feature(client)
    assert client.post(f"/v1/goals/{goal['id']}/pause", headers=OPERATOR).status_code == 200
    assert _ask(client, goal["id"], "Use less memory.").status_code == 200


def test_a_canceled_goal_says_to_reopen_it_first(world):
    client, events, _ = world
    goal = _feature(client)
    assert client.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR).status_code == 200

    answer = _ask(client, goal["id"], "Too late.")

    assert answer.status_code == 409 and "reopen it first" in answer.json()["detail"]
    assert "goal_change_asked" not in events.types()


def test_a_text_over_4000_characters_is_refused(world):
    client, events, _ = world
    goal = _feature(client)

    assert _ask(client, goal["id"], "x" * 4001).status_code == 422
    assert _ask(client, goal["id"], "x" * 4000).status_code == 200
    assert events.types().count("goal_change_asked") == 1


def test_a_goal_that_is_not_there_is_a_404(world):
    client, _, _ = world
    assert _ask(client, "g-nothere", "Hello.").status_code == 404


def test_a_text_of_only_spaces_is_refused_and_saves_nothing(world):
    client, events, _ = world
    goal = _feature(client)

    answer = _ask(client, goal["id"], "   ")

    assert answer.status_code == 422 and "describe the change" in answer.json()["detail"]
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["changes"] == []
    assert "goal_change_asked" not in events.types()


def test_a_met_goal_says_to_reopen_it_first(world):
    client, events, tasks = world
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("api")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert client.post(f"/v1/goals/{goal['id']}/complete", headers=OPERATOR).status_code == 200

    answer = _ask(client, goal["id"], "Too late.")

    assert answer.status_code == 409 and "reopen it first" in answer.json()["detail"]
    assert "goal_change_asked" not in events.types()


def test_a_change_is_saved_once_with_who_and_when_though_sent_again_before_a_plan_takes_it_in(world):
    client, events, _ = world
    goal = _feature(client)
    assert _ask(client, goal["id"], "Also export to CSV.").status_code == 200

    again = _ask(client, goal["id"], "  Also export to CSV. ")

    assert again.status_code == 200, again.text
    [change] = again.json()["changes"]
    assert (change["text"], change["by"], change["plan_version"]) == ("Also export to CSV.", "dave", None)
    assert change["at"]
    assert events.types().count("goal_change_asked") == 1
    # Another change between the two is not the newest waiting one, so the second ask is saved as asked.
    assert _ask(client, goal["id"], "Keep it small.").status_code == 200
    assert _ask(client, goal["id"], "Also export to CSV.").status_code == 200
    texts = [c["text"] for c in client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["changes"]]
    assert texts == ["Also export to CSV.", "Keep it small.", "Also export to CSV."]


def test_plan_again_with_a_note_saves_it_as_a_change_and_without_one_saves_none(world):
    client, events, tasks = world
    goal = _feature(client)
    _planned(client, events, tasks, goal, [], status="failed")

    bare = client.post(f"/v1/goals/{goal['id']}/replan", headers=OPERATOR)
    assert bare.status_code == 202, bare.text
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["changes"] == []
    for t in tasks.tasks.values():
        t["status"] = "failed"
    client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR)

    noted = client.post(f"/v1/goals/{goal['id']}/replan", json={"note": "Smaller issues."}, headers=OPERATOR)

    assert noted.status_code == 202, noted.text
    [change] = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["changes"]
    assert change["text"] == "Smaller issues." and change["by"] == "dave"
    assert events.types().count("goal_change_asked") == 1
