"""The Jira adapter against Jira's REST API as it answers, with no call leaving the test."""

import asyncio
import json

import httpx
import pytest

from meta_harness import problems
from meta_harness.issue_text import acceptance_checks
from meta_harness.trackers import DONE, IN_PROGRESS, IN_REVIEW, TODO, Source, TrackerError, TrackerSettingError
from meta_harness.trackers.base import CHOSEN, MOVED, NOT_CHOSEN, THERE, UNSET
from meta_harness.trackers.jira import JiraTracker, Site, check_goal, markdown, repo_for, repo_named, repos_named, wiki

pytestmark = pytest.mark.usefixtures("unchecked_text")

SITE = "https://example.atlassian.net"
# A goal with one repo, whose issues are in the project VL.
GOAL = Source(repos=("o/r",), settings={"project": "VL"})


def status(name: str, category: str) -> dict:
    return {"name": name, "statusCategory": {"key": category}}


def issue(key: str, summary: str = "Fix it", description: str = "", state=("To Do", "new"), **fields) -> dict:
    base = {"summary": summary, "description": description, "labels": ["mh"], "status": status(*state)}
    return {"key": key, "fields": {**base, "updated": "2026-11-17T10:00:00.000+0000", **fields}}


class Jira:
    """What the adapter asked, and what each method and path answers."""

    def __init__(self, answers: dict | None = None) -> None:
        self.asked: list[tuple[str, str, dict | None]] = []
        self.answers = answers or {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.asked.append((request.method, request.url.path, body))
        # A site names its cloud id to anyone (JiraTracker._gateway); every other call signs in.
        if request.url.path != "/_edge/tenant_info":
            assert request.headers["authorization"].startswith("Basic "), "every call signs in"
        answer = self.answers.get((request.method, request.url.path), {})
        if callable(answer):
            answer = answer(body)
        if isinstance(answer, httpx.Response):
            return answer
        return httpx.Response(200, json=answer)


def tracker(jira: Jira, source: Source | None = GOAL, statuses: dict | None = None, **sign_in) -> JiraTracker:
    """The adapter for a goal (source), or with no goal (None), against the fake Jira."""
    sign_in = {"email": "bot@example.com", "token": "t", **sign_in}
    site = Site(site=SITE, statuses=statuses or {})
    adapter = JiraTracker(site=lambda: site, transport=httpx.MockTransport(jira), **sign_in)
    return adapter.bound(source) if source else adapter


DESCRIPTION = "Make it so.\n\nh2. Acceptance checks\n* {{uv run pytest -q}}\n\nPaths: console\nDepends on: VL-3, OPS-9"


async def test_open_issues_are_read_by_project_and_label_a_page_at_a_time():
    pages = {
        None: {"issues": [issue("VL-7", description=DESCRIPTION)], "nextPageToken": "p2"},
        "p2": {"issues": [issue("VL-8")]},
    }
    jira = Jira({("POST", "/rest/api/2/search/jql"): lambda body: pages[body.get("nextPageToken")]})

    found = await tracker(jira).list_open("o/r", 'goal "a"')

    assert [i.ref for i in found] == ["jira:VL-7", "jira:VL-8"]
    first = found[0]
    assert (first.repo, first.number, first.state, first.labels) == ("o/r", 7, "open", ["mh"])
    assert first.checks == ["uv run pytest -q"] and first.paths == ["console"]
    assert first.depends_on == ["jira:VL-3", "jira:OPS-9"]
    assert (
        jira.asked[0][2]["jql"]
        == 'project = "VL" AND statusCategory != Done AND labels = "goal \\"a\\"" ORDER BY created ASC'
    )
    assert jira.asked[1][2]["nextPageToken"] == "p2"


async def test_jira_lists_a_projects_open_labeled_issues_with_one_search():
    jira = Jira({("POST", "/rest/api/2/search/jql"): {"issues": [issue("VL-7"), issue("VL-8")]}})

    found = await tracker(jira).list_labeled("watch", [])

    assert [i.ref for i in found] == ["jira:VL-7", "jira:VL-8"]
    assert len(jira.asked) == 1
    assert jira.asked[0][2]["jql"] == (
        'project = "VL" AND statusCategory != Done AND labels = "watch" ORDER BY created ASC'
    )


async def test_an_issue_is_read_with_what_blocks_it_and_done_is_closed():
    blocked = [
        {"type": {"inward": "is blocked by"}, "inwardIssue": {"key": "VL-2"}},
        {"type": {"inward": "is cloned by"}, "inwardIssue": {"key": "VL-4"}},
        {"type": {"outward": "blocks"}, "outwardIssue": {"key": "VL-5"}},
    ]
    jira = Jira({("GET", "/rest/api/2/issue/VL-7"): issue("VL-7", state=("Shipped", "done"), issuelinks=blocked)})
    adapter = tracker(jira)

    read = await adapter.read("jira:VL-7")

    assert (read.state, read.depends_on, read.repo) == ("closed", ["jira:VL-2"], "o/r")
    assert adapter.url("jira:VL-7") == f"{SITE}/browse/VL-7" and adapter.url("github:o/r#1") is None
    assert adapter.repo_of("jira:VL-1") == "o/r" and adapter.issue_url_prefix() == f"{SITE}/browse/"
    with pytest.raises(ValueError, match="is not jira:<PROJECT>-<number>"):
        adapter.repo_of("jira:vl-7")
    with pytest.raises(ValueError, match="OPS-1 is not in VL, the goal's Jira project"):
        adapter.repo_of("jira:OPS-1")

    # With no goal, an issue is still read by its ref, for its state; which repo it is for is its goal's to say.
    alone = tracker(jira, source=None)
    assert (await alone.read("jira:VL-7")).repo == ""
    with pytest.raises(ValueError, match="a Jira issue's repo is its goal's"):
        alone.repo_of("jira:VL-7")
    with pytest.raises(TrackerSettingError, match="no Jira project is named: a goal that uses Jira names its project"):
        await alone.list_open("o/r", None)


async def test_a_goal_with_several_repos_reads_each_issues_repo_from_the_issue_and_holds_one_that_names_none():
    """One Jira project can hold work for several repos: the issue says which, by a Repo: line or a repo: label."""
    several = Source(repos=("o/api", "o/web"), settings={"project": "VL"})
    found = [
        issue("VL-1", description="Fix it.\n\nRepo: o/web"),
        issue("VL-2", labels=["mh", "repo:api"]),
        issue("VL-3", description="Which repo?"),
        issue("VL-4", description="Repo: o/elsewhere"),
    ]
    jira = Jira({("POST", "/rest/api/2/search/jql"): {"issues": found}})
    adapter = tracker(jira, source=several)

    api, web = await adapter.list_open("o/api", "mh"), await adapter.list_open("o/web", "mh")

    assert [(i.ref, i.repo) for i in api] == [("jira:VL-2", "o/api"), ("jira:VL-3", ""), ("jira:VL-4", "")]
    assert [(i.ref, i.repo) for i in web] == [("jira:VL-1", "o/web")]
    assert len(jira.asked) == 1, "one search of the project serves every repo of the goal"
    assert repo_for(("o/r",), "", []) == "o/r", "a goal with one repo needs nothing from the issue"
    assert repo_for(("o/api", "x/api"), "Repo: api", []) == "", "a name two repos share settles nothing"
    assert repo_for(("o/api", "x/api"), "Repo: x/api", []) == "x/api"


def test_a_goal_with_one_repo_gives_it_only_to_an_issue_that_names_no_other():
    """The one repo is a default for an issue that names none. An issue that names another repo is not run in the
    goal's one: it reads with no repo, and the sweep holds it."""
    assert repo_for(("o/a",), "Repo: o/b", []) == ""
    assert repo_for(("o/a",), "Fix it.", ["repo:service"]) == ""
    assert repo_for(("o/a",), "Repo: a", []) == "o/a", "its name alone is the goal's repo"
    assert repo_for(("o/a",), "Repo: O/A", []) == "o/a", "in the goal's spelling"
    assert repo_for(("o/a",), "Repo: o/b", ["repo:a"]) == "o/a", "a name that fits the goal's repo settles it"


def test_one_reader_finds_the_repos_an_issue_names_and_each_caller_checks_them_against_its_own():
    body = "Fix it.\n\nRepo: `o/web`\nnot a repo: line\n"
    assert repos_named(body, ["mh", "repo:api", "repository:x"]) == ["o/web", "api"]
    assert repos_named("", []) == []
    assert repo_named(("o/api", "o/web"), body, ["repo:api"]) == "o/web", "the first name that fits one repo"
    assert repo_named(("o/x",), body, ["repo:api"]) == ""


async def test_an_issue_is_created_in_the_goals_project_and_a_label_with_a_space_is_refused():
    jira = Jira(
        {("POST", "/rest/api/2/issue"): {"key": "VL-9"}, ("GET", "/rest/api/2/issue/VL-9"): issue("VL-9", "Split 1")}
    )
    adapter = tracker(jira)

    made = await adapter.create_issue("o/r", "Split 1", "Body.", ["mh"])

    assert made.ref == "jira:VL-9"
    posted = next(body for method, path, body in jira.asked if (method, path) == ("POST", "/rest/api/2/issue"))
    assert posted == {
        "fields": {
            "project": {"key": "VL"},
            "summary": "Split 1",
            "description": "Body.",
            "issuetype": {"name": "Task"},
            # Its goal's label, and the one that says the meta-harness made it.
            "labels": ["mh", "ai:muxxy"],
        }
    }
    await adapter.ensure_label("o/r", "meta-harness:goal-1")
    with pytest.raises(TrackerError, match="a Jira label has no spaces"):
        await adapter.ensure_label("o/r", "my goal")

    # A goal with several repos: the new issue says which one it is for, as it is read back.
    several = tracker(jira, source=Source(repos=("o/api", "o/web"), settings={"project": "VL"}))
    await several.create_issue("o/web", "Split 2", "Body.", ["mh"])
    posted = [body for method, path, body in jira.asked if (method, path) == ("POST", "/rest/api/2/issue")]
    assert posted[-1]["fields"]["description"] == "Body.\n\nRepo: o/web\n"


def _created(jira: Jira) -> list[dict]:
    """The fields of each issue the adapter asked Jira to create."""
    return [body["fields"] for method, path, body in jira.asked if (method, path) == ("POST", "/rest/api/2/issue")]


async def test_an_issue_is_created_as_the_type_its_source_names():
    """System health's issues are of the type its settings name, whatever the project's own type is."""
    jira = Jira({("POST", "/rest/api/2/issue"): {"key": "VL-9"}, ("GET", "/rest/api/2/issue/VL-9"): issue("VL-9")})
    adapter = tracker(jira, source=Source(repos=("o/r",), settings={"project": "VL", "issue_type": "Bug"}))
    await adapter.create_issue("o/r", "Cap", "Body.", ["mh"])
    assert _created(jira)[-1]["issuetype"] == {"name": "Bug"}


async def test_an_epic_is_created_with_its_goals_label_and_muxxys():
    jira = Jira(
        {("POST", "/rest/api/2/issue"): {"key": "VL-9"}, ("GET", "/rest/api/2/issue/VL-9"): issue("VL-9", "Export")}
    )

    made = await tracker(jira).create_epic("o/r", "Export", "Body.", ["mh"])

    [fields] = _created(jira)
    assert made.ref == "jira:VL-9" and fields["issuetype"] == {"name": "Epic"}
    assert fields["labels"] == ["mh", "ai:muxxy"], "a search for the goal's label finds the epic too"


async def test_an_issue_is_created_under_its_parent_and_read_with_it():
    jira = Jira(
        {
            ("POST", "/rest/api/2/issue"): {"key": "VL-9"},
            ("GET", "/rest/api/2/issue/VL-9"): issue("VL-9", parent={"id": "10100", "key": "VL-100"}),
            ("GET", "/rest/api/2/issue/VL-100"): issue("VL-100"),
        }
    )

    made = await tracker(jira).create_issue("o/r", "Split 1", "Body.", ["mh"], parent="jira:VL-100")

    [fields] = _created(jira)
    assert fields["parent"] == {"key": "VL-100"}
    assert made.parent == "jira:VL-100"
    assert (await tracker(jira).read("jira:VL-9")).parent == "jira:VL-100"
    assert (await tracker(jira).read("jira:VL-100")).parent is None, "an issue with no parent has none"


async def test_a_parent_jira_refuses_is_left_off_and_the_issue_is_still_created(caplog):
    refused = httpx.Response(
        400, json={"errorMessages": [], "errors": {"parent": "Could not find issue by id or key."}}
    )
    jira = Jira(
        {
            ("POST", "/rest/api/2/issue"): lambda body: refused if "parent" in body["fields"] else {"key": "VL-9"},
            ("GET", "/rest/api/2/issue/VL-9"): issue("VL-9"),
        }
    )

    with caplog.at_level("WARNING"):
        made = await tracker(jira).create_issue("o/r", "Split 1", "Body.", ["mh"], parent="jira:VL-100")

    assert (made.ref, made.parent) == ("jira:VL-9", None), "the caller can tell the parent was not set"
    # The parent is the goal's own to change: the goal's work, and no setting a sysadmin has a page for.
    [said] = [r for r in caplog.records if "created without one" in r.getMessage()]
    assert problems.mark(said) == "work"
    first, second = _created(jira)
    assert first["parent"] == {"key": "VL-100"} and "parent" not in second
    assert {k: v for k, v in first.items() if k != "parent"} == second, "the same issue, without the parent"

    # Any other refusal is Jira's answer to the issue itself, and is not tried again.
    other = httpx.Response(400, json={"errors": {"summary": "Summary is required."}})
    jira = Jira({("POST", "/rest/api/2/issue"): other})
    with pytest.raises(TrackerError, match="Summary is required"):
        await tracker(jira).create_issue("o/r", "Split 1", "Body.", ["mh"], parent="jira:VL-100")
    assert len(_created(jira)) == 1


async def test_the_sites_projects_are_listed_for_a_goal_to_choose_from():
    pages = {
        "0": {"values": [{"key": "VL", "name": "Voltron"}, {"key": "OPS", "name": "Operations"}], "isLast": False},
        "2": {"values": [{"key": "AB", "name": "Abacus"}], "isLast": True},
    }

    def projects(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=pages[request.url.params["startAt"]])

    adapter = JiraTracker("bot@example.com", "t", site=lambda: Site(site=SITE), transport=httpx.MockTransport(projects))

    assert await adapter.choices("project") == [
        {"value": "AB", "label": "Abacus (AB)"},
        {"value": "OPS", "label": "Operations (OPS)"},
        {"value": "VL", "label": "Voltron (VL)"},
    ]
    assert await adapter.choices("anything else") == []


async def test_a_projects_own_statuses_and_issue_types_are_listed_and_no_other_projects():
    asked: list[str] = []

    def project(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        story = {
            "name": "Story",
            "subtask": False,
            "statuses": [{"name": "Draft"}, {"name": "In Dev"}, {"name": "Done"}],
        }
        bug = {"name": "Bug", "subtask": False, "statuses": [{"name": "Draft"}, {"name": "done"}, {"name": " "}]}
        sub = {"name": "Sub-task", "subtask": True, "statuses": [{"name": "Sub Only"}]}
        return httpx.Response(200, json=[story, bug, sub])

    adapter = JiraTracker("bot@example.com", "t", site=lambda: Site(site=SITE), transport=httpx.MockTransport(project))

    statuses = await adapter.choices("statuses", {"project": "vl"})
    types = await adapter.choices("issue_type", {"project": "VL"})

    assert [c["value"] for c in statuses] == ["Done", "Draft", "In Dev"], "each name once, and none of a sub-task's"
    assert [c["value"] for c in types] == ["Bug", "Story"], "a sub-task type needs a parent, so it is not offered"
    assert set(asked) == {"/rest/api/2/project/VL/statuses"}
    # A status belongs to a project's workflow: with no project there is nothing to list.
    assert await adapter.choices("statuses") == [] == await adapter.choices("issue_type", {"project": "not a key"})


async def test_a_goal_is_offered_the_listed_projects_and_the_setup_every_project():
    def projects(request: httpx.Request) -> httpx.Response:
        values = [
            {"key": "VL", "name": "Voltron"},
            {"key": "OPS", "name": "Operations"},
            {"key": "AB", "name": "Abacus"},
        ]
        return httpx.Response(200, json={"values": values, "isLast": True})

    site = Site(site=SITE, projects={"VL": {}, "AB": {}})
    adapter = JiraTracker("bot@example.com", "t", site=lambda: site, transport=httpx.MockTransport(projects))

    assert [c["value"] for c in await adapter.choices("project")] == ["AB", "VL"]
    assert [c["value"] for c in await adapter.choices("projects")] == ["AB", "OPS", "VL"]


async def test_every_call_and_every_goals_copy_share_one_jira_client(monkeypatch):
    built = []
    real = httpx.AsyncClient

    def counted(*args, **kwargs):
        built.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr("meta_harness.trackers.jira.httpx.AsyncClient", counted)
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"values": [], "isLast": True}))
    adapter = JiraTracker("bot@example.com", "t", site=lambda: Site(site=SITE), transport=transport)
    bound = adapter.bound(Source(("o/r",), {"project": "VL"}))

    await adapter.choices("projects")
    await adapter.choices("projects")
    await bound.choices("projects")

    assert len(built) == 1, "a connection per call runs out the NAT's ports for Jira's one address"


