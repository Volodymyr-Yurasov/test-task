import pytest

from apps.common.logging import request_id_var


@pytest.fixture(autouse=True)
def _reset_request_id():
    token = request_id_var.set("-")
    yield
    request_id_var.reset(token)
