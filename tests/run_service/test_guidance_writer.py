"""Which task adds a repo's missing AGENTS.md: one at a time, so two pull requests never both create it
(docs/technical-design.md, "Repository guidance")."""

import logging
from types import SimpleNamespace
import uuid

import pytest
from jsonschema import Draft202012Validator

from meta_harness import db, migrations
from meta_harness.events import types
from meta_harness.run_service import activities, guidance
from meta_harness.run_service.shared import Candidate, HarnessRequest
from meta_harness.run_service.security_review import TEMPLATE as SECURITY_TEMPLATE
from meta_harness.run_service.activities import REPO_TEMPLATE
from meta_harness.run_service.workflows import adds_guidance


@pytest.fixture
def store():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001 - no Postgres: these tests skip
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


def _repo() -> str:
    return f"o/r-{uuid.uuid4().hex[:8]}"


@pytest.mark.db
def test_the_first_task_claims_the_repo_and_keeps_it_while_it_is_open(store):
    repo = _repo()
    open_ = lambda task_id: False  # noqa: E731 - no task has ended
    assert guidance.claim(repo, "t-1", "t-1:run-1", open_)
    assert not guidance.claim(repo, "t-2", "t-2:run-1", open_), "another task is not asked while the claim holds"
    assert guidance.claim(repo, "t-1", "t-1:run-2", open_), "the claiming task's next run is asked again"
    assert guidance.claim(_repo(), "t-2", "t-2:run-1", open_), "a claim is for one repo"


@pytest.mark.db
def test_a_claim_passes_on_once_its_task_has_ended_and_never_on_a_timer(store):
    repo = _repo()
    assert guidance.claim(repo, "t-1", "t-1:run-1", lambda task_id: False)
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE run_service.guidance_writer SET claimed_at = now() - interval '30 days' WHERE repo = %s", (repo,)
        )
    assert not guidance.claim(repo, "t-2", "t-2:run-1", lambda task_id: False), "an old claim of an open task holds"
    asked: list[str] = []
    assert guidance.claim(repo, "t-2", "t-2:run-1", lambda task_id: asked.append(task_id) or True)
    assert asked == ["t-1"], "the holder's status is what is read"
    assert not guidance.claim(repo, "t-1", "t-1:run-3", lambda task_id: False), "the ended task has lost it"


@pytest.mark.parametrize(
    ("repo", "kind", "template", "adds"),
    [
        ("o/r", "task", REPO_TEMPLATE, True),
        # A workflow that started under the coding prompt of the release before keeps its name in prepare's result.
        ("o/r", "task", "repo-task-v6", True),
        ("o/r", "task", "plan-v1", False),
        ("o/r", "review", "review-v9", False),
        ("o/r", "fix", "fix-v5", False),
        ("o/r", "review", SECURITY_TEMPLATE, False),
        ("", "task", REPO_TEMPLATE, False),
    ],
)
def test_only_a_coding_run_adds_the_file(repo, kind, template, adds):
    assert adds_guidance(repo, kind, template) is adds


def test_the_ask_says_what_the_file_holds_and_to_name_it():
    assert "Add a short AGENTS.md" in guidance.add()
    assert "Name the new file in your summary" in guidance.add()


class Planner:
    """The planner's repo guidance routes: one rule waits, and a take hands it to the first task."""

    def __init__(self) -> None:
        self.seen: list[tuple] = []

    def repo_guidance_seen(self, repo: str, blob: str, text: str, task_id: str = "") -> list[dict]:
        self.seen.append((repo, blob, text, task_id))
        return [{"id": 7, "text": "Run make check."}]

    def repo_guidance_take(self, repo: str, task_id: str, ids: list[int]) -> list[dict]:
        return [{"id": 7, "text": "Run make check.", "tasks": ["t-3", "t-4"]}] if ids == [7] else []


@pytest.fixture(autouse=True)
def recorded(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict, dict]]:
    """Each event the run service appends, once it fits its registered schema. No test reaches the event service."""
    found: list[tuple[str, dict, dict]] = []

    def append(kind: str, payload: dict, **fields: str) -> None:
        Draft202012Validator(types.by_key()[kind, 1].json_schema).validate(payload)
        found.append((kind, payload, fields))

    monkeypatch.setattr(activities.events, "append", append)
    return found


def _coding_run(adds: bool = True) -> HarnessRequest:
    candidate = Candidate(label="x", profile_name="pi-lean", engine="claude", model="m", profile={})
    return HarnessRequest(
        run_id="t-1:run-1", prompt="p", candidate=candidate, repo="o/r", task_id="t-1", adds_guidance=adds
    )


@pytest.mark.parametrize("claimed", [True, False])
async def test_a_coding_run_holding_the_claim_is_asked_to_add_the_waiting_rules(monkeypatch, recorded, claimed):
    planner = Planner()
    monkeypatch.setattr(activities.clients, "has_key", lambda: True)
    monkeypatch.setattr(activities.clients, "planner", lambda: planner)
    monkeypatch.setattr(guidance, "claim", lambda repo, task_id, run_id, ended: claimed)
    found = guidance.Guidance(
        base="b", files=[{"path": "AGENTS.md", "blob": "x"}], root_path="AGENTS.md", root_blob="x", root_text="# Rules"
    )

    asked = await activities._ask_to_write("[t]", _coding_run(), found)

    assert planner.seen == [("o/r", "x", "# Rules", "t-1")], "the planner is told the file the run read, and the task"
    assert ("- Run make check. (from t-3, t-4)" in asked) is claimed
    learned = [{"text": "Run make check.", "tasks": ["t-3", "t-4"]}]
    payload = {"run_id": "t-1:run-1", "file": "AGENTS.md", "missing": False, "learned": learned, "standard": []}
    event_id = activities.events.stable_id("t-1:run-1", "guidance_write_asked")
    fields = {"task_id": "t-1", "run_id": "t-1:run-1", "event_id": event_id}
    assert recorded == ([("guidance_write_asked", payload, fields)] if claimed else []), "a run asked nothing has none"


