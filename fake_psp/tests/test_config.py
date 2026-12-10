import pytest
from pydantic import ValidationError

from app.config import Settings


def test_settings_read_from_env(monkeypatch):
    monkeypatch.setenv("PSP_WEBHOOK_SECRET", "s3cret")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://psp.local:9000")
    monkeypatch.setenv("DUPLICATE_RATE", "0.2")
    monkeypatch.setenv("delay_seconds", "5")
    monkeypatch.setenv("RETRY_DELAYS", "[0.1, 0.2]")
    s = Settings()
    assert (s.webhook_secret, s.public_base_url, s.duplicate_rate, s.delay_seconds, s.retry_delays) == (
        "s3cret", "http://psp.local:9000", 0.2, 5.0, (0.1, 0.2))


def test_defaults_without_env(monkeypatch):
    for name in ("PSP_WEBHOOK_SECRET", "PUBLIC_BASE_URL", "DUPLICATE_RATE", "DELAY_RATE", "REORDER_RATE"):
        monkeypatch.delenv(name, raising=False)
    s = Settings()
    assert (s.duplicate_rate, s.delay_rate, s.reorder_rate, s.public_base_url) == (0.0, 0.0, 0.0, "http://localhost:18001")


@pytest.mark.parametrize("name,value", [
    ("DUPLICATE_RATE", "1.5"), ("REORDER_RATE", "-0.1"), ("DELAY_RATE", "often"),
    ("DELAY_SECONDS", "-1"), ("PUBLIC_BASE_URL", "localhost:18001"), ("PSP_WEBHOOK_SECRET", ""),
])
def test_invalid_env_fails_at_startup(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings()


def test_settings_are_immutable():
    with pytest.raises(ValidationError):
        Settings().duplicate_rate = 0.5
