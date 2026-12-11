import io

import pytest
from django.core.management import call_command
from django.db.models import Count

from apps.catalog.models import Event, Seat
from apps.inventory.models import EventSeat, EventSection
from apps.sales.models import Order, OrderItem

from apps.tenancy.models import Membership, Organization, Role


def run(name, *args, **kw):
    out = io.StringIO()
    call_command(name, *args, stdout=out, **kw)
    return out.getvalue()


@pytest.mark.django_db(transaction=True)
def test_seed_small():
    run("seed", orders=200)
    orgs = Organization.objects.filter(slug__startswith="seed-")
    assert orgs.count() == 2
    for org in orgs:
        assert set(Membership.objects.filter(organization=org).values_list("role", flat=True)) == set(Role.values)
    alpha = Organization.objects.get(slug="seed-alpha")
    assert Seat.objects.filter(organization=alpha).count() == 5000
    assert Order.objects.filter(organization=alpha).count() == 200
    assert Event.objects.filter(organization=alpha).count() == 3
    assert len(set(Order.objects.values_list("status", flat=True))) >= 4  # mixed statuses
    # inventory is consistent with the sold items
    sold_seats = OrderItem.objects.filter(status="sold", event_seat__isnull=False).count()
    assert EventSeat.objects.filter(status="sold").count() == sold_seats
    assert not OrderItem.objects.filter(status="sold").values("event_seat").exclude(
        event_seat=None).annotate(c=Count("id")).filter(c__gt=1).exists()
    # the audit command agrees
    assert "double_sales=0" in run("check_double_sales")


@pytest.mark.django_db(transaction=True)
def test_seed_is_idempotent_and_additive():
    run("seed", orders=20)
    before = Order.objects.count()
    assert "already exist" in run("seed", orders=20)
    assert Order.objects.count() == before


@pytest.mark.django_db
def test_check_double_sales_reports_ga_oversell(e, ga_section, org):
    order = Order.objects.create(organization=org, event=e, number="TH-OVERSELL", buyer_email="a@b.io",
                                 status="paid")
    OrderItem.objects.bulk_create([OrderItem(organization=org, order=order, section=ga_section, status="sold",
                                             unit_price_cents=1) for _ in range(ga_section.capacity + 1)])
    out = io.StringIO()
    with pytest.raises(SystemExit) as exc:
        call_command("check_double_sales", stdout=out)
    assert exc.value.code == 1 and "ga_oversold=1" in out.getvalue() and "double_sales=0" in out.getvalue()
