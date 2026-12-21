# Created by Muxxy in run t-d2fb47b2f63e:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Sorting a list on the server, so a page of rows comes from the whole sorted list.

A sort in the browser orders only the rows it has read. A list route that takes a page names the sort it allows
as a table of names and the SQL each orders by, and `order_by` turns a name from a caller into an `ORDER BY`. A
row with nothing to sort by goes last in both directions, and rows that tie keep one order, so no row shows on two
pages. A sort whose value SQL cannot work out uses `by_value` on the ids in the tie order. This module names no
table and no feature.
"""

from collections.abc import Callable, Mapping
from typing import Any

# One SQL expression, or several that order one after another, all in the caller's direction.
Column = str | tuple[str, ...]


def order_by(table: Mapping[str, Column], name: str, descending: bool, tie: str) -> str:
    """The ORDER BY text (without the words) for `name`: its expressions in the direction asked, a null last in
    either direction, then `tie`, the order that settles rows with the same value. Raises ValueError for a name
    the table lacks; the route checks it first, so that is a mistake in the code.

    table: each allowed name with the SQL it orders by. The text is the code's own, never a caller's.
    """
    if name not in table:
        raise ValueError(f"no sort named {name}")
    column = table[name]
    expressions = (column,) if isinstance(column, str) else column
    way = "DESC" if descending else "ASC"
    return ", ".join([*(f"{expression} {way} NULLS LAST" for expression in expressions), tie])


def by_value(ids: list[str], value: Callable[[str], Any], descending: bool) -> list[str]:
    """`ids`, already in their tie order, sorted by `value(id)`. An id whose value is None goes last in either
    direction. Ids with the same value keep their tie order."""
    valued = [i for i in ids if value(i) is not None]
    blank = [i for i in ids if value(i) is None]
    # A stable sort, reversed or not, keeps the order of equal values.
    return sorted(valued, key=value, reverse=descending) + blank
