DOCKER ?= $(shell command -v docker >/dev/null 2>&1 && echo docker || echo flatpak-spawn --host docker)
COMPOSE = $(DOCKER) compose
T ?= tests

.PHONY: up down migrate test test-psp cov seed loadtest

.env:
	cp .env.example .env

up: .env
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

migrate: up
	$(COMPOSE) exec -T web python manage.py migrate

# Tests use their own Redis DB for the cache (rate-limit counters), so they never share counters with the
# running stack (DB 1) or touch the Celery queue (DB 0).
TEST_CACHE_URL ?= redis://redis:6379/2

test: .env
	$(COMPOSE) run --rm --build -T -e CACHE_URL=$(TEST_CACHE_URL) web pytest $(T) -v

test-psp:
	$(DOCKER) build --target test -t tickethub-fake-psp-test fake_psp
	$(DOCKER) run --rm tickethub-fake-psp-test pytest -q $(ARGS)

cov: .env
	$(COMPOSE) run --rm --build -T -e CACHE_URL=$(TEST_CACHE_URL) web pytest $(T) --cov=apps.sales --cov=apps.promos --cov=apps.payments --cov=apps.refunds --cov=apps.inventory --cov-report=term-missing --cov-fail-under=85

seed: up
	$(COMPOSE) exec -T web python manage.py seed

LOAD = $(COMPOSE) -f docker-compose.yml -f docker-compose.loadtest.yml

# 200 buyers vs. an event with 100 seats; throttles are raised only for the run, then web is restored.
loadtest: up
	$(COMPOSE) exec -T web python loadtest/setup_event.py
	$(LOAD) up -d web
	-$(LOAD) run --rm locust
	$(COMPOSE) exec -T web python manage.py check_double_sales
	$(COMPOSE) up -d web
