import pytest
from sqlalchemy import create_engine, inspect, text

from app import create_app
from extensions import db
from models import User
from modules.auth.migrations import upgrade_account_schema
from modules.auth.models import LoginActivity, RegistrationApprovalEvent, UserNotification, UserPreference


@pytest.fixture()
def app():
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "settings-approval-test-secret",
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "SMTP_SERVER": None,
    })
    with app.app_context():
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    return app.test_client()


def add_user(app, email, role, approval_status="approved", employee_id=None, verified=True):
    with app.app_context():
        user = User(
            full_name=email.split("@")[0].title(), email=email, role=role,
            is_email_verified=verified, is_active=True,
            approval_status=approval_status, employee_id=employee_id,
        )
        user.set_password("StrongPass123")
        db.session.add(user)
        db.session.commit()
        return user.id


def login_as(client, user_id, role):
    with client.session_transaction() as web_session:
        web_session["user_id"] = user_id
        web_session["role"] = role
        web_session["user_name"] = role


@pytest.mark.parametrize("role", ["company_employee", "contract_worker", "hr_admin"])
def test_settings_pages_render_for_each_role(app, client, role):
    user_id = add_user(app, f"{role}@example.test", role)
    login_as(client, user_id, role)
    for path in (
        "/settings", "/settings/notifications", "/settings/privacy", "/settings/help",
    ):
        page = client.get(path)
        assert page.status_code == 200, path
    legacy_biometric_settings = client.get("/settings/face")
    assert legacy_biometric_settings.status_code == 302
    assert legacy_biometric_settings.headers["Location"].endswith("/attendance/hr" if role == "hr_admin" else "/biometric/setup")
    legacy_biometric_options = client.get("/settings/biometric")
    assert legacy_biometric_options.status_code == 302
    if role == "hr_admin":
        assert client.get("/settings/activity").status_code == 200
    else:
        assert client.get("/settings/activity").status_code == 403
        assert "Device and login activity" not in client.get("/settings").get_data(as_text=True)
    assert client.get("/profile").status_code == 200
    assert client.get("/change-password").status_code == 200


def test_settings_are_private_and_notifications_save_only_for_current_user(app, client):
    first_id = add_user(app, "first@example.test", "company_employee")
    second_id = add_user(app, "second@example.test", "contract_worker")
    login_as(client, first_id, "company_employee")
    assert client.post("/settings/notifications", data={
        "attendance_updates": "on", "security_alerts": "on",
    }).status_code == 302
    with app.app_context():
        first = db.session.get(UserPreference, first_id)
        assert first.email_notifications is False
        assert first.attendance_updates is True
        assert first.security_alerts is True
        notice = UserNotification(user_id=second_id, title="Private", message="Only the other account")
        db.session.add(notice)
        db.session.commit()
        notice_id = notice.id
    assert client.post(f"/settings/notifications/{notice_id}/read").status_code == 404
    assert client.get("/settings/activity").status_code == 403


@pytest.mark.parametrize("role", ["company_employee", "contract_worker"])
def test_non_hr_roles_cannot_open_registration_approval_pages(app, client, role):
    user_id = add_user(app, f"{role}-deny@example.test", role)
    login_as(client, user_id, role)
    assert client.get("/admin/registration-requests").status_code == 403
    assert client.post("/admin/registration-requests/1/decision", data={"decision": "approved"}).status_code == 403


def test_registration_is_pending_without_generated_id_and_status_is_private(app, client, caplog):
    response = client.post("/register/company_employee", data={
        "full_name": "New Person", "email": "new@example.test", "phone": "9000000000",
        "employee_id": "COMP-7401", "password": "StrongPass123", "confirm_password": "StrongPass123",
        "pi_phone_number": "9000000000", "pi_date_of_birth": "1990-01-01", "pi_address": "123 Street",
        "pi_city": "City", "pi_state": "State", "pi_pincode": "123456",
        "pan_number": "ABCDE1234F",
        "pan_name": "New Person",
    }, follow_redirects=True)
    assert response.status_code == 200
    with app.app_context():
        user = User.query.filter_by(email="new@example.test").one()
        assert user.approval_status == "pending"
        assert user.employee_id == "COMP-7401"
    otp_record = next(record for record in caplog.records if "DEVELOPMENT OTP for new@example.test" in record.message)
    otp = otp_record.message.rsplit(": ", 1)[-1]
    verified = client.post("/verify-otp", data={"otp": otp}, follow_redirects=True)
    assert "pending HR review" in verified.get_data(as_text=True)
    blocked = client.post("/login/company_employee", data={
        "email": "new@example.test", "password": "StrongPass123",
    }, follow_redirects=True)
    assert "waiting for HR approval" in blocked.get_data(as_text=True)
    with client.session_transaction() as web_session:
        assert "user_id" not in web_session
    status = client.post("/registration-status", data={
        "email": "new@example.test", "password": "StrongPass123",
    })
    assert status.status_code == 200
    assert "Status: Pending" in status.get_data(as_text=True)
    assert client.post("/registration-status", data={
        "email": "new@example.test", "password": "wrong-password",
    }).get_data(as_text=True).find("Status: Pending") == -1


