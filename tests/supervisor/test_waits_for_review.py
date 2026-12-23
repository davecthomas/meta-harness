"""A pull request GitHub merges only once it has an approving review its repo requires waits for that review.

Muxxy once told a person "Pull request #135 is ready to merge... press Merge" while the repo still wanted an approving
review, and GitHub refused the merge (t-ff5a9592cbe1). Now the Task Manager reads GitHub's reviewDecision for a pull
request GitHub blocks, offers no Merge and says nothing is ready while the review is missing, names who GitHub asked,
and goes on by itself once it is approved. No test reaches GitHub or the database.
"""

from types import SimpleNamespace

import pytest

from meta_harness import code_hosts, said
from meta_harness.code_hosts import ReviewNeed
from meta_harness.planner import actions
from meta_harness.run_service import task_activities
from meta_harness.run_service.shared import MergeResult, TaskStatusRequest
from meta_harness.run_service.workflows import _refused
from meta_harness.supervisor import failures, rules
from meta_harness.supervisor.rules import Facts, decide

PR = "https://github.com/acme/api/pull/135"


def _waiting(auto_merge: bool, **facts) -> Facts:
    return Facts(
        "ready", pull="open", goal="active", auto_merge=auto_merge, mergeable="review_required", number=135, **facts
    )


@pytest.mark.parametrize("auto_merge", [False, True], ids=["a person merges", "the goal merges by itself"])
def test_a_pull_request_that_needs_an_approving_review_offers_no_merge_and_waits(auto_merge):
    decision = decide(_waiting(auto_merge, reviewers=("sarath-cat",)))
    assert (decision.owner, decision.situation, decision.action) == ("supervisor", "merge_waits_for_review", "wait")
    assert "merge" not in decision.moves, "no Merge while GitHub wants a review"
    text = said.kind_text(decision.kind, decision.facts)
    assert "approving review of pull request #135" in text and "sarath-cat" in text
    assert "ready to merge" not in text.lower()


def test_with_nobody_asked_the_sentence_names_who_may_approve():
    decision = decide(_waiting(False))
    assert "someone with write access to the repository" in said.kind_text(decision.kind, decision.facts)


def test_once_approved_it_merges_by_itself_or_offers_merge():
    approved = {"pull": "open", "goal": "active", "mergeable": "clean", "number": 135}
    assert decide(Facts("ready", auto_merge=True, **approved)).action == "merge"
    by_person = decide(Facts("ready", auto_merge=False, **approved))
    assert (by_person.owner, by_person.situation) == ("operator", "ready")


def test_a_day_with_no_approval_asks_the_goals_owner_to_get_one():
    decision = decide(_waiting(False, stale=True))
    assert (decision.owner, decision.situation) == ("operator", "review_wait_stale")
    assert decision.moves[0] == "open_pull_request" and "merge" not in decision.moves
    assert "approve it on GitHub" in decision.ask


def test_a_ready_task_that_waits_for_a_review_is_no_merge_to_press():
    task = {"id": "t-1", "status": "ready", "pr_url": PR, "reason_kind": failures.REVIEW_WAIT}
    assert not actions.waits_on_operator(task), "before the Task Manager looks, it is the reviewer's"
    stale = {**task, "standing": {"owner": "operator", "situation": failures.REVIEW_STALE}}
    goal = {"id": "g-1", "status": "active", "label": ""}
    link = {"ref": "VL-1", "task_id": "t-1", "state": "open", "title": "x"}
    [need] = actions.for_goal(goal, [link], [stale])
    assert need["action"] == "open_task", "a day with no approval asks for one, never a Merge"


def test_a_merge_github_refused_for_a_review_says_so():
    refused = MergeResult(state="blocked", review="required", reviewers=["sarath-cat"])
    text = _refused("The review passed.", "pull request #135", refused, {"number": 135})
    assert "approving review of pull request #135" in text and "sarath-cat" in text
    assert "a rule on its branch is not met" not in text


class _Tasks:
    def __init__(self) -> None:
        self.set: list[tuple] = []

    def set_status(self, task_id, status, reason, **fields):
        self.set.append((status, reason, fields))
        return {"status": status}


