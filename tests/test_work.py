"""Work (meta_harness.work): the one thing that says who work is for, who pays and who it acts as."""

import re
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from meta_harness import acting, inbound, owners, user_keys, work
from meta_harness.work import Work

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
SETS = re.compile(r"\b_(asking|admin|role|named|reading|payer|acts_as|about_goal|about_task)\.(set|reset)\(")


def _state() -> tuple:
    return (
        owners.asking(),
        owners.asking_admin(),
        owners.named(),
        user_keys.payer(),
        user_keys.named(),
        work.current().acts_as,
    )


# Work that never said who it is for: what a loop a service starts runs as. Another test in this process may have
# begun a request's work, so each test here starts from it by name.
UNNAMED = Work(named=False, payer_named=False)


def test_work_that_named_nothing_reads_as_unnamed():
    with UNNAMED.run():
        assert _state() == (None, False, False, None, False, "")
        assert work.current().named is False and work.current().payer_named is False


def test_a_request_from_the_edge_is_for_the_user_it_names_who_pays():
    with Work.from_request("Ana@Example.com", "admin").run():
        assert _state() == ("ana@example.com", True, True, "ana@example.com", True, "")
    with Work.from_request("ana@example.com", "user", "bo@example.com", "1").run():
        assert owners.asking() == "ana@example.com" and not owners.asking_admin()


def test_a_services_request_is_for_the_user_it_calls_for_and_else_reads_everything():
    with Work.from_request(None, None, "bo@example.com", "1").run():
        assert (owners.asking(), owners.asking_admin()) == ("bo@example.com", True)
    # A service sends the role a flag cannot say, a Muxxy dev's, and the role wins; an admin is said by the flag.
    with Work.from_request(None, None, "bo@example.com", None, for_role="muxxy_dev").run():
        assert (owners.asking(), owners.asking_role()) == ("bo@example.com", "muxxy_dev")
        assert owners.for_headers() == {"X-MH-For": "bo@example.com", "X-MH-For-Role": "muxxy_dev"}
    with Work.from_request(None, None, "bo@example.com", "1", for_role="admin").run():
        assert owners.asking_role() == "admin"
    with Work.from_request(None, None, "bo@example.com").run():
        assert owners.asking_role() == "user"
    with Work.from_request("bo@example.com", "muxxy_dev").run():
        assert (owners.asking_role(), work.current().is_admin) == ("muxxy_dev", False)
    with Work.from_request("supervisor", None).run():
        assert _state() == (None, False, True, None, True, "")
    with Work.from_request("bo@example.com", None).run():
        assert owners.asking() == "bo@example.com"
    with Work.from_request(None).run():
        assert owners.asking() is None and owners.named()


def test_work_for_a_goal_reads_everything_on_its_owners_keys_as_its_operator():
    goal = {"id": "g-1", "owner": "Ana@Example.com", "acts_as": "Ana@example.com", "repos": ["acme/web"]}
    with UNNAMED.run():
        with Work.for_goal(goal).run():
            assert _state() == (None, False, True, "ana@example.com", True, "Ana@example.com")
        assert _state() == (None, False, False, None, False, "")


def test_the_deployments_own_work_names_itself_and_pays_with_its_keys():
    with Work.for_deployment("security alerts").run() as mine:
        assert mine.reason == "security alerts"
        assert _state() == (None, False, True, None, True, "")


def test_work_for_one_user_reads_what_they_may_see():
    with Work.as_user("bo@example.com", "admin").run():
        assert _state()[:4] == ("bo@example.com", True, True, "bo@example.com")
    with Work.as_user("bo@example.com", "muxxy_dev").run():
        assert (owners.asking_role(), owners.asking_admin()) == ("muxxy_dev", False)
    with Work.as_user("bo@example.com", "no-such-role").run():
        assert owners.asking_role() == "user", "a role the code does not know is a user's"


def test_a_step_changes_one_fact_and_keeps_the_rest():
    with Work.from_request("ana@example.com", "user").run():
        with work.current().paid_by(None).run():
            assert (owners.asking(), user_keys.payer(), user_keys.named()) == ("ana@example.com", None, True)
        with work.current().acting("ana-gh").run():
            assert (owners.asking(), user_keys.payer(), work.current().acts_as) == (
                "ana@example.com",
                "ana@example.com",
                "ana-gh",
            )
        with work.current().seen_by(None).run():
            assert owners.asking() is None and user_keys.payer() is None
        assert _state() == ("ana@example.com", False, True, "ana@example.com", True, "")


def _about() -> tuple[str, str]:
    return work.current().goal_id, work.current().task_id


