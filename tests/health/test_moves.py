"""A card's buttons come best first, from the problem's facts and how Muxxy's fixes ended (health/moves.py)."""

from decimal import Decimal

from meta_harness.health import moves, rules

MOST = Decimal("110")


def _problem(**over) -> dict:
    base = {
        "priority": rules.HIGH,
        "counts": {"hour": 2, "day": 40, "week": 90},
        "regressed": {"count": 0},
        "goal_ended": None,
        "buttons": ["file_issue", "fix_it", "dismiss", "open_logs"],
    }
    return base | over


def _ranked(problem: dict, fixes: moves.Record = moves.Record()) -> dict:
    moves.rank(problem, fixes, MOST)
    return problem


def test_a_high_defect_is_fixed_first_and_the_card_says_why_and_what_a_fix_may_spend() -> None:
    card = _ranked(_problem(), moves.Record(held=7, tried=9))
    assert card["buttons"] == ["fix_it", "file_issue", "dismiss", "open_logs"]
    assert card["recommended"] == "fix_it"
    assert card["why_first"] == "It happened 40 times in the last day. Muxxy's fixes held 7 of 9 times."
    assert card["spends"] == {"fix_it": "up to $110"}


def test_a_normal_defect_that_went_quiet_is_dismissed_first() -> None:
    card = _ranked(_problem(priority=rules.NORMAL, counts={"hour": 0, "day": 0, "week": 3}))
    assert card["buttons"][0] == "dismiss" and card["recommended"] == "dismiss"
    assert card["why_first"] == "It has not happened in the last day."


def test_each_fix_that_did_not_hold_lowers_the_next_ones_place() -> None:
    quiet_now = {"priority": rules.NORMAL, "counts": {"hour": 0, "day": 4, "week": 30}}
    assert _ranked(_problem(**quiet_now))["buttons"][0] == "fix_it"
    twice = _ranked(_problem(**quiet_now, regressed={"count": 1}, goal_ended={"id": "g-1"}))
    assert twice["buttons"][0] == "dismiss"
    assert twice["why_first"] == "It happened 4 times in the last day. 2 of its fixes did not hold."
    # A high defect is still fixed first after one fix came back, and the card says so.
    back = _ranked(_problem(regressed={"count": 1}))
    assert back["buttons"][0] == "fix_it" and back["why_first"].endswith("Its last fix did not hold.")


def test_a_poor_record_of_fixes_lowers_a_fixs_chance_and_filing_alone_never_comes_before_fix_it() -> None:
    poor, good = moves.Record(held=0, tried=8), moves.Record(held=8, tried=8)
    assert moves.chances(_problem(), poor)["fix_it"] < moves.chances(_problem(), good)["fix_it"]
    for fixes in (poor, good, moves.Record()):
        order = _ranked(_problem(), fixes)["buttons"]
        assert order.index("fix_it") < order.index("file_issue")
    # A normal defect that still happens is let go ahead of a fix once Muxxy's fixes have rarely held.
    still = {"priority": rules.NORMAL, "counts": {"hour": 0, "day": 4, "week": 30}}
    assert _ranked(_problem(**still), poor)["buttons"][0] == "dismiss"
    assert _ranked(_problem(**still), good)["buttons"][0] == "fix_it"


def test_one_move_alone_needs_no_reason_and_reading_is_never_ranked() -> None:
    card = _ranked(_problem(buttons=["dismiss", "open_logs"]))
    assert card["buttons"] == ["dismiss", "open_logs"]
    assert (card["recommended"], card["why_first"], card["spends"]) == ("", "", {})
    assert "open_logs" not in moves.MOVES


def test_a_high_defect_quiet_today_says_why_a_fix_still_comes_first() -> None:
    card = _ranked(_problem(counts={"hour": 0, "day": 0, "week": 28}))
    assert card["recommended"] == "fix_it"
    assert card["why_first"].startswith("It is high priority: it happened 28 times in the last week.")
