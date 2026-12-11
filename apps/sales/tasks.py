from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from apps.inventory.services import mark_sold_out_if_exhausted

from .holds import expire_due_holds
from .models import Order, OrderItem


@shared_task(name="sales.expire_holds")
def expire_holds() -> int:
    return expire_due_holds()


@shared_task(name="sales.check_sold_out")
def check_sold_out(event_id: int) -> bool:
    """Scheduled on commit by `finalize_paid_order` when a sale may have taken the last ticket."""
    return mark_sold_out_if_exhausted(event_id)


def _ticket_lines(order: Order) -> list[str]:
    lines = []
    items = (order.items.filter(status=OrderItem.Status.SOLD).select_related("section", "event_seat__seat")
             .order_by("id"))
    for n, item in enumerate(items, 1):
        if item.event_seat_id:
            where = f"Row {item.event_seat.seat.row}, seat {item.event_seat.seat.number}"
        else:
            where = "General admission"
        lines.append(f"  {n}. {item.section.name}: {where}")
    return lines


# SMTPException and socket errors are OSError subclasses. Max 3 retries with exponential backoff.
@shared_task(name="sales.send_tickets", autoretry_for=(OSError,), max_retries=3, retry_backoff=True)
def send_tickets(order_id: int) -> bool:
    """Email the tickets of a PAID order once. Idempotent: the guarded UPDATE on `tickets_sent_at` and the send
    share one transaction, so a concurrent copy waits on the row and then sees it sent, and a failed send rolls
    the mark back (the retry sends). True if this call sent the email."""
    with transaction.atomic():
        claimed = Order.objects.filter(pk=order_id, status=Order.Status.PAID, tickets_sent_at__isnull=True
                                       ).update(tickets_sent_at=timezone.now())
        if not claimed:
            return False
        order = Order.objects.select_related("event", "event__venue").get(pk=order_id)
        body = "\n".join([
            f"Thank you for your order {order.number}.",
            "",
            f"Event: {order.event.name}",
            f"Venue: {order.event.venue.name}",
            f"Starts: {order.event.starts_at:%Y-%m-%d %H:%M} UTC",
            "",
            "Your tickets:",
            *_ticket_lines(order),
        ])
        send_mail(f"Your tickets for {order.event.name} ({order.number})", body, settings.DEFAULT_FROM_EMAIL,
                  [order.buyer_email])
    return True
