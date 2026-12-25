"""A budget hold's reason is written and read back by one module, so the amounts a page offers are the hold's."""

from decimal import Decimal

from meta_harness import budget_request


def test_a_hold_for_the_tasks_limit_reads_back_as_a_request_for_enough_for_the_run():
    why = budget_request.task_why(Decimal("0.40"), Decimal("3"))
    reason = budget_request.hold_reason("fix run 2", Decimal("1.6512"), why)
    assert reason == (
        "fix run 2 needs about $1.65, and the task has $0.40 left of its $3.00 spend limit. "
        "Raise the task's spend limit, or end the task"
    )

    assert budget_request.parse(reason) == {
        "for": "task",
        "what": "fix run 2",
        "needs_usd": "1.65",
        "left_usd": "0.40",
        "limit_usd": "3.00",
        # $1.25 short, asked for in whole dollars.
        "add_usd": "2",
        "to_usd": "5.00",
    }


def test_a_task_past_its_limit_asks_for_what_it_is_over_too_and_never_for_cents():
    over = budget_request.hold_reason("the review", Decimal("0.5"), budget_request.task_why(Decimal("-1.2"), 5))
    assert budget_request.parse(over)["add_usd"] == "2"
    close = budget_request.hold_reason("the review", Decimal("0.5"), budget_request.task_why(Decimal("0.45"), 5))
    assert budget_request.parse(close)["add_usd"] == "1"


def test_a_hold_for_the_goals_budget_names_the_goal_and_leaves_the_amount_to_its_resume():
    why = budget_request.goal_why("g-1", "9.5", "10", Decimal("0.3667"), 3)
    reason = budget_request.hold_reason("the first run", Decimal("0.1"), why)
    assert budget_request.for_goal(why) and "Raise the goal's budget, or end the task" in reason

    assert budget_request.parse(reason) == {
        "for": "goal",
        "what": "the first run",
        "needs_usd": "0.10",
        "goal_id": "g-1",
        "share_usd": "0.37",
        "running": 3,
    }


def test_a_run_needs_what_the_last_run_of_its_kind_cost():
    runs = [("standard", "6.00"), ("review", "0.40"), ("complex", Decimal("9.50")), ("fix", "2.00"), ("review", None)]
    assert budget_request.last_cost(runs, "task") == Decimal("9.50")
    assert budget_request.last_cost(runs, "fix") == Decimal(2)
    assert budget_request.last_cost(runs, "review") == Decimal(0) == budget_request.last_cost([], "task")


def test_any_other_reason_is_no_request():
    assert budget_request.parse(None) is None
    assert budget_request.parse("the budget was raised; carrying on with fix run 2") is None


def test_a_hold_that_names_what_the_run_is_for_reads_back():
    reason = budget_request.hold_reason(
        "a fix for what the security review found (fix run 3)",
        "1.65",
        "the task has $0.40 left of its $3.00 spend limit",
    )
    assert budget_request.parse(reason)["what"] == "a fix for what the security review found (fix run 3)"


def test_a_parallel_hold_says_what_the_goal_has_left_once_and_never_as_each_tasks_share():
    # 3 running tasks and $6 left after $4 held for the others' runs: the goal has $6, not $6 for each task.
    why = budget_request.goal_left_why("g-1", "20", "6", "4")
    reason = budget_request.hold_reason("a parallel run", Decimal("7"), why, parallel=True)
    assert reason == (
        "a parallel run needs about $7.00, and goal g-1 has $6.00 left of its $20.00 budget, after $4.00 held for "
        "its other tasks' runs. Raise the goal's budget, or end the task. " + budget_request.SHARES_GROW
    )
    assert "each" not in why and reason.count("$6.00") == 1

    assert budget_request.parse(reason) == {
        "for": "goal",
        "what": "a parallel run",
        "needs_usd": "7.00",
        "goal_id": "g-1",
        "goal_left_usd": "6.00",
    }
    nothing_held = budget_request.goal_left_why("g-1", "20", "6")
    assert nothing_held == "goal g-1 has $6.00 left of its $20.00 budget"
    held = budget_request.parse(budget_request.hold_reason("a parallel run", "7", nothing_held, parallel=True))
    assert held["goal_left_usd"] == "6.00"


def test_a_parallel_hold_written_before_its_own_sentence_still_reads_back_with_the_goals_amount_once():
    # A task held before the deploy keeps its reason: the goal's whole $6 written as each running task's share.
    old = (
        "a parallel run needs about $7.00, and goal g-1 has spent $10.00 of its $20.00 budget, which leaves $6.00 "
        "for each of its 3 running tasks. $4.00 is held for runs under way. Raise the goal's budget, or end the "
        "task. " + budget_request.SHARES_GROW
    )
    asked = budget_request.parse(old)
    assert asked == {
        "for": "goal",
        "what": "a parallel run",
        "needs_usd": "7.00",
        "goal_id": "g-1",
        "goal_left_usd": "6.00",
    }
    assert "share_usd" not in asked, "the goal's whole amount is never each task's share"


def test_which_budget_a_hold_asks_to_raise_is_read_from_its_reason():
    task_hold = budget_request.hold_reason("run 2", "3", budget_request.task_why("0.4", "3"))
    goal_hold = budget_request.hold_reason("run 2", "3", budget_request.goal_why("g-1", "9", "10", "0.5", 2))
    parallel = budget_request.hold_reason("a parallel run", "3", budget_request.goal_left_why("g-1", "10", "1"), True)
    assert budget_request.held_for(task_hold) == "task"
    assert budget_request.held_for(goal_hold) == "goal"
    assert budget_request.held_for(parallel) == "goal"
    # A reason no hold wrote names the goal's budget, which the Task Manager never raises or ends by itself.
    assert budget_request.held_for("held") == "goal"


def test_an_amount_of_a_thousand_dollars_or_more_is_written_with_its_comma_and_reads_back():
    why = budget_request.task_why(Decimal("-12.5"), Decimal("1200"))
    reason = budget_request.hold_reason("fix run 2", Decimal("1500"), why)
    assert "needs about $1,500.00, and the task has -$12.50 left of its $1,200.00 spend limit" in reason
    assert budget_request.parse(reason) == {
        "for": "task",
        "what": "fix run 2",
        "needs_usd": "1500.00",
        "left_usd": "-12.50",
        "limit_usd": "1200.00",
        "add_usd": "1513",
        "to_usd": "2713.00",
    }
    goal = budget_request.hold_reason("the first run", "2", budget_request.goal_left_why("g-1", "5000", "1234.5"))
    assert budget_request.parse(goal)["goal_left_usd"] == "1234.50"


def test_a_reason_written_before_amounts_had_commas_still_reads_back():
    reason = "fix run 2 needs about $1500.00, and the task has $-12.50 left of its $1200.00 spend limit. " + (
        "Raise the task's spend limit, or end the task"
    )
    assert budget_request.parse(reason)["left_usd"] == "-12.50"
    assert budget_request.parse(reason)["to_usd"] == "2713.00"


def test_a_hold_is_written_in_en_us_whatever_the_locale_so_it_always_reads_back(monkeypatch):
    from meta_harness import display

    monkeypatch.setattr(display, "settings", lambda: ("de-DE", "Europe/Berlin"))
    assert display.money(1500) == "1.500,00\xa0$"
    reason = budget_request.hold_reason("fix run 2", "1500", budget_request.task_why("0", "1200"))
    assert "needs about $1,500.00" in reason and budget_request.parse(reason)["needs_usd"] == "1500.00"
