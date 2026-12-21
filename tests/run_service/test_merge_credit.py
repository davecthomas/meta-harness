"""Whom the merge commit of a change to Muxxy's own repo credits (run_service/merge_credit.py): its goal's owner in
`Meta-Harness-By`, and each Muxxy dev who wrote it as a co-author, by GitHub login and never by email."""

import uuid

import pytest
from temporalio.testing import ActivityEnvironment

from meta_harness import code_hosts, db, migrations, owners
from meta_harness.planner import muxxy_devs
from meta_harness.run_service import activities, merge_credit, provenance
from meta_harness.run_service.shared import MergeRequest

import goal_rows

pytestmark = pytest.mark.db

OWN, OTHER = "acme/muxxy", "acme/api"
ROOT, PAT, OLD, NEW = "root@example.com", "pat@example.com", "old@example.com", "new@example.com"


@pytest.fixture
def people(monkeypatch):
    """A sysadmin and three Muxxy devs: one whose account's number is kept, one who connected before it was, and one
    with no connection."""
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: OWN)
    with db.connect(autocommit=True) as conn:
        migrations.apply(conn)
        conn.execute("DELETE FROM planner.console_user")
        conn.execute("DELETE FROM planner.github_connection")
        for email, role, dev in ((ROOT, "admin", False), (PAT, "user", True), (OLD, "user", True), (NEW, "user", True)):
            conn.execute(
                "INSERT INTO planner.console_user (email, role, muxxy_dev, status, invited_by) "
                "VALUES (%s, %s, %s, 'active', 'x')",
                (email, role, dev),
            )
        for email, login, user_id in ((ROOT, "root-gh", 1), (PAT.upper(), "pat-gh", 4242), (OLD, "old-gh", None)):
            conn.execute(
                "INSERT INTO planner.github_connection (identity, login, user_id, state) VALUES (%s, %s, %s, 'connected')",
                (email, login, user_id),
            )


def _goal(owner: str, repo: str = OWN) -> str:
    with db.connect(autocommit=True) as conn:
        return goal_rows.insert(conn, owner, repos=[repo])


def _task_of(goal_id: str) -> str:
    task_id = f"t-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, description, "
            "acceptance_checks, status) VALUES (%s, 'planner', %s, %s, 'code', %s, 2, 't', 'd', '[]', 'running')",
            (task_id, task_id, OWN, goal_id),
        )
    return task_id


async def _merged(monkeypatch, repo: str, goal_id: str) -> str:
    """The message of the merge commit GitHub is asked to make for a change of the goal's."""
    said: list[str] = []

    async def github(self: code_hosts.GitHub, name, permissions, method, path, **kwargs):  # noqa: ANN001, ANN202
        if method == "PUT":
            said.append(kwargs["json"]["commit_message"])
        if path.endswith("/files"):
            return [{"filename": "src/app.py", "status": "modified"}]
        if "/compare/" in path:
            return {"behind_by": 0, "ahead_by": 1, "files": []}
        return {"sha": "m1", "state": "open", "head": {"sha": "abc", "ref": "mh/t-1"}, "base": {"ref": "main"}}

    monkeypatch.setattr(code_hosts.GitHub, "_github", github)
    monkeypatch.setattr(activities.events, "emit", lambda *args, **kwargs: None)
    request = MergeRequest(
        task_id=_task_of(goal_id) if goal_id else "", repo=repo, pr_url=f"https://github.com/{repo}/pull/7",
        branch="mh/t-1", base="main", head_sha="abc", goal_id=goal_id, asked_for=True, by_operator=True, kind="fix",
    )  # fmt: skip
    result = await ActivityEnvironment().run(activities.merge_pr, request)
    assert result.state == "merged", result
    return said[-1]


@pytest.mark.parametrize(
    ("owner", "by", "credited"),
    [
        (PAT, "pat-gh", ["pat-gh <4242+pat-gh@users.noreply.github.com>"]),
        # A connection made before the account's number was kept.
        (OLD, "old-gh", ["old-gh <old-gh@users.noreply.github.com>"]),
        # GitHub credits a sysadmin for the pull request opened as them.
        (ROOT, "root-gh", []),
        # Nobody to name: no connection, and Muxxy's own goal.
        (NEW, "", []),
        (owners.SYSTEM, "", []),
    ],
)
async def test_the_merge_commit_names_the_owner_and_each_dev_who_wrote_the_change(
    people, monkeypatch, owner, by, credited
):
    message = await _merged(monkeypatch, OWN, _goal(owner))
    assert provenance.parse_trailers(message).get("by", "") == by
    lines = message.splitlines()
    assert [line.removeprefix("Co-authored-by: ") for line in lines if line.startswith("Co-authored-by")] == credited
    assert "" not in lines, "every trailer is in the message's last paragraph, where git and GitHub read them"
    assert lines[0] == "Version: fix" and "example.com" not in message


async def test_a_merge_to_any_other_repo_and_of_a_task_with_no_goal_credits_nobody(people, monkeypatch):
    for message in (
        await _merged(monkeypatch, OTHER, _goal(PAT, OTHER)),
        await _merged(monkeypatch, OWN, ""),
    ):
        assert "Meta-Harness-By" not in message and "Co-authored-by" not in message


async def test_the_owner_is_the_tasks_own_goals_whatever_the_request_says(people):
    signed = await merge_credit.signed(OWN, _task_of(_goal(PAT)), _goal(ROOT))
    assert signed.by == "pat-gh" and len(signed.co_authors) == 1
