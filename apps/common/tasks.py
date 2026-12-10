from celery import shared_task

from .logging import request_id_var


@shared_task
def echo_request_id():
    """Test-only: proves the request id reaches the task context."""
    return request_id_var.get()