async def test_a_failed_record_of_the_ask_still_sends_it(monkeypatch, caplog):
    def refuse(*args: object, **fields: object) -> None:
        raise RuntimeError("event service down")

    monkeypatch.setattr(activities.clients, "has_key", lambda: True)
    monkeypatch.setattr(activities.clients, "planner", Planner)
    monkeypatch.setattr(guidance, "claim", lambda repo, task_id, run_id, ended: True)
    monkeypatch.setattr(activities.events, "append", refuse)
    with caplog.at_level(logging.WARNING):
        asked = await activities._ask_to_write("[t]", _coding_run(), guidance.Guidance(root_path="AGENTS.md"))
    assert "- Run make check. (from t-3, t-4)" in asked
    assert "could not record the rules the run is asked to write: event service down" in caplog.text


async def test_a_task_sent_back_records_its_next_ask_as_an_event_of_its_own(monkeypatch, recorded):
    """A task sent back with no pull request numbers its runs from 1 again, so the run id alone would drop the ask."""
    monkeypatch.setattr(activities.clients, "has_key", lambda: True)
    monkeypatch.setattr(activities.clients, "planner", Planner)
    monkeypatch.setattr(guidance, "claim", lambda repo, task_id, run_id, ended: True)
    monkeypatch.setattr(activities.activity, "in_activity", lambda: True)
    for workflow_run in ("first", "first", "second"):
        monkeypatch.setattr(activities.activity, "info", lambda run=workflow_run: SimpleNamespace(workflow_run_id=run))
        await activities._ask_to_write("[t]", _coding_run(), guidance.Guidance(root_path="AGENTS.md"))
    first, retried, second = (fields["event_id"] for _, _, fields in recorded)
    assert first == retried, "a retry in the same workflow run records the ask once"
    assert second != first, "the next workflow run's ask is kept"


async def test_a_run_whose_waiting_rules_another_task_took_is_asked_nothing(monkeypatch, recorded):
    monkeypatch.setattr(activities.clients, "has_key", lambda: True)
    monkeypatch.setattr(activities.clients, "planner", Planner)
    monkeypatch.setattr(Planner, "repo_guidance_take", lambda self, repo, task_id, ids: [])
    monkeypatch.setattr(guidance, "claim", lambda repo, task_id, run_id, ended: True)
    assert await activities._ask_to_write("[t]", _coding_run(), guidance.Guidance(root_path="AGENTS.md")) == ""
    assert recorded == []


class PlannerWithStandard(Planner):
    """A repo offered one standard rule and one learned rule."""

    def repo_guidance_seen(self, repo: str, blob: str, text: str, task_id: str = "") -> list[dict]:
        self.seen.append((repo, blob, text, task_id))
        return [{"id": 7, "text": "Run make check."}, {"id": 8, "text": "Do the whole task and nothing more."}]

    def repo_guidance_take(self, repo: str, task_id: str, ids: list[int]) -> list[dict]:
        return [
            {"id": 7, "text": "Run make check.", "tasks": ["t-3"], "origin": "learned"},
            {"id": 8, "text": "Do the whole task and nothing more.", "tasks": [], "origin": "standard"},
        ]


@pytest.mark.parametrize(
    ("files", "written"),
    [
        (["AGENTS.md"], "AGENTS.md"),
        (["CLAUDE.md"], "CLAUDE.md"),
        ([], ""),
        (["src/AGENTS.md"], ""),
    ],
)
async def test_a_coding_run_holding_the_claim_adds_the_standard_rules_to_the_root_file_it_read(
    monkeypatch, recorded, files, written
):
    monkeypatch.setattr(activities.clients, "has_key", lambda: True)
    monkeypatch.setattr(activities.clients, "planner", PlannerWithStandard)
    monkeypatch.setattr(guidance, "claim", lambda repo, task_id, run_id, ended: True)
    found = guidance.Guidance(
        base="b",
        files=[{"path": path, "blob": "x"} for path in files],
        root_path=written,
        root_blob="x" if written else "",
    )

    asked = await activities._ask_to_write("[t]", _coding_run(), found)

    standard = asked.index("- Do the whole task and nothing more.")
    assert asked.index("Muxxy's rules for design and scope") < standard < asked.index("- Run make check. (from t-3)")
    assert "nothing more. (from" not in asked, "a standard rule came from no task"
    assert "say Muxxy asked for these rules" in asked, "so the review keeps them as part of the task"
    if written:
        assert f"rules to add to the repository's {written} ---" in asked and f"Add each one {written} does" in asked
        assert "Add a short AGENTS.md" not in asked, "a repo's own root file keeps speaking for it"
    else:
        assert "Add a short AGENTS.md" in asked and "Add each one AGENTS.md does" in asked
    [(_, payload, _)] = recorded
    assert (payload["file"], payload["missing"]) == (written or "AGENTS.md", not written)
    assert payload["learned"] == [{"text": "Run make check.", "tasks": ["t-3"]}]
    assert payload["standard"] == ["Do the whole task and nothing more."]


async def test_a_run_that_adds_nothing_does_not_tell_the_planner(monkeypatch, recorded):
    monkeypatch.setattr(activities.clients, "planner", lambda: pytest.fail("not asked"))
    assert await activities._ask_to_write("[t]", _coding_run(adds=False), guidance.Guidance()) == ""
    assert recorded == []
