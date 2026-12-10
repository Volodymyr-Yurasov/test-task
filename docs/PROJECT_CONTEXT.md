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
- `config/`: `settings.py` (env-driven), `urls.py` (`/healthz`, admin, `/api/` -> tenancy), `celery.py`, `wsgi.py`.
- `apps/common/`: `logging.py` (request id + Celery signals), `money.py`, `audit.py`, `models.py` (AuditLog), `tasks.py` (test-only `echo_request_id`), migrations.
- `apps/tenancy/`: `models.py` (Role, ACTIONS, Organization, TenantQuerySet, TenantModel, Membership), `permissions.py` (TenantViewMixin, RoleAllowed), `fields.py` (TenantPrimaryKeyRelatedField), `services.py` (member add/change-role/remove with last-owner guard + audit), `serializers.py`, `views.py` (MembershipViewSet), `urls.py` (mounted at `/api/`), migrations.
- `tests/factories.py` (UserFactory, OrganizationFactory, MembershipFactory), `tests/tenancy/`.
- `manage.py`, `.dockerignore` (excludes .git, .venv, .env from the image), `tests/conftest.py`, `tests/common/`.
- `AI_LOG.md`: append an entry every task (date, tool, prompt summary, accepted/rejected).

## Conventions

- Shared, cross-app utilities live in `apps/common/`.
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

## Gotchas

- Threaded concurrency tests (`tests/tenancy/test_concurrency.py`, helper `run_concurrently(calls)`): mark `@pytest.mark.django_db(transaction=True)` (threads must see committed data), release workers with a `threading.Barrier`, and call `connection.close()` in each thread's `finally` or teardown hangs. Run them repeatedly with `--count=5` (pytest-repeat), e.g. `make test T="tests/tenancy --count=5"`.

- `pytest --reuse-db` keeps the test DB; after adding migrations run once with `make test T="tests --create-db"` if schema looks stale.
- DRF `UniqueTogetherValidator` is not generated for Membership (organization isn't a serializer field), so duplicate checks are explicit in the serializer.

- Host ports (override in `.env`): web 18000, postgres 15432, redis 16379, fake-psp stub 18001. 8765/8766/5432 are taken by other containers on this machine.
- `make test` uses `compose run --rm --build -T web pytest ...` (not `exec`), so it works even when the gunicorn web service is down/crashing. Source is bind-mounted at /app, so tests run on current code; rebuild only needed for dependency changes (`--build` is automatic).
- Request id is stamped on every LogRecord through `logging.setLogRecordFactory` (installed in `CommonConfig.ready`), not only via a handler filter, so pytest `caplog` records carry `request_id`.
- Celery eager mode never runs `before_task_publish` or reads headers, so the publish/prerun/postrun handlers are unit-tested directly (`tests/common/test_logging.py`); the eager test only proves the contextvar is visible in-process.
- Root logger level is INFO, so tests wanting log records use `caplog.at_level(logging.INFO)`.
- Redis cache backend is Django's built-in `django.core.cache.backends.redis.RedisCache` (no django-redis). Tests hit the compose redis.
- `tests/conftest.py` has an autouse fixture that resets `request_id_var` around every test, so request ids don't leak between tests.

## Task log

- Task 0 — skeleton, compose stack, test harness, JSON logging with request_id (HTTP and Celery), money helpers, AuditLog — commits: none yet (staged, awaiting user review) — tests 10 passed
- Task 1 — tenancy core: Organization/Membership/Role, TenantModel + for_org, TenantViewMixin (404 semantics, 403 for role), RoleAllowed, TenantPrimaryKeyRelatedField, members API with last-owner guard, AuditLog FKs — commits: none yet (staged, awaiting user review) — tests 44 passed (34 tenancy)
