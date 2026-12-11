"""Task 17: Django admin for the support team (orders without N+1, read-only money, actions)."""
import os
from datetime import timedelta

import pytest
from django.conf import settings
from django.utils import timezone

from apps.boxoffice.services import open_shift
from apps.common.models import AuditLog
from apps.payments.models import Payment, WebhookEvent
from apps.refunds import services as refund_services
from apps.refunds.models import EventCancellationJob, Refund
from apps.reports.models import ExportJob
from apps.reports.tasks import cleanup_exports
from apps.sales.models import Order
from tests.factories import UserFactory
from tests.reports.conftest import LINE, make_order, refund_items

pytestmark = pytest.mark.django_db


@pytest.fixture
def event(e):
    return e


@pytest.fixture
def section_a(ga_section):
    return ga_section


@pytest.fixture
def admin_client(client, db):
    client.force_login(UserFactory(is_staff=True, is_superuser=True))
    return client


@pytest.fixture
def staff_client(client, db):
    client.force_login(UserFactory(is_staff=True))  # staff without model permissions
    return client


def orders(event, section, n):
    out = []
    for i in range(n):
        order, items = make_order(event, section, 2)
        Payment.objects.create(organization=event.organization, order=order, psp_session_id=f"ses_{order.pk}",
                               psp_payment_id=f"pay_{order.pk}", payment_url="http://psp/x", amount_cents=order.total_cents,
                               currency="EUR", status=Payment.Status.SUCCEEDED)
        out.append(order)
    return out


def post_action(client, name, action, ids):
    return client.post(f"/admin/{name}/", {"action": action, "_selected_action": ids}, follow=True)


def test_order_changelist_constant_queries(admin_client, event, section_a, django_assert_max_num_queries):
    orders(event, section_a, 200)
    with django_assert_max_num_queries(10):
        r = admin_client.get("/admin/sales/order/")
    assert r.status_code == 200 and b"TH-" in r.content


def test_order_changelist_filters_constant_queries(admin_client, event, section_a, django_assert_max_num_queries):
    orders(event, section_a, 30)
    with django_assert_max_num_queries(10):
        r = admin_client.get(f"/admin/sales/order/?status=paid&event__id__exact={event.pk}&q=b%40x.io")
    assert r.status_code == 200


def test_order_detail_constant_queries(admin_client, event, section_a, django_assert_max_num_queries):
    order = orders(event, section_a, 1)[0]
    make_order(event, section_a, 20)
    with django_assert_max_num_queries(25):
        r = admin_client.get(f"/admin/sales/order/{order.pk}/change/")
    assert r.status_code == 200


def test_search_by_payment_id_and_email(admin_client, event, section_a):
    a, b, _ = orders(event, section_a, 3)
    r = admin_client.get("/admin/sales/order/", {"q": f"pay_{b.pk}"})
    assert [o.pk for o in r.context["cl"].result_list] == [b.pk]
    r = admin_client.get("/admin/sales/order/", {"q": f"ses_{a.pk}"})
    assert [o.pk for o in r.context["cl"].result_list] == [a.pk]
    r = admin_client.get("/admin/sales/order/", {"q": "B@X.io"})  # exact, case-insensitive email
    assert len(r.context["cl"].result_list) == 3
    r = admin_client.get("/admin/sales/order/", {"q": "x.io"})  # no partial email match
    assert len(r.context["cl"].result_list) == 0


def test_money_fields_readonly(admin_client, event, section_a):
    order = orders(event, section_a, 1)[0]
    before = (order.total_cents, order.status)
    r = admin_client.post(f"/admin/sales/order/{order.pk}/change/",
                          {"total_cents": 1, "net_cents": 1, "status": "cancelled", "buyer_email": "new@x.io",
                           "number": order.number, "event": event.pk, "organization": order.organization_id,
                           "channel": "online", "payment_method": "card", "cancel_reason": "",
                           "items-TOTAL_FORMS": 0, "items-INITIAL_FORMS": 0, "payments-TOTAL_FORMS": 0,
                           "payments-INITIAL_FORMS": 0})
    order.refresh_from_db()
    assert (order.total_cents, order.status) == before
    fields = r.context["adminform"].readonly_fields if r.context else ()
    for name in ("total_cents", "net_cents", "fee_cents", "status", "paid_at"):
        assert name in fields or r.status_code == 302


