import logging
import os
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from .exports import EXPORT_LINK_TTL, write_csv
from .models import ExportJob

logger = logging.getLogger("apps.reports")


@shared_task(name="reports.export_orders_csv")
def export_orders_csv(job_id: int) -> str:
    """Write the job's CSV. A rerun of a DONE job is a no-op; a RUNNING one belongs to a live task and is not re-claimed (an admin first marks a dead one FAILED)."""
    claimed = ExportJob.objects.filter(
        pk=job_id, status__in=[ExportJob.Status.PENDING, ExportJob.Status.FAILED],
    ).update(status=ExportJob.Status.RUNNING, claimed_at=timezone.now())
    if not claimed:
        return "skipped"
    job = ExportJob.objects.select_related("organization").get(pk=job_id)
    try:
        path, rows = write_csv(job)
    except Exception:
        logger.exception("export_failed", extra={"job": job_id})
        ExportJob.objects.filter(pk=job_id).update(status=ExportJob.Status.FAILED)
        return ExportJob.Status.FAILED
    ExportJob.objects.filter(pk=job_id).update(status=ExportJob.Status.DONE, file_path=path, row_count=rows)
    return ExportJob.Status.DONE


@shared_task(name="reports.cleanup_exports")
def cleanup_exports(now=None) -> int:
    """Beat: delete export files older than 24 link lifetimes (24 h) and blank `file_path` (the download view then
    answers 404; the job row stays as history). Returns how many files were removed."""
    cutoff = (now or timezone.now()) - timedelta(seconds=EXPORT_LINK_TTL * 24)
    root = os.path.realpath(settings.EXPORT_ROOT)
    removed = 0
    for job in ExportJob.objects.filter(created_at__lt=cutoff).exclude(file_path=""):
        path = os.path.realpath(os.path.join(root, job.file_path))
        if path.startswith(root + os.sep):
            try:
                os.remove(path)
                removed += 1
            except FileNotFoundError:
                pass
        ExportJob.objects.filter(pk=job.pk).update(file_path="")
    return removed
