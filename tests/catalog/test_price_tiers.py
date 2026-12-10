from datetime import datetime, timedelta, timezone

import pytest

from apps.catalog.models import PriceTier
from apps.catalog.services import NoPriceTier, unit_price_at
from apps.common.models import AuditLog
from tests.factories import PriceTierFactory, SectionFactory

T0 = datetime(2027, 1, 1, tzinfo=timezone.utc)
T1 = T0 + timedelta(days=30)
T2 = T0 + timedelta(days=60)
J = {"format": "json"}


def test_early_bird_price_switches_at_boundary(event, section):
    PriceTierFactory(event=event, section=section, price_cents=3000, valid_from=T0, valid_until=T1)
    PriceTierFactory(event=event, section=section, price_cents=4500, valid_from=T1)
    assert unit_price_at(event.id, section.id, T1 - timedelta(seconds=1)) == 3000
    assert unit_price_at(event.id, section.id, T1) == 4500


def test_no_price_tier_raises(event, section):
    with pytest.raises(NoPriceTier):
        unit_price_at(event.id, section.id, T0)


def test_before_first_tier_and_after_closed_tier_raise(event, section):
    PriceTierFactory(event=event, section=section, valid_from=T0, valid_until=T1)
    with pytest.raises(NoPriceTier):
        unit_price_at(event.id, section.id, T0 - timedelta(seconds=1))
    with pytest.raises(NoPriceTier):
        unit_price_at(event.id, section.id, T1)


def test_latest_valid_from_wins_when_overlapping_rows_exist(event, section):
    # Overlap is blocked by the API, but the lookup rule must still be deterministic.
    PriceTierFactory(event=event, section=section, price_cents=1, valid_from=T0)
    PriceTierFactory(event=event, section=section, price_cents=2, valid_from=T1)
    assert unit_price_at(event.id, section.id, T2) == 2


def test_price_is_per_section_and_event(event, section, venue):
    other = SectionFactory(venue=venue)
    PriceTierFactory(event=event, section=section, price_cents=100, valid_from=T0)
    with pytest.raises(NoPriceTier):
        unit_price_at(event.id, other.id, T1)


def body(section, **kw):
    return {"section": section.id, "price_cents": 3000, "valid_from": "2027-01-01T00:00Z", **kw}


def test_create_tier_audited_and_org_forced(api_manager, event, section, other_org):
    r = api_manager.post(f"/api/events/{event.id}/price-tiers/", body(section, organization=other_org.id, event=999), **J)
    assert r.status_code == 201
    tier = PriceTier.objects.get()
    assert tier.organization == event.organization and tier.event == event
    log = AuditLog.objects.get(action="price_tier.created")
    assert log.organization_id == event.organization_id and log.entity_id == str(tier.pk)


def test_update_and_delete_tier_audited(api_manager, event, section):
    tier = PriceTierFactory(event=event, section=section, valid_from=T0)
    r = api_manager.patch(f"/api/events/{event.id}/price-tiers/{tier.id}/", {"price_cents": 7777}, **J)
    assert r.status_code == 200
    tier.refresh_from_db()
    assert tier.price_cents == 7777
    upd = AuditLog.objects.get(action="price_tier.updated")
    assert upd.data["price_cents"] == {"from": 5000, "to": 7777}
    assert api_manager.delete(f"/api/events/{event.id}/price-tiers/{tier.id}/").status_code == 204
    assert AuditLog.objects.filter(action="price_tier.deleted").count() == 1
    assert not PriceTier.objects.exists()


@pytest.mark.parametrize("a,b,ok", [
    ((T0, T1), (T1, T2), True),            # adjacent
    ((T0, T1), (T0 + timedelta(days=1), T2), False),
    ((T0, None), (T1, T2), False),         # open-ended covers later
    ((T1, None), (T0, T1), True),
    ((T1, None), (T0, None), False),
    ((T0, T2), (T0 + timedelta(days=1), T1), False),  # contained
])
def test_overlap_rule(api_manager, event, section, a, b, ok):
    PriceTierFactory(event=event, section=section, valid_from=a[0], valid_until=a[1])
    r = api_manager.post(f"/api/events/{event.id}/price-tiers/",
                         body(section, valid_from=b[0].isoformat(), valid_until=b[1].isoformat() if b[1] else None), **J)
    assert r.status_code == (201 if ok else 400)


