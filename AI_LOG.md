# AI usage log

## 2026-12-10, Claude Code, Task 0 (skeleton, compose, logging)
- Prompt: bootstrap TicketHub repo skeleton, docker compose stack, test harness, JSON logging with request_id propagated to Celery.
- Accepted: uv project, compose stack, request-id middleware + Celery signals, money helpers, AuditLog.
- Adjusted: AuditLog organization/actor kept as plain integer columns until the tenant/user models exist (Task 1); `make test` uses `compose run --rm` so tests do not depend on gunicorn being up.
- Caught in review: `docker compose up` failed on a fresh checkout because `env_file: .env` was required while `.env` is gitignored → made `env_file` optional (settings have defaults).
- Caught in review: request_id propagation into Celery was only tested in eager mode, which never runs `before_task_publish` → added direct tests for the publish, prerun and postrun signal handlers.
- Caught in review: agent-written notes in PROJECT_CONTEXT.md had garbled decision entries → rewritten in a consistent `decision — why — alternatives` format.
- Human decision: host ports moved to 18000/15432/16379/18001 (clashes on the dev machine), configurable via `.env`.

## 2026-12-10, Claude Code, Task 1 (tenancy core)
- Prompt: implement organizations, memberships, queryset-level tenant isolation (TenantModel.for_org), 404-for-non-member semantics with 403 for insufficient role, roles/ACTIONS matrix, and the members API with a last-owner guard.
- Accepted: TenantViewMixin resolving org+membership in one query, RoleAllowed, TenantPrimaryKeyRelatedField, members viewset, shared api/member fixtures and factories.
- Adjusted: AuditLog organization/actor converted from plain integers to real FKs via a data-preserving reversible migration; tenant resolution runs only for authenticated users so anonymous requests get 401/403 rather than 404; last-owner checks lock owner rows in a transaction.
- Caught in review: role checks depended on the order of base classes and the DRF default was AllowAny, so a later view could silently drop them → `IsAuthenticated` is now the project default, the mixin always prepends `IsAuthenticated` + `RoleAllowed`, and a mis-ordered mixin or an unknown action fails at class creation.
- Caught in review: the members API took a global user ID and echoed the username, letting any owner enumerate usernames across tenants → members are added by exact email, and "no such user" and "already a member" return the same 400.
- Caught in review: a foreign-object 404 had a different body from the tenant-resolution 404 → `get_object` raises a bare `NotFound()`, and a test checks the bodies are equal.
- Caught in review: `TenantPrimaryKeyRelatedField` crashed without a request in the serializer context (would break OpenAPI generation) → falls back to an empty queryset.
- Adjusted (concurrency): member add/remove/demote re-fetch and lock rows, add_member catches the unique-violation race, and threaded Postgres tests (barrier, connection.close in each thread) cover last-owner and duplicate-create races.
- Caught by the user: concurrent cases had no tests → added threaded Postgres tests (two owners removed at once, demote + remove, 5 duplicate adds, double delete); fixed the duplicate-add 500 → 400 and stale-row deletes → 404.

## 2026-12-10, Claude Code, Task 2 (catalog)
- Prompt: implement venues, sections with bulk-generated seats, seats, events with a status state machine, time-based price tiers, and the tenant-scoped catalog API with role checks and audit.
- Accepted: models inheriting TenantModel, ALLOWED_TRANSITIONS with a row-locked `transition_event`, `unit_price_at` with half-open windows, nested sections/price-tiers routes that 404 on a foreign parent, TenantPrimaryKeyRelatedField on every FK.
- Adjusted: publish does not build inventory yet (hook left for Task 3) and cancel calls a no-op refunds stub (Task 13); price tier overlap is checked under an event row lock instead of an exclusion constraint; a general-section CHECK needed an explicit `capacity IS NOT NULL` because NULL passes SQL checks; domain errors are mapped through a shared exception handler (409).
- Caught in review: a duplicate section name in a venue returned 500 (no unique validator because `venue` isn't a serializer field) → validated in the serializer, and the IntegrityError race is mapped to 400.
- Caught in review: several tests asserted only status codes, and cross-tenant PATCH/DELETE on tiers, sections and events was untested → added DB-state and audit assertions plus foreign-ID PATCH/DELETE tests.
- Caught in review: events could be deleted in any status, bypassing cancel/refund → DELETE is draft-only (409 otherwise) and audited.
- Caught in review: section list was N+1 on seat count → annotated `Count("seats")` with a query-budget test; added a threaded price-tier overlap race test.
- Adjusted (after live check): per-app routers replaced by one router in `config/api_urls.py` with a public API root, `/api-auth/` login mounted, `/` redirects to the API, and static files served by whitenoise (collectstatic in the image).
- Caught by the user (live check): two routers were mounted under `api/`, so the API root listed only `members`; the browsable UI had no CSS under gunicorn, no login link, and `/` returned 404 → one router in `config/api_urls.py`, WhiteNoise static, `api-auth/`, `/` → `/api/`, plus `POST /api/auth/token/` for token login.

## 2026-12-10, Claude Code, Task 3 (inventory)
- Prompt: per-event inventory (EventSeat/EventSection with a DB CHECK against overselling), row-lock claim primitives for seats and general admission, Hold/HoldItem models, inventory built on publish/start-sales, real-thread race tests.
- Accepted: lock order EventSeat rows (one claim_seats call, id order) -> GA EventSection rows (ascending id) -> seated EventSection UPDATEs (ascending id); claims do not mutate and refuse to run outside `transaction.atomic()`; GA availability is one aggregate query run after the EventSection lock.
- Adjusted: circular inventory<->sales FKs split migrations into 0001/0002; `build_event_inventory` also runs on `on_sale`; unknown seat ids count as unavailable; race tests were mutation-checked (removing `select_for_update` makes them fail). After review: `mark_sold` now refuses non-AVAILABLE/HELD seats (409) and bumps counts only after the check; `release_sold_seat` is a guarded no-op unless the row is SOLD; `release_sold` refund helper follows the lock order, with an order_item hand-off for Task 7/8; claims validate arguments; lock order documented; `run_concurrently` moved to `tests/concurrency.py`.
- Caught in review: `release_sold_seat` had no ownership guard (a duplicate refund could free a seat re-sold to someone else) and `mark_sold` neither checked state nor count (a retried call double-counted `sold_count`) → `mark_sold` updates only AVAILABLE/HELD rows inside a savepoint and raises on a count mismatch; release touches only SOLD rows; the full ownership check (`EventSeat.order_item`) is a hand-off for Tasks 7/8/13.
- Caught in review: the lock order was documented differently in three places, and a refund of a mixed order could deadlock against a mixed purchase → one canonical order (seats → GA sections → seated sections) and a `release_sold` helper that follows it.
- Caught in review: `release_sold` was not scoped to an event and took EventSeat ids where `claim_seats` takes catalog Seat ids, so a refund could free sold seats in another event → it now takes the event plus the same ids as the claim functions and validates everything before writing.