async def test_a_goal_can_still_choose_a_listed_project_while_jira_cannot_be_reached():
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("no answer", request=request)

    site = Site(site=SITE, projects={"VL": {}, "AB": {}})
    adapter = JiraTracker("bot@example.com", "t", site=lambda: site, transport=httpx.MockTransport(down))

    assert await adapter.choices("project") == [{"value": "AB", "label": "AB"}, {"value": "VL", "label": "VL"}]
    with pytest.raises(TrackerError):
        await adapter.choices("projects")


def test_a_projects_own_issue_type_and_statuses_are_used_and_the_sites_where_it_sets_none():
    site = Site(
        site=SITE,
        issue_type="Bug",
        statuses={"done": "Closed"},
        projects={"VL": {"issue_type": "Story", "statuses": {"in_review": "In Code Review"}}, "OPS": {}},
    )

    assert (site.issue_type_of("VL"), site.statuses_of("VL")) == ("Story", {"in_review": "In Code Review"})
    # From before projects were listed: the site's, for a project that sets none of its own.
    assert (site.issue_type_of("OPS"), site.statuses_of("OPS")) == ("Bug", {"done": "Closed"})
    assert Site(site=SITE).issue_type_of("VL") == "Task"


async def test_a_comment_lookup_reads_the_next_page_for_an_exact_marker() -> None:
    marker = "Health update: 8a58cb1f-752f-4eba-a38c-bcd12a68b931"
    pages = iter(
        [
            {"total": 2, "comments": [{"body": f"Quoted: {marker}"}]},
            {"total": 2, "comments": [{"body": wiki(f"Verified.\n\n{marker}\n\nPosted by Muxxy")}]},
        ]
    )
    jira = Jira({("GET", "/rest/api/2/issue/VL-7/comment"): lambda body: next(pages)})
    assert await tracker(jira).has_comment("jira:VL-7", marker)
    assert len(jira.asked) == 2


