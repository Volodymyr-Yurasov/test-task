import hashlib
import hmac
import secrets


def sign(secret: str, timestamp: int, body: bytes) -> str:
    """`X-PSP-Signature` value: t=<unix>,v1=<hex HMAC_SHA256(secret, f"{t}." + raw body)>."""
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def new_id(prefix: str) -> str:
    """Opaque public id such as cs_…, pay_…, re_…, evt_…."""
    return f"{prefix}_{secrets.token_hex(12)}"
