"""Pricing service: a pure function, exact to the cent. Integer cents + Decimal, never float.

Order of operations (per ticket line):
  discount -> net = unit - discount -> fee = max(5% of net, 1.00) -> VAT on net and on fee -> total.
Rounding is ROUND_HALF_UP per line (never on the order total), so order total == sum of line totals.
"""
from dataclasses import dataclass
from decimal import Decimal

from apps.common.money import percent_of, round_cents

FEE_RATE = Decimal("0.05")
FEE_MIN_CENTS = 100
VAT_RATE = Decimal("0.21")


@dataclass(frozen=True)
class PromoTerms:
    percent_off: Decimal | None = None
    amount_off_cents: int | None = None

    def __post_init__(self):
        if (self.percent_off is None) == (self.amount_off_cents is None):
            raise ValueError("exactly one of percent_off / amount_off_cents must be set")
        if self.percent_off is not None:
            if not isinstance(self.percent_off, Decimal) or not self.percent_off.is_finite():
                raise ValueError("percent_off must be a finite Decimal")
            if not (Decimal(0) <= self.percent_off <= Decimal(100)):
                raise ValueError("percent_off must be between 0 and 100")
        if self.amount_off_cents is not None:
            if isinstance(self.amount_off_cents, bool) or not isinstance(self.amount_off_cents, int):
                raise ValueError("amount_off_cents must be an int")
            if self.amount_off_cents < 0:
                raise ValueError("amount_off_cents must not be negative")


@dataclass(frozen=True)
class PricedLine:
    unit_price_cents: int
    discount_cents: int
    net_cents: int
    fee_cents: int
    vat_ticket_cents: int
    vat_fee_cents: int
    total_cents: int


@dataclass(frozen=True)
class PricedOrder:
    lines: tuple[PricedLine, ...]

    def _sum(self, attr: str) -> int:
        return sum(getattr(line, attr) for line in self.lines)

    @property
    def gross_cents(self) -> int:
        return self._sum("unit_price_cents")

    @property
    def discount_cents(self) -> int:
        return self._sum("discount_cents")

    @property
    def net_cents(self) -> int:
        return self._sum("net_cents")

    @property
    def fee_cents(self) -> int:
        return self._sum("fee_cents")

    @property
    def vat_ticket_cents(self) -> int:
        return self._sum("vat_ticket_cents")

    @property
    def vat_fee_cents(self) -> int:
        return self._sum("vat_fee_cents")

    @property
    def total_cents(self) -> int:
        return self._sum("total_cents")


def _split_fixed(amount_off: int, unit_prices: list[int]) -> list[int]:
    """Largest-remainder split of min(amount_off, sum) in proportion to unit price.

    Integer arithmetic only; ties on the fractional part go to the lower index.
    """
    gross = sum(unit_prices)
    total = min(amount_off, gross)
    if total == 0 or gross == 0:
        return [0] * len(unit_prices)
    shares = [total * u // gross for u in unit_prices]
    remainders = [total * u % gross for u in unit_prices]
    leftover = total - sum(shares)
    order = sorted(range(len(unit_prices)), key=lambda i: (-remainders[i], i))
    for i in order[:leftover]:
        shares[i] += 1
    return shares


def price_order(unit_prices: list[int], promo: PromoTerms | None) -> PricedOrder:
    if not unit_prices:
        raise ValueError("unit_prices must not be empty")
    for u in unit_prices:
        if isinstance(u, bool) or not isinstance(u, int):
            raise ValueError("unit prices must be integer cents")
        if u < 0:
            raise ValueError("unit prices must not be negative")

    if promo is None:
        discounts = [0] * len(unit_prices)
    elif promo.percent_off is not None:
        discounts = [round_cents(Decimal(u) * promo.percent_off / 100) for u in unit_prices]
    else:
        discounts = _split_fixed(promo.amount_off_cents, unit_prices)

    lines = []
    for unit, discount in zip(unit_prices, discounts):
        net = unit - discount
        fee = max(percent_of(net, FEE_RATE), FEE_MIN_CENTS)
        vat_ticket = percent_of(net, VAT_RATE)
        vat_fee = percent_of(fee, VAT_RATE)
        lines.append(PricedLine(unit, discount, net, fee, vat_ticket, vat_fee, net + fee + vat_ticket + vat_fee))
    return PricedOrder(tuple(lines))