async def test_a_comment_and_a_pull_requests_link_are_added_to_the_issue():
    jira = Jira({("POST", "/rest/api/2/issue/VL-7/comment"): {"id": "10042"}})
    adapter = tracker(jira)

    assert await adapter.comment("jira:VL-7", "The task started.") == f"{SITE}/browse/VL-7?focusedCommentId=10042"
    await adapter.link_pull_request("jira:VL-7", "https://github.com/o/r/pull/9", "Fix it")

    # The issue is labeled as the meta-harness's before its first write, and once for all of them.
    assert jira.asked[0] == ("PUT", "/rest/api/2/issue/VL-7", {"update": {"labels": [{"add": "ai:muxxy"}]}})
    assert [path for _, path, _ in jira.asked].count("/rest/api/2/issue/VL-7") == 1
    assert jira.asked[1][2] == {"body": "The task started."}
    assert jira.asked[2] == (
        "POST",
        "/rest/api/2/issue/VL-7/remotelink",
        {
            "globalId": "https://github.com/o/r/pull/9",
            "object": {"url": "https://github.com/o/r/pull/9", "title": "Fix it"},
        },
    )


MOVES = {
    "transitions": [
        {"id": "11", "to": status("To Do", "new")},
        {"id": "21", "to": status("In Progress", "indeterminate")},
        {"id": "31", "to": status("In Review", "indeterminate")},
        {"id": "41", "to": status("Done", "done")},
    ]
}


def workflow(now: tuple[str, str], moves: dict = MOVES) -> Jira:
    return Jira(
        {
            ("GET", "/rest/api/2/issue/VL-7"): issue("VL-7", state=now),
            ("GET", "/rest/api/2/issue/VL-7/transitions"): moves,
        }
    )


def moved(jira: Jira) -> list[str]:
    return [
        body["transition"]["id"]
        for method, path, body in jira.asked
        if method == "POST" and path.endswith("/transitions")
    ]


@pytest.mark.parametrize(
    ("now", "wanted", "move", "said"),
    [
        (("To Do", "new"), IN_PROGRESS, ["21"], "In Progress"),
        (("In Progress", "indeterminate"), IN_PROGRESS, [], ""),
        (("In Progress", "indeterminate"), IN_REVIEW, ["31"], "In Review"),
        (("In Review", "indeterminate"), IN_REVIEW, [], ""),
        (("In Review", "indeterminate"), IN_PROGRESS, ["21"], "In Progress"),
        (("In Review", "indeterminate"), DONE, ["41"], "Done"),
        (("Done", "done"), DONE, [], ""),
        (("Done", "done"), TODO, ["11"], "To Do"),
    ],
)
async def test_a_status_moves_the_issue_through_its_workflow_once_and_says_jiras_name_for_it(now, wanted, move, said):
    jira = workflow(now)

    assert await tracker(jira).set_status("jira:VL-7", wanted) == said
    assert moved(jira) == move


async def test_a_workflow_with_no_review_status_leaves_an_issue_in_progress_and_a_named_status_is_used():
    plain = {"transitions": [m for m in MOVES["transitions"] if m["id"] != "31"]}
    jira = workflow(("In Progress", "indeterminate"), plain)
    assert await tracker(jira).set_status("jira:VL-7", IN_REVIEW) == "" and moved(jira) == []

    odd = {"transitions": [{"id": "41", "to": status("Done", "done")}, {"id": "51", "to": status("Shipped", "done")}]}
    jira = workflow(("In Review", "indeterminate"), odd)
    assert await tracker(jira, statuses={"done": "Shipped"}).set_status("jira:VL-7", DONE) == "Shipped"
    assert moved(jira) == ["51"]


