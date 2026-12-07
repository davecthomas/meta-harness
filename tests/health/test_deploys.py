"""The VM tells System health an update started or ended (health/deploys.py, `mh deploy window`)."""

from click.testing import CliRunner

from meta_harness import cli, clients
from meta_harness.health import deploys


class Written:
    """The event service's write, holding what it was sent."""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def append(self, events: list[dict]) -> list[int]:
        self.events.extend(events)
        return list(range(len(events)))


def test_the_vm_tells_system_health_an_update_started_and_how_it_ended(monkeypatch):
    written = Written()
    monkeypatch.setattr(clients, "events", lambda source="unknown": written)
    runner = CliRunner()

    started = runner.invoke(
        cli.main,
        ["deploy", "window", "started", "--id", "d-1", "--commit", "abc123", "--since", "2026-12-07T10:00:00Z"],
    )
    ended = runner.invoke(
        cli.main, ["deploy", "window", "ended", "--id", "d-1", "--commit", "abc123", "--outcome", "rolled_back"]
    )

    assert (started.exit_code, ended.exit_code) == (0, 0), started.output + ended.output
    assert [(e["event_type"], e["payload"]) for e in written.events] == [
        (
            deploys.EVENT,
            {
                "state": "started",
                "deploy_id": "d-1",
                "commit": "abc123",
                "outcome": "",
                "since": "2026-12-07T10:00:00Z",
            },
        ),
        (deploys.EVENT, {"state": "ended", "deploy_id": "d-1", "commit": "abc123", "outcome": "rolled_back"}),
    ]


def test_a_window_that_cannot_be_sent_fails_the_command(monkeypatch):
    """The VM logs it and goes on: the update never fails for it (deploy/vm/services.sh, deploy_window)."""

    class Down:
        def append(self, events: list[dict]) -> list[int]:
            raise ConnectionError("the event service is restarting")

    monkeypatch.setattr(clients, "events", lambda source="unknown": Down())

    result = CliRunner().invoke(cli.main, ["deploy", "window", "started", "--id", "d-1", "--commit", "abc123"])

    assert result.exit_code != 0
