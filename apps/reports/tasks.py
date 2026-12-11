import logging

from celery import shared_task

from .exports import write_csv
from .models import ExportJob

logger = logging.getLogger("apps.reports")


@shared_task(name="reports.export_orders_csv")
def export_orders_csv(job_id: int) -> str:
    """Write the job's CSV. A rerun of a DONE job is a no-op; a crashed (RUNNING/PENDING) one is simply redone."""
    claimed = ExportJob.objects.filter(
        pk=job_id, status__in=[ExportJob.Status.PENDING, ExportJob.Status.RUNNING, ExportJob.Status.FAILED],
    ).update(status=ExportJob.Status.RUNNING)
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
