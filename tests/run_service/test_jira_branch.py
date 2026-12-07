# Created by the meta-harness in run t-d8c058a37388:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A task for a Jira issue pushes to a branch and commits with the issue's key, so Jira's Development panel shows them."""

from pathlib import Path

import pytest

from meta_harness.run_service import activities, run_provenance
from meta_harness import code_hosts
from meta_harness.run_service.shared import PublishRequest

JIRA = {"issue": "jira:VL-15005"}
GITHUB = {"issue": "github:owner/repo#7"}


def _request(record: dict | None, repo: str = "owner/repo") -> PublishRequest:
    return PublishRequest(
        run_id="t-1:run-1",
        repo=repo,
        ticket="",
        title="Fix",
        candidate="harness:a/b:c",
        summary=None,
        spent_usd="1.00",
        task_id="t-1",
        provenance=record,
    )


def test_jira_task_branch_and_merge_branch_share_the_key_prefix() -> None:
    assert run_provenance.branch_name("t-8d1237065abc", JIRA) == "mh/VL-15005-t-8d1237065abc"
    assert run_provenance.branch_name("t-8d", JIRA, "-merge-2") == "mh/VL-15005-t-8d-merge-2"


@pytest.mark.parametrize("record", [GITHUB, {"issue": "muxxy:12"}, {}, None])
def test_other_issues_keep_the_old_name(record) -> None:
    assert run_provenance.branch_name("t-1", record) == "mh/t-1"
    assert run_provenance.branch_name("t-1", record, "-merge-1") == "mh/t-1-merge-1"


def test_commit_message_names_the_key() -> None:
    assert "\n\nIssue: VL-15005" in activities._commit_message(_request(JIRA))
    assert "\nIssue: " not in activities._commit_message(_request(GITHUB))


async def test_new_task_gets_the_key_branch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def none(repo, branch):
        return ""

    monkeypatch.setattr(code_hosts.GitHub, "branch_head", staticmethod(none))
    monkeypatch.setattr(activities.sandbox, "task_dir_for", lambda ref: tmp_path)
    assert await activities._task_branch(_request(JIRA), "t-1") == "mh/VL-15005-t-1"
    assert await activities._task_branch(_request(GITHUB), "t-1") == "mh/t-1"


async def test_retried_task_keeps_its_old_remote_branch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def has(repo, branch):
        return "abc" if branch == "mh/t-1" else ""

    monkeypatch.setattr(code_hosts.GitHub, "branch_head", staticmethod(has))
    monkeypatch.setattr(activities.sandbox, "task_dir_for", lambda ref: tmp_path)
    assert await activities._task_branch(_request(JIRA), "t-1") == "mh/t-1"


async def test_retried_local_task_keeps_its_recorded_branch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(activities.sandbox, "task_dir_for", lambda ref: tmp_path)
    monkeypatch.setattr(code_hosts.github, "is_local", lambda repo: True)
    request = _request(JIRA, repo=str(tmp_path / "repo.git"))
    assert await activities._task_branch(request, "t-1") == "mh/VL-15005-t-1"
    (tmp_path / "pull-request.md").write_text("# t\n\nbase: main\nhead: mh/t-1 at abc\n\nb\n", encoding="utf-8")
    assert await activities._task_branch(request, "t-1") == "mh/t-1"


def test_the_commit_subject_is_the_pull_requests_prepared_title() -> None:
    assert activities._commit_message(_request(JIRA), "Export one file per day").startswith(
        "Export one file per day\n\nRun "
    )
