"""A card's moves come in one fixed order, with the recommended one filled and a badge that agrees
(health/moves.py)."""

from meta_harness.health import moves, rules

ORDER = ["fix_it", "file_issue", "dismiss", "open_logs"]


def _problem(**over) -> dict:
    base = {
        "state": rules.SUGGESTED,
        "kind": rules.DEFECT,
        "priority": rules.HIGH,
        "counts": {"hour": 2, "day": 40, "week": 90},
        "tasks": ["t-1"],
        "regressed": {"count": 0},
        "goal_ended": None,
        "issue_ref": None,
        "buttons": ["file_issue", "fix_it", "dismiss", "open_logs"],
    }
    return base | over


def _ranked(problem: dict, fixes: moves.Record = moves.Record()) -> dict:
    moves.rank(problem, fixes)
    return problem


def test_every_card_draws_the_same_moves_in_the_same_order_whatever_is_recommended() -> None:
    cases = [
        _problem(),
        _problem(priority=rules.NORMAL, counts={"hour": 0, "day": 1, "week": 1}),
        _problem(regressed={"count": 1}, goal_ended={"id": "g-1"}),
        _problem(shared_work=True, kind_chosen=None, buttons=["file_issue", "dismiss", "open_logs"]),
    ]
    for card in cases:
        ranked = _ranked(card)
        assert ranked["buttons"] == [m for m in ORDER if m in card["buttons"]]
        assert ranked["recommended"] in ranked["buttons"], "every card that offers a move fills one"
        assert ranked["fix_label"] == "File and fix it"


def test_a_served_problem_that_is_filed_has_the_fix_label_fix_it() -> None:
    served = _problem(state=rules.FILED, issue={"ref": "PROJ-7", "url": ""}, buttons=["fix_it", "dismiss", "open_logs"])
    del served["issue_ref"]
    assert _ranked(served)["fix_label"] == "Fix it"


def test_a_high_defect_is_fixed_and_its_badge_says_so() -> None:
    card = _ranked(_problem(), moves.Record(held=7, tried=9))
    assert (card["recommended"], card["standing"]) == ("fix_it", "Suggested for a fix")
    assert card["why_first"] == "It happened 40 times in the last day. Muxxy's fixes held 7 of 9 times."
    assert "spends" not in card, "what a fix may spend is a setting, shown where it is set"


def test_a_high_defect_that_hit_several_tasks_is_fix_first() -> None:
    card = _ranked(_problem(tasks=["t-1", "t-2", "t-3", "t-4"]))
    assert (card["recommended"], card["standing"]) == ("fix_it", "Fix first")
    assert card["why_first"].startswith("It happened 40 times in the last day. It hit 4 tasks this week.")


def test_a_normal_defect_seen_seldom_is_watched_and_dismiss_is_filled() -> None:
    once = _ranked(_problem(priority=rules.NORMAL, counts={"hour": 1, "day": 1, "week": 1}))
    assert (once["recommended"], once["standing"]) == ("dismiss", "Watching")
    assert once["why_first"] == "It happened once in the last day, too seldom to start a fix."
    quiet = _ranked(_problem(priority=rules.NORMAL, counts={"hour": 0, "day": 0, "week": 3}))
    assert quiet["why_first"] == "It has not happened in the last day."
    # Four in a day is worth a fix.
    loud = _ranked(_problem(priority=rules.NORMAL, counts={"hour": 0, "day": 4, "week": 30}))
    assert (loud["recommended"], loud["standing"]) == ("fix_it", "Suggested for a fix")


def test_fixes_that_did_not_hold_send_it_to_a_person() -> None:
    twice = _ranked(_problem(regressed={"count": 1}, goal_ended={"id": "g-1"}))
    assert (twice["recommended"], twice["standing"]) == ("file_issue", "Suggested for an issue")
    assert twice["why_first"].endswith("2 of Muxxy's fixes of it did not hold, so a person fixes it.")
    once = _ranked(_problem(regressed={"count": 1}))
    assert once["recommended"] == "fix_it" and once["why_first"].endswith("Its last fix did not hold.")
    # A deployment whose fixes rarely hold files a normal defect for a person; a high one is still fixed.
    poor = moves.Record(held=0, tried=8)
    still = {"priority": rules.NORMAL, "counts": {"hour": 0, "day": 4, "week": 30}}
    assert _ranked(_problem(**still), poor)["recommended"] == "file_issue"
    assert _ranked(_problem(), poor)["recommended"] == "fix_it"


def test_a_pattern_is_filed_for_a_person() -> None:
    card = _ranked(_problem(shared_work=True, kind_chosen=None, buttons=["file_issue", "dismiss", "open_logs"]))
    assert (card["recommended"], card["standing"]) == ("file_issue", "Suggested for an issue")
    assert card["why_first"].endswith("Many tasks ended this way, so it needs a person to fix it.")


def test_one_move_alone_is_filled_without_a_reason_and_reading_is_never_a_move() -> None:
    card = _ranked(_problem(state=rules.FILED, buttons=["dismiss", "open_logs"]))
    assert card["buttons"] == ["dismiss", "open_logs"]
    assert (card["recommended"], card["why_first"], card["standing"]) == ("dismiss", "", "")
    assert "open_logs" not in moves.MOVES


def test_a_high_defect_quiet_today_says_why_a_fix_still_comes_first() -> None:
    card = _ranked(_problem(counts={"hour": 0, "day": 0, "week": 28}))
    assert card["recommended"] == "fix_it"
    assert card["why_first"].startswith("It is high priority: it happened 28 times in the last week.")


def test_counts_read_as_people_say_them() -> None:
    assert [moves.times(n) for n in (1, 2, 3)] == ["once", "twice", "3 times"]


def test_a_problem_muxxy_fixes_on_its_own_fills_no_button_and_keeps_its_badge() -> None:
    card = _ranked(_problem(auto_start={"state": "starts", "why": ""}))
    assert (card["recommended"], card["why_first"]) == ("", "")
    assert card["standing"] == "Suggested for a fix"
    held = _ranked(_problem(auto_start={"state": "held", "why": "a sysadmin dismissed it before"}))
    assert held["recommended"] == "fix_it", "one Muxxy will not start on its own still asks for Fix it"
