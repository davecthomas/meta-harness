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
from meta_harness.supervisor import rules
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
    task = {"id": "t-1", "status": "ready", "pr_url": PR, "reason_kind": actions.WAITS_FOR_REVIEW}
    assert not actions.waits_on_operator(task), "before the Task Manager looks, it is the reviewer's"
    stale = {**task, "standing": {"owner": "operator", "situation": actions.REVIEW_STALE}}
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


@pytest.mark.parametrize("need", [ReviewNeed("REVIEW_REQUIRED", ("sarath-cat",)), ReviewNeed("APPROVED"), None])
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
    if need is not None and need.required:
        assert fields["reason_kind"] == "merge_waits_for_review"
        assert fields["reason_facts"] == {"number": 135, "reviewers": ["sarath-cat"]}
        assert "ready to merge" not in reason and "sarath-cat" in reason
    else:
        assert fields["reason_kind"] == "ready_for_merge", "an approved one, or one GitHub did not say of, is as said"


async def test_github_says_who_was_asked_for_the_review(monkeypatch):
    answer = {
        "data": {
            "repository": {
                "pullRequest": {
                    "reviewDecision": "REVIEW_REQUIRED",
                    "reviewRequests": {
                        "nodes": [
                            {"requestedReviewer": {"login": "sarath-cat"}},
                            {"requestedReviewer": {"slug": "data", "organization": {"login": "acme"}}},
                        ]
                    },
                }
            }
        }
    }
    asked = []

    async def github(self, repo, permissions, method, path, **kwargs):
        asked.append((method, path, kwargs["json"]["variables"]))
        return answer

    monkeypatch.setattr(code_hosts.GitHub, "_github", github)
    need = await code_hosts.GitHub().review_needed("acme/api", 135)
    assert need.required and need.reviewers == ("sarath-cat", "acme/data")
    assert asked == [("POST", "/graphql", {"owner": "acme", "name": "api", "number": 135})]

    async def errors(self, repo, permissions, method, path, **kwargs):
        return {"errors": [{"message": "Could not resolve to a PullRequest"}]}

    monkeypatch.setattr(code_hosts.GitHub, "_github", errors)
    with pytest.raises(code_hosts.CodeHostError, match="needs a review"):
        await code_hosts.GitHub().review_needed("acme/api", 135)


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