async def test_a_status_is_found_by_its_usual_name_where_the_workflows_categories_mislead():
    """A real workflow: Ready for Development is classed as in progress, In Code Review as not started, and two
    statuses are classed done. The usual names decide before the categories do."""
    odd = {
        "transitions": [
            {"id": "1", "to": status("Ready for Development", "indeterminate")},
            {"id": "2", "to": status("In Code Review", "new")},
            {"id": "3", "to": status("In Dev", "indeterminate")},
            {"id": "4", "to": status("Won't Do", "done")},
            {"id": "5", "to": status("Done", "done")},
            {"id": "6", "to": status("In Progress", "indeterminate")},
        ]
    }
    for now, wanted, move in (
        (("Ready for Development", "indeterminate"), IN_PROGRESS, ["6"]),
        (("In Progress", "indeterminate"), IN_REVIEW, ["2"]),
        (("In Code Review", "new"), IN_REVIEW, []),
        (("In Code Review", "new"), IN_PROGRESS, ["6"]),
        (("In Code Review", "new"), DONE, ["5"]),
        (("In Dev", "indeterminate"), IN_PROGRESS, []),
    ):
        jira = workflow(now, odd)
        assert bool(await tracker(jira).set_status("jira:VL-7", wanted)) is bool(move), (now, wanted)
        assert moved(jira) == move, (now, wanted)


async def test_a_workflow_with_no_way_there_says_where_the_issue_can_go_and_what_to_do():
    stuck = {"transitions": [{"id": "11", "to": status("To Do", "new")}]}

    with pytest.raises(TrackerError, match="VL-7 is 'Blocked' and its workflow has no move to 'done'") as failed:
        await tracker(workflow(("Blocked", "indeterminate"), stuck)).set_status("jira:VL-7", DONE)
    assert "it can go to: To Do" in str(failed.value) and "Configuration, Issue trackers, Jira" in str(failed.value)
    assert not failed.value.retryable


async def test_a_refusal_says_why_and_what_to_check_and_a_missing_sign_in_says_which_secrets():
    expired = httpx.Response(401, json={"errorMessages": ["Client must be authenticated"]})
    with pytest.raises(TrackerError, match="Client must be authenticated") as refused:
        await tracker(Jira({("GET", "/rest/api/2/issue/VL-7"): expired})).read("jira:VL-7")
    assert "the token may have expired" in str(refused.value) and refused.value.status == 401
    assert not refused.value.retryable

    busy = httpx.Response(503, text="try later")
    with pytest.raises(TrackerError) as later:
        await tracker(Jira({("GET", "/rest/api/2/issue/VL-7"): busy})).read("jira:VL-7")
    assert later.value.retryable

    signed_out = tracker(Jira(), token="")
    assert not signed_out.connected
    with pytest.raises(TrackerError, match="Jira is not signed in: add the secrets MH_JIRA_EMAIL"):
        await signed_out.read("jira:VL-7")


async def test_a_failed_call_says_no_method_path_or_class_name():
    path = "/rest/api/2/issue/VL-7"
    refused = httpx.Response(400, json={"errorMessages": ["bad field"]})
    with pytest.raises(TrackerError) as one:
        await tracker(Jira({("GET", path): refused})).read("jira:VL-7")

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("no reply")

    adapter = JiraTracker(
        site=lambda: Site(site=SITE, statuses={}), transport=httpx.MockTransport(down), email="b@e.com", token="t"
    )
    with pytest.raises(TrackerError) as two:
        await adapter.read("jira:VL-7")
    for failed in (one.value, two.value):
        text = str(failed)
        assert "GET" not in text and "/rest/api" not in text and "ReadTimeout" not in text
        assert "shortly" not in text


def test_a_jira_description_reads_as_the_markdown_the_planner_parses():
    assert markdown("h2. Acceptance checks\n* {{make test}}\n{code:bash}\nls\n{code}") == (
        "## Acceptance checks\n- `make test`\n```bash\nls\n```"
    )


# VL-15517 as Muxxy wrote it when it split VL-15505.
SPLIT_PART = (
    "## Change\n\nAdd a column to `console/src/features/tasks/TasksPage.tsx`.\n\n"
    "## Acceptance checks\n\n- `npm test -- TasksPage`\n\nRun npm test -- TasksPage before you push."
)


@pytest.mark.parametrize(
    ("text", "written"),
    [
        (
            SPLIT_PART,
            "h2. Change\n\nAdd a column to {{console/src/features/tasks/TasksPage.tsx}}.\n\n"
            "h2. Acceptance checks\n\n* {{npm test -- TasksPage}}\n\nRun npm test \\-\\- TasksPage before you push.",
        ),
        (
            "# One\n## Two\n### Three\n#### Four\n##### Five\n###### Six",
            "h1. One\nh2. Two\nh3. Three\nh4. Four\nh5. Five\nh6. Six",
        ),
        ("Run `make test` now.", "Run {{make test}} now."),
        ("`` a`b ``", "{{a`b}}"),
        (
            "```bash\nnpm test -- TasksPage\n## not a heading\n```",
            "{code:bash}\nnpm test -- TasksPage\n## not a heading\n{code}",
        ),
        ("```\na *b* [c]\n```", "{code}\na *b* [c]\n{code}"),
        # A fence left open runs to the end, and reads back still open.
        ("Run:\n\n```bash\nnpm test -- TasksPage", "Run:\n\n{code:bash}\nnpm test -- TasksPage{code}"),
        ("```\nls\n\n", "{code}\nls{code}\n\n"),
        ("```", "{code}{code}"),
        ("- a\n  - b\n    - c\n- d", "* a\n** b\n*** c\n* d"),
        ("1. a\n2. b\n   1. c\n   2. d\n3. e", "# a\n# b\n## c\n## d\n# e"),
        ("- a\n  1. b\n  2. c\n- d", "* a\n*# b\n*# c\n* d"),
        (
            "Steps:\n\n1. one\n2. two\n\nThen text.\n\n1. again\n2. more",
            "Steps:\n\n# one\n# two\n\nThen text.\n\n# again\n# more",
        ),
        ("Steps:\n1. one", "Steps:\n# one"),
        ("## Steps\n\n1. one\n\nThen text.", "h2. Steps\n\n# one\n\nThen text."),
        ("Use {code} here.\n\n## Acceptance checks", "Use \\{code} here.\n\nh2. Acceptance checks"),
        ("Text **bold** and **`code`**.", "Text *bold* and *{{code}}*."),
        ("See [the docs](https://example.com/a_b--c).", "See [the docs|https://example.com/a_b--c]."),
        ("See https://example.com/a--b_c_ now.", "See https://example.com/a--b_c_ now."),
        ("a -- b --- c", "a \\-\\- b \\-\\-\\- c"),
        ("{x} [y] [~ana] p|q", "\\{x} \\[y] \\[\\~ana] p\\|q"),
        ("*s* _t_ +u+ ^v^ ~w~ -x-", "\\*s* \\_t_ \\+u+ \\^v^ \\~w~ \\-x-"),
        ("- [ ] to do\n- [x] done", "* \\[ ] to do\n* \\[x] done"),
        # A mark inside a word or before a space starts nothing, so it is left as it is.
        ("C++ code, snake_case, x^2, a * b, VL-3", "C++ code, snake_case, x^2, a * b, VL-3"),
        (
            "Paths: src/meta_harness/planner, console\nDepends on: VL-3",
            "Paths: src/meta_harness/planner, console\nDepends on: VL-3",
        ),
    ],
)
def test_markdown_is_written_in_wiki_markup_and_reads_back_the_same(text, written):
    assert wiki(text) == written
    assert markdown(written) == text


def test_an_escaped_code_tag_leaves_the_checks_after_it():
    body = "Use {code} here.\n\n## Acceptance checks\n\n- `make test`"
    assert acceptance_checks(markdown(wiki(body))) == ["make test"]


