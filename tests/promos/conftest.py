from datetime import datetime, timedelta, timezone

import pytest

from apps.promos.models import PromoCode
from apps.sales.holds import create_hold
from apps.sales.models import Order
from tests.sales.conftest import *  # noqa: F401,F403  (venue, seated, e, seats, ...)

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def make_promo(org):
    def make(**kw):
        defaults = dict(organization=org, code="SAVE10", percent_off="10", usage_limit=5,
                        valid_from=NOW - timedelta(days=1))
        defaults.update(kw)
        return PromoCode.objects.create(**defaults)
    return make


@pytest.fixture
def make_order(org, e):
    counter = iter(range(1, 10_000))

    def make(hold=None, **kw):
        n = next(counter)
        return Order.objects.create(organization=org, event=e, number=f"TH-{n:08d}", buyer_email=f"b{n}@x.io",
                                    hold=hold, expires_at=hold.expires_at if hold else None, **kw)
    return make


@pytest.fixture
def make_hold(e, seats):
    counter = iter(range(0, 100))

    def make(now=NOW):
        i = next(counter)
        return create_hold(e.id, f"h{i}@x.io", [seats[i]], [], now=now)
    return make
