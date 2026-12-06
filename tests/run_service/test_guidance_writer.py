"""Which task adds a repo's missing AGENTS.md: one at a time, so two pull requests never both create it
(docs/specs/repo-guidance.md)."""

import uuid

import pytest

from meta_harness import db, migrations
from meta_harness.run_service import guidance
from meta_harness.run_service.security_review import TEMPLATE as SECURITY_TEMPLATE
from meta_harness.run_service.workflows import REPO_TEMPLATE, adds_guidance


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
def test_the_first_task_claims_the_repo_and_keeps_it_for_its_later_runs(store):
    repo = _repo()
    assert guidance.claim(repo, "t-1", "t-1:run-1")
    assert not guidance.claim(repo, "t-2", "t-2:run-1"), "another task is not asked while the claim holds"
    assert guidance.claim(repo, "t-1", "t-1:run-2"), "the claiming task's next run is asked again"
    assert guidance.claim(_repo(), "t-2", "t-2:run-1"), "a claim is for one repo"


@pytest.mark.db
def test_a_claim_lapses_after_a_day(store):
    repo = _repo()
    assert guidance.claim(repo, "t-1", "t-1:run-1")
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE run_service.guidance_writer SET claimed_at = now() - make_interval(hours => %s) WHERE repo = %s",
            (guidance.CLAIM_HOURS + 1, repo),
        )
    assert guidance.claim(repo, "t-2", "t-2:run-1")
    assert not guidance.claim(repo, "t-1", "t-1:run-3"), "the task that let it lapse has lost it"


@pytest.mark.parametrize(
    ("repo", "kind", "template", "adds"),
    [
        ("o/r", "task", REPO_TEMPLATE, True),
        ("o/r", "task", "plan-v1", False),
        ("o/r", "review", "review-v7", False),
        ("o/r", "fix", "fix-v3", False),
        ("o/r", "review", SECURITY_TEMPLATE, False),
        ("", "task", REPO_TEMPLATE, False),
    ],
)
def test_only_a_coding_run_adds_the_file(repo, kind, template, adds):
    assert adds_guidance(repo, kind, template) is adds


def test_the_ask_says_what_the_file_holds_and_to_name_it():
    assert "Add a short AGENTS.md" in guidance.ADD
    assert "Name the new file in your summary" in guidance.ADD
