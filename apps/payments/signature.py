"""`X-PSP-Signature: t=<unix>,v1=<hex HMAC_SHA256(secret, f"{t}." + raw body)>` (see fake_psp/app/signing.py)."""
import hashlib
import hmac
import re


class SignatureError(Exception):
    """Missing, malformed, wrong or out-of-tolerance signature."""


_HEX64 = re.compile(r"[0-9a-f]{64}")
_TS = re.compile(r"[0-9]{1,12}")  # ASCII only: str.isdigit() accepts "²", which int() rejects


def _digest(body: bytes, secret: str, ts: int) -> str:
    return hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()


def sign(body: bytes, secret: str, ts: int) -> str:
    return f"t={ts},v1={_digest(body, secret, ts)}"


def verify(header: str, body: bytes, secret: str, now: int, tolerance: int = 300) -> None:
    """Raise SignatureError unless `header` signs exactly these raw `body` bytes within `tolerance` s of `now`
    (both directions). Any `v1` entry may match (key rotation); comparison is constant-time."""
    ts, candidates = None, []
    for part in (header or "").split(","):
        key, sep, value = part.strip().partition("=")
        if not sep:
            raise SignatureError("malformed signature header")
        if key == "t":
            if ts is not None or not _TS.fullmatch(value):
                raise SignatureError("malformed timestamp")
            ts = int(value)
        elif key == "v1":
            candidates.append(value)
    if ts is None or not candidates:
        raise SignatureError("malformed signature header")
    if abs(now - ts) > tolerance:
        raise SignatureError("timestamp outside tolerance")
    expected = _digest(body, secret, ts)
    # evaluate every candidate (no early exit) so timing does not reveal which one matched
    matched = [hmac.compare_digest(expected, c) for c in candidates if _HEX64.fullmatch(c)]
    if not any(matched):
        raise SignatureError("signature mismatch")
