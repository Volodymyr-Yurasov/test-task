import pytest
from django.db import IntegrityError, transaction

from apps.catalog.models import Event, Seat, Section, Venue
from tests.factories import SectionFactory

J = {"format": "json"}


def test_create_event_with_foreign_venue_is_rejected(api_manager, foreign_venue):
    r = api_manager.post("/api/events/", {"venue": foreign_venue.id, "name": "X", "starts_at": "2027-01-01T20:00Z"}, **J)
    assert r.status_code == 400 and not Event.objects.filter(name="X").exists()


def test_create_event_ignores_client_organization_and_status(api_manager, org, other_org, venue):
    r = api_manager.post("/api/events/", {"venue": venue.id, "name": "E", "starts_at": "2027-01-01T20:00Z",
                                          "organization": other_org.id, "status": "on_sale"}, **J)
    assert r.status_code == 201
    e = Event.objects.get(name="E")
    assert e.organization == org and e.status == Event.Status.DRAFT


def test_get_foreign_event_by_id_is_404(api_owner, foreign_event):
    assert api_owner.get(f"/api/events/{foreign_event.id}/").status_code == 404


def test_list_only_own_venues(api_manager, venue, foreign_venue):
    r = api_manager.get("/api/venues/")
    assert [v["id"] for v in r.json()["results"]] == [venue.id]


@pytest.mark.parametrize("client", ["api_box_office", "api_analyst"])
def test_catalog_requires_manage_catalog(request, client, venue):
    c = request.getfixturevalue(client)
    assert c.get("/api/venues/").status_code == 403
    assert c.post("/api/venues/", {"name": "V"}, **J).status_code == 403


def test_venue_crud_and_foreign_update_404(api_manager, venue, foreign_venue):
    assert api_manager.post("/api/venues/", {"name": "New"}, **J).status_code == 201
    assert api_manager.patch(f"/api/venues/{venue.id}/", {"name": "Renamed"}, **J).status_code == 200
    venue.refresh_from_db()
    assert venue.name == "Renamed"
    assert api_manager.patch(f"/api/venues/{foreign_venue.id}/", {"name": "Z"}, **J).status_code == 404
    assert api_manager.delete(f"/api/venues/{foreign_venue.id}/").status_code == 404


def test_delete_venue_with_events_is_409(api_manager, event):
    assert api_manager.delete(f"/api/venues/{event.venue_id}/").status_code == 409


def test_section_rows_generate_seats(api_manager, venue):
    r = api_manager.post(f"/api/venues/{venue.id}/sections/",
                         {"name": "Stalls", "kind": "seated", "rows": [{"row": "A", "seats": 3}, {"row": "B", "seats": 2}]}, **J)
    assert r.status_code == 201
    assert Seat.objects.filter(section__venue=venue).count() == 5
    seat = Seat.objects.get(section__venue=venue, row="B", number=2)
    assert seat.organization == venue.organization
    assert r.json()["seat_count"] == 5


def test_section_seats_use_bulk_create(api_manager, venue, django_assert_max_num_queries):
    with django_assert_max_num_queries(12):
        r = api_manager.post(f"/api/venues/{venue.id}/sections/",
                             {"name": "Big", "kind": "seated", "rows": [{"row": "A", "seats": 200}]}, **J)
    assert r.status_code == 201 and Seat.objects.count() == 200


@pytest.mark.parametrize("body", [
    {"name": "S", "kind": "seated"},                                                   # no rows
    {"name": "S", "kind": "seated", "rows": []},
    {"name": "S", "kind": "seated", "rows": [{"row": "A", "seats": 2}], "capacity": 5},  # capacity on seated
    {"name": "S", "kind": "seated", "rows": [{"row": "A", "seats": 0}]},
    {"name": "S", "kind": "seated", "rows": [{"row": "A", "seats": 2}, {"row": "A", "seats": 2}]},
    {"name": "S", "kind": "general"},                                                  # no capacity
    {"name": "S", "kind": "general", "capacity": 0},
    {"name": "S", "kind": "general", "capacity": 10, "rows": [{"row": "A", "seats": 2}]},
])
def test_section_validation(api_manager, venue, body):
    r = api_manager.post(f"/api/venues/{venue.id}/sections/", body, **J)
    assert r.status_code == 400
    assert not Section.objects.exists() and not Seat.objects.exists()


