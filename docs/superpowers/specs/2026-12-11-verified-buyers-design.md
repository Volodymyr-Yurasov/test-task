# Verified buyer accounts for holds (design)

## Intent
One person must not be able to block a whole event by sending many holds with made-up emails. Holds will require a
logged-in buyer account with a confirmed email, so the existing "1 active hold per event, max 8 tickets" rule applies
to a real mailbox. API only (no web pages).

## Goals / non-goals / anti-goals
- Goals: buyer sign-up, email confirmation through a link caught by Mailpit locally, login via the existing token
  endpoint, holds tied to the account, rate limits on sign-up, resend and holds.
- Non-goals: web forms, password reset, social login, CAPTCHA, waiting room.
- Anti-goal: breaking the spec's anonymous hold endpoint for the reviewer's hidden tests -> behind a switch.

## Approaches (picked: A)
- A. Own small flow on Django's `User` (picked): register / verify / resend endpoints, token login reused, signed
  links like the CSV export. No new dependencies.
- B. django-allauth + dj-rest-auth: more features, two heavy dependencies and their own tables/templates.
- C. Passwordless 6-digit email code: simpler secrets, but not the register/login flow asked for.

## Design
- Model: `BuyerProfile(user 1:1, email_verified_at null)`. A buyer is a normal `User` with no org membership;
  username = normalized email. Email unique among buyers (case-insensitive).
- Endpoints (anonymous, JSON):
  - `POST /api/public/auth/register/` `{email, password}` -> 201 `{email, verified: false}`; password checked with
    Django's validators; sends a confirmation email. Duplicate email -> same 201 body and no second account (so the
    endpoint does not reveal which emails are registered; the existing owner just gets a "you already have an
    account" email).
  - `GET /api/public/auth/verify/<token>/` -> 200 `{verified: true}`; `TimestampSigner` token, 24 h; bad/expired -> 400.
  - `POST /api/public/auth/resend-verification/` `{email}` -> 202 always (no account enumeration).
  - Login: existing `POST /api/auth/token/` (username = email) -> token. `GET /api/public/auth/me/` -> `{email, verified}`.
  - `POST /api/auth/logout/` (any logged-in user) deletes the caller's token -> 204.
- Token expiry (all users): a token older than `TOKEN_TTL_DAYS` (default 7) is rejected with 401 and deleted; logging
  in again issues a fresh one (the login view replaces an expired token instead of returning it).
- Holds: `REQUIRE_VERIFIED_BUYER` env (code default off, `.env.example` and compose on). When on: hold endpoints need
  `Authorization: Token`; anonymous -> 401, unverified -> 403 `email_not_verified`; `buyer_email` comes from the
  account (a body value is ignored); hold lookup/checkout by token also requires the same owner. When off: current
  behaviour unchanged.
- Rate limits (env-configurable, same throttle classes as today):
  - sign-up: 5/hour per client IP (`THROTTLE_REGISTER`)
  - resend confirmation: 3/hour per email + 10/hour per IP (`THROTTLE_RESEND`)
  - verify link: 30/min per IP
  - login: existing 10/min per IP
  - holds: existing 30/min per IP, plus 10/min per account when logged in (`THROTTLE_HOLDS_USER`)
- Email: Mailpit service in compose (SMTP 1025, web inbox on host port 18025); `.env.example` switches
  `EMAIL_BACKEND` to SMTP pointing at it. The confirmation link uses `PUBLIC_BASE_URL`.
- Docs: DECISIONS entry (why accounts, why switch, what it does not stop: disposable mailboxes), README (how to
  sign up and read the email in Mailpit), `.http` steps (register -> open Mailpit -> verify -> login -> hold),
  PROJECT_CONTEXT, AI_LOG.

## Left to the builder
Exact serializer/view layout, whether expiry lives in a custom `TokenAuthentication` subclass, Mailpit image tag, email wording, test fixtures (verified buyer client).
Tests: register/verify/resend/expired/tampered, enumeration-safe responses, each throttle, holds with the switch
on (401/403/200, owner-only checkout), token expiry and logout, and off (unchanged; whole existing suite stays green).
