from django.contrib import admin, messages
from django.utils import timezone

from apps.common import audit
from apps.common.admin import ReadOnlyAdminMixin, money

from .models import EventCancellationJob, Refund
from .services import STALE_JOB_AFTER
from .tasks import refund_cancelled_event, submit_refund


@admin.register(Refund)
class RefundAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("id", "order_number", "status", "amount", "reason", "rejected", "created_at")
    list_select_related = ("order",)
    list_filter = ("status", "reason", "rejected")
    search_fields = ("order__number", "=idempotency_key", "=psp_refund_id")
    show_full_result_count = False
    ordering = ("-id",)
    actions = ["retry_failed"]

    @admin.display(description="order", ordering="order__number")
    def order_number(self, refund):
        return refund.order.number

    @admin.display(description="amount (EUR)", ordering="amount_cents")
    def amount(self, refund):
        return money(refund.amount_cents)

    @admin.action(description="Retry failed refunds (same idempotency key; PSP-rejected ones are skipped)", permissions=["change"])
    def retry_failed(self, request, queryset):
        """D-12.3: a FAILED refund keeps the order refunded and the buyer is owed the money, so it goes back to
        PENDING and `submit_refund` re-sends it with the same key (the PSP replays safely). A PSP-rejected refund
        (4xx) cannot succeed with the same key and is skipped."""
        retried = skipped = 0
        for refund in queryset.filter(status=Refund.Status.FAILED):
            if refund.rejected or refund.payment_id is None:
                skipped += 1
                continue
            claimed = Refund.objects.filter(pk=refund.pk, status=Refund.Status.FAILED, rejected=False
                                            ).update(status=Refund.Status.PENDING, error="")
            if claimed:
                audit.record("refund.retried", refund, actor=request.user)
                submit_refund.delay(refund.pk)
                retried += 1
        self.message_user(request, f"Retried {retried} refund(s); skipped {skipped} rejected by the PSP.",
                          messages.SUCCESS if retried else messages.WARNING)


class StaleRunningFilter(admin.SimpleListFilter):
    """Jobs still RUNNING long after they started: the stale beat keeps re-enqueueing them (a crash loop)."""

    title = "stuck"
    parameter_name = "stuck"

    def lookups(self, request, model_admin):
        return [("1", "Running for over an hour")]

    def queryset(self, request, queryset):
        if self.value() == "1":
            return queryset.filter(status=EventCancellationJob.Status.RUNNING,
                                   started_at__lt=timezone.now() - STALE_JOB_AFTER * 6)
        return queryset


@admin.register(EventCancellationJob)
class EventCancellationJobAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("id", "event_name", "status", "total", "processed", "failed", "started_at", "finished_at")
    list_select_related = ("event",)
    list_filter = ("status", StaleRunningFilter)
    search_fields = ("event__name",)
    show_full_result_count = False
    ordering = ("-id",)
    actions = ["rerun"]

    @admin.display(description="event", ordering="event__name")
    def event_name(self, job):
        return job.event.name

    @admin.action(description="Rerun mass refund (jobs finished with errors; safe to repeat)", permissions=["change"])
    def rerun(self, request, queryset):
        ids = list(queryset.filter(status=EventCancellationJob.Status.DONE_WITH_ERRORS).values_list("id", flat=True))
        for job_id in ids:
            # a fresh start so the "re-enqueued for an hour" loop alert measures this run, not the first one
            EventCancellationJob.objects.filter(pk=job_id).update(started_at=timezone.now())
            audit.record("cancellation_job.rerun", EventCancellationJob.objects.get(pk=job_id), actor=request.user)
            refund_cancelled_event.delay(job_id)
        self.message_user(request, f"Reran {len(ids)} job(s).", messages.SUCCESS if ids else messages.WARNING)
