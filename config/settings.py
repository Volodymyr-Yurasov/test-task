import os
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

DEV_SECRET_KEY = "dev-insecure-change-me"
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", DEV_SECRET_KEY)
DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"
ALLOWED_HOSTS = ["*"]


def _flag(name: str, default: bool) -> bool:
    return os.environ.get(name, "1" if default else "0") == "1"


if not DEBUG:
    # Production path (DJANGO_DEBUG=0): refuse to start with dev defaults, switch on the HTTPS hardening.
    # Everything below is overridable by env; `manage.py check --deploy` is clean with the defaults.
    if SECRET_KEY == DEV_SECRET_KEY or len(SECRET_KEY) < 50:
        raise ImproperlyConfigured("DJANGO_SECRET_KEY must be set to a random value of at least 50 characters")
    ALLOWED_HOSTS = [h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",") if h.strip()]
    if not ALLOWED_HOSTS:
        raise ImproperlyConfigured("DJANGO_ALLOWED_HOSTS must list the served host names (comma separated)")
    SECURE_SSL_REDIRECT = _flag("DJANGO_SSL_REDIRECT", True)
    # internal callers (PSP webhook, health checks) speak plain HTTP inside the network: never redirect them
    SECURE_REDIRECT_EXEMPT = [r"^api/payments/webhooks/psp/$", r"^healthz$"]
    SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_HSTS_SECONDS") or "31536000")
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = _flag("DJANGO_HSTS_PRELOAD", True)
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    if _flag("DJANGO_BEHIND_TLS_PROXY", False):  # the proxy terminates TLS and sets X-Forwarded-Proto
        SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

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
THROTTLE_EXPORTS = os.environ.get("THROTTLE_EXPORTS", "10/min")
THROTTLE_REGISTER = os.environ.get("THROTTLE_REGISTER", "5/hour")
THROTTLE_RESEND = os.environ.get("THROTTLE_RESEND", "3/hour")  # per email
THROTTLE_RESEND_IP = os.environ.get("THROTTLE_RESEND_IP", "10/hour")
THROTTLE_VERIFY = os.environ.get("THROTTLE_VERIFY", "30/min")
THROTTLE_HOLDS_USER = os.environ.get("THROTTLE_HOLDS_USER", "10/min")  # per logged-in account
# Holds need a logged-in buyer with a confirmed email (code default off: the anonymous flow stays as specified).
REQUIRE_VERIFIED_BUYER = os.environ.get("REQUIRE_VERIFIED_BUYER", "0").lower() in ("1", "true", "yes", "on")
TOKEN_TTL_DAYS = int(os.environ.get("TOKEN_TTL_DAYS") or "7")
VERIFY_LINK_TTL = int(os.environ.get("VERIFY_LINK_TTL") or "86400")
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "http://localhost:18000")
EMAIL_HOST = os.environ.get("EMAIL_HOST", "localhost")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT") or "25")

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
    "apps.accounts",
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
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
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

AUTH_PASSWORD_VALIDATORS = [  # applied to buyer sign-up (create_user / seeds bypass them)
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        # Own Redis DB: the cache only holds throttle counters, so clearing it must never touch the Celery broker (DB 0).
        "LOCATION": os.environ.get("CACHE_URL", "redis://redis:6379/1"),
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
        "apps.common.auth.ExpiringTokenAuthentication",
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
    "DEFAULT_THROTTLE_RATES": {"holds": THROTTLE_HOLDS, "orders": THROTTLE_ORDERS, "auth": THROTTLE_AUTH,
                               "exports": THROTTLE_EXPORTS, "register": THROTTLE_REGISTER,
                               "resend": THROTTLE_RESEND, "resend_ip": THROTTLE_RESEND_IP,
                               "verify": THROTTLE_VERIFY, "holds_user": THROTTLE_HOLDS_USER},
}

CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
CELERY_TASK_ALWAYS_EAGER = False
# Keep Django's LOGGING (JSON + request_id filter) in worker/beat: by default Celery replaces the root logger
# with its plain-text format, so task log lines would lose the JSON shape and the request id.
CELERY_WORKER_HIJACK_ROOT_LOGGER = False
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

SPECTACULAR_SETTINGS = {
    "TITLE": "TicketHub API",
    "DESCRIPTION": ("Multi-tenant ticket sales. Staff endpoints need `Authorization: Token <key>` and "
                    "`X-Organization: <slug>`; `/api/public/*` is anonymous."),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
    "POSTPROCESSING_HOOKS": [
        "drf_spectacular.hooks.postprocess_schema_enums",
        "apps.common.openapi.add_webhook_path",
    ],
    "ENUM_NAME_OVERRIDES": {
        "OrderStatusEnum": "apps.sales.models.Order.Status",
        "OrderItemStatusEnum": "apps.sales.models.OrderItem.Status",
        "HoldStatusEnum": "apps.sales.models.Hold.Status",
        "EventStatusEnum": "apps.catalog.models.Event.Status",
        "PaymentStatusEnum": "apps.payments.models.Payment.Status",
        "RefundStatusEnum": "apps.refunds.models.Refund.Status",
        "ExportStatusEnum": "apps.reports.models.ExportJob.Status",
        "CancellationStatusEnum": "apps.refunds.models.EventCancellationJob.Status",
        "PaymentMethodEnum": "apps.sales.models.Order.PaymentMethod",
        "BoxOfficePaymentMethodEnum": ["cash", "card_terminal"],
    },
}
