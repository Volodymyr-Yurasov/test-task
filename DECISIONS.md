# Decisions

The choices that shape TicketHub, each with context, decision, alternatives and consequences. The code is the
source of truth; `docs/PROJECT_CONTEXT.md` has the long per-task list (D-x.y ids are referenced below).

## 1. Seat and capacity locking: PostgreSQL row locks only (D-3, D-4, D-11.1)

**Context.** Thousands of buyers can ask for the same seat at once; a seat must never be sold twice, and a general
admission (GA) section must never be oversold.
**Decision.** Everything is decided inside one PostgreSQL transaction. A hold takes the `Event` row `FOR SHARE`,
then a per-buyer advisory lock (`pg_advisory_xact_lock(hashtext('hold:<event>:<email>'))`, so one active hold per
buyer and event), then **one** `SELECT ... FOR UPDATE ORDER BY id` over all requested `EventSeat` rows. GA uses a
counter row (`EventSection`, locked, then one aggregate over active unexpired hold items against its capacity).
The global lock order is Payment -> Order -> Event(share) -> EventSeat (id order) -> GA sections (id order) ->
seated sections -> Hold -> Promo; refunds, finalization, box office and expiry follow it. Backstops in the schema:
partial unique index `one_sold_item_per_seat` (WHERE status='sold'), `CHECK (0 <= sold_count <= capacity)`, one live
payment per order, one open shift per cashier.
**Alternatives.** Redis `SET NX` seat locks (a second source of truth that can disagree with the database after a
crash or eviction); optimistic version columns with retries (a retry storm on hot seats); serializable isolation
(aborts under contention, harder to reason about).
**Consequences.** Correctness needs no extra infrastructure and is proven by thread tests (50 holds on one seat: one
winner) and by the load test (200 buyers, 100 seats, `double_sales=0`). Ordered locking removes lock cycles; a
Postgres deadlock can still be reported by the driver, so hold creation retries once and then answers 409
`hold_contention`. Hot events serialize on their seat rows, which is the intended behaviour. Throughput is bounded by
the database, not by a cache.

## 2. Pricing order and half-up rounding per line (D-6)

**Context.** Money must be exact and reproducible, and refunds must split exactly.
**Decision.** Per ticket line: `discount -> net = unit - discount -> fee = max(5% of net, 1.00) -> VAT 21% on net and
on the fee -> total`. Every step is rounded `ROUND_HALF_UP` to whole cents **per line**, never on the order total, so
the order total is the sum of its line totals. A fixed discount is split across lines by largest remainder in integer
arithmetic so the line discounts add up to exactly the discount. Prices are integer cents; `Decimal` only inside the
calculation.
**Alternatives.** Rounding once on the order total (a line refund would no longer add up); banker's rounding (surprises
accountants and tests); floats (never).
**Consequences.** A partial refund of one ticket returns exactly that line's net + VAT (plus fee + VAT on the fee when
the organizer cancels or a late payment is cancelled). The pure `price_order` is covered by a hypothesis property test.

## 3. Tenant isolation (D-1)

**Context.** Many organizations share one database; a leak across them is the worst bug class here.
**Decision.** Every tenant-owned model inherits `TenantModel` (`organization` FK) and is queried only through
`Model.objects.for_org(org)`. `TenantViewMixin` resolves the organization from `X-Organization` and the user's
membership, scopes `get_queryset`, always prepends `IsAuthenticated` + `RoleAllowed` (a subclass cannot drop them) and
refuses to be declared in the wrong base order. A foreign object, an unknown organization and a non-member all answer
the same `404` (never 403) so ids and slugs cannot be probed. Foreign keys in request bodies go through
`TenantPrimaryKeyRelatedField`, which resolves its queryset from the request's organization.
**Alternatives.** Schema or database per tenant (operational weight for no benefit at this size); Postgres row-level
security (good defence in depth, but needs a per-request `SET` and complicates pooling and Celery); filtering by hand
in every view.
**Consequences.** One place to review. The permission matrix (16 actions x 4 roles + anonymous + non-member) and a
cross-tenant sweep over every detail and sub-resource URL guard it. Public endpoints derive the organization from the
event or hold token and never expose sequential ids.

## 4. Out-of-order and duplicate webhooks (D-10)

