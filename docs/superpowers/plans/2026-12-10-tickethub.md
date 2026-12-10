# TicketHub Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build TicketHub, a ticket-selling backend shared by many organizations. Seats must never be sold twice, payments must never be lost, and no organization may see another's data.

**Architecture:** One Django 5 project made of small apps that each own a domain (`tenancy`, `catalog`, `inventory`, `sales`, `promos`, `payments`, `refunds`, `boxoffice`, `reports`, `common`). Business rules live in plain service modules. Views and serializers stay thin. Concurrency is enforced by PostgreSQL row locks (`SELECT … FOR UPDATE`), transaction-scoped advisory locks and partial unique constraints, so it holds across any number of gunicorn workers and containers. Celery with Redis handles hold expiry, refunds, exports and emails. A separate `fake-psp` service (FastAPI) mocks the payment provider and deliberately misbehaves.

**Tech Stack:** Python 3.12, Django 5.1, DRF, drf-spectacular, PostgreSQL 16, Celery 5 + Redis 7, pytest + pytest-django + factory_boy + pytest-cov, python-json-logger, gunicorn, uv, Docker Compose, Locust, FastAPI + httpx (fake-psp).

**Spec:** `тестове-1.md` (repo root). Executors read the spec and this plan together.

## Global Constraints

- Python 3.12, Django 5.x, DRF, PostgreSQL 16, Celery + Redis, pytest + pytest-django, Docker Compose. All are mandatory.
- Money is stored as **integer cents** (`BigIntegerField`, suffix `_cents`). Calculations use `Decimal`. `float` must never touch money. Any float in money code fails the task automatically. Currency is always `EUR`.
- Rounding is `ROUND_HALF_UP`, applied **per line (per ticket)**. The order total equals the sum of its lines to the cent.
- Every tenant-owned model has a direct `organization` FK and is read only through `Model.objects.for_org(org)`. If the user has no membership in the organization named by `X-Organization`, or the object belongs to another organization, the response is `404`, never `403`.
- A hold lasts 10 minutes. A buyer may have at most 1 active hold per event and at most 8 seats per hold. A hold is all-or-nothing.
- Platform fee is 5% of the ticket amount after discount, with a minimum of 1.00 EUR (100 cents) per ticket. VAT is 21%, calculated separately on tickets and on the fee.
- Webhooks are signed with HMAC-SHA256. Anything with a timestamp older than 5 minutes (300 s) is rejected.
- A manager can refund at most 500 EUR (50 000 cents) per refund. The platform fee is refunded only when the organizer cancels the event, or in an automatic late-payment refund.
- The sales report endpoint may run at most 6 SQL queries. The CSV export streams and supports up to 500k rows.
- `docker compose up` starts: web (gunicorn, ≥2 workers), worker, beat, postgres, redis, fake-psp.
- Every migration is reversible. Indexes added to large tables use `AddIndexConcurrently` with `atomic = False`.
- Logs are JSON and carry `request_id`, which is passed on into Celery tasks.
- Public hold and order endpoints are rate-limited through a Redis-backed cache, so the limit is shared across workers.
- Business-logic coverage is ≥ 85% for `sales`, `promos`, `payments`, `refunds` and `inventory`.
- Commit after every task. Conventional commit messages. Git history is graded.

## Review Focus

1. **FK injection across tenants in write payloads.** If a client posts `venue`, `section`, `event` or `seat_ids` that belong to another organization, the API returns 400/404 and creates nothing. Tested in Task 2 and Task 4.
2. **Malformed hold requests.** Duplicate `seat_ids`, seats from another venue, a numbered seat ID sent for a fan-zone section, or quantity ≤ 0 must return 400 and change no inventory. Tested in Task 4.
3. **Buyer email case and whitespace.** `" Ann@X.com"` and `"ann@x.com"` are the same buyer for the 1-hold and 8-seat limits. Tested in Task 5.
4. **Two concurrent refunds of the same ticket.** Exactly one succeeds and money is never returned twice. Tested in Task 12.
5. **A webhook whose amount or session doesn't match our Payment** (forged or stale data under a valid signature). It is recorded, answered with `200 {"outcome": "ignored_mismatch"}`, and changes no order. Tested in Task 10.

---

## Time budget (16 h)

| Day | Tasks | Notes |
|---|---|---|
| 1 (~8 h) | 0–8 | The core: tenancy, holds and concurrency, pricing, promo codes, checkout. Must be solid before the change request arrives. |
| 2 (~8 h) | 9–19 | Payments, refunds, box office, reports, admin, seed data, load test, documentation. Keep about 1.5 h for the change request. |

## File structure

```
config/            settings.py, urls.py, celery.py, wsgi.py
apps/common/       money.py, audit.py (AuditLog + record()), logging.py, throttles.py
apps/tenancy/      models.py (Organization, Membership, Role, TenantModel, TenantQuerySet),
                   permissions.py (ACTIONS, RoleAllowed), views.py (TenantViewMixin, members API),
                   fields.py (TenantPrimaryKeyRelatedField)
apps/catalog/      models.py (Venue, Section, Seat, Event, PriceTier), services.py, views.py, serializers.py
apps/inventory/    models.py (EventSeat, EventSection), services.py, exceptions.py
apps/sales/        models.py (Hold, HoldItem, Order, OrderItem), holds.py, pricing.py, checkout.py,
                   tasks.py, views_public.py, views.py, admin.py
apps/promos/       models.py (PromoCode, PromoReservation), services.py, views.py
apps/payments/     models.py (Payment, WebhookEvent), psp_client.py, signature.py, services.py, views.py, tasks.py
apps/refunds/      models.py (Refund, RefundItem, EventCancellationJob), services.py, tasks.py, views.py
apps/boxoffice/    models.py (CashierShift), services.py, views.py
apps/reports/      models.py (ExportJob), sales.py, exports.py, tasks.py, views.py
apps/*/management/commands/seed.py   (in sales)
fake_psp/          app.py, Dockerfile, pyproject.toml
loadtest/          locustfile.py
http/              tenancy.http, catalog.http, public.http, boxoffice.http, reports.http
tests/<app>/       one test package per app; tests/conftest.py, tests/factories.py
docs/              load-test.md
README.md DECISIONS.md AI_LOG.md Makefile Dockerfile docker-compose.yml .env.example
```

Test command used throughout: `make test T=<path>` → `docker compose run --rm web pytest <path> -v`.

---

### Task 0: Repository skeleton, Docker Compose, test harness, JSON logging

**Files:**
- Create: `pyproject.toml`, `Dockerfile`, `docker-compose.yml`, `.env.example`, `Makefile`, `.gitignore`, `config/{settings,urls,celery,wsgi}.py`, `apps/common/{logging,audit,money}.py`, `apps/common/models.py`, `tests/conftest.py`, `tests/common/test_logging.py`, `tests/common/test_money.py`, `AI_LOG.md`

**Interfaces:**
- Produces: `apps.common.money.round_cents(value: Decimal) -> int` (ROUND_HALF_UP to a whole cent), `percent_of(cents: int, rate: Decimal) -> int`, `CURRENCY = "EUR"`; `apps.common.logging.request_id_var: ContextVar[str]`, `RequestIdMiddleware` (reads `X-Request-ID` or generates a uuid4 hex, echoes it in the response header); `apps.common.audit.record(action: str, obj: Model, *, actor=None, data: dict | None = None) -> AuditLog` (organization taken from `obj.organization`); `AuditLog(organization, actor, action, entity_type, entity_id, data: JSONField, created_at)`.

- [ ] **Step 1:** Run `git init`, add a `.gitignore`, and create `AI_LOG.md` (date, tool, prompt summary, what was accepted or rejected). Keep adding to it in every task.
- [ ] **Step 2:** Set up the uv project with the dependencies listed in Tech Stack. In `settings.py`, read `DATABASE_URL`, `REDIS_URL`, `PSP_BASE_URL`, `PSP_WEBHOOK_SECRET`, `EXPORT_ROOT` and `THROTTLE_HOLDS` from the environment. Set `CACHES` to Redis. Set the DRF default auth to Session + Token and the default pagination to 50.
- [ ] **Step 3:** Write `docker-compose.yml` with these services: `postgres:16` (command `postgres -c max_connections=200`), `redis:7`, `web` (`gunicorn config.wsgi -w 3 -b 0.0.0.0:8000`), `worker` (`celery -A config worker`), `beat` (`celery -A config beat`), and `fake-psp` (stub for now, real in Task 9). Add an `exports` volume mounted at `EXPORT_ROOT`. Makefile targets: `up`, `migrate`, `test`, `cov`, `seed`, `loadtest`.
- [ ] **Step 4: Write the failing tests**