def test_money_fields_declared_readonly():
    from django.contrib import admin as dj_admin

    ro = set(dj_admin.site._registry[Order].get_readonly_fields(None))
    assert {f.name for f in Order._meta.fields if f.name.endswith("_cents")} <= ro
    assert {"status", "paid_at", "event", "organization", "buyer_email"} <= ro


def test_no_add_no_delete(admin_client, event, section_a):
    order = orders(event, section_a, 1)[0]
    assert admin_client.get("/admin/sales/order/add/").status_code == 403
    assert admin_client.post(f"/admin/sales/order/{order.pk}/delete/", {"post": "yes"}).status_code == 403
    assert Order.objects.filter(pk=order.pk).exists()


def test_admin_requires_staff(client, event, section_a, org):
    orders(event, section_a, 1)
    assert client.get("/admin/sales/order/").status_code == 302  # anonymous -> login
    client.force_login(UserFactory(is_staff=False))
    assert client.get("/admin/sales/order/").status_code == 302  # non-staff -> login


def test_staff_without_permission_cannot_open(staff_client):
    assert staff_client.get("/admin/sales/order/").status_code == 403


def test_resend_tickets_action_enqueues(admin_client, event, section_a, monkeypatch):
    a, b = orders(event, section_a, 2)
    Order.objects.filter(pk=a.pk).update(tickets_sent_at=timezone.now())
    sent = []
    monkeypatch.setattr("apps.sales.admin.send_tickets.delay", lambda oid: sent.append(oid))
    post_action(admin_client, "sales/order", "resend_tickets", [a.pk, b.pk])
    assert sorted(sent) == [a.pk, b.pk]
    a.refresh_from_db()
    assert a.tickets_sent_at is None  # cleared so the idempotent task really sends again


def test_resend_tickets_end_to_end_sends_mail(admin_client, event, section_a, mailoutbox):
    order = orders(event, section_a, 1)[0]
    Order.objects.filter(pk=order.pk).update(tickets_sent_at=timezone.now())
    post_action(admin_client, "sales/order", "resend_tickets", [order.pk])
    assert len(mailoutbox) == 1


def test_resend_skips_unpaid(admin_client, event, section_a, monkeypatch):
    order, _ = make_order(event, section_a, 1, status=Order.Status.CANCELLED)
    sent = []
    monkeypatch.setattr("apps.sales.admin.send_tickets.delay", lambda oid: sent.append(oid))
    post_action(admin_client, "sales/order", "resend_tickets", [order.pk])
    assert sent == []


# --- payments, webhooks ---------------------------------------------------------------------------------------

def test_payment_admin_search_and_queries(admin_client, event, section_a, django_assert_max_num_queries):
    os_ = orders(event, section_a, 50)
    with django_assert_max_num_queries(8):
        r = admin_client.get("/admin/payments/payment/")
    assert r.status_code == 200
    r = admin_client.get("/admin/payments/payment/", {"q": f"pay_{os_[3].pk}"})
    assert len(r.context["cl"].result_list) == 1
    assert admin_client.get("/admin/payments/payment/add/").status_code == 403


def test_webhook_event_admin(admin_client, django_assert_max_num_queries):
    for i in range(30):
        WebhookEvent.objects.create(psp_event_id=f"evt_{i}", type="payment.succeeded", payload={}, outcome="ok")
    with django_assert_max_num_queries(8):
        r = admin_client.get("/admin/payments/webhookevent/")
    assert r.status_code == 200
    assert len(admin_client.get("/admin/payments/webhookevent/", {"q": "evt_7"}).context["cl"].result_list) == 1


# --- refunds ---------------------------------------------------------------------------------------------------

