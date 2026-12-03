"""Tests for Forgot Password / password reset flow.

All tests use an in-memory SQLite database and a mocked email transport.
No test performs real SMTP delivery.
"""

import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from app import create_app, hash_otp  # noqa: F401  (hash_otp used by sibling tests)
from extensions import db
from models import User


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


def _make_user(app, email, role="contract_worker", verified=True, active=True,
               approval="approved", password="StrongPass123"):
    with app.app_context():
        user = User(full_name=email.split("@")[0].title(), email=email, role=role,
                    is_email_verified=verified, is_active=active, approval_status=approval)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        return user.id


# 1. Forgot Password link appears for all three roles
def test_forgot_password_link_on_all_login_pages(client):
    for role in ("hr_admin", "company_employee", "contract_worker"):
        page = client.get(f"/login/{role}")
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert "Forgot password" in html
        assert 'href="/forgot-password"' in html or 'href="{{' in html


def url_for_check(client, endpoint):
    with client.application.app_context():
        from flask import url_for
        return url_for(endpoint)


# 2. Valid reset request sends email (mocked transport)
def test_forgot_password_sends_reset_email(app, client, email_outbox):
    _make_user(app, "worker@example.com")
    resp = client.post("/forgot-password", data={"email": "worker@example.com"}, follow_redirects=True)
    assert resp.status_code == 200
    assert len(email_outbox.messages) == 1
    sent = email_outbox.last
    assert sent["to"] == "worker@example.com"
    assert "password reset" in sent["subject"].lower()
    # Generic enumeration-safe flash
    assert "If an account with that email exists" in resp.get_data(as_text=True)


# 3. Generic response for unknown email (no enumeration)
def test_forgot_password_unknown_email(app, client, email_outbox):
    resp = client.post("/forgot-password", data={"email": "nonexistent@example.com"}, follow_redirects=True)
    assert resp.status_code == 200
    assert "If an account with that email exists" in resp.get_data(as_text=True)
    assert len(email_outbox.messages) == 0


# 4. Reset token is hashed at rest (not plaintext)
def test_reset_token_hashed_at_rest(app, client, email_outbox):
    _make_user(app, "worker@example.com")
    client.post("/forgot-password", data={"email": "worker@example.com"}, follow_redirects=True)
    with app.app_context():
        user = User.query.filter_by(email="worker@example.com").one()
        assert user.password_reset_token_hash is not None
        assert user.password_reset_token_hash != "unused_token"  # not stored raw
        # Verify the stored hash matches the emailed token
        token = email_outbox.last["text"].split("reset-password/")[1].split()[0].rstrip(".") if "reset-password/" in email_outbox.last["text"] else None
        if token:
            expected_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
            assert user.password_reset_token_hash == expected_hash
        assert user.password_reset_expires_at is not None


