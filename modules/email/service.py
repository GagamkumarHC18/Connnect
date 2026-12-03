"""Outbound email delivery built on the Python standard library.

Design contract
---------------
``send_email(to, subject, text, html=None)`` is the single reusable entry point.

* Credentials are read only from environment-backed Flask configuration
  (``current_app.config``); nothing is hardcoded.
* Only the ``smtp`` provider is implemented in this phase. Additional providers
  can be added behind the same interface without touching callers.
* Delivery problems never raise to the caller and never leak credentials, message
  bodies or OTPs. A generic ``EmailResult`` is returned and a generic line is
  logged. Callers MUST inspect ``result.ok`` and never claim success otherwise.
"""

from __future__ import annotations

import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr
from typing import Optional

from flask import current_app


@dataclass
class EmailResult:
    """Outcome of a delivery attempt.

    ``ok`` is True only when the message was accepted by the SMTP server.
    ``error`` is a short, generic, non-sensitive description (or ``None``).
    """

    ok: bool
    error: Optional[str] = None


def _config() -> dict:
    cfg = current_app.config
    return {
        "provider": (cfg.get("MAIL_PROVIDER") or "smtp").strip().lower(),
        "host": cfg.get("SMTP_SERVER"),
        "port": cfg.get("SMTP_PORT") or 587,
        "use_tls": bool(cfg.get("SMTP_USE_TLS", True)),
        "use_ssl": bool(cfg.get("SMTP_USE_SSL", False)),
        "username": cfg.get("SMTP_USERNAME"),
        "password": cfg.get("SMTP_PASSWORD"),
        "sender": cfg.get("MAIL_SENDER_EMAIL") or cfg.get("SMTP_DEFAULT_SENDER"),
        "sender_name": cfg.get("MAIL_FROM_NAME"),
        "timeout": cfg.get("MAIL_TIMEOUT_SECONDS") or 10,
    }


def _validate(cfg: dict) -> Optional[str]:
    if cfg["provider"] != "smtp":
        return "unsupported email provider"
    if not cfg["host"]:
        return "email service is not configured"
    if not cfg["sender"]:
        return "email sender is not configured"
    if cfg["use_ssl"] and cfg["use_tls"]:
        return "email transport is misconfigured"
    return None


def _build_message(cfg: dict, to: str, subject: str, text: str, html: Optional[str]) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = formataddr((cfg["sender_name"], cfg["sender"])) if cfg["sender_name"] else cfg["sender"]
    message["To"] = to
    message.set_content(text)
    if html:
        message.add_alternative(html, subtype="html")
    return message


def _deliver_smtp(cfg: dict, message: EmailMessage) -> None:
    context = ssl.create_default_context()
    host = cfg["host"]
    port = int(cfg["port"])
    timeout = float(cfg["timeout"])
    if cfg["use_ssl"]:
        with smtplib.SMTP_SSL(host, port, timeout=timeout, context=context) as mailer:
            if cfg["username"]:
                mailer.login(cfg["username"], cfg["password"] or "")
            mailer.send_message(message)
        return
    with smtplib.SMTP(host, port, timeout=timeout) as mailer:
        if cfg["use_tls"]:
            mailer.starttls(context=context)
        if cfg["username"]:
            mailer.login(cfg["username"], cfg["password"] or "")
        mailer.send_message(message)


def send_email(to: str, subject: str, text: str, html: Optional[str] = None) -> EmailResult:
    """Send one email through the configured provider.

    Returns ``EmailResult(ok=True)`` only when the server accepted the message.
    Never raises for delivery/config problems and never logs sensitive content.
    """
    try:
        cfg = _config()
    except Exception:  # pragma: no cover - outside application context
        current_app.logger.warning("Email delivery failed: configuration unavailable")
        return EmailResult(False, "email service is unavailable")

    problem = _validate(cfg)
    if problem:
        current_app.logger.warning("Email delivery failed: %s", problem)
        return EmailResult(False, problem)

    try:
        message = _build_message(cfg, to, subject, text, html)
    except Exception:
        current_app.logger.warning("Email delivery failed: message could not be built")
        return EmailResult(False, "email could not be prepared")

    try:
        if cfg["provider"] == "smtp":
            _deliver_smtp(cfg, message)
        else:  # pragma: no cover - guarded by _validate
            current_app.logger.warning("Email delivery failed: unsupported email provider")
            return EmailResult(False, "unsupported email provider")
    except Exception as exc:
        # Log only the exception class name; never the message body or credentials.
        current_app.logger.warning("Email delivery failed: %s", type(exc).__name__)
        return EmailResult(False, "email could not be sent")

    return EmailResult(True)