"""Creates the load-test event (exactly 100 seats, on sale) in organization seed-alpha and writes
loadtest/event.json for the locustfile. Additive: every run creates a new venue/event.

    docker compose exec -T web python loadtest/setup_event.py
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

from django.contrib.auth import get_user_model  # noqa: E402

from apps.catalog.models import Event, PriceTier, Section, Venue  # noqa: E402
from apps.catalog.services import create_section, transition_event  # noqa: E402
from apps.tenancy.models import Organization  # noqa: E402

org = Organization.objects.get(slug="seed-alpha")  # run `manage.py seed` first
owner = get_user_model().objects.get(username="alpha-owner")
venue = Venue.objects.create(organization=org, name="Load test hall")
section = create_section(venue, name="Hall", kind=Section.Kind.SEATED, capacity=None,
                         rows=[{"row": f"R{i}", "seats": 10} for i in range(1, 11)])  # 10 x 10 = 100 seats
event = Event.objects.create(organization=org, venue=venue, name="Load test event",
                             starts_at=datetime.now(timezone.utc) + timedelta(days=30))
PriceTier.objects.create(organization=org, event=event, section=section, price_cents=3000,
                         valid_from=datetime(2020, 1, 1, tzinfo=timezone.utc))
transition_event(event, Event.Status.PUBLISHED, owner)
transition_event(event, Event.Status.ON_SALE, owner)
seat_ids = list(section.seats.order_by("id").values_list("id", flat=True))
assert len(seat_ids) == 100
out = Path(__file__).parent / "event.json"
out.write_text(json.dumps({"event_id": event.id, "seat_ids": seat_ids}))
print(f"event {event.id} with {len(seat_ids)} seats -> {out}")
