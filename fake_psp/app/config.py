from __future__ import annotations

from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _rate():
    return Field(default=0.0, ge=0.0, le=1.0)


class Settings(BaseSettings):
    """Read from the environment (case-insensitive field names, e.g. DUPLICATE_RATE); invalid values fail at startup."""

    model_config = SettingsConfigDict(frozen=True, populate_by_name=True, extra="ignore")

    # The web app reads the same secret under the same env name.
    webhook_secret: str = Field(default="dev-webhook-secret", min_length=1,
                                validation_alias=AliasChoices("PSP_WEBHOOK_SECRET", "webhook_secret"))
    public_base_url: str = Field(default="http://localhost:18001", pattern=r"^https?://")
    duplicate_rate: float = _rate()  # P(send the same event 2-3 times, same id)
    delay_rate: float = _rate()  # P(wait delay_seconds before the first delivery)
    delay_seconds: float = Field(default=30.0, ge=0.0)
    reorder_rate: float = _rate()  # P(after succeeded, also send payment.failed with a new id and older created)
    auto_outcome_delay: float = Field(default=1.0, ge=0.0)
    retry_delays: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0, 8.0)  # one entry per retry; env RETRY_DELAYS as JSON list


@lru_cache
def get_settings() -> Settings:
    return Settings()
