"""Request-id propagation: HTTP middleware, log records and Celery tasks."""
import logging
import uuid
from contextvars import ContextVar

from celery.signals import before_task_publish, task_postrun, task_prerun

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

HEADER = "X-Request-ID"
_log = logging.getLogger("apps.request")


class RequestIdFilter(logging.Filter):
    def filter(self, record):
        if not hasattr(record, "request_id"):
            record.request_id = request_id_var.get()
        return True


class RequestIdMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        rid = request.headers.get(HEADER) or uuid.uuid4().hex
        token = request_id_var.set(rid)
        try:
            response = self.get_response(request)
            _log.info("%s %s -> %s", request.method, request.path, response.status_code)
            response[HEADER] = rid
            return response
        finally:
            request_id_var.reset(token)


_installed = False


def install():
    """Idempotent: stamp request_id on every LogRecord and wire Celery signals."""
    global _installed
    if _installed:
        return
    _installed = True
    previous = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        record.request_id = request_id_var.get()
        return record

    logging.setLogRecordFactory(factory)


@before_task_publish.connect
def _publish_request_id(headers=None, **kwargs):
    if headers is not None:
        headers["request_id"] = request_id_var.get()


_tokens: dict = {}


@task_prerun.connect
def _set_request_id(task_id=None, task=None, **kwargs):
    rid = getattr(task.request, "request_id", None)
    if rid:
        _tokens[task_id] = request_id_var.set(rid)


@task_postrun.connect
def _clear_request_id(task_id=None, **kwargs):
    token = _tokens.pop(task_id, None)
    if token is not None:
        request_id_var.reset(token)
