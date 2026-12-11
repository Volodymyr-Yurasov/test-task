"""In-process fake of the PSP HTTP API (httpx.MockTransport) so Django tests never hit the real container."""
import itertools
import json

import httpx


class FakePsp:
    def __init__(self):
        self.sessions: dict[str, dict] = {}  # session_id -> request body
        self.refunds: dict[str, dict] = {}   # idempotency_key -> response
        self.down = False
        # scripted refund answers, consumed one per POST /refunds: an HTTP status code or "timeout"
        self.refund_script: list[int | str] = []
        self.refund_calls = 0
        self._ids = itertools.count(1)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("fake PSP is down", request=request)
        body = json.loads(request.content or b"{}")
        if request.method == "POST" and request.url.path == "/sessions":
            sid = f"cs_test{next(self._ids)}"
            self.sessions[sid] = body
            return httpx.Response(201, json={"session_id": sid, "payment_url": f"http://psp.test/pay/{sid}"})
        if request.method == "POST" and request.url.path == "/refunds":
            self.refund_calls += 1
            if self.refund_script:
                step = self.refund_script.pop(0)
                if step == "timeout":
                    raise httpx.ReadTimeout("fake PSP timed out", request=request)
                return httpx.Response(step, json={"detail": f"scripted {step}"})
            key = body["idempotency_key"]
            self.refunds.setdefault(key, {"refund_id": f"re_test{next(self._ids)}", "status": "succeeded",
                                          "payment_id": body["payment_id"], "amount_cents": body["amount_cents"]})
            return httpx.Response(200, json=self.refunds[key])
        return httpx.Response(404, json={"detail": "not found"})