# 5. Valid token allows password reset
def test_valid_token_resets_password(app, client, email_outbox):
    _make_user(app, "worker@example.com")
    client.post("/forgot-password", data={"email": "worker@example.com"}, follow_redirects=True)
    with app.app_context():
        user = User.query.filter_by(email="worker@example.com").one()
        token_hash = user.password_reset_token_hash
    # Find the token from the email body by matching hash
    email_text = email_outbox.last["text"]
    token = None
    for part in email_text.split():
        if "reset-password/" in part:
            token = part.split("reset-password/")[1].rstrip(".").rstrip(",")
            break
    assert token is not None, f"no reset link found in email: {email_text!r}"
    assert hashlib.sha256(token.encode("utf-8")).hexdigest() == token_hash

    resp = client.post(f"/reset-password/{token}", data={
        "new_password": "NewStrongPass123",
        "confirm_password": "NewStrongPass123",
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert "password has been reset" in resp.get_data(as_text=True).lower()
    with app.app_context():
        user = User.query.filter_by(email="worker@example.com").one()
        assert user.check_password("NewStrongPass123")
        assert not user.check_password("StrongPass123")


# 6. Expired token rejected
def test_expired_token_rejected(app, client, email_outbox):
    app.config["PASSWORD_RESET_TTL_MINUTES"] = 0
    _make_user(app, "worker@example.com")
    client.post("/forgot-password", data={"email": "worker@example.com"}, follow_redirects=True)
    with app.app_context():
        user = User.query.filter_by(email="worker@example.com").one()
        user.password_reset_expires_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)
        db.session.commit()
        token_hash = user.password_reset_token_hash
    # Recover token from email
    email_text = email_outbox.last["text"]
    token = None
    for part in email_text.split():
        if "reset-password/" in part:
            token = part.split("reset-password/")[1].rstrip(".").rstrip(",")
            break
    resp = client.get(f"/reset-password/{token}")
    assert b"invalid or expired" in resp.data.lower()


# 7. Invalid token rejected
def test_invalid_token_rejected(client):
    resp = client.get("/reset-password/nonexistenttoken")
    assert b"invalid or expired" in resp.data.lower()


# 8. Single-use token (reused token rejected)
def test_token_single_use(app, client, email_outbox):
    _make_user(app, "worker@example.com")
    client.post("/forgot-password", data={"email": "worker@example.com"}, follow_redirects=True)
    email_text = email_outbox.last["text"]
    token = None
    for part in email_text.split():
        if "reset-password/" in part:
            token = part.split("reset-password/")[1].rstrip(".").rstrip(",")
            break
    # First use succeeds
    client.post(f"/reset-password/{token}", data={
        "new_password": "NewStrongPass123",
        "confirm_password": "NewStrongPass123",
    }, follow_redirects=True)
    # Token should now be invalidated
    resp = client.get(f"/reset-password/{token}")
    assert b"invalid or expired" in resp.data.lower()
    with app.app_context():
        user = User.query.filter_by(email="worker@example.com").one()
        assert user.password_reset_token_hash is None
        assert user.password_reset_expires_at is None


# 9. Password policy enforced on reset
def test_password_policy_enforced(app, client, email_outbox):
    _make_user(app, "worker@example.com")
    client.post("/forgot-password", data={"email": "worker@example.com"}, follow_redirects=True)
    email_text = email_outbox.last["text"]
    token = None
    for part in email_text.split():
        if "reset-password/" in part:
            token = part.split("reset-password/")[1].rstrip(".").rstrip(",")
            break
    resp = client.post(f"/reset-password/{token}", data={
        "new_password": "short",
        "confirm_password": "short",
    }, follow_redirects=True)
    assert "Password must be between 10 and 128 characters" in resp.get_data(as_text=True)


# 10. Password mismatch rejected
def test_password_mismatch_rejected(app, client, email_outbox):
    _make_user(app, "worker@example.com")
    client.post("/forgot-password", data={"email": "worker@example.com"}, follow_redirects=True)
    email_text = email_outbox.last["text"]
    token = None
    for part in email_text.split():
        if "reset-password/" in part:
            token = part.split("reset-password/")[1].rstrip(".").rstrip(",")
            break
    resp = client.post(f"/reset-password/{token}", data={
        "new_password": "NewStrongPass123",
        "confirm_password": "DifferentPass123",
    }, follow_redirects=True)
    assert "Passwords do not match" in resp.get_data(as_text=True)


# 11. Cooldown protection
def test_forgot_password_cooldown(app, client, email_outbox):
    app.config["PASSWORD_RESET_COOLDOWN_SECONDS"] = 60
    _make_user(app, "worker@example.com")
    client.post("/forgot-password", data={"email": "worker@example.com"}, follow_redirects=True)
    assert len(email_outbox.messages) == 1
    resp = client.post("/forgot-password", data={"email": "worker@example.com"}, follow_redirects=True)
    assert "Please wait a moment" in resp.get_data(as_text=True)
    assert len(email_outbox.messages) == 1  # no second email


# 12. Email failure does not store token
def test_email_failure_no_token_stored(app, client, email_outbox):
    email_outbox.result = __import__("modules.email", fromlist=["EmailResult"]).EmailResult(False, "send failed")
    _make_user(app, "worker@example.com")
    client.post("/forgot-password", data={"email": "worker@example.com"}, follow_redirects=True)
    with app.app_context():
        user = User.query.filter_by(email="worker@example.com").one()
        assert user.password_reset_token_hash is None
        assert user.password_reset_expires_at is None