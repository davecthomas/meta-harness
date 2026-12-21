"""Whose GitHub access merges a change to Muxxy's own repo (run_service/merge_as.py): the sysadmin's who approved it, for
the call that merges and no other, else the GitHub App's."""

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest
from temporalio.exceptions import ApplicationError

from meta_harness import acting, code_hosts
from meta_harness.run_service import merge_as, provenance
from meta_harness.supervisor import failures
from meta_harness.tasks import approvals
from meta_harness.work import Work

from muxxy_change import APP, GRAPHQL, OWN, PAT, ROOT_USER, SAM, Wire, World, _record, wire, world  # noqa: F401
from planner.test_planner import migrated  # noqa: F401
from planner.test_trust import people  # noqa: F401

pytestmark = pytest.mark.db

SOURCE = Path(__file__).resolve().parents[2] / "src" / "meta_harness"
ADA = "ada@example.com"
MERGE, BASE_IN = "merge", "bring the base in"


@pytest.mark.parametrize("yolo", [False, True])
def test_a_change_a_sysadmin_approved_is_merged_by_them_and_every_other_call_is_the_apps(world, wire, yolo):  # noqa: F811
    """Merge now and YOLO alike. Their connection is kept under their email as they signed in with it."""
    world.connect("Root@Example.com", "root-gh")
    task = world.task()
    world.approve(task, yolo=yolo)
    wire.behind = 2
    assert world.merge(task).state == "head_changed" and wire.writes == [(APP, BASE_IN)]
    assert world.merge(task).state == "merged"
    assert wire.writes == [(APP, BASE_IN), ("Root@Example.com", MERGE)]
    # Every read, its review decision's included, is the App's.
    reads = [who for who, method, path in wire.calls if method == "GET" or path == GRAPHQL]
    assert reads == [APP] * (len(wire.calls) - 2)
    assert world.told("merged_on_approval") == [], "GitHub shows whose merge it is"


def test_a_change_a_trusted_dev_approved_or_nobody_had_to_is_merged_by_the_app(world, wire):  # noqa: F811
    for who in (ROOT_USER, PAT, SAM):
        world.connect(who, who.partition("@")[0])
    _record(world.conn, "ass")
    _record(world.conn, "aaa", dev=SAM)
    reviewed = world.task()
    world.approve(reviewed, SAM, approvals.TRUSTED_DEV)
    assert world.merge(reviewed).state == "merged"

    world.host.state = "open"
    trusted = world.task(SAM, SAM, autonomy="yolo", auto_merge=True)
    assert world.merge(trusted).state == "merged"

    # The sysadmin asked for the merge of a change that waited for nobody, so it is not their approval that merges it.
    world.host.state = "open"
    asked = world.task(SAM, SAM)
    world.approve(asked)
    assert world.merge(asked, asked_for=True, by_operator=True).state == "merged"
    assert wire.writes == [(APP, MERGE)] * 3 and world.told("merged_on_approval") == []


@pytest.mark.parametrize("why", ["none", "broken", "unreadable", 401, 403, 404])
def test_a_sysadmin_whose_connection_does_not_work_is_named_on_the_timeline_and_the_app_merges(
    world,  # noqa: F811
    wire,  # noqa: F811
    monkeypatch,
    why,
):
    if why != "none":
        world.connect(ROOT_USER, "root-gh", state="broken" if why == "broken" else "connected")
    if why == "unreadable":
        monkeypatch.setattr(acting, "connected", lambda who: False)
    if isinstance(why, int):
        wire.refuses[ROOT_USER] = (why, False)
    task = world.task()
    world.approve(task)
    assert world.merge(task).state == "merged"
    assert wire.writes[-1] == (APP, MERGE) and world.host.merges == [world.host.head]
    [told] = world.told("merged_on_approval")
    assert told == {"pr_url": world.url(task), "approved_by": ROOT_USER, "merged_as": ""}
    kinds = [kind for kind, _ in world.events]
    assert kinds.index("merged_on_approval") > kinds.index("pull_request_merged"), "it is a note on the merge"