```python
def test_round_cents_is_half_up():
    assert round_cents(Decimal("2.5")) == 3 and round_cents(Decimal("-2.5")) == -3
    assert percent_of(1050, Decimal("0.05")) == 53   # 52.5 -> 53

def test_request_id_is_echoed_and_logged(client, caplog):
    r = client.get("/healthz", HTTP_X_REQUEST_ID="abc123")
    assert r["X-Request-ID"] == "abc123"
    assert any(getattr(rec, "request_id", None) == "abc123" for rec in caplog.records)

def test_request_id_propagates_to_celery_task(settings):
    settings.CELERY_TASK_ALWAYS_EAGER = True
    request_id_var.set("xyz")
    assert echo_request_id.delay().get() == "xyz"   # test-only task in apps.common.tasks
```

- [ ] **Step 5:** Run `make test T=tests/common`. Expected: FAIL (the modules don't exist yet).
- [ ] **Step 6:** Implement the money helpers, `RequestIdMiddleware`, a `RequestIdFilter` that adds `request_id` to every log record, and the `python-json-logger` formatter in `LOGGING`. Add a `/healthz` view. Connect Celery signals: `before_task_publish` puts `request_id` into the task headers, and `task_prerun` sets `request_id_var` from them. Add the `AuditLog` model and the `record()` function.
- [ ] **Step 7:** Run `make test T=tests/common`. Expected: PASS. Run `docker compose up -d && curl localhost:8000/healthz`. Expected: `{"status":"ok"}`.
- [ ] **Step 8:** Commit with `chore: bootstrap project, compose stack, json logging with request_id`.

---

### Task 1: Tenancy core (organizations, memberships, isolation at the queryset level, 404 semantics)

**Files:**
- Create: `apps/tenancy/{models,permissions,views,fields,serializers,urls}.py`, `tests/factories.py`, `tests/tenancy/test_isolation.py`, `tests/tenancy/test_members.py`

**Interfaces:**
- Produces:
  - `Role` TextChoices: `OWNER="owner"`, `MANAGER="manager"`, `BOX_OFFICE="box_office"`, `ANALYST="analyst"`.
  - `Organization(slug unique, name)`; `Membership(user, organization, role)` with unique `(user, organization)`.
  - `TenantQuerySet.for_org(org) -> QuerySet`. `TenantModel` is abstract, with `organization = FK(Organization, PROTECT)` and `objects = TenantQuerySet.as_manager()`.
  - `ACTIONS: dict[str, frozenset[Role]]` = `manage_catalog`, `publish_event`, `manage_promos` → {owner, manager}; `box_office_sale` → {owner, manager, box_office}; `refund` → {owner, manager}; `reports` → {owner, manager, analyst}; `manage_members` → {owner}.
  - `TenantViewMixin`: class attributes `tenant_model` and `required_action: str | dict[str, str]` (keyed by HTTP method or by DRF action name). In `initial()` it resolves `request.organization` and `request.membership` from `X-Organization` with **one query** (`Membership.objects.select_related("organization")`). It raises `NotFound` when the header is missing or there is no membership. `get_queryset()` returns `tenant_model.objects.for_org(request.organization)`.
  - `RoleAllowed` (DRF permission): returns 403 when the member's role is not in `ACTIONS[action]`. This is correct because the user is a member, so the organization's existence is already known to them.
  - `TenantPrimaryKeyRelatedField(model)`: its queryset is `model.objects.for_org(context["request"].organization)`.
  - Members API: `/api/members/` (list, create, update role, delete). Requires `manage_members`. Removing or demoting the last owner returns 400.

- [ ] **Step 1: Write the failing tests**

```python
def test_missing_header_or_non_member_gets_404(api, user, other_org):
    assert api(user).get("/api/members/").status_code == 404
    assert api(user, org=other_org).get("/api/members/").status_code == 404

def test_unknown_slug_and_foreign_slug_look_identical(api, user):
    a = api(user, org_slug="nope").get("/api/members/")
    b = api(user, org_slug=foreign_org.slug).get("/api/members/")
    assert a.status_code == b.status_code == 404 and a.json() == b.json()

def test_for_org_never_returns_foreign_rows(org, other_org):
    MembershipFactory(organization=other_org)
    assert all(m.organization_id == org.id for m in Membership.objects.for_org(org))

def test_cannot_remove_last_owner(api_owner, owner_membership):
    assert api_owner.delete(f"/api/members/{owner_membership.id}/").status_code == 400
```

- [ ] **Step 2:** Run `make test T=tests/tenancy`. Expected: FAIL.
- [ ] **Step 3:** Implement everything listed under Interfaces. The `api(user, org=…)` fixture in `tests/conftest.py` returns an `APIClient` that is `force_authenticate`d and sends the `X-Organization` header. Also add the fixtures `org`, `other_org`, and `member(role)`, which builds a client for a given role.
- [ ] **Step 4:** Run `make test T=tests/tenancy`. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(tenancy): organizations, memberships, queryset isolation, 404 for non-members`.

---

### Task 2: Catalog (venues, sections, seats, events, price tiers, event status machine)

**Files:**
- Create: `apps/catalog/{models,services,serializers,views,urls}.py`, `tests/catalog/test_catalog_api.py`, `tests/catalog/test_event_transitions.py`, `tests/catalog/test_price_tiers.py`

**Interfaces:**
- Consumes: `TenantModel`, `TenantViewMixin`, `TenantPrimaryKeyRelatedField`, `audit.record`.
- Produces:
  - `Venue(org, name)`.
  - `Section(org, venue, name, kind: Section.Kind.SEATED|GENERAL, capacity: int null)`. `capacity` is required when `kind == GENERAL`, enforced by a CheckConstraint.
  - `Seat(org, section, row: str, number: int)` with unique `(section, row, number)`.
  - `Event(org, venue, name, starts_at, status)`. `Event.Status`: `DRAFT, PUBLISHED, ON_SALE, SOLD_OUT, FINISHED, CANCELLED`.
  - `PriceTier(org, event, section, price_cents, valid_from, valid_until null)`.
  - `ALLOWED_TRANSITIONS = {draft:{published,cancelled}, published:{on_sale,cancelled}, on_sale:{sold_out,finished,cancelled}, sold_out:{on_sale,finished,cancelled}}`.
  - `transition_event(event, to: str, actor) -> Event`. It locks the row and raises `InvalidTransition`. On `→ published` it calls `inventory.services.build_event_inventory(event)` (Task 3). On `→ cancelled` it calls the hook `refunds.services.start_event_cancellation(event, actor)`. That hook is a no-op until Task 13.
  - `unit_price_at(event_id: int, section_id: int, at: datetime) -> int`. It picks the tier where `valid_from <= at < valid_until` (null means open-ended), with the latest `valid_from` winning. It raises `NoPriceTier`.
  - Endpoints, all requiring `manage_catalog`: `/api/venues/`; `/api/venues/{id}/sections/` (create accepts `rows: [{"row": "A", "seats": 20}]` and bulk-creates the seats); `/api/events/`; `/api/events/{id}/price-tiers/`. `POST /api/events/{id}/{publish|start-sales|finish|cancel}/` requires `publish_event`.

- [ ] **Step 1: Write the failing tests**

```python
def test_create_event_with_foreign_venue_is_rejected(api_manager, foreign_venue):   # Review Focus 1
    r = api_manager.post("/api/events/", {"venue": foreign_venue.id, "name": "X", "starts_at": "2027-01-01T20:00Z"})
    assert r.status_code == 400 and not Event.objects.filter(name="X").exists()

def test_get_foreign_event_by_id_is_404(api_owner, foreign_event):
    assert api_owner.get(f"/api/events/{foreign_event.id}/").status_code == 404

def test_section_rows_generate_seats(api_manager, venue):
    api_manager.post(f"/api/venues/{venue.id}/sections/", {"name": "Stalls", "kind": "seated", "rows": [{"row": "A", "seats": 3}]}, format="json")
    assert Seat.objects.filter(section__venue=venue).count() == 3

@pytest.mark.parametrize("frm,to,ok", [("draft","on_sale",False), ("draft","published",True), ("finished","cancelled",False)])
def test_transitions(event_factory, frm, to, ok): ...

def test_early_bird_price_switches_at_boundary(event, section):
    PriceTierFactory(event=event, section=section, price_cents=3000, valid_from=T0, valid_until=T1)
    PriceTierFactory(event=event, section=section, price_cents=4500, valid_from=T1)
    assert unit_price_at(event.id, section.id, T1 - timedelta(seconds=1)) == 3000
    assert unit_price_at(event.id, section.id, T1) == 4500

def test_no_price_tier_raises(event, section):
    with pytest.raises(NoPriceTier): unit_price_at(event.id, section.id, T0)
```

- [ ] **Step 2:** Run `make test T=tests/catalog`. Expected: FAIL.
- [ ] **Step 3:** Implement the models, migrations, services, serializers (using `TenantPrimaryKeyRelatedField` for every FK) and viewsets.
- [ ] **Step 4:** Run `make test T=tests/catalog`. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(catalog): venues, sections, seats, events with status machine, time-based price tiers`.

---

### Task 3: Inventory per event (the concurrency primitive)

**Files:**
- Create: `apps/inventory/{models,services,exceptions}.py`, `tests/inventory/test_inventory.py`

**Interfaces:**
- Produces:
  - `EventSeat(org, event, seat, section, status: AVAILABLE|HELD|SOLD, hold FK(sales.Hold) null, held_until null)` with unique `(event, seat)`.
  - `EventSection(org, event, section, capacity, sold_count)`, with unique `(event, section)` and `CheckConstraint(sold_count <= capacity AND sold_count >= 0)`. One row per section of the event's venue. For seated sections, `capacity` = number of seats.
  - `build_event_inventory(event) -> None`. Idempotent. Uses `bulk_create(batch_size=2000, ignore_conflicts=True)`.
  - `claim_seats(event, seat_ids: list[int], now, *, ignore_hold_id=None) -> list[EventSeat]`. Must run inside `transaction.atomic()`. It runs `select_for_update()` on `EventSeat` rows for `(event, seat_id__in)` **ordered by id** to prevent deadlocks. A seat counts as free if `AVAILABLE`, or `HELD` with `held_until <= now`, or held by `ignore_hold_id`. If any seat is not free, or an ID doesn't exist for this event, it raises `SeatsUnavailable(unavailable_ids)`. It does not mutate anything; the caller sets the status.
  - `claim_general_admission(event, section_id, quantity, now, *, ignore_hold_id=None) -> EventSection`. It locks the `EventSection` row and computes `free = capacity - sold_count - Σ active hold quantities (held_until > now, excluding ignore_hold_id)`. It raises `CapacityExceeded(section_id, free)`.
  - `mark_sold(event_seats, order_items)`, `release_sold_seat(event_seat)`, and `adjust_sold_count(event_section, delta)`.
- `EventSeat` and `EventSection` belong to the organization, but no tenant view exposes them directly.

- [ ] **Step 1: Write the failing tests**

```python
def test_build_inventory_is_idempotent(published_event_5_seats):
    build_event_inventory(e); build_event_inventory(e)
    assert EventSeat.objects.filter(event=e).count() == 5

def test_expired_hold_counts_as_free(event_seat_held_expired, now):
    with transaction.atomic(): assert claim_seats(e, [seat.id], now)

def test_unknown_seat_id_is_unavailable(e, now):
    with transaction.atomic(), pytest.raises(SeatsUnavailable): claim_seats(e, [999999], now)

def test_db_rejects_oversold_ga(ga_section):
    with pytest.raises(IntegrityError): EventSection.objects.filter(pk=ga_section.pk).update(sold_count=F("capacity") + 1)
```

- [ ] **Step 2:** Run `make test T=tests/inventory`. Expected: FAIL.
- [ ] **Step 3:** Implement as specified.
- [ ] **Step 4:** Run `make test T=tests/inventory`. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(inventory): per-event seat/section inventory with row-lock claims`.

---

### Task 4: Holds (atomic creation, the 50-thread concurrency test, public endpoint, rate limiting)

**Files:**
- Create: `apps/sales/models.py` (Hold, HoldItem), `apps/sales/holds.py`, `apps/sales/views_public.py`, `apps/common/throttles.py`, `tests/sales/test_holds.py`, `tests/sales/test_hold_concurrency.py`

**Interfaces:**
- Consumes: `claim_seats`, `claim_general_admission`, `unit_price_at`.
- Produces:
  - `Hold(org, event, public_token: UUID unique, buyer_email, status: ACTIVE|CONVERTED|EXPIRED|RELEASED, expires_at, created_at)`.
  - `HoldItem(hold, section, event_seat null, quantity, unit_price_cents)`. For seated sections there is one row per seat with quantity 1. For fan zones there is one row per section.
  - `HOLD_TTL = timedelta(minutes=10)`, `MAX_SEATS_PER_HOLD = 8`.
  - `@dataclass GARequest(section_id: int, quantity: int)`.
  - `normalize_email(s) -> str` (strip, then lowercase).
  - `create_hold(event_id: int, buyer_email: str, seat_ids: list[int], general_admission: list[GARequest], now=None) -> Hold`. It raises `EventNotOnSale`, `InvalidHoldRequest` (400), `HoldLimitExceeded` (409), `SeatsUnavailable` / `CapacityExceeded` (409), or `NoPriceTier` (409).
  - `release_hold(hold, status=Hold.Status.RELEASED) -> None`.
  - Public endpoints with no tenant header:
    - `POST /api/public/events/{id}/holds/` with body `{buyer_email, seat_ids: [Seat.id], general_admission: [{section_id, quantity}]}`. Returns 201 with `{token, expires_at, items}`.
    - `GET /api/public/holds/{token}/`.
    - `DELETE /api/public/holds/{token}/`.
  - `HoldThrottle` / `OrderThrottle`: `ScopedRateThrottle` per IP, with rates from env (defaults `30/min`, `20/min`). The cache is Redis.

`create_hold` algorithm (the order matters, so it is pinned here):
1. Validate: no duplicate seat IDs, quantities ≥ 1, total tickets between 1 and 8, every seat belongs to a SEATED section of the event's venue, every GA section is GENERAL. Otherwise raise `InvalidHoldRequest`.
2. Inside `transaction.atomic()`:
   - Lock the event row (`FOR SHARE`) and check that it is `ON_SALE`.
   - Run `SELECT pg_advisory_xact_lock(hashtext('hold:' || event_id || ':' || email))`. This serializes the same buyer for the same event across containers.
   - Check that the buyer has no ACTIVE hold with `expires_at > now` for this event.
   - Run `claim_seats(…)` and then each `claim_general_admission(…)`.
   - Price every item with `unit_price_at(…, now)`.
   - Mark the EventSeats as `HELD` with `hold` and `held_until = now + HOLD_TTL`, then create the Hold and its HoldItems.
   - Any exception rolls back the whole transaction, which makes the hold all-or-nothing.

- [ ] **Step 1: Write the failing tests**

```python
# tests/sales/test_hold_concurrency.py  (MANDATORY test from the spec)
@pytest.mark.django_db(transaction=True)
def test_50_parallel_requests_for_same_2_seats_give_exactly_one_hold(on_sale_event, settings):
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "DEFAULT_THROTTLE_RATES": {"holds": None, "orders": None}}
    seat_ids = [s.seat_id for s in EventSeat.objects.filter(event=on_sale_event)[:2]]
    barrier = threading.Barrier(50)
    def attempt(i):
        try:
            c = APIClient(); barrier.wait()
            return c.post(f"/api/public/events/{on_sale_event.id}/holds/",
                          {"buyer_email": f"b{i}@x.io", "seat_ids": seat_ids}, format="json").status_code
        finally:
            connection.close()
    with ThreadPoolExecutor(max_workers=50) as ex:
        codes = list(ex.map(attempt, range(50)))
    assert codes.count(201) == 1 and codes.count(409) == 49
    assert EventSeat.objects.filter(event=on_sale_event, status="held").count() == 2
    assert Hold.objects.filter(event=on_sale_event).count() == 1

