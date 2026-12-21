# Created by Muxxy in run t-d2fb47b2f63e:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A sort a list route offers, from a table of names (sorting.py)."""

import pytest

from meta_harness import shown, sorting

TABLE = {"name": "lower(name)", "kind": ("rank", "kind")}
TIE = "changed DESC NULLS LAST, id"


def test_a_name_becomes_an_order_by_with_blanks_last_and_the_tie_order():
    assert sorting.order_by(TABLE, "name", False, TIE) == "lower(name) ASC NULLS LAST, changed DESC NULLS LAST, id"
    assert sorting.order_by(TABLE, "name", True, TIE) == "lower(name) DESC NULLS LAST, changed DESC NULLS LAST, id"


def test_a_name_with_several_expressions_orders_by_each_in_the_direction_asked():
    assert sorting.order_by(TABLE, "kind", True, TIE).startswith("rank DESC NULLS LAST, kind DESC NULLS LAST, ")


def test_a_name_the_table_lacks_is_refused():
    with pytest.raises(ValueError, match="no sort named size"):
        sorting.order_by(TABLE, "size", False, TIE)


@pytest.mark.parametrize("descending", [False, True])
def test_by_value_puts_a_blank_last_and_keeps_the_tie_order_of_equal_values(descending):
    values = {"a": 5, "b": 1, "c": None, "d": 5}
    # a and d tie: they stay in the order given.
    ordered = sorting.by_value(["a", "b", "c", "d"], values.get, descending)
    assert ordered == (["b", "a", "d", "c"] if not descending else ["a", "d", "b", "c"])
    assert ordered[-1] == "c"


def test_a_stage_has_its_place_in_stages_in_sql():
    sql = shown.stage_place_sql("t")
    for place, name in enumerate(shown.STAGES):
        assert f"WHEN {shown.stage_sql([name], 't')} THEN {place}" in sql


def test_the_goal_list_sorts_are_names_the_table_turns_into_an_order_by():
    from meta_harness.planner import store

    for name in store.GOAL_SORTS:
        text = sorting.order_by(store.GOAL_SORTS, name, True, "created_at DESC, id")
        assert text.endswith(", created_at DESC, id") and " DESC NULLS LAST" in text