@pytest.mark.parametrize(
    "answered, again",
    [
        (502, True),
        # The answer was lost on its way, so the merge may have landed.
        (None, True),
        # GitHub asked for fewer calls, which it says with the same status as an account with no access.
        (403, True),
        # GitHub did not understand the call, which says nothing of whose access it was.
        (400, False),
    ],
)
def test_a_failure_that_is_not_of_their_access_is_raised_and_the_app_does_not_step_in(world, wire, answered, again):  # noqa: F811
    world.connect(ROOT_USER, "root-gh")
    wire.refuses[ROOT_USER] = (answered, again)
    task = world.task()
    world.approve(task)
    with pytest.raises(ApplicationError) as failed:
        world.merge(task)
    assert failed.value.non_retryable is not again
    assert wire.writes == [(ROOT_USER, MERGE)] and world.host.merges == []


def test_a_sysadmins_connection_never_merges_past_the_repos_rules(world, wire):  # noqa: F811
    """GitHub lets a sysadmin merge while a required check fails, so while it says the rules do not hold the App asks,
    and is refused as for any other change."""
    world.connect(ROOT_USER, "root-gh")
    task = world.task()
    world.approve(task)
    wire.states = ["blocked"]
    answer = world.merge(task, asked_for=True, by_operator=True)
    assert (answer.state, answer.held) == ("blocked", "") and world.host.merges == []
    assert wire.writes == [(APP, MERGE)] and world.told("merged_on_approval") == []
    wire.states = ["clean"]
    assert world.merge(task).state == "merged" and wire.writes[-1] == (ROOT_USER, MERGE)


@pytest.mark.parametrize(
    "states, merged_by",
    [
        # GitHub works it out after each push, so it is asked again.
        (["unknown", "clean"], ROOT_USER),
        # Only a check no rule requires did not pass.
        (["unstable"], ROOT_USER),
        (["unknown"], APP),
        (["draft"], APP),
    ],
)
def test_a_sysadmins_connection_waits_until_github_says_the_rules_hold(world, wire, states, merged_by):  # noqa: F811
    world.connect(ROOT_USER, "root-gh")
    task = world.task()
    world.approve(task)
    wire.states = states
    assert world.merge(task).state == "merged" and wire.writes == [(merged_by, MERGE)]
    assert len(world.told("merged_on_approval")) == (merged_by == APP)


def test_a_devs_change_in_a_sysadmins_goal_is_merged_by_the_sysadmin_who_approved_it(world, wire):  # noqa: F811
    world.conn.execute(
        "INSERT INTO planner.console_user (email, role, status, invited_by) VALUES (%s, 'admin', 'active', 'x')", (ADA,)
    )
    world.connect(ROOT_USER, "root-gh")
    world.connect(ADA, "ada-gh", 8)
    for approved_by, merged_by, told in ((ROOT_USER, ROOT_USER, []), (ADA, ADA, [])):
        world.host.state, wire.calls = "open", []
        task = world.task(ROOT_USER, PAT, acts_as=ROOT_USER)
        world.approve(task, approved_by)
        with Work(acts_as=ROOT_USER).run():
            assert world.merge(task).state == "merged"
        assert wire.writes == [(merged_by, MERGE)] and world.told("merged_on_approval") == told
        assert {who for who, method, _ in wire.calls if method == "GET"} == {ROOT_USER}
    # Ada's connection stopped working: the goal's own access merges it, and the timeline says whose approval it was.
    world.host.state, wire.calls = "open", []
    wire.refuses[ADA] = (401, False)
    task = world.task(ROOT_USER, PAT, acts_as=ROOT_USER)
    world.approve(task, ADA)
    with Work(acts_as=ROOT_USER).run():
        assert world.merge(task).state == "merged"
    assert wire.writes == [(ADA, MERGE), (ROOT_USER, MERGE)]
    [told_now] = world.told("merged_on_approval")
    assert (told_now["approved_by"], told_now["merged_as"]) == (ADA, ROOT_USER)