@pytest.mark.django_db(transaction=True)
def test_parallel_fan_zone_holds_never_exceed_capacity(ga_event_capacity_10):
    # 40 threads x 1 ticket -> exactly 10 x 201, then sum(active quantities) == 10

# tests/sales/test_holds.py
def test_hold_is_all_or_nothing(e, seats):        # seat B already held -> 409, seat A still AVAILABLE
def test_duplicate_seat_ids_rejected(e, seats):    # Review Focus 2 -> 400, no EventSeat changed
def test_seat_from_other_venue_rejected(e, foreign_seat)          # 400
def test_numbered_seat_in_ga_section_rejected / test_zero_quantity_rejected   # 400
def test_more_than_8_tickets_rejected(e)            # 7 seats + GA qty 2 -> 400
def test_hold_not_allowed_unless_on_sale(published_event)   # 409
def test_missing_price_tier_is_409_not_500(e)
def test_price_snapshot_taken_at_hold_time(e)       # tier changes after hold -> HoldItem.unit_price_cents unchanged
def test_hold_endpoint_is_throttled(settings)       # rate "2/min": third call -> 429
```

- [ ] **Step 2:** Run `make test T=tests/sales`. Expected: FAIL.
- [ ] **Step 3:** Implement as specified. Map the exceptions to HTTP codes in one DRF exception handler in `apps/common/exceptions.py`.
- [ ] **Step 4:** Run `make test T=tests/sales`. Expected: PASS. Then run the concurrency test 5 times in a row (`pytest --count=5` via pytest-repeat). Expected: 5/5 PASS.
- [ ] **Step 5:** Commit with `feat(holds): atomic row-locked holds, 50-thread concurrency test, throttling`.

---

### Task 5: Hold expiry (Celery beat plus checks on read) and buyer limits

**Files:**
- Modify: `apps/sales/holds.py`. Create: `apps/sales/tasks.py`, `tests/sales/test_hold_expiry.py`. Modify: `config/settings.py` (`CELERY_BEAT_SCHEDULE`).

**Interfaces:**
- Produces: `expire_due_holds(now=None, batch=500) -> int`. It selects `ACTIVE` holds with `expires_at <= now` using `FOR UPDATE SKIP LOCKED`, sets them to `EXPIRED`, sets their EventSeats (where `hold_id` matches and status is HELD) back to AVAILABLE, and releases their promo reservations (the hook is a no-op until Task 7). It also provides the Celery task `sales.expire_holds`, scheduled every 30 s.

- [ ] **Step 1: Write the failing tests**

```python
def test_expired_hold_does_not_block_without_beat(e, seats, freezer):   # read-side expiry
    create_hold(e.id, "a@x.io", [seats[0].id], []); freezer.tick(timedelta(minutes=10, seconds=1))
    assert create_hold(e.id, "b@x.io", [seats[0].id], [])     # succeeds, beat never ran

