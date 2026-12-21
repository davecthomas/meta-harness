"""Whom the merge commit of a change to Muxxy's own repo credits (run_service/merge_credit.py): its goal's owner in
`Meta-Harness-By`, and each Muxxy dev who wrote it as a co-author, by GitHub login and never by email."""

import asyncio

import pytest
from temporalio.testing import ActivityEnvironment

from meta_harness import owners
from meta_harness.planner import muxxy_devs
from meta_harness.run_service import activities, merge_credit, provenance
from meta_harness.run_service.shared import MergeRequest
from meta_harness.tasks import approvals

from muxxy_change import OWN, PAT, ROOT_USER, SAM, Wire, World, _record, wire, world  # noqa: F401
from planner.test_planner import migrated  # noqa: F401
from planner.test_trust import people  # noqa: F401

pytestmark = pytest.mark.db

ANA = "ana@example.com"
PATS, SAMS = "pat-gh <4242+pat-gh@users.noreply.github.com>", "sam-gh <sam-gh@users.noreply.github.com>"


@pytest.fixture
def connected(world, wire):  # noqa: F811
    """The sysadmin, a Muxxy dev whose account's number is kept, one who connected before it was, and a user."""
    world.connect(ROOT_USER, "root-gh", 1)
    world.connect(PAT.upper(), "pat-gh", 4242)
    world.connect(SAM, "sam-gh", None)
    world.connect(ANA, "ana-gh", 5)
    return world, wire


def _merged(connected: tuple[World, Wire], task: str) -> list[str]:
    """The lines of the merge commit's message GitHub is asked to make for the task's change."""
    world, wire = connected  # noqa: F811
    world.approve(task)
    assert world.merge(task).state == "merged"
    message = wire.bodies[-1]["commit_message"]
    lines = message.splitlines()
    assert "" not in lines, "every trailer is in the message's last paragraph, where git and GitHub read them"
    assert lines[0] == "Version: fix" and "example.com" not in message
    return lines


def _by(lines: list[str]) -> str:
    return provenance.parse_trailers("\n".join(lines)).get("by", "")


def _credited(lines: list[str]) -> list[str]:
    trailer = f"{provenance.CO_AUTHOR_TRAILER}: "
    return [line.removeprefix(trailer) for line in lines if line.startswith(trailer)]


@pytest.mark.parametrize(
    ("owner", "author", "editors", "by", "credited"),
    [
        (PAT, PAT, (), "pat-gh", [PATS]),
        # A connection made before the account's number was kept.
        (SAM, SAM, (), "sam-gh", [SAMS]),
        # The goal's owner first, then everyone who wrote the issue's words. The sysadmin gets no line.
        (SAM, PAT, (ROOT_USER,), "sam-gh", [SAMS, PATS]),
        (PAT, ROOT_USER, (SAM,), "pat-gh", [PATS, SAMS]),
        # A dev's issue in the sysadmin's own goal, whose pull request GitHub credits to the sysadmin.
        (ROOT_USER, PAT, (), "root-gh", [PATS]),
        (ROOT_USER, ROOT_USER, (), "root-gh", []),
        # Someone nobody can name, someone from outside and a user who is no Muxxy dev.
        (PAT, "", (), "pat-gh", [PATS]),
        (PAT, "mallory@elsewhere.com", (ANA,), "pat-gh", [PATS]),
    ],
)
def test_the_merge_commit_names_the_owner_and_each_dev_who_wrote_the_change(
    connected, owner, author, editors, by, credited
):
    world, _ = connected  # noqa: F811
    task = world.task(owner, author)
    world.jira.changed[world.ref] = list(editors)
    lines = _merged(connected, task)
    assert _by(lines) == by and _credited(lines) == credited


def test_a_system_goals_merge_credits_the_dev_whose_words_it_holds_and_names_no_owner(connected):
    world, _ = connected  # noqa: F811
    lines = _merged(connected, world.task(owners.SYSTEM, PAT, audience=owners.SYSADMIN))
    assert _by(lines) == "" and _credited(lines) == [PATS]


def test_an_author_known_by_a_github_account_gets_a_line_once_a_dev_connected_it_and_no_other(connected):
    """The account is found by its number: whoever took its old login is not credited for it."""
    world, _ = connected  # noqa: F811
    task = world.task(SAM, SAM)
    muxxy_devs.keep(world.ref, ["github:pat-old#4242", "github:sam-gh#99", "github:stranger#8", "github:ana-gh"], ())
    assert _credited(_merged(connected, task)) == [SAMS, PATS]


def test_whoever_steered_a_fix_is_credited_and_a_dev_with_no_connection_is_not(connected):
    world, wire = connected  # noqa: F811
    steered = world.task(PAT, PAT)
    approvals.steer(world.conn, steered, SAM)
    assert _credited(_merged(connected, steered)) == [PATS, SAMS]
    world.host.state = "open"
    world.conn.execute("DELETE FROM planner.github_connection WHERE identity = %s", (SAM,))
    alone = world.task(SAM, SAM)
    lines = _merged(connected, alone)
    assert _by(lines) == "" and _credited(lines) == []


def test_whose_change_it_is_is_worked_out_once_for_a_merge(connected, monkeypatch):
    """The gate's own answer credits the merge, so both speak of the same authors and nothing is read twice."""
    world, _ = connected  # noqa: F811
    task = world.task(SAM, PAT)
    world.approve(task)
    asked: list[str] = []
    ask = activities.change_gate.ask_standing
    monkeypatch.setattr(
        activities.change_gate, "ask_standing", lambda task_id: (asked.append(task_id), ask(task_id))[1]
    )
    assert world.merge(task).state == "merged" and asked == [task]


async def test_a_merge_to_any_other_repo_credits_nobody(connected):
    world, wire = connected  # noqa: F811
    request = MergeRequest(
        task_id="", repo="acme/api", pr_url="https://github.com/acme/api/pull/7", branch="mh/t-1", base="main",
        head_sha=wire.host.head, goal_id="", asked_for=True, by_operator=True, kind="fix",
    )  # fmt: skip
    assert (await ActivityEnvironment().run(activities.merge_pr, request)).state == "merged"
    message = wire.bodies[-1]["commit_message"]
    assert "Meta-Harness-By" not in message and provenance.CO_AUTHOR_TRAILER not in message
    standing = await asyncio.to_thread(activities.change_gate.ask_standing, world.task())
    ours, other = [await merge_credit.signed(repo, "t-1", standing) for repo in (OWN, "acme/api")]
    assert (ours.by, ours.co_authors) == ("pat-gh", (PATS,)) and (other.by, other.co_authors) == ("", ())
