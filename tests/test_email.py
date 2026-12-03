"""Tests for real email delivery, OTP issuance, resend protection and the
reusable email service.

All tests use an in-memory SQLite database and a mocked email transport. No test
performs real SMTP delivery.
"""

from datetime import datetime, timezone

import pytest

from app import create_app, hash_otp
from extensions import db
from models import User
from modules.auth.models import UserNotification, UserPreference
from modules.email import EmailResult
from modules.email import service as email_service
from conftest import extract_otp


@pytest.fixture()
def app():
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-secret-key",
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "SMTP_SERVER": None,
    })
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    return app.test_client()


def _register(client, email="worker@example.com", role="contract_worker"):
    return client.post(f"/register/{role}", data={
        "full_name": "Test Worker",
        "email": email,
        "phone": "9000000001",
        "password": "StrongPass123",
        "confirm_password": "StrongPass123",
    }, follow_redirects=True)


def _make_user(app, email, role="contract_worker", verified=False, active=True,
               approval="approved", password="StrongPass123"):
    with app.app_context():
        user = User(full_name=email.split("@")[0].title(), email=email, role=role,
                    is_email_verified=verified, is_active=active, approval_status=approval)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        return user.id


def _login_as(client, user_id, role):
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["role"] = role
        sess["user_name"] = role


# 1. OTP email success
def test_otp_email_success(app, client, email_outbox):
    _register(client)
    assert len(email_outbox.messages) == 1
    sent = email_outbox.last
    assert sent["to"] == "worker@example.com"
    assert "verification code" in sent["subject"].lower()
    otp = extract_otp(sent["text"])
    assert len(otp) == 6 and otp.isdigit()
    with app.app_context():
        user = User.query.filter_by(email="worker@example.com").one()
        assert user.otp_hash == hash_otp(otp, app.config["SECRET_KEY"])
        assert user.otp_attempts == 0


# 2. OTP email failure keeps account pending and allows safe resend
def test_otp_email_failure_then_resend(app, client, email_outbox):
    email_outbox.result = EmailResult(False, "email could not be sent")
    _register(client)
    assert len(email_outbox.messages) == 1
    with app.app_context():
        user = User.query.filter_by(email="worker@example.com").one()
        assert user.otp_hash is None  # not stored when delivery fails
        assert user.is_email_verified is False
    # A subsequent resend with a working transport succeeds.
    email_outbox.result = EmailResult(True)
    client.post("/resend-otp", follow_redirects=True)
    assert len(email_outbox.messages) == 2
    with app.app_context():
        user = User.query.filter_by(email="worker@example.com").one()
        assert user.otp_hash is not None


# 3. OTP never appears in application logs
def test_otp_never_logged(app, client, email_outbox, caplog):
    _register(client)
    otp = extract_otp(email_outbox.last["text"])
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert otp not in logged
    assert "DEVELOPMENT OTP" not in logged


# 4. OTP hash and expiry remain correct
def test_otp_hash_and_expiry(app, client, email_outbox):
    _register(client)
    otp = extract_otp(email_outbox.last["text"])
    with app.app_context():
        user = User.query.filter_by(email="worker@example.com").one()
        assert user.otp_hash == hash_otp(otp, app.config["SECRET_KEY"])
        remaining = (user.otp_expires_at - datetime.now(timezone.utc).replace(tzinfo=None)).total_seconds()
        assert 290 <= remaining <= 300


# 5. Five incorrect attempts remain enforced
def test_five_incorrect_attempts_enforced(app, client, email_outbox):
    _register(client)
    for _ in range(5):
        client.post("/verify-otp", data={"otp": "000000"})
    with app.app_context():
        user = User.query.filter_by(email="worker@example.com").one()
        assert user.otp_attempts == 5
    otp = extract_otp(email_outbox.last["text"])
    blocked = client.post("/verify-otp", data={"otp": otp}, follow_redirects=True)
    assert "Too many attempts" in blocked.get_data(as_text=True)


# 6. Correct OTP verification still works
def test_correct_otp_verifies(app, client, email_outbox):
    _register(client)
    otp = extract_otp(email_outbox.last["text"])
    verified = client.post("/verify-otp", data={"otp": otp}, follow_redirects=True)
    assert verified.status_code == 200
    with app.app_context():
        user = User.query.filter_by(email="worker@example.com").one()
        assert user.is_email_verified is True
        assert user.otp_hash is None


# 7. Resend cooldown
def test_resend_cooldown(app, client, email_outbox):
    _register(client)
    assert len(email_outbox.messages) == 1
    client.post("/resend-otp", follow_redirects=True)
    assert len(email_outbox.messages) == 1  # blocked by cooldown


# 8. Hourly resend limit
def test_hourly_resend_limit(app, client, email_outbox):
    app.config["OTP_RESEND_COOLDOWN_SECONDS"] = 0
    app.config["OTP_RESEND_MAX_PER_HOUR"] = 1
    _register(client)
    client.post("/resend-otp", follow_redirects=True)  # allowed (1st)
    blocked = client.post("/resend-otp", follow_redirects=True)  # blocked (limit)
    assert len(email_outbox.messages) == 2
    assert "too many codes" in blocked.get_data(as_text=True).lower()


