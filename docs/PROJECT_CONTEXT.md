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

Edit in place. Don't duplicate existing entries; correct any that are wrong.

## Environment & commands

- Docker is only reachable through `flatpak-spawn --host docker` (VS Code runs as a Flatpak). The Makefile detects this automatically:
  `DOCKER ?= $(shell command -v docker >/dev/null 2>&1 && echo docker || echo flatpak-spawn --host docker)`.
- Tests run inside the `web` container against the real PostgreSQL 16 in compose: `make test T=tests/<path>`.
- Python on the host is 3.13, so use the 3.12 container image for everything Django-related. `uv` exists on the host.
- Git: work on branch `feat/tickethub`. Commit after every task with a conventional commit message.
  **Never add `Co-Authored-By` or any Claude/AI attribution lines to commits** (user instruction).

## Repository layout

_(filled in by tasks)_

## Conventions

- Money is stored as integer cents (`BigIntegerField`, `*_cents`). Calculations use `Decimal`. Never use `float`. Currency is EUR.
- Rounding is `ROUND_HALF_UP` per line, via `apps.common.money.round_cents`.
- Tenant-owned models inherit `TenantModel` and are queried through `Model.objects.for_org(org)`. Return 404 for a foreign object or a non-member, never 403.
- Business logic lives in service modules. Views and serializers stay thin.
- Domain exceptions are mapped to HTTP codes in one place (`apps/common/exceptions.py`).

## Interfaces (as built)

_(filled in by tasks)_

## Decisions

Controller rulings made before execution (see the pre-flight scan in the ledger):
- R-1: The git repo is created by the controller on `main` with the spec and plan. Work happens on `feat/tickethub`. Task 0 skips `git init`.
- R-2: `Hold` and `HoldItem` **models** are created in Task 3, because `EventSeat.hold` and the GA availability calculation need them. Task 4 adds the hold service logic.
- R-3: `Order` and `OrderItem` **models** are created in Task 7, because `PromoReservation.order` needs them. Task 8 adds checkout and `create_order`.
- R-4: Task 2's publish transition does not build inventory. Task 3 wires `build_event_inventory` into `transition_event(→published)`. Task 2 creates `apps/refunds/services.py::start_event_cancellation` as a no-op stub, which Task 13 fills in.
- R-5: Extra dev dependencies: `pytest-repeat`, `hypothesis`, `pytest-freezer`, `factory_boy`, `pytest-cov`.

## Gotchas

_(filled in by tasks)_

## Task log

_(filled in by tasks)_
