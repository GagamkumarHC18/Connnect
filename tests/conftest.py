"""Shared test fixtures for CONNECT.

An autouse fixture replaces the application's ``send_email`` with an in-memory
recorder so automated tests never perform real SMTP delivery. The recorder's
``result`` attribute can be flipped to ``EmailResult(False, ...)`` to simulate a
delivery failure. ``extract_otp`` pulls the six-digit code out of a recorded
message body for verification tests.
"""

import re

import pytest

import app as app_module
from modules.email import EmailResult

_OTP_RE = re.compile(r"verification code is (\d{6})")


class EmailRecorder:
    """Drop-in replacement for ``send_email`` that records messages."""

    def __init__(self):
        self.messages = []
        self.result = EmailResult(True)

    def __call__(self, to, subject, text, html=None):
        self.messages.append({"to": to, "subject": subject, "text": text, "html": html})
        return self.result

    @property
    def last(self):
        return self.messages[-1] if self.messages else None


def extract_otp(text):
    """Return the six-digit OTP contained in a recorded message body."""
    match = _OTP_RE.search(text or "")
    assert match, f"no OTP found in message body: {text!r}"
    return match.group(1)


@pytest.fixture(autouse=True)
def email_outbox(monkeypatch):
    recorder = EmailRecorder()
    monkeypatch.setattr(app_module, "send_email", recorder)
    return recorder