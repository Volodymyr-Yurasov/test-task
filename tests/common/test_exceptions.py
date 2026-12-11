import pytest
from django.db.models import ProtectedError, RestrictedError

from apps.common.exceptions import api_exception_handler


@pytest.mark.parametrize("exc_cls", [ProtectedError, RestrictedError])
def test_protected_and_restricted_map_to_409_and_roll_back(exc_cls, monkeypatch):
    calls = []
    monkeypatch.setattr("apps.common.exceptions.set_rollback", lambda: calls.append(1))
    response = api_exception_handler(exc_cls("blocked", set()), {})
    assert response.status_code == 409
    assert calls == [1]
