"""Only the run that opened a pull request records its original creation time."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call

import pytest
from temporalio.testing import ActivityEnvironment

from meta_harness import code_hosts, remote
from meta_harness.planner import sweep
from meta_harness.run_service import activities, events, provenance, sandbox
from meta_harness.run_service.shared import PublishRequest

from .test_code_host import origin  # noqa: F401

URL = "https://github.com/Owner/Repo/pull/7"
CREATED = "2026-12-30T01:23:45Z"
REQUEST = PublishRequest("t-1:run-1", "owner/repo", "", "Fix it", "c", None, "0", branch="mh/t-1", task_id="t-1")


def test_a_link_to_a_comment_has_the_same_key_as_the_pull_request() -> None:
    assert (
        code_hosts.pull_key(f"{URL}/?tab=checks#issuecomment-10") == code_hosts.pull_key(URL.lower()) == "owner/repo/7"
    )
    assert code_hosts.pull_key("https://example.com/owner/repo/pull/7") == ""


@pytest.fixture
async def publication(
    origin: Path,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[ActivityEnvironment, AsyncMock, Mock]:
    """A real push to a local git remote, with GitHub and the event service replaced."""
    monkeypatch.setattr(sandbox, "RUNS_DIR", tmp_path / "runs")
    env = ActivityEnvironment()
    env.info = replace(env.info, workflow_id="t-1")
    workspace = sandbox.workspace_for("t-1", REQUEST.run_id)
    await code_hosts.of().clone(str(origin), workspace, sandbox.git_dir_for("t-1", REQUEST.run_id))
    (workspace / "hello.txt").write_text("changed\n")
    github = AsyncMock()
    monkeypatch.setattr(code_hosts.GitHub, "_github", github)
    monkeypatch.setattr(code_hosts.GitHub, "_token", AsyncMock(return_value="t"))
    append = Mock()
    monkeypatch.setattr(events, "append", append)
    return env, github, append


async def test_a_retry_after_a_lost_reply_records_the_same_creation_from_github(
    publication: tuple[ActivityEnvironment, AsyncMock, Mock],
) -> None:
    env, github, append = publication
    pull = {"number": 7, "html_url": URL, "created_at": CREATED, "updated_at": "2026-12-31T02:34:56Z"}
    github.side_effect = [[], pull, []]
    append.side_effect = remote.Unreachable("events", "POST /v1/events")

    with pytest.raises(remote.Unreachable):
        await env.run(activities.publish, REQUEST)

    body = github.await_args_list[1].kwargs["json"]["body"]
    github.side_effect = [[{**pull, "html_url": URL.lower(), "body": body}]]
    append.side_effect = None
    found = await env.run(activities.publish, REQUEST)

    assert not found.created
    first, retry, summary = append.call_args_list
    fields = {"task_id": "t-1", "event_id": events.stable_id("pull_request_created", "github.com", "owner/repo", 7)}
    assert first == call("pull_request_created", {"pr_url": URL, "created_at": CREATED}, **fields)
    assert retry == call("pull_request_created", {"pr_url": URL.lower(), "created_at": CREATED}, **fields)
    assert summary.args[0] == "pull_request_summary"


async def test_a_watch_recovers_the_original_creation_not_a_later_fix(
    publication: tuple[ActivityEnvironment, AsyncMock, Mock],
) -> None:
    env, github, append = publication
    pull = {"number": 7, "html_url": URL, "created_at": CREATED}
    github.side_effect = [[], pull, []]
    await env.run(activities.publish, REQUEST)
    body = github.await_args_list[1].kwargs["json"]["body"]
    fix = provenance.Provenance(provenance.PULL_REQUEST, task="t-2", run="t-2:run-2", round=1)
    description = provenance.stamp(f"{body}\n\n## Fix round 1 (t-2:run-2)\n\nFixed it.", fix)
    github.side_effect = [{**pull, "body": description.replace("\n", "\r\n")}] * 2
    outbox = Mock()
    await sweep._watched_pull(code_hosts.of(), outbox, {"id": "t-2"}, "owner/repo", 7)
    outbox.emit.assert_not_called()
    await sweep._watched_pull(code_hosts.of(), outbox, {"id": "t-1"}, "owner/repo", 7)
    assert outbox.emit.call_args_list == [append.call_args_list[0]]


@pytest.mark.parametrize("created_at", [None, "not a time", "2026-12-30T01:23:45"])
async def test_a_missing_host_time_is_not_replaced_by_the_update_or_publish_time(
    publication: tuple[ActivityEnvironment, AsyncMock, Mock], created_at: str | None
) -> None:
    env, github, append = publication
    github.side_effect = [[], {"number": 7, "html_url": URL, "created_at": created_at, "updated_at": CREATED}, []]
    result = await env.run(activities.publish, REQUEST)
    assert result.created
    append.assert_called_once()
    assert append.call_args.args[0] == "pull_request_summary"


@pytest.mark.parametrize(
    "description",
    [
        "A person's pull request.",
        provenance.line(provenance.Provenance(provenance.PULL_REQUEST, task="t-1", run="t-1:run-0")),
        provenance.line(provenance.Provenance(provenance.PULL_REQUEST, task="t-2", run=REQUEST.run_id)),
    ],
)
async def test_an_existing_pull_request_is_not_a_creation(description: str, monkeypatch: pytest.MonkeyPatch) -> None:
    found = code_hosts.Published("mh/t-1", "main", "c", [], URL, False, created_at=CREATED, description=description)
    monkeypatch.setattr(code_hosts.GitHub, "publish", AsyncMock(return_value=found))
    append = Mock()
    monkeypatch.setattr(events, "append", append)
    await ActivityEnvironment().run(activities.publish, REQUEST)
    append.assert_not_called()


async def test_a_retry_of_a_fix_on_an_adopted_pull_request_does_not_claim_it(monkeypatch: pytest.MonkeyPatch) -> None:
    request = replace(REQUEST, branch="theirs", fix_round=1)
    signed = provenance.Provenance(provenance.PULL_REQUEST, task=request.task_id, run=request.run_id, round=1)
    body = provenance.stamp("Someone else's PR.\n\n## Fix round 1 (t-1:run-1)\n\nFixed it.", signed)
    found = code_hosts.Published("theirs", "main", "c", [], URL, False, created_at=CREATED, description=body)
    monkeypatch.setattr(code_hosts.GitHub, "publish", AsyncMock(return_value=found))
    monkeypatch.setattr(code_hosts.GitHub, "add_to_description", AsyncMock(return_value=body))
    append = Mock()
    monkeypatch.setattr(events, "append", append)
    await ActivityEnvironment().run(activities.publish, request)
    append.assert_called_once()
    assert append.call_args.args[0] == "pull_request_summary"
