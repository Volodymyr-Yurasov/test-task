"""Production settings path: `DJANGO_DEBUG=0` fails fast on a missing/dev secret or hosts and passes
`check --deploy` with no warnings. Run in a subprocess so each case imports settings with its own env."""
import os
import subprocess
import sys

BASE = {k: v for k, v in os.environ.items() if not k.startswith("DJANGO_")}
GOOD = {"DJANGO_DEBUG": "0", "DJANGO_SECRET_KEY": "k" * 60 + "!x9Q#", "DJANGO_ALLOWED_HOSTS": "tickets.example.com"}


def manage(*args, **env):
    return subprocess.run([sys.executable, "manage.py", *args], env={**BASE, **env}, capture_output=True,
                          text=True, timeout=120)


def test_production_passes_check_deploy_without_warnings():
    r = manage("check", "--deploy", "--fail-level", "WARNING", **GOOD)
    assert r.returncode == 0, r.stderr + r.stdout


def test_missing_or_dev_secret_fails_fast():
    for secret in (None, "dev-insecure-change-me", "short"):
        env = {**GOOD}
        env.pop("DJANGO_SECRET_KEY")
        if secret:
            env["DJANGO_SECRET_KEY"] = secret
        r = manage("check", **env)
        assert r.returncode != 0 and "DJANGO_SECRET_KEY" in r.stderr, secret


def test_missing_allowed_hosts_fails_fast():
    env = {**GOOD}
    env.pop("DJANGO_ALLOWED_HOSTS")
    r = manage("check", **env)
    assert r.returncode != 0 and "DJANGO_ALLOWED_HOSTS" in r.stderr


def test_dev_mode_keeps_wildcard_hosts():
    r = manage("shell", "-c", "from django.conf import settings; print(settings.ALLOWED_HOSTS)", DJANGO_DEBUG="1")
    assert "['*']" in r.stdout
