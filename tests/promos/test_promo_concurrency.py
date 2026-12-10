"""MANDATORY: real threads, real Postgres row locks. Run with --count=5."""
import pytest

from apps.promos.models import PromoCode, PromoReservation
from apps.promos.services import PromoRejected, redeem_promo, reserve_promo
from tests.concurrency import run_concurrently
from tests.promos.conftest import NOW


@pytest.mark.django_db(transaction=True)
def test_limit_100_never_used_101_times_in_parallel(org, e, make_promo, make_order):
    promo = make_promo(usage_limit=100)
    orders = [make_order() for _ in range(101)]

    def reserve(o):
        def call():
            try:
                reserve_promo(org, e, "SAVE10", 10_000, o, NOW)
                return "ok"
            except PromoRejected as exc:
                return exc.reason
        return call

    results = run_concurrently([reserve(o) for o in orders])
    assert results.count("ok") == 100 and results.count("exhausted") == 1, results
    assert PromoReservation.objects.filter(promo=promo).count() == 100

    redeemed = run_concurrently([lambda o=o: redeem_promo(o, NOW) for o in orders])
    assert redeemed.count(True) == 100 and redeemed.count(False) == 1
    assert PromoCode.objects.get(pk=promo.pk).used_count == 100
    assert PromoReservation.objects.filter(status="redeemed").count() == 100


@pytest.mark.django_db(transaction=True)
def test_expired_redeem_races_fresh_reserve_never_exceeds_limit(org, e, make_promo, make_order, make_hold):
    from datetime import timedelta
    promo = make_promo(usage_limit=1)
    old = make_order()
    reserve_promo(org, e, "SAVE10", 100, old, NOW)
    later = old.promo_reservation.expires_at + timedelta(seconds=1)
    fresh = make_order()

    def reserve():
        try:
            reserve_promo(org, e, "SAVE10", 100, fresh, later)
            return redeem_promo(fresh, later)
        except PromoRejected:
            return "rejected"

    results = run_concurrently([lambda: redeem_promo(old, later), reserve])
    assert PromoCode.objects.get(pk=promo.pk).used_count <= 1
    assert results.count(True) == 1, results
