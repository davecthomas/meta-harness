"""How an amount of money reads in a message a person sees: dollars and cents, written by display.py.

Spend is added up to the ten-thousandth of a dollar, and budgets are stored to four places. A reason shown
on a page said "$31.3457854 of its $30.0000 budget"; a person reads "$31.35 of its $30.00 budget". The names
here stay while their callers move to display.py.
"""

from typing import Any

from meta_harness import display


def usd(amount: Any) -> str:
    """The amount as dollars and cents, with its sign: "$1,234.56" (display.money)."""
    return display.money(amount)


def usd_small(amount: Any) -> str:
    """One model call's cost, to the ten-thousandth of a dollar that spend is added up to: "$0.0123"
    (display.money_small)."""
    return display.money_small(amount)
