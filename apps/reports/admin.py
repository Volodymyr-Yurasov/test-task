from datetime import timedelta

from django.contrib import admin, messages
from django.utils import timezone

from apps.common.admin import ReadOnlyAdminMixin

from .models import ExportJob
from .tasks import export_orders_csv

STUCK_AFTER = timedelta(minutes=30)


@admin.register(ExportJob)
class ExportJobAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("id", "organization", "status", "row_count", "date_from", "date_to", "created_at")
    list_select_related = ("organization",)
    list_filter = ("status",)
    show_full_result_count = False
    ordering = ("-id",)
    actions = ["requeue"]

    @admin.action(description="Requeue failed or stuck exports", permissions=["change"])
    def requeue(self, request, queryset):
        """FAILED jobs, PENDING ones older than 30 min (lost task) and RUNNING ones claimed over 30 min ago (dead
        worker; marked FAILED first with a guarded UPDATE). The task claims only PENDING/FAILED jobs, so a double
        enqueue is harmless and a live RUNNING job is never taken over; DONE jobs are never touched."""
        stuck_before = timezone.now() - STUCK_AFTER
        ids = []
        for job in queryset:
            if job.status == ExportJob.Status.RUNNING:
                if not ExportJob.objects.filter(pk=job.pk, status=ExportJob.Status.RUNNING,
                                                claimed_at__lt=stuck_before).update(status=ExportJob.Status.FAILED):
                    continue
            elif not (job.status == ExportJob.Status.FAILED or (
                    job.status == ExportJob.Status.PENDING and job.created_at < stuck_before)):
                continue
            ids.append(job.pk)
        for job_id in ids:
            export_orders_csv.delay(job_id)
        self.message_user(request, f"Requeued {len(ids)} export(s).", messages.SUCCESS if ids else messages.WARNING)
