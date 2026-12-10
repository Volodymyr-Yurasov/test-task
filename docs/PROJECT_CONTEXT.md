# TicketHub — Project Context for Agents

> **Read this file in full before you start any task. Update it before you commit.**
> It is the shared memory between agents that start with no history. Keep it accurate and short.
> Record facts about the code as it really is; where the code differs from the plan, the code wins and this file says so.
> Spec: `тестове-1.md` · Plan: `docs/superpowers/plans/2026-12-10-tickethub.md` · Graded decision record: `DECISIONS.md` (Task 19).

## How to update this file (every task)

1. **Repository layout**: add the files and apps you created, one line each, with what each is responsible for.
2. **Interfaces (as built)**: add each public function, model or endpoint you created with its *real* signature. Mark where it differs from the plan with `⚠ differs from plan: …`.
3. **Decisions**: add one entry for every choice you made that the plan didn't make for you. Format: `D-<task>.<n> — <decision> — why — alternatives rejected`.
4. **Gotchas**: add anything that cost you time or would surprise the next agent (environment, library quirks, test fixtures).
5. **Task log**: add one entry: `Task N — <summary> — commits <sha..sha> — tests <x passed>`.
6. **AI_LOG.md** (graded deliverable, for human reviewers): add a `## <date>, Claude Code, Task N (<name>)` entry with Prompt, Accepted, Adjusted, and one `Caught in review: <problem> → <fix>` line per review finding that was fixed (the controller supplies these after review).

Edit in place. Don't duplicate existing entries; correct any that are wrong.

## Environment & commands

- Docker is only reachable through `flatpak-spawn --host docker` (VS Code runs as a Flatpak). The Makefile detects this automatically:
  `DOCKER ?= $(shell command -v docker >/dev/null 2>&1 && echo docker || echo flatpak-spawn --host docker)`.
- Tests run inside the `web` container against the real PostgreSQL 16 in compose: `make test T=tests/<path>`.
- Python on the host is 3.13, so use the 3.12 container image for everything Django-related. `uv` exists on the host.
- Git: work on branch `feat/tickethub`. Commit after every task with a conventional commit message.
  **Never add `Co-Authored-By` or any Claude/AI attribution lines to commits** (user instruction).

## Repository layout

