"""What every System health test starts from."""

import pytest

from meta_harness.events import following


@pytest.fixture(autouse=True)
def heard(monkeypatch: pytest.MonkeyPatch) -> None:
    """The planner hears the event stream, which no test starts. While it does not, every decision reads Unknown."""
    monkeypatch.setattr(following, "hears", lambda: True)
