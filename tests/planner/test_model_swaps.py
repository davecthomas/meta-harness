"""What follows a saved replacement of AI models (planner/model_swaps.py): each person's own pick of a replaced model
becomes the new one, and each person with a goal underway that started a run on a replaced model gets one notice for
the save."""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

import goal_rows
from meta_harness import db, display, migrations, overrides, said, work
from meta_harness.config import store as config_store
from meta_harness.events import store as event_store
from meta_harness.planner import actions, model_swaps, notices, settings
from meta_harness.run_service import routing, run_provenance
from meta_harness.planner.service import create_app
from meta_harness.tasks import store as task_store

from . import test_planner
from .test_planner import FakeTasks, FakeTracker, _no_title, registry  # noqa: F401

pytestmark = pytest.mark.db

DEPLOYMENT = work.Work.for_deployment("a test's look at settings, goals and notices")
OLD, NEW = "claude:claude-opus-5-5", "claude:claude-opus-5-6"
LUNA, NEXT_LUNA = "openai-responses:gpt-5.6-luna", "openai-responses:gpt-6-luna"
ONE = (
    "The sysadmin replaced claude-opus-5-5 with claude-opus-5-6. Work running now finishes on claude-opus-5-5. "
    "Work that starts next uses claude-opus-5-6."
)


