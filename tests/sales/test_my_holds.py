from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.sales.models import Hold

URL = "/api/public/holds/"


def _hold(client, e, seats):
    r = client.post(f"/api/public/events/{e.id}/holds/", {"seat_ids": seats[:2]}, format="json")
    assert r.status_code == 201, r.content
    return r.json()


@pytest.mark.usefixtures("require_buyer")
def test_lists_only_my_active_holds_with_event(api_buyer, api_buyer2, e, seats):
    mine = _hold(api_buyer, e, seats)
    _hold(api_buyer2, e, seats[2:])
    r = api_buyer.get(URL)
    assert r.status_code == 200
    body = r.json()
    assert [h["token"] for h in body] == [mine["token"]]
    assert body[0]["event_id"] == e.id and body[0]["event_name"] == e.name
    assert len(body[0]["items"]) == 2 and body[0]["total_cents"] == mine["total_cents"]


@pytest.mark.usefixtures("require_buyer")
def test_expired_hidden_unless_all(api_buyer, e, seats):
    mine = _hold(api_buyer, e, seats)
    Hold.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert api_buyer.get(URL).json() == []
    body = api_buyer.get(URL, {"all": "1"}).json()
    assert [(h["token"], h["status"]) for h in body] == [(mine["token"], "expired")]


def test_needs_verified_buyer_even_with_switch_off(api_unverified_buyer, api_owner):
    assert APIClient().get(URL).status_code == 401
    r = api_unverified_buyer.get(URL)
    assert r.status_code == 403 and r.json()["code"] == "email_not_verified"
    assert api_owner.get(URL).status_code == 403


@pytest.mark.usefixtures("require_buyer")
def test_query_count_does_not_grow_with_holds(api_buyer, e, seats, django_assert_max_num_queries):
    _hold(api_buyer, e, seats)
    with django_assert_max_num_queries(6):
        assert api_buyer.get(URL, {"all": "1"}).status_code == 200
