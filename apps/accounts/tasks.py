from celery import shared_task
from django.core.mail import send_mail

from .models import BuyerProfile

_EXISTS_BODY = ("Someone (hopefully you) tried to sign up with this email, but an account already exists. "
                "Log in with your password; if the email is not confirmed yet, request a new link.")


@shared_task(name="accounts.send_buyer_mail", autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def send_buyer_mail(kind: str, email: str) -> None:
    """`verify`: confirmation link (nothing when there is no unverified buyer for the email); `exists`: the
    'you already have an account' notice. Done here so requests never wait on SMTP (and never differ by account)."""
    from . import services

    if kind == "exists":
        send_mail("You already have a TicketHub account", _EXISTS_BODY, None, [email])
        return
    profile = BuyerProfile.objects.select_related("user").filter(
        user__username__iexact=email, email_verified_at__isnull=True).first()
    if profile is None:
        return
    send_mail("Confirm your TicketHub email",
              f"Confirm your email to reserve tickets:\n\n{services.verify_url(profile.user)}\n\nThe link works for 24 hours.",
              None, [profile.user.email])
