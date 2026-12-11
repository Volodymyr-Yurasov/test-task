import csv
import os
import tracemalloc
from datetime import date, datetime, timezone

import pytest
from django.core import signing

from apps.reports.exports import EXPORT_LINK_TTL, signed_download_url
from apps.reports.models import ExportJob
from apps.reports.tasks import export_orders_csv
from apps.sales.models import Order
from tests.factories import EventFactory, MembershipFactory, UserFactory
from tests.reports.conftest import make_order

EXPORTS = "/api/reports/exports/"


@pytest.fixture(autouse=True)
def export_root(settings, tmp_path):
    settings.EXPORT_ROOT = str(tmp_path / "exports")
    return settings.EXPORT_ROOT


def make_job(org, user=None, **kw):
    return ExportJob.objects.create(organization=org, requested_by=user, **kw)


def rows(job):
    with open(job_path(job), newline="") as f:
        return list(csv.reader(f))


def job_path(job):
    from django.conf import settings

    return os.path.join(settings.EXPORT_ROOT, job.file_path)


def bulk_orders(event, n, **kw):
    Order.objects.bulk_create([
        Order(organization=event.organization, event=event, number=f"TH-{kw.get('prefix', 0)}{i:07d}",
              buyer_email=f"u{i}@x.io", status=Order.Status.PAID, total_cents=1000 + i, gross_cents=1000 + i)
        for i in range(n)], batch_size=2000)


def test_export_streams_without_loading_all(org, event):
    bulk_orders(event, 20_000)
    job = make_job(org)
    tracemalloc.start()
    export_orders_csv(job.id)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    job.refresh_from_db()
    assert job.status == ExportJob.Status.DONE and job.row_count == 20_000
    assert peak < 30 * 1024 * 1024
    assert len(rows(job)) == 20_001  # header + rows
    assert not os.path.exists(job_path(job) + ".part")


def test_export_contains_only_own_org_orders(org, other_org, event):
    bulk_orders(event, 3)
    foreign = EventFactory(organization=other_org, venue__organization=other_org)
    bulk_orders(foreign, 2, prefix=9)
    job = make_job(org)
    export_orders_csv(job.id)
    job.refresh_from_db()
    data = rows(job)
    assert job.row_count == 3 and len(data) == 4
    assert all(r[0].startswith("TH-0") for r in data[1:])
    assert job.file_path.startswith(f"{org.id}/") and job.file_path.endswith(".csv")


def test_export_date_range_is_inclusive_of_date_to(org, event):
    bulk_orders(event, 3)
    ids = list(Order.objects.order_by("id").values_list("id", flat=True))
    Order.objects.filter(id=ids[0]).update(created_at=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc))
    Order.objects.filter(id=ids[1]).update(created_at=datetime(2026, 1, 31, 23, 59, tzinfo=timezone.utc))
    Order.objects.filter(id=ids[2]).update(created_at=datetime(2026, 2, 1, 0, 0, tzinfo=timezone.utc))
    job = make_job(org, date_from=date(2026, 1, 1), date_to=date(2026, 1, 31))
    export_orders_csv(job.id)
    job.refresh_from_db()
    assert job.row_count == 2


def test_csv_formula_injection_is_neutralised(org, event):
    bulk_orders(event, 1)
    Order.objects.update(buyer_email="+cmd@x.io")
    job = make_job(org)
    export_orders_csv(job.id)
    job.refresh_from_db()
    data = rows(job)
    assert data[1][data[0].index("buyer_email")] == "'+cmd@x.io"