def test_expire_due_holds_frees_seats(e, seats, freezer):  # count == 1, seat AVAILABLE, hold EXPIRED

def test_second_active_hold_same_event_rejected_case_insensitive(e, seats):   # Review Focus 3
    create_hold(e.id, " Ann@X.com", [seats[0].id], [])
    with pytest.raises(HoldLimitExceeded): create_hold(e.id, "ann@x.com", [seats[1].id], [])

def test_new_hold_allowed_after_previous_expired(e, seats, freezer)

def test_expiry_does_not_touch_seat_rebooked_by_newer_hold(e, seats, freezer)
    # hold A expires lazily, hold B takes seat, beat runs -> seat stays HELD by B
```

- [ ] **Step 2:** Run `make test T=tests/sales/test_hold_expiry.py`. Expected: FAIL.
- [ ] **Step 3:** Implement as specified.
- [ ] **Step 4:** Run it again. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(holds): beat + read-side expiry, one active hold per buyer per event`.

---

### Task 6: Pricing service (a pure function, exact to the cent)

**Files:**
- Create: `apps/sales/pricing.py`, `tests/sales/test_pricing.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) PromoTerms(percent_off: Decimal | None, amount_off_cents: int | None)`. Exactly one of the two is set.
  - `@dataclass(frozen=True) PricedLine(unit_price_cents, discount_cents, net_cents, fee_cents, vat_ticket_cents, vat_fee_cents, total_cents)`.
  - `@dataclass(frozen=True) PricedOrder(lines: tuple[PricedLine, ...])` with summing properties `gross_cents, discount_cents, net_cents, fee_cents, vat_ticket_cents, vat_fee_cents, total_cents`.
  - `FEE_RATE = Decimal("0.05")`, `FEE_MIN_CENTS = 100`, `VAT_RATE = Decimal("0.21")`.
  - `price_order(unit_prices: list[int], promo: PromoTerms | None) -> PricedOrder`. One entry per ticket.

Algorithm (this is the order that goes into DECISIONS.md):
1. `unit_price_cents` comes from the HoldItem snapshot.
2. Discount:
   - Percent: `discount = round_cents(unit * pct / 100)` per line.
   - Fixed: `D = min(amount_off, Σ unit)`, split across lines in proportion to `unit` using the **largest-remainder** method: floor each share, then give the leftover cents to the largest fractional parts, with ties going to the lower index. This makes `Σ line discounts == D` exactly.
   - `net = unit - discount`, which is always ≥ 0.
3. `fee = max(round_cents(net * 0.05), 100)`.
4. `vat_ticket = round_cents(net * 0.21)` and `vat_fee = round_cents(fee * 0.21)`.
5. `total = net + fee + vat_ticket + vat_fee`, and the order total is Σ line totals. Rounding is ROUND_HALF_UP per line, never on the order total.

- [ ] **Step 1: Write the failing tests**

```python
def test_no_promo_single_ticket():
    l = price_order([2000], None).lines[0]
    assert (l.discount_cents, l.net_cents, l.fee_cents, l.vat_ticket_cents, l.vat_fee_cents, l.total_cents) == (0, 2000, 100, 420, 21, 2541)

def test_fee_is_5_percent_above_minimum():
    assert price_order([5000], None).lines[0].fee_cents == 250

def test_percent_discount_rounds_half_up_per_line():
    o = price_order([1050, 1050], PromoTerms(Decimal("10"), None))
    assert [l.discount_cents for l in o.lines] == [105, 105]

def test_fixed_discount_split_sums_exactly():
    o = price_order([1000, 1000, 1000], PromoTerms(None, 1000))
    assert [l.discount_cents for l in o.lines] == [334, 333, 333] and o.discount_cents == 1000

def test_fixed_discount_larger_than_order_floors_at_zero():
    o = price_order([500], PromoTerms(None, 10_000))
    assert o.net_cents == 0 and o.fee_cents == 100 and o.total_cents == 121

@given(st.lists(st.integers(1, 500_000), min_size=1, max_size=8), promo_strategy())   # hypothesis
def test_order_total_equals_sum_of_lines_and_no_floats(prices, promo):
    o = price_order(prices, promo)
    assert o.total_cents == sum(l.total_cents for l in o.lines)
    assert all(isinstance(v, int) for l in o.lines for v in astuple(l))
```