@pytest.mark.parametrize(
    "need",
    [
        ReviewNeed("REVIEW_REQUIRED", ("sarath-cat",), blocked=True),
        ReviewNeed("APPROVED"),
        None,
        # GitHub has not worked out yet whether its rules block the merge.
        ReviewNeed("REVIEW_REQUIRED", unknown=True),
        ReviewNeed("REVIEW_REQUIRED", unknown=True, bypass=True),
    ],
)
async def test_a_ready_status_says_how_the_pull_request_stands_on_github(monkeypatch, need):
    tasks = _Tasks()
    monkeypatch.setattr(task_activities, "_tasks", lambda: tasks)

    async def review_needed(repo, number):
        if need is None:
            raise code_hosts.CodeHostError("GitHub did not answer")
        return need

    monkeypatch.setattr(code_hosts, "of", lambda *a, **k: SimpleNamespace(review_needed=review_needed))
    request = TaskStatusRequest("t-1", "ready", "The review passed. It is ready to merge.", PR, "ready_for_merge")
    await task_activities.set_task_status(request)
    [(status, reason, fields)] = tasks.set
    assert status == "ready"
    if need is None or need.unknown:
        assert fields["reason_kind"] == "merge_review_unread", "GitHub did not say: never said to be ready"
        assert "ready to merge" not in reason.lower()
        assert need is None or not need.required, "GitHub settles it at the merge"
    elif need.required:
        assert fields["reason_kind"] == "merge_waits_for_review"
        assert fields["reason_facts"] == {"number": 135, "reviewers": ["sarath-cat"]}
        assert reason.startswith("The review passed.") and "ready to merge" not in reason and "sarath-cat" in reason
    else:
        assert fields["reason_kind"] == "ready_for_merge", "an approved one is as the run said"


def _github(answers: dict[str, object], asked: list | None = None):
    async def github(self, repo, permissions, method, path, **kwargs):
        if asked is not None:
            asked.append((method, path))
        return answers[path]

    return github


async def test_github_says_the_decision_who_was_asked_and_whether_a_code_owner_was(monkeypatch):
    graphql = {
        "data": {
            "repository": {
                "pullRequest": {
                    "reviewDecision": "REVIEW_REQUIRED",
                    "mergeStateStatus": "BLOCKED",
                    "viewerCanMergeAsAdmin": False,
                    "reviewRequests": {"nodes": [{"asCodeOwner": True}]},
                }
            }
        }
    }
    reviewers = {"users": [{"login": "sarath-cat"}], "teams": [{"slug": "data"}]}
    asked: list = []
    answers = {"/graphql": graphql, "/repos/acme/api/pulls/135/requested_reviewers": reviewers}
    monkeypatch.setattr(code_hosts.GitHub, "_github", _github(answers, asked))
    need = await code_hosts.GitHub().review_needed("acme/api", 135)
    assert need.approval and need.code_owner and not need.bypass
    assert need.reviewers == ("sarath-cat", "acme/data"), "teams by REST, which needs no organization access"
    assert asked == [("POST", "/graphql"), ("GET", "/repos/acme/api/pulls/135/requested_reviewers")]


async def test_an_answer_with_errors_beside_its_data_still_says_the_decision(monkeypatch):
    partial = {
        "data": {
            "repository": {
                "pullRequest": {
                    "reviewDecision": "CHANGES_REQUESTED",
                    "mergeStateStatus": "BLOCKED",
                    "reviewRequests": None,
                }
            }
        },
        "errors": [{"message": "Resource not accessible by integration", "path": ["reviewRequests"]}],
    }
    answers = {"/graphql": partial, "/repos/acme/api/pulls/135/requested_reviewers": {}}
    monkeypatch.setattr(code_hosts.GitHub, "_github", _github(answers))
    need = await code_hosts.GitHub().review_needed("acme/api", 135)
    assert need.changes and need.required

    nothing = {"/graphql": {"errors": [{"message": "Could not resolve to a PullRequest"}]}}
    monkeypatch.setattr(code_hosts.GitHub, "_github", _github(nothing))
    with pytest.raises(code_hosts.CodeHostError, match="needs a review"):
        await code_hosts.GitHub().review_needed("acme/api", 135)


def test_a_graphql_read_is_safe_to_send_again():
    import httpx

    from meta_harness import github_app

    assert github_app.graphql_read(httpx.Request("POST", "https://api.github.com/graphql"))
    assert not github_app.graphql_read(httpx.Request("POST", "https://api.github.com/repos/o/r/pulls"))


def test_a_reviewers_request_for_changes_asks_for_them_and_never_waits_for_an_approval():
    decision = decide(Facts("ready", pull="open", goal="active", mergeable="changes_requested", number=135))
    assert (decision.owner, decision.situation) == ("operator", "merge_changes_requested")
    assert decision.moves[0] == "open_pull_request" and "merge" not in decision.moves
    text = said.kind_text(decision.kind, decision.facts)
    assert "asked for changes" in text and "to approve it" not in text