def test_a_body_muxxy_wrote_in_markdown_still_reads_the_same():
    """An issue written before wiki(): its `##` headings stay headings, and nothing else in it changes."""
    bodies = [
        SPLIT_PART,
        "## Change\n\nRemove the button.\n\n## Why\n\nIt is unused.",
        "Do *it*.\n\n## Acceptance checks\n\n* `make test`\n1. one\n\n```bash\nls\n```\n\nPaths: console",
        "Fix it.\n\n# Acceptance checks\n\n* make test",
        "# Change\n\nRemove it.\n\n# Acceptance checks\n* make test\n* make lint",
        "Fix it.\n# Acceptance checks\n* make test",
    ]
    for body in bodies:
        assert markdown(body) == body
    assert acceptance_checks(markdown("Fix it.\n\n# Acceptance checks\n\n* make test")) == ["make test"]
    assert acceptance_checks(markdown("Fix it.\n# Acceptance checks\n* make test")) == ["make test"]
    # A section the adapter added before reads as it always did.
    assert (
        markdown(f"{SPLIT_PART}\n\nh2. Accepted draft\n\nKeep it.") == f"{SPLIT_PART}\n\n## Accepted draft\n\nKeep it."
    )


async def test_issues_epics_comments_and_sections_are_sent_in_wiki_markup():
    written = wiki(SPLIT_PART)
    jira = Jira(
        {
            ("POST", "/rest/api/2/issue"): {"key": "VL-9"},
            ("GET", "/rest/api/2/issue/VL-9"): issue("VL-9", description=written),
            ("POST", "/rest/api/2/issue/VL-9/comment"): {"id": "1"},
            ("PUT", "/rest/api/2/issue/VL-9"): httpx.Response(204),
        }
    )
    adapter = tracker(jira)

    made = await adapter.create_issue("o/r", "Split 1", SPLIT_PART, ["mh"])
    await adapter.create_epic("o/r", "Export", SPLIT_PART, ["mh"])
    await adapter.comment("jira:VL-9", "Run `npm test -- TasksPage`, then npm test -- all.")
    await adapter.add_section("jira:VL-9", "Accepted draft", "- Keep **this** -- and [that](https://x.example).")

    assert [fields["description"] for fields in _created(jira)] == [written, written]
    assert made.body == SPLIT_PART and made.checks == ["npm test -- TasksPage"], "the planner reads what it wrote"
    comment = next(body for method, path, body in jira.asked if path.endswith("/comment"))
    assert comment == {"body": "Run {{npm test -- TasksPage}}, then npm test \\-\\- all."}
    [section] = [body for method, path, body in jira.asked if method == "PUT" and "fields" in body]
    assert section["fields"]["description"] == (
        f"{written}\n\nh2. Accepted draft\n\n* Keep *this* \\-\\- and [that|https://x.example].\n"
    )

    # For a goal with several repos, the Repo: line is written as the planner reads it.
    several = tracker(jira, source=Source(repos=("o/api", "o/web"), settings={"project": "VL"}))
    await several.create_issue("o/web", "Split 2", SPLIT_PART, ["mh"])
    assert _created(jira)[-1]["description"] == f"{written}\n\nRepo: o/web\n"


async def test_a_section_added_to_a_description_muxxy_wrote_in_markdown_stays_in_markdown():
    """One description in one markup: the planner reads the new section with the rest."""
    jira = Jira({("GET", "/rest/api/2/issue/VL-9"): issue("VL-9", description=SPLIT_PART)})

    await tracker(jira).add_section("jira:VL-9", "Notes", "Run `make` -- once.")

    [section] = [body for method, path, body in jira.asked if method == "PUT" and "fields" in body]
    assert section["fields"]["description"] == f"{SPLIT_PART}\n\nh2. Notes\n\nRun `make` -- once.\n"


async def test_a_goal_that_asks_takes_the_issues_assigned_to_the_meta_harness_and_any_other_reads_none():
    jira = Jira({("POST", "/rest/api/2/search/jql"): {"issues": [issue("VL-7", labels=[])]}})
    asks = Source(repos=("o/r",), settings={"project": "VL", "assigned": "yes"})

    found = await tracker(jira, asks).list_assigned("o/r")

    assert [i.ref for i in found] == ["jira:VL-7"]
    assert (
        jira.asked[0][2]["jql"]
        == 'project = "VL" AND statusCategory != Done AND assignee = currentUser() ORDER BY created ASC'
    )

    quiet = Jira()
    assert await tracker(quiet).list_assigned("o/r") == [] and quiet.asked == []


def test_a_goals_assigned_setting_is_yes_or_left_out():
    assert check_goal({"project": "VL", "assigned": "yes"}) == [] and check_goal({"project": "VL"}) == []
    [reason] = check_goal({"project": "VL", "assigned": "true"})
    assert 'assigned is "yes"' in reason


async def test_a_moved_issue_is_labeled_first_one_left_where_it_is_is_not_and_a_goals_copies_share_what_is_labeled():
    jira = Jira(
        {
            ("GET", "/rest/api/2/issue/VL-7"): issue("VL-7"),
            ("GET", "/rest/api/2/issue/VL-7/transitions"): MOVES,
        }
    )
    site = Site(site=SITE)
    adapter = JiraTracker(
        "bot@example.com", "t", site=lambda: site, transport=httpx.MockTransport(jira), label=lambda: "bot"
    )

    assert await adapter.bound(GOAL).set_status("jira:VL-7", IN_PROGRESS) == "In Progress"
    writes = [(method, path, body) for method, path, body in jira.asked if method != "GET"]
    assert writes[0] == ("PUT", "/rest/api/2/issue/VL-7", {"update": {"labels": [{"add": "bot"}]}})
    assert writes[1][1] == "/rest/api/2/issue/VL-7/transitions"

    # Another goal's copy of the adapter knows the issue is labeled; an issue already there is not written to.
    jira.asked.clear()
    assert await adapter.bound(GOAL).set_status("jira:VL-7", TODO) == ""
    await adapter.bound(GOAL).mark("jira:VL-7")
    assert [method for method, _, _ in jira.asked if method != "GET"] == []


def _site_lists(statuses=("To Do", "Done"), types=("Task", "Story")) -> Jira:
    kinds = [{"name": t, "subtask": False, "statuses": [status(s, "new") for s in statuses]} for t in types]
    return Jira(
        {
            ("GET", "/rest/api/2/project/VL/statuses"): kinds,
            ("GET", "/rest/api/2/issue/VL-1"): issue("VL-1", state=("To Do", "new")),
            ("GET", "/rest/api/2/issue/VL-1/transitions"): {"transitions": []},
            ("POST", "/rest/api/2/issue"): {"key": "VL-1"},
        }
    )


async def test_a_created_issue_is_returned_when_the_read_back_fails():
    jira = Jira(
        {
            ("POST", "/rest/api/2/issue"): httpx.Response(201, json={"key": "VL-9"}),
            ("GET", "/rest/api/2/issue/VL-9"): httpx.Response(500, json={"errorMessages": ["down"]}),
        }
    )
    adapter = tracker(jira)

    made = await adapter.create_issue("o/r", "Split 1", "Body.", ["mh"])

    assert (made.ref, made.title, made.body, made.number) == ("jira:VL-9", "Split 1", "Body.", 9)
    assert made.labels == ["mh", "ai:muxxy"]


async def test_an_issue_created_under_a_parent_keeps_it_when_the_read_back_fails():
    jira = Jira(
        {
            ("POST", "/rest/api/2/issue"): httpx.Response(201, json={"key": "VL-9"}),
            ("GET", "/rest/api/2/issue/VL-9"): httpx.Response(500, json={"errorMessages": ["down"]}),
        }
    )

    made = await tracker(jira).create_issue("o/r", "Split 1", "Body.", ["mh"], parent="jira:VL-100")

    assert (made.ref, made.parent) == ("jira:VL-9", "jira:VL-100"), "the parent Jira took is still reported"


