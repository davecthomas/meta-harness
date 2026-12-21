"""What the Task API serves each reader of a task that waits for a sysadmin (tasks/service.py _sysadmins_step,
supervisor/rules.py FOR_SYSADMIN): the sysadmin gets the button that opens where they give it, and anyone else reads
that a sysadmin has the next step. No test calls GitHub."""

import pytest

from meta_harness import work
from meta_harness.supervisor import standing
from meta_harness.supervisor.loop import _owner_on_github
from meta_harness.supervisor.rules import Facts, decide

from muxxy_change import OWN, PAT, ROOT_USER, SAM, World, world  # noqa: F401
from planner.test_trust import people  # noqa: F401

from .test_approval_api import _by
from .test_task_service import SERVICE_KEY, _as, api, events, migrated  # noqa: F401

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def nobody_asking():
    yield
    work.Work.from_request(None).begin()


def _stopped(world: World, status: str, facts: Facts) -> str:  # noqa: F811
    """A Muxxy dev's task in this state, as the Task Manager found it."""
    task = world.task()
    world.conn.execute("UPDATE tasks.task SET status = %s WHERE id = %s", (status, task))
    standing.save(world.conn, task, decide(facts))
    return task


def _read(api, task: str, headers: dict) -> dict:  # noqa: F811
    answer = api.get(f"/v1/tasks/{task}", headers=headers)
    assert answer.status_code == 200, answer.text
    return answer.json()["standing"]


@pytest.mark.parametrize("permission", ["github_app", "github_app_permission"])
def test_a_task_that_waits_for_the_app_gives_a_sysadmin_its_button_and_its_dev_none(api, world, permission):  # noqa: F811
    task = _stopped(world, "failed", Facts(status="failed", goal="active", permission=permission))
    devs = _read(api, task, _by(PAT))
    assert (devs["moves"], devs["recommended"]) == (["retry", "cancel"], None), "a retry works only after it"
    assert devs["step"]["owner"] == "sysadmin" and devs["panel"]["opening"] == "A sysadmin has the next step."
    assert "waits for a sysadmin" in devs["said"]["text"]

    roots = _read(api, task, _by(ROOT_USER))
    assert (roots["moves"], roots["recommended"]) == (["install_app"], "install_app"), "the task is its dev's to retry"
    assert roots["labels"] == {"install_app": "Open the GitHub App"} and roots["step"]["owner"] == "operator"
    # Work that names nobody reads what the Task Manager recorded.
    assert _read(api, task, _as(SERVICE_KEY))["moves"] == ["install_app", "retry", "cancel"]


def test_a_merge_github_blocks_gives_a_sysadmin_the_pull_request_and_the_merge(api, world):  # noqa: F811
    blocked = Facts(status="ready", pull="open", goal="active", mergeable="blocked", auto_merge=True, owner_on_github=False)  # fmt: skip
    task = _stopped(world, "ready", blocked)
    roots, devs = _read(api, task, _by(ROOT_USER)), _read(api, task, _by(PAT))
    assert (roots["moves"], roots["recommended"]) == (["open_pull_request", "merge"], "open_pull_request")
    assert devs["recommended"] is None and devs["step"]["owner"] == "sysadmin"


def test_a_model_key_is_still_its_owners_to_add(api, world):  # noqa: F811
    task = _stopped(world, "failed", Facts(status="failed", goal="active", permission="model_key"))
    devs = _read(api, task, _by(PAT))
    assert devs["recommended"] == "add_model_key" and devs["step"]["owner"] == "operator"
    assert _read(api, task, _by(ROOT_USER))["moves"] == []


def test_only_a_muxxy_dev_has_no_access_of_their_own_to_muxxys_repo(world):  # noqa: F811
    task, elsewhere = {"repo": OWN}, {"repo": "acme/api"}
    assert not _owner_on_github({"owner": PAT}, task) and not _owner_on_github({"owner": SAM}, task)
    assert _owner_on_github({"owner": ROOT_USER}, task) and _owner_on_github(None, task)
    assert _owner_on_github({"owner": PAT}, elsewhere)
