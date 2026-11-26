import base64
import smtplib
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from io import BytesIO

import pytest
import cv2
import numpy as np
from app import create_app
from extensions import db
from models import User


@pytest.fixture()
def app():
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-secret-key",
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
    })
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    return app.test_client()


def test_home_and_health(client):
    assert client.get("/").status_code == 200
    assert client.get("/health").json["status"] == "ok"

def test_default_hr_admin_is_created_when_missing(monkeypatch):
    monkeypatch.setenv("HR_ADMIN_EMAIL", "hrdev@example.com")
    monkeypatch.setenv("HR_ADMIN_PASSWORD", "DevPass123")
    monkeypatch.setenv("APP_ENV", "development")

    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-secret-key",
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
    })

    with app.app_context():
        admin = User.query.filter_by(role="hr_admin").first()
        assert admin is not None
        assert admin.email == "hrdev@example.com"
        assert admin.is_active is True
        assert admin.is_email_verified is True
        assert admin.check_password("DevPass123")


def test_password_visibility_control_exists_on_login_and_registration_pages(client):
    login_page = client.get("/login/hr_admin")
    employee_login = client.get("/login/company_employee")
    worker_login = client.get("/login/contract_worker")
    register_page = client.get("/register/company_employee")

    for page in (login_page, employee_login, worker_login, register_page):
        html = page.get_data(as_text=True)
        assert 'class="password-toggle"' in html or 'type="button"' in html
        assert 'aria-label="Show password"' in html


def test_registration_gets_otp_and_can_verify(app, client, caplog):
    response = client.post("/register/contract_worker", data={
        "full_name": "Test Worker",
        "email": "worker@example.com",
        "phone": "9000000001",
        "password": "StrongPass123",
        "confirm_password": "StrongPass123",
        "pi_phone_number": "+919000000001",
        "pi_date_of_birth": "1990-05-15",
        "pi_address": "123 Main Street",
        "pi_city": "Bengaluru",
        "pi_state": "Karnataka",
        "pi_pincode": "560001",
        "pan_number": "ABCDE1234F",
        "pan_name": "Test Worker",
    }, follow_redirects=True)
    assert response.status_code == 200
    assert "Verify your email" in response.get_data(as_text=True)
    assert "csrf_token" not in response.get_data(as_text=True)

    otp_record = next(r for r in caplog.records if "DEVELOPMENT OTP" in r.message)
    otp = otp_record.message.rsplit(": ", 1)[-1]
    verified = client.post("/verify-otp", data={"otp": otp}, follow_redirects=True)
    assert verified.status_code == 200
    assert "pending HR review" in verified.get_data(as_text=True)
    with app.app_context():
        pending = User.query.filter_by(email="worker@example.com").first()
        assert pending.approval_status == "pending"


