"""A card's week as a graph, with one word on its course (health/trend.py)."""

from datetime import UTC, datetime, timedelta

from meta_harness.health import trend

NOW = datetime(2026, 12, 6, 12, tzinfo=UTC)


def _line(first: int, last: int) -> list[int]:
    return [first] * 4 + [5] * 20 + [last] * 4


def test_the_word_says_whether_it_rises_holds_or_falls() -> None:
    rising = trend.of(_line(1, 9), NOW, None)
    assert (rising["word"], rising["tone"], rising["rates"]) == (
        "Rising",
        "attention",
        "4 per day a week ago, 36 per day now",
    )
    assert trend.of(_line(3, 3), NOW, None)["word"] == "Steady"
    assert trend.of(_line(9, 1), NOW, None)["word"] == "Falling"
    # None per day becoming one per day is no change worth a word.
    small = trend.of([0] * 4 + [0, 1, 0, 0] * 6, NOW, None)
    assert (small["word"], small["rates"]) == ("Steady", "under 1 per day all week")
    assert trend.of(_line(3, 3), NOW, None)["rates"] == "about 18 per day all week"


def test_a_problem_first_seen_in_the_last_day_is_new_and_one_gone_quiet_says_so() -> None:
    """2026-12-06: one sighting in the last hour read "Steady about under 1/day all week"."""
    new = trend.of([0] * 27 + [1], NOW, None)
    assert (new["word"], new["tone"], new["rates"]) == ("New", "attention", "none before the last day")
    quiet = trend.of([0, 1] + [0] * 26, NOW, None)
    assert (quiet["word"], quiet["tone"], quiet["rates"]) == ("Quiet", "good", "none in the last day")


def test_a_fix_this_week_is_marked_and_says_whether_it_held() -> None:
    fixed = NOW - timedelta(days=3)
    held = trend.of([10] * 16 + [0] * 12, NOW, fixed)
    assert (held["word"], held["fix_at"], held["tone"]) == ("Falling since the fix", 16, "good")
    assert held["rates"] == "40 per day before, none since"
    back = trend.of([10] * 16 + [0] * 8 + [8] * 4, NOW, fixed)
    assert (back["word"], back["rates"]) == ("Back after the fix", "40 per day before, 32 per day now")
    # A fix from before the week is no mark.
    assert trend.of(_line(3, 3), NOW, NOW - timedelta(days=9))["fix_at"] is None


def test_a_problem_with_no_sightings_this_week_is_quiet() -> None:
    quiet = trend.of(None, NOW, None)
    assert (quiet["points"], quiet["word"], quiet["rates"]) == ([0] * 28, "Quiet", "none this week")