class Events:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    def emit(self, event_type: str, payload: dict[str, Any] | None = None, **fields: Any) -> str:
        self.events.append((event_type, payload or {}, fields))
        return "id"

    def of(self, event_type: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        return [(payload, fields) for name, payload, fields in self.events if name == event_type]


@pytest.fixture(autouse=True)
def migrated() -> None:
    with db.connect() as conn:
        migrations.apply(conn)
    # Each test starts with nobody's picks, no run that has ended and the models the files ship. A run's start is an
    # event of its goal's, and each test makes its own goals.
    with db.connect(autocommit=True) as conn:
        event_store.sync_registry(conn)
        conn.execute("TRUNCATE planner.user_settings, run_service.run, config.active, config.config_version")
    overrides.forget()
    config_store._cache.clear()
    routing._versioned_router.cache_clear()


def _user(name: str) -> str:
    return f"{name}-{uuid.uuid4().hex[:6]}@example.com"


def _picks(person: str, models: dict[str, list[str]], **job_models: list[str]) -> None:
    """Saves a person's picks: models by tier, and job_models for planning and reviews."""
    with db.session(DEPLOYMENT, autocommit=True) as conn:
        mine = settings.Overrides.model_validate({"models": models, "job_models": job_models})
        settings.write(conn, person, settings.UserSettings(overrides=mine))


def _saved(person: str, place: str = "models") -> dict[str, list[str]]:
    with db.session(DEPLOYMENT, autocommit=True) as conn:
        return getattr(settings.read(conn, person).overrides, place)


def _started(owner: str, model: str, status: str = "active") -> str:
    """A goal of the owner's with one task whose run started on the model and has not ended: the run service has
    recorded where the run came from (`run_provenance`), and the run has no row yet. Returns the goal's id."""
    with db.session(DEPLOYMENT, autocommit=True) as conn:
        goal_id = goal_rows.insert(conn, owner, status=status)
        task = task_store.NewTask(
            external_ref=f"ref-{uuid.uuid4().hex[:10]}",
            repo="o/r",
            task_type="bug",
            priority=2,
            title="Fix the thing",
            description="It is broken.",
            acceptance_checks=["make test"],
            goal_id=goal_id,
        )
        task_id = task_store.create(conn, "planner", task, internal=True)[0]["id"]
        run_id = f"{task_id}:run-1"
        origin = run_provenance.TaskOrigin(task_id=task_id, goal_id=goal_id, task_type="bug", repo="o/r")
        made = run_provenance.build(origin, run_id, "task", f"harness:pi-lean/{model}", "repo-task-v7", "standard")
        run_provenance.check(made, task_id)
        started = event_store.NewEvent(
            uuid.uuid4(), run_provenance.EVENT_TYPE, 1, datetime.now(UTC), "run", run_id=run_id, task_id=task_id,
            payload=made,
        )  # fmt: skip
        event_store.append(conn, [started])
    return goal_id


def _told(person: str) -> list[dict[str, Any]]:
    found = notices.due(work.Work.as_user(person, "a test's read of their notices"))
    return [notice for notice in found if notice["kind"] == notices.MODELS_REPLACED]


def test_one_function_names_a_model_for_people_whatever_form_it_is_saved_in() -> None:
    assert display.model_name("harness:pi-lean/claude:claude-opus-5-6") == "claude-opus-5-6"
    assert display.model_name("claude:claude-opus-5-6") == "claude-opus-5-6"
    assert display.model_name("openai-decisions") == "openai-decisions", "an engine alone reads as it is"
    # What needs the sysadmin names a model the same way.
    title, _ = actions.model_said("harness:pi-lean/claude:claude-opus-4-1", "retired", None, ["Plan a goal"])
    assert title == "claude-opus-4-1 no longer works."


def test_the_notice_says_one_swap_as_the_spec_gives_it_and_several_the_same_way() -> None:
    assert said.models_replaced([["claude-opus-5-5", "claude-opus-5-6"]]) == ONE
    assert said.models_replaced([["claude-opus-5-5", "claude-opus-5-6"], ["gpt-5.6-luna", "gpt-6-luna"]]) == (
        "The sysadmin replaced claude-opus-5-5 with claude-opus-5-6 and gpt-5.6-luna with gpt-6-luna. "
        "Work running now finishes on claude-opus-5-5 and gpt-5.6-luna. "
        "Work that starts next uses claude-opus-5-6 and gpt-6-luna."
    )
    assert notices.KINDS[notices.MODELS_REPLACED].line({"swaps": [["claude-opus-5-5", "claude-opus-5-6"]]}) == ONE


def test_each_pick_of_a_replaced_model_becomes_the_new_one_in_the_form_it_was_saved_and_a_longer_list_stays() -> None:
    ana, bo, cy, dee = _user("ana"), _user("bo"), _user("cy"), _user("dee")
    _picks(ana, {"easy": [OLD], "complex": [LUNA]})
    _picks(bo, {"standard": [f"harness:pi-careful/{OLD}"]})
    _picks(cy, {"easy": [OLD, LUNA], "standard": ["claude:claude-sonnet-5-5"]})
    _picks(dee, {})
    events = Events()

    model_swaps.after(events, {OLD: NEW}, {"version": 7}, "root@example.com")

    assert _saved(ana) == {"easy": [NEW], "complex": [LUNA]}
    assert _saved(bo) == {"standard": [f"harness:pi-careful/{NEW}"]}, "a pick saved as a pair stays a pair"
    assert _saved(cy) == {"easy": [OLD, LUNA], "standard": ["claude:claude-sonnet-5-5"]}, "their own order is theirs"
    # Each person whose pick moved is told on their own Settings page, and the event says who made the change.
    told = {
        payload["owner"]: (payload["changes"], fields["actor"])
        for payload, fields in events.of("user_settings_changed")
    }
    assert told == {
        ana: ({"overrides.models.easy": {"from": [OLD], "to": [NEW]}}, "root@example.com"),
        bo: (
            {
                "overrides.models.standard": {
                    "from": [f"harness:pi-careful/{OLD}"],
                    "to": [f"harness:pi-careful/{NEW}"],
                }
            },
            "root@example.com",
        ),
    }


def test_a_pick_for_planning_and_one_for_reviews_move_too_and_the_persons_event_names_both() -> None:
    ana, bo = _user("ana"), _user("bo")
    _picks(ana, {"easy": [LUNA]}, planning=[OLD], reviews=[OLD])
    _picks(bo, {}, planning=[LUNA])
    events = Events()

    model_swaps.after(events, {OLD: NEW}, {"version": 7}, "root@example.com")

    assert _saved(ana, "job_models") == {"planning": [NEW], "reviews": [NEW]}
    assert _saved(ana) == {"easy": [LUNA]} and _saved(bo, "job_models") == {"planning": [LUNA]}, "the rest stays"
    change = {"from": [OLD], "to": [NEW]}
    assert [payload for payload, _ in events.of("user_settings_changed")] == [
        {
            "changes": {"overrides.job_models.planning": change, "overrides.job_models.reviews": change},
            "owner": ana,
        }
    ]


def test_a_moved_pick_is_what_the_persons_next_work_reads() -> None:
    ana = _user("ana")
    _picks(ana, {"easy": [OLD]})
    assert overrides.of(ana)["models"] == {"easy": [OLD]}, "their pick is remembered"

    model_swaps.after(Events(), {OLD: NEW}, {"version": 7}, "root@example.com")

    assert overrides.of(ana)["models"] == {"easy": [NEW]}, "what was remembered of it is dropped"


def test_a_person_whose_goal_underway_started_a_run_on_a_replaced_model_gets_one_notice_for_the_save() -> None:
    """Each run here is still going, the first of its goal. The run service gives a run its row when it ends, so a
    read of those rows told none of these people."""
    ana, bo, cy = _user("ana"), _user("bo"), _user("cy")
    _started(ana, OLD)
    _started(ana, LUNA)
    _started(ana, "claude:claude-sonnet-5-5")
    _started(bo, "claude:claude-sonnet-5-5")
    _started(cy, OLD, status="met")
    with db.session(DEPLOYMENT, autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM run_service.run").fetchone() == (0,), "no run has ended"
    events = Events()
    swaps = {OLD: NEW, LUNA: NEXT_LUNA, "openai-responses:gpt-6-sol": "openai-responses:gpt-6.1-sol"}

    model_swaps.after(events, swaps, {"version": 7}, "root@example.com")

    (notice,) = _told(ana)
    assert notice["says"] == (
        "The sysadmin replaced claude-opus-5-5 with claude-opus-5-6 and gpt-5.6-luna with gpt-6-luna. "
        "Work running now finishes on claude-opus-5-5 and gpt-5.6-luna. "
        "Work that starts next uses claude-opus-5-6 and gpt-6-luna."
    ), "it names each replaced model their goals used, and no other"
    assert notice["celebrate"] is False
    assert _told(bo) == [], "their goal started a run on no replaced model"
    assert _told(cy) == [], "their goal has ended"
    assert [payload["owner"] for payload, _ in events.of("user_notice_due")] == [ana]
    # Telling of the same saved version again adds no second notice, and the next version is told of.
    assert model_swaps.tell(events, swaps, 7) == [] and len(_told(ana)) == 1
    assert model_swaps.tell(events, {OLD: NEW}, 8) == [ana] and len(_told(ana)) == 2
    assert _told(ana)[-1]["says"] == ONE


def test_the_replace_route_moves_picks_and_tells_people_in_the_same_request(model_catalog) -> None:  # noqa: ARG001
    """The planner gives the configuration API what follows a replacement (service.py, where it registers the
    router), so one press of Replace everywhere saves the version, moves the picks and adds the notices."""
    ana, root = _user("ana"), _user("root")
    _picks(ana, {"easy": [OLD]})
    _started(ana, OLD)
    events = test_planner.Events()
    tracker: Any = FakeTracker()
    tasks: Any = FakeTasks()
    app = create_app(
        events, tracker, tasks, operator_keys={}, service_keys={"edge-key": "edge"}, sweep_seconds=0, titler=_no_title
    )
    sysadmin = {"Authorization": "Bearer edge-key", "X-MH-Actor": root, "X-MH-Role": "admin"}
    with TestClient(app) as client:
        offers = client.get("/v1/config/ai-models", headers=sysadmin).json()["state"]["offers"]
        row = next(row for row in offers if row["model"] == "claude-opus-5-5")

        saved = client.post("/v1/config/ai-models/replace", json={"replacements": row["swap"]}, headers=sysadmin)

        assert saved.status_code == 200, saved.text
    work.Work.from_request(None).begin()
    assert _saved(ana) == {"easy": [NEW]}
    (notice,) = _told(ana)
    assert notice["says"] == ONE and notice["key"] == f"{notices.MODELS_REPLACED}:{saved.json()['version']}"
    changed = [payload for name, payload in events.events if name == "user_settings_changed"]
    assert changed == [{"changes": {"overrides.models.easy": {"from": [OLD], "to": [NEW]}}, "owner": ana}]
