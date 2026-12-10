"""The task list's stage filter, as SQL, against Postgres (shown.py). Apart from test_shown.py, whose checks read
the console's source and run with no database in the console's own check."""

import pytest

from meta_harness import shown

PR = "https://github.com/o/r/pull/7"


def test_the_stage_filter_matches_the_stage_for_every_status(conn):
    """The SQL the task list filters by is built from the same table as `stage`, so they never disagree."""
    from meta_harness.tasks import store

    cases = [(status, pr) for status in store.TRANSITIONS for pr in (None, PR)]
    for name in shown.STAGES:
        rows = conn.execute(
            f"SELECT status, pr_url FROM (VALUES {', '.join(['(%s, %s)'] * len(cases))}) AS task(status, pr_url) "
            f"WHERE {shown.stage_sql([name], 'task')}",
            [value for case in cases for value in case],
        ).fetchall()
        expected = {(s, p) for s, p in cases if shown.stage({"status": s, "pr_url": p}) == name}
        assert set(rows) == expected, name
    with pytest.raises(ValueError):
        shown.stage_sql(["in_progress"])
