from dataclasses import astuple
from decimal import Decimal

import pytest
from hypothesis import given, strategies as st

from apps.sales.pricing import PromoTerms, price_order


def promo_strategy():
    percent = st.decimals(min_value=0, max_value=100, places=2).map(lambda p: PromoTerms(p, None))
    fixed = st.integers(0, 3_000_000).map(lambda a: PromoTerms(None, a))
    return st.one_of(st.none(), percent, fixed)


def test_no_promo_single_ticket():
    l = price_order([2000], None).lines[0]
    assert (l.discount_cents, l.net_cents, l.fee_cents, l.vat_ticket_cents, l.vat_fee_cents, l.total_cents) == (0, 2000, 100, 420, 21, 2541)


def test_fee_is_5_percent_above_minimum():
    assert price_order([5000], None).lines[0].fee_cents == 250


def test_percent_discount_rounds_half_up_per_line():
    o = price_order([1050, 1050], PromoTerms(Decimal("10"), None))
    assert [l.discount_cents for l in o.lines] == [105, 105]


def test_percent_discount_half_cent_rounds_up():
    o = price_order([1005], PromoTerms(Decimal("10"), None))  # 100.5 -> 101
    assert o.lines[0].discount_cents == 101


def test_fixed_discount_split_sums_exactly():
    o = price_order([1000, 1000, 1000], PromoTerms(None, 1000))
    assert [l.discount_cents for l in o.lines] == [334, 333, 333] and o.discount_cents == 1000


def test_fixed_discount_larger_than_order_floors_at_zero():
    o = price_order([500], PromoTerms(None, 10_000))
    assert o.net_cents == 0 and o.fee_cents == 100 and o.total_cents == 121


def test_fixed_discount_proportional_to_unit_price():
    o = price_order([3000, 1000], PromoTerms(None, 401))  # 300.75 / 100.25 -> 301 / 100
    assert [l.discount_cents for l in o.lines] == [301, 100]


def test_order_properties_sum_lines():
    o = price_order([2000, 5000], None)
    assert o.gross_cents == 7000 and o.fee_cents == 350
    assert o.total_cents == sum(l.total_cents for l in o.lines) == 2541 + 6353


@pytest.mark.parametrize(
    "prices, promo",
    [
        ([], None),
        ([-1], None),
        ([1000, -5], None),
        ([1000], (Decimal("-0.01"), None)),
        ([1000], (Decimal("100.01"), None)),
        ([1000], (None, -1)),
        ([1000], (None, None)),
        ([1000], (Decimal("10"), 100)),
        ([1000], (Decimal("NaN"), None)),
        ([1000], (Decimal("Infinity"), None)),
        ([1000], (10, None)),
        ([1000], (10.5, None)),
        ([1000], (None, 10.0)),
        ([1000], (None, True)),
    ],
)
def test_invalid_input_raises_value_error(prices, promo):
    with pytest.raises(ValueError):
        price_order(prices, PromoTerms(*promo) if promo else None)


def test_hundred_percent_discount_allowed():
    o = price_order([1000], PromoTerms(Decimal("100"), None))
    assert o.net_cents == 0 and o.discount_cents == 1000


@given(st.lists(st.integers(1, 500_000), min_size=1, max_size=8), promo_strategy())
def test_order_total_equals_sum_of_lines_and_no_floats(prices, promo):
    o = price_order(prices, promo)
    assert o.total_cents == sum(l.total_cents for l in o.lines)
    assert all(type(v) is int for l in o.lines for v in astuple(l))
    assert all(l.net_cents >= 0 for l in o.lines)
    assert all(l.net_cents == l.unit_price_cents - l.discount_cents for l in o.lines)
    assert sum(l.discount_cents for l in o.lines) == o.discount_cents
    if promo is not None and promo.amount_off_cents is not None:
        assert o.discount_cents == min(promo.amount_off_cents, sum(prices))


def test_fixed_discount_remainder_ties_go_to_lower_index():
    # D=2 over [1,2,3]: exact shares 1/3, 2/3, 1 -> floors 0,0,1; remainders 2,4,0 (of 6) -> leftover 1 goes to the
    # largest remainder (index 1), not to the first line.
    o = price_order([1, 2, 3], PromoTerms(None, 2))
    assert [l.discount_cents for l in o.lines] == [0, 1, 1]
    # a real tie: D=1 over [1, 1] -> remainders equal -> the lower index wins
    assert [l.discount_cents for l in price_order([1, 1], PromoTerms(None, 1)).lines] == [1, 0]
