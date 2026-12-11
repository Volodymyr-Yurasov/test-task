"""200 buyers fight for the 100 seats of one event (see loadtest/setup_event.py).

Each user: hold 1-2 random seats; 409 (taken) is an expected outcome, not a failure. A winner either abandons
the hold (25 %, the seats go back to the pool) or checks out, pays on the fake PSP and polls the hold until the
webhook has converted it (status "converted"), then leaves. `make loadtest` runs it headless."""
import json
import os
import random
import re
import time
from pathlib import Path

from locust import HttpUser, between, task
from locust.exception import StopUser

EVENT = json.loads((Path(__file__).parent / "event.json").read_text())
PSP_URL = os.environ.get("PSP_URL", "http://fake-psp:9000")  # payment_url points at localhost:18001 (browser view)
POLL_SECONDS = 60  # the fake PSP may delay a webhook by 30 s


class Buyer(HttpUser):
    wait_time = between(0.2, 1.0)
    counter = 0

    def on_start(self):
        Buyer.counter += 1
        self.email = f"load{Buyer.counter}-{random.randrange(10**6)}@example.com"

    @task
    def buy(self):
        seats = random.sample(EVENT["seat_ids"], random.choice([1, 2]))
        with self.client.post(f"/api/public/events/{EVENT['event_id']}/holds/", name="POST hold",
                              json={"buyer_email": self.email, "seat_ids": seats}, catch_response=True) as r:
            if r.status_code == 409:
                r.success()  # seat taken / hold limit: the contention the test is about
                return
            if r.status_code != 201:
                r.failure(f"hold {r.status_code}: {r.text[:100]}")
                return
            token = r.json()["token"]
        if random.random() < 0.25:  # abandon: frees the seats again
            self.client.delete(f"/api/public/holds/{token}/", name="DELETE hold", json={"buyer_email": self.email})
            return
        with self.client.post(f"/api/public/holds/{token}/checkout/", name="POST checkout",
                              json={"buyer_email": self.email}, catch_response=True) as r:
            if r.status_code != 201:
                r.failure(f"checkout {r.status_code}: {r.text[:100]}")
                return
            pay_path = re.sub(r"^https?://[^/]+", "", r.json()["payment_url"])
        self.client.get(f"{PSP_URL}{pay_path}?outcome=succeeded", name="PSP pay")
        deadline = time.time() + POLL_SECONDS
        while time.time() < deadline:
            status = self.client.get(f"/api/public/holds/{token}/", name="GET hold (poll)",
                                     params={"buyer_email": self.email}).json().get("status")
            if status == "converted":
                raise StopUser()  # bought: this user is done
            time.sleep(1)
