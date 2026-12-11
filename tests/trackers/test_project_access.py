"""Which Jira projects Muxxy reads and writes for a person (owners.may_use_project, docs/technical-design.md,
"Issue trackers"). Muxxy reaches every project with one shared Jira account, so the adapter holds each call to the
projects whose `people` name the person the work is for: the signed-in user, or the goal's owner. Muxxy's own
work, which names no person, reaches every project."""

import httpx
import pytest

from meta_harness import owners
from meta_harness.trackers import DONE, Source, Trackers
from meta_harness.trackers.base import NotYours
from meta_harness.trackers.jira import JiraTracker, Site, check_settings, unreachable
from meta_harness.work import Work

from .test_jira import SITE, Jira, issue

pytestmark = pytest.mark.usefixtures("unchecked_text")

ANA, BOB = "ana@example.com", "bob@example.com"
# OPS is Bob's, AN is Ana's (named as text, the form's field), and MUX names nobody: Muxxy's own.
PROJECTS = {"OPS": {"people": [BOB], "pickup_status": "Ready"}, "AN": {"people": f"{ANA}, cy@example.com"}, "MUX": {}}
SEEN = {"values": [{"key": key, "name": key.title()} for key in ("AN", "OPS", "MUX", "ZZ")], "isLast": True}


def answering() -> Jira:
    """Jira, answering each call these tests make."""
    return Jira(
        {
            ("GET", "/rest/api/2/issue/OPS-1"): issue("OPS-1"),
            ("GET", "/rest/api/2/issue/AN-1"): issue("AN-1"),
            ("POST", "/rest/api/2/search/jql"): {"issues": [issue("OPS-1")], "isLast": True},
            ("GET", "/rest/api/2/project/search"): SEEN,
            ("POST", "/rest/api/2/issue"): {"key": "MUX-9"},
            ("GET", "/rest/api/2/issue/MUX-9"): issue("MUX-9"),
        }
    )


def adapter(jira: Jira, project: str | None = None, owner: str | None = None) -> JiraTracker:
    """The adapter against the fake Jira: for a goal's project and owner, or for no goal (None)."""
    site = Site(site=SITE, projects=PROJECTS)
    made = JiraTracker("bot@example.com", "t", site=lambda: site, transport=httpx.MockTransport(jira))
    return made.bound(Source(("o/r",), {"project": project}, owner=owner)) if project else made


def every_call(jira_adapter: JiraTracker) -> list:
    """Each read and write a goal's tracker makes in OPS, as a call to make."""
    return [
        lambda: jira_adapter.list_open("o/r", "mh"),
        lambda: jira_adapter.list_labeled("watch", []),
        lambda: jira_adapter.read("jira:OPS-1"),
        lambda: jira_adapter.open_labels(),
        lambda: jira_adapter.search_text("crash", 5),
        lambda: jira_adapter.people("o/r"),
        lambda: jira_adapter.choices("assignee", {"project": "OPS"}),
        lambda: jira_adapter.choices("parent", {"project": "OPS"}),
        lambda: jira_adapter.choices("statuses", {"project": "OPS"}),
        lambda: jira_adapter.account_for(ANA, {"project": "OPS"}),
        lambda: jira_adapter.create_issue("o/r", "Fix it", "Make it so.", []),
        lambda: jira_adapter.create_epic("o/r", "Plan", "The plan.", []),
        lambda: jira_adapter.comment("jira:OPS-1", "Started."),
        lambda: jira_adapter.add_section("jira:OPS-1", "Notes", "More."),
        lambda: jira_adapter.set_status("jira:OPS-1", DONE),
        lambda: jira_adapter.make_ready("jira:OPS-1"),
        lambda: jira_adapter.close_unplanned("jira:OPS-1"),
        lambda: jira_adapter.assignee("jira:OPS-1"),
        lambda: jira_adapter.assign("jira:OPS-1", "acct-1"),
        lambda: jira_adapter.mark("jira:OPS-1"),
        lambda: jira_adapter.link_pull_request("jira:OPS-1", "https://github.com/o/r/pull/1", "Fix it"),
        lambda: jira_adapter.link_branch("jira:OPS-1", "https://github.com/o/r/tree/b", "b"),
    ]


def test_only_the_people_a_project_names_may_use_it_and_muxxys_own_work_uses_every_one():
    assert owners.may_use_project(BOB, [BOB]) and owners.may_use_project(" Bob@Example.com ", [BOB])
    assert not owners.may_use_project(ANA, [BOB]) and not owners.may_use_project(ANA, [])
    # Muxxy's own work names no person, and a sysadmin goal is the system's.
    assert owners.may_use_project(None, []) and owners.may_use_project(owners.SYSTEM, [])


async def test_a_goal_reads_and_writes_nothing_in_a_project_that_does_not_name_its_owner():
    jira = answering()
    anas = adapter(jira, "OPS", owner=ANA)

    for call in every_call(anas):
        with pytest.raises(NotYours, match="OPS") as refused:
            await call()
        assert refused.value.answers() == 403 and not refused.value.retryable

    assert jira.asked == [], "no call reached Jira"


