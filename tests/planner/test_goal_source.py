# Created by the meta-harness in run t-908ae25fb739:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A goal records what it was created from, once, and the goal API returns it."""

import uuid

import pytest

from meta_harness.planner import next_steps, store

from .test_goal_tracker import _goal, world  # noqa: F401
from .test_planner import OPERATOR, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db


def _key() -> str:
    return f"VL-{1_000_000 + uuid.uuid4().int % 10**12}"


def _source(client, goal_id: str):
    return client.get(f"/v1/goals/{goal_id}", headers=OPERATOR).json()["source"]


def test_a_goal_from_a_label_records_the_label(world):  # noqa: F811
    client, *_ = world
    goal = _goal(client, label="muxxy-pri-2")
    assert goal["source"] == ["muxxy-pri-2"]
    assert _source(client, goal["id"]) == ["muxxy-pri-2"]


def test_a_goal_from_picked_issues_records_picked_issues(world):  # noqa: F811
    client, _, jira, *_ = world
    ref = jira.add_key(_key(), [])
    goal = _goal(client, label=None, refs=[ref])
    assert goal["source"] == ["picked issues"]


def test_a_goal_from_assigned_issues_records_assigned_issues(world):  # noqa: F811
    client, *_ = world
    goal = _goal(client, label=None, tracker_settings={"project": "VL", "assigned": "yes"})
    assert goal["source"] == ["assigned issues"]


def test_a_goal_from_a_spec_records_its_name_even_with_a_label(world):  # noqa: F811
    client, *_ = world
    plain = _goal(client, label=None, spec={"name": "exports-prd.md", "text": "Export the data."})
    labeled = _goal(client, label="muxxy-pri-2", spec={"name": "exports-prd.md", "text": "Export the data."})
    assert plain["source"] == ["exports-prd.md"]
    assert labeled["source"] == ["exports-prd.md"]


def test_a_goal_from_an_epic_records_the_epics_key(world):  # noqa: F811
    client, _, jira, *_ = world
    key = _key()
    ref = jira.add_key(key, [], title="Exports")
    jira.issues[ref].body = "Export the data as CSV."
    goal = _goal(client, label=None, spec={"ref": ref})
    assert goal["source"] == [key]


def test_a_goal_from_a_description_or_a_next_step_records_prompt_and_never_its_text(world):  # noqa: F811
    client, *_ = world
    text = "Make exports faster. " * 150
    described = _goal(client, label=None, modality="feature", statement=text[:4000])
    labeled = _goal(client, label="muxxy-pri-2", modality="feature", statement=text[:4000])
    assert described["source"] == ["prompt"]
    assert labeled["source"] == ["prompt"]
    assert text[:50] not in str(described["source"])

    first = _goal(client)
    step = {"id": "s1", "title": "Next", "statement": text[:4000]}
    fields = {k: str(v) if k == "max_usd" else v for k, v in next_steps.fields_for(first, step).items()}
    made = client.post("/v1/goals", json=fields, headers=OPERATOR)
    assert made.status_code == 201, made.text
    assert made.json()["source"] == ["prompt"]


def test_a_goal_from_more_than_one_source_keeps_each(world):  # noqa: F811
    client, _, jira, *_ = world
    ref = jira.add_key(_key(), [])
    goal = _goal(client, label="muxxy-pri-2", refs=[ref])
    assert goal["source"] == ["muxxy-pri-2", "picked issues"]
    other = jira.add_key(_key(), [])
    both = _goal(client, label=None, refs=[other], tracker_settings={"project": "VL", "assigned": "yes"})
    assert both["source"] == ["picked issues", "assigned issues"]


def test_a_changed_label_or_description_keeps_the_source(world):  # noqa: F811
    client, *_ = world
    goal = _goal(client, label="muxxy-pri-2")
    assert goal["source"] == ["muxxy-pri-2"]
    changed = client.patch(
        f"/v1/goals/{goal['id']}", json={"label": "other", "statement": "A new description"}, headers=OPERATOR
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["label"] == "other"
    assert _source(client, goal["id"]) == ["muxxy-pri-2"]


def test_the_source_of_an_existing_goal_is_filled_only_where_a_saved_spec_proves_it(world):  # noqa: F811
    from pathlib import Path

    from meta_harness import db
    from meta_harness.planner import specs

    client, *_rest = world
    old = _goal(client)
    specced = _goal(client)
    migration = Path(store.__file__).parent / "migrations" / "0064_goal_source.sql"
    fill = [line for line in migration.read_text().splitlines() if line.startswith("UPDATE")][0]
    with db.connect() as conn:
        specs.save(conn, specced["id"], "old-prd.md", "Text", "dave", specs.Lives(specs.UPLOAD))
        conn.execute("UPDATE planner.goal SET source = NULL WHERE id = ANY(%s)", ([old["id"], specced["id"]],))
        conn.execute(fill)
    assert _source(client, specced["id"]) == ["old-prd.md"]
    assert _source(client, old["id"]) is None
