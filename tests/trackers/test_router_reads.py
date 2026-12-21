"""Which tracker a goal's router reads an issue from, when a task waits on one in a tracker that is not the goal's."""

import asyncio

from meta_harness.trackers.router import WithOwn


class Reads:
    def __init__(self, scheme: str) -> None:
        self.scheme, self.read_refs = scheme, []

    def bound(self, source):
        return self

    async def read(self, ref: str) -> str:
        self.read_refs.append(ref)
        return self.scheme


def test_a_router_reads_an_issue_of_a_third_tracker_from_that_tracker():
    github, own, jira = Reads("github"), Reads("mh"), Reads("jira")
    router = WithOwn(github, own, lambda ref: jira).bound(None)

    read = [asyncio.run(router.read(ref)) for ref in ("github:o/r#1", "mh:i-1", "jira:VL-12")]

    assert read == ["github", "mh", "jira"]
    assert jira.read_refs == ["jira:VL-12"], "a wait there ends when that tracker closes the issue"


def test_a_router_that_knows_no_other_tracker_asks_its_own():
    github = Reads("github")
    assert asyncio.run(WithOwn(github, Reads("mh")).read("jira:VL-12")) == "github"