# 9. Generic resend responses (no enumeration)
def test_resend_generic_responses(app, client, email_outbox):
    # No pending session at all.
    anon = app.test_client()
    resp = anon.post("/resend-otp", follow_redirects=True)
    assert "eligible" in resp.get_data(as_text=True).lower()
    assert email_outbox.messages == []

    # Session points at an already-verified account -> still generic, no email.
    verified_id = _make_user(app, "verified@example.com", verified=True)
    with client.session_transaction() as sess:
        sess["pending_verification_email"] = "verified@example.com"
    resp = client.post("/resend-otp", follow_redirects=True)
    assert "eligible" in resp.get_data(as_text=True).lower()
    assert email_outbox.messages == []


# 10. Unverified login issues an OTP once, then reuses a valid one
def test_unverified_login_issues_and_reuses_otp(app, client, email_outbox):
    user_id = _make_user(app, "unverified@example.com", verified=False)
    client.post("/login/contract_worker", data={
        "email": "unverified@example.com", "password": "StrongPass123",
    }, follow_redirects=True)
    assert len(email_outbox.messages) == 1
    # Second login while a valid OTP exists must not send another.
    client.post("/login/contract_worker", data={
        "email": "unverified@example.com", "password": "StrongPass123",
    }, follow_redirects=True)
    assert len(email_outbox.messages) == 1


# 11. HR approval/rejection email through the service
def test_hr_decision_email(app, client, email_outbox):
    app.config["SMTP_SERVER"] = "smtp.example.com"
    applicant_id = _make_user(app, "applicant@example.com", verified=True, approval="pending")
    admin_id = _make_user(app, "hr@example.com", role="hr_admin", verified=True)
    _login_as(client, admin_id, "hr_admin")
    resp = client.post(f"/admin/registration-requests/{applicant_id}/decision",
                       data={"decision": "approved"}, follow_redirects=True)
    assert resp.status_code == 200
    assert email_outbox.last["to"] == "applicant@example.com"
    assert "registration decision" in email_outbox.last["subject"].lower()
    with app.app_context():
        user = User.query.filter_by(email="applicant@example.com").one()
        assert user.approval_status == "approved"


# 12. Email notification preference suppresses the decision email
def test_email_preference_suppresses_decision_email(app, client, email_outbox):
    app.config["SMTP_SERVER"] = "smtp.example.com"
    applicant_id = _make_user(app, "pref@example.com", verified=True, approval="pending")
    with app.app_context():
        db.session.add(UserPreference(user_id=applicant_id, email_notifications=False))
        db.session.commit()
    admin_id = _make_user(app, "hr2@example.com", role="hr_admin", verified=True)
    _login_as(client, admin_id, "hr_admin")
    client.post(f"/admin/registration-requests/{applicant_id}/decision",
                data={"decision": "approved"}, follow_redirects=True)
    assert email_outbox.messages == []


# 13. SMTP configuration missing or invalid
def test_smtp_config_missing_or_invalid(app):
    with app.app_context():
        app.config["SMTP_SERVER"] = None
        result = email_service.send_email("a@example.com", "s", "t")
        assert result.ok is False and "not configured" in result.error

        app.config["SMTP_SERVER"] = "smtp.example.com"
        app.config["MAIL_PROVIDER"] = "carrier-pigeon"
        result = email_service.send_email("a@example.com", "s", "t")
        assert result.ok is False and "unsupported" in result.error

        app.config["MAIL_PROVIDER"] = "smtp"
        app.config["SMTP_USE_SSL"] = True
        app.config["SMTP_USE_TLS"] = True
        result = email_service.send_email("a@example.com", "s", "t")
        assert result.ok is False and "misconfigured" in result.error


# 14. SMTP authentication or connection failure is handled without raising
def test_smtp_connection_failure(app, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("connection refused")

    with app.app_context():
        app.config.update({"SMTP_SERVER": "smtp.example.com", "SMTP_USE_SSL": False,
                           "SMTP_USE_TLS": True, "MAIL_PROVIDER": "smtp"})
        monkeypatch.setattr(email_service.smtplib, "SMTP", boom)
        result = email_service.send_email("a@example.com", "s", "t")
        assert result.ok is False


# 15. HTML and plain-text message generation
def test_html_and_plain_text_generation(app, monkeypatch):
    captured = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self, context=None):
            pass

        def login(self, username, password):
            pass

        def send_message(self, message):
            captured["message"] = message

    with app.app_context():
        app.config.update({"SMTP_SERVER": "smtp.example.com", "SMTP_USE_SSL": False,
                           "SMTP_USE_TLS": True, "MAIL_PROVIDER": "smtp",
                           "SMTP_USERNAME": "u", "SMTP_PASSWORD": "p"})
        monkeypatch.setattr(email_service.smtplib, "SMTP", FakeSMTP)
        result = email_service.send_email("a@example.com", "Subject", "plain body", "<p>html body</p>")
        assert result.ok is True
    message = captured["message"]
    assert message.get_content_type() == "multipart/alternative"
    parts = [part.get_content_type() for part in message.walk()]
    assert "text/plain" in parts and "text/html" in parts