def failed_refund(event, section, *, rejected=False):
    order, items = make_order(event, section, 1)
    payment = Payment.objects.create(organization=event.organization, order=order, psp_session_id=f"s{order.pk}",
                                     psp_payment_id=f"p{order.pk}", payment_url="http://psp/x",
                                     amount_cents=order.total_cents, currency="EUR", status=Payment.Status.SUCCEEDED)
    refund = refund_items(order, items, status=Refund.Status.FAILED, rejected=rejected)
    Refund.objects.filter(pk=refund.pk).update(payment=payment, error="boom")
    return Refund.objects.get(pk=refund.pk)


def test_refund_changelist_constant_queries(admin_client, event, section_a, django_assert_max_num_queries):
    for _ in range(40):
        failed_refund(event, section_a)
    with django_assert_max_num_queries(9):
        r = admin_client.get("/admin/refunds/refund/?status=failed")
    assert r.status_code == 200


def test_retry_failed_refund_action(admin_client, event, section_a, fake_psp):
    refund = failed_refund(event, section_a)
    post_action(admin_client, "refunds/refund", "retry_failed", [refund.pk])
    refund.refresh_from_db()
    assert refund.status == Refund.Status.SUCCEEDED and refund.error == ""
    assert AuditLog.objects.filter(action="refund.retried", entity_id=str(refund.pk)).exists()


def test_retry_skips_rejected_and_non_failed(admin_client, event, section_a, monkeypatch):
    rejected = failed_refund(event, section_a, rejected=True)
    ok_order, ok_items = make_order(event, section_a, 1)
    succeeded = refund_items(ok_order, ok_items)
    sent = []
    monkeypatch.setattr("apps.refunds.admin.submit_refund.delay", lambda rid: sent.append(rid))
    post_action(admin_client, "refunds/refund", "retry_failed", [rejected.pk, succeeded.pk])
    assert sent == []
    rejected.refresh_from_db()
    assert rejected.status == Refund.Status.FAILED


def test_refund_is_read_only(admin_client, event, section_a):
    refund = failed_refund(event, section_a)
    assert admin_client.get("/admin/refunds/refund/add/").status_code == 403
    assert admin_client.post(f"/admin/refunds/refund/{refund.pk}/delete/", {"post": "yes"}).status_code == 403
    r = admin_client.post(f"/admin/refunds/refund/{refund.pk}/change/", {"amount_cents": 1, "status": "succeeded"})
    refund.refresh_from_db()
    assert refund.status == Refund.Status.FAILED and refund.amount_cents != 1


# --- cancellation jobs ----------------------------------------------------------------------------------------

def test_rerun_cancellation_job_action(admin_client, event, monkeypatch):
    job = EventCancellationJob.objects.create(organization=event.organization, event=event,
                                              status=EventCancellationJob.Status.DONE_WITH_ERRORS, failed=2)
    other = EventCancellationJob.objects.create(organization=event.organization, event=EventFactory_event(event),
                                                status=EventCancellationJob.Status.DONE)
    sent = []
    monkeypatch.setattr("apps.refunds.admin.refund_cancelled_event.delay", lambda jid: sent.append(jid))
    post_action(admin_client, "refunds/eventcancellationjob", "rerun", [job.pk, other.pk])
    assert sent == [job.pk]


def EventFactory_event(event):
    from tests.factories import EventFactory

    return EventFactory(venue=event.venue)


def test_cancellation_job_changelist_and_stuck_filter(admin_client, event, django_assert_max_num_queries):
    job = EventCancellationJob.objects.create(organization=event.organization, event=event)
    EventCancellationJob.objects.filter(pk=job.pk).update(started_at=timezone.now() - timedelta(hours=3))
    with django_assert_max_num_queries(8):
        r = admin_client.get("/admin/refunds/eventcancellationjob/?stuck=1")
    assert [j.pk for j in r.context["cl"].result_list] == [job.pk]


