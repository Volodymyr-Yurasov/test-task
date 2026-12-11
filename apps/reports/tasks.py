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
    claimed_at = timezone.now()
    claimed = ExportJob.objects.filter(
        pk=job_id, status__in=[ExportJob.Status.PENDING, ExportJob.Status.FAILED],
    ).update(status=ExportJob.Status.RUNNING, claimed_at=claimed_at)
    if not claimed:
        return "skipped"
    job = ExportJob.objects.select_related("organization").get(pk=job_id)
    try:
        path, rows = write_csv(job)
    except Exception:
        logger.exception("export_failed", extra={"job": job_id})
        ExportJob.objects.filter(pk=job_id, status=ExportJob.Status.RUNNING, claimed_at=claimed_at).update(
            status=ExportJob.Status.FAILED)
        return ExportJob.Status.FAILED
    # Only the run that still owns the claim may publish its file; a stale run (claim lost) deletes its own.
    won = ExportJob.objects.filter(pk=job_id, status=ExportJob.Status.RUNNING, claimed_at=claimed_at).update(
        status=ExportJob.Status.DONE, file_path=path, row_count=rows)
    if not won:
        try:
            os.remove(os.path.join(settings.EXPORT_ROOT, path))
        except FileNotFoundError:
            pass
        return "superseded"
    return ExportJob.Status.DONE


@shared_task(name="reports.cleanup_exports")
def cleanup_exports(now=None) -> int:
    """Beat: delete export files older than 24 link lifetimes (24 h) and blank `file_path` (the download view then
    answers 404; the job row stays as history). Also sweeps the export root: orphan `*.part` files older than a
    day (a crashed task) and files no job references that are older than the retention. Returns files removed."""
    now = now or timezone.now()
    cutoff = now - timedelta(seconds=EXPORT_LINK_TTL * 24)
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
    removed += _sweep_orphans(root, now, cutoff)
    return removed


def _sweep_orphans(root: str, now, cutoff) -> int:
    if not os.path.isdir(root):
        return 0
    referenced = set(ExportJob.objects.exclude(file_path="").values_list("file_path", flat=True))
    part_cutoff = (now - timedelta(days=1)).timestamp()
    old_cutoff = cutoff.timestamp()
    removed = 0
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            full = os.path.join(dirpath, name)
            relative = os.path.relpath(full, root)
            try:
                mtime = os.path.getmtime(full)
                if name.endswith(".part"):
                    stale = mtime < part_cutoff
                else:
                    stale = name.endswith(".csv") and relative not in referenced and mtime < old_cutoff
                if stale:
                    os.remove(full)
                    removed += 1
            except FileNotFoundError:
                pass
    return removed