async def test_a_created_epic_is_returned_when_the_read_back_fails(caplog):
    """Jira made the epic, so a failed read must not fail the approval that asked for it."""
    jira = Jira(
        {
            ("POST", "/rest/api/2/issue"): httpx.Response(201, json={"key": "VL-9"}),
            ("GET", "/rest/api/2/issue/VL-9"): httpx.Response(500, json={"errorMessages": ["down"]}),
        }
    )

    with caplog.at_level("WARNING"):
        made = await tracker(jira).create_epic("o/r", "Export", "Body.", ["mh"])

    assert (made.ref, made.title, made.number) == ("jira:VL-9", "Export", 9)
    assert made.labels == ["mh", "ai:muxxy"]
    [said] = [r for r in caplog.records if "was created but not read back" in r.getMessage()]
    assert problems.mark(said) == "outside"


def _adapter(jira: Jira, issue_type: str = "Task", named: str = "Done") -> JiraTracker:
    spec = {"issue_type": issue_type, "statuses": {"done": named}}
    site = Site(site=SITE, projects={"VL": spec})
    return JiraTracker("b@example.com", "t", lambda: site, httpx.MockTransport(jira)).bound(GOAL)


async def test_a_known_status_and_issue_type_raise_no_warning(caplog):
    adapter = _adapter(_site_lists(), "Story", "done")

    with caplog.at_level("WARNING"):
        await adapter.create_issue("o/r", "t", "b", [])
        with pytest.raises(TrackerError):
            await adapter.set_status("jira:VL-1", "done")  # no such move, which the check does not touch

    assert "not one the site has" not in caplog.text


async def test_an_unknown_status_name_is_warned_at_first_use_only(caplog):
    adapter = _adapter(_site_lists(), named="Shipped")

    with caplog.at_level("WARNING"):
        for _ in range(2):
            with pytest.raises(TrackerError):
                await adapter.set_status("jira:VL-1", "done")

    warned = [r.getMessage() for r in caplog.records if "not one the site has" in r.getMessage()]
    assert len(warned) == 1
    assert "statuses 'Shipped'" in warned[0] and "To Do" in warned[0] and "VL" in warned[0]


async def test_an_unknown_issue_type_is_warned_at_first_use(caplog):
    adapter = _adapter(_site_lists(), issue_type="Epic")

    with caplog.at_level("WARNING"):
        await adapter.create_issue("o/r", "t", "b", [])

    warned = [r.getMessage() for r in caplog.records if "not one the site has" in r.getMessage()]
    assert len(warned) == 1
    assert "issue_type 'Epic'" in warned[0] and "Story, Task" in warned[0]


async def test_an_issue_is_closed_as_work_that_will_not_be_done_by_its_workflows_name_for_it():
    with_wont_do = {
        "transitions": [
            *MOVES["transitions"],
            {"id": "61", "to": status("Canceled", "done")},
            {"id": "51", "to": status("Won't Do", "done")},
        ]
    }
    jira = workflow(("To Do", "new"), with_wont_do)
    assert await tracker(jira).close_unplanned("jira:VL-7") is True
    assert moved(jira) == ["51"], "Won't Do before Canceled, and never Done: the work was not done"

    done = workflow(("Done", "done"), with_wont_do)
    assert await tracker(done).close_unplanned("jira:VL-7") is False and moved(done) == []


async def test_a_workflow_with_no_such_status_says_so_and_what_to_do():
    jira = workflow(("To Do", "new"))

    with pytest.raises(TrackerError, match="no move to a status for work that will not be done") as refused:
        await tracker(jira).close_unplanned("jira:VL-7")

    assert "When closing without doing it, or close the issue in Jira" in str(refused.value) and moved(jira) == []


async def test_a_project_that_names_its_status_for_closing_without_doing_it_closes_there():
    named = {
        "transitions": [
            *MOVES["transitions"],
            {"id": "51", "to": status("Won't Do", "done")},
            {"id": "71", "to": status("Abandoned", "done")},
        ]
    }
    jira = workflow(("To Do", "new"), named)
    site = Site(site=SITE, projects={"VL": {"unplanned_status": "Abandoned"}})
    adapter = JiraTracker(site=lambda: site, transport=httpx.MockTransport(jira), email="bot@example.com", token="t")

    assert await adapter.close_unplanned("jira:VL-7") is True
    assert moved(jira) == ["71"], "the project's own status, before the usual Won't Do"

    missing = workflow(("To Do", "new"))
    adapter = JiraTracker(site=lambda: site, transport=httpx.MockTransport(missing), email="bot@example.com", token="t")
    with pytest.raises(TrackerError, match="no move to 'Abandoned', the project's status for closing without doing it"):
        await adapter.close_unplanned("jira:VL-7")


# --- The status an issue needs before a goal takes it in -------------------------------------

READY = {"id": "51", "to": status("Ready for Development", "indeterminate")}


def ready_tracker(jira: Jira, pickup: str = "Ready for Development") -> JiraTracker:
    """The adapter for GOAL, whose project asks for a pick-up status; "" asks for none."""
    site = Site(site=SITE, projects={"VL": {"pickup_status": pickup} if pickup else {}})
    adapter = JiraTracker(email="bot@example.com", token="t", site=lambda: site, transport=httpx.MockTransport(jira))
    return adapter.bound(GOAL)


@pytest.mark.parametrize(
    ("state", "pickup", "awaits"),
    [
        (("Draft", "new"), "Ready for Development", "Ready for Development"),
        (("Ready for Development", "indeterminate"), "Ready for Development", ""),
        (("ready for development", "indeterminate"), "Ready for Development", ""),
        # No pick-up status chosen: nothing in the project is ready, and the issue waits for a value of its own.
        (("Draft", "new"), "", NOT_CHOSEN),
        (("Ready for Development", "indeterminate"), "", NOT_CHOSEN),
        (("Done", "done"), "Ready for Development", ""),
        (("Done", "done"), "", ""),
    ],
)
async def test_an_open_issue_outside_its_projects_pickup_status_says_which_status_it_waits_for(state, pickup, awaits):
    jira = Jira({("GET", "/rest/api/2/issue/VL-7"): issue("VL-7", state=state)})

    found = await ready_tracker(jira, pickup).read("jira:VL-7")

    assert (found.status, found.awaits_status) == (state[0], awaits)


async def test_a_projects_pickup_state_is_chosen_with_its_status_or_not_chosen_with_where_to_choose_one():
    jira = Jira({})
    setting = "trackers.jira.projects.VL.pickup_status"

    chosen = await ready_tracker(jira, "Ready for Development").ready_status()
    unset = await ready_tracker(jira, "").ready_status()

    assert (chosen.state, chosen.status, chosen.setting) == (CHOSEN, "Ready for Development", setting)
    assert (unset.state, unset.status, unset.setting) == (UNSET, "", setting)
    assert "The Jira project VL has no pick-up status, so Muxxy picks up none of its issues" in unset.said
    assert "Configuration, Issue trackers, Jira, in the project VL" in unset.said
    assert jira.asked == [], "read from the settings alone"


def test_an_empty_pickup_status_reads_as_none_chosen_in_the_settings_form():
    from meta_harness.trackers.jira import SPEC

    [project] = [s for s in SPEC.settings if s.name == "projects"]
    [pickup] = [s for s in project.settings if s.name == "pickup_status"]
    assert pickup.empty == "None, so Muxxy picks up nothing"


@pytest.mark.parametrize(
    ("state", "pickup", "moves", "outcome"),
    [
        (("Draft", "new"), "Ready for Development", ["51"], MOVED),
        (("Ready for Development", "indeterminate"), "Ready for Development", [], THERE),
        (("Draft", "new"), "", [], UNSET),
    ],
)
async def test_an_issue_is_made_ready_once_and_only_where_its_project_asks_for_a_status(state, pickup, moves, outcome):
    jira = workflow(state, {"transitions": [*MOVES["transitions"], READY]})

    ready = await ready_tracker(jira, pickup).make_ready("jira:VL-7")

    assert moved(jira) == moves and ready.outcome == outcome
    assert ready.setting == "trackers.jira.projects.VL.pickup_status", "the same name each time, for the needs list"