- `pyproject.toml` / `uv.lock`: deps (runtime + `dev` group: pytest, pytest-django, pytest-cov, pytest-repeat, pytest-freezer, hypothesis, factory_boy). pytest config lives here (`--reuse-db`, `pythonpath=["."]`).
- `Dockerfile` (python:3.12-slim, uv, venv at /opt/venv), `docker-compose.yml`, `.env.example` (`.env` is gitignored; Makefile copies it), `Makefile`.
- `config/`: `settings.py` (env-driven), `urls.py` (`/healthz`, admin, `/api/` -> `config.api_urls`, `/api-auth/` DRF login, `/` redirects to `/api/`), `api_urls.py` (the ONE DefaultRouter, public API root), `celery.py`, `wsgi.py`.
- `apps/common/`: `logging.py` (request id + Celery signals), `money.py`, `audit.py`, `models.py` (AuditLog), `tasks.py` (test-only `echo_request_id`), migrations.
- `apps/tenancy/`: `models.py` (Role, ACTIONS, Organization, TenantQuerySet, TenantModel, Membership), `permissions.py` (TenantViewMixin, RoleAllowed), `fields.py` (TenantPrimaryKeyRelatedField), `services.py` (member add/change-role/remove with last-owner guard + audit), `serializers.py`, `views.py` (MembershipViewSet), migrations.
- `tests/factories.py` (UserFactory, OrganizationFactory, MembershipFactory, VenueFactory, SectionFactory (general, capacity 100), SeatFactory, EventFactory (draft), PriceTierFactory (valid_from 2027-01-01, open-ended; section defaults to one in the event's venue)), `tests/tenancy/`.
- `apps/catalog/`: `models.py` (Venue, Section, Seat, Event, PriceTier), `services.py` (ALLOWED_TRANSITIONS, transition_event, create_section, unit_price_at, price tier create/update/delete with overlap check), `serializers.py`, `views.py`, migrations (no per-app urls.py). `tests/catalog/` has its own conftest (venue, section, event, foreign_* fixtures).
- `apps/inventory/`: `models.py` (EventSeat, EventSection), `services.py` (build_event_inventory, claim_seats, claim_general_admission, mark_sold, release_sold_seat, adjust_sold_count), `exceptions.py` (SeatsUnavailable, CapacityExceeded), migrations 0001+0002 (split because of the circular FK with sales). `tests/inventory/` has its own conftest (now, venue, seated (5 seats), ga_section (cap 10), event (on_sale, inventory built)).
- `apps/sales/`: `models.py` (Hold, HoldItem), `holds.py` (create_hold, release_hold, expire_due_holds, release_promo_reservations hook, GARequest, normalize_email), `tasks.py` (Celery `sales.expire_holds`), `pricing.py` (pure `price_order`, PromoTerms/PricedLine/PricedOrder), `exceptions.py` (InvalidHoldRequest, EventNotOnSale, HoldLimitExceeded, HoldContention), `views_public.py` (anonymous hold endpoints). `tests/sales/` has its own conftest (venue, seated (10 seats), ga_section (cap 10), `e` on_sale event with tiers from 2000, published_event, seats, foreign_seat).
- `apps/common/throttles.py`: HoldThrottle / OrderThrottle / AuthThrottle (per IP, Redis cache), ThrottledObtainAuthToken, ThrottledLoginView.
- `apps/refunds/`: only `services.start_event_cancellation` no-op stub (Task 13 fills it in).
- `apps/common/exceptions.py`: `Conflict` (APIException, 409) base for domain errors, and `api_exception_handler` (set as DRF EXCEPTION_HANDLER; maps `ProtectedError` to 409). Extend it here for new domain errors.
- `manage.py`, `.dockerignore` (excludes .git, .venv, .env from the image), `tests/conftest.py`, `tests/common/`.
- `AI_LOG.md`: append an entry every task (date, tool, prompt summary, accepted/rejected).

## Conventions

- Shared, cross-app utilities live in `apps/common/`.
- **All API routes are registered in `config/api_urls.py`** (one router, mounted once at `/api/`); apps have no urls.py. Nested routes use regex prefixes there. The API root is `AllowAny` (lists URLs only; nested routes are not listed).
- Money is stored as integer cents (`BigIntegerField`, `*_cents`). Calculations use `Decimal`. Never use `float`. Currency is EUR.
- Rounding is `ROUND_HALF_UP` per line, via `apps.common.money.round_cents`.
- Tenant-owned models inherit `TenantModel` and are queried through `Model.objects.for_org(org)`. Return 404 for a foreign object or a non-member, never 403.
- Business logic lives in service modules. Views and serializers stay thin.
- Domain exceptions are mapped to HTTP codes in one place (`apps/common/exceptions.py`).
- **IDE-resolvable mixins (user requirement):** any mixin that calls methods it doesn't define itself (DRF/Django view, serializer, admin or model methods) gets an editor-only base class, so Pylance can resolve hover, colouring and go-to-definition. The runtime base stays `object`. Pattern (see `apps/tenancy/permissions.py`):
  ```python
  from typing import TYPE_CHECKING
  if TYPE_CHECKING:
      from rest_framework.generics import GenericAPIView as _ViewBase  # pick the real host class
  else:
      _ViewBase = object
  class SomeMixin(_ViewBase): ...
  ```
  Use a distinct alias per host type (`_ViewBase`, `_SerializerBase`, `_AdminBase`, …).
- Editor setup: a local `.venv` (`uv sync --python 3.12`) exists only for IDE IntelliSense. Tests still run in Docker (`make test`).

## Interfaces (as built)

- `apps.common.money`: `CURRENCY="EUR"`, `round_cents(value: Decimal) -> int`, `percent_of(cents: int, rate: Decimal) -> int` (rate is a fraction, 0.05 = 5%).
- `apps.common.logging`: `request_id_var: ContextVar[str]` (default `"-"`), `RequestIdMiddleware` (first in MIDDLEWARE; reads/echoes `X-Request-ID`, logs one INFO line per request on logger `apps.request`), `RequestIdFilter`. Celery: `before_task_publish` adds header `request_id`; `task_prerun` sets the var; `task_postrun` resets it.
- `apps.common.audit.record(action, obj, *, actor=None, data=None) -> AuditLog`. Organization comes from `obj.organization_id` (or `obj.pk` when `obj` is an Organization). `AuditLog.organization` is FK -> tenancy.Organization (null, PROTECT), `AuditLog.actor` FK -> User (null, SET_NULL) since Task 1 (migration `common.0002`, reversible, keeps data). `entity_type` is `obj._meta.label_lower`, `entity_id` is `str(pk)`.
- `apps.tenancy.models`: `Role` (TextChoices owner/manager/box_office/analyst), `ACTIONS: dict[str, frozenset[Role]]`, `Organization(slug unique, name, created_at)`, `TenantQuerySet.for_org(org)`, abstract `TenantModel` (`organization` FK PROTECT, `objects = TenantQuerySet.as_manager()`), `Membership(TenantModel)` (`user` FK CASCADE related_name `memberships`, `role`, unique `(user, organization)`, ordered by id).
- `apps.tenancy.permissions.TenantViewMixin`: set `tenant_model`, `required_action` (str, or dict keyed by DRF action name or lower-case HTTP method; unmapped = 403 fail-closed). `get_permissions()` always prepends `IsAuthenticated`+`RoleAllowed` (cannot be dropped); the mixin must precede GenericViewSet/APIView in bases (TypeError otherwise, as for unknown `required_action`). `initial()` authenticates first, then `resolve_tenant(request)` sets `request.organization` / `request.membership` with ONE query; missing header, unknown slug, or non-member all raise `NotFound()` (identical body). `get_queryset()` = `tenant_model.objects.for_org(request.organization)`. Unauthenticated users get 401/403 from IsAuthenticated, not 404. `RoleAllowed` -> 403 when role not in `ACTIONS[action]`.
- `apps.tenancy.fields.TenantPrimaryKeyRelatedField(model, **kwargs)`: queryset resolved lazily from `context["request"].organization`.
- `apps.tenancy.services`: `add_member(org, *, user, role, actor)`, `change_role(membership, role, *, actor)`, `remove_member(membership, *, actor)`; last-owner guard raises DRF `ValidationError` (400) and locks the org's owner rows (`select_for_update`). Audit actions: `membership.created|role_changed|removed`.
- Members API (`manage_members`, owner only): `GET/POST /api/members/`, `GET/PATCH/PUT/DELETE /api/members/<id>/`. Create body `{"email": "<exact email>", "role": "<role>"}` (no user PK); responses carry `user` (id), `user_email`, `username`, `role`; the user is immutable after create, organization is never client-writable. Header on every request: `X-Organization: <org slug>`.
- Test fixtures (`tests/conftest.py`): `api(user=None, *, org=None, org_slug=None) -> APIClient` (force_authenticate + `X-Organization`; `org_slug` sends a raw slug), `user` (no memberships), `org` (slug `acme`), `other_org` (slug `other`), `member(role, organization=None) -> APIClient` (fresh user with that role; client has `.user`, `.membership`), `api_owner`, `api_manager`, `api_box_office`, `api_analyst` (all in `org`), `owner_membership`. Factories (`tests/factories.py`): `UserFactory`, `OrganizationFactory`, `MembershipFactory(user, organization, role=MANAGER)`.
- `POST /api/auth/token/` (`obtain_auth_token`, anonymous): body `{"username","password"}` -> `{"token"}`; use `Authorization: Token <key>` plus `X-Organization`. Not listed in the API root.
- `GET /healthz` -> `{"status":"ok"}`.
- `apps.catalog.models`: `Venue(name)`, `Section(venue, name, kind SEATED|GENERAL, capacity)` (unique venue+name; CHECK: seated => capacity NULL, general => capacity > 0), `Seat(section, row, number)` (unique section+row+number), `Event(venue PROTECT, name, starts_at, status)` with `Event.Status`, `PriceTier(event, section PROTECT, price_cents >= 0, valid_from, valid_until null; CHECK until > from)`. All inherit `TenantModel`.
- `apps.catalog.services`: `ALLOWED_TRANSITIONS`, `InvalidTransition` (409), `NoPriceTier`, `transition_event(event, to, actor) -> Event` (locks row, validates against the locked status, audit `event.transitioned` data `{from,to}`; `→ cancelled` calls `apps.refunds.services.start_event_cancellation(event, actor)`; `→ published` and `→ on_sale` call `build_event_inventory(locked)` in the same transaction), `create_section(venue, *, name, kind, capacity, rows)` (bulk_create seats), `unit_price_at(event_id, section_id, at) -> int`, `create_price_tier / update_price_tier / delete_price_tier` (lock the event row, 400 on overlapping window for the same (event, section), audit `price_tier.created|updated|deleted`). Windows are half-open `[valid_from, valid_until)`. `delete_event(event, actor)` (locks row; draft only, else 409 `Conflict`; audits `event.deleted`).
- Catalog API (all `manage_catalog` except transitions = `publish_event`): `/api/venues/` (CRUD; delete with events -> 409), `/api/venues/<id>/sections/` (list/create/retrieve/patch; create body `kind`, `capacity` (general) or `rows: [{"row","seats"}]` (seated); kind/capacity/rows immutable after create), `/api/events/` (CRUD; `status` read-only, `venue` immutable after create), `POST /api/events/<id>/{publish|start-sales|finish|cancel}/` (409 on invalid transition), `/api/events/<id>/price-tiers/` (CRUD). `sold_out` has no endpoint (set by inventory logic in later tasks via `transition_event`). Nested routes 404 when the parent is in another org. `DELETE /api/events/<id>/` is draft-only (409 otherwise).
- `apps.inventory.models`: `EventSeat(event, seat, section, status AVAILABLE|HELD|SOLD, hold FK sales.Hold null SET_NULL, held_until)` unique (event, seat); `EventSection(event, section, capacity, sold_count)` unique (event, section), CHECK `0 <= sold_count <= capacity` (seated sections count sold seats too). Both TenantModel; no API exposure.
- `apps.sales.models`: `Hold(event PROTECT, public_token uuid unique, buyer_email, status ACTIVE|CONVERTED|EXPIRED|RELEASED, expires_at, created_at)`, `HoldItem(hold CASCADE related_name items, section, event_seat null, quantity CHECK>=1, unit_price_cents CHECK>=0)`.
- `apps.sales.holds`: `HOLD_TTL` (10 min), `MAX_SEATS_PER_HOLD` (8), `GARequest(section_id, quantity)`, `normalize_email`, `create_hold(event_id, buyer_email, seat_ids, general_admission, now=None) -> Hold` (seat_ids are catalog Seat ids; unknown event -> `Event.DoesNotExist`; raises InvalidHoldRequest 400, EventNotOnSale / HoldLimitExceeded / HoldContention / NoPriceTier / SeatsUnavailable / CapacityExceeded 409; retries a Postgres deadlock once, only when not already inside an outer atomic block), `release_hold(hold, status=RELEASED) -> None` (idempotent; frees only EventSeats with `hold_id=hold.id AND status=HELD`; locks seats first). create_hold sets EventSeat `status=HELD, hold, held_until=hold.expires_at` and `buyer_email` is stored normalized. Exceptions are plain classes mapped to `{detail, code}` in `apps.common.exceptions._domain_error_map` (codes `invalid_hold_request`, `event_not_on_sale`, `hold_limit_exceeded`, `hold_contention`, `no_price_tier`).
- Public API (anonymous, `authentication_classes=[]`, `AllowAny`, throttle scope `holds`, registered in `config/api_urls.py`): `POST /api/public/events/<id>/holds/` body `{buyer_email, seat_ids?, general_admission?: [{section_id, quantity}]}` -> 201 `{token, status, expires_at, items: [{section_id, seat_id, row, number, quantity, unit_price_cents}], total_cents}` (404 unknown event or a `draft` one - drafts are not enumerable; 409 `event_not_on_sale` for published/sold_out/finished/cancelled). `GET|DELETE /api/public/holds/<uuid>/` need `buyer_email` (query or JSON body), 404 on mismatch/unknown token; GET also 404 unless the event is on_sale or sold_out and reports `expired` for a lapsed ACTIVE hold; DELETE releases (204, idempotent, any event status). No sequential hold/item/event-seat ids are exposed. Caveat: GET takes `buyer_email` as a query param, which lands in access logs; prefer the JSON body for DELETE. Emails are compared with `hmac.compare_digest`.
- Throttling: `REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]` = `holds` (env `THROTTLE_HOLDS`, 30/min), `orders` (`THROTTLE_ORDERS`, 20/min, `OrderThrottle` ready for Task 8), `auth` (`THROTTLE_AUTH`, 10/min; applied to `POST /api/auth/token/` and POST `/api-auth/login/`). Rates are read at call time; `None` disables a scope. `tests/conftest.py` has an autouse fixture disabling all rates; tests that check throttling set rates themselves and use a unique `REMOTE_ADDR` (counters persist in Redis across runs).
- `apps.inventory.services` (Lock order: (1) EventSeat rows - exactly ONE `claim_seats` call per transaction covering all seats, id order; (2) GA EventSection rows - `claim_general_admission`, one call per section, in ascending section id; (3) seated EventSection rows - UPDATEs inside `mark_sold` / release, ascending section id. A section is either GA or seated, so the sets never overlap. Deadlocks cannot cause a double sale (Postgres aborts one transaction), but they turn into errors.):
  `build_event_inventory(event)` (idempotent, ignore_conflicts); `claim_seats(event, seat_ids, now, *, ignore_hold_id=None) -> list[EventSeat]` (FOR UPDATE ordered by id; unknown ids count as unavailable; does NOT mutate; `RuntimeError` outside `transaction.atomic()`); `claim_general_admission(event, section_id, quantity, now, *, ignore_hold_id=None) -> EventSection` (locks EventSection, THEN one aggregate over active unexpired HoldItems; does not mutate; RuntimeError outside atomic; missing EventSection -> CapacityExceeded(available 0)); `mark_sold(event_seats, order_items=None)` (only AVAILABLE/HELD -> SOLD, else `InventoryStateError` 409 and the caller's transaction must roll back; `order_items` unused for now); `release_sold_seat(event_seat) -> bool` (only a SOLD row, else False; caller holds the lock and has verified the ticket is unrefunded in the same transaction); `release_sold(event, seat_ids, ga_quantities) -> int` (refund helper in lock order; `seat_ids` are catalog Seat ids like `claim_seats`, `ga_quantities` keyed by catalog section id like `claim_general_admission`, event-scoped; ValueError on duplicate/unknown seats, unknown/non-GA sections, quantity<=0; releases only rows still SOLD); `claim_seats([])` and GA `quantity<=0` / non-GA section raise ValueError; `adjust_sold_count(event_section, delta)`. Caller sets HELD status/creates the hold after the claim, in the same transaction.
- Exceptions (409 via `Conflict`): `SeatsUnavailable(seat_ids)` body `{detail, code, seat_ids}`; `CapacityExceeded(section_id, available)` body `{detail, code, section_id, available}`.
- Settings read from env: `DATABASE_URL, REDIS_URL, PSP_BASE_URL, PSP_WEBHOOK_SECRET, EXPORT_ROOT, THROTTLE_HOLDS`. DRF: Session+Token auth, LimitOffsetPagination, PAGE_SIZE 50. Celery config uses `CELERY_` namespace in settings. `config/__init__.py` exposes `celery_app`.
- Makefile: `up, down, migrate, test (T=path), cov, seed, loadtest`. `seed` and `loadtest` are placeholders (`manage.py seed_demo`, `scripts/loadtest.py` do not exist yet).
- `apps.sales.holds.expire_due_holds(now=None, batch=500) -> int` (count expired); `release_promo_reservations(hold)` is a no-op hook for Task 7. Celery task `sales.expire_holds` (`apps/sales/tasks.py`), `CELERY_BEAT_SCHEDULE["expire-holds"]` every 30 s (compose `beat` service runs it). Read-side expiry lives in the claim functions and `create_hold`'s active-hold check (`expires_at > now`).
- `apps.sales.pricing`: `FEE_RATE=0.05`, `FEE_MIN_CENTS=100`, `VAT_RATE=0.21`; `PromoTerms(percent_off: Decimal|None, amount_off_cents: int|None)` (frozen; validates in `__post_init__`: exactly one set, percent 0..100, amount >= 0, else ValueError); `PricedLine(unit_price_cents, discount_cents, net_cents, fee_cents, vat_ticket_cents, vat_fee_cents, total_cents)`; `PricedOrder(lines)` with summing properties `gross/discount/net/fee/vat_ticket/vat_fee/total_cents`; `price_order(unit_prices: list[int], promo: PromoTerms|None) -> PricedOrder` (ValueError on empty list or negative/non-int price). Pure, no DB.

## Decisions

Controller rulings made before execution (see the pre-flight scan in the ledger):
- R-1: The git repo is created by the controller on `main` with the spec and plan. Work happens on `feat/tickethub`. Task 0 skips `git init`.
- R-2: `Hold` and `HoldItem` **models** are created in Task 3, because `EventSeat.hold` and the GA availability calculation need them. Task 4 adds the hold service logic.
- R-3: `Order` and `OrderItem` **models** are created in Task 7, because `PromoReservation.order` needs them. Task 8 adds checkout and `create_order`.
- R-4: Task 2's publish transition does not build inventory. Task 3 wires `build_event_inventory` into `transition_event(→published)`. Task 2 creates `apps/refunds/services.py::start_event_cancellation` as a no-op stub, which Task 13 fills in.
- R-5: Extra dev dependencies: `pytest-repeat`, `hypothesis`, `pytest-freezer`, `factory_boy`, `pytest-cov`, `pytest-django`.

Task decisions:
- D-0.1 — `AuditLog.organization_id`/`actor_id` are plain integer columns, no FKs — Organization/User models don't exist until Task 1, and a later AUTH_USER_MODEL swap would break migrations — lazy FK strings to not-yet-existing models (migration fails now). **Resolved by D-1.4 (Task 1).**
- D-0.2 — Runtime deps: Django 5.2, DRF, drf-spectacular, psycopg 3, dj-database-url, httpx, python-json-logger, celery, redis, gunicorn — the plan's Tech Stack list was not read, so chosen from the spec stack — django-redis (Django's built-in Redis cache is enough), psycopg2.
- D-0.3 — `fake-psp` in compose is a sleeping python:3.12-slim stub — real service arrives in Task 9 — building a real image now.
- D-0.4 — web runs gunicorn with `--reload` in compose (dev stack, bind mount) — keeps the running service on current code — baking code into the image only.
- D-0.5 — Host ports 18000 (web), 15432 (postgres), 16379 (redis), 18001 (fake-psp), all overridable via `.env` — 8765/8766/5432 are taken on this host — the default 8000/5432/6379. The plan's `curl localhost:8000/healthz` therefore becomes `curl localhost:18000/healthz`.
- D-0.6 — Compose `env_file` is `required: false` — a fresh checkout without `.env` must still run, and settings.py defaults cover it — requiring `.env`.

- D-1.1 — Membership is itself a `TenantModel`, and the members API uses the standard mixin/for_org path — one isolation mechanism everywhere — a bespoke queryset.
- D-1.2 — `resolve_tenant` runs before DRF permission checks (after authentication) so `RoleAllowed` can see the membership; resolution happens only for authenticated users — otherwise anonymous callers would get 404 instead of 401.
- D-1.3 — Members API changes (add by email per D-1.6, role change, removal) go through `services.py` with row locks on owners for the last-owner rule — racing demotions could otherwise leave zero owners — a check without locking.
- D-1.4 — AuditLog FK migration renames columns then alters to FK so existing data survives — drop/re-add (loses data). Existing rows with orphan org ids would fail the FK constraint (dev data only).
- D-1.5 — Permissions are enforced by the mixin itself: `get_permissions()` always prepends `IsAuthenticated` and `RoleAllowed`; `__init_subclass__` raises TypeError if the mixin comes after APIView in the MRO or any `required_action` value is not an `ACTIONS` key — a subclass cannot silently drop the role check or hit a 500 on a typo — relying on `permission_classes` alone. Project default is now `IsAuthenticated`; public endpoints must opt out with `AllowAny` explicitly (but never on a TenantViewMixin view).
- D-1.6 — Members are added by exact, case-insensitive `email` (write-only); a raw user PK is not accepted. "No such user" (also ambiguous email shared by 2 users) and "already a member" return the identical 400 body. Responses expose email/username only of this org's members. Known limitation: an owner can still test whether an exact email is registered (201 vs 400), and a user can be added without consent — accepted; invitation/accept flow is out of scope — PK create (global user enumeration), invites.
- D-1.7 — `TenantViewMixin.get_object` converts Http404 to a bare `NotFound()`, so foreign id, nonexistent id and non-member all give `{"detail":"Not found."}`.
- D-1.8 — Concurrency: `services.add_member` creates inside a savepoint and maps IntegrityError to the same `CANNOT_ADD` 400; `change_role`/`remove_member` lock owner rows (id order) then re-fetch the target `FOR UPDATE` and raise `NotFound` (404) if it vanished — no stale-instance deletes, no duplicate audit rows, no 500 — rejected: validate-then-write without locks. Postgres READ COMMITTED re-evaluates the `role=owner` filter after the lock wait, which is what makes the last-owner guard race-free.

- D-2.1 — Domain errors map to HTTP via DRF `APIException` subclasses (`Conflict` base in `apps/common/exceptions.py`) plus a custom exception handler for `ProtectedError` — the Conventions section promised one place — a per-view try/except.
- D-2.2 — Price tier overlap is validated in the service under a `select_for_update` lock on the event row (no DB exclusion constraint) — serializes concurrent writes per event without needing `btree_gist` — optional exclusion constraint (needs extension).
- D-2.3 — Event `venue` and Section `kind/capacity/rows` are immutable after create; Event `status` only changes via transition endpoints — changing them would orphan seats/tiers or bypass the state machine — allowing PATCH.
- D-2.4 — Tier section must belong to the event's venue (400) — a price for a foreign venue's section can never be sold — free choice.
- D-2.5 — Section: `UNIQUE(venue, name)`; seated rows limited to 5000 seats/row and 50000/section, duplicate row names rejected — bounds a single bulk_create — unbounded.
- D-2.9 — One router in `config/api_urls.py` instead of per-app routers; `/api-auth/` mounted for the browsable UI; `/` -> 302 `/api/` — two routers on the same prefix hid every root but the first — per-app routers.
- D-2.10 — Static files via whitenoise; `STATIC_ROOT=/opt/static` (outside the bind mount), `collectstatic` in the Dockerfile, `WHITENOISE_USE_FINDERS = DEBUG` — gunicorn does not serve static — nginx.
- D-2.6 — `transition_event` validates against the freshly locked row and updates the passed instance's `status` in place; returns the locked instance.
- D-2.7 — Event DELETE only in `draft` (else 409, audit `event.deleted`) — deleting a live event would bypass cancel/refund — allowing delete of any status.
- D-2.8 — Section `(venue, name)` uniqueness is validated in the serializer (venue from context) and a lost race is caught as IntegrityError in a savepoint -> 400 — DRF generates no validator since `venue` is not a serializer field — letting it 500.

- D-3.1 — `claim_*` raise `RuntimeError` when `connection.in_atomic_block` is False — a FOR UPDATE lock in autocommit is released immediately, which would silently break exclusivity — docstring only.
- D-3.2 — `build_event_inventory` also runs on `→ on_sale` (R-4) so sections added after publishing get inventory; seated EventSection.capacity = seat count, general = Section.capacity.
- D-3.3 — `HoldItem.event_seat` on_delete PROTECT; `HoldItem.section` PROTECT with no reverse accessor.

- D-4.1 — Event row is locked with raw `SELECT ... FOR SHARE` (Django has no FOR SHARE) so concurrent holds do not block each other but a status transition (FOR UPDATE) waits — one-row FOR UPDATE would serialize every hold of an event.
- D-4.2 — Domain errors for holds are plain exceptions mapped in `apps.common.exceptions` (NoPriceTier stays in catalog) — single mapping place per Conventions — self-mapping APIException subclasses.
- D-4.3 — DELETE on a hold works whatever the event status; GET needs on_sale or sold_out (404 otherwise) — releasing only returns stock; hiding non-on_sale events from public reads — 404 on both.
- D-4.4 — One active hold per (event, normalized buyer email), serialized by `pg_advisory_xact_lock(hashtext('hold:<event>:<email>'))`; GARequest with a repeated section is a 400 — avoids ambiguity.
- D-4.5 — Deadlock retry is skipped when `create_hold` is called inside an outer transaction (a retry cannot restart it); second deadlock -> `HoldContention` 409.
- D-4.6 — Throttle counters are keyed per client IP. `NUM_PROXIES` (env `THROTTLE_NUM_PROXIES`, default 0) makes DRF use `REMOTE_ADDR` and ignore a client-supplied `X-Forwarded-For`; with it unset DRF would trust the raw XFF header and every limit would be bypassable. Behind N trusted proxies set it to N. `/api-auth/login/` is a Django LoginView, so `ThrottledLoginView` counts POSTs only.
- D-5.1 — `expire_due_holds` per batch: pick due ids unlocked, lock their HELD EventSeats (id order), THEN lock Hold rows `FOR UPDATE SKIP LOCKED` (re-checking ACTIVE and due), then `release_hold(h, EXPIRED)` — keeps the canonical seats-before-hold order (checkout takes seats first), so expiry cannot deadlock with conversion; a plain `SKIP LOCKED` select of holds first would reverse the order — locking Hold rows first.
- D-6.1 — Fixed discount: D = min(amount_off, sum(unit)), split by largest remainder using integer arithmetic only (floor of D*u/S, leftover cents to biggest remainders, ties to lower index), so sum of line discounts == D exactly — why: exactness without float — rejected: rounding each share (sum drifts), dumping the remainder on the last line.
- D-6.2 — Percent discount rounds half-up per line; 0 and 100 are valid percents; zero unit price is allowed; fee floor of 1.00 applies even when net is 0 (a 100%-off ticket still pays fee + VAT on fee) — why: matches brief.
- D-6.3 — Promo validation lives in `PromoTerms.__post_init__`, so an invalid promo can't even be constructed; `price_order` validates prices (non-bool int, >= 0, non-empty list).

## Hand-off notes

- Task 7/8/13: add `EventSeat.order_item` FK set by `mark_sold`; `release_sold_seat` must filter `status=SOLD, order_item=<expected>` (until then double-refund is NOT fully guarded: a SOLD seat has no owner column). Refund flows must verify the order item is unrefunded under the seat lock.
- Task 7 (promos): reservation release runs only from the beat path (`expire_due_holds`). Lazy read-side expiry and `release_hold` via DELETE never call it, so the promo limit check must ignore reservations whose hold is not ACTIVE or whose `expires_at <= now`. Don't rely on the beat alone.
- Task 13 (refunds): lock ALL the order's seats first (id order), then apply GA `sold_count` decrements, then seated-section decrements (ascending section id) - use `release_sold(event, seat_ids, ga_quantities)` with the same Seat/section ids given to the claims. Releasing seat by seat and section by section in mixed order can deadlock against a concurrent mixed purchase. `release_sold` silently skips seats that are no longer SOLD: Task 13 must compare its return value with the number of seats it meant to free and treat a mismatch as an error. Task 13 should also add a test that sells the SAME catalog seat id in two events and checks that releasing it in one leaves the other SOLD with an unchanged `sold_count`.
- Tasks 4/8: the service boundary may map a Postgres deadlock (SQLSTATE 40P01) to one retry or a 409.
- Task 4 (done): seats use `EventSeat.held_until`, GA uses `Hold.expires_at` + `Hold.status`. Extending, releasing or expiring a hold must update both, and releasing a hold must clear its EventSeats (status AVAILABLE, hold/held_until null).
- Sections added to the venue after `on_sale` get inventory only on the next `build_event_inventory`; until then their seats have no EventSeat rows, count as unknown, and `claim_seats` treats them as unavailable.
- Task 8 (checkout): a hold converts via `claim_seats(..., ignore_hold_id=hold.id)` + `mark_sold`, then `Hold.status=CONVERTED`; take EventSeat locks before touching the Hold row (same order `release_hold` uses). Reuse `OrderThrottle` (scope `orders`) on order endpoints. Expiry sweeper (later task) should call `release_hold(hold, Hold.Status.EXPIRED)`. After taking the seat locks, re-check `Hold.status == ACTIVE and expires_at > now` (re-read the hold) so a concurrently released or expired hold can never be converted.

## Gotchas

- Inventory tests: `pytest.mark.django_db` (non-transactional) wraps each test in atomic, so "outside atomic" RuntimeError tests live in the `transaction=True` module. `run_concurrently` lives in `tests/concurrency.py`. Verified the race tests fail if `select_for_update` is removed.
- inventory<->sales FKs are circular: migrations are `inventory.0001`, `sales.0001`, `inventory.0002`; `migrate inventory zero` then `sales zero` works.

- Threaded concurrency tests (helper `run_concurrently(calls)` in `tests/concurrency.py`): mark `@pytest.mark.django_db(transaction=True)` (threads must see committed data), release workers with a `threading.Barrier`, and call `connection.close()` in each thread's `finally` or teardown hangs. Run them repeatedly with `--count=5` (pytest-repeat), e.g. `make test T="tests/tenancy --count=5"`.

- `pytest --reuse-db` keeps the test DB; after adding migrations run once with `make test T="tests --create-db"` if schema looks stale.
- DRF `UniqueTogetherValidator` is not generated for Membership (organization isn't a serializer field), so duplicate checks are explicit in the serializer.

- Host ports (override in `.env`): web 18000, postgres 15432, redis 16379, fake-psp stub 18001. 8765/8766/5432 are taken by other containers on this machine.
- `make test` uses `compose run --rm --build -T web pytest ...` (not `exec`), so it works even when the gunicorn web service is down/crashing. Source is bind-mounted at /app, so tests run on current code; rebuild only needed for dependency changes (`--build` is automatic).
- Request id is stamped on every LogRecord through `logging.setLogRecordFactory` (installed in `CommonConfig.ready`), not only via a handler filter, so pytest `caplog` records carry `request_id`.
- Celery eager mode never runs `before_task_publish` or reads headers, so the publish/prerun/postrun handlers are unit-tested directly (`tests/common/test_logging.py`); the eager test only proves the contextvar is visible in-process.
- Root logger level is INFO, so tests wanting log records use `caplog.at_level(logging.INFO)`.
- Redis cache backend is Django's built-in `django.core.cache.backends.redis.RedisCache` (no django-redis). Tests hit the compose redis.
- `tests/conftest.py` has an autouse fixture that resets `request_id_var` around every test, so request ids don't leak between tests.
- DB CHECK constraints pass when the column is NULL (SQL three-valued logic): `Q(capacity__gt=0)` alone does not reject `capacity=NULL`; write `capacity__isnull=False` explicitly.
- `tests/factories.py` imports catalog models at module bottom, so factories import only after apps are loaded (pytest-django handles this).
- Nested routers are plain regex prefixes in `DefaultRouter` (`venues/(?P<venue_pk>[^/.]+)/sections`); `_ParentScopedMixin` in `catalog/views.py` resolves the parent via `for_org` and raises bare `NotFound`.

## Task log

- Task 0 — skeleton, compose stack, test harness, JSON logging with request_id (HTTP and Celery), money helpers, AuditLog — commits: none yet (staged, awaiting user review) — tests 10 passed
- Task 1 — tenancy core: Organization/Membership/Role, TenantModel + for_org, TenantViewMixin (404 semantics, 403 for role), RoleAllowed, TenantPrimaryKeyRelatedField, members API with last-owner guard, AuditLog FKs — commits: none yet (staged, awaiting user review) — tests 44 passed (34 tenancy)
- Task 2 — catalog: venues, sections (+bulk seat generation), seats, events with status machine, time-based price tiers with overlap guard, refunds stub, audit — commits: none yet (staged, awaiting user review) — tests 139 passed (95 catalog incl. parametrized matrix)
- Task 3 — inventory: EventSeat/EventSection, build/claim/mark_sold primitives, Hold/HoldItem models, inventory built on publish/start-sales, thread race tests — commits: none yet (staged, awaiting user review) — tests 184 passed (inventory 20, ×5 repeat all green)
- Task 4 — holds: atomic create_hold (event FOR SHARE -> advisory buyer lock -> seats -> GA), release_hold, public hold endpoints, per-IP throttling incl. auth endpoints, 50-thread concurrency test — commits: none yet (staged, awaiting user review) — tests 239 passed (sales 43+20 concurrency, ×5 repeat all green)
- Task 5 — hold expiry: `expire_due_holds` + `sales.expire_holds` beat task (30 s), read-side expiry tested end to end, one active hold per buyer/event tested — commits: none yet (staged) — tests 255 passed (7 new)
- Task 6 — pricing service `apps.sales.pricing.price_order` (pure, per-line half-up, largest-remainder fixed discount, hypothesis property test) — commits: none yet (staged) — tests 273 passed (18 new)
