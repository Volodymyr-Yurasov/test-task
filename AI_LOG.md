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
