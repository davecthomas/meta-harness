"""Money in a message a person reads is dollars and cents."""

from decimal import Decimal

from meta_harness.money import usd


def test_an_amount_reads_as_dollars_and_cents():
    assert usd("31.3457854") == "$31.35"
    assert usd(Decimal("30.0000")) == "$30.00"
    assert usd("0.8271") == "$0.83"
    assert usd(10) == "$10.00"
    assert usd("0.005") == "$0.01", "half a cent rounds up"
    assert usd("2512.5") == "$2,512.50", "an amount of $1,000 or more has its comma"


def test_one_model_calls_cost_reads_to_the_ten_thousandth():
    from meta_harness.money import usd_small

    assert usd_small("0.0034836") == "$0.0035"
    assert usd_small(None) == "$0.0000"