def test_failed_export_marks_job_failed_and_leaves_no_file(org, event, monkeypatch, settings):
    bulk_orders(event, 2)
    monkeypatch.setattr("apps.reports.exports.os.replace", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    job = make_job(org)
    export_orders_csv(job.id)
    job.refresh_from_db()
    assert job.status == ExportJob.Status.FAILED
    leftovers = [f for _, _, fs in os.walk(settings.EXPORT_ROOT) for f in fs]
    assert leftovers == []


def test_api_flow_create_poll_download(api_analyst, org, event):
    bulk_orders(event, 4)
    r = api_analyst.post(EXPORTS, {}, format="json")
    assert r.status_code == 202
    job_id = r.json()["id"]
    export_orders_csv(job_id)  # on_commit does not fire inside the test transaction
    r = api_analyst.get(f"{EXPORTS}{job_id}/")
    body = r.json()
    assert body["status"] == "done" and body["row_count"] == 4 and body["download_url"]
    from rest_framework.test import APIClient
    dl = APIClient().get(body["download_url"])  # anonymous: the signed link is the credential
    assert dl.status_code == 200 and dl["Content-Type"].startswith("text/csv")
    assert len(b"".join(dl.streaming_content).decode().splitlines()) == 5


def test_pending_job_has_no_download_url(api_analyst, org):
    job = make_job(org)
    body = api_analyst.get(f"{EXPORTS}{job.id}/").json()
    assert body["status"] == "pending" and body["download_url"] is None


def test_create_validates_dates_and_roles(api_analyst, api_box_office, api, org, other_org):
    assert api_analyst.post(EXPORTS, {"date_from": "nope"}, format="json").status_code == 400
    assert api_analyst.post(EXPORTS, {"date_from": "2026-02-01", "date_to": "2026-01-01"},
                            format="json").status_code == 400
    assert api_box_office.post(EXPORTS, {}, format="json").status_code == 403
    foreign = make_job(other_org)
    assert api_analyst.get(f"{EXPORTS}{foreign.id}/").status_code == 404
    assert api().post(EXPORTS, {}, format="json").status_code == 401


def test_download_link_expires(org, event, freezer):
    bulk_orders(event, 1)
    job = make_job(org)
    export_orders_csv(job.id)
    job.refresh_from_db()
    from rest_framework.test import APIClient
    url = signed_download_url(job)
    assert APIClient().get(url).status_code == 200
    freezer.tick(EXPORT_LINK_TTL + 1)
    assert APIClient().get(url).status_code == 404


def test_tampered_or_unfinished_token_is_404(org, event):
    from rest_framework.test import APIClient
    bulk_orders(event, 1)
    job = make_job(org)
    client = APIClient()
    assert client.get(signed_download_url(job)).status_code == 404  # not DONE yet
    export_orders_csv(job.id)
    job.refresh_from_db()
    url = signed_download_url(job)
    assert client.get(url[:-3] + "xx/").status_code == 404
    assert client.get("/api/reports/exports/download/garbage/").status_code == 404
    other = signing.TimestampSigner(salt="something-else").sign(str(job.id))
    assert client.get(f"/api/reports/exports/download/{other}/").status_code == 404
    job.delete()
    assert client.get(url).status_code == 404


def test_stale_run_that_lost_the_claim_does_not_overwrite_and_removes_its_file(org, event, monkeypatch):
    from datetime import timedelta

    from django.utils import timezone

    from apps.reports import tasks

    bulk_orders(event, 2)
    job = make_job(org)
    real = tasks.write_csv

    def slow(j):  # while this run writes, a newer run takes over the job
        result = real(j)
        ExportJob.objects.filter(pk=j.pk).update(claimed_at=timezone.now() + timedelta(seconds=5),
                                                 file_path="newer.csv")
        return result

    monkeypatch.setattr(tasks, "write_csv", slow)
    assert export_orders_csv(job.id) == "superseded"
    job.refresh_from_db()
    assert job.status == ExportJob.Status.RUNNING and job.file_path == "newer.csv"
    from django.conf import settings
    leftovers = [f for _, _, fs in os.walk(settings.EXPORT_ROOT) for f in fs]
    assert leftovers == []


def test_cleanup_removes_orphans_but_keeps_referenced_and_recent_files(org, event, settings):
    import time
    from datetime import timedelta

    from django.utils import timezone

    from apps.reports.tasks import cleanup_exports

    bulk_orders(event, 1)
    kept = make_job(org)
    export_orders_csv(kept.id)
    kept.refresh_from_db()
    folder = os.path.join(settings.EXPORT_ROOT, str(org.id))
    now = timezone.now()
    old = time.time() - 3 * 86400

    def touch(name, mtime):
        path = os.path.join(folder, name)
        open(path, "w").close()
        os.utime(path, (mtime, mtime))
        return path

    old_part = touch("a.csv.part", old)
    new_part = touch("b.csv.part", time.time())
    orphan_old = touch("c.csv", old)
    orphan_new = touch("d.csv", time.time())
    os.utime(job_path(kept), (old, old))  # referenced by a job: survives even when old
    assert cleanup_exports(now=now) == 2
    assert not os.path.exists(old_part) and not os.path.exists(orphan_old)
    assert os.path.exists(new_part) and os.path.exists(orphan_new) and os.path.exists(job_path(kept))
    assert cleanup_exports(now=now + timedelta(days=30)) >= 1  # the referenced file goes with its job's retention


def test_export_requests_are_throttled_per_user(api_analyst, org, settings):
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "DEFAULT_THROTTLE_RATES": {"exports": "2/min"}}
    from django.core.cache import cache
    key = f"throttle_exports_user-{api_analyst.handler._force_user.pk}"  # test DBs reuse pks: start clean
    cache.delete(key)
    codes = [api_analyst.post(EXPORTS, {}, format="json").status_code for _ in range(3)]
    cache.delete(key)
    assert codes == [202, 202, 429]
