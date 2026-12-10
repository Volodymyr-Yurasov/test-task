DOCKER ?= $(shell command -v docker >/dev/null 2>&1 && echo docker || echo flatpak-spawn --host docker)
COMPOSE = $(DOCKER) compose
T ?= tests

.PHONY: up down migrate test cov seed loadtest

.env:
	cp .env.example .env

up: .env
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

migrate: up
	$(COMPOSE) exec -T web python manage.py migrate

test: .env
	$(COMPOSE) run --rm --build -T web pytest $(T) -v

cov: .env
	$(COMPOSE) run --rm --build -T web pytest $(T) --cov --cov-report=term-missing

seed: up
	$(COMPOSE) exec -T web python manage.py seed_demo

loadtest: up
	$(COMPOSE) exec -T web python scripts/loadtest.py
