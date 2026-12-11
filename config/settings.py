import os
from pathlib import Path

import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-insecure-change-me")
DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"
ALLOWED_HOSTS = ["*"]

DATABASE_URL = os.environ.get("DATABASE_URL", "postgres://tickethub:tickethub@postgres:5432/tickethub")
REDIS_URL = os.environ.get("REDIS_URL", "redis://redis:6379/0")
PSP_BASE_URL = os.environ.get("PSP_BASE_URL", "http://fake-psp:9000")
PSP_WEBHOOK_SECRET = os.environ.get("PSP_WEBHOOK_SECRET", "dev-webhook-secret")
# Where the PSP POSTs webhooks: the web service inside compose (gunicorn listens on 8000 in the container).
PSP_CALLBACK_URL = os.environ.get("PSP_CALLBACK_URL", "http://web:8000/api/payments/webhooks/psp/")
PAYMENT_CURRENCY = os.environ.get("PAYMENT_CURRENCY", "EUR")
EMAIL_BACKEND = os.environ.get("EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend")
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "tickets@tickethub.local")
# send_tickets sends under the Order row lock: a hung SMTP server must fail (and retry) instead of holding it
EMAIL_TIMEOUT = int(os.environ.get("EMAIL_TIMEOUT") or "10")
EXPORT_ROOT = os.environ.get("EXPORT_ROOT", "/exports")
THROTTLE_HOLDS = os.environ.get("THROTTLE_HOLDS", "30/min")
THROTTLE_ORDERS = os.environ.get("THROTTLE_ORDERS", "20/min")
THROTTLE_AUTH = os.environ.get("THROTTLE_AUTH", "10/min")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework.authtoken",
    "drf_spectacular",
    "apps.tenancy",
    "apps.common",
    "apps.catalog",
    "apps.refunds",
    "apps.inventory",
    "apps.sales",
    "apps.promos",
    "apps.payments",
    "apps.boxoffice",
    "apps.reports",
]

MIDDLEWARE = [
    "apps.common.logging.RequestIdMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]

DATABASES = {"default": dj_database_url.parse(DATABASE_URL, conn_max_age=60)}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,
    }
}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
STATIC_ROOT = os.environ.get("STATIC_ROOT", "/opt/static")  # outside the bind-mounted source
WHITENOISE_USE_FINDERS = DEBUG

REST_FRAMEWORK = {
    # Token first: DRF takes the WWW-Authenticate header from the FIRST class, so missing/bad credentials
    # get 401 (Token has a challenge) instead of 403 (Session has none). Session login still works.
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.TokenAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.LimitOffsetPagination",
    "PAGE_SIZE": 50,
    "EXCEPTION_HANDLER": "apps.common.exceptions.api_exception_handler",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    # Scopes are enforced per client IP by apps.common.throttles (counters live in the shared Redis cache).
    # 0 = trust only REMOTE_ADDR (a client-supplied X-Forwarded-For is ignored). Set to the number of
    # reverse proxies in front of the app when deployed behind them.
    "NUM_PROXIES": int(os.environ.get("THROTTLE_NUM_PROXIES") or "0"),
    "DEFAULT_THROTTLE_RATES": {"holds": THROTTLE_HOLDS, "orders": THROTTLE_ORDERS, "auth": THROTTLE_AUTH},
}

CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
CELERY_TASK_ALWAYS_EAGER = False
CELERY_TIMEZONE = "UTC"
CELERY_BEAT_SCHEDULE = {
    "expire-holds": {"task": "sales.expire_holds", "schedule": 30.0},
    # safety net: flagged (late / duplicate) payments are refunded inline; this catches any left without a Refund
    "refund-flagged-payments": {"task": "refunds.sweep_flagged_payments", "schedule": 300.0},
    # PENDING refunds whose submit task was lost (older than 10 min) are re-enqueued with the same key
    "resubmit-stale-refunds": {"task": "refunds.resubmit_stale", "schedule": 300.0},
    # event-cancellation jobs still RUNNING without progress for 10 min lost their task: re-enqueue (idempotent)
    "requeue-stale-cancellations": {"task": "refunds.requeue_stale_cancellations", "schedule": 300.0},
    # export files older than 24 h are deleted (retention)
    "cleanup-exports": {"task": "reports.cleanup_exports", "schedule": 3600.0},
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"request_id": {"()": "apps.common.logging.RequestIdFilter"}},
    "formatters": {
        "json": {
            "()": "pythonjsonlogger.json.JsonFormatter",
            "format": "%(asctime)s %(levelname)s %(name)s %(message)s %(request_id)s",
            "rename_fields": {"asctime": "timestamp", "levelname": "level", "name": "logger"},
        }
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "json", "filters": ["request_id"]}
    },
    "root": {"handlers": ["console"], "level": "INFO"},
}
