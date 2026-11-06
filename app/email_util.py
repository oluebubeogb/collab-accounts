"""Email helpers + short Nigerian verification/reset codes.

Never send real passwords — only short codes.
"""
from __future__ import annotations

import logging
import random
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from app.config import get_settings

logger = logging.getLogger("collab.email")

# Simple 5-letter words common in Nigerian languages (Yoruba / Hausa / everyday)
NIGERIAN_5_LETTER_WORDS = (
    "ngozi", "aburo", "alaye", "asiko", "egbon", "iwaju", "ododo", "oruko", "owuro",
    "omoja", "agogo", "ileke", "ewele", "akara", "amala", "ewedu", "danfo",
    "okada", "naira", "abaya", "batur", "garke", "hakki", "koyan", "ladan",
    "makar", "nakas", "raban", "sabon", "tafki", "ubang", "wakil", "yarda",
    "zubai", "afoju", "agbaja", "ajani", "akete", "alade", "aparo", "asale",
    "awodi", "ayaba", "babal", "dedeh", "efuru", "gbese", "iduro", "ijoko",
    "ikoko", "ilana", "inira", "isale", "itaju", "iyawo", "obirin", "odudu",
)
# Keep only exact 5-letter entries
NIGERIAN_5_LETTER_WORDS = tuple(w for w in NIGERIAN_5_LETTER_WORDS if len(w) == 5)


def generate_code() -> str:
    """Return a random 5-letter Nigerian local-language word (lowercase)."""
    return random.choice(NIGERIAN_5_LETTER_WORDS).lower()


def _send_smtp(to_email: str, subject: str, text_body: str, html_body: str | None = None) -> bool:
    settings = get_settings()
    if not settings.smtp_host:
        logger.info("[email-dev] To=%s Subject=%s\n%s", to_email, subject, text_body)
        print(f"[email-dev] To={to_email} Subject={subject}\n{text_body}")
        return False

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = settings.email_from
    msg["To"] = to_email
    msg.attach(MIMEText(text_body, "plain"))
    if html_body:
        msg.attach(MIMEText(html_body, "html"))

    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as server:
            server.ehlo()
            if settings.smtp_port != 25:
                server.starttls()
                server.ehlo()
            if settings.smtp_user:
                server.login(settings.smtp_user, settings.smtp_pass)
            server.sendmail(settings.email_from, [to_email], msg.as_string())
        return True
    except Exception as e:
        logger.exception("Failed to send email to %s: %s", to_email, e)
        print(f"[email-error] {e}")
        # Still log the body so ops can recover the code
        print(f"[email-fallback] To={to_email} Subject={subject}\n{text_body}")
        return False


def send_welcome_and_verify(to_email: str, display_name: str, code: str) -> None:
    settings = get_settings()
    subject = "Welcome to Collab — verify your email"
    text = (
        f"Hi {display_name},\n\n"
        f"Welcome to Collab! Your account is almost ready.\n\n"
        f"Your email verification code is:\n\n"
        f"    {code.lower()}\n\n"
        f"Enter this code on the accounts page to verify your email.\n"
        f"The code expires in 24 hours.\n\n"
        f"— Collab Accounts\n{settings.app_url}\n"
    )
    html = f"""
    <div style="font-family:Inter,system-ui,sans-serif;max-width:480px;margin:0 auto;padding:24px;color:#202022">
      <h2 style="color:#5C5DE2;margin:0 0 12px">Welcome to Collab</h2>
      <p>Hi {display_name},</p>
      <p>Your account is almost ready. Use this code to verify your email:</p>
      <p style="font-size:28px;letter-spacing:4px;font-weight:700;background:#F4F5F7;padding:16px 24px;border-radius:12px;text-align:center;color:#5C5DE2">{code.lower()}</p>
      <p style="color:#747277;font-size:14px">Expires in 24 hours. Never share this code.</p>
      <p style="color:#747277;font-size:13px;margin-top:24px">— Collab Accounts</p>
    </div>
    """
    _send_smtp(to_email, subject, text, html)


def send_password_reset_code(to_email: str, display_name: str, code: str) -> None:
    settings = get_settings()
    subject = "Collab — password reset code"
    text = (
        f"Hi {display_name},\n\n"
        f"You requested a password reset for your Collab account.\n\n"
        f"Your reset code is:\n\n"
        f"    {code.lower()}\n\n"
        f"Enter this code on the accounts page to set a new password.\n"
        f"The code expires in 1 hour. If you did not request this, ignore this email.\n\n"
        f"We never send your real password by email.\n\n"
        f"— Collab Accounts\n{settings.app_url}\n"
    )
    html = f"""
    <div style="font-family:Inter,system-ui,sans-serif;max-width:480px;margin:0 auto;padding:24px;color:#202022">
      <h2 style="color:#5C5DE2;margin:0 0 12px">Password reset</h2>
      <p>Hi {display_name},</p>
      <p>Use this code to set a new password:</p>
      <p style="font-size:28px;letter-spacing:4px;font-weight:700;background:#F4F5F7;padding:16px 24px;border-radius:12px;text-align:center;color:#5C5DE2">{code.lower()}</p>
      <p style="color:#747277;font-size:14px">Expires in 1 hour. If you did not request this, ignore this email.</p>
      <p style="color:#747277;font-size:13px">We never send your real password by email.</p>
      <p style="color:#747277;font-size:13px;margin-top:24px">— Collab Accounts</p>
    </div>
    """
    _send_smtp(to_email, subject, text, html)


def send_password_changed(to_email: str, display_name: str) -> None:
    settings = get_settings()
    subject = "Collab — your password was changed"
    text = (
        f"Hi {display_name},\n\n"
        f"Your Collab account password was just changed.\n\n"
        f"If this was you, no further action is needed.\n"
        f"If you did not make this change, please reset your password immediately.\n\n"
        f"— Collab Accounts\n{settings.app_url}\n"
    )
    html = f"""
    <div style="font-family:Inter,system-ui,sans-serif;max-width:480px;margin:0 auto;padding:24px;color:#202022">
      <h2 style="color:#5C5DE2;margin:0 0 12px">Password changed</h2>
      <p>Hi {display_name},</p>
      <p>Your password was successfully updated.</p>
      <p style="color:#747277;font-size:14px">If you did not make this change, reset your password right away from the accounts page.</p>
      <p style="color:#747277;font-size:13px;margin-top:24px">— Collab Accounts</p>
    </div>
    """
    _send_smtp(to_email, subject, text, html)
