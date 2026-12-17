"""Each adapter gives an issue a label and takes one off, as System health does with its own (health/filing.py), and
the routers send each call to the tracker the ref names. GitHub and Jira are fakes."""

import pytest

from meta_harness.github_app import GitHubAppError
from meta_harness.trackers import GitHubTracker, TrackerError, Trackers
from meta_harness.trackers.router import WithOwn

from .test_jira import Jira, tracker
from .test_trackers import REF, Apps, Other

pytestmark = pytest.mark.usefixtures("unchecked_text")

# A label with a character a path must encode.
LABEL = "fix:me"


async def test_github_adds_a_label_and_takes_one_off_and_a_label_the_issue_lacks_is_no_failure():
    apps = Apps()
    github = GitHubTracker(apps, label=lambda: "bot")

    await github.add_label(REF, LABEL)
    await github.remove_label(REF, LABEL)

    # The meta-harness's own label first, once, as before every write.
    assert apps.calls == [
        ({"issues": "write"}, "POST", "/repos/o/r/issues/7/labels", {"labels": ["bot"]}),
        ({"issues": "write"}, "POST", "/repos/o/r/issues/7/labels", {"labels": [LABEL]}),
        ({"issues": "write"}, "DELETE", "/repos/o/r/issues/7/labels/fix%3Ame", None),
    ]
    lacks = GitHubAppError("404 Label does not exist", retryable=False, status=404)
    await GitHubTracker(Apps({("DELETE", "/repos/o/r/issues/7/labels/fix%3Ame"): lacks})).remove_label(REF, LABEL)
    refused = GitHubAppError("403 Resource not accessible by integration", retryable=False, status=403)
    with pytest.raises(TrackerError, match="403"):
        await GitHubTracker(Apps({("DELETE", "/repos/o/r/issues/7/labels/fix%3Ame"): refused})).remove_label(REF, LABEL)


async def test_jira_adds_a_label_and_takes_one_off_in_one_change_each():
    jira = Jira()
    adapter = tracker(jira)

    await adapter.add_label("jira:VL-7", LABEL)
    await adapter.remove_label("jira:VL-7", LABEL)

    assert [(method, path, body) for method, path, body in jira.asked] == [
        ("PUT", "/rest/api/2/issue/VL-7", {"update": {"labels": [{"add": "ai:muxxy"}]}}),
        ("PUT", "/rest/api/2/issue/VL-7", {"update": {"labels": [{"add": LABEL}]}}),
        ("PUT", "/rest/api/2/issue/VL-7", {"update": {"labels": [{"remove": LABEL}]}}),
    ]


class Labeled(Other):
    """A tracker that records each label change it is asked for."""

    async def add_label(self, ref, label):
        self.asked.append(("add_label", ref, label))

    async def remove_label(self, ref, label):
        self.asked.append(("remove_label", ref, label))


async def test_the_routers_send_a_label_change_to_the_tracker_the_ref_names():
    apps, other = Apps(), Labeled()
    trackers = Trackers([GitHubTracker(apps, label=lambda: "bot"), other], default=lambda: "github")

    await trackers.add_label("other:K-1", LABEL)
    await trackers.remove_label("other:K-1", LABEL)
    assert other.asked == [("add_label", "other:K-1", LABEL), ("remove_label", "other:K-1", LABEL)]
    assert apps.calls == []

    own = Labeled()
    own.scheme = "mh"
    both = WithOwn(Labeled(), own)
    await both.add_label("mh:i-0123456789ab", LABEL)
    await both.remove_label("mh:i-0123456789ab", LABEL)
    assert both.primary.asked == [] and [call[0] for call in own.asked] == ["add_label", "remove_label"]
