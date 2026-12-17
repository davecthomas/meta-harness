"""A card's moves come in one fixed order, with the recommended one filled and a badge that agrees
(health/moves.py)."""

from meta_harness.health import moves, rules

ORDER = ["send", "file_issue", "dismiss", "open_logs"]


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
        "held": "",
        "buttons": ["file_issue", "dismiss", "open_logs"],
    }
    return base | over


def _held(**over) -> dict:
    """A filed problem that waits for a sysadmin, whose row offers Send to the self-healing goal."""
    return _problem(
        state=rules.FILED, issue_ref="PROJ-7", held="a sysadmin dismissed it before, so a sysadmin decides on its fix",
        buttons=["send", "dismiss", "open_logs"], **over,
    )  # fmt: skip


def _ranked(problem: dict, fixes: moves.Record = moves.Record()) -> dict:
    moves.rank(problem, fixes)
    return problem


def test_every_card_draws_the_same_moves_in_the_same_order_whatever_is_recommended() -> None:
    cases = [
        _problem(),
        _problem(priority=rules.NORMAL, counts={"hour": 0, "day": 1, "week": 1}),
        _held(),
        _held(regressed={"count": 1}, goal_ended={"id": "g-1"}),
        _problem(shared_work=True, kind_chosen=None),
    ]
    for card in cases:
        ranked = _ranked(card)
        assert ranked["buttons"] == [m for m in ORDER if m in card["buttons"]]
        assert ranked["recommended"] in ranked["buttons"], "every card that offers a move fills one"
    assert "fix_it" not in moves.MOVES, "no card offers Fix it: the Self-healing system goal fixes what is filed"


def test_a_high_defect_is_filed_for_the_self_healing_goal_and_its_badge_says_so() -> None:
    card = _ranked(_problem(), moves.Record(held=7, tried=9))
    assert (card["recommended"], card["standing"]) == ("file_issue", "Suggested for an issue")
    assert card["why_first"] == (
        "It happened 40 times in the last day. Its issue gets System health's label, so the goal that watches the "
        "label fixes it."
    )
    held = _ranked(_problem(held="a sysadmin dismissed it before, so a sysadmin decides on its fix"))
    assert held["why_first"].endswith("It waits for a sysadmin, so its issue gets no label.")


def test_a_high_defect_that_hit_several_tasks_is_fix_first() -> None:
    card = _ranked(_problem(tasks=["t-1", "t-2", "t-3", "t-4"]))
    assert (card["recommended"], card["standing"]) == ("file_issue", "Fix first")


def test_a_normal_defect_seen_seldom_is_watched_and_dismiss_is_filled() -> None:
    once = _ranked(_problem(priority=rules.NORMAL, counts={"hour": 1, "day": 1, "week": 1}))
    assert (once["recommended"], once["standing"]) == ("dismiss", "Watching")
    assert once["why_first"] == "It happened once in the last day, too seldom to start a fix."
    quiet = _ranked(_problem(priority=rules.NORMAL, counts={"hour": 0, "day": 0, "week": 3}))
    assert quiet["why_first"] == "It has not happened in the last day."
    # Four in a day is worth a fix.
    loud = _ranked(_problem(priority=rules.NORMAL, counts={"hour": 0, "day": 4, "week": 30}))
    assert (loud["recommended"], loud["standing"]) == ("file_issue", "Suggested for an issue")


def test_a_held_problem_is_sent_to_the_self_healing_goal_while_its_fixes_hold() -> None:
    card = _ranked(_held(), moves.Record(held=7, tried=9))
    assert (card["recommended"], card["standing"]) == ("send", "")
    assert card["why_first"] == "It happened 40 times in the last day. Muxxy's fixes held 7 of 9 times."
    once = _ranked(_held(regressed={"count": 1}))
    assert once["recommended"] == "send" and once["why_first"].endswith("Its last fix did not hold.")


def test_fixes_that_did_not_hold_leave_the_choice_to_a_sysadmin() -> None:
    twice = _ranked(_held(regressed={"count": 1}, goal_ended={"id": "g-1"}))
    assert twice["recommended"] == "dismiss"
    assert twice["why_first"] == (
        "It happened 40 times in the last day. 2 of Muxxy's fixes of it did not hold, so a sysadmin decides on its fix."
    )
    # A deployment whose fixes rarely hold leaves a normal defect to a sysadmin; a high one is still sent.
    poor = moves.Record(held=0, tried=8)
    still = {"priority": rules.NORMAL, "counts": {"hour": 0, "day": 4, "week": 30}}
    normal = _ranked(_held(**still), poor)
    assert normal["recommended"] == "dismiss" and normal["why_first"].endswith(
        "Muxxy's fixes held 0 of 8 times, so a sysadmin decides on its fix."
    )
    assert _ranked(_held(), poor)["recommended"] == "send"


def test_a_pattern_is_filed_for_a_person() -> None:
    card = _ranked(_problem(shared_work=True, kind_chosen=None))
    assert (card["recommended"], card["standing"]) == ("file_issue", "Suggested for an issue")
    assert card["why_first"].endswith("Many tasks ended this way, so it needs a person to fix it.")


def test_one_move_alone_is_filled_without_a_reason_and_reading_is_never_a_move() -> None:
    card = _ranked(_problem(state=rules.FILED, buttons=["dismiss", "open_logs"]))
    assert card["buttons"] == ["dismiss", "open_logs"]
    assert (card["recommended"], card["why_first"], card["standing"]) == ("dismiss", "", "")
    assert "open_logs" not in moves.MOVES


def test_a_high_defect_quiet_today_says_why_a_fix_still_comes_first() -> None:
    card = _ranked(_problem(counts={"hour": 0, "day": 0, "week": 28}))
    assert card["recommended"] == "file_issue"
    assert card["why_first"].startswith("It is high priority: it happened 28 times in the last week.")


def test_counts_read_as_people_say_them() -> None:
    assert [moves.times(n) for n in (1, 2, 3)] == ["once", "twice", "3 times"]
