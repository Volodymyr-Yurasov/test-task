import logging

import pytest

from apps.common.audit import record
from apps.common.logging import request_id_var
from apps.common.models import AuditLog
from apps.common.tasks import echo_request_id


def test_request_id_is_echoed_and_logged(client, caplog):
    with caplog.at_level(logging.INFO):
        r = client.get("/healthz", HTTP_X_REQUEST_ID="abc123")
    assert r["X-Request-ID"] == "abc123"
    assert any(getattr(rec, "request_id", None) == "abc123" for rec in caplog.records)


def test_request_id_generated_when_absent(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
    assert len(r["X-Request-ID"]) == 32


def test_request_id_propagates_to_celery_task(settings):
    settings.CELERY_TASK_ALWAYS_EAGER = True
    request_id_var.set("xyz")
    assert echo_request_id.delay().get() == "xyz"


@pytest.mark.django_db
def test_audit_record_takes_org_from_object():
    from tests.factories import OrganizationFactory

    org = OrganizationFactory()
    seed = AuditLog.objects.create(organization=org, action="seed", entity_type="x", entity_id="1")
    entry = record("thing.touched", seed, actor=None, data={"k": 1})
    assert entry.organization_id == org.id
    assert (entry.action, entry.entity_type, entry.entity_id, entry.data) == (
        "thing.touched", "common.auditlog", str(seed.pk), {"k": 1})


def test_celery_publish_handler_puts_request_id_in_headers():
    from apps.common.logging import _publish_request_id

    request_id_var.set("pub-1")
    headers = {}
    _publish_request_id(headers=headers)
    assert headers["request_id"] == "pub-1"


def test_celery_publish_signal_is_connected():
    from celery.signals import before_task_publish

    request_id_var.set("pub-2")
    headers = {}
    before_task_publish.send(sender="t", headers=headers, body=None)
    assert headers["request_id"] == "pub-2"


def test_celery_prerun_sets_and_postrun_resets_request_id():
    from types import SimpleNamespace

    from apps.common.logging import _clear_request_id, _set_request_id

    request_id_var.set("before")
    task = SimpleNamespace(request=SimpleNamespace(request_id="abc"))
    _set_request_id(task_id="t1", task=task)
    assert request_id_var.get() == "abc"
    _clear_request_id(task_id="t1")
    assert request_id_var.get() == "before"


@pytest.mark.parametrize("bad", ["x" * 65, "has space", "semi;colon", "aéb"])
def test_unsafe_or_overlong_request_id_is_replaced(client, bad):
    r = client.get("/healthz", headers={"X-Request-ID": bad})
    assert r["X-Request-ID"] != bad and len(r["X-Request-ID"]) == 32


def test_request_id_of_64_safe_chars_is_kept(client):
    rid = "a.B_c-" * 10 + "abcd"
    assert len(rid) == 64
    assert client.get("/healthz", headers={"X-Request-ID": rid})["X-Request-ID"] == rid


def test_request_line_logged_when_the_view_raises(caplog):
    from django.test import RequestFactory

    from apps.common.logging import RequestIdMiddleware

    def explode(request):
        raise RuntimeError("boom")

    with caplog.at_level(logging.INFO, logger="apps.request"):
        with pytest.raises(RuntimeError):
            RequestIdMiddleware(explode)(RequestFactory().get("/x"))
    assert any("GET /x -> 500" in rec.getMessage() for rec in caplog.records)


def test_celery_keeps_django_json_logging(settings):
    # Celery would otherwise replace the root logger in worker/beat with its plain-text format.
    assert settings.CELERY_WORKER_HIJACK_ROOT_LOGGER is False
    assert settings.LOGGING["root"]["handlers"] == ["console"]