async def test_a_project_with_no_pickup_status_is_told_apart_and_says_where_to_set_one():
    """An issue filed into such a project stayed in Draft with nothing said (2026-12-11): make_ready answered
    False, as it did for an issue already in its status."""
    jira = workflow(("Draft", "new"))

    ready = await ready_tracker(jira, "").make_ready("jira:VL-7")

    assert ready.outcome == UNSET and jira.asked == [], "nothing is read: there is no status to move to"
    assert "The Jira project VL has no pick-up status" in ready.said
    assert "Configuration, Issue trackers, Jira, in the project VL" in ready.said


async def test_an_issue_that_cannot_be_made_ready_says_where_it_can_go_and_what_to_do():
    jira = workflow(("Draft", "new"))

    with pytest.raises(TrackerError) as refused:
        await ready_tracker(jira).make_ready("jira:VL-7")

    said = str(refused.value)
    assert "no move to 'Ready for Development'" in said and "In Progress" in said
    assert "choose another pick-up status under Configuration, Issue trackers, Jira" in said
    assert refused.value.retryable is False and moved(jira) == []


async def test_the_pickup_status_is_picked_from_the_same_list_as_the_status_names():
    types = [{"name": "Story", "subtask": False, "statuses": [{"name": "Draft"}, {"name": "Ready for Development"}]}]
    jira = Jira({("GET", "/rest/api/2/project/VL/statuses"): lambda body: httpx.Response(200, json=types)})
    adapter = ready_tracker(jira)

    offered = await adapter.choices("pickup_status", {"project": "VL"})

    assert offered == await adapter.choices("statuses", {"project": "VL"})
    assert [c["value"] for c in offered] == ["Draft", "Ready for Development"]
    assert await adapter.choices("pickup_status") == []


def test_a_pickup_status_is_a_name_or_left_out():
    from meta_harness.trackers.jira import check_settings

    def said(spec: dict) -> list[str]:
        return check_settings({"site": SITE, "projects": {"VL": spec}, "default_project": "VL"}, None)

    assert said({}) == [] == said({"pickup_status": "Ready for Development"})
    assert all(
        "project VL: pickup_status" in reason for reason in said({"pickup_status": " "}) + said({"pickup_status": 3})
    )
    assert said({"pickup_status": " "}) and said({"pickup_status": 3})


def test_only_atlassian_hosts_and_allowlisted_hosts_are_accepted_as_the_site(monkeypatch):
    from meta_harness.trackers.jira import check_settings

    def said(site: str) -> list[str]:
        return check_settings({"site": site, "projects": {"VL": {}}, "default_project": "VL"}, None)

    monkeypatch.delenv("MH_JIRA_ALLOWED_HOSTS", raising=False)
    assert said(SITE) == []
    assert said("https://evil.example.com")
    assert said("https://atlassian.net.evil.com")
    monkeypatch.setenv("MH_JIRA_ALLOWED_HOSTS", "jira.corp.example")
    assert said("https://jira.corp.example") == []


