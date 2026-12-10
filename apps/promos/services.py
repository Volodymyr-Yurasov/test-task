"""Promo codes: validation, reservation at checkout, redemption at payment.

`used_count` changes ONLY in `redeem_promo` (usage is counted at payment). Checkout takes a reservation that
lives as long as the hold; it is what guarantees that a paid order can be redeemed, so the limit is never
exceeded. A reservation counts against capacity while it is ACTIVE, unexpired and its hold is not dead
(hold EXPIRED/RELEASED, or ACTIVE but past `expires_at`): the beat sweeper may lag, so we never rely on it.

Lock order: the PromoCode row is the LAST lock (after EventSeat and Hold rows). `release_promo` takes no promo
lock (a plain guarded UPDATE), so the beat sweeper cannot deadlock on promo rows.
"""
from datetime import timedelta

from django.db import transaction
from django.db.models import F, Q
from django.db.models.functions import Upper

from apps.sales.models import Hold

from .models import PromoCode, PromoReservation

NO_HOLD_RESERVATION_TTL = timedelta(minutes=10)  # orders without a hold and without expires_at


class PromoRejected(Exception):
    REASONS = ("not_found", "expired", "not_for_event", "below_minimum", "exhausted")

    def __init__(self, reason: str):
        assert reason in self.REASONS
        self.reason = reason
        super().__init__(reason)


def find_promo(org, code: str, *, lock: bool = False) -> PromoCode | None:
    qs = PromoCode.objects.for_org(org).annotate(code_upper=Upper("code")).filter(code_upper=code.strip().upper())
    if lock:
        qs = qs.select_for_update(of=("self",))
    return qs.first()


def _counting_reservations(promo_id: int, now):
    """Reservations that currently occupy a slot."""
    dead_hold = (Q(order__hold__status__in=[Hold.Status.EXPIRED, Hold.Status.RELEASED])
                 | Q(order__hold__status=Hold.Status.ACTIVE, order__hold__expires_at__lte=now))
    return (PromoReservation.objects.filter(promo_id=promo_id, status=PromoReservation.Status.ACTIVE,
                                            expires_at__gt=now).exclude(dead_hold))


def _taken(promo: PromoCode, now) -> int:
    return promo.used_count + _counting_reservations(promo.pk, now).count()


def reserve_promo(org, event, code: str, gross_cents: int, order, now) -> PromoCode:
    """Validate `code` for `event` and reserve one use for `order`. Raises PromoRejected(reason)."""
    if not (event.organization_id == org.id == order.organization_id):
        raise ValueError("org, event and order must belong to the same organization")
    with transaction.atomic():
        promo = find_promo(org, code, lock=True)
        if promo is None:
            raise PromoRejected("not_found")
        if now < promo.valid_from or (promo.valid_until is not None and now >= promo.valid_until):
            raise PromoRejected("expired")
        if promo.events.exists() and not promo.events.filter(pk=event.pk).exists():
            raise PromoRejected("not_for_event")
        if gross_cents < promo.min_order_cents:
            raise PromoRejected("below_minimum")
        if _taken(promo, now) >= promo.usage_limit:
            raise PromoRejected("exhausted")
        expiries = [t for t in (order.expires_at, order.hold.expires_at if order.hold_id else None) if t]
        expires_at = min(expiries) if expiries else now + NO_HOLD_RESERVATION_TTL
        PromoReservation.objects.create(promo=promo, order=order, expires_at=expires_at)
        return promo


def redeem_promo(order, now) -> bool:
    """Count the use at payment. True if redeemed (idempotent), False if the promo has no free slot."""
    with transaction.atomic():
        pk = PromoReservation.objects.filter(order=order).values_list("promo_id", flat=True).first()
        if pk is None:
            return False
        promo = PromoCode.objects.select_for_update().get(pk=pk)
        res = PromoReservation.objects.select_for_update().get(order=order)
        if res.status == PromoReservation.Status.REDEEMED:
            return True
        live = _counting_reservations(promo.pk, now).filter(pk=res.pk).exists()
        # A live reservation is counted in `_taken` already, so it is guaranteed a slot. Otherwise (expired or
        # released) it only redeems while capacity is still free without it.
        if promo.used_count >= promo.usage_limit or (not live and _taken(promo, now) >= promo.usage_limit):
            if res.status == PromoReservation.Status.ACTIVE:
                res.status = PromoReservation.Status.RELEASED
                res.save(update_fields=["status"])
            return False
        PromoCode.objects.filter(pk=promo.pk).update(used_count=F("used_count") + 1)
        res.status = PromoReservation.Status.REDEEMED
        res.save(update_fields=["status"])
        return True


def release_promos_for_holds(hold_ids) -> None:
    """Bulk ACTIVE -> RELEASED for every order of the given holds (one UPDATE)."""
    PromoReservation.objects.filter(order__hold_id__in=list(hold_ids), status=PromoReservation.Status.ACTIVE
                                    ).update(status=PromoReservation.Status.RELEASED)


def release_promo(order) -> None:
    """Give the reservation back (ACTIVE -> RELEASED). No-op for none/redeemed/already released."""
    PromoReservation.objects.filter(order=order, status=PromoReservation.Status.ACTIVE).update(
        status=PromoReservation.Status.RELEASED)
