"""Shared fakes and helpers for the fake PSP tests (fixtures live in conftest.py)."""

import asyncio
import hashlib
import hmac
import json

import httpx

from app.config import Settings
from app.main import create_app

SECRET = "test-secret"
CALLBACK = "http://web:8000/api/payments/webhook/"


class Recorder:
    """Stands in for the HTTP delivery: records every attempt, answers with scripted status codes."""

    def __init__(self, statuses=None):
        self.calls = []  # (url, raw_body, headers)
        self.statuses = list(statuses or [])

    async def __call__(self, url, body, headers):
        self.calls.append((url, body, headers))
        if self.statuses:
            status = self.statuses.pop(0)
            if isinstance(status, Exception):
                raise status
            return status
        return 200

    def events(self):
        return [json.loads(body) for _, body, _ in self.calls]

class SleepRecorder:
    def __init__(self):
        self.delays = []

    async def __call__(self, seconds):
        self.delays.append(seconds)
        await asyncio.sleep(0)

def make_settings(**overrides):
    values = dict(
        webhook_secret=SECRET,
        public_base_url="http://psp.example",
        duplicate_rate=0.0,
        delay_rate=0.0,
        delay_seconds=30.0,
        reorder_rate=0.0,
        auto_outcome_delay=1.0,
        retry_delays=(0.5, 1.0, 2.0, 4.0, 8.0),
    )
    values.update(overrides)
    return Settings(**values)

def new_session(client, **extra):
    body = {"amount_cents": 12345, "currency": "EUR", "reference": "TH-1", "callback_url": CALLBACK, **extra}
    response = client.post("/sessions", json=body)
    assert response.status_code == 201, response.text
    return response.json()

def pay(client, session_id, outcome="succeeded"):
    return client.get(f"/pay/{session_id}", params={"outcome": outcome})

def verify(headers, body, secret=SECRET):
    parts = dict(item.split("=", 1) for item in headers["X-PSP-Signature"].split(","))
    expected = hmac.new(secret.encode(), f"{parts['t']}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(parts["v1"], expected)

def run_async(app, scenario):
    async def main():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://psp") as client:
            result = await scenario(client)
        await app.state.psp.drain()
        return result

    return asyncio.run(main())

def build_app(**overrides):
    recorder, sleeper = Recorder(), SleepRecorder()
    return create_app(make_settings(**overrides), post=recorder, sleep=sleeper), recorder

async def paid_payment(client, recorder, app, amount=10_000):
    session = (await client.post("/sessions", json={
        "amount_cents": amount, "currency": "EUR", "reference": "r", "callback_url": CALLBACK,
    })).json()
    assert (await client.get(f"/pay/{session['session_id']}", params={"outcome": "succeeded"})).status_code == 200
    await app.state.psp.drain()
    return recorder.events()[0]["data"]["payment_id"]