@pytest.mark.parametrize(
    "facts",
    [
        Facts("ready", pull="open", goal="active", mergeable="review_required", security_refused=True, number=1),
        Facts("ready", pull="open", goal="active", mergeable="review_required", unreviewed=True, number=1),
        Facts(
            "review_unresolved", pull="open", goal="active", mergeable="review_required", clean_review=True, number=1
        ),
    ],
    ids=["a security review refused it", "no model reviewed it", "its review passed but its loop stopped"],
)
def test_no_path_offers_merge_or_a_paid_fix_while_github_wants_an_approval(facts):
    decision = decide(facts)
    assert (decision.situation, decision.action) == ("merge_waits_for_review", "wait"), decision


def test_a_person_who_may_merge_past_the_rule_keeps_merge_and_muxxy_never_merges_past_it():
    by_person = decide(_waiting(False, review_bypass=True))
    assert (by_person.owner, by_person.situation) == ("operator", "ready") and "merge" in by_person.moves
    itself = decide(_waiting(True, review_bypass=True))
    assert (itself.owner, itself.situation, itself.action) == ("operator", "merge_review_bypass", ""), (
        "Muxxy never merges past it: a person may"
    )


def test_a_code_owner_or_several_reviewers_are_named_as_github_asked_them():
    owner = decide(_waiting(False, code_owner=True))
    assert "a code owner to approve it" in said.kind_text(owner.kind, owner.facts)
    two = decide(_waiting(False, reviewers=("ann", "bob")))
    assert "ann or bob to approve it" in said.kind_text(two.kind, two.facts)


async def test_a_ready_status_that_github_is_slow_to_say_of_is_unread_and_keeps_the_runs_opening(monkeypatch):
    import asyncio

    tasks = _Tasks()
    monkeypatch.setattr(task_activities, "_tasks", lambda: tasks)
    monkeypatch.setattr(task_activities, "REVIEW_READ_SECONDS", 0.01)

    async def slow(repo, number):
        await asyncio.sleep(1)

    monkeypatch.setattr(code_hosts, "of", lambda *a, **k: SimpleNamespace(review_needed=slow))
    reason = "Its checks passed and a review passed. Pull request #135 is ready to merge. Press Merge."
    request = TaskStatusRequest("t-1", "ready", reason, PR, "ready_for_merge", {"found": "passed"})
    await task_activities.set_task_status(request)
    [(status, said_now, fields)] = tasks.set
    assert status == "ready" and fields["reason_kind"] == "merge_review_unread"
    assert fields["reason_facts"] == {"found": "passed", "number": 135}
    assert said_now.startswith("Its checks passed and a review passed.") and "ready to merge" not in said_now


def test_the_tracker_and_the_goals_update_never_say_ready_to_merge_while_a_reviewer_has_it():
    from meta_harness.planner import tracker_progress, updates

    task = {
        "id": "t-1",
        "status": "ready",
        "pr_url": PR,
        "reason_kind": "merge_waits_for_review",
        "reason_facts": {"number": 135, "reviewers": ["sarath-cat"]},
        "status_reason": "The review passed.",
    }
    told = tracker_progress.told_for(task)
    assert told.key == f"in_review:merge_waits_for_review:{PR}" and "ready to merge" not in told.comment
    assert "sarath-cat" in told.comment
    approved = {**task, "standing": {"owner": "operator", "situation": "ready"}}
    assert "ready to merge" in tracker_progress.told_for(approved, told.key).comment, "told again once it is approved"
    link = {"ref": "VL-1", "state": "open", "task_id": "t-1"}
    assert "approving review" in updates.stage(link, task, False)


def test_the_wait_has_an_end_and_its_words_are_said_once():
    assert rules.GOES_STALE["merge_waits_for_review"] == "review_wait_stale"
    assert "merge_waits_for_review" in said.KINDS and "review_wait_stale" in said.KINDS


def test_the_task_shows_that_it_waits_for_a_review_until_it_is_approved():
    from meta_harness import shown

    task = {"status": "ready", "pr_url": PR, "reason_kind": "merge_waits_for_review"}
    assert shown.of_task(task) == "waits_for_review", "not Ready to merge"
    waiting = {**task, "standing": {"owner": "supervisor", "situation": "merge_waits_for_review"}}
    assert shown.of_task(waiting) == "waits_for_review"
    approved = {**task, "standing": {"owner": "operator", "situation": "ready"}}
    assert shown.of_task(approved) == "ready", "the Task Manager's word that it was approved comes first"


def test_a_task_of_no_goal_or_on_muxxys_own_repo_with_no_app_asks_a_sysadmin(monkeypatch):
    from meta_harness.planner import muxxy_devs

    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: "davecthomas/meta-harness")
    reason = (
        "CodeHostError: no GitHub App for stagwell-machine: add stagwell-machine=<app id>:<key file> to MH_GITHUB_APPS"
    )
    goal_task = {"status": "failed", "status_reason": reason, "goal_id": "g-1", "repo": "stagwell-machine/x"}
    assert failures.of(goal_task).permission == "github_connection", "a goal works through its owner's connection"
    assert failures.of({**goal_task, "goal_id": None}).permission == "github_app", "no person to act as"
    own = {**goal_task, "repo": "davecthomas/meta-harness"}
    assert failures.of(own).permission == "github_app", "a Muxxy dev's work on Muxxy's repo is the App's"


