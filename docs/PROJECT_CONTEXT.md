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
- `config/`: `settings.py` (env-driven), `urls.py` (`/healthz`, admin), `celery.py`, `wsgi.py`.
- `apps/common/`: `logging.py` (request id + Celery signals), `money.py`, `audit.py`, `models.py` (AuditLog), `tasks.py` (test-only `echo_request_id`), migrations.
- `manage.py`, `.dockerignore` (excludes .git, .venv, .env from the image), `tests/conftest.py`, `tests/common/`.
- `AI_LOG.md`: append an entry every task (date, tool, prompt summary, accepted/rejected).

## Conventions

- Shared, cross-app utilities live in `apps/common/`.
- Money is stored as integer cents (`BigIntegerField`, `*_cents`). Calculations use `Decimal`. Never use `float`. Currency is EUR.
- Rounding is `ROUND_HALF_UP` per line, via `apps.common.money.round_cents`.
- Tenant-owned models inherit `TenantModel` and are queried through `Model.objects.for_org(org)`. Return 404 for a foreign object or a non-member, never 403.
- Business logic lives in service modules. Views and serializers stay thin.
- Domain exceptions are mapped to HTTP codes in one place (`apps/common/exceptions.py`).

## Interfaces (as built)

- `apps.common.money`: `CURRENCY="EUR"`, `round_cents(value: Decimal) -> int`, `percent_of(cents: int, rate: Decimal) -> int` (rate is a fraction, 0.05 = 5%).
- `apps.common.logging`: `request_id_var: ContextVar[str]` (default `"-"`), `RequestIdMiddleware` (first in MIDDLEWARE; reads/echoes `X-Request-ID`, logs one INFO line per request on logger `apps.request`), `RequestIdFilter`. Celery: `before_task_publish` adds header `request_id`; `task_prerun` sets the var; `task_postrun` resets it.
- `apps.common.audit.record(action, obj, *, actor=None, data=None) -> AuditLog`. ⚠ differs from plan: `AuditLog.organization_id` and `actor_id` are plain `BigIntegerField`s, not FKs (no Organization/User model yet). Task 1 should convert them to FKs (new migration). `entity_type` is `obj._meta.label_lower`, `entity_id` is `str(pk)`.
- `GET /healthz` -> `{"status":"ok"}`.
- Settings read from env: `DATABASE_URL, REDIS_URL, PSP_BASE_URL, PSP_WEBHOOK_SECRET, EXPORT_ROOT, THROTTLE_HOLDS`. DRF: Session+Token auth, LimitOffsetPagination, PAGE_SIZE 50. Celery config uses `CELERY_` namespace in settings. `config/__init__.py` exposes `celery_app`.
- Makefile: `up, down, migrate, test (T=path), cov, seed, loadtest`. `seed` and `loadtest` are placeholders (`manage.py seed_demo`, `scripts/loadtest.py` do not exist yet).

## Decisions

Controller rulings made before execution (see the pre-flight scan in the ledger):
- R-1: The git repo is created by the controller on `main` with the spec and plan. Work happens on `feat/tickethub`. Task 0 skips `git init`.
- R-2: `Hold` and `HoldItem` **models** are created in Task 3, because `EventSeat.hold` and the GA availability calculation need them. Task 4 adds the hold service logic.
- R-3: `Order` and `OrderItem` **models** are created in Task 7, because `PromoReservation.order` needs them. Task 8 adds checkout and `create_order`.
- R-4: Task 2's publish transition does not build inventory. Task 3 wires `build_event_inventory` into `transition_event(→published)`. Task 2 creates `apps/refunds/services.py::start_event_cancellation` as a no-op stub, which Task 13 fills in.
- R-5: Extra dev dependencies: `pytest-repeat`, `hypothesis`, `pytest-freezer`, `factory_boy`, `pytest-cov`, `pytest-django`.

Task decisions:
- D-0.1 — `AuditLog.organization_id`/`actor_id` are plain integer columns, no FKs — Organization/User models don't exist until Task 1, and a later AUTH_USER_MODEL swap would break migrations — lazy FK strings to not-yet-existing models (migration fails now). Task 1 should convert them to FKs.
- D-0.2 — Runtime deps: Django 5.2, DRF, drf-spectacular, psycopg 3, dj-database-url, httpx, python-json-logger, celery, redis, gunicorn — the plan's Tech Stack list was not read, so chosen from the spec stack — django-redis (Django's built-in Redis cache is enough), psycopg2.
- D-0.3 — `fake-psp` in compose is a sleeping python:3.12-slim stub — real service arrives in Task 9 — building a real image now.
- D-0.4 — web runs gunicorn with `--reload` in compose (dev stack, bind mount) — keeps the running service on current code — baking code into the image only.
- D-0.5 — Host ports 18000 (web), 15432 (postgres), 16379 (redis), 18001 (fake-psp), all overridable via `.env` — 8765/8766/5432 are taken on this host — the default 8000/5432/6379. The plan's `curl localhost:8000/healthz` therefore becomes `curl localhost:18000/healthz`.
- D-0.6 — Compose `env_file` is `required: false` — a fresh checkout without `.env` must still run, and settings.py defaults cover it — requiring `.env`.

## Gotchas

- Host ports (override in `.env`): web 18000, postgres 15432, redis 16379, fake-psp stub 18001. 8765/8766/5432 are taken by other containers on this machine.
- `make test` uses `compose run --rm --build -T web pytest ...` (not `exec`), so it works even when the gunicorn web service is down/crashing. Source is bind-mounted at /app, so tests run on current code; rebuild only needed for dependency changes (`--build` is automatic).
- Request id is stamped on every LogRecord through `logging.setLogRecordFactory` (installed in `CommonConfig.ready`), not only via a handler filter, so pytest `caplog` records carry `request_id`.
- Celery eager mode never runs `before_task_publish` or reads headers, so the publish/prerun/postrun handlers are unit-tested directly (`tests/common/test_logging.py`); the eager test only proves the contextvar is visible in-process.
- Root logger level is INFO, so tests wanting log records use `caplog.at_level(logging.INFO)`.
- Redis cache backend is Django's built-in `django.core.cache.backends.redis.RedisCache` (no django-redis). Tests hit the compose redis.
- `tests/conftest.py` has an autouse fixture that resets `request_id_var` around every test, so request ids don't leak between tests.

## Task log

- Task 0 — skeleton, compose stack, test harness, JSON logging with request_id (HTTP and Celery), money helpers, AuditLog — commits: none yet (staged, awaiting user review) — tests 10 passed
