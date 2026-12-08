# Created by the meta-harness in run t-c03e70d3f91e:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A goal keeps a reason for each repo Muxxy picked, and a change of repos drops them."""

import uuid

import pytest

from meta_harness import db, migrations
from meta_harness.planner import store

pytestmark = pytest.mark.db


@pytest.fixture
def conn():
    try:
        with db.connect() as migrating:
            migrations.apply(migrating)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")
    with db.connect(autocommit=True) as conn:
        yield conn


def test_repo_reasons_save_with_repos_and_clear_when_only_repos_change(conn) -> None:
    goal = store.create(conn, "ana", store.NewGoal(statement="Work.", repos=["o/a"], label=f"mh:{uuid.uuid4().hex}"))
    assert goal["repo_reasons"] is None

    reasons = {"o/b": "It holds the API.", "o/c": "It holds the console."}
    saved, _ = store.update(conn, goal["id"], repos=["o/b", "o/c"], repo_reasons=reasons)
    assert saved["repos"] == ["o/b", "o/c"] and saved["repo_reasons"] == reasons

    cleared, changed = store.update(conn, goal["id"], repos=["o/b"])
    assert cleared["repo_reasons"] is None and "repo_reasons" in changed
