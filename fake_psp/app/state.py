"""In-memory PSP state and background-task tracking."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from fastapi import Request

from app.config import Settings
from app.log import log
from app.schemas import Outcome

PostFn = Callable[[str, bytes, dict[str, str]], Awaitable[int]]
SleepFn = Callable[[float], Awaitable[None]]


@dataclass
class Session:
    session_id: str
    amount_cents: int
    currency: str
    reference: str
    callback_url: str
    status: str = "pending"  # pending | succeeded | failed
    payment_id: str | None = None


@dataclass
class Payment:
    payment_id: str
    session_id: str
    amount_cents: int
    currency: str
    status: Outcome
    refunded_cents: int = 0


@dataclass
class PSP:
    settings: Settings
    post: PostFn
    sleep: SleepFn
    rng: random.Random
    sessions: dict[str, Session] = field(default_factory=dict)
    payments: dict[str, Payment] = field(default_factory=dict)
    refunds: dict[str, dict] = field(default_factory=dict)  # idempotency_key -> response
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    tasks: set[asyncio.Task] = field(default_factory=set)

    def spawn(self, coro, **context) -> None:
        task = asyncio.create_task(self._guarded(coro, context))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    @staticmethod
    async def _guarded(coro, context: dict) -> None:
        """Background tasks must never die silently: log unexpected errors with their ids."""
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("task_failed", extra={"fields": {**context, "error": repr(exc)}})

    async def drain(self) -> None:
        """Wait until no background work is left (tasks may spawn tasks). Used by tests."""
        while self.tasks:
            await asyncio.gather(*list(self.tasks), return_exceptions=True)


def get_psp(request: Request) -> PSP:
    """FastAPI dependency: the app's PSP state."""
    return request.app.state.psp
