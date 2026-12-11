import pytest

from apps.refunds.models import Refund
from apps.reports.sales import sales_report
from apps.sales.models import Order, OrderItem
from tests.factories import EventFactory, MembershipFactory, SectionFactory, UserFactory
from tests.reports.conftest import LINE, LINE_B, make_order, refund_items

URL = "/api/reports/events/{}/sales/"
ZERO = dict(tickets_sold=0, gross_cents=0, discount_cents=0, net_cents=0, fee_cents=0, vat_ticket_cents=0,
            vat_fee_cents=0, refunded_cents=0)


def by_name(report):
    return {s["name"]: s for s in report["sections"]}


def test_numbers_match_hand_computed_fixture(api_analyst, event, section_a, section_b):
    o1, items1 = make_order(event, section_a, 2)
    make_order(event, section_b, 1, LINE_B)
    refund_items(o1, items1[:1])  # customer refund of one line, fee kept: 9000 + 900
    r = api_analyst.get(URL.format(event.id))
    assert r.status_code == 200
    body = r.json()
    assert body["event"]["id"] == event.id and body["event"]["name"] == event.name
    a, b = by_name(body)["A"], by_name(body)["B"]
    assert a == {"section_id": section_a.id, "name": "A", "tickets_sold": 2, "gross_cents": 20000,
                 "discount_cents": 2000, "net_cents": 18000, "fee_cents": 1000, "vat_ticket_cents": 1800,
                 "vat_fee_cents": 200, "refunded_cents": 9900}
    assert b == {"section_id": section_b.id, "name": "B", "tickets_sold": 1, "gross_cents": 5000,
                 "discount_cents": 0, "net_cents": 5000, "fee_cents": 250, "vat_ticket_cents": 500,
                 "vat_fee_cents": 50, "refunded_cents": 0}
    assert body["totals"] == {"tickets_sold": 3, "gross_cents": 25000, "discount_cents": 2000, "net_cents": 23000,
                              "fee_cents": 1250, "vat_ticket_cents": 2300, "vat_fee_cents": 250,
                              "refunded_cents": 9900,
                              "revenue_gross_cents": 21000 + 5800 - 9900,  # totals incl. fee and VAT, minus refunds
                              "revenue_net_cents": 23000 - 9000}


def test_query_budget(api_analyst, event, section_a, django_assert_max_num_queries):
    for _ in range(50):
        make_order(event, section_a, 1)
    with django_assert_max_num_queries(4):
        r1 = api_analyst.get(URL.format(event.id))
    for _ in range(100):
        make_order(event, section_a, 2)
    with django_assert_max_num_queries(4):
        r2 = api_analyst.get(URL.format(event.id))
    assert r2.json()["totals"]["tickets_sold"] > r1.json()["totals"]["tickets_sold"]


def test_only_sold_and_refunded_items_count(event, section_a):
    make_order(event, section_a, 1, status=Order.Status.PENDING_PAYMENT, item_status=OrderItem.Status.PENDING)
    make_order(event, section_a, 1, status=Order.Status.CANCELLED, item_status=OrderItem.Status.VOID)
    make_order(event, section_a, 1)
    totals = sales_report(event)["totals"]
    assert totals["tickets_sold"] == 1 and totals["revenue_gross_cents"] == LINE["total_cents"]


def test_section_without_sales_is_not_listed_and_empty_event_is_zero(event, section_a):
    report = sales_report(event)
    assert report["sections"] == []
    assert report["totals"] == {**ZERO, "revenue_gross_cents": 0, "revenue_net_cents": 0}


@pytest.mark.parametrize("reason, reduces", [
    (Refund.Reason.CUSTOMER, True),
    (Refund.Reason.EVENT_CANCELLED, True),
    (Refund.Reason.DUPLICATE_CHARGE, False),
    (Refund.Reason.LATE_PAYMENT, False),
])
def test_refunds_by_reason(event, section_a, reason, reduces):
    order, items = make_order(event, section_a, 1)
    refund_items(order, items, reason=reason, include_fee=True)
    totals = sales_report(event)["totals"]
    assert totals["refunded_cents"] == (LINE["total_cents"] if reduces else 0)
    assert totals["revenue_gross_cents"] == (0 if reduces else LINE["total_cents"])
    assert totals["revenue_net_cents"] == (0 if reduces else LINE["net_cents"])


@pytest.mark.parametrize("status, rejected, reduces", [
    (Refund.Status.SUCCEEDED, False, True),
    (Refund.Status.PENDING, False, True),       # committed: items are already refunded, the PSP call is in flight
    (Refund.Status.FAILED, False, True),        # money may have moved / is still owed
    (Refund.Status.FAILED, True, False),        # PSP said no: nothing moved
])
def test_refunds_by_status(event, section_a, status, rejected, reduces):
    order, items = make_order(event, section_a, 1)
    refund_items(order, items, status=status, rejected=rejected)
    assert sales_report(event)["totals"]["refunded_cents"] == (9900 if reduces else 0)


def test_box_office_orders_and_offline_refunds_count(event, section_a):
    order, items = make_order(event, section_a, 2, channel=Order.Channel.BOX_OFFICE)
    refund_items(order, items[:1], include_fee=True)  # payment=None
    totals = sales_report(event)["totals"]
    assert totals["tickets_sold"] == 2
    assert totals["revenue_gross_cents"] == 2 * LINE["total_cents"] - LINE["total_cents"]


def test_refund_with_fee_counts_fee(event, section_a):
    order, items = make_order(event, section_a, 1)
    refund_items(order, items, reason=Refund.Reason.EVENT_CANCELLED, include_fee=True)
    assert sales_report(event)["sections"][0]["refunded_cents"] == LINE["total_cents"]


def test_other_events_and_orgs_are_excluded(org, other_org, event, section_a):
    other_event = EventFactory(organization=org, venue=event.venue)
    make_order(other_event, section_a, 3)
    make_order(event, section_a, 1)
    assert sales_report(event)["totals"]["tickets_sold"] == 1


def test_roles_and_tenancy(api, api_analyst, api_manager, api_box_office, org, other_org, event, section_a):
    make_order(event, section_a, 1)
    assert api_analyst.get(URL.format(event.id)).status_code == 200
    assert api_manager.get(URL.format(event.id)).status_code == 200
    assert api_box_office.get(URL.format(event.id)).status_code == 403
    outsider = UserFactory()
    MembershipFactory(user=outsider, organization=other_org)
    assert api(outsider, org=other_org).get(URL.format(event.id)).status_code == 404  # foreign event
    assert api_analyst.get(URL.format(999999)).status_code == 404
    assert api(UserFactory(), org=org).get(URL.format(event.id)).status_code == 404   # not a member
    assert api().get(URL.format(event.id)).status_code == 401