- [ ] **Step 2:** Run `make test T=tests/sales/test_pricing.py`. Expected: FAIL.
- [ ] **Step 3:** Implement `price_order` as specified.
- [ ] **Step 4:** Run it again. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(pricing): single pricing service, per-line half-up rounding, largest-remainder fixed discount`.

---

### Task 7: Promo codes (CRUD, validation, a usage limit that holds under concurrency)

**Files:**
- Create: `apps/promos/{models,services,serializers,views,urls}.py`, `tests/promos/test_promos.py`, `tests/promos/test_promo_concurrency.py`

**Interfaces:**
- Produces:
  - `PromoCode(org, code, percent_off: Decimal(5,2) null, amount_off_cents null, usage_limit, used_count, valid_from, valid_until null, min_order_cents=0, events M2M)`. An empty `events` set means the code applies to all events. Unique `(organization, Upper(code))`. A CheckConstraint requires exactly one discount kind and `used_count <= usage_limit`. `.terms() -> PromoTerms`.
  - `PromoReservation(promo, order OneToOne, status: ACTIVE|REDEEMED|RELEASED, expires_at)`.
  - `reserve_promo(org, event, code: str, gross_cents: int, order, now) -> PromoCode`. It locks the promo row and checks validity: dates, event, minimum order amount, and `used_count + active reservations (expires_at > now) < usage_limit`. Otherwise it raises `PromoRejected(reason: "not_found" | "expired" | "not_for_event" | "below_minimum" | "exhausted")`.
  - `redeem_promo(order, now) -> bool`. It locks the promo. If the reservation is ACTIVE, or it expired but capacity is still free, it increments `used_count` and marks the reservation REDEEMED, returning True. Otherwise it returns False.
  - `release_promo(order) -> None`.
  - Endpoint: `/api/promo-codes/` requires `manage_promos`.

**The rule (spec: "usage is counted at payment"):** `used_count` changes only in `redeem_promo`, which is called when the payment succeeds. Checkout takes a reservation that lives as long as the hold. That reservation is what guarantees a paid order can be redeemed, so the limit can never be exceeded. If a late payment finds the promo exhausted, see Task 11.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.django_db(transaction=True)
def test_limit_100_never_used_101_times_in_parallel(promo_limit_100, 101_pending_orders):
    # 101 threads: reserve_promo for distinct orders -> exactly 100 succeed, 1 PromoRejected("exhausted")
    # then redeem_promo for all 101 in parallel -> used_count == 100

def test_promo_rejections(...)   # parametrized over the 5 reasons
def test_code_lookup_is_case_insensitive_and_tenant_scoped(org, other_org)
def test_expired_reservation_frees_slot(freezer)
```

- [ ] **Step 2:** Run `make test T=tests/promos`. Expected: FAIL.
- [ ] **Step 3:** Implement as specified. Wire `release_promo` into `release_hold` and `expire_due_holds`.
- [ ] **Step 4:** Run `make test T=tests/promos`. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(promos): promo codes with reservation at checkout, redemption at payment`.

---

### Task 8: Checkout (hold → priced order)

**Files:**
- Create: `apps/sales/checkout.py`. Modify: `apps/sales/models.py` (Order, OrderItem) and `apps/sales/views_public.py`. Create: `tests/sales/test_checkout.py`.

**Interfaces:**
- Consumes: `price_order`, `reserve_promo`, `audit.record`, `payments.services.start_payment` (Task 10; until then the endpoint returns the order without `payment_url`).
- Produces:
  - `Order(org, event, number unique "TH-XXXXXXXX", buyer_email, status: PENDING_PAYMENT|PAID|PARTIALLY_REFUNDED|REFUNDED|EXPIRED|CANCELLED, channel: ONLINE|BOX_OFFICE, payment_method: CARD|CASH|CARD_TERMINAL, hold FK null, promo FK null, cashier FK null, shift FK null, expires_at null, paid_at null, cancel_reason "", gross_cents, discount_cents, net_cents, fee_cents, vat_ticket_cents, vat_fee_cents, total_cents)`. Indexes: `(organization, created_at)`, `(event, status)`, `buyer_email`.
  - `OrderItem(org, order, section, event_seat null, unit_price_cents, discount_cents, net_cents, fee_cents, vat_ticket_cents, vat_fee_cents, total_cents, status: PENDING|SOLD|REFUNDED|VOID)`. It has **`UniqueConstraint(fields=["event_seat"], condition=Q(status="sold"), name="one_sold_item_per_seat")`**, the database's last line of defense against selling a seat twice.
  - `create_order(event, buyer_email, unit_lines: list[tuple[section_id, event_seat_id | None, unit_price_cents]], promo_code: str | None, *, channel, payment_method, now, hold=None, cashier=None, shift=None) -> Order`. It is shared with the box office. It expands GA quantities into one line per ticket.
  - `checkout(token: UUID, buyer_email: str, promo_code: str | None, now=None) -> Order`. The hold must be ACTIVE and unexpired and the email must match. An existing pending order for the hold is returned unchanged, which makes checkout idempotent. `order.expires_at = hold.expires_at`.
  - Endpoint: `POST /api/public/holds/{token}/checkout/` → 201 `{order_number, total_cents, breakdown, payment_url}`, throttled with `orders`.

- [ ] **Step 1: Write the failing tests**

```python
def test_checkout_snapshots_hold_prices_and_totals(active_hold_2_tickets)   # totals == price_order(...)
def test_checkout_is_idempotent_per_hold(active_hold)                        # 2 calls -> same order.number
def test_checkout_rejects_expired_hold_and_wrong_email(...)                  # 409 / 404
def test_exhausted_promo_returns_409_with_reason(...)                        # {"code": "promo_exhausted"}
def test_db_unique_prevents_two_sold_items_for_one_seat(order_item_sold)    # IntegrityError
def test_order_creation_writes_audit_log(...)
```

- [ ] **Step 2:** Run `make test T=tests/sales/test_checkout.py`. Expected: FAIL.
- [ ] **Step 3:** Implement as specified.
- [ ] **Step 4:** Run it again. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(checkout): priced orders from holds, promo reservation, seat uniqueness constraint`.

---

### Task 9: The fake-psp service

**Files:**
- Create: `fake_psp/app.py`, `fake_psp/pyproject.toml`, `fake_psp/Dockerfile`, `fake_psp/test_app.py`. Modify: `docker-compose.yml`.

**Interfaces (the HTTP contract that Tasks 10–12 rely on):**
- `POST /sessions {amount_cents, currency, reference, callback_url, auto_outcome?: "succeeded"|"failed"}` → `{session_id, payment_url}`. With `auto_outcome` set, the outcome fires about 1 s later; the load test uses this.
- `GET /pay/{session_id}?outcome=succeeded|failed` simulates the buyer paying and schedules the webhook.
- `POST /refunds {payment_id, amount_cents, idempotency_key}` → `{refund_id, status: "succeeded"}`. Repeating an idempotency key returns the same `refund_id`.
- Webhook: `POST callback_url` with body `{"id": "evt_…", "type": "payment.succeeded"|"payment.failed", "created": <unix>, "data": {"session_id", "payment_id", "amount_cents", "currency"}}` and header `X-PSP-Signature: t=<unix>,v1=<hex HMAC_SHA256(secret, f"{t}.{raw_body}")>`.
- Misbehavior controlled by env: `DUPLICATE_RATE=0.2` (send the same event 2–3 times with the same `id`), `DELAY_RATE=0.1` with `DELAY_SECONDS=30`, and `REORDER_RATE=0.05` (after `succeeded`, also send a `payment.failed` with a new `id` and an older `created`).

- [ ] **Step 1:** Write `fake_psp/test_app.py`: the signature verifies with the shared secret; a duplicated event keeps the same `id`; a repeated refund idempotency key returns the same id. Use FastAPI's TestClient with the rates forced to 1.0 and the delivery function mocked.
- [ ] **Step 2:** Run `cd fake_psp && uv run pytest`. Expected: FAIL.
- [ ] **Step 3:** Implement with FastAPI. Deliver webhooks with background `asyncio` tasks using httpx and up to 5 retries on non-2xx responses.
- [ ] **Step 4:** Run it again. Expected: PASS. Then run `docker compose up fake-psp` and check that `curl -XPOST :8080/sessions` returns a `payment_url`.
- [ ] **Step 5:** Commit with `feat(fake-psp): mock PSP with signed, duplicated, delayed, reordered webhooks`.

---

### Task 10: Payments and webhooks (signature, replay protection, idempotency, out-of-order events)

**Files:**
- Create: `apps/payments/{models,psp_client,signature,services,views,urls}.py`, `tests/payments/test_signature.py`, `tests/payments/test_webhooks.py`

**Interfaces:**
- Produces:
  - `Payment(org, order, psp_session_id unique, psp_payment_id null unique, amount_cents, status: CREATED|SUCCEEDED|FAILED, last_event_at null)`.
  - `WebhookEvent(psp_event_id unique, type, payload JSON, received_at, outcome)`.
  - `signature.sign(body: bytes, secret: str, ts: int) -> str` and `signature.verify(header: str, body: bytes, secret: str, now: int, tolerance: int = 300) -> None`. `verify` raises `SignatureError` and compares with `hmac.compare_digest`.
  - `psp_client.create_session(amount_cents, reference, callback_url) -> PspSession(session_id, payment_url)` and `psp_client.refund(psp_payment_id, amount_cents, idempotency_key) -> PspRefund(refund_id, status)`. Both raise `PspError`. httpx with a 5 s timeout.
  - `start_payment(order) -> Payment`.
  - `apply_webhook(event: dict) -> str`. It returns one of: `"duplicate" | "ignored_unknown_session" | "ignored_mismatch" | "ignored_stale" | "failed" | "succeeded"`.
  - Endpoint: `POST /api/payments/webhooks/psp/` with no auth. It answers 400 for a bad signature or a stale timestamp, and `200 {"outcome": …}` otherwise.

