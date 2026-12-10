from typing import Literal

from pydantic import BaseModel, Field, StrictInt

Outcome = Literal["succeeded", "failed"]


class SessionIn(BaseModel):
    amount_cents: StrictInt = Field(gt=0)
    currency: str = Field(min_length=3, max_length=3)
    reference: str = Field(min_length=1, max_length=200)
    callback_url: str = Field(pattern=r"^https?://")
    auto_outcome: Outcome | None = None


class RefundIn(BaseModel):
    payment_id: str = Field(min_length=1)
    amount_cents: StrictInt = Field(gt=0)
    idempotency_key: str = Field(min_length=1, max_length=255)