def test_overlap_ignored_across_sections(api_manager, event, section, venue):
    other = SectionFactory(venue=venue)
    PriceTierFactory(event=event, section=section, valid_from=T0)
    assert api_manager.post(f"/api/events/{event.id}/price-tiers/", body(other), **J).status_code == 201


def test_update_overlap_rejected_but_self_excluded(api_manager, event, section):
    a = PriceTierFactory(event=event, section=section, valid_from=T0, valid_until=T1)
    PriceTierFactory(event=event, section=section, valid_from=T1)
    assert api_manager.patch(f"/api/events/{event.id}/price-tiers/{a.id}/", {"price_cents": 1}, **J).status_code == 200
    r = api_manager.patch(f"/api/events/{event.id}/price-tiers/{a.id}/", {"valid_until": T2.isoformat()}, **J)
    assert r.status_code == 400


def test_invalid_window_and_price(api_manager, event, section):
    url = f"/api/events/{event.id}/price-tiers/"
    assert api_manager.post(url, body(section, valid_until="2026-12-31T00:00Z"), **J).status_code == 400
    assert api_manager.post(url, body(section, price_cents=-1), **J).status_code == 400


def test_foreign_section_rejected(api_manager, event, foreign_section):
    assert api_manager.post(f"/api/events/{event.id}/price-tiers/", body(foreign_section), **J).status_code == 400
    assert not PriceTier.objects.exists()


def test_section_of_other_venue_rejected(api_manager, event, org):
    wrong = SectionFactory(venue__organization=org)
    assert api_manager.post(f"/api/events/{event.id}/price-tiers/", body(wrong), **J).status_code == 400
    assert not PriceTier.objects.exists()


def test_tiers_under_foreign_event_404(api_manager, foreign_event, foreign_section):
    url = f"/api/events/{foreign_event.id}/price-tiers/"
    assert api_manager.get(url).status_code == 404
    assert api_manager.post(url, body(foreign_section), **J).status_code == 404
    assert not PriceTier.objects.exists()


def test_tier_of_other_event_not_reachable(api_manager, event, org, section):
    from tests.factories import EventFactory
    other_event = EventFactory(venue=event.venue)
    tier = PriceTierFactory(event=other_event, section=section)
    assert api_manager.get(f"/api/events/{event.id}/price-tiers/{tier.id}/").status_code == 404


def test_tiers_need_manage_catalog(api_box_office, event):
    assert api_box_office.get(f"/api/events/{event.id}/price-tiers/").status_code == 403


def test_foreign_tier_patch_and_delete_404_unchanged(api_manager, foreign_event, foreign_section):
    tier = PriceTierFactory(event=foreign_event, section=foreign_section, price_cents=1234)
    url = f"/api/events/{foreign_event.id}/price-tiers/{tier.id}/"
    assert api_manager.patch(url, {"price_cents": 1}, **J).status_code == 404
    assert api_manager.delete(url).status_code == 404
    tier.refresh_from_db()
    assert tier.price_cents == 1234
    assert not AuditLog.objects.filter(action__startswith="price_tier.").exists()


def test_own_event_with_foreign_tier_id_404_unchanged(api_manager, event, foreign_event, foreign_section):
    tier = PriceTierFactory(event=foreign_event, section=foreign_section, price_cents=1234)
    url = f"/api/events/{event.id}/price-tiers/{tier.id}/"
    assert api_manager.patch(url, {"price_cents": 1}, **J).status_code == 404
    assert api_manager.delete(url).status_code == 404
    tier.refresh_from_db()
    assert tier.price_cents == 1234


def test_noop_update_writes_no_audit(api_manager, event, section):
    tier = PriceTierFactory(event=event, section=section, price_cents=5000, valid_from=T0)
    r = api_manager.patch(f"/api/events/{event.id}/price-tiers/{tier.id}/", {"price_cents": 5000}, **J)
    assert r.status_code == 200
    assert not AuditLog.objects.filter(action="price_tier.updated").exists()
