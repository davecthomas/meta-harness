"""A task's pull request says its ticket first in its title, and its branch keeps its name."""

import pytest
from temporalio.testing import ActivityEnvironment

from meta_harness import code_hosts
from meta_harness.run_service import activities, run_provenance
from meta_harness.run_service.shared import PublishRequest

REPO = "owner/repo"


@pytest.mark.parametrize(
    ("issue", "closes", "tag"),
    [
        ("jira:VL-15005", "", "[VL-15005]"),
        ("github:owner/repo#7", "owner/repo#7", "[#7]"),
        ("github:Owner/Repo#7", "", "[#7]"),
        ("github:owner/other#7", "", "[owner/other#7]"),
        ("", "owner/repo#7", "[#7]"),
        ("mh:i-0123456789ab", "", "[no ticket]"),
        ("", "", "[no ticket]"),
    ],
)
def test_the_title_starts_with_the_ticket(issue: str, closes: str, tag: str) -> None:
    assert run_provenance.titled("Fix it", {"issue": issue}, REPO, closes) == f"{tag} Fix it"


def test_a_run_with_no_record_has_no_ticket_and_a_tag_is_never_doubled() -> None:
    assert run_provenance.titled("Fix it", None, REPO) == "[no ticket] Fix it"
    assert run_provenance.titled("[VL-1] Fix it", {"issue": "jira:VL-1"}, REPO) == "[VL-1] Fix it"


async def test_the_publish_posts_the_tagged_title(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: dict[str, object] = {}

    async def publish(self: code_hosts.GitHub, **kwargs: object) -> None:
        sent.update(kwargs)

    monkeypatch.setattr(code_hosts.GitHub, "publish", publish)
    request = PublishRequest(
        run_id="r-1",
        repo=REPO,
        ticket="",
        title="Fix it",
        candidate="harness:a/b:c",
        summary=None,
        spent_usd="0",
        branch="mh/VL-1-t-1",
        provenance={"issue": "jira:VL-1"},
    )
    await ActivityEnvironment().run(activities.publish, request)
    assert sent["title"] == "[VL-1] Fix it" and str(sent["commit_message"]).startswith("[VL-1] Fix it\n")
    assert sent["branch"] == "mh/VL-1-t-1"