def test_work_for_a_goal_or_a_task_is_about_it_through_every_step(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(acting, "of_goal", lambda goal_id: "")
    goal = {"id": "g-1", "owner": "ana@example.com", "acts_as": "", "repos": ["acme/web"]}
    assert (Work.for_goal(goal).goal_id, Work.for_goal(goal).task_id) == ("g-1", "")
    task = Work.for_task("t-1", "g-1")
    for step in (task.paid_by("bo@example.com"), task.acting("bo"), task.about("acme/api"), task.seen_by("bo@x.com")):
        with step.run():
            assert _about() == ("g-1", "t-1")
            with work.current().paid_by(None).run():
                assert _about() == ("g-1", "t-1"), "the step after reads the work in effect"
            # Work about something else is about nothing the work around it was.
            with work.current().on(task_id="t-2").run():
                assert _about() == ("", "t-2")
    assert _about() == ("", "")


def test_what_work_is_about_never_changes_who_reads_pays_or_acts() -> None:
    for one in (
        UNNAMED,
        Work.for_deployment("a loop"),
        Work.as_user("bo@example.com", "admin").acting("bo-gh"),
        Work.from_request("ana@example.com", "user", reading=True).about("acme/web"),
    ):
        with one.run():
            before = _state(), owners.for_headers(), owners.reading(), work.current().repo
        with one.on("g-1", "t-1").run():
            assert (_state(), owners.for_headers(), owners.reading(), work.current().repo) == before
            assert _about() == ("g-1", "t-1")
        assert one.on("g-1", "t-1").on() == one


def test_a_request_is_about_the_goal_or_the_task_its_path_names() -> None:
    app = FastAPI()
    caller = Depends(inbound.identify({"svc": "edge"}, {"op": "dave"}))

    @app.get("/goals/{goal_id}")
    async def of_goal(goal_id: str, who: inbound.Caller = caller) -> tuple[str, str]:
        return _about()

    @app.get("/tasks/{task_id}")
    async def of_task(task_id: str, who: inbound.Caller = caller) -> tuple[str, str]:
        return _about()

    @app.get("/list")
    async def of_none(goal_id: str = "", who: inbound.Caller = caller) -> tuple[str, str]:
        return _about()

    with TestClient(app) as client:
        for key in ("svc", "op"):
            signed = {"Authorization": f"Bearer {key}"}
            assert client.get("/goals/g-1", headers=signed).json() == ["g-1", ""]
            assert client.get("/tasks/t-1", headers=signed).json() == ["", "t-1"]
            assert client.get("/list?goal_id=g-1", headers=signed).json() == ["", ""], "a filter, not what it is about"


def test_begin_holds_until_the_work_around_it_ends():
    with Work.for_deployment("a loop").run():
        work.current().acting("bo-gh").begin()
        assert work.current().acts_as == "bo-gh"
    assert work.current().acts_as == ""


def test_only_work_sets_the_hidden_values():
    found = sorted(
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if path.name != "work.py" and SETS.search(path.read_text(encoding="utf-8"))
    )
    assert not found, f"say who the work is with meta_harness.work.Work, which alone sets these: {found}"


def test_a_sysadmin_reads_widely_only_in_such_a_request_and_a_service_only_when_the_user_did():
    """A sysadmin reads every goal only while their work reads widely (owners.reads_every_goal)."""
    with Work.from_request("root@example.com", "admin", reading=True).run():
        assert owners.reading() and owners.reads_every_goal()
        assert owners.for_headers() == {"X-MH-For": "root@example.com", "X-MH-For-Admin": "1", "X-MH-For-Reading": "1"}
        assert work.current().reading
    with Work.from_request("root@example.com", "admin").run():
        assert not owners.reads_every_goal()
    with Work.from_request("ana@example.com", "user", reading=True).run():
        assert owners.reading() and not owners.reads_every_goal(), "only a sysadmin reads every goal"
    # A service's request for the sysadmin: it reads as widely only when the sysadmin's own request only read.
    assert Work.from_request("planner", None, "root@example.com", "1", reading=True, for_reading="1").reading
    assert not Work.from_request("planner", None, "root@example.com", "1", reading=True).reading
    assert not Work.from_request("planner", None, "root@example.com", "1", reading=False, for_reading="1").reading
    assert not Work.from_request(None, reading=True).reading, "work for nobody reads everything already"


class _Connection:
    """What inbound reads of a request: its kind and method, the route's own params, its query and its route."""

    def __init__(
        self,
        kind: str,
        method: str | None = None,
        path: dict | None = None,
        query: dict | None = None,
        endpoint: object = None,
    ) -> None:
        self.scope = {"type": kind, **({"method": method} if method else {}), "endpoint": endpoint}
        self.path_params = path or {}
        self.query_params = query or {}


def test_only_an_http_request_whose_method_changes_nothing_reads():
    from meta_harness import inbound

    assert [inbound.only_reads(_Connection("http", m)) for m in ("GET", "HEAD", "OPTIONS")] == [True] * 3  # type: ignore[arg-type]
    assert not any(inbound.only_reads(_Connection("http", m)) for m in ("POST", "PUT", "PATCH", "DELETE"))  # type: ignore[arg-type]
    assert not inbound.only_reads(_Connection("websocket")), "Talk with Muxxy changes goals over one"  # type: ignore[arg-type]


def test_a_read_reads_every_goal_only_about_one_goal_or_task_or_as_the_list_of_every_goal():
    """A sysadmin's Tasks page, Activity and Search hold their own work. A goal's page, a task's page and the
    Goals page read every user's (inbound.reads_every_goal)."""
    from meta_harness import inbound

    @inbound.lists_every_goal
    def list_goals() -> None: ...

    def other_list() -> None: ...

    def reads(method: str, **given: object) -> bool:
        return inbound.reads_every_goal(_Connection("http", method, **given))  # type: ignore[arg-type]

    assert reads("GET", path={"goal_id": "g-1"}) and reads("GET", path={"task_id": "t-1"})
    assert reads("GET", query={"goal_id": "g-1"}) and reads("GET", query={"task_id": "t-1,t-2"})
    assert reads("GET", query={"run_id": "t-1:run-1"}), "a run is one task's"
    assert reads("GET", endpoint=list_goals), "the Goals page"
    assert not reads("GET"), "a list of every task, the Activity or Search: their own"
    assert not reads("GET", endpoint=other_list, query={"status": "running"})
    assert not reads("POST", path={"goal_id": "g-1"}), "a change"
    assert not reads("POST", endpoint=list_goals)
    assert not inbound.reads_every_goal(_Connection("websocket", path={"goal_id": "g-1"}))  # type: ignore[arg-type]
