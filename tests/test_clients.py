"""How one Muxxy service calls another (meta_harness.clients), and the rules that keep it in one place."""

import re
from pathlib import Path

import pytest

from meta_harness import clients, errors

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