`apply_webhook` algorithm, all in one `atomic()`:
1. `WebhookEvent.objects.create(...)` inside a savepoint. An `IntegrityError` means this event id was already seen, so return `"duplicate"`.
2. `Payment.select_for_update().get(psp_session_id=…)`. If it doesn't exist, return `ignored_unknown_session`. If the amount or currency differs, return `ignored_mismatch` (Review Focus 5).
3. The state machine: `SUCCEEDED` is terminal, so a later `failed` → `ignored_stale`. `CREATED → FAILED` is allowed. `FAILED → SUCCEEDED` is allowed, because the money is real.
4. On `succeeded`, call `finalize_paid_order(payment)` (Task 11). On `failed`, leave the order pending; the hold still expires on its own schedule.

- [ ] **Step 1: Write the failing tests**

```python
def test_valid_signature_accepted / test_tampered_body_rejected / test_timestamp_older_than_300s_rejected / test_future_timestamp_beyond_300s_rejected
def test_duplicate_event_processed_once(pending_order)        # 3 posts same id -> outcomes ["succeeded","duplicate","duplicate"], 1 audit row
def test_failed_after_succeeded_is_ignored(pending_order)     # order stays PAID
def test_succeeded_after_failed_marks_paid(pending_order)
def test_amount_mismatch_is_ignored(pending_order)            # Review Focus 5
@pytest.mark.django_db(transaction=True)
def test_concurrent_duplicate_deliveries_pay_once(pending_order)   # 3 threads same event -> exactly 1 "succeeded"
```

- [ ] **Step 2:** Run `make test T=tests/payments`. Expected: FAIL.
- [ ] **Step 3:** Implement as specified. Wire `start_payment` into the checkout endpoint so it returns `payment_url`.
- [ ] **Step 4:** Run `make test T=tests/payments`. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(payments): signed idempotent webhooks with out-of-order handling`.

---

### Task 11: Finalizing a paid order, including payment after the hold expired

**Files:**
- Modify: `apps/payments/services.py`. Create: `apps/sales/tasks.py::send_tickets`, `tests/payments/test_finalize.py`.

**Interfaces:**
- Consumes: `claim_seats`, `claim_general_admission`, `redeem_promo`, `refunds.services.refund_order` (Task 12; until then call the placeholder `request_auto_refund(order)`, which is replaced in Task 12).
- Produces: `finalize_paid_order(payment) -> Order`, which locks the order.
  - **Normal path** (order `PENDING_PAYMENT`, hold ACTIVE): re-claim the inventory with `ignore_hold_id=hold.id`, mark the seats SOLD, set items to SOLD, `adjust_sold_count`, hold → CONVERTED, `redeem_promo`, order → PAID, `paid_at`, write the audit record, and run `send_tickets.delay_on_commit(order.id)`. If the event now has no free inventory, call `transition_event(event, "sold_out")`.
  - **Late path** (hold expired, order `EXPIRED` or `PENDING_PAYMENT` past `expires_at`): try the same claim with `ignore_hold_id=hold.id`, which also counts expired holds as free. If every seat is still free and `redeem_promo` returns True, honor the order exactly as in the normal path. Otherwise (`SeatsUnavailable`, `CapacityExceeded`, or the promo is exhausted): order → `CANCELLED` with `cancel_reason="late_payment_inventory_lost"`, then call `refund_order(order, actor=None, reason="late_payment", include_fee=True, idempotency_key=f"late:{payment.id}")`. Inventory is never touched and the money is always returned. This is the decision recorded in DECISIONS.md.

- [ ] **Step 1: Write the failing tests**

```python
def test_paid_order_marks_seats_sold_and_redeems_promo(pending_order_with_promo)
def test_late_payment_with_free_seats_is_honored(expired_order_seats_free)
def test_late_payment_with_taken_seats_is_auto_refunded_full(expired_order_seat_resold)
    # order CANCELLED, Refund(amount == order.total_cents, include_fee=True), other buyer's item still SOLD
def test_late_payment_with_exhausted_promo_is_auto_refunded(...)
def test_finalize_twice_is_noop(paid_order)
```

- [ ] **Step 2:** Run `make test T=tests/payments/test_finalize.py`. Expected: FAIL.
- [ ] **Step 3:** Implement as specified.
- [ ] **Step 4:** Run it again. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(payments): order finalization and late-payment auto-refund`.

---

### Task 12: Refunds (full, partial, manager limit, PSP submission)

**Files:**
- Create: `apps/refunds/{models,services,tasks,serializers,views,urls}.py`, `tests/refunds/test_refunds.py`

**Interfaces:**
- Produces:
  - `Refund(org, order, amount_cents, net_cents, vat_ticket_cents, fee_cents, vat_fee_cents, include_fee, reason: CUSTOMER|EVENT_CANCELLED|LATE_PAYMENT, status: PENDING|SUCCEEDED|FAILED, idempotency_key unique, psp_refund_id null, created_by null)`.
  - `RefundItem(refund, order_item unique)`.
  - `MANAGER_REFUND_LIMIT_CENTS = 50_000`.
  - `refund_items(order, item_ids: list[int], actor, reason, *, include_fee=None, idempotency_key=None) -> Refund`. It locks the order and its items (`FOR UPDATE`). Every item must be SOLD, and each one becomes REFUNDED. Per item it refunds `net + vat_ticket`, plus `fee + vat_fee` when `include_fee` (which defaults to True only for `EVENT_CANCELLED` and `LATE_PAYMENT`). Because discount, fee and VAT were already allocated per line, a partial refund is proportional by construction. If the actor is a `manager` and `amount > 50 000`, it raises `RefundLimitExceeded`, which maps to 403. It releases the inventory (seat → AVAILABLE, `sold_count -= qty`, `sold_out → on_sale`). The order becomes `PARTIALLY_REFUNDED` or `REFUNDED`. It writes an audit record and runs `submit_refund.delay_on_commit(refund.id)`. If a refund with the given `idempotency_key` already exists, it is returned and nothing new is created.
  - `refund_order(order, actor, reason, *, include_fee=None, idempotency_key=None) -> Refund`. Refunds all SOLD items. For a `CANCELLED` late-payment order it refunds the whole paid amount.
  - Task `submit_refund(refund_id)`: calls `psp_client.refund(..., idempotency_key=refund.idempotency_key)`. Uses `autoretry_for=(PspError,)`, `retry_backoff=True`, `max_retries=8`. When retries run out, status → FAILED and an error is logged.
  - Endpoint: `POST /api/orders/{id}/refunds/ {item_ids?: [..]}` requires `refund`. With no `item_ids` it does a full refund. Also `GET /api/orders/` and `/api/orders/{id}/` (requires `reports`).

- [ ] **Step 1: Write the failing tests**

```python
def test_partial_refund_amount_excludes_fee(paid_order_2_items)        # == item.net + item.vat_ticket
def test_event_cancel_refund_includes_fee(...)
def test_sum_of_partial_refunds_equals_full_refund_minus_fees(paid_order_3_items_fixed_promo)
def test_manager_refund_over_500_eur_forbidden_owner_allowed(...)   # 50_001 -> 403 / 201
def test_refunding_already_refunded_item_rejected(...)               # 409
@pytest.mark.django_db(transaction=True)
def test_concurrent_refunds_of_same_item_pay_once(paid_order)        # Review Focus 4: 2 threads -> one 201, one 409; Refund count == 1
def test_refund_frees_seat_for_resale(...)
def test_submit_refund_retries_then_succeeds(mock_psp_fail_twice)
```

