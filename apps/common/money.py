"""Money helpers. Amounts are integer cents; calculations use Decimal, never float."""
from decimal import ROUND_HALF_UP, Decimal

CURRENCY = "EUR"


def round_cents(value: Decimal) -> int:
    return int(Decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def percent_of(cents: int, rate: Decimal) -> int:
    """`rate` is a fraction (Decimal("0.05") == 5%)."""
    if isinstance(rate, float):
        raise TypeError("rate must be a Decimal (or int/str), never a float")
    return round_cents(Decimal(cents) * Decimal(rate))