async def test_a_goal_reads_and_writes_in_a_project_that_names_its_owner():
    jira = answering()
    bobs = adapter(jira, "OPS", owner=BOB)

    assert (await bobs.read("jira:OPS-1")).ref == "jira:OPS-1"
    assert [i.ref for i in await bobs.list_open("o/r", "mh")] == ["jira:OPS-1"]
    assert jira.asked, "Bob's goal reaches his own project"
    # His goal reaches no issue of another project, even one it was told of by its ref.
    with pytest.raises(NotYours, match="AN"):
        await bobs.read("jira:AN-1")


async def test_a_listing_read_for_one_person_is_not_given_to_another():
    jira = answering()
    await adapter(jira, "OPS", owner=BOB).open_labels()
    asked = len(jira.asked)

    with pytest.raises(NotYours):
        await adapter(jira, "OPS", owner=ANA).open_labels()
    with Work.from_request(ANA, "user").run(), pytest.raises(NotYours):
        await adapter(jira, "OPS").open_labels()
    assert len(jira.asked) == asked


async def test_a_signed_in_user_reads_no_issue_of_another_users_project_and_is_offered_only_their_own():
    jira = answering()
    alone = adapter(jira)

    with Work.from_request(ANA, "user").run():
        with pytest.raises(NotYours, match="OPS"):
            await alone.read("jira:OPS-1")
        with pytest.raises(NotYours, match="OPS"):
            await alone.comment("jira:OPS-1", "Hello.")
        assert [c["value"] for c in await alone.choices("project")] == ["AN"]
        assert (await alone.read("jira:AN-1")).ref == "jira:AN-1"
    with Work.from_request(BOB, "user").run():
        assert [c["value"] for c in await alone.choices("project")] == ["OPS"]


async def test_muxxys_own_work_files_in_a_project_that_names_nobody(monkeypatch):
    """Security alerts and System health file as the deployment, in the default project or their own setting's,
    which name no person: they keep the access they had."""
    from meta_harness.trackers import registry

    configured = {"site": SITE, "default_project": "MUX", "projects": PROJECTS}
    monkeypatch.setattr(registry, "document", lambda: {"default": "jira", "trackers": {"jira": configured}})
    jira = answering()
    trackers = Trackers([adapter(jira)], default=registry.default)

    with Work.for_deployment("security alerts").run():
        made = await trackers.for_repo("o/r").create_issue("o/r", "Bump a package", "An alert.", [])
    assert made.ref == "jira:MUX-9"
    # A signed-in admin's button does Muxxy's own filing as the deployment's work, and reaches it the same way.
    with Work.from_request(ANA, "admin").run():
        with pytest.raises(NotYours, match="MUX"):
            await trackers.for_repo("o/r").create_issue("o/r", "Bump a package", "An alert.", [])
        with Work.for_deployment("System health").run():
            assert (await trackers.for_repo("o/r").read("jira:MUX-9")).ref == "jira:MUX-9"
    # A sysadmin goal is the system's own work too.
    sysadmins = trackers.for_goal({"id": "g-1", "tracker": "jira", "repos": ["o/r"], "owner": owners.SYSTEM,
                                   "tracker_settings": {"project": "MUX"}})  # fmt: skip
    assert (await sysadmins.read("jira:MUX-9")).ref == "jira:MUX-9"


async def test_a_goals_tracker_acts_for_its_owner_whoever_runs_the_sweep():
    jira = answering()
    trackers = Trackers([adapter(jira)])
    goal = {"id": "g-1", "tracker": "jira", "repos": ["o/r"], "owner": ANA, "tracker_settings": {"project": "OPS"}}

    # A sweep is Muxxy's own pass, and the goal it works for is Ana's.
    with Work.for_deployment("goal sweep").run(), pytest.raises(NotYours, match="OPS"):
        await trackers.for_goal(goal).list_open("o/r", "mh")
    assert jira.asked == []


def test_a_goal_that_names_another_users_project_is_refused_with_what_to_do():
    site = {"site": SITE, "projects": PROJECTS}

    [reason] = unreachable({"project": "OPS"}, ANA, site)
    assert "OPS" in reason and "Configuration, Issue trackers, Jira" in reason
    assert unreachable({"project": "AN"}, ANA, site) == []
    assert unreachable({"project": "OPS"}, None, site) == [], "Muxxy's own work"


def test_a_projects_people_are_named_by_email():
    configured = {"site": SITE, "default_project": "OPS"}
    assert check_settings({**configured, "projects": {"OPS": {"people": [BOB]}}}, None) == []
    assert check_settings({**configured, "projects": {"OPS": {"people": f"{BOB}, {ANA}"}}}, None) == []
    [reason] = check_settings({**configured, "projects": {"OPS": {"people": ["Bob"]}}}, None)
    assert reason.startswith("project OPS: people")