- [ ] **Step 2:** Run `make test T=tests/refunds`. Expected: FAIL.
- [ ] **Step 3:** Implement as specified. Replace Task 11's placeholder with `refund_order`.
- [ ] **Step 4:** Run `make test T=tests/refunds tests/payments`. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(refunds): full/partial refunds with per-line proportional amounts and role limits`.

---

### Task 13: Cancelling an event triggers a mass refund (Celery, progress, idempotent)

**Files:**
- Modify: `apps/refunds/{models,services,tasks,views}.py`. Create: `tests/refunds/test_event_cancellation.py`.

**Interfaces:**
- Produces:
  - `EventCancellationJob(org, event OneToOne, status: RUNNING|DONE|DONE_WITH_ERRORS, total, processed, failed, started_at, finished_at)`.
  - `start_event_cancellation(event, actor) -> EventCancellationJob`. It is the hook called from `transition_event(→cancelled)`. It runs `get_or_create` on the job, releases all ACTIVE holds for the event, sets PENDING_PAYMENT orders to CANCELLED, and runs `refund_cancelled_event.delay_on_commit(job.id)`.
  - Task `refund_cancelled_event(job_id)`: iterates `Order.objects.filter(event, status__in=[PAID, PARTIALLY_REFUNDED]).order_by("id").iterator(chunk_size=200)`. For each order it calls `refund_order(order, None, EVENT_CANCELLED, idempotency_key=f"event-cancel:{event_id}:{order_id}")` inside its own transaction, updating `processed`/`failed` with `F()` expressions. It catches each order's error and logs it with the order id. Running it again does nothing new, because of the idempotency keys.
  - Endpoint: `GET /api/events/{id}/cancellation/` → `{status, total, processed, failed}`.

- [ ] **Step 1: Write the failing tests**

```python
def test_cancel_refunds_all_paid_orders_including_fee(event_with_5_paid_orders, eager_celery)
def test_rerunning_task_creates_no_duplicate_refunds(...)        # run twice -> Refund count == 5
def test_progress_counts_failures(...)                            # one order raises -> failed == 1, status DONE_WITH_ERRORS
def test_cancel_releases_active_holds(...)
```

- [ ] **Step 2:** Run `make test T=tests/refunds/test_event_cancellation.py`. Expected: FAIL.
- [ ] **Step 3:** Implement as specified.
- [ ] **Step 4:** Run it again. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(refunds): idempotent mass refund on event cancellation with progress`.

---

### Task 14: Box office sales and the cashier shift report

**Files:**
- Create: `apps/boxoffice/{models,services,serializers,views,urls}.py`, `tests/boxoffice/test_boxoffice.py`

**Interfaces:**
- Consumes: `claim_seats`, `claim_general_admission`, `unit_price_at`, `create_order`, `mark_sold`.
- Produces:
  - `CashierShift(org, cashier, opened_at, closed_at null)`. At most one open shift per cashier: unique `(cashier, organization)` where `closed_at IS NULL`.
  - `open_shift(org, cashier) -> CashierShift` and `close_shift(shift) -> CashierShift`.
  - `sell(shift, event_id, seat_ids, general_admission: list[GARequest], payment_method: "cash"|"card_terminal", buyer_email: str = "") -> Order`. It runs the same validation as `create_hold`, then in one `atomic()`: claim, price at `now`, `create_order(channel=BOX_OFFICE, …)`, mark sold, order → PAID, audit. No promo codes.
  - `shift_report(shift) -> dict` = `{orders, tickets, total_cents, by_method: {cash: {orders, total_cents}, card_terminal: {…}}}`, built from one aggregate query.
  - Endpoints, all requiring `box_office_sale`: `POST /api/boxoffice/shifts/`, `POST /api/boxoffice/shifts/{id}/close/`, `POST /api/boxoffice/sales/`, `GET /api/boxoffice/shifts/{id}/report/`. A box_office user only sees their own shifts; owner and manager see all of them.

- [ ] **Step 1: Write the failing tests**

```python
def test_cash_sale_creates_paid_order_bound_to_cashier(...)
def test_sale_requires_open_shift(...)                       # 409
def test_cannot_sell_seat_held_by_online_buyer(...)          # 409, the same rules as online
@pytest.mark.django_db(transaction=True)
def test_parallel_box_office_and_online_never_double_sell(...)   # 25 hold threads + 25 sale threads on 1 seat -> exactly 1 success
def test_shift_report_breakdown(...)
def test_box_office_user_cannot_see_other_cashiers_shift(...)  # 404
```

- [ ] **Step 2:** Run `make test T=tests/boxoffice`. Expected: FAIL.
- [ ] **Step 3:** Implement as specified.
- [ ] **Step 4:** Run it again. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(boxoffice): cash/terminal sales under same locking, shift report`.

---

### Task 15: Sales report (≤ 6 queries) and asynchronous CSV export

**Files:**
- Create: `apps/reports/{models,sales,exports,tasks,views,urls}.py`, `tests/reports/test_sales_report.py`, `tests/reports/test_export.py`

**Interfaces:**
- Produces:
  - `sales_report(event) -> dict`. It returns `{"event": {...}, "sections": [{section_id, name, tickets_sold, gross_cents, discount_cents, net_cents, fee_cents, vat_ticket_cents, vat_fee_cents, refunded_cents}], "totals": {…same keys…, "revenue_gross_cents", "revenue_net_cents"}}`. It uses one `OrderItem.values("section_id", "section__name").annotate(Count/Sum with filter=Q(status=...))` and one `Refund.aggregate`. Net revenue = net − refunds of net. Gross = total incl. fee and VAT − refunded amounts.
  - Endpoint: `GET /api/reports/events/{id}/sales/` (`reports`).
  - `ExportJob(org, requested_by, date_from, date_to, status: PENDING|RUNNING|DONE|FAILED, file_path, row_count, created_at)`.
  - Task `export_orders_csv(job_id)`. It streams `Order.objects.for_org(org).filter(created_at__range).values_list(...).iterator(chunk_size=5000)` (a server-side cursor) through `csv.writer` into `EXPORT_ROOT/<org_id>/<uuid>.csv`, writing to a `.part` file and then running `os.replace`.
  - `signed_download_url(job) -> str` uses `TimestampSigner` with `EXPORT_LINK_TTL = 3600`.
  - Endpoints:
    - `POST /api/reports/exports/` (`reports`) → 202 `{id}`.
    - `GET /api/reports/exports/{id}/` → `{status, row_count, download_url}`.
    - `GET /api/reports/exports/download/<token>/` serves a `FileResponse` (streamed). An expired or tampered token returns 404.

- [ ] **Step 1: Write the failing tests**

```python
def test_sales_report_query_budget(api_analyst, event_with_orders, django_assert_max_num_queries):
    make_orders(event, n=50)
    with django_assert_max_num_queries(6):
        r1 = api_analyst.get(f"/api/reports/events/{event.id}/sales/")
    make_orders(event, n=500)
    with django_assert_max_num_queries(6):
        r2 = api_analyst.get(...)
    assert r2.json()["totals"]["tickets_sold"] > r1.json()["totals"]["tickets_sold"]

def test_sales_report_numbers_match_hand_computed_fixture(...)   # 2 orders, 1 partial refund, exact cents
def test_export_streams_without_loading_all(org_with_20k_orders, eager_celery):
    tracemalloc.start(); export_orders_csv(job.id); _, peak = tracemalloc.get_traced_memory()
    job.refresh_from_db()
    assert peak < 30 * 1024 * 1024 and job.row_count == 20_000
def test_download_link_expires(freezer)       # +3601 s -> 404
def test_export_contains_only_own_org_orders(...)
```

- [ ] **Step 2:** Run `make test T=tests/reports`. Expected: FAIL.
- [ ] **Step 3:** Implement as specified. Resolve the tenant with a single `select_related` membership query, so the total budget is membership + event + items aggregate + refunds aggregate = 4.
- [ ] **Step 4:** Run `make test T=tests/reports`. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(reports): 6-query sales report and streamed CSV export with signed expiring links`.

---

### Task 16: Full permission matrix and cross-tenant leak sweep

**Files:**
- Create: `tests/tenancy/test_permission_matrix.py`, `tests/tenancy/test_cross_tenant_sweep.py`

**Interfaces:**
- Consumes: every endpoint from Tasks 1–15.

- [ ] **Step 1: Write the tests**

