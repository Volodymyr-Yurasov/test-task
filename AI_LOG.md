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

## 2026-12-10, Claude Code, Task 4 (holds)
- Prompt: atomic hold creation with row locks, the mandatory 50-thread HTTP concurrency test, public hold endpoints identified by an unguessable token, and per-IP rate limiting (also on the login endpoints).
- Accepted: lock order event FOR SHARE -> per-buyer advisory xact lock -> one claim_seats -> GA claims by section id; price snapshot per HoldItem; one active hold per buyer and event; `release_hold` frees only seats still pointing at the hold; deadlock retried once then 409; throttles read rates from env at call time and keep counters in Redis.
- Adjusted: GET/DELETE on a hold require the buyer email (404 on mismatch) so a leaked token is not enough; domain errors are plain exceptions mapped in `apps.common.exceptions`; `/api-auth/login/` is a Django view so it gets its own throttled subclass; tests disable throttling globally and use a unique client IP in throttle tests because Redis counters outlive a test run. The advisory lock was mutation-checked (removing it fails the same-buyer race test 5/5).
- Adjusted (review fix round): without `NUM_PROXIES` DRF keyed throttles on the client-supplied X-Forwarded-For, so every limit was bypassable -> `THROTTLE_NUM_PROXIES` (default 0 = REMOTE_ADDR) plus spoofed-XFF regression tests; deadlock retry recomputes `now`; all prices computed before any write; draft events 404 on the public POST; email compared with `hmac.compare_digest`; GET allowed on sold_out events.
- Caught in review: rate limits keyed on the client-controlled `X-Forwarded-For` header (DRF does that when `NUM_PROXIES` is unset), so a random header per request bypassed every limit, including login brute-force → `NUM_PROXIES` from env (default 0, uses the socket address), with spoofed-header regression tests for holds and token login.
- Caught in review: prices were computed after the first writes, the deadlock retry reused a stale timestamp, draft events were discoverable via a 409, and the email check wasn't constant-time → prices before any write, fresh `now` per attempt, drafts return 404, `hmac.compare_digest`.

## 2026-12-10, Claude Code, Task 5 (hold expiry)
- Prompt: Celery beat task that expires due holds in batches with SKIP LOCKED, read-side expiry checks tested end to end, and the one-active-hold-per-buyer limit.
- Accepted: reuse `release_hold(hold, EXPIRED)` so only EventSeats still pointing at the hold are freed; promo release is a no-op hook until Task 7; beat schedule every 30 s in settings.
- Adjusted: Hold rows are locked after the EventSeat rows (not first) to keep the seats-before-hold lock order used by checkout; read-side expiry and the buyer limit already existed from Task 4, so only tests were added for them.

## 2026-12-10, Claude Code, Task 6 (pricing)
- Prompt: pure pricing function exact to the cent: per-line percent or fixed discount (largest-remainder split), 5% fee with 1.00 minimum, 21% VAT on ticket and fee, per-line half-up rounding, input validation, hypothesis property test.
- Accepted: integer-only largest-remainder split; PromoTerms validates itself on construction; order totals are plain sums of line totals.
- Adjusted: property test also asserts sum of line discounts == order discount (== min(amount_off, gross) for fixed), net >= 0, net == unit - discount, and all line fields are exact ints; validation tests build PromoTerms inside the test because construction itself raises.

## 2026-12-10, Claude Code, Task 7 (promo codes)
- Prompt: promo codes with CRUD API, validation, reservation at checkout, redemption at payment, and a usage limit that holds under 101 parallel threads; Order/OrderItem models and EventSeat.order_item ahead of Task 8; harden PromoTerms.
- Accepted: promo row lock serializes reserve and redeem; reservations count only while ACTIVE, unexpired and with a live hold; used_count changes only at redeem; release wired into release_hold so DELETE and beat both free the slot.
- Adjusted: a CONVERTED hold keeps counting (otherwise a paid-but-unredeemed order loses its slot); release_promo is lock-free to avoid beat-batch deadlocks; circular migrations promos/sales/inventory ordered by hand; the concurrency test was mutation-checked (removing select_for_update makes it fail).
- Caught in review: redeem judged reservation liveness differently from the counting query (a slot could be double-spent) → one shared liveness filter; the usage limit could be lowered under live reservations → checked under the promo row lock; an IntegrityError was mislabelled as a user rejection → mapped correctly; reservation expiry used order-or-hold → min(order, hold); the contended redeem test only asserted `<= 1` → exactly 1.

## 2026-12-10, Claude Code, Task 8 (checkout)
- Prompt: turn an active hold into a priced PENDING_PAYMENT order (prices from the hold snapshot, GA expanded per ticket), promo reservation, idempotent per hold, public checkout endpoint with throttling, audit, and race tests.
- Accepted: lock the Hold row, re-check state and email under the lock, create the order, then reserve the promo (promo lock last); a promo rejection rolls back the whole transaction; random `TH-` numbers retried on collision; checkout does not sell seats or redeem (payment does).
- Adjusted: the checkout-vs-release race test found a deadlock — the OrderItem foreign key check takes a KEY SHARE lock on the seat, which conflicted with release's FOR UPDATE seat lock — so release/expiry now lock seats with FOR NO KEY UPDATE; the parallel-checkout test was mutation-checked (removing the Hold lock makes it fail).
- Caught in review: checkout read the clock before waiting on the Hold row lock, so a checkout queued past the hold's expiry could still succeed → clock read after the lock; the switch to `FOR NO KEY UPDATE` in release/expiry had no proof it still excludes a new buyer's claim on the same seat → added a release_hold vs create_hold race test and documented why it is safe (D-8.2).