def test_a_stored_site_that_is_not_allowed_raises_before_any_request(monkeypatch):
    import pytest

    from meta_harness.trackers.base import TrackerError

    monkeypatch.delenv("MH_JIRA_ALLOWED_HOSTS", raising=False)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={})

    adapter = JiraTracker(
        "bot@example.com",
        "t",
        site=lambda: Site(site="https://evil.example.com"),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(TrackerError, match="sends the Jira sign-in only to"):
        adapter._site()
    assert calls == []


def _stored(monkeypatch, site: str) -> None:
    """The trackers configuration holds this Jira site."""
    from meta_harness.trackers import registry

    monkeypatch.setattr(registry, "settings", lambda scheme: {"site": site} if scheme == "jira" else None)


@pytest.mark.parametrize("entry", ["https://jira.corp.example", "*.corp.example", "jira.corp.example:8443", "a b"])
def test_an_allowed_hosts_entry_that_is_not_a_host_name_stops_the_planner_naming_the_setting(monkeypatch, entry):
    from meta_harness.trackers.jira import check_allowed_hosts

    monkeypatch.setenv("MH_JIRA_ALLOWED_HOSTS", f"jira.ok.example, {entry}")
    _stored(monkeypatch, SITE)

    with pytest.raises(RuntimeError) as stopped:
        check_allowed_hosts()

    said = str(stopped.value)
    assert said.startswith("MH_JIRA_ALLOWED_HOSTS holds entries that are not host names") and repr(entry) in said
    assert "jira.ok.example" not in said, "only the bad entry is named"


def test_the_planner_does_not_start_with_a_bad_allowed_hosts_entry(monkeypatch):
    from meta_harness.planner.service import create_app

    monkeypatch.setenv("MH_JIRA_ALLOWED_HOSTS", "https://jira.corp.example")

    with pytest.raises(RuntimeError, match="MH_JIRA_ALLOWED_HOSTS"):
        create_app(None, None, None, operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0)


def test_a_stored_site_the_allowed_hosts_refuse_is_a_setup_problem_and_the_planner_still_starts(monkeypatch, caplog):
    from meta_harness.trackers.jira import check_allowed_hosts

    monkeypatch.setenv("MH_JIRA_ALLOWED_HOSTS", "jira.new.example")
    _stored(monkeypatch, "https://jira.old.example")

    with caplog.at_level("ERROR"):
        check_allowed_hosts()

    [record] = [r for r in caplog.records if r.levelname == "ERROR"]
    said = record.getMessage()
    assert "https://jira.old.example" in said and "MH_JIRA_ALLOWED_HOSTS" in said
    assert (problems.mark(record), problems.fix_at(record)) == ("setup", "config:trackers")


@pytest.mark.parametrize(
    ("allowed", "site"),
    [("", SITE), ("jira.corp.example", "https://jira.corp.example"), ("", ""), ("JIRA.Corp.Example", SITE)],
)
def test_allowed_hosts_and_a_site_they_allow_or_no_jira_at_all_start_quietly(monkeypatch, caplog, allowed, site):
    from meta_harness.trackers.jira import check_allowed_hosts

    monkeypatch.setenv("MH_JIRA_ALLOWED_HOSTS", allowed)
    _stored(monkeypatch, site)

    with caplog.at_level("WARNING"):
        check_allowed_hosts()

    assert caplog.records == []


# A project's labels for the console's Label field (open_labels).


def _labeled(*pages: list[tuple[str, list[str]]]) -> Jira:
    """A Jira whose project search answers these pages of (key, labels), one after another."""

    def answer(body: dict) -> dict:
        n = int(body.get("nextPageToken") or 0)
        found = [{"key": key, "fields": {"labels": labels}} for key, labels in pages[n]]
        return {"issues": found, **({"nextPageToken": str(n + 1)} if n + 1 < len(pages) else {"isLast": True})}

    return Jira({("POST", "/rest/api/2/search/jql"): answer})


async def test_a_projects_labels_are_read_without_the_issues_and_kept_for_every_copy(monkeypatch):
    from meta_harness.trackers import jira as module

    jira = _labeled([("VL-1", ["mh", "bug"])], [("VL-2", [])])
    adapter = tracker(jira, source=Source(repos=("o/api", "o/web", "o/docs"), settings={"project": "VL"}))

    found = await adapter.open_labels()

    assert found == [("jira:VL-1", ["mh", "bug"]), ("jira:VL-2", [])]
    listed = ["summary", "labels", "status", "updated"]
    assert [body["fields"] for _, _, body in jira.asked] == [listed, listed], "no description is asked for"
    assert 'project = "VL" AND statusCategory != Done' in jira.asked[0][2]["jql"]
    # Another copy, for other repos of the same project, asks Jira nothing. Nor does changing what was given.
    found[0][1].append("mine")
    again = await adapter.bound(Source(repos=("o/r",), settings={"project": "VL"})).open_labels()
    assert again[0] == ("jira:VL-1", ["mh", "bug"]) and len(jira.asked) == 2

    # Once they are old they are answered at once, and read again in the background.
    now = module.time.monotonic()
    monkeypatch.setattr(module.time, "monotonic", lambda: now + module.LABELS_SECONDS + 1)
    jira.answers[("POST", "/rest/api/2/search/jql")] = {"issues": [{"key": "VL-9", "fields": {"labels": ["new"]}}]}
    stale = await asyncio.gather(adapter.open_labels(), adapter.open_labels())
    assert stale[0] == stale[1] == again, "what is kept answers, with no wait"
    while adapter.connections.refreshing[asyncio.get_running_loop()]:
        await asyncio.sleep(0)
    assert len(jira.asked) == 3, "one read in the background for both"
    assert await adapter.open_labels() == [("jira:VL-9", ["new"])]


async def test_label_reads_at_once_share_one_and_a_failed_one_is_not_kept():
    jira = _labeled([("VL-1", ["mh"])])
    adapter = tracker(jira)

    both = await asyncio.gather(adapter.open_labels(), adapter.bound(GOAL).open_labels())
    assert both[0] == both[1] and len(jira.asked) == 1

    down = Jira({("POST", "/rest/api/2/search/jql"): httpx.Response(403, json={"errorMessages": ["no"]})})
    refused = tracker(down)
    for _ in range(2):
        with pytest.raises(TrackerError):
            await refused.open_labels()
    assert len(down.asked) == 2, "each lookup asks again until one works"


async def test_a_background_read_that_fails_keeps_what_was_kept_and_is_tried_again(monkeypatch):
    from meta_harness.trackers import jira as module

    jira = _labeled([("VL-1", ["mh"])])
    adapter = tracker(jira)
    kept = await adapter.open_labels()
    now = module.time.monotonic()
    monkeypatch.setattr(module.time, "monotonic", lambda: now + module.LABELS_SECONDS + 1)
    jira.answers[("POST", "/rest/api/2/search/jql")] = httpx.Response(403, json={"errorMessages": ["no"]})

    for asked in (2, 3):
        assert await adapter.open_labels() == kept
        [refresh] = adapter.connections.refreshing[asyncio.get_running_loop()].values()
        await refresh
        assert len(jira.asked) == asked


async def test_a_listing_says_how_old_it_is_and_why_it_could_not_be_read_again(monkeypatch):
    from meta_harness.trackers import jira as module

    item = {"summary": "A timer", "labels": ["ux"], "status": {"name": "Draft"}, "updated": "2026-12-01"}
    jira = Jira({("POST", "/rest/api/2/search/jql"): {"issues": [{"key": "VL-7", "fields": item}], "isLast": True}})
    adapter = tracker(jira)

    [issue] = (await adapter.open_listing()).issues
    assert (issue.ref, issue.number, issue.title, issue.status) == ("jira:VL-7", 7, "A timer", "Draft")

    now = module.time.monotonic()
    monkeypatch.setattr(module.time, "monotonic", lambda: now + module.LABELS_SECONDS + 1)
    jira.answers[("POST", "/rest/api/2/search/jql")] = httpx.Response(403, json={"errorMessages": ["no"]})
    assert (await adapter.open_listing()).error == ""
    [refresh] = adapter.connections.refreshing[asyncio.get_running_loop()].values()
    await refresh
    old = await adapter.open_listing()
    assert old.issues == (issue,) and old.age > module.LABELS_SECONDS and "403" in old.error


async def test_only_so_many_projects_are_kept(monkeypatch):
    from meta_harness.trackers import jira as module

    monkeypatch.setattr(module, "LISTINGS_MOST", 2)
    adapter = tracker(_labeled([("VL-1", [])]))
    for project in ("AA", "BB", "CC"):
        await adapter.bound(Source(repos=("o/r",), settings={"project": project})).open_listing()
    assert {key[2] for key in adapter.connections.listed} == {"BB", "CC"}


async def test_descriptions_are_searched_by_jira_and_the_text_cannot_change_the_query():
    item = {"key": "VL-7", "fields": {"summary": "A timer"}}
    jira = Jira({("POST", "/rest/api/2/search/jql"): {"issues": [item], "nextPageToken": "1"}})
    adapter = tracker(jira)

    found = await adapter.search_text('Pause" OR project = "SECRET tim', 1)

    assert [issue.ref for issue in found] == ["jira:VL-7"]
    [(_, _, body)] = jira.asked
    assert body["jql"] == (
        'project = "VL" AND statusCategory != Done AND description ~ "Pause" AND description ~ "OR" '
        'AND description ~ "project" AND description ~ "SECRET" AND description ~ "tim*" ORDER BY updated DESC'
    )
    assert "description" not in body["fields"] and body["maxResults"] == 1, "one page of one issue, not read in full"
    assert await adapter.search_text('"*~()', 5) == () and len(jira.asked) == 1, "no words, so nothing is asked"


async def test_a_page_of_issues_is_converted_off_the_event_loop(monkeypatch):
    """It kept the planner from answering anything else (2026-12-01)."""
    import threading

    jira = Jira({("POST", "/rest/api/2/search/jql"): {"issues": [{"key": "VL-1", "fields": {}}], "isLast": True}})
    adapter, where = tracker(jira), []
    monkeypatch.setattr(JiraTracker, "_issue", lambda self, data: where.append(threading.current_thread()))

    await adapter._search("")

    assert where and where[0] is not threading.main_thread()


async def test_two_jira_accounts_and_two_projects_do_not_share_labels():
    jira = _labeled([("VL-1", ["mh"])])
    adapter = tracker(jira)
    await adapter.open_labels()

    other = JiraTracker("ana@example.com", "t2", adapter.site, adapter.transport, GOAL, connections=adapter.connections)
    await other.open_labels()
    await adapter.bound(Source(repos=("o/r",), settings={"project": "OPS"})).open_labels()
    assert len(jira.asked) == 3, "an account may see issues another does not"


async def test_the_calls_for_each_repo_made_at_once_share_one_search_and_a_failed_one_is_made_again():
    several = Source(repos=("o/api", "o/web", "o/docs"), settings={"project": "VL"})
    jira = Jira({("POST", "/rest/api/2/search/jql"): {"issues": [issue("VL-2", labels=["mh", "repo:api"])]}})
    adapter = tracker(jira, source=several)

    found = await asyncio.gather(*(adapter.list_open(repo, None) for repo in several.repos))

    assert len(jira.asked) == 1, "it was one search for each repo"
    assert [len(issues) for issues in found] == [1, 0, 0]

    down = Jira({("POST", "/rest/api/2/search/jql"): httpx.Response(403, json={"errorMessages": ["no"]})})
    refused = tracker(down)
    with pytest.raises(TrackerError):
        await refused.list_open("o/r", None)
    down.answers[("POST", "/rest/api/2/search/jql")] = {"issues": [issue("VL-1")]}
    assert len(await refused.list_open("o/r", None)) == 1


async def test_a_closed_issue_says_whether_its_work_was_done_or_will_not_be():
    jira = Jira(
        {
            ("GET", "/rest/api/2/issue/VL-1"): issue("VL-1", state=("Won't Do", "done")),
            ("GET", "/rest/api/2/issue/VL-2"): issue("VL-2", state=("Done", "done")),
            ("GET", "/rest/api/2/issue/VL-3"): issue("VL-3"),
        }
    )
    adapter = tracker(jira)
    assert [(await adapter.read(f"jira:VL-{n}")).closed_as for n in (1, 2, 3)] == ["wont_do", "done", ""]
