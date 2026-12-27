"""How one Muxxy service calls another (meta_harness.clients), and the rules that keep it in one place."""

import re
from pathlib import Path

import httpx
import pytest

from meta_harness import clients, errors, remote, spoken_calls, work

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
# Where the service key may be read: this class's module, the event client that signs with it, and the edge,
# which signs what it forwards.
KEY_READERS = {"clients.py", "environment.py", "events/client.py", "edge/app.py"}
BUILDS = re.compile(r"\b(TaskClient|GoalsClient|EventClient|SchedulerClient|ChatroomClient|SandboxAgentClient)\(")


def test_a_service_with_no_key_is_refused_by_name_where_the_call_is_needed(monkeypatch):
    monkeypatch.delenv("MH_SERVICE_KEY", raising=False)
    assert not clients.has_key()
    with pytest.raises(clients.NoServiceKey) as raised:
        clients.planner(strict=True)
    assert isinstance(raised.value, errors.SettingError)
    assert raised.value.code() == "HarnessConfigError", "the type activities have always failed with"
    assert "Set MH_SERVICE_KEY" in str(raised.value)
    with pytest.raises(clients.NoServiceKey):
        clients.chatroom()
    clients.tasks()  # a local stack that uses no service keys


def test_a_client_signs_with_the_service_key(monkeypatch):
    monkeypatch.setenv("MH_SERVICE_KEY", "svc")
    assert clients.planner(strict=True).http.http.headers["Authorization"] == "Bearer svc"
    assert clients.tasks(strict=True).http.http.headers["Authorization"] == "Bearer svc"
    assert clients.scheduler().http.http.headers["Authorization"] == "Bearer svc"
    assert clients.events("planner").auth == {"Authorization": "Bearer svc"}


def test_only_this_class_reads_the_service_key():
    found = sorted(
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if str(path.relative_to(SRC)) not in KEY_READERS and "MH_SERVICE_KEY()" in path.read_text(encoding="utf-8")
    )
    assert not found, f"call the other service through meta_harness.clients: {found}"


def test_only_this_class_builds_a_client():
    found = sorted(
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if path.name != "clients.py" and BUILDS.search(path.read_text(encoding="utf-8"))
    )
    assert not found, f"get the client from meta_harness.clients: {found}"


def test_only_the_clients_and_the_edge_reach_a_sibling_service():
    reaches = re.compile(
        r"""connect(_sync)?\(\s*["'](tasks|planner|events|scheduler|chatroom|task sandbox agent)["']"""
    )
    found = sorted(
        str(path.relative_to(SRC)) for path in SRC.rglob("*.py") if reaches.search(path.read_text(encoding="utf-8"))
    )
    assert found == [
        "chatroom/client.py",
        "edge/app.py",
        "edge/directory.py",
        "events/client.py",
        "planner/client.py",
        "run_service/sandbox_agent_client.py",
        "scheduler/client.py",
        "tasks/client.py",
    ]


def test_the_command_line_calls_as_the_person_with_their_own_keys(monkeypatch):
    monkeypatch.setenv("MH_SERVICE_KEY", "svc")
    monkeypatch.setenv("MH_OPERATOR_KEY", "mine")
    monkeypatch.setenv("MH_TASK_API_KEY", "tasks-key")
    assert clients.operator_planner().http.http.headers["Authorization"] == "Bearer mine"
    assert clients.operator_tasks().http.http.headers["Authorization"] == "Bearer tasks-key"


def test_events_is_declared_once():
    found = sorted(
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if re.search(r"^class Events\(", path.read_text(encoding="utf-8"), re.M)
    )
    assert found == ["events/client.py"]


SEEN_BY_ROLE = [("admin", "admin"), ("muxxy_dev", "muxxy_dev"), ("user", "user"), ("something else", "user")]


def _clients_over(seen: list[httpx.Request], monkeypatch) -> list:
    """Each service's own client, answering `{}` to every request and keeping the requests in `seen`."""
    monkeypatch.setenv("MH_SERVICE_KEY", "svc")

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    made = [clients.planner(), clients.tasks(), clients.scheduler(), clients.events("test")]
    for client in made:
        client.http = remote.connect_sync(
            client.http.system, "http://service.test", remote.bearer("svc"), transport=httpx.MockTransport(answer)
        )
    return made


@pytest.mark.parametrize(("held", "sent"), SEEN_BY_ROLE)
def test_a_spoken_call_sends_the_actor_and_the_role_and_no_for_header(monkeypatch, held, sent):
    seen: list[httpx.Request] = []
    person = work.Work.as_user("Ana@Example.test", held)
    for client in _clients_over(seen, monkeypatch):
        # The work in effect names another person: the call is for the work it is given.
        with work.Work.as_user("someone-else@example.test", "admin").run():
            client.call(person, "GET", "/v1/goals", {"limit": 1})
    assert len(seen) == 4
    for request in seen:
        assert request.headers["X-MH-Actor"] == "ana@example.test"
        assert request.headers["X-MH-Role"] == sent
        assert not [name for name in request.headers if name.lower().startswith("x-mh-for")]
        assert request.url.params["limit"] == "1"


def test_a_spoken_call_for_work_that_names_no_person_is_refused_before_it_is_sent(monkeypatch):
    seen: list[httpx.Request] = []
    for client in _clients_over(seen, monkeypatch):
        with pytest.raises(spoken_calls.NamesNobody) as raised:
            client.call(work.Work.from_request(None), "GET", "/v1/goals", {})
        assert isinstance(raised.value, errors.MuxxyError)
    assert seen == []


def test_a_client_reads_its_services_spoken_entries(monkeypatch):
    seen: list[httpx.Request] = []
    for client in _clients_over(seen, monkeypatch):
        assert client.spoken() == {}
    assert [request.url.path for request in seen] == ["/v1/spoken"] * 4