def test_general_section_has_no_seats(api_manager, venue):
    r = api_manager.post(f"/api/venues/{venue.id}/sections/", {"name": "Pit", "kind": "general", "capacity": 300}, **J)
    assert r.status_code == 201 and Seat.objects.count() == 0 and r.json()["capacity"] == 300


def test_sections_under_foreign_venue_404(api_manager, foreign_venue, foreign_section):
    assert api_manager.get(f"/api/venues/{foreign_venue.id}/sections/").status_code == 404
    assert api_manager.post(f"/api/venues/{foreign_venue.id}/sections/", {"name": "P", "kind": "general", "capacity": 5}, **J).status_code == 404
    assert api_manager.get(f"/api/venues/{foreign_venue.id}/sections/{foreign_section.id}/").status_code == 404


def test_section_nested_lists_only_that_venue(api_manager, venue, section, org):
    other = SectionFactory(venue=SectionFactory(venue__organization=org).venue)
    r = api_manager.get(f"/api/venues/{venue.id}/sections/")
    assert [s["id"] for s in r.json()["results"]] == [section.id]
    assert api_manager.get(f"/api/venues/{venue.id}/sections/{other.id}/").status_code == 404


def test_section_ignores_client_organization(api_manager, venue, other_org):
    r = api_manager.post(f"/api/venues/{venue.id}/sections/",
                         {"name": "P", "kind": "general", "capacity": 5, "organization": other_org.id}, **J)
    assert r.status_code == 201
    assert Section.objects.get(pk=r.json()["id"]).organization == venue.organization


def test_db_check_general_requires_capacity(venue):
    with pytest.raises(IntegrityError), transaction.atomic():
        Section.objects.create(organization=venue.organization, venue=venue, name="x", kind="general", capacity=None)


def test_seat_unique_in_section(section):
    Seat.objects.create(organization=section.organization, section=section, row="A", number=1)
    with pytest.raises(IntegrityError), transaction.atomic():
        Seat.objects.create(organization=section.organization, section=section, row="A", number=1)


def test_event_venue_immutable_on_update(api_manager, event, venue, org):
    other_venue = Venue.objects.create(organization=org, name="Other")
    r = api_manager.patch(f"/api/events/{event.id}/", {"venue": other_venue.id, "name": "N"}, **J)
    assert r.status_code == 200
    event.refresh_from_db()
    assert event.venue_id == venue.id and event.name == "N"


def test_duplicate_section_name_create_is_400(api_manager, venue, section):
    r = api_manager.post(f"/api/venues/{venue.id}/sections/", {"name": section.name, "kind": "general", "capacity": 5}, **J)
    assert r.status_code == 400 and "name" in r.json()
    assert Section.objects.filter(venue=venue).count() == 1


def test_same_section_name_in_other_venue_ok(api_manager, org, section):
    from tests.factories import VenueFactory
    v2 = VenueFactory(organization=org)
    r = api_manager.post(f"/api/venues/{v2.id}/sections/", {"name": section.name, "kind": "general", "capacity": 5}, **J)
    assert r.status_code == 201


def test_duplicate_section_name_rename_is_400(api_manager, venue, section):
    other = SectionFactory(venue=venue)
    r = api_manager.patch(f"/api/venues/{venue.id}/sections/{other.id}/", {"name": section.name}, **J)
    assert r.status_code == 400
    other.refresh_from_db()
    assert other.name != section.name and Section.objects.filter(venue=venue).count() == 2
    # renaming to its own name is fine
    assert api_manager.patch(f"/api/venues/{venue.id}/sections/{other.id}/", {"name": other.name}, **J).status_code == 200


def test_foreign_section_patch_404_unchanged(api_manager, foreign_venue, foreign_section, venue):
    name = foreign_section.name
    assert api_manager.patch(f"/api/venues/{foreign_venue.id}/sections/{foreign_section.id}/", {"name": "x"}, **J).status_code == 404
    assert api_manager.patch(f"/api/venues/{venue.id}/sections/{foreign_section.id}/", {"name": "x"}, **J).status_code == 404
    foreign_section.refresh_from_db()
    assert foreign_section.name == name


def test_section_list_query_count_constant(api_manager, venue, django_assert_max_num_queries):
    for i in range(6):
        api_manager.post(f"/api/venues/{venue.id}/sections/",
                         {"name": f"S{i}", "kind": "seated", "rows": [{"row": "A", "seats": 2}]}, **J)
    with django_assert_max_num_queries(6):
        r = api_manager.get(f"/api/venues/{venue.id}/sections/")
    assert [s["seat_count"] for s in r.json()["results"]] == [2] * 6
