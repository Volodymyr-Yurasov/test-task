# Verified Buyer Accounts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Holds can require a logged-in buyer with a confirmed email (switch `REQUIRE_VERIFIED_BUYER`), with API sign-up, email confirmation via Mailpit, logout, 7-day token expiry and rate limits.

**Architecture:** New app `apps/accounts` (BuyerProfile, register/verify/resend/me, emails). Token expiry + logout live in `apps/common` next to the existing token login. The public hold views in `apps/sales/views_public.py` switch behaviour on the setting; nothing else in the sales core changes.

**Tech Stack:** Django 5.2, DRF TokenAuthentication, `django.core.signing.TimestampSigner`, Mailpit (axllent/mailpit), pytest.

**Spec:** `docs/superpowers/specs/2026-12-11-verified-buyers-design.md`

## Global Constraints
- No new Python dependencies.
- Every limit/flag env-configurable in `config/settings.py` + `.env.example`: `REQUIRE_VERIFIED_BUYER` (code default `0`, `.env.example` `1`), `TOKEN_TTL_DAYS=7`, `THROTTLE_REGISTER=5/hour`, `THROTTLE_RESEND=3/hour` (per email) and `THROTTLE_RESEND_IP=10/hour`, `THROTTLE_VERIFY=30/min`, `THROTTLE_HOLDS_USER=10/min`, `PUBLIC_BASE_URL=http://localhost:18000`, `VERIFY_LINK_TTL=86400`.
- With `REQUIRE_VERIFIED_BUYER` off, all existing tests pass unchanged.
- Never reveal whether an email is registered (register always 201 same body; resend always 202).
- Never wipe the dev DB. `git add -A` only; the controller commits after user approval.

## Review Focus
- Email case/whitespace: `Bob@X.com ` registering after `bob@x.com` must hit the same account (normalize like `normalize_email`).
- A verify link used twice or after the email is already verified -> 200 idempotent, not 400.
- Staff tokens also expire: an org owner with a 8-day-old token gets 401 and can log in again (new token).
- A logged-in staff user (with memberships, no BuyerProfile) trying to hold with the switch on -> 403 `email_not_verified` (not 500).
- Switch on: someone else's hold token used by another verified buyer -> 404 (same as unknown token), never 403.

---

### Task 1: Buyer accounts, confirmation email, Mailpit

**Files:**
- Create: `apps/accounts/{__init__,apps,models,services,serializers,views,urls}.py`, `apps/accounts/migrations/0001_initial.py`, `tests/accounts/test_accounts.py`
- Modify: `config/settings.py` (INSTALLED_APPS, env values above, throttle rates), `config/api_urls.py` (mount `public/auth/`), `apps/common/throttles.py` (new throttles), `docker-compose.yml` (mailpit service: SMTP 1025, UI host 18025), `.env.example` (`EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend`, `EMAIL_HOST=mailpit`, `EMAIL_PORT=1025`)

**Interfaces:**
- Produces: `BuyerProfile(user OneToOne, email_verified_at DateTimeField null)`; `services.register_buyer(email: str, password: str) -> None`; `services.verify_token(token: str) -> User` (raises `InvalidVerifyLink`); `services.send_verification(user) -> None`; `services.is_verified_buyer(user) -> bool`.
- Endpoints: `POST /api/public/auth/register/`, `GET /api/public/auth/verify/<token>/`, `POST /api/public/auth/resend-verification/`, `GET /api/public/auth/me/` (token auth).

- [ ] **Step 1: Write failing tests** in `tests/accounts/test_accounts.py`:
```python
def test_register_creates_unverified_buyer_and_sends_link(client, mailoutbox)  # 201 {"email","verified": False}; 1 mail with PUBLIC_BASE_URL + /api/public/auth/verify/
def test_register_duplicate_email_same_201_no_second_user(client, mailoutbox)  # case/space variant; User count 1; mail says account exists
def test_register_weak_password_400(client)                                    # Django validators
def test_verify_link_marks_verified_and_is_idempotent(client)                  # 200 twice
def test_verify_link_tampered_or_expired_400(client, freezer)                  # +86401 s
def test_resend_always_202(client, mailoutbox)                                 # unknown email -> 202, no mail
def test_me_requires_token_and_reports_verified(api_buyer)
def test_register_throttled_after_5_per_hour(client, settings)                 # 6th -> 429
def test_resend_throttled_per_email(client)                                    # 4th for same email -> 429
```
- [ ] **Step 2:** `make test T=tests/accounts` -> FAIL.
- [ ] **Step 3:** Implement. Username = normalized email; password via `validate_password`; token = `TimestampSigner(salt="buyer-verify").sign(str(user.pk))`; mails sent on commit (`transaction.on_commit`). Throttles subclass `_ScopeThrottle`; resend-per-email keys on the normalized body email.
- [ ] **Step 4:** `make test T=tests/accounts` -> PASS; `make migrate`; `docker compose up -d mailpit` and register once by curl, confirm the mail shows at http://localhost:18025.

