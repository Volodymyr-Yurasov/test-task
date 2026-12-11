# Load test report

Scenario: `make loadtest` (Locust 2.48, headless, 200 users, spawn rate 50/s, 2 minutes) against the compose stack
(gunicorn 3 sync workers, PostgreSQL 16, one machine). The event has **exactly 100 seats** (`loadtest/setup_event.py`).
Each virtual buyer holds 1-2 random seats; a taken seat answers 409 (expected, counted as success). A winner
abandons the hold (25 %) or checks out, pays on the fake PSP and polls the hold until the webhook has converted it.
`THROTTLE_HOLDS` and `THROTTLE_ORDERS` are raised to `100000/min` for the run only (`docker-compose.loadtest.yml`):
all users share one IP and 10000/min is exceeded at ~225 requests/s. Web is restarted with the normal settings
afterwards (`30/min`, `20/min`). Files: `loadtest/locustfile.py`, `loadtest/results_*.csv` (not committed).

Deviation from the brief: the web app never sends `auto_outcome` to the PSP, so each buyer settles the session by
opening the `payment_url` with `?outcome=succeeded` (the same page a browser user clicks). The PSP's webhook
chaos stays on (20 % duplicates, 10 % delayed 30 s, 5 % reordered).

## Result

| Metric | Value |
|---|---|
| Hold requests | 26,825 (106 holds created, the rest 409 "seat taken"; 0 other errors) |
| Successful holds | 106 (82 converted to paid orders, 24 abandoned and released) |
| Paid orders | 82 (100 seats sold, 100 SOLD items) |
| Double sales | **0** (`double_sales=0`, `ga_oversold=0` from `manage.py check_double_sales`) |
| Hold endpoint latency | median 6 ms, **p95 14 ms**, p99 140 ms, max 1.1 s (all 26,825 requests, including the cheap 409s) |
| Checkout latency | median 280 ms, p95 510 ms (includes the synchronous PSP call) |
| Throughput | ~224 hold requests/s sustained; 0 failures |
| Locust failures | 0 of 27,258 requests |

The 1.1 s maximum is the first burst while 200 users start at once. Checkout is the slow call because the
PSP session is created inside the request (5 s timeout, never inside the checkout transaction).

## Raw Locust output

```
[2026-12-11 10:26:38,578] 066c8a1f9eee/INFO/locust.main: Starting Locust 2.48.0
[2026-12-11 10:26:38,579] 066c8a1f9eee/INFO/locust.main: Run time limit set to 120 seconds
[2026-12-11 10:26:38,580] 066c8a1f9eee/INFO/locust.runners: Ramping to 200 users at a rate of 50.00 per second
[2026-12-11 10:26:41,585] 066c8a1f9eee/INFO/locust.runners: All users spawned: {"Buyer": 200} (200 total users)
[2026-12-11 10:28:38,317] 066c8a1f9eee/INFO/locust.main: --run-time limit reached, shutting down
[2026-12-11 10:28:38,334] 066c8a1f9eee/INFO/locust.main: Shutting down (exit code 0)
Type     Name                                                                          # reqs      # fails |    Avg     Min     Max    Med |   req/s  failures/s
--------|----------------------------------------------------------------------------|-------|-------------|-------|-------|-------|-------|--------|-----------
DELETE   DELETE hold                                                                       24     0(0.00%) |    265       8     533    250 |    0.20        0.00
GET      GET hold (poll)                                                                  245     0(0.00%) |    103       4     496     14 |    2.05        0.00
POST     POST checkout                                                                     82     0(0.00%) |    271      18     521    280 |    0.68        0.00
POST     POST hold                                                                      26825     0(0.00%) |     11       2    1114      6 |  224.04        0.00
GET      PSP pay                                                                           82     0(0.00%) |      2       1      14      3 |    0.68        0.00
--------|----------------------------------------------------------------------------|-------|-------------|-------|-------|-------|-------|--------|-----------
         Aggregated                                                                     27258     0(0.00%) |     13       1    1114      6 |  227.65        0.00

Response time percentiles (approximated)
Type     Name                                                                                  50%    66%    75%    80%    90%    95%    98%    99%  99.9% 99.99%   100% # reqs
--------|--------------------------------------------------------------------------------|--------|------|------|------|------|------|------|------|------|------|------|------
DELETE   DELETE hold                                                                           250    370    380    390    490    510    530    530    530    530    530     24
GET      GET hold (poll)                                                                        14     90    140    160    350    480    490    490    496    496    496    245
POST     POST checkout                                                                         280    380    390    400    500    510    510    520    520    520    520     82
POST     POST hold                                                                               6      8      9      9     11     14     27    140   1100   1100   1100  26825
GET      PSP pay                                                                                 3      3      3      3      4      5      6     14     14     14     14     82
--------|--------------------------------------------------------------------------------|--------|------|------|------|------|------|------|------|------|------|------|------
         Aggregated                                                                              6      8      9      9     12     15     87    280   1000   1100   1100  27258
```

```
double_sales=0
ga_oversold=0
```

A first run with the default 10000/min throttle returned 429 for ~1,800 hold requests (rate limit working as designed)
and is not counted.
