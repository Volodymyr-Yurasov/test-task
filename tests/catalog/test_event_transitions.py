import pytest

from apps.catalog.models import Event
from apps.catalog.services import ALLOWED_TRANSITIONS, InvalidTransition, transition_event
from apps.common.models import AuditLog
from tests.factories import EventFactory, UserFactory

S = Event.Status

ALL = [s.value for s in S]


@pytest.mark.parametrize("frm,to", [(f, t) for f in ALL for t in ALL])
def test_transition_matrix(org, frm, to):
    event = EventFactory(venue__organization=org, status=frm)
    allowed = to in ALLOWED_TRANSITIONS.get(frm, set())
    if allowed:
        assert transition_event(event, to, UserFactory()).status == to
    else:
        with pytest.raises(InvalidTransition):
            transition_event(event, to, UserFactory())
        event.refresh_from_db()
        assert event.status == frm


def test_matrix_values():
    assert ALLOWED_TRANSITIONS == {
        "draft": {"published", "cancelled"}, "published": {"on_sale", "cancelled"},
        "on_sale": {"sold_out", "finished", "cancelled"}, "sold_out": {"on_sale", "finished", "cancelled"}}


def test_transition_is_audited(org):
    event = EventFactory(venue__organization=org)
    actor = UserFactory()
    transition_event(event, "published", actor)
    log = AuditLog.objects.get(action="event.transitioned")
    assert log.organization_id == org.id and log.actor == actor and log.entity_id == str(event.pk)
    assert log.data == {"from": "draft", "to": "published"}


def test_stale_instance_uses_locked_row(org):
    event = EventFactory(venue__organization=org)
    stale = Event.objects.get(pk=event.pk)
    transition_event(event, "published", UserFactory())
    with pytest.raises(InvalidTransition):  # stale copy still says draft
        transition_event(stale, "published", UserFactory())


def test_cancel_calls_refund_hook(org, monkeypatch):
    calls = []
    monkeypatch.setattr("apps.refunds.services.start_event_cancellation", lambda e, a: calls.append((e.pk, a)))
    event = EventFactory(venue__organization=org)
    actor = UserFactory()
    transition_event(event, "cancelled", actor)
    assert calls == [(event.pk, actor)]


def test_publish_does_not_call_refund_hook(org, monkeypatch):
    monkeypatch.setattr("apps.refunds.services.start_event_cancellation", lambda e, a: pytest.fail("called"))
    transition_event(EventFactory(venue__organization=org), "published", UserFactory())


@pytest.mark.parametrize("path,start,end", [
    ("publish", "draft", "published"), ("start-sales", "published", "on_sale"),
    ("finish", "on_sale", "finished"), ("cancel", "draft", "cancelled")])
def test_transition_endpoints(api_manager, org, path, start, end):
    event = EventFactory(venue__organization=org, status=start)
    r = api_manager.post(f"/api/events/{event.id}/{path}/")
    assert r.status_code == 200 and r.json()["status"] == end
    event.refresh_from_db()
    assert event.status == end


def test_invalid_transition_endpoint_is_409(api_manager, event):
    assert api_manager.post(f"/api/events/{event.id}/start-sales/").status_code == 409
    event.refresh_from_db()
    assert event.status == "draft"
    assert not AuditLog.objects.filter(action="event.transitioned").exists()


def test_transition_endpoint_foreign_event_404(api_manager, foreign_event):
    assert api_manager.post(f"/api/events/{foreign_event.id}/publish/").status_code == 404
    foreign_event.refresh_from_db()
    assert foreign_event.status == "draft"
    assert not AuditLog.objects.filter(action="event.transitioned").exists()


def test_transition_endpoints_need_publish_event(api_box_office, api_analyst, event):
    assert api_box_office.post(f"/api/events/{event.id}/publish/").status_code == 403
    assert api_analyst.post(f"/api/events/{event.id}/cancel/").status_code == 403


def test_status_not_writable_via_patch(api_manager, event):
    api_manager.patch(f"/api/events/{event.id}/", {"status": "on_sale"}, format="json")
    event.refresh_from_db()
    assert event.status == "draft"


def test_draft_event_delete_audited(api_manager, event):
    assert api_manager.delete(f"/api/events/{event.id}/").status_code == 204
    assert not Event.objects.filter(pk=event.pk).exists()
    assert AuditLog.objects.filter(action="event.deleted", entity_id=str(event.pk)).count() == 1


@pytest.mark.parametrize("st", ["published", "on_sale", "sold_out", "finished", "cancelled"])
def test_non_draft_event_delete_is_409(api_manager, org, st):
    event = EventFactory(venue__organization=org, status=st)
    assert api_manager.delete(f"/api/events/{event.id}/").status_code == 409
    event.refresh_from_db()
    assert event.status == st
    assert not AuditLog.objects.filter(action="event.deleted").exists()


def test_foreign_event_patch_delete_404_unchanged(api_manager, foreign_event):
    assert api_manager.patch(f"/api/events/{foreign_event.id}/", {"name": "hacked"}, format="json").status_code == 404
    assert api_manager.delete(f"/api/events/{foreign_event.id}/").status_code == 404
    foreign_event.refresh_from_db()
    assert foreign_event.name != "hacked"