def test_requeue_loop_is_logged_as_error(event, caplog, monkeypatch):
    job = EventCancellationJob.objects.create(organization=event.organization, event=event)
    EventCancellationJob.objects.filter(pk=job.pk).update(started_at=timezone.now() - timedelta(hours=3),
                                                          updated_at=timezone.now() - timedelta(hours=1))
    monkeypatch.setattr("apps.refunds.tasks.refund_cancelled_event.delay", lambda jid: None)
    assert refund_services.requeue_stale_cancellations() == 1
    assert any(r.message == "event_cancel_requeue_loop" and r.levelname == "ERROR" for r in caplog.records)


# --- exports -----------------------------------------------------------------------------------------------------

def test_requeue_exports_action(admin_client, org, monkeypatch):
    failed = ExportJob.objects.create(organization=org, status=ExportJob.Status.FAILED)
    stuck = ExportJob.objects.create(organization=org, status=ExportJob.Status.RUNNING,
                                     claimed_at=timezone.now() - timedelta(hours=2))
    # old row, but claimed a minute ago (a live long export): must not be taken over
    fresh = ExportJob.objects.create(organization=org, status=ExportJob.Status.RUNNING,
                                     claimed_at=timezone.now() - timedelta(minutes=1))
    ExportJob.objects.filter(pk=fresh.pk).update(created_at=timezone.now() - timedelta(hours=5))
    done = ExportJob.objects.create(organization=org, status=ExportJob.Status.DONE)
    sent = []
    monkeypatch.setattr("apps.reports.admin.export_orders_csv.delay", lambda jid: sent.append(jid))
    post_action(admin_client, "reports/exportjob", "requeue", [failed.pk, stuck.pk, fresh.pk, done.pk])
    assert sorted(sent) == sorted([failed.pk, stuck.pk])
    stuck.refresh_from_db(), fresh.refresh_from_db()
    assert stuck.status == ExportJob.Status.FAILED and fresh.status == ExportJob.Status.RUNNING


def test_export_cleanup_deletes_old_files(org):
    root = settings.EXPORT_ROOT
    os.makedirs(os.path.join(root, "cleanup"), exist_ok=True)
    old_path, new_path = os.path.join(root, "cleanup", "old.csv"), os.path.join(root, "cleanup", "new.csv")
    for p in (old_path, new_path):
        open(p, "w").write("x")
    old = ExportJob.objects.create(organization=org, status=ExportJob.Status.DONE, file_path="cleanup/old.csv")
    new = ExportJob.objects.create(organization=org, status=ExportJob.Status.DONE, file_path="cleanup/new.csv")
    escape = ExportJob.objects.create(organization=org, status=ExportJob.Status.DONE, file_path="../etc/passwd")
    ExportJob.objects.filter(pk__in=[old.pk, escape.pk]).update(created_at=timezone.now() - timedelta(days=2))
    try:
        assert cleanup_exports() == 1
        assert not os.path.exists(old_path) and os.path.exists(new_path)
        old.refresh_from_db(), new.refresh_from_db()
        assert old.file_path == "" and new.file_path == "cleanup/new.csv"
        assert os.path.exists("/etc/passwd")
    finally:
        if os.path.exists(new_path):
            os.remove(new_path)


def test_export_admin_changelist(admin_client, org, django_assert_max_num_queries):
    for _ in range(30):
        ExportJob.objects.create(organization=org)
    with django_assert_max_num_queries(8):
        assert admin_client.get("/admin/reports/exportjob/").status_code == 200


# --- shifts ---------------------------------------------------------------------------------------------------------

def test_cashier_shift_admin(admin_client, org, django_assert_max_num_queries):
    for _ in range(25):
        open_shift(org, UserFactory())
    with django_assert_max_num_queries(8):
        r = admin_client.get("/admin/boxoffice/cashiershift/?closed_at__isempty=1")
    assert r.status_code == 200 and len(r.context["cl"].result_list) == 25
    assert admin_client.get("/admin/boxoffice/cashiershift/add/").status_code == 403


