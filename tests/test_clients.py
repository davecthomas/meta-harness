"""How one Muxxy service calls another (meta_harness.clients), and the rules that keep it in one place."""

import re
from pathlib import Path

import pytest

from meta_harness import clients, errors

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
# Where the service key may be read: this class's module, the event client that signs with it, the edge, which
# signs what it forwards, and the command line and the smoke check, which act as an operator's own tools.
KEY_READERS = {"clients.py", "environment.py", "events/client.py", "edge/app.py", "cli.py", "smoke.py"}


def test_a_service_with_no_key_is_refused_by_name_where_the_call_is_needed(monkeypatch):
    monkeypatch.delenv("MH_SERVICE_KEY", raising=False)
    assert not clients.has_key()
    with pytest.raises(clients.NoServiceKey) as raised:
        clients.planner(strict=True)
    assert isinstance(raised.value, errors.SettingError)
    assert raised.value.code() == "HarnessConfigError", "the type activities have always failed with"
    assert "Set MH_SERVICE_KEY" in str(raised.value)
    clients.tasks()  # a local stack that uses no service keys


def test_a_client_signs_with_the_service_key(monkeypatch):
    monkeypatch.setenv("MH_SERVICE_KEY", "svc")
    assert clients.planner(strict=True).http.http.headers["Authorization"] == "Bearer svc"
    assert clients.tasks(strict=True).http.http.headers["Authorization"] == "Bearer svc"
    assert clients.events("planner").auth == {"Authorization": "Bearer svc"}


def test_only_this_class_reads_the_service_key():
    found = sorted(
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if str(path.relative_to(SRC)) not in KEY_READERS and "MH_SERVICE_KEY()" in path.read_text(encoding="utf-8")
    )
    assert not found, f"call the other service through meta_harness.clients: {found}"


def test_events_is_declared_once():
    found = sorted(
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if re.search(r"^class Events\(", path.read_text(encoding="utf-8"), re.M)
    )
    assert found == ["events/client.py"]
