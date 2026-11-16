import pytest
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


def test_homepage_uses_landing_page_sections(client):
    response = client.get("/")
    html = response.get_data(as_text=True)

    assert "Explore Portals" in html
    assert "Company Information" in html
    assert "Contract Workers" in html
    assert "Company Employees" in html
    assert "HR Administrators" in html
    assert "Check app status" not in html
    assert "One connected workforce" not in html


def test_registration_gets_otp_and_can_verify(app, client, caplog):
    response = client.post("/register/contract_worker", data={
        "full_name": "Test Worker",
        "email": "worker@example.com",
        "phone": "9000000001",
        "password": "StrongPass123",
        "confirm_password": "StrongPass123",
    }, follow_redirects=True)
    assert response.status_code == 200
    assert "Verify your email" in response.get_data(as_text=True)

    # Development OTP is logged by issue_dev_otp; retrieve it from the log record.
    otp_record = next(r for r in caplog.records if "DEVELOPMENT OTP" in r.message)
    otp = otp_record.message.rsplit(": ", 1)[-1]
    verified = client.post("/verify-otp", data={"otp": otp}, follow_redirects=True)
    assert verified.status_code == 200
    assert "Contract Worker Dashboard" in verified.get_data(as_text=True)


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
    assert "User Management" in admin_page.get_data(as_text=True)
    assert "Jane Employee" in admin_page.get_data(as_text=True)

    employee_login = client.post("/login/company_employee", data={
        "email": "employee@example.com", "password": "StrongPass123"
    }, follow_redirects=True)
    assert employee_login.status_code == 200

    denied = client.get("/admin")
    assert denied.status_code == 403
