"""Sales report of one event: 4 queries in the view (membership, event) + 2 here (order items, refund items).

Counting rules (D-15.1..D-15.3):
- A ticket is "sold" when its OrderItem is SOLD or REFUNDED (a refund doesn't make the sale vanish; it is netted
  out in `refunded_cents` / `revenue_*`). Pending, void and expired items never count.
- Money returned = items refunded by a Refund whose reason reduces revenue (customer, event_cancelled) and whose
  money moved or is owed (SUCCEEDED, PENDING, FAILED unless rejected by the PSP). duplicate_charge / late_payment
  refunds give back money that was never revenue (the order total is counted once) and are ignored.
- Offline (box-office) refunds have no Payment and are SUCCEEDED: counted like any other.
"""
from django.db.models import Case, Count, F, Q, Sum, When

from apps.refunds.models import Refund, RefundItem
from apps.sales.models import OrderItem

REVENUE_REDUCING_REASONS = (Refund.Reason.CUSTOMER, Refund.Reason.EVENT_CANCELLED)
_MONEY_MOVED = Q(refund__status__in=[Refund.Status.SUCCEEDED, Refund.Status.PENDING]) | Q(
    refund__status=Refund.Status.FAILED, refund__rejected=False)

FIELDS = ("gross_cents", "discount_cents", "net_cents", "fee_cents", "vat_ticket_cents", "vat_fee_cents")
_ITEM_FIELD = {"gross_cents": "unit_price_cents"}


def sales_report(event) -> dict:
    org = event.organization_id
    sold = Q(status__in=[OrderItem.Status.SOLD, OrderItem.Status.REFUNDED])
    sections = OrderItem.objects.filter(organization_id=org, order__event=event).values(
        "section_id", "section__name").annotate(
        tickets_sold=Count("id", filter=sold),
        total_cents=Sum("total_cents", filter=sold, default=0),
        **{name: Sum(_ITEM_FIELD.get(name, name[:-6] + "_cents"), filter=sold, default=0) for name in FIELDS},
    ).filter(tickets_sold__gt=0).order_by("section__name", "section_id")

    ticket_part = F("order_item__net_cents") + F("order_item__vat_ticket_cents")
    fee_part = F("order_item__fee_cents") + F("order_item__vat_fee_cents")
    refunded = {
        row["order_item__section_id"]: row
        for row in RefundItem.objects.filter(
            _MONEY_MOVED, organization_id=org, order_item__order__event=event,
            refund__reason__in=REVENUE_REDUCING_REASONS,
        ).values("order_item__section_id").annotate(
            amount=Sum(Case(When(refund__include_fee=True, then=ticket_part + fee_part), default=ticket_part)),
            net=Sum("order_item__net_cents"),
        )
    }

    result, gross_total = [], 0
    totals = {"tickets_sold": 0, **{name: 0 for name in FIELDS}, "refunded_cents": 0}
    refunded_net = 0
    for row in sections:
        back = refunded.get(row["section_id"], {})
        entry = {"section_id": row["section_id"], "name": row["section__name"],
                 "tickets_sold": row["tickets_sold"], **{name: row[name] for name in FIELDS},
                 "refunded_cents": back.get("amount") or 0}
        result.append(entry)
        for key in totals:
            totals[key] += entry[key]
        gross_total += row["total_cents"]
        refunded_net += back.get("net") or 0
    totals["revenue_gross_cents"] = gross_total - totals["refunded_cents"]
    totals["revenue_net_cents"] = totals["net_cents"] - refunded_net
    return {
        "event": {"id": event.id, "name": event.name, "status": event.status, "starts_at": event.starts_at},
        "sections": result,
        "totals": totals,
    }