def test_task_does_not_reclaim_a_running_job(org):
    from apps.reports.tasks import export_orders_csv

    job = ExportJob.objects.create(organization=org, status=ExportJob.Status.RUNNING, claimed_at=timezone.now())
    assert export_orders_csv(job.pk) == "skipped"
    job.refresh_from_db()
    assert job.status == ExportJob.Status.RUNNING and job.file_path == ""


# --- view-only staff: actions need the change permission ---------------------------------------------------------

@pytest.fixture
def view_only_client(client, db):
    from django.contrib.auth.models import Permission

    user = UserFactory(is_staff=True)
    user.user_permissions.set(Permission.objects.filter(codename__startswith="view_"))
    client.force_login(user)
    return client


def test_view_only_staff_can_open_but_actions_do_nothing(view_only_client, event, section_a, org, monkeypatch):
    order = orders(event, section_a, 1)[0]
    Order.objects.filter(pk=order.pk).update(tickets_sent_at=timezone.now())
    refund = failed_refund(event, section_a)
    job = EventCancellationJob.objects.create(organization=org, event=event,
                                              status=EventCancellationJob.Status.DONE_WITH_ERRORS)
    export = ExportJob.objects.create(organization=org, status=ExportJob.Status.FAILED)
    sent = []
    for target in ("apps.sales.admin.send_tickets.delay", "apps.refunds.admin.submit_refund.delay",
                   "apps.refunds.admin.refund_cancelled_event.delay", "apps.reports.admin.export_orders_csv.delay"):
        monkeypatch.setattr(target, lambda *a, **k: sent.append(a))
    assert view_only_client.get("/admin/sales/order/").status_code == 200
    for name, action, obj in [("sales/order", "resend_tickets", order), ("refunds/refund", "retry_failed", refund),
                              ("refunds/eventcancellationjob", "rerun", job), ("reports/exportjob", "requeue", export)]:
        post_action(view_only_client, name, action, [obj.pk])
    assert sent == []
    order.refresh_from_db(), refund.refresh_from_db(), job.refresh_from_db(), export.refresh_from_db()
    assert order.tickets_sent_at is not None and refund.status == Refund.Status.FAILED
    assert job.status == EventCancellationJob.Status.DONE_WITH_ERRORS and export.status == ExportJob.Status.FAILED
    assert not AuditLog.objects.filter(action__in=["refund.retried", "order.tickets_resent"]).exists()


def test_retry_skips_refund_without_payment(admin_client, event, section_a, monkeypatch):
    refund = failed_refund(event, section_a)
    Refund.objects.filter(pk=refund.pk).update(payment=None)
    sent = []
    monkeypatch.setattr("apps.refunds.admin.submit_refund.delay", lambda rid: sent.append(rid))
    post_action(admin_client, "refunds/refund", "retry_failed", [refund.pk])
    assert sent == []


def test_rerun_resets_started_at_and_audits(admin_client, event, monkeypatch):
    job = EventCancellationJob.objects.create(organization=event.organization, event=event,
                                              status=EventCancellationJob.Status.DONE_WITH_ERRORS)
    EventCancellationJob.objects.filter(pk=job.pk).update(started_at=timezone.now() - timedelta(days=1))
    monkeypatch.setattr("apps.refunds.admin.refund_cancelled_event.delay", lambda jid: None)
    post_action(admin_client, "refunds/eventcancellationjob", "rerun", [job.pk])
    job.refresh_from_db()
    assert job.started_at > timezone.now() - timedelta(minutes=1)
    assert AuditLog.objects.filter(action="cancellation_job.rerun", entity_id=str(job.pk)).exists()


def test_resend_writes_audit(admin_client, event, section_a, monkeypatch):
    order = orders(event, section_a, 1)[0]
    monkeypatch.setattr("apps.sales.admin.send_tickets.delay", lambda oid: None)
    post_action(admin_client, "sales/order", "resend_tickets", [order.pk])
    assert AuditLog.objects.filter(action="order.tickets_resent", entity_id=str(order.pk)).exists()
