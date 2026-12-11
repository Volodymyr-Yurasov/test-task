from tests.payments.conftest import *  # noqa: F401,F403  (sales fixtures: venue, seated, ga_section, e, seats, ...)

from datetime import timedelta  # noqa: E402  (after the star import, which brings datetime.timezone)

import pytest  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.promos.models import PromoCode  # noqa: E402
from tests.payments.test_finalize import buy, pay


def paid(e, email, seat_ids=(), ga=(), promo=None):
    """A PAID order (via the PSP webhook path) and its paying Payment."""
    order, payment = buy(e, email, seat_ids, ga, promo)
    assert pay(payment) == "succeeded"
    order.refresh_from_db()
    payment.refresh_from_db()
    return order, payment


@pytest.fixture
def paid_order(e, seats):
    return paid(e, "one@x.io", [seats[0]])[0]


@pytest.fixture
def paid_order_2_items(e, seats):
    return paid(e, "two@x.io", seats[:2])[0]


@pytest.fixture
def paid_order_3_items_fixed_promo(e, seats, org):
    PromoCode.objects.create(organization=org, code="FIX10", amount_off_cents=1001, usage_limit=5,
                             valid_from=timezone.now() - timedelta(days=1))
    return paid(e, "three@x.io", seats[:3], promo="FIX10")[0]


@pytest.fixture
def eager_retries():
    """Celery eager mode re-runs a retried task inside `apply()` only when eager exceptions do not propagate
    (with propagation the first `Retry` escapes to the caller)."""
    from config.celery import app

    app.conf.task_eager_propagates = False
    yield
    app.conf.task_eager_propagates = True
