"""Every migration is reversible: each project app is migrated back to zero and forward again.

Runs against the pytest test database only (never the dev DB) and always re-migrates forward in `finally`, so a
failure here cannot leave the schema broken for the tests that follow. Includes `sales.0004` (FK rename + alter)
and `reports.0002`."""
import io

import pytest
from django.apps import apps
from django.core.management import call_command

PROJECT_APPS = [c.label for c in apps.get_app_configs() if c.name.startswith("apps.")]


@pytest.mark.django_db(transaction=True)
def test_every_app_migrates_to_zero_and_forward_again():
    assert {"sales", "reports", "inventory", "promos", "refunds"} <= set(PROJECT_APPS)
    try:
        for label in PROJECT_APPS:
            call_command("migrate", label, "zero", verbosity=0)  # also unapplies dependent apps' migrations
            call_command("migrate", verbosity=0)  # forward to the latest again
    finally:
        call_command("migrate", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_all_apps_to_zero_in_one_go_and_back():
    try:
        call_command("migrate", "tenancy", "zero", verbosity=0)  # root of the dependency graph
        call_command("migrate", "common", "zero", verbosity=0)
    finally:
        call_command("migrate", verbosity=0)


@pytest.mark.django_db
def test_no_missing_migrations():
    out = io.StringIO()
    call_command("makemigrations", "--check", "--dry-run", stdout=out)