async def test_a_request_for_changes_on_a_repo_with_no_review_rule_holds_nothing(monkeypatch):
    """A Request changes review sets reviewDecision on a repo with no review rule too, where GitHub still merges it
    (susseau/treadlink#28): only a merge GitHub blocks is held."""
    clean = {
        "data": {"repository": {"pullRequest": {"reviewDecision": "CHANGES_REQUESTED", "mergeStateStatus": "CLEAN"}}}
    }
    answers = {"/graphql": clean, "/repos/acme/api/pulls/9/requested_reviewers": {}}
    monkeypatch.setattr(code_hosts.GitHub, "_github", _github(answers))
    need = await code_hosts.GitHub().review_needed("acme/api", 9)
    assert need.decision == "CHANGES_REQUESTED" and not need.required


async def test_who_was_asked_is_only_named_and_a_failed_read_of_it_keeps_the_decision(monkeypatch):
    blocked = {
        "data": {"repository": {"pullRequest": {"reviewDecision": "REVIEW_REQUIRED", "mergeStateStatus": "BLOCKED"}}}
    }

    async def github(self, repo, permissions, method, path, **kwargs):
        if path == "/graphql":
            return blocked
        raise code_hosts.CodeHostError("GitHub answered 403", status=403)

    monkeypatch.setattr(code_hosts.GitHub, "_github", github)
    need = await code_hosts.GitHub().review_needed("acme/api", 9)
    assert need.approval and need.reviewers == ()


def test_an_owner_who_may_merge_past_the_rule_is_offered_merge_when_the_goal_merges_by_itself():
    waits = decide(_waiting(True, review_bypass=True))
    assert (waits.owner, waits.situation) == ("operator", "merge_review_bypass") and waits.moves[0] == "merge"
    text = said.kind_text(waits.kind, waits.facts)
    assert "may merge past that rule" in text and "Muxxy won't merge past it" in text, "its own sentence"
    assert decide(_waiting(True, review_bypass=True, stale=True)).situation == "merge_review_bypass", (
        "asked at once, so it never goes stale"
    )
    task = {"id": "t-1", "status": "ready", "pr_url": PR, "reason_kind": "merge_waits_for_review"}
    asked = {**task, "standing": {"owner": "operator", "situation": "merge_review_bypass"}}
    goal = {"id": "g-1", "status": "active", "label": ""}
    [need] = actions.for_goal(goal, [{"ref": "VL-1", "task_id": "t-1", "state": "open", "title": "x"}], [asked])
    assert need["action"] == "merge", "the needs list offers its Merge"
    assert decide(_waiting(True)).owner == "supervisor", "with no bypass, Muxxy waits and offers nothing"


def test_a_failed_read_with_nothing_said_before_waits_whoever_merges_it():
    for auto in (False, True):
        facts = Facts("ready", pull="open", goal="active", auto_merge=auto, mergeable="review_unread", number=1)
        decision = decide(facts)
        assert (decision.owner, decision.situation, decision.action) == ("supervisor", "merge_review_unread", "wait")


def test_the_acting_lookup_runs_inside_the_errors_interceptor():
    """The first interceptor is outermost, so a failure of the acting lookup is logged and marked like any
    activity's (run_service/errors_interceptor.py)."""
    from pathlib import Path

    from meta_harness.run_service import worker

    source = Path(worker.__file__).read_text(encoding="utf-8")
    assert "interceptors=[ErrorsInterceptor(), ActingInterceptor()]" in source


@pytest.mark.parametrize("bypass", [False, True])
async def test_a_merge_state_github_has_not_worked_out_is_unread_and_never_ready(monkeypatch, bypass):
    tasks = _Tasks()
    monkeypatch.setattr(task_activities, "_tasks", lambda: tasks)

    async def unread(repo, number):
        return ReviewNeed("REVIEW_REQUIRED", unknown=True, bypass=bypass)

    monkeypatch.setattr(code_hosts, "of", lambda *a, **k: SimpleNamespace(review_needed=unread))
    await task_activities.set_task_status(TaskStatusRequest("t-1", "ready", "Ready to merge.", PR, "ready_for_merge"))
    [(status, reason, fields)] = tasks.set
    assert fields["reason_kind"] == "merge_review_unread" and "ready to merge" not in reason.lower()
    assert not ReviewNeed("REVIEW_REQUIRED", unknown=True).required, "GitHub settles it at the merge"
