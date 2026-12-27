"""Headroom on the Scale and cost page (costs/headroom.py): the share of task sandboxes the busiest of the last days left
free, whether that is low, and which way it is heading. tests/costs/test_scale_view.py checks that the page's answer
serves it from its own days and limit."""

from datetime import date, timedelta

import pytest

from meta_harness.costs import headroom
from meta_harness.costs.sizing import Day

LAST = date(2026, 12, 10)


def _days(wanted: dict[int, int | tuple[int, int]], length: int = 28) -> list[Day]:
    """Days oldest first, the last one LAST. wanted: by how many days before LAST, the sandboxes that day wanted, or
    those and the room it had. Every other day has no record."""
    found = []
    for back in reversed(range(length)):
        day = wanted.get(back)
        if day is None:
            found.append(Day(LAST - timedelta(days=back)))
            continue
        alive, slots = day if isinstance(day, tuple) else (day, 12)
        found.append(Day(LAST - timedelta(days=back), recorded=True, alive=alive, slots=slots))
    return found


def _per_day(wanted: dict[int, int | tuple[int, int]], room: int = 12) -> float | None:
    """The trend of the headroom those days give."""
    found = headroom.of(_days(wanted), room, spare_percent=15)
    assert found is not None
    return found["per_day"]


def test_headroom_is_the_share_the_busiest_of_the_last_seven_days_left_free():
    # Eleven wanted ten days ago, which is before the days the figure reads.
    found = headroom.of(_days({10: 11, 5: 1, 3: 3, 0: 2}), room=12, spare_percent=15)
    assert found is not None
    assert (found["busiest"], found["room"], found["days"]) == (3, 12, 7)
    assert found["percent"] == 75.0 and found["low"] is False


def test_a_day_counts_its_waiting_work_as_wanted():
    days = [*_days({1: 2})[:-1], Day(LAST, recorded=True, alive=12, waiting=3, slots=12)]
    found = headroom.of(days, room=12, spare_percent=15)
    assert found is not None
    # More was wanted than fits, so none was free, and the page can say how many were wanted.
    assert (found["percent"], found["busiest"], found["room"], found["low"]) == (0.0, 15, 12, True)


def test_the_room_is_the_room_now_whatever_a_day_had():
    # Ten wanted while there were 12; a server came since, and the 19 there are now leave 9 free.
    found = headroom.of(_days({2: (10, 12)}), room=19, spare_percent=15)
    assert found is not None and (found["percent"], found["low"]) == (47.37, False)


@pytest.mark.parametrize(
    ("busiest", "room", "spare", "low"),
    [
        (10, 12, 15, False),  # 10 and 15% more is 12, which fits
        (11, 12, 15, True),  # 11 and 15% more is 13
        (20, 23, 15, False),  # the rule the servers are sized by, so a figure under 15% may still fit
        (11, 12, 0, False),
        (12, 12, 0, True),  # none is free, whatever the spare
        (0, 12, 15, False),
    ],
)
def test_it_is_low_once_the_busiest_and_the_spare_no_longer_fit_or_none_is_free(busiest, room, spare, low):
    found = headroom.of(_days({0: busiest}), room=room, spare_percent=spare)
    assert found is not None and found["low"] is low


def test_the_trend_is_the_best_fit_line_through_each_days_share_of_its_own_room():
    # 100%, 75% and 50% free on three days in a row: 25 points less per day.
    assert _per_day({2: 0, 1: 3, 0: 6}) == -25.0
    # A day with no record keeps its place, so two days two apart that differ by 50 fall 25 per day.
    assert _per_day({2: 0, 0: 6}) == -25.0
    # The same work with twice the room on the second day: half free, then three quarters.
    assert _per_day({1: (6, 12), 0: (6, 24)}, room=24) == 25.0
    # Only the days the figure reads make the line.
    assert _per_day({20: 12, 1: 3, 0: 3}) == 0.0


def test_one_day_alone_has_no_trend():
    found = headroom.of(_days({0: 3}), 12, 15)
    assert found is not None and found["percent"] == 75.0
    assert _per_day({0: 3}) is None


@pytest.mark.parametrize(
    ("days", "room"),
    [
        (_days({}), 12),  # no day has a record
        (_days({10: 4}), 12),  # none of the days the figure reads has one
        (_days({0: 4}), None),  # the limit could not be read
        (_days({0: 4}), 0),
    ],
)
def test_there_is_no_figure_without_a_recorded_day_or_without_the_room(days, room):
    assert headroom.of(days, room, 15) is None