```python
CASES = {  # action -> callable(client, ctx) -> response
  "crud_venues_events": lambda c, x: c.post("/api/venues/", {"name": "V"}),
  "publish_cancel":     lambda c, x: c.post(f"/api/events/{x.draft_event.id}/publish/"),
  "create_promo":       lambda c, x: c.post("/api/promo-codes/", x.promo_payload, format="json"),
  "box_office_sale":    lambda c, x: c.post("/api/boxoffice/sales/", x.sale_payload(c), format="json"),
  "refund_small":       lambda c, x: c.post(f"/api/orders/{x.order_300eur.id}/refunds/"),
  "refund_large":       lambda c, x: c.post(f"/api/orders/{x.order_600eur.id}/refunds/"),
  "reports":            lambda c, x: c.get(f"/api/reports/events/{x.event.id}/sales/"),
  "manage_members":     lambda c, x: c.post("/api/members/", x.member_payload, format="json"),
}
EXPECTED = {  # role -> set of allowed actions (verbatim from spec table; manager refund ≤ 500 EUR)
  "owner": set(CASES), "manager": set(CASES) - {"refund_large", "manage_members"},
  "box_office": {"box_office_sale"}, "analyst": {"reports"},
}
@pytest.mark.parametrize("role", EXPECTED) @pytest.mark.parametrize("action", CASES)
def test_permission_matrix(role, action, ctx):
    r = CASES[action](ctx.client(role), ctx)
    assert (r.status_code < 400) == (action in EXPECTED[role]), r.content
    if action not in EXPECTED[role]: assert r.status_code == 403

@pytest.mark.parametrize("url", ALL_TENANT_DETAIL_URLS)   # venues, sections, events, price-tiers, promo-codes, orders,
def test_foreign_object_by_id_is_404_for_owner(url, ctx):  # refunds, shifts, exports, members, cancellation, report
    assert ctx.client("owner").get(url.format(**ctx.foreign_ids)).status_code == 404
```

- [ ] **Step 2:** Run `make test T=tests/tenancy`. Expected: PASS. Any failure is a real bug: fix it in the owning app (never in this test), then re-run.
- [ ] **Step 3:** Commit with `test(tenancy): full role x action matrix and cross-tenant id sweep`.

---

### Task 17: Django admin for the support team

**Files:**
- Create: `apps/sales/admin.py`, `apps/payments/admin.py`, `apps/refunds/admin.py`, `tests/sales/test_admin.py`

**Interfaces:**
- Produces: `OrderAdmin` with:
  - `list_display` = number, email, event, status, total, created; `list_select_related = ("event", "organization")`; `list_filter = (status, event)` (the event filter uses `autocomplete`/`RelatedOnlyFieldListFilter`); `search_fields = ("number", "=buyer_email", "=payments__psp_payment_id", "=payments__psp_session_id")`; `show_full_result_count = False`.
  - `OrderItemInline` (read-only, select_related section and event_seat__seat) and `PaymentInline`.
  - `readonly_fields` = every `*_cents` field plus `status` and `paid_at`.
  - Action `resend_tickets` → `send_tickets.delay(order.id)` for each selected order.
  - Only staff can access it. Organizers never use the admin.

- [ ] **Step 1: Write the failing tests**

```python
def test_order_changelist_constant_queries(admin_client, django_assert_max_num_queries):
    make_orders(n=200)
    with django_assert_max_num_queries(10): assert admin_client.get("/admin/sales/order/").status_code == 200
def test_search_by_payment_id_and_email(...)
def test_money_fields_readonly(...)
def test_resend_tickets_action_enqueues(...)
```

- [ ] **Step 2:** Run `make test T=tests/sales/test_admin.py`. Expected: FAIL.
- [ ] **Step 3:** Implement as specified.
- [ ] **Step 4:** Run it again. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(admin): support admin for orders without N+1`.

---

### Task 18: Seed data, OpenAPI schema, request collection, load test

**Files:**
- Create: `apps/sales/management/commands/seed.py`, `tests/sales/test_seed.py`, `config/urls.py` (schema routes), `http/*.http`, `loadtest/locustfile.py`, `apps/sales/management/commands/check_double_sales.py`, `docs/load-test.md`

**Interfaces:**
- Produces:
  - `manage.py seed [--orders 20000]`: 2 organizations (one member of every role each), a venue with **5000 seats** (50 rows × 100), plus a fan zone with capacity 2000. 3 events with price tiers, one of them with an early-bird tier. About 20k orders with items in mixed statuses, inserted with `bulk_create` and committed in batches. It must finish in under 2 minutes. `make seed` runs it.
  - `manage.py check_double_sales`: prints `double_sales=<n>` from `OrderItem.objects.filter(status="sold").values("event_seat").annotate(c=Count("id")).filter(c__gt=1)`, and a GA oversell check (`sold_count > capacity`). Exits with code 1 if anything is found.
  - `/api/schema/` and `/api/docs/` (drf-spectacular). Add `extend_schema` to public endpoints and webhooks.
  - Locust: 200 users, an event with exactly 100 seats. Each user requests a hold on 1–2 random seats, then checks out with fake-psp `auto_outcome="succeeded"` and polls the order. Start compose with `THROTTLE_HOLDS=10000/min`.

- [ ] **Step 1:** Write `test_seed_small` (`call_command("seed", orders=200)` → 2 orgs, a venue with 5000 seats, 200 orders). Run it and see it fail. Implement the command. Run it again and see it pass.
- [ ] **Step 2:** Write the `.http` files covering: log in or get a token; create a venue, section and event; set price tiers; publish and start sales; hold, then checkout, then pay through `payment_url`; refund; box office sale; sales report; export. Run them by hand against `docker compose up`. Expected: every request returns 2xx.
- [ ] **Step 3:** Run `make loadtest` (`locust --headless -u 200 -r 50 -t 2m`) and then `docker compose exec web python manage.py check_double_sales`. Expected: `double_sales=0`. Record in `docs/load-test.md`: successful holds, paid orders, double sales (0), p95 latency of the hold endpoint, the raw Locust output and a screenshot.
- [ ] **Step 4:** Commit with `feat: seed command, OpenAPI schema, .http collection, load test report`.

---

### Task 19: Documentation, migration safety, coverage gate

**Files:**
- Create: `README.md`, `DECISIONS.md`. Finish `AI_LOG.md`. Create: `tests/test_migrations.py`.

- [ ] **Step 1:** Write `tests/test_migrations.py`. It runs `call_command("migrate", "zero")` for each app and then migrates forward again; every migration must be reversible. Run it. Expected: PASS. Fix any migration that isn't reversible.
- [ ] **Step 2:** Run `make cov` (`pytest --cov=apps.sales --cov=apps.promos --cov=apps.payments --cov=apps.refunds --cov=apps.inventory --cov-fail-under=85`). Expected: PASS. Add tests for uncovered branches until it passes.
- [ ] **Step 3:** Write `DECISIONS.md` with at least these entries, each with context, decision, alternatives considered, and consequences:
  1. The hold locking strategy: row locks on `EventSeat`, ordered by id; a counter row for GA; an advisory lock per buyer; partial unique constraints as backstop.
  2. The pricing order and why rounding is half-up per line.
  3. Tenant isolation: `TenantModel` with `for_org`, plus `TenantPrimaryKeyRelatedField`.
  4. Out-of-order webhooks: event-id deduplication and a monotonic state machine.
  5. Payment after the hold expired: re-claim if possible, otherwise cancel and refund automatically, including the fee.
  6. Promo codes: reserved at checkout, counted at payment.
  7. Money as integer cents.
  8. Adding an index to a 50M-row table: `AddIndexConcurrently` in a migration with `atomic=False`; for a NOT NULL column, add it as nullable, backfill in batches, add `CHECK … NOT VALID`, then `VALIDATE`; plus `lock_timeout`.
- [ ] **Step 4:** Write `README.md`: architecture overview, `docker compose up`, `make seed`, `make test`, demo credentials, where to find the `.http` files and the load test report.
- [ ] **Step 5:** Run the whole suite with `make test`. Expected: all PASS. Then run `docker compose down -v && docker compose up -d && make migrate seed`. Expected: it completes without errors.
- [ ] **Step 6:** Commit with `docs: README, DECISIONS, AI_LOG; migration reversibility test`.

---

### Change request (arrives after day 1)

Keep about 1.5 h of day 2 for it. Write it as a new task in this same format, with its own tests and commit, before touching any code. Add the decision to DECISIONS.md and a summary to AI_LOG.md.
