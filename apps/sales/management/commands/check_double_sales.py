"""`manage.py check_double_sales`: the oversell audit used after the load test (exit code 1 on any finding)."""
from django.core.management.base import BaseCommand
from django.db.models import Count, F

from apps.inventory.models import EventSection
from apps.sales.models import OrderItem


class Command(BaseCommand):
    help = "Print double_sales=<n> (a seat sold twice) and ga_oversold=<n> (general admission sold > capacity)."

    def handle(self, *args, **opts):
        double = list(OrderItem.objects.filter(status="sold", event_seat__isnull=False).values("event_seat")
                      .annotate(c=Count("id")).filter(c__gt=1))
        ga = list(EventSection.objects.filter(section__kind="general", sold_count__gt=F("capacity")))
        # cross-check the counter against the items it should equal
        ga_items = list(OrderItem.objects.filter(status="sold", event_seat__isnull=True)
                        .values("order__event", "section").annotate(c=Count("id")))
        caps = {(es.event_id, es.section_id): es.capacity for es in EventSection.objects.filter(section__kind="general")}
        ga += [row for row in ga_items if row["c"] > caps.get((row["order__event"], row["section"]), 0)]
        self.stdout.write(f"double_sales={len(double)}")
        self.stdout.write(f"ga_oversold={len(ga)}")
        if double or ga:
            raise SystemExit(1)
