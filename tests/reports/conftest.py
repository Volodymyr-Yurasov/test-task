import itertools

import pytest

from apps.refunds.models import Refund, RefundItem
from apps.sales.models import Order, OrderItem
from apps.tenancy.models import Role
from tests.factories import EventFactory, MembershipFactory, SectionFactory, UserFactory

_seq = itertools.count(1)

# a hand-picked line: net + vat_ticket + fee + vat_fee == total
LINE = dict(unit_price_cents=10000, discount_cents=1000, net_cents=9000, vat_ticket_cents=900,
            fee_cents=500, vat_fee_cents=100, total_cents=10500)
LINE_B = dict(unit_price_cents=5000, discount_cents=0, net_cents=5000, vat_ticket_cents=500,
              fee_cents=250, vat_fee_cents=50, total_cents=5800)


def make_order(event, section, n_items=1, line=LINE, *, status=Order.Status.PAID, item_status=OrderItem.Status.SOLD,
               channel=Order.Channel.ONLINE):
    """An order with `n_items` identical lines (order totals = sum of lines), built straight through the ORM."""
    order = Order.objects.create(
        organization=event.organization, event=event, number=f"TH-{next(_seq):08d}", buyer_email="b@x.io",
        status=status, channel=channel,
        payment_method=Order.PaymentMethod.CASH if channel == Order.Channel.BOX_OFFICE else Order.PaymentMethod.CARD,
        gross_cents=line["unit_price_cents"] * n_items, discount_cents=line["discount_cents"] * n_items,
        net_cents=line["net_cents"] * n_items, fee_cents=line["fee_cents"] * n_items,
        vat_ticket_cents=line["vat_ticket_cents"] * n_items, vat_fee_cents=line["vat_fee_cents"] * n_items,
        total_cents=line["total_cents"] * n_items)
    items = [OrderItem.objects.create(organization=event.organization, order=order, section=section,
                                      status=item_status, **line) for _ in range(n_items)]
    return order, items


def refund_items(order, items, *, reason=Refund.Reason.CUSTOMER, status=Refund.Status.SUCCEEDED, include_fee=False,
                 rejected=False):
    """A Refund over `items` (their OrderItem rows become REFUNDED), amounts as `refund_items` would compute."""
    net = sum(i.net_cents for i in items)
    vat = sum(i.vat_ticket_cents for i in items)
    fee = sum(i.fee_cents for i in items) if include_fee else 0
    vat_fee = sum(i.vat_fee_cents for i in items) if include_fee else 0
    refund = Refund.objects.create(
        organization=order.organization, order=order, payment=None, amount_cents=net + vat + fee + vat_fee,
        net_cents=net, vat_ticket_cents=vat, fee_cents=fee, vat_fee_cents=vat_fee, include_fee=include_fee,
        reason=reason, status=status, rejected=rejected, idempotency_key=f"t-{next(_seq)}")
    for item in items:
        RefundItem.objects.create(organization=order.organization, refund=refund, order_item=item)
        OrderItem.objects.filter(pk=item.pk).update(status=OrderItem.Status.REFUNDED)
    return refund


@pytest.fixture
def event(org):
    return EventFactory(organization=org, venue__organization=org)


@pytest.fixture
def section_a(event):
    return SectionFactory(venue=event.venue, organization=event.organization, name="A")


@pytest.fixture
def section_b(event):
    return SectionFactory(venue=event.venue, organization=event.organization, name="B")


def _client(api, org, role):
    user = UserFactory()
    MembershipFactory(user=user, organization=org, role=role)
    return api(user, org=org)


@pytest.fixture
def api_analyst(api, org):
    return _client(api, org, Role.ANALYST)


@pytest.fixture
def api_manager(api, org):
    return _client(api, org, Role.MANAGER)


@pytest.fixture
def api_box_office(api, org):
    return _client(api, org, Role.BOX_OFFICE)
