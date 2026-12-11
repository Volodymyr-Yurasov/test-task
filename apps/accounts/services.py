"""Buyer sign-up and email confirmation. Username = normalized email; the confirmation link is a signed,
time-limited token (same idea as the CSV export links)."""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.core import signing
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import BuyerProfile
from .tasks import send_buyer_mail

SALT = "buyer-verify"


class InvalidVerifyLink(Exception):
    pass


def normalize_email(s: str) -> str:
    return s.strip().lower()


def make_token(user) -> str:
    return signing.TimestampSigner(salt=SALT).sign(str(user.pk))


def verify_url(user) -> str:
    return f"{settings.PUBLIC_BASE_URL.rstrip('/')}/api/public/auth/verify/{make_token(user)}/"


def send_verification(user) -> None:
    """Queue the confirmation mail (runs in a worker after commit; the request never talks to SMTP)."""
    send_buyer_mail.delay_on_commit("verify", user.email)


def register_buyer(email: str, password: str) -> None:
    """Create an unverified buyer and queue the link. A known email creates nothing and gets an 'already
    registered' mail instead. Both paths validate and hash the password and only enqueue a task, so the caller
    answers identically and in the same time either way."""
    email = normalize_email(email)
    User = get_user_model()
    validate_password(password, User(username=email, email=email))
    hashed = make_password(password)  # always: the known-email path pays the same hashing cost
    try:
        with transaction.atomic():
            if User.objects.filter(username__iexact=email).exists():
                send_buyer_mail.delay_on_commit("exists", email)
                return
            user = User.objects.create(username=email, email=email, password=hashed)
            BuyerProfile.objects.create(user=user)
            send_verification(user)
    except IntegrityError:  # concurrent sign-up with the same email
        send_buyer_mail.delay_on_commit("exists", email)


def verify_token(token: str):
    try:
        pk = signing.TimestampSigner(salt=SALT).unsign(token, max_age=settings.VERIFY_LINK_TTL)
        profile = BuyerProfile.objects.select_related("user").get(user_id=int(pk))
    except (signing.BadSignature, BuyerProfile.DoesNotExist, ValueError):
        raise InvalidVerifyLink() from None
    if profile.email_verified_at is None:
        profile.email_verified_at = timezone.now()
        profile.save(update_fields=["email_verified_at"])
    return profile.user


def resend_verification(email: str) -> None:
    profile = BuyerProfile.objects.select_related("user").filter(
        user__username__iexact=normalize_email(email), email_verified_at__isnull=True).first()
    if profile is not None:
        send_verification(profile.user)


def is_verified_buyer(user) -> bool:
    if user is None or not user.is_authenticated:
        return False
    return BuyerProfile.objects.filter(user=user, email_verified_at__isnull=False).exists()
