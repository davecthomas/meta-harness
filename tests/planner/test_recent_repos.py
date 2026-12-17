# Created by the meta-harness in run t-711506a0ed38:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

from meta_harness.planner import recent_repos


def test_used_repos_come_first_newest_first_and_the_rest_keep_their_order():
    rows = [{"name": "o/a"}, {"name": "o/B"}, {"name": "o/c"}, {"name": "o/d"}]
    got = recent_repos.recent_first(rows, ["o/d", "o/b", "o/gone"])
    assert [r["name"] for r in got] == ["o/d", "o/B", "o/a", "o/c"]


def test_no_rows_need_no_read():
    assert recent_repos.ordered([]) == []
