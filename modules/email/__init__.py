"""Reusable outbound email service for CONNECT.

Only the provider configured by ``MAIL_PROVIDER`` is used. This phase ships a
single provider, ``smtp`` (Gmail STARTTLS by default). The public entry point is
``send_email`` which never raises for ordinary delivery problems; it returns an
``EmailResult`` describing success or a generic, safe-to-log failure.
"""

from .service import EmailResult, send_email

__all__ = ["EmailResult", "send_email"]