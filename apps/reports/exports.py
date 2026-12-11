"""CSV export of the organization's orders: streamed from a server-side cursor, written to a `.part` file and
atomically renamed, so a download link never serves a half-written file."""
import csv
import os
import uuid
from datetime import UTC, datetime, time, timedelta

from django.conf import settings
from django.core import signing
from django.urls import reverse
from django.utils.timezone import make_aware

from apps.sales.models import Order

EXPORT_LINK_TTL = 3600
CHUNK_SIZE = 5000
SIGNER_SALT = "reports.export-download"

COLUMNS = ("number", "event_id", "status", "channel", "payment_method", "buyer_email", "created_at", "paid_at",
           "gross_cents", "discount_cents", "net_cents", "fee_cents", "vat_ticket_cents", "vat_fee_cents",
           "total_cents")
_DANGEROUS = ("=", "+", "-", "@", "\t", "\r")


def _cell(value):
    """Spreadsheet formula injection: text starting with = + - @ is prefixed so Excel/Sheets treat it as text."""
    if isinstance(value, str) and value.startswith(_DANGEROUS):
        return "'" + value
    return value.isoformat() if hasattr(value, "isoformat") else value


def orders_queryset(job):
    qs = Order.objects.for_org(job.organization)
    if job.date_from:
        qs = qs.filter(created_at__gte=make_aware(
            datetime.combine(job.date_from, time.min), UTC))
    if job.date_to:  # inclusive day
        qs = qs.filter(created_at__lt=make_aware(
            datetime.combine(job.date_to + timedelta(days=1), time.min), UTC))
    return qs.order_by("created_at", "id").values_list(*COLUMNS)


def write_csv(job) -> tuple[str, int]:
    """Returns (path relative to EXPORT_ROOT, rows written). The path is generated here, never user input."""
    relative = f"{job.organization_id}/{uuid.uuid4()}.csv"
    final = os.path.join(settings.EXPORT_ROOT, relative)
    os.makedirs(os.path.dirname(final), exist_ok=True)
    part = final + ".part"
    count = 0
    try:
        with open(part, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(COLUMNS)
            for row in orders_queryset(job).iterator(chunk_size=CHUNK_SIZE):
                writer.writerow([_cell(v) for v in row])
                count += 1
        os.replace(part, final)
    except BaseException:
        if os.path.exists(part):
            os.remove(part)
        raise
    return relative, count


def signed_download_url(job) -> str:
    token = signing.TimestampSigner(salt=SIGNER_SALT).sign(str(job.pk))
    return reverse("export-download", kwargs={"token": token})


def job_id_from_token(token: str) -> int | None:
    try:
        return int(signing.TimestampSigner(salt=SIGNER_SALT).unsign(token, max_age=EXPORT_LINK_TTL))
    except (signing.BadSignature, ValueError):
        return None