**Context.** The PSP retries, duplicates, delays and reorders events; the webhook must be safe regardless.
**Decision.** The HMAC signature is checked over the raw body bytes before parsing (300 s tolerance). Events are
deduplicated by `psp_event_id` (unique, inserted in a savepoint). The payment is locked `FOR UPDATE` and follows a
monotonic state machine: `CREATED -> FAILED | SUCCEEDED`, `FAILED -> SUCCEEDED` (money is real), `SUCCEEDED` is
terminal; repeats and older states are `ignored_stale`, a different amount or payment id is `ignored_mismatch`. All
of them still answer 200 so the PSP stops retrying; only a bad signature or malformed event answers 400.
**Alternatives.** Trusting arrival order or timestamps (the PSP reorders on purpose); a queue between webhook and
state change (more moving parts, same invariants needed).
**Consequences.** A `payment.failed` that arrives after `payment.succeeded` cannot undo a payment. Known limit: a
checkout retry during a delayed `failed` webhook sees the old dead link until the webhook lands (D-10.8).

## 5. Payment after the hold expired (D-11)

**Context.** The buyer can pay after the 10 minute hold lapsed or was released; the money is already taken.
**Decision.** Finalization always re-claims the order's tickets under the normal locks with `ignore_hold_id` (our own
expired or released hold counts as free). If every ticket is still free and the promo can still be redeemed, the late
payment is honoured (order PAID, hold CONVERTED). Otherwise the order is CANCELLED (`late_payment_inventory_lost`, or
`late_payment_event_closed` when the event is no longer selling), items VOID, the promo reservation released, and the
payment is refunded **in full including the fee** in the same transaction (`late:{payment id}` idempotency key). A
beat sweep refunds flagged payments that somehow lack a refund.
**Alternatives.** Always cancel after expiry (punishes buyers when nobody else wanted the seat); always honour (could
double-sell).
**Consequences.** Nobody pays for tickets they cannot have, and no seat is sold twice. A payment for an order that is
already paid (double charge) is flagged `duplicate_charge` and refunded too; neither case counts as revenue.

## 6. Promo codes: reserved at checkout, counted at payment (D-7, D-8)

**Context.** A limited code must not be oversubscribed, but abandoned checkouts must not burn it.
**Decision.** Checkout reserves a slot (`PromoReservation`, active, expiring with the hold) under the promo row lock;
`used_count` changes only when the order is paid (`redeem_promo`). Capacity checks count `used_count` + live
reservations, ignoring reservations of dead holds. Release happens on hold release, expiry and cancellation, without
taking the promo lock. Refunds do not give a use back.
**Alternatives.** Count at checkout (abandoned carts burn codes); count only at payment (oversubscribed under
concurrency).
**Consequences.** The 101-thread test on a 100-use code ends with exactly 100 redemptions. A late payment whose code
is exhausted is cancelled and refunded (section 5).

## 7. Money as integer cents (D-0, conventions)

**Context.** Floating point cannot represent prices; rounding must be explicit.
**Decision.** All amounts are `BigIntegerField` `*_cents`, currency EUR; calculations use `Decimal` and
`apps.common.money.round_cents`; the API exposes cents. `float` is not used for money anywhere.
**Alternatives.** `DecimalField` (fine, but every consumer must remember the scale; sums over millions of rows are
slower); floats.
**Consequences.** Exact sums in SQL, trivial CSV/report totals, a single rounding helper.

## 8. Adding an index to a 50M-row table without downtime

**Context.** A plain `CREATE INDEX` blocks writes for the whole build; a `NOT NULL` column added with a default and
validated in one step rewrites or scans the table under an exclusive lock.
**Decision.** This is the procedure we would follow; no such migration exists in the repo yet (every current
migration runs on small tables). Indexes: a migration with `atomic = False` using `AddIndexConcurrently` (`CREATE INDEX CONCURRENTLY`
cannot run inside a transaction), preceded by `SET lock_timeout` so a blocked DDL fails fast instead of queueing
behind a long transaction and stalling every query after it; on failure drop the invalid index and retry. New NOT NULL
column: (1) add it nullable (metadata only), (2) deploy code that writes it, (3) backfill in batches of a few
thousand rows in separate transactions (no long locks, bounded WAL), (4) `ADD CONSTRAINT ... CHECK (col IS NOT NULL)
NOT VALID` (brief lock, no scan), (5) `VALIDATE CONSTRAINT` (scans without blocking writes), (6) optionally
`SET NOT NULL` (PostgreSQL 12+ reuses the validated check and skips the scan) and drop the check.
**Alternatives.** Maintenance window; `pg_repack`/shadow table (heavy); adding the column with a volatile default.
**Consequences.** Several deploys instead of one, but no write outage. Every migration in the repo is tested to be
reversible (`tests/test_migrations.py`).

## 9. Refunds: one model, reasons decide the money (D-12, D-14.2)