### Task 2: Token expiry and logout

**Files:**
- Create: `apps/common/auth.py`, `tests/test_token_expiry.py`
- Modify: `config/settings.py` (`DEFAULT_AUTHENTICATION_CLASSES` first entry -> `apps.common.auth.ExpiringTokenAuthentication`), `apps/common/throttles.py` (`ThrottledObtainAuthToken.post` replaces an expired token), `config/urls.py` (`api/auth/logout/`)

**Interfaces:**
- Produces: `ExpiringTokenAuthentication(TokenAuthentication)` (401 `token_expired` + delete when `created < now - TOKEN_TTL_DAYS`); `LogoutView` `POST /api/auth/logout/` -> 204.

- [ ] **Step 1: Failing tests:**
```python
def test_token_older_than_ttl_is_401_and_deleted(api_owner, freezer)   # +7 days +1 s
def test_login_after_expiry_returns_new_working_token(client, owner, freezer)
def test_fresh_token_still_works(api_owner)
def test_logout_deletes_token_then_401(api_owner)
```
- [ ] **Step 2:** run -> FAIL. **Step 3:** implement. **Step 4:** `make test T=tests` -> all PASS (existing 401 tests keep `WWW-Authenticate: Token`).

### Task 3: Holds require a verified buyer (switch) + docs

**Files:**
- Modify: `apps/sales/views_public.py`, `apps/common/throttles.py` (`HoldUserThrottle`, per user id), `tests/sales/test_public_api.py` (or new `tests/sales/test_verified_buyer_holds.py`), `http/tickethub.http`, `README.md`, `DECISIONS.md`, `docs/PROJECT_CONTEXT.md`, `AI_LOG.md`

**Interfaces:**
- Consumes: `is_verified_buyer(user)` (Task 1), `ExpiringTokenAuthentication` (Task 2).
- Guard (user ruling, supersedes if-branches in views): `apps/accounts/permissions.py` `VerifiedBuyerRequired(BasePermission)` (off -> allow; on -> anonymous `NotAuthenticated` 401, not a verified buyer `EmailNotVerified` 403 code `email_not_verified`), applied with `permission_classes = [VerifiedBuyerRequired]`; `verified_buyer_required` = `permission_classes([VerifiedBuyerRequired])` for `@api_view` functions; `buyer_email(request, supplied)` is the single helper choosing the account email (on) or the supplied one (off). Unit test: `tests/accounts/test_permissions.py`.
- Behaviour when `settings.REQUIRE_VERIFIED_BUYER`: `_PublicView.authentication_classes = [ExpiringTokenAuthentication]` (still no session/CSRF); anonymous -> 401; not verified -> 403 `{"detail": ..., "code": "email_not_verified"}`; email = `request.user.email` (body/query `buyer_email` ignored); hold detail/release/checkout match `hold.buyer_email` against the user's email (mismatch -> 404); `throttle_classes` add `HoldUserThrottle`. Switch off -> unchanged.

- [ ] **Step 1: Failing tests** (`settings.REQUIRE_VERIFIED_BUYER = True` fixture):
```python
def test_anonymous_hold_401_when_required(client, e, seats)
def test_unverified_buyer_403_email_not_verified(api_unverified_buyer, e, seats)
def test_staff_user_without_profile_403(api_owner, e, seats)
def test_verified_buyer_hold_uses_account_email(api_buyer, e, seats)       # body buyer_email "x@y" ignored
def test_other_buyer_cannot_see_or_checkout_hold_404(api_buyer, api_buyer2, e, seats)
def test_one_active_hold_per_account_per_event(api_buyer, e, seats)          # second -> existing 409 rule
def test_hold_user_throttle_10_per_min(api_buyer, e, seats)                   # 11th -> 429
def test_switch_off_keeps_anonymous_flow(client, e, seats)                    # current behaviour
```
- [ ] **Step 2:** run -> FAIL. **Step 3:** implement. **Step 4:** `make test T=tests` and `make cov` -> PASS.
- [ ] **Step 5: Docs.** `.http`: steps register -> "open http://localhost:18025, copy the link" -> verify -> login -> hold with `Authorization`; keep the old anonymous steps marked "switch off". DECISIONS entry: why accounts, why the switch (spec's anonymous endpoint and hidden tests), limits, what it does not stop (disposable mailboxes, many IPs). README: Mailpit URL, sign-up flow, `REQUIRE_VERIFIED_BUYER`, `THROTTLE_NUM_PROXIES` note behind a load balancer. PROJECT_CONTEXT decisions D-V.x + AI_LOG section.
- [ ] **Step 6:** Restart web with the switch on and run the `.http` flow live once (register, mail in Mailpit, verify, login, hold, checkout, pay). `git add -A`.