def test_duplicate_company_ids_and_public_hr_registration_are_rejected(app, client):
    add_user(app, "existing-id@example.test", "company_employee", employee_id="AC-101")
    duplicate = client.post("/register/contract_worker", data={
        "full_name": "Duplicate", "email": "duplicate@example.test", "employee_id": "AC-101",
        "password": "StrongPass123", "confirm_password": "StrongPass123",
    }, follow_redirects=True)
    assert "already linked to an account" in duplicate.get_data(as_text=True)
    assert client.get("/register/hr_admin").status_code == 404
    assert client.post("/register/hr_admin", data={"full_name": "Attacker"}).status_code == 404


def test_hr_approval_and_rejection_history_notifications_and_login(app, client):
    approved_id = add_user(app, "approve-me@example.test", "company_employee", "pending")
    rejected_id = add_user(app, "reject-me@example.test", "contract_worker", "pending")
    hr_id = add_user(app, "hr-reviewer@example.test", "hr_admin")
    login_as(client, hr_id, "hr_admin")
    page = client.get("/admin/registration-requests?status=pending")
    assert page.status_code == 200
    assert "approve-me@example.test" in page.get_data(as_text=True)
    assert client.post(f"/admin/registration-requests/{approved_id}/decision", data={
        "decision": "approved", "note": "Welcome to CONNECT",
    }).status_code == 302
    assert client.post(f"/admin/registration-requests/{rejected_id}/decision", data={
        "decision": "rejected", "note": "Please contact HR",
    }).status_code == 302
    with app.app_context():
        assert db.session.get(User, approved_id).approval_status == "approved"
        assert db.session.get(User, rejected_id).approval_status == "rejected"
        assert RegistrationApprovalEvent.query.filter_by(reviewer_id=hr_id).count() == 2
        assert UserNotification.query.filter_by(user_id=approved_id).count() == 1
        assert UserNotification.query.filter_by(user_id=rejected_id).count() == 1

    with client.session_transaction() as web_session:
        web_session.clear()
    accepted_login = client.post("/login/company_employee", data={
        "email": "approve-me@example.test", "password": "StrongPass123",
    }, follow_redirects=True)
    assert "Company Employee Dashboard" in accepted_login.get_data(as_text=True)
    with app.app_context():
        assert LoginActivity.query.filter_by(user_id=approved_id, event_type="login").count() == 1

    with client.session_transaction() as web_session:
        web_session.clear()
    rejected_login = client.post("/login/contract_worker", data={
        "email": "reject-me@example.test", "password": "StrongPass123",
    }, follow_redirects=True)
    assert "could not approve" in rejected_login.get_data(as_text=True)
    status = client.post("/registration-status", data={
        "email": "reject-me@example.test", "password": "StrongPass123",
    })
    assert "Status: Rejected" in status.get_data(as_text=True)
    assert "Please contact HR" in status.get_data(as_text=True)


def test_account_migration_is_versioned_idempotent_and_preserves_legacy_rows(app):
    with app.app_context():
        user_id = add_user(app, "legacy@example.test", "company_employee")
        upgrade_account_schema(db.engine)
        upgrade_account_schema(db.engine)
        assert db.session.get(User, user_id) is not None
        versions = db.session.execute(db.text("SELECT version FROM connect_account_migrations")).scalars().all()
        assert versions == ["0001_registration_approval_and_settings"]


def test_account_migration_adds_columns_to_an_existing_users_table_without_recreating_it():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, email VARCHAR(190) NOT NULL)"))
        connection.execute(text("INSERT INTO users (id, email) VALUES (4, 'old@example.test')"))
    upgrade_account_schema(engine)
    upgrade_account_schema(engine)
    columns = {column["name"] for column in inspect(engine).get_columns("users")}
    assert {"approval_status", "approval_reviewed_by", "approval_reviewed_at", "approval_note"} <= columns
    with engine.connect() as connection:
        row = connection.execute(text("SELECT id, email, approval_status FROM users WHERE id=4")).one()
        assert row == (4, "old@example.test", "approved")
    engine.dispose()


def test_approval_decision_requires_csrf_token():
    app = create_app({
        "TESTING": False, "SECRET_KEY": "csrf-test-secret",
        "SQLALCHEMY_DATABASE_URI": "sqlite://", "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "SMTP_SERVER": None,
    })
    client = app.test_client()
    with app.app_context():
        user = User(full_name="Pending", email="csrf-pending@example.test", role="company_employee", approval_status="pending", is_email_verified=True)
        user.set_password("StrongPass123")
        hr = User(full_name="HR", email="csrf-hr@example.test", role="hr_admin", is_email_verified=True)
        hr.set_password("StrongPass123")
        db.session.add_all([user, hr])
        db.session.commit()
        user_id, hr_id = user.id, hr.id
    login_as(client, hr_id, "hr_admin")
    response = client.post(f"/admin/registration-requests/{user_id}/decision", data={"decision": "approved"})
    assert response.status_code == 302
    with app.app_context():
        assert db.session.get(User, user_id).approval_status == "pending"
        hr = db.session.get(User, hr_id)
        original_hash = hr.password_hash
    password_change = client.post("/change-password", data={
        "current_password": "StrongPass123", "new_password": "NewStrongPass123", "confirm_password": "NewStrongPass123",
    })
    assert password_change.status_code == 302
    with app.app_context():
        assert db.session.get(User, hr_id).password_hash == original_hash