def test_a_sysadmins_own_goal_is_theirs_at_every_call_and_asks_github_nothing_more(world, wire):  # noqa: F811
    """GitHub answers a merge in their own goal as it did before anyone's approval was asked for."""
    world.connect(ROOT_USER, "root-gh")
    task = world.task(ROOT_USER, PAT, acts_as=ROOT_USER)
    world.approve(task)
    wire.states = ["unknown"]
    with Work(acts_as=ROOT_USER).run():
        assert world.merge(task).state == "merged"
    assert wire.writes == [(ROOT_USER, MERGE)] and world.told("merged_on_approval") == []


async def test_a_connection_merges_only_the_head_github_said_is_clear(world, wire):  # noqa: F811
    before = world.host.head
    world.host.push({"src/other.py": "+more"})
    answer = await code_hosts.GitHub().merge_pull_request(OWN, 7, before, merges_as=ROOT_USER)
    assert answer[0] == code_hosts.NOT_CLEAR and wire.writes == []


async def test_a_merge_with_a_connection_names_people_by_login(world, wire):  # noqa: F811
    world.connect(PAT, "pat-gh", 8)
    signed = provenance.Provenance(provenance.COMMIT, by=PAT)
    answer = await code_hosts.GitHub().merge_pull_request(
        OWN, 7, world.host.head, kind="fix", provenance=signed, merges_as=ROOT_USER
    )
    assert answer[0] == "merged" and wire.writes == [(ROOT_USER, MERGE)]
    assert "pat-gh" in wire.bodies[-1]["commit_message"] and "example.com" not in wire.bodies[-1]["commit_message"]


async def test_an_approval_gives_its_connection_to_muxxys_own_repo_alone(world, wire):  # noqa: F811
    world.connect(ROOT_USER, "root-gh")
    row = {"approved_by": ROOT_USER, "approved_as": approvals.SYSADMIN}
    gate = SimpleNamespace(approved=True, row=row, change=SimpleNamespace(state="open"))
    request = SimpleNamespace(head_sha=world.host.head, base=None, kind="fix", pr_url="", task_id="t")
    signed = provenance.Provenance(provenance.COMMIT)
    for repo, merged_by in (("acme/api", APP), (OWN, ROOT_USER)):
        world.host.state = "open"
        made = await merge_as.merge(request, gate, repo, 7, signed)
        assert made.answer[0] == "merged" and wire.writes[-1] == (merged_by, MERGE)


def test_the_operator_key_merges_as_the_sysadmin_its_label_names(world, wire):  # noqa: F811
    world.connect(ROOT_USER, "root-gh")
    for label, merged_by in ((ROOT_USER, ROOT_USER), ("ops", APP)):
        world.host.state, wire.calls = "open", []
        task = world.task()
        world.approve(task, label, approvals.OPERATOR_KEY)
        assert world.merge(task).state == "merged" and wire.writes == [(merged_by, MERGE)]
    assert [told["approved_by"] for told in world.told("merged_on_approval")] == ["ops"]


def test_a_merge_that_had_landed_says_nothing_of_whose_access_made_it(world, wire):  # noqa: F811
    """GitHub's answer to the merge was lost, so it is asked again, by when only the first try knows who made it."""
    task = world.task()
    world.approve(task)
    world.host.state = "merged"
    assert world.merge(task).state == "merged" and world.told("merged_on_approval") == []


def test_a_change_that_waits_calls_github_with_nobodys_access(world, wire):  # noqa: F811
    world.connect(ROOT_USER, "root-gh")
    world.connect(PAT, "pat-gh", 8)
    assert world.merge(world.task(), by_operator=True).held == failures.HELD_APPROVAL
    assert wire.writes == [] and world.host.merges == []


def test_only_a_sysadmin_now_with_a_connection_that_works_has_one_for_the_merge(world, wire, monkeypatch):  # noqa: F811
    world.connect(ROOT_USER, "root-gh")
    world.connect(PAT, "pat-gh", 8)
    assert acting.for_approved_merge("ROOT@example.com") == ROOT_USER
    assert acting.for_approved_merge(PAT) == "" and acting.for_approved_merge("ops") == ""
    monkeypatch.setenv("MH_SYSADMINS", ADA)
    assert acting.for_approved_merge(ROOT_USER) == "", "an admin the deployment does not name is no sysadmin"


