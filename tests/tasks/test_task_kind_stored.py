"""Every task made before kinds were kept stores its kind (tasks migration 0025), by the test each reader used before
it: a review by the external ref review_run.ref_of writes, a document's fix by its fix's row, and every other task an
ordinary one (tasks/kinds.py)."""

import uuid

import goal_rows
import pytest

from meta_harness import db, migrations
from meta_harness.planner import document_review, plan_review, review_run
from meta_harness.tasks import kinds

from .test_task_service import migrated  # noqa: F401

STORED = migrations.PACKAGE_DIR / "tasks" / "migrations" / "0025_task_kind_stored.sql"
# Every shape of a review's external ref (review_run.ref_of): unasked or asked, again in a round, after another review.
REF_SHAPES = [(False, None, None), (True, None, None), (True, 2, {"task_id": "t-1"}), (False, None, {"task_id": "t-1"})]


def test_a_task_that_names_no_kind_is_an_ordinary_one():
    assert kinds.of({}) == kinds.of({"kind": None}) == kinds.of({"kind": ""}) == ""
    assert kinds.of({"kind": kinds.DOCUMENT_FIX}) == kinds.DOCUMENT_FIX


def test_the_planners_migrations_run_before_the_tasks_ones_so_the_fixes_table_is_there():
    order = list(migrations.discover())
    assert order.index("planner") < order.index("tasks")


@pytest.mark.db
def test_the_migration_stores_the_kind_of_each_task_from_before_kinds_and_leaves_a_stored_kind(migrated):  # noqa: F811
    by = f"ana-{uuid.uuid4().hex[:6]}@example.com"
    # One transaction, rolled back at the end, so no row it writes outlives the test.
    with db.connect() as conn:
        try:
            goal = goal_rows.insert(conn, by, status="reviewing")
            other_goal = goal_rows.insert(conn, by, status="active")

            def task(
                name: str,
                task_type: str,
                ref: str,
                goal_id: str | None = goal,
                kind: str | None = None,
                caller: str = "planner",
            ) -> str:
                """A task row as a task client from before kinds wrote it: no kind, unless one is given."""
                task_id = f"t-{name}-{uuid.uuid4().hex[:8]}"
                conn.execute(
                    "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, title, description, "
                    "status, kind) VALUES (%s, %s, %s, 'o/r', %s, %s, 't', 'd', 'closed', %s)",
                    (task_id, caller, ref, task_type, goal_id, kind),
                )
                return task_id

            def fix(round_no: int, ref: str, task_id: str | None) -> None:
                conn.execute(
                    "INSERT INTO planner.document_fix (goal_id, round, version, ref, task_id, repo, path, state) "
                    "VALUES (%s, %s, 'v1', %s, %s, 'o/r', 'docs/exports.md', 'ended')",
                    (goal, round_no, ref, task_id),
                )

            expected: dict[str, str] = {}
            for n, (person, again, row) in enumerate(REF_SHAPES):
                for subject, kind in (
                    (plan_review.PLAN, kinds.PLAN_REVIEW),
                    (document_review.DOCUMENT, kinds.DOCUMENT_REVIEW),
                ):
                    ref = review_run.ref_of(subject, goal, f"v{n}", person, again, row)
                    expected[task(f"review-{n}", "plan", ref)] = kind
            fixed = task("fix-by-task", "docs", f"github:o/r#{uuid.uuid4().hex[:6]}")
            fix(1, "github:o/r#1", fixed)
            expected[fixed] = kinds.DOCUMENT_FIX
            issue = f"github:o/r#{uuid.uuid4().hex[:6]}"
            filed = task("fix-by-issue", "docs", issue)
            fix(2, issue, None)
            expected[filed] = kinds.DOCUMENT_FIX
            expected |= {
                # The fix's issue in another goal, from another caller, is that goal's ordinary task.
                task("same-issue-elsewhere", "docs", issue, goal_id=other_goal, caller="operator"): "",
                # A plan revision the review asked for is an ordinary planning task.
                task("revision", "plan", f"plan:{goal}:1:review1"): "",
                # Only a planning task is a review, whatever its ref says.
                task("coding", "feature", f"document-review:{goal}:v9"): "",
                task("ordinary", "bug", f"github:o/r#{uuid.uuid4().hex[:6]}", goal_id=None): "",
                # A stored kind stays, whatever the ref or a fix's row says.
                task("stored", "plan", f"plan-review:{goal}:v9", kind=""): "",
                task("stored-fix", "docs", f"github:o/r#{uuid.uuid4().hex[:6]}", kind=kinds.DOCUMENT_FIX): (
                    kinds.DOCUMENT_FIX
                ),
            }

            conn.execute(STORED.read_text())

            rows = conn.execute("SELECT id, kind FROM tasks.task WHERE id = ANY(%s)", (list(expected),)).fetchall()
            assert dict(rows) == expected
            assert conn.execute("SELECT count(*) FROM tasks.task WHERE kind IS NULL").fetchone()[0] == 0
        finally:
            conn.rollback()