def test_registration_can_enroll_face_after_email_otp_without_dashboard(app, client, caplog, monkeypatch):
    from modules.attendance import biometric_routes
    from modules.attendance.models import FaceBiometricEnrollment

    app.config["BIOMETRIC_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(b"N" * 32).decode("ascii")
    monkeypatch.setattr(biometric_routes, "extract_embedding", lambda _image: [0.125] * 128)
    registration = client.get("/register/company_employee")
    assert b"Biometric Registration" in registration.data
    assert b"Register Face" in registration.data
    assert b"Register Fingerprint / Supported Device Authentication" in registration.data
    response = client.post("/register/company_employee", data={
        "full_name": "Face Applicant", "email": "face-applicant@example.test",
        "password": "StrongPass123", "confirm_password": "StrongPass123",
        "biometric_method": "face",
        "pi_phone_number": "+919000000002",
        "pi_date_of_birth": "1990-06-20",
        "pi_address": "456 Office Road",
        "pi_city": "Mumbai",
        "pi_state": "Maharashtra",
        "pi_pincode": "400001",
        "pan_number": "ABCDE1234F",
        "pan_name": "Face Applicant",
    })
    assert response.status_code == 302 and response.headers["Location"].endswith("/verify-otp")
    otp_record = next(r for r in reversed(caplog.records) if "DEVELOPMENT OTP" in r.message and "face-applicant@example.test" in r.message)
    otp = otp_record.message.rsplit(": ", 1)[-1]
    verified = client.post("/verify-otp", data={"otp": otp}, follow_redirects=True)
    assert verified.status_code == 200
    assert b"Set up face attendance" in verified.data
    assert b"Company Employee Dashboard" not in verified.data
    with client.session_transaction() as web_session:
        pending_user_id = web_session["pending_biometric_user_id"]
        assert "user_id" not in web_session

    assert client.get("/api/biometric/status").status_code == 200
    assert client.post("/api/biometric/face/verify", data={}).status_code == 401
    second_user = User(full_name="Other", email="someone-else@example.test", role="company_employee", is_email_verified=True, approval_status="pending")
    second_user.set_password("StrongPass123")
    with app.app_context():
        db.session.add(second_user)
        db.session.commit()
        other_user_id = second_user.id
    enrolled = client.post("/api/biometric/consent", json={"consent": True})
    assert enrolled.status_code == 201
    submitted = client.post("/api/biometric/face/enroll", data={
        "user_id": str(other_user_id), "image": (BytesIO(b"camera-frame"), "frame.jpg"),
    })
    assert submitted.status_code == 201
    with app.app_context():
        record = FaceBiometricEnrollment.query.filter_by(user_id=pending_user_id).one()
        assert record.status == "pending" and record.encrypted_template.startswith("v1.")
        assert FaceBiometricEnrollment.query.filter_by(user_id=other_user_id).count() == 0
        hr = User(full_name="Biometric HR", email="biometric-hr@example.test", role="hr_admin", is_email_verified=True)
        hr.set_password("StrongPass123")
        db.session.add(hr)
        db.session.commit()
        hr_id = hr.id
    with client.session_transaction() as web_session:
        web_session.clear()
        web_session["user_id"] = hr_id
        web_session["role"] = "hr_admin"
    enrollments = client.get("/api/biometric/admin/enrollments")
    target = next(item for item in enrollments.json["enrollments"] if item["user_id"] == pending_user_id)
    approved = client.patch(f"/api/biometric/admin/enrollments/{target['id']}", json={"decision": "approved"})
    assert approved.status_code == 200
    with app.app_context():
        assert FaceBiometricEnrollment.query.filter_by(user_id=pending_user_id).one().status == "approved"
        assert db.session.get(User, pending_user_id).approval_status == "pending"


def test_verify_otp_page_has_no_hidden_token_and_accepts_post_without_csrf(app, client, caplog):
    client.post("/register/contract_worker", data={
        "full_name": "OTP User",
        "email": "otpuser@example.com",
        "phone": "9000000002",
        "password": "StrongPass123",
        "confirm_password": "StrongPass123",
        "pi_phone_number": "+919000000003",
        "pi_date_of_birth": "1988-07-25",
        "pi_address": "789 Test Street",
        "pi_city": "Delhi",
        "pi_state": "Delhi",
        "pi_pincode": "110001",
        "pan_number": "ABCDE1234F",
        "pan_name": "OTP User",
    }, follow_redirects=True)

    otp_record = next(r for r in caplog.records if "DEVELOPMENT OTP" in r.message)
    otp = otp_record.message.rsplit(": ", 1)[-1]

    verify_page = client.get("/verify-otp")
    assert verify_page.status_code == 200
    assert "csrf_token" not in verify_page.get_data(as_text=True)

    verified = client.post("/verify-otp", data={"otp": otp}, follow_redirects=True)
    assert verified.status_code == 200
    assert "pending HR review" in verified.get_data(as_text=True)
    with app.app_context():
        pending = User.query.filter_by(email="otpuser@example.com").first()
        assert pending.approval_status == "pending"


def test_stale_contract_worker_session_does_not_leak_into_company_employee_flow(app, client):
    with client.session_transaction() as session:
        session["user_id"] = 999
        session["role"] = "contract_worker"
        session["user_name"] = "Stale Worker"

    response = client.get("/register/company_employee")
    assert response.status_code == 200
    assert "Company Employee Registration" in response.get_data(as_text=True)
    assert "Contract Worker Registration" not in response.get_data(as_text=True)

    with client.session_transaction() as session:
        assert session.get("role") is None
        assert session.get("user_id") is None


def test_hr_admin_can_open_user_monitoring_and_view_users(app, client):
    with app.app_context():
        admin = User(full_name="HR Monitor", email="monitor-admin@example.com",
                     role="hr_admin", is_email_verified=True, is_active=True)
        admin.set_password("StrongPass123")
        employee = User(full_name="Jane Employee", email="jane@example.com",
                        role="company_employee", is_email_verified=True, is_active=True)
        employee.set_password("StrongPass123")
        worker = User(full_name="Contract User", email="contract@example.com",
                      role="contract_worker", is_email_verified=True, is_active=True)
        worker.set_password("StrongPass123")
        db.session.add_all([admin, employee, worker])
        db.session.commit()

    login = client.post("/login/hr_admin", data={
        "email": "monitor-admin@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert login.status_code == 200

    monitor = client.get("/admin/users")
    assert monitor.status_code == 200
    page_text = monitor.get_data(as_text=True)
    assert "User Monitoring" in page_text
    assert "Jane Employee" in page_text
    assert "Contract User" in page_text
    assert "password_hash" not in page_text
    assert "otp_hash" not in page_text


def test_hr_admin_can_search_filter_and_paginate_users(app, client):
    with app.app_context():
        admin = User(full_name="HR Searcher", email="search-admin@example.com",
                     role="hr_admin", is_email_verified=True, is_active=True)
        admin.set_password("StrongPass123")
        for index in range(25):
            user = User(
                full_name=f"Employee {index}",
                email=f"employee{index}@example.com",
                role="company_employee",
                is_email_verified=True,
                is_active=True if index % 2 == 0 else False,
            )
            user.set_password("StrongPass123")
            db.session.add(user)
        db.session.add(admin)
        db.session.commit()

    login = client.post("/login/hr_admin", data={
        "email": "search-admin@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert login.status_code == 200

    searched = client.get("/admin/users?q=Employee 3&role=company_employee&status=active")
    assert searched.status_code == 200
    assert "Employee 3" in searched.get_data(as_text=True)

    paged = client.get("/admin/users?role=company_employee&page=2")
    assert paged.status_code == 200
    assert "employee4@example.com" in paged.get_data(as_text=True)
    assert "employee24@example.com" not in paged.get_data(as_text=True)


def test_hr_monitoring_rejects_non_hr_and_unauthenticated_users(app, client):
    with app.app_context():
        employee = User(full_name="Regular Employee", email="regular@example.com",
                        role="company_employee", is_email_verified=True, is_active=True)
        employee.set_password("StrongPass123")
        worker = User(full_name="Site Worker", email="siteworker@example.com",
                      role="contract_worker", is_email_verified=True, is_active=True)
        worker.set_password("StrongPass123")
        db.session.add_all([employee, worker])
        db.session.commit()

    employee_login = client.post("/login/company_employee", data={
        "email": "regular@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert employee_login.status_code == 200
    denied_employee = client.get("/admin/users", follow_redirects=True)
    assert denied_employee.status_code == 403

    client.post("/logout", follow_redirects=True)

    worker_login = client.post("/login/contract_worker", data={
        "email": "siteworker@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert worker_login.status_code == 200
    denied_worker = client.get("/admin/users", follow_redirects=True)
    assert denied_worker.status_code == 403

    client.post("/logout", follow_redirects=True)

    unauth = client.get("/admin/users", follow_redirects=True)
    assert unauth.status_code == 200
    assert unauth.request.path == "/portals"


def test_inactive_hr_account_cannot_access_monitoring_and_self_deactivation_is_blocked(app, client):
    with app.app_context():
        admin = User(full_name="Inactive HR", email="inactive-hr@example.com",
                     role="hr_admin", is_email_verified=True, is_active=False)
        admin.set_password("StrongPass123")
        db.session.add(admin)
        db.session.commit()

    login_attempt = client.post("/login/hr_admin", data={
        "email": "inactive-hr@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert login_attempt.status_code == 200
    assert "Invalid email or password for this portal." in login_attempt.get_data(as_text=True)

    admin_login = client.post("/login/hr_admin", data={
        "email": "inactive-hr@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert admin_login.status_code == 200

    with app.app_context():
        active_admin = User.query.filter_by(email="inactive-hr@example.com").first()
        active_admin.is_active = True
        db.session.commit()

    client.post("/login/hr_admin", data={
        "email": "inactive-hr@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    self_detail = client.get(f"/admin/users/{User.query.filter_by(email='inactive-hr@example.com').first().id}")
    assert self_detail.status_code == 200

    blocked = client.post(f"/admin/users/{User.query.filter_by(email='inactive-hr@example.com').first().id}/status", data={
        "action": "deactivate"
    }, follow_redirects=True)
    assert blocked.status_code == 200
    assert "You cannot deactivate your own HR administrator account." in blocked.get_data(as_text=True)


def test_hr_status_changes_affect_access_and_sensitive_fields_are_hidden(app, client):
    with app.app_context():
        admin = User(full_name="Status Admin", email="status-admin@example.com",
                     role="hr_admin", is_email_verified=True, is_active=True)
        admin.set_password("StrongPass123")
        user = User(full_name="Status Target", email="status-target@example.com",
                    role="company_employee", is_email_verified=True, is_active=True)
        user.set_password("StrongPass123")
        db.session.add_all([admin, user])
        db.session.commit()

    hr_login = client.post("/login/hr_admin", data={
        "email": "status-admin@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert hr_login.status_code == 200

    with app.app_context():
        target_id = User.query.filter_by(email="status-target@example.com").first().id

    deactivate = client.post(f"/admin/users/{target_id}/status", data={"action": "deactivate"}, follow_redirects=True)
    assert deactivate.status_code == 200
    assert "User account has been deactivated." in deactivate.get_data(as_text=True)

    with app.app_context():
        updated_user = User.query.filter_by(email="status-target@example.com").first()
        assert updated_user.is_active is False
        target_id = updated_user.id

    client.post("/logout", follow_redirects=True)

    employee_login = client.post("/login/company_employee", data={
        "email": "status-target@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert employee_login.status_code == 200
    assert "Invalid email or password for this portal." in employee_login.get_data(as_text=True)

    hr_login_back = client.post("/login/hr_admin", data={
        "email": "status-admin@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert hr_login_back.status_code == 200

    detail = client.get(f"/admin/users/{target_id}")
    assert detail.status_code == 200
    text = detail.get_data(as_text=True)
    assert "password_hash" not in text
    assert "otp_hash" not in text
    assert "status-target@example.com" in text


def test_role_specific_login_and_dashboard_access(app, client):
    with app.app_context():
        user = User(full_name="Company User", email="company@example.com",
                    role="company_employee", is_email_verified=True)
        user.set_password("StrongPass123")
        db.session.add(user)
        db.session.commit()

    login = client.post("/login/company_employee", data={
        "email": "company@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert login.status_code == 200
    assert "Company Employee Dashboard" in login.get_data(as_text=True)
    assert client.get("/dashboard/hr").status_code == 403


def test_hr_admin_created_and_login(app, client):
    with app.app_context():
        admin = User(full_name="HR Admin", email="hr@example.com",
                     role="hr_admin", is_email_verified=True)
        admin.set_password("StrongPass123")
        db.session.add(admin)
        db.session.commit()

    response = client.post("/login/hr_admin", data={
        "email": "hr@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert response.status_code == 200
    assert "HR Administrator Dashboard" in response.get_data(as_text=True)


def test_active_user_can_access_own_protected_dashboard(app, client):
    with app.app_context():
        user = User(full_name="Active Employee", email="active@example.com",
                    role="company_employee", is_email_verified=True, is_active=True)
        user.set_password("StrongPass123")
        db.session.add(user)
        db.session.commit()

    login = client.post("/login/company_employee", data={
        "email": "active@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert login.status_code == 200
    assert "Company Employee Dashboard" in login.get_data(as_text=True)

    dashboard = client.get("/dashboard/employee", follow_redirects=True)
    assert dashboard.status_code == 200
    assert "Company Employee Dashboard" in dashboard.get_data(as_text=True)


def test_deactivated_or_deleted_user_session_is_cleared(app, client):
    with app.app_context():
        user = User(full_name="Security User", email="security@example.com",
                    role="contract_worker", is_email_verified=True, is_active=True)
        user.set_password("StrongPass123")
        db.session.add(user)
        db.session.commit()

    login = client.post("/login/contract_worker", data={
        "email": "security@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert login.status_code == 200

    with app.app_context():
        user = User.query.filter_by(email="security@example.com").first()
        user.is_active = False
        db.session.commit()

    deactivated = client.get("/dashboard/worker", follow_redirects=True)
    assert deactivated.status_code == 200
    assert deactivated.request.path == "/portals"
    assert "Your session is invalid or your account is inactive." in deactivated.get_data(as_text=True)

    with client.session_transaction() as session:
        assert "user_id" not in session
        assert "role" not in session

    with app.app_context():
        user = User(full_name="Delete Me", email="delete-me@example.com",
                    role="contract_worker", is_email_verified=True, is_active=True)
        user.set_password("StrongPass123")
        db.session.add(user)
        db.session.commit()

    login_deleted = client.post("/login/contract_worker", data={
        "email": "delete-me@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert login_deleted.status_code == 200

    with app.app_context():
        user = User.query.filter_by(email="delete-me@example.com").first()
        db.session.delete(user)
        db.session.commit()

    deleted = client.get("/dashboard/worker", follow_redirects=True)
    assert deleted.status_code == 200
    assert deleted.request.path == "/portals"
    assert "Your session is invalid or your account is inactive." in deleted.get_data(as_text=True)

    with client.session_transaction() as session:
        assert "user_id" not in session
        assert "role" not in session


def test_session_role_change_invalidates_old_session(app, client):
    with app.app_context():
        user = User(full_name="Role Shift User", email="roleshift@example.com",
                    role="company_employee", is_email_verified=True, is_active=True)
        user.set_password("StrongPass123")
        db.session.add(user)
        db.session.commit()

    login = client.post("/login/company_employee", data={
        "email": "roleshift@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert login.status_code == 200

    with app.app_context():
        user = User.query.filter_by(email="roleshift@example.com").first()
        user.role = "hr_admin"
        db.session.commit()

    stale = client.get("/dashboard/employee", follow_redirects=True)
    assert stale.status_code == 200
    assert stale.request.path == "/portals"
    assert "Your session is invalid or your account is inactive." in stale.get_data(as_text=True)

    with client.session_transaction() as session:
        assert "user_id" not in session
        assert "role" not in session


def test_user_cannot_access_another_roles_dashboard(app, client):
    with app.app_context():
        user = User(full_name="Cross Role User", email="crossrole@example.com",
                    role="company_employee", is_email_verified=True, is_active=True)
        user.set_password("StrongPass123")
        db.session.add(user)
        db.session.commit()

    login = client.post("/login/company_employee", data={
        "email": "crossrole@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert login.status_code == 200

    forbidden = client.get("/dashboard/hr", follow_redirects=True)
    assert forbidden.status_code == 403

    with client.session_transaction() as session:
        assert session.get("role") == "company_employee"


def test_inactive_or_deleted_session_users_are_rejected(app, client):
    with app.app_context():
        user = User(full_name="Inactive User", email="inactive@example.com",
                    role="company_employee", is_email_verified=True, is_active=True)
        user.set_password("StrongPass123")
        db.session.add(user)
        db.session.commit()

    login = client.post("/login/company_employee", data={
        "email": "inactive@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert login.status_code == 200

    with app.app_context():
        user = User.query.filter_by(email="inactive@example.com").first()
        user.is_active = False
        db.session.commit()

    blocked = client.get("/dashboard/employee", follow_redirects=True)
    assert blocked.status_code == 200
    assert "Your session is invalid or your account is inactive." in blocked.get_data(as_text=True)

    with app.app_context():
        user = User(full_name="Deleted User", email="deleted@example.com",
                    role="contract_worker", is_email_verified=True)
        user.set_password("StrongPass123")
        db.session.add(user)
        db.session.commit()

    deleted_login = client.post("/login/contract_worker", data={
        "email": "deleted@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert deleted_login.status_code == 200

    with app.app_context():
        user = User.query.filter_by(email="deleted@example.com").first()
        db.session.delete(user)
        db.session.commit()

    removed = client.get("/dashboard/worker", follow_redirects=True)
    assert removed.status_code == 200
    assert "Your session is invalid or your account is inactive." in removed.get_data(as_text=True)


def test_profile_view_and_own_update(app, client):
    with app.app_context():
        user = User(full_name="Profile Owner", email="profile@example.com",
                    phone="5551234567", role="company_employee", is_email_verified=True)
        user.set_password("StrongPass123")
        db.session.add(user)
        db.session.commit()

    login = client.post("/login/company_employee", data={
        "email": "profile@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert login.status_code == 200

    profile = client.get("/profile")
    assert profile.status_code == 200
    assert "Profile Owner" in profile.get_data(as_text=True)
    assert "profile@example.com" in profile.get_data(as_text=True)
    assert "name=\"full_name\"" in profile.get_data(as_text=True)
    assert "name=\"email\"" not in profile.get_data(as_text=True)
    assert "name=\"role\"" not in profile.get_data(as_text=True)

    updated = client.post("/profile", data={
        "full_name": "Updated Owner",
        "phone": "5559876543",
        "csrf_token": "invalid"
    }, follow_redirects=True)
    assert updated.status_code == 200
    assert "Profile updated successfully." in updated.get_data(as_text=True)
    assert "Updated Owner" in updated.get_data(as_text=True)
    assert "5559876543" in updated.get_data(as_text=True)

    with app.app_context():
        user = User.query.filter_by(email="profile@example.com").first()
        assert user.full_name == "Updated Owner"
        assert user.phone == "5559876543"


def test_profile_rejects_duplicate_phone_and_unauthorized_access(app, client):
    with app.app_context():
        user_one = User(full_name="First User", email="first@example.com",
                        phone="1112223333", role="company_employee", is_email_verified=True)
        user_one.set_password("StrongPass123")
        user_two = User(full_name="Second User", email="second@example.com",
                        phone="4445556666", role="contract_worker", is_email_verified=True)
        user_two.set_password("StrongPass123")
        db.session.add_all([user_one, user_two])
        db.session.commit()

    login = client.post("/login/company_employee", data={
        "email": "first@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert login.status_code == 200

    duplicate = client.post("/profile", data={
        "full_name": "First User",
        "phone": "4445556666",
        "csrf_token": "invalid"
    }, follow_redirects=True)
    assert duplicate.status_code == 200
    assert "already in use by another account" in duplicate.get_data(as_text=True)

    other_profile = client.get(f"/profile/{User.query.filter_by(email='second@example.com').first().id}", follow_redirects=True)
    assert other_profile.status_code == 200
    assert "Access denied" in other_profile.get_data(as_text=True)


def test_profile_photo_upload_and_invalid_file_rejection(app, client):
    with app.app_context():
        user = User(full_name="Photo User", email="photo@example.com",
                    role="company_employee", is_email_verified=True, is_active=True)
        user.set_password("StrongPass123")
        db.session.add(user)
        db.session.commit()

    login = client.post("/login/company_employee", data={
        "email": "photo@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert login.status_code == 200

    image_ok, image_bytes = cv2.imencode(".png", np.zeros((64, 64, 3), dtype=np.uint8))
    assert image_ok
    valid_upload = client.post("/profile", data={
        "full_name": "Photo User",
        "phone": "7778889999",
        "profile_photo": (BytesIO(image_bytes.tobytes()), "avatar.png"),
    }, follow_redirects=True)
    assert valid_upload.status_code == 200
    assert "Profile updated successfully." in valid_upload.get_data(as_text=True)

    with app.app_context():
        user = User.query.filter_by(email="photo@example.com").first()
        assert user.profile_photo.endswith(".jpg")
        assert user.employee_id is None

    fake_image = client.post("/profile", data={
        "full_name": "Photo User",
        "phone": "7778889999",
        "profile_photo": (BytesIO(b"not a real image"), "fake.png"),
    }, follow_redirects=True)
    assert "Choose a valid JPG, JPEG, PNG, or WEBP image." in fake_image.get_data(as_text=True)

    invalid_upload = client.post("/profile", data={
        "full_name": "Photo User",
        "phone": "7778889999",
        "profile_photo": (BytesIO(b"not-an-image"), "avatar.txt"),
    }, follow_redirects=True)
    assert invalid_upload.status_code == 200
    assert "Only JPG, JPEG, PNG, and WEBP files are allowed." in invalid_upload.get_data(as_text=True)


def test_employee_id_is_not_generated_and_hr_designation_permissions(app, client):
    with app.app_context():
        employee = User(full_name="Designation Employee", email="designation@example.com",
                        role="company_employee", is_email_verified=True, is_active=True)
        employee.set_password("StrongPass123")
        admin = User(full_name="HR Manager", email="manager@example.com",
                     role="hr_admin", is_email_verified=True, is_active=True)
        admin.set_password("StrongPass123")
        db.session.add_all([employee, admin])
        db.session.commit()

    employee_login = client.post("/login/company_employee", data={
        "email": "designation@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert employee_login.status_code == 200
    profile_page = client.get("/profile")
    assert "Not provided" in profile_page.get_data(as_text=True)

    hr_login = client.post("/login/hr_admin", data={
        "email": "manager@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert hr_login.status_code == 200

    with app.app_context():
        employee = User.query.filter_by(email="designation@example.com").first()
        assert employee is not None

    designation_update = client.post(f"/profile/{employee.id}/designation", data={
        "job_title": "Senior Analyst",
    }, follow_redirects=True)
    assert designation_update.status_code == 200
    assert "Designation updated for Designation Employee." in designation_update.get_data(as_text=True)

    with app.app_context():
        employee = User.query.filter_by(email="designation@example.com").first()
        assert employee.job_title == "Senior Analyst"
        assert employee.employee_id is None


def test_registration_rejects_weak_password(client):
    response = client.post("/register/company_employee", data={
        "full_name": "Employee",
        "email": "employee@example.com",
        "password": "weak",
        "confirm_password": "weak",
    }, follow_redirects=True)
    assert "Password must be between 10 and 128 characters." in response.get_data(as_text=True)


def test_hr_admin_can_view_user_management_and_other_roles_are_blocked(app, client):
    with app.app_context():
        admin = User(full_name="HR Admin", email="hradmin@example.com",
                     role="hr_admin", is_email_verified=True)
        admin.set_password("StrongPass123")
        employee = User(full_name="Jane Employee", email="employee@example.com",
                        role="company_employee", is_email_verified=True)
        employee.set_password("StrongPass123")
        db.session.add_all([admin, employee])
        db.session.commit()

    login_admin = client.post("/login/hr_admin", data={
        "email": "hradmin@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert login_admin.status_code == 200

    admin_page = client.get("/admin?q=jane")
    assert admin_page.status_code == 200
    assert "User Monitoring" in admin_page.get_data(as_text=True)
    assert "Jane Employee" in admin_page.get_data(as_text=True)

    employee_login = client.post("/login/company_employee", data={
        "email": "employee@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert employee_login.status_code == 200

    denied = client.get("/admin")
    assert denied.status_code == 403


def _ist_filter(app):
    return app.jinja_env.filters["ist"]


def test_ist_default_timezone_is_asia_kolkata(app):
    assert app.config["ATTENDANCE_TIMEZONE"] == "Asia/Kolkata"
    filt = _ist_filter(app)
    assert filt(datetime(2026, 1, 12, 3, 30)) == "2026-01-12 09:00"


def test_ist_environment_timezone_override_still_works():
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "ist-override-secret",
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "ATTENDANCE_TIMEZONE": "UTC",
    })
    assert app.config["ATTENDANCE_TIMEZONE"] == "UTC"


def test_ist_naive_utc_converts_correctly(app):
    filt = _ist_filter(app)
    assert filt(datetime(2026, 1, 12, 3, 30)) == "2026-01-12 09:00"
    assert filt(datetime(2026, 6, 15, 12, 0)) == "2026-06-15 17:30"


def test_ist_midnight_date_boundary_conversion(app):
    filt = _ist_filter(app)
    assert filt(datetime(2026, 1, 11, 18, 30)) == "2026-01-12 00:00"
    assert filt(datetime(2026, 1, 12, 18, 30)) == "2026-01-13 00:00"


def test_ist_none_is_handled_safely(app):
    filt = _ist_filter(app)
    assert filt(None) == ""


def test_ist_already_aware_ist_not_converted_twice(app):
    filt = _ist_filter(app)
    aware_ist = datetime(2026, 1, 12, 9, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert filt(aware_ist) == "2026-01-12 09:00"


def test_ist_template_output_displays_ist(app, client):
    with app.app_context():
        from flask import render_template_string
        rendered = render_template_string(
            "{{ dt|ist('%d %b %Y, %I:%M %p') if dt else '—' }}",
            dt=datetime(2026, 1, 12, 3, 30),
        )
    assert rendered == "12 Jan 2026, 09:00 AM"
