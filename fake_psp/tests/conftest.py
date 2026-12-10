import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.helpers import Recorder, SleepRecorder, make_settings


@pytest.fixture
def psp():
    """Builds an app with a mocked delivery and instant sleeps; yields (client, recorder, sleeper, drain)."""
    clients = []

    def build(statuses=None, **overrides):
        recorder, sleeper = Recorder(statuses), SleepRecorder()
        app = create_app(make_settings(**overrides), post=recorder, sleep=sleeper)
        client = TestClient(app)
        client.__enter__()
        clients.append(client)

        def drain():
            client.portal.call(app.state.psp.drain)

        return client, recorder, sleeper, drain

    yield build
    for client in clients:
        client.__exit__(None, None, None)
