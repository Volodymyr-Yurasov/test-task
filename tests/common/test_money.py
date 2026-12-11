from decimal import Decimal

import pytest

from hypothesis import given, strategies as st

from apps.common.money import CURRENCY, percent_of, round_cents


def test_round_cents_is_half_up():
    assert round_cents(Decimal("2.5")) == 3 and round_cents(Decimal("-2.5")) == -3
    assert percent_of(1050, Decimal("0.05")) == 53  # 52.5 -> 53


def test_currency_is_eur():
    assert CURRENCY == "EUR"


@given(st.integers(min_value=0, max_value=10**9))
def test_percent_of_full_rate_is_identity(cents):
    assert percent_of(cents, Decimal("1")) == cents


def test_percent_of_rejects_float_rate():
    with pytest.raises(TypeError):
        percent_of(1000, 0.05)
