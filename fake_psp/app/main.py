from __future__ import annotations

import asyncio
import random
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from app.config import Settings, get_settings
from app.routers import health, pay, refunds, sessions
from app.state import PSP, PostFn, SleepFn


def create_app(
    settings: Settings | None = None,
    *,
    post: PostFn | None = None,
    sleep: SleepFn | None = None,
    rng: random.Random | None = None,
) -> FastAPI:
    """Build the app. `post`, `sleep` and `rng` are injectable so tests never hit the network or sleep."""
    settings = settings or get_settings()
    http: dict[str, httpx.AsyncClient] = {}

    async def http_post(url: str, body: bytes, headers: dict[str, str]) -> int:
        response = await http["client"].post(url, content=body, headers=headers)
        return response.status_code

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if post is None:
            http["client"] = httpx.AsyncClient(timeout=10.0)
        yield
        for task in list(app.state.psp.tasks):
            task.cancel()
        if "client" in http:
            await http["client"].aclose()

    app = FastAPI(title="Fake PSP", lifespan=lifespan)
    app.state.psp = PSP(settings, post or http_post, sleep or asyncio.sleep, rng or random.Random())
    for module in (health, sessions, pay, refunds):
        app.include_router(module.router)
    return app


app = create_app()