# Only the merge takes it


def _files(word: str) -> set[str]:
    """The source files that say this word."""
    return {str(path.relative_to(SOURCE)) for path in SOURCE.rglob("*.py") if word in path.read_text(encoding="utf-8")}


def _functions(file: str, word: str) -> set[str]:
    """The functions of the file whose code, past its docstring and comments, says this word."""
    found = set()
    for node in ast.walk(ast.parse((SOURCE / file).read_text(encoding="utf-8"))):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            code = node.body[1:] if ast.get_docstring(node) else node.body
            if word in "\n".join(ast.unparse(part) for part in code):
                found.add(node.name)
    return found


def test_no_other_call_can_take_the_approving_sysadmins_connection():
    """The connection is found for the merge alone, handed to the merge alone, and used by its last call alone."""
    adapter, asks = "code_hosts/github.py", "run_service/merge_as.py"
    assert _files("for_approved_merge") == {"acting.py", asks} and _functions(asks, "for_approved_merge") == {"merge"}
    assert _files("merges_as") == {"code_hosts/base.py", adapter, asks} and _functions(asks, "merges_as") == {"merge"}
    assert _files("merge_as.merge(") == {"run_service/activities.py"}
    assert _functions("run_service/activities.py", "merge_as.merge(") == {"merge_pr"}
    assert _functions(adapter, "merges_as") == {"merge_pull_request", "_put_merge"}
    assert _functions(adapter, "_put_merge") == {"merge_pull_request"}
    # GitHub is called as a person here alone: as the work's own (acting.for_repo), or as the merge's.
    assert _files("acting.call(") == {adapter} and _functions(adapter, "acting.call(") == {"_github", "_put_merge"}


def test_muxxys_own_merge_waits_for_a_reviewers_approval_and_a_persons_press_may_merge_past_it(world, wire):  # noqa: F811
    """GitHub wanted an approving review of PR #135 that it did not have (t-ff5a9592cbe1). Muxxy never merges past one
    on its own, even with access that may; a person who may presses Merge themselves (supervisor/rules.py
    _review_holds agrees)."""
    task = world.task()
    world.approve(task)
    wire.review, wire.bypass = "REVIEW_REQUIRED", True
    waits = world.merge(task)
    assert (waits.state, waits.review, waits.reviewers) == ("blocked", "required", ["sam-gh"])
    assert world.host.merges == [] and (APP, MERGE) not in wire.writes, "nothing asked GitHub to merge it"
    pressed = world.merge(task, asked_for=True, by_operator=True)
    assert pressed.state == "merged", "a person's press may merge past the rule"


def test_a_request_for_changes_on_a_repo_with_no_review_rule_does_not_hold_muxxys_merge(world, wire):  # noqa: F811
    """reviewDecision is CHANGES_REQUESTED after any Request changes review, rule or no rule; only a merge GitHub blocks
    for it is held (susseau/treadlink#28)."""
    task = world.task()
    world.approve(task)
    wire.review, wire.merge_state = "CHANGES_REQUESTED", "CLEAN"
    assert world.merge(task).state == "merged"


@pytest.mark.parametrize("bypass", [False, True])
def test_an_unworked_out_merge_state_is_githubs_to_settle_unless_muxxys_access_could_merge_past_it(
    world,  # noqa: F811
    wire,  # noqa: F811
    bypass,
):
    task = world.task()
    world.approve(task)
    wire.review, wire.merge_state, wire.bypass = "REVIEW_REQUIRED", "UNKNOWN", bypass
    answer = world.merge(task)
    if bypass:
        assert answer.state == "blocked" and world.host.merges == [], "never past the rule on Muxxy's own"
    else:
        assert answer.state == "merged", "GitHub decides at the merge"
