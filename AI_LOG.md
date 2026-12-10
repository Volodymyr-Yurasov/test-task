# AI usage log

## 2026-12-10, Claude Code, Task 0 (skeleton, compose, logging)
- Prompt: bootstrap TicketHub repo skeleton, docker compose stack, test harness, JSON logging with request_id propagated to Celery.
- Accepted: uv project, compose stack, request-id middleware + Celery signals, money helpers, AuditLog.
- Adjusted: AuditLog organization/actor kept as plain integer columns until the tenant/user models exist (Task 1); `make test` uses `compose run --rm` so tests do not depend on gunicorn being up.
- Caught in review: `docker compose up` failed on a fresh checkout because `env_file: .env` was required while `.env` is gitignored → made `env_file` optional (settings have defaults).
- Caught in review: request_id propagation into Celery was only tested in eager mode, which never runs `before_task_publish` → added direct tests for the publish, prerun and postrun signal handlers.
- Caught in review: agent-written notes in PROJECT_CONTEXT.md had garbled decision entries → rewritten in a consistent `decision — why — alternatives` format.
- Human decision: host ports moved to 18000/15432/16379/18001 (clashes on the dev machine), configurable via `.env`.