**Decision.** `refund_items` computes per line `net + VAT` (+ `fee + VAT on fee` only for `event_cancelled` and
`late_payment`), against one PSP payment, under the lock order of section 1. Refunds are idempotent by key and
submitted to the PSP by a Celery task (retry with backoff for transient errors, 4xx marks the refund `rejected`).
The sum of a payment's refunds can never exceed it (checked under the payment lock). A manager may refund at most
50 000 cents per refund; owners and the system have no limit. Box-office orders are refunded offline (no PSP,
`payment=None`) under the same checks. Reports count only `customer` and `event_cancelled` refunds as revenue
reduction.
**Alternatives.** Refunding the order total (breaks partial refunds); a separate model per reason.
**Consequences.** Freed seats are resold, the sold-out state reopens, and the money trail is audited.

## 10. Event cancellation as a resumable job (D-13)

**Decision.** `-> cancelled` only creates an `EventCancellationJob` and schedules a task after commit (nothing is
locked in the transition, which would deadlock with payment finalization). The task cancels pending orders, releases
holds, then refunds every paid order with key `event-cancel:{event}:{order}` and the fee included. Progress
(`total/processed/failed`) is exposed at `/api/events/<id>/cancellation/`; counters are guarded by a `run_id` so an
overlapping re-run cannot corrupt them; a stale RUNNING job is re-enqueued by beat.
**Consequences.** A crash or retry never double-refunds (idempotency keys, payment cap); failures are visible and
re-runnable from the admin.

## 11. Webhook endpoint stays a plain Django view (D-10.5)

**Decision.** It must read the exact bytes for the HMAC, so it is not a DRF view; the OpenAPI schema documents it with
a post-processing hook (`apps/common/openapi.py`). **Alternative.** `@api_view` (body already consumed/parsed
by DRF's request wrapper). **Consequence.** One more thing to keep in sync by hand; covered by `test_openapi.py`.

## 12. Production settings are opt-in by `DJANGO_DEBUG=0` and fail fast

**Decision.** With `DJANGO_DEBUG=0` the app refuses to start without a real `DJANGO_SECRET_KEY` (50+ chars, not the
dev default) and `DJANGO_ALLOWED_HOSTS`, and turns on SSL redirect, HSTS (1 year, subdomains, preload), secure
cookies, and `X-Forwarded-Proto` trust only when `DJANGO_BEHIND_TLS_PROXY=1`. The PSP webhook and `/healthz` are exempt
from the SSL redirect because the PSP calls the web service over plain HTTP inside the network.
`check --deploy` is clean in that mode (tested). Dev mode (`DJANGO_DEBUG=1`, the compose default) keeps `*` hosts and
no HTTPS settings, so `check --deploy` warns there by design.
**Alternatives.** A separate `settings_prod.py` (two files drift); defaults that work in production (insecure by
default).
**Consequences.** A forgotten variable stops the deploy instead of running insecurely.

## 13. Admin is a read-mostly support tool (D-17)

**Decision.** No add/delete in the admin; money and statuses are read-only; state changes only through actions that
enqueue the existing idempotent tasks (resend tickets, retry failed refunds, rerun cancellation jobs, requeue
exports). The workers do not run as root and `/admin/login/` shares the login throttle.
**Consequences.** Support can fix stuck work without bypassing the domain rules.

## 14. Verified buyer accounts behind a switch (D-V)

**Problem.** One person could block a whole event by sending many holds with made-up emails; the "1 active hold per
event, 8 tickets" rule only protects when the email is a real mailbox.
**Decision.** Buyers sign up through the API (own small flow on Django's `User` + `BuyerProfile`), confirm the email
with a signed 24 h link (Mailpit catches it locally) and log in through the existing token endpoint. With
`REQUIRE_VERIFIED_BUYER` on, the declarative `VerifiedBuyerRequired` permission guards the hold endpoints
(401 anonymous, 403 `email_not_verified`), the email comes from the account and a hold is visible only to its owner
(404 for others). Sign-up, resend, verify and holds have their own rate limits; every token now expires after 7 days.
**Why a switch.** The task's anonymous hold endpoint (and a reviewer's tests against it) must keep working: the code
default is off, `.env.example` and the compose stack turn it on.
**Alternatives.** django-allauth + dj-rest-auth (two heavy dependencies, own tables/templates); a 6-digit email code
(not the sign-up/login flow that was asked for).
**Does not stop.** Disposable mailboxes (one person with many throw-away addresses) or many IP addresses; it raises
the cost, a CAPTCHA or phone check would be the next step. Register answers 201 for any email and resend 202, so the
endpoints do not reveal which emails have accounts.

