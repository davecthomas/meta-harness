"""What every test of a stopped task's steps shares."""

from datetime import UTC, datetime

import pytest

from . import test_stops


@pytest.fixture(autouse=True)
def now_is_when_the_test_runs(monkeypatch):
    """The runs and the events a test makes are timed from when it starts. Timed from when the module loaded, they would
    fall before the stops they follow once the tests before it took some minutes."""
    monkeypatch.setattr(test_stops, "NOW", datetime.now(UTC))
