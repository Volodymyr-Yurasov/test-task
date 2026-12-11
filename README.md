# TicketHub

Multi-tenant ticket sales backend: organizers publish events with seated and general-admission sections, buyers hold
and pay for tickets online (fake PSP with webhooks), box offices sell at the counter, organizers refund and cancel
events, and analysts get reports and CSV exports. Django 5 + DRF, PostgreSQL 16, Redis, Celery.

## Architecture

| Piece | Role |
|---|---|
| `web` (gunicorn) | REST API under `/api/`, admin under `/admin/`, OpenAPI at `/api/schema/` and `/api/docs/` |
| `worker`, `beat` (Celery) | hold expiry, ticket emails, refund submission, event-cancellation jobs, CSV exports, safety-net sweeps |
| `postgres` | the only source of truth; all seat/capacity locking is row locks and constraints |
| `redis` | Celery broker and per-IP throttle counters (no locking logic) |
| `fake-psp` (FastAPI, `fake_psp/`) | payment provider double: payment pages, signed webhooks with duplicates, delays and reordering, refunds |

Apps (`apps/`): `tenancy` (organizations, roles, `X-Organization`), `catalog` (venues, sections, events, price tiers),
`inventory` (event seats, claim/release primitives), `sales` (holds, checkout, pricing, orders), `promos`, `payments`
(PSP client, webhook, finalization), `refunds` (refunds, event cancellation), `boxoffice` (shifts, counter sales),
`reports`, `common`. Why it is built this way: [DECISIONS.md](DECISIONS.md). Process notes: [AI_LOG.md](AI_LOG.md).

## Run it

```bash
cp .env.example .env            # required (make does this for you): without .env DJANGO_DEBUG defaults to 0 and startup fails fast
docker compose up -d --build    # web :18000, fake PSP :18001, postgres :15432, redis :16379
make migrate                    # apply migrations
make seed                       # demo data (~10 s for 20k orders); safe to run twice
```

API docs: <http://localhost:18000/api/docs/> (schema: `/api/schema/`). Create your own admin user with
`docker compose exec web python manage.py createsuperuser`.

### Demo credentials (from `make seed`, password `demo-pass-123`)

Two organizations, `seed-alpha` (a 5000-seat hall plus a 2000-person fan zone, 3 events, ~20k orders) and `seed-beta`
(small). Users are `alpha-<role>` / `beta-<role>` for the roles `owner`, `manager`, `box_office`, `analyst`.

```bash
TOKEN=$(curl -s localhost:18000/api/auth/token/ -H 'Content-Type: application/json' \
  -d '{"username":"alpha-owner","password":"demo-pass-123"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["token"])')
curl -H "Authorization: Token $TOKEN" -H "X-Organization: seed-alpha" localhost:18000/api/events/
```

Every staff request needs `Authorization: Token ...` and `X-Organization: <slug>`; `/api/public/*` is anonymous.

## Tests

```bash
make test                       # whole suite in the web container (real PostgreSQL/Redis)
make test T=tests/sales         # a subset
make cov                        # coverage gate: sales, promos, payments, refunds, inventory >= 85 %
make test-psp                   # the fake PSP's own tests
```

Concurrency tests use real threads against PostgreSQL. `tests/test_migrations.py` migrates every app to zero and
forward again (every migration is reversible); it only touches the pytest database.

## Request collection and load test

- `http/tickethub.http`: the whole flow (login, venue, sections, event, tiers, publish, sales, hold, checkout, pay,
  refund, box office, report, export). Open it in VS Code with the REST Client extension; run it top to bottom after
  `make seed`.
- `make loadtest` (Locust, 200 buyers fighting for 100 seats) then `manage.py check_double_sales`. Results:
  [docs/load-test.md](docs/load-test.md).

## Production settings

`DJANGO_DEBUG=0` switches to the hardened path and refuses to start without `DJANGO_SECRET_KEY` (50+ random chars) and
`DJANGO_ALLOWED_HOSTS` (comma separated). It enables SSL redirect (`DJANGO_SSL_REDIRECT=0` to disable), HSTS
(`DJANGO_HSTS_SECONDS`, `DJANGO_HSTS_PRELOAD`), secure cookies, and trusts `X-Forwarded-Proto` only with
`DJANGO_BEHIND_TLS_PROXY=1`; `python manage.py check --deploy` passes cleanly. The PSP webhook and `/healthz` are
exempt from the redirect (internal plain-HTTP callers). Also set `DATABASE_URL`, `REDIS_URL`, `PSP_*`,
`EMAIL_BACKEND`/SMTP and `THROTTLE_NUM_PROXIES` for the real topology.

Dev-only in `docker-compose.yml` / `.env.example`: `DJANGO_DEBUG=1` (so `check --deploy` warns there by design),
`gunicorn --reload`, source bind mount, console email, the fake PSP with its misbehaviour rates, throttles of 30/min,
published database ports. Retention note: exports older than 24 h are deleted by beat.
