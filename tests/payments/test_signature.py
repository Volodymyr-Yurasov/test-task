import pytest

from apps.payments.signature import SignatureError, sign, verify

SECRET = "s3cret"
BODY = b'{"id":"evt_1","type":"payment.succeeded"}'
NOW = 1_800_000_000


def test_valid_signature_accepted():
    verify(sign(BODY, SECRET, NOW), BODY, SECRET, now=NOW)


def test_sign_matches_psp_format():
    # same as fake_psp/app/signing.py: t=<ts>,v1=hex(HMAC_SHA256(secret, f"{t}." + body))
    import hashlib
    import hmac
    digest = hmac.new(SECRET.encode(), f"{NOW}.".encode() + BODY, hashlib.sha256).hexdigest()
    assert sign(BODY, SECRET, NOW) == f"t={NOW},v1={digest}"


def test_tampered_body_rejected():
    with pytest.raises(SignatureError):
        verify(sign(BODY, SECRET, NOW), BODY.replace(b"succeeded", b"failed"), SECRET, now=NOW)


def test_wrong_secret_rejected():
    with pytest.raises(SignatureError):
        verify(sign(BODY, "other", NOW), BODY, SECRET, now=NOW)


def test_timestamp_older_than_300s_rejected():
    verify(sign(BODY, SECRET, NOW - 300), BODY, SECRET, now=NOW)  # boundary is accepted
    with pytest.raises(SignatureError):
        verify(sign(BODY, SECRET, NOW - 301), BODY, SECRET, now=NOW)


def test_future_timestamp_beyond_300s_rejected():
    with pytest.raises(SignatureError):
        verify(sign(BODY, SECRET, NOW + 301), BODY, SECRET, now=NOW)


@pytest.mark.parametrize("header", [
    "", "garbage", "t=abc,v1=00", f"v1={'0' * 64}", f"t={NOW}", f"t={NOW},v1=", f"t={NOW},v1=zz",
    f"t={NOW},t={NOW},v1={'0' * 64}", f"t=²,v1={'0' * 64}", f"t={'9' * 13},v1={'0' * 64}",
])
def test_malformed_header_rejected(header):
    with pytest.raises(SignatureError):
        verify(header, BODY, SECRET, now=NOW)


def test_timestamp_is_part_of_the_signed_payload():
    good = sign(BODY, SECRET, NOW)
    forged = good.replace(f"t={NOW}", f"t={NOW + 10}")
    with pytest.raises(SignatureError):
        verify(forged, BODY, SECRET, now=NOW)
