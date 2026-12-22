"""
Lightweight SMTP email sender for 6-digit OTP verification & password resets.
Uses Python stdlib smtplib + STARTTLS (587) or SSL (465) — zero external dependencies.

Supports any standard SMTP provider:
- Gmail (smtp.gmail.com:587 + App Password)
- Amazon SES (email-smtp.<region>.amazonaws.com:587)
- Brevo / Resend / Mailgun / Outlook / custom SMTP
"""

from __future__ import annotations

import os
import smtplib
import ssl
from email.message import EmailMessage


def smtp_config() -> dict:
    host = os.environ.get("SMTP_HOST", "").strip()
    port = int(os.environ.get("SMTP_PORT", "587") or 587)
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASSWORD", "").strip()
    from_email = os.environ.get("SMTP_FROM", "").strip() or user
    from_name = os.environ.get("SMTP_FROM_NAME", "Video Studio").strip() or "Video Studio"
    use_ssl = os.environ.get("SMTP_USE_SSL", "").strip().lower() in {"1", "true", "yes"} or port == 465
    use_tls = os.environ.get("SMTP_USE_TLS", "true").strip().lower() in {"1", "true", "yes"} and not use_ssl
    return {
        "configured": bool(host and from_email),
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "from_email": from_email,
        "from_name": from_name,
        "use_ssl": use_ssl,
        "use_tls": use_tls,
    }


def send_otp_email(to_email: str, code: str, purpose: str = "verify", expire_minutes: int = 10) -> dict:
    """
    Send a clean HTML + plain-text 6-digit OTP email.
    If SMTP_HOST is not configured, falls back to local console logging when OTP_DEV_LOG != false.
    Returns {'sent': bool, 'mode': 'smtp'|'console', 'error': str|None}.
    """
    cfg = smtp_config()
    if purpose == "reset":
        subject = f"{code} is your Video Studio password reset code"
        heading = "Reset your password"
        intro = "Use the 6-digit verification code below to set a new password for your Video Studio account."
    else:
        subject = f"{code} is your Video Studio verification code"
        heading = "Verify your email"
        intro = "Enter the 6-digit verification code below to activate your Video Studio account."

    if not cfg["configured"]:
        allow_dev_log = os.environ.get("OTP_DEV_CONSOLE", "true").strip().lower() in {"1", "true", "yes"}
        if allow_dev_log:
            print(f"[mailer:dev] OTP ({purpose}) for {to_email}: {code} (expires in {expire_minutes}m)", flush=True)
            return {"sent": True, "mode": "console", "error": None}
        return {"sent": False, "mode": "unconfigured", "error": "SMTP is not configured on this server."}

    plain_body = (
        f"{heading}\n\n"
        f"{intro}\n\n"
        f"Verification Code: {code}\n\n"
        f"This code expires in {expire_minutes} minutes.\n"
        "If you did not request this, you can safely ignore this email."
    )

    html_body = f"""<!doctype html>
<html>
  <body style="margin:0;padding:24px;background:#F3F4F7;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#11151C;">
    <div style="max-width:460px;margin:0 auto;background:#FFFFFF;border:1px solid #E5E7EB;border-radius:16px;padding:32px;">
      <div style="display:flex;align-items:center;margin-bottom:20px;">
        <span style="display:inline-block;width:10px;height:10px;border-radius:50%;background:#FF5500;margin-right:8px;"></span>
        <strong style="font-size:16px;letter-spacing:-0.02em;">Video Studio</strong>
      </div>
      <h1 style="margin:0 0 10px;font-size:22px;letter-spacing:-0.03em;">{heading}</h1>
      <p style="margin:0 0 22px;font-size:14px;line-height:1.55;color:#5B6370;">{intro}</p>
      <div style="background:#F8F9FB;border:1.5px solid #E5E7EB;border-radius:12px;padding:18px;text-align:center;margin-bottom:22px;">
        <span style="font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:32px;font-weight:800;letter-spacing:0.24em;color:#11151C;">{code}</span>
      </div>
      <p style="margin:0;font-size:12px;color:#6B7280;line-height:1.5;">
        This code expires in <strong>{expire_minutes} minutes</strong>. Never share this code with anyone.
        If you didn&rsquo;t request this email, you can safely ignore it.
      </p>
    </div>
  </body>
</html>"""

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"{cfg['from_name']} <{cfg['from_email']}>"
    msg["To"] = to_email
    msg.set_content(plain_body)
    msg.add_alternative(html_body, subtype="html")

    try:
        context = ssl.create_default_context()
        if cfg["use_ssl"]:
            with smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=15, context=context) as server:
                if cfg["user"] and cfg["password"]:
                    server.login(cfg["user"], cfg["password"])
                server.send_message(msg)
        else:
            with smtplib.SMTP(cfg["host"], cfg["port"], timeout=15) as server:
                server.ehlo()
                if cfg["use_tls"]:
                    server.starttls(context=context)
                    server.ehlo()
                if cfg["user"] and cfg["password"]:
                    server.login(cfg["user"], cfg["password"])
                server.send_message(msg)
        return {"sent": True, "mode": "smtp", "error": None}
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        print(f"[mailer] Failed sending OTP to {to_email}: {err}")
        return {"sent": False, "mode": "smtp", "error": "Failed to send verification email. Check SMTP settings."}


def test_smtp_connection(to_email: str) -> dict:
    """Send a test email via configured SMTP server (admin diagnostic)."""
    return send_otp_email(to_email, "123456", purpose="verify", expire_minutes=10)
