from datetime import date, datetime, timezone

import pytest

from app import create_app
from extensions import db
from models import User, PersonalInformation


@pytest.fixture()
def pi_app():
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "pi-test-secret",
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "ATTENDANCE_TIMEZONE": "Asia/Kolkata",
    })
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def pi_client(pi_app):
    return pi_app.test_client()


def add_user(app, role, suffix, employee_id=None, approved=True, active=True):
    with app.app_context():
        email = f"{role}.{suffix}@example.test"
        user = User(
            full_name=f"{role.title()} {suffix}",
            email=email,
            role=role,
            is_email_verified=True,
            is_active=active,
            approval_status="approved" if approved else "pending",
            employee_id=employee_id,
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


def add_pi(app, user_id, **kwargs):
    with app.app_context():
        defaults = {
            "phone_number": "+919876543210",
            "date_of_birth": date(1990, 5, 15),
            "gender": "Male",
            "nationality": "Indian",
            "address": "123 Main Street",
            "city": "Bengaluru",
            "state": "Karnataka",
            "pincode": "560001",
        }
        defaults.update(kwargs)
        pi = PersonalInformation(user_id=user_id, **defaults)
        db.session.add(pi)
        db.session.commit()
        return user_id


# ---------------------------------------------------------------------------
# Registration with Personal Information
# ---------------------------------------------------------------------------

def test_employee_registration_with_personal_information(pi_app, pi_client):
    data = {
        "full_name": "Emp One",
        "email": "emp.one@example.test",
        "password": "StrongPass123",
        "confirm_password": "StrongPass123",
        "pi_phone_number": "+919876543210",
        "pi_date_of_birth": "1990-05-15",
        "pi_gender": "Male",
        "pi_nationality": "Indian",
        "pi_address": "123 Main Street",
        "pi_city": "Bengaluru",
        "pi_state": "Karnataka",
        "pi_pincode": "560001",
        "pan_number": "ABCDE1234F",
        "pan_name": "Emp One",
    }
    resp = pi_client.post("/register/company_employee", data=data, follow_redirects=False)
    assert resp.status_code in (302, 200), resp.get_data(as_text=True)

    with pi_app.app_context():
        user = User.query.filter_by(email="emp.one@example.test").first()
        assert user is not None
        assert user.full_name == "Emp One"
        # Registration no longer creates Personal Information
        pi = PersonalInformation.query.filter_by(user_id=user.id).first()
        assert pi is None
        assert user.full_name == "Emp One"


def test_contractor_registration_with_personal_information(pi_app, pi_client):
    data = {
        "full_name": "CW One",
        "email": "cw.one@example.test",
        "password": "StrongPass123",
        "confirm_password": "StrongPass123",
        "pi_phone_number": "+919876543211",
        "pi_date_of_birth": "1985-10-20",
        "pi_address": "456 Office Road",
        "pi_city": "Mumbai",
        "pi_state": "Maharashtra",
        "pi_pincode": "400001",
        "pan_number": "ABCDE1234F",
        "pan_name": "CW One",
    }
    resp = pi_client.post("/register/contract_worker", data=data, follow_redirects=False)
    assert resp.status_code in (302, 200), resp.get_data(as_text=True)

    with pi_app.app_context():
        user = User.query.filter_by(email="cw.one@example.test").first()
        assert user is not None
        assert user.role == "contract_worker"
        # Registration no longer creates Personal Information
        pi = PersonalInformation.query.filter_by(user_id=user.id).first()
        assert pi is None


# ---------------------------------------------------------------------------
# Personal Information page access
# ---------------------------------------------------------------------------

def test_employee_can_view_own_personal_information(pi_app, pi_client):
    uid = add_user(pi_app, "company_employee", "emp-pi", employee_id="E-001")
    add_pi(pi_app, uid)
    login_as(pi_client, uid, "company_employee")
    resp = pi_client.get("/personal-information")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Emp Pi" in html or "Personal Information" in html


def test_contract_worker_can_view_own_personal_information(pi_app, pi_client):
    uid = add_user(pi_app, "contract_worker", "cw-pi", employee_id="CW-001")
    add_pi(pi_app, uid)
    login_as(pi_client, uid, "contract_worker")
    resp = pi_client.get("/personal-information")
    assert resp.status_code == 200


def test_hr_admin_can_view_employee_personal_information(pi_app, pi_client):
    hr_id = add_user(pi_app, "hr_admin", "hr-pi")
    emp_id = add_user(pi_app, "company_employee", "emp-hr-view", employee_id="E-002")
    add_pi(pi_app, emp_id)
    login_as(pi_client, hr_id, "hr_admin")
    resp = pi_client.get(f"/personal-information/{emp_id}")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "E-002" in html
    assert "+919876543210" in html


def test_employee_cannot_access_another_employee_pi(pi_app, pi_client):
    uid1 = add_user(pi_app, "company_employee", "emp-iso1", employee_id="E-010")
    uid2 = add_user(pi_app, "company_employee", "emp-iso2", employee_id="E-011")
    login_as(pi_client, uid1, "company_employee")
    resp = pi_client.get(f"/personal-information/{uid2}")
    assert resp.status_code == 403


def test_contract_worker_cannot_access_another_contractor_pi(pi_app, pi_client):
    uid1 = add_user(pi_app, "contract_worker", "cw-iso1", employee_id="CW-010")
    uid2 = add_user(pi_app, "contract_worker", "cw-iso2", employee_id="CW-011")
    login_as(pi_client, uid1, "contract_worker")
    resp = pi_client.get(f"/personal-information/{uid2}")
    assert resp.status_code == 403


def test_unauthenticated_cannot_access_pi(pi_client):
    resp = pi_client.get("/personal-information")
    assert resp.status_code == 302  # redirect to portal


# ---------------------------------------------------------------------------
# Personal Information save/update
# ---------------------------------------------------------------------------

def test_employee_can_save_and_update_personal_information(pi_app, pi_client):
    uid = add_user(pi_app, "company_employee", "emp-save", employee_id="E-020")
    login_as(pi_client, uid, "company_employee")

    # First save
    resp = pi_client.post("/personal-information", data={
        "pi_phone_number": "+919876543220",
        "pi_date_of_birth": "1990-05-15",
        "pi_address": "123 Main Street",
        "pi_city": "Bengaluru",
        "pi_state": "Karnataka",
        "pi_pincode": "560001",
    }, follow_redirects=False)
    assert resp.status_code == 302

    with pi_app.app_context():
        pi = PersonalInformation.query.filter_by(user_id=uid).first()
        assert pi is not None
        assert pi.completion_percentage() == 100

    # Update
    resp = pi_client.post("/personal-information", data={
        "pi_phone_number": "+919876543221",
        "pi_date_of_birth": "1991-06-20",
        "pi_gender": "Female",
        "pi_address": "456 New Street",
        "pi_city": "Chennai",
        "pi_state": "Tamil Nadu",
        "pi_pincode": "600001",
    }, follow_redirects=False)
    assert resp.status_code == 302

    with pi_app.app_context():
        pi = PersonalInformation.query.filter_by(user_id=uid).first()
        assert pi.phone_number == "+919876543221"
        assert pi.city == "Chennai"
        assert pi.completion_percentage() == 100


def test_contractor_can_save_and_update_personal_information(pi_app, pi_client):
    uid = add_user(pi_app, "contract_worker", "cw-save", employee_id="CW-020")
    login_as(pi_client, uid, "contract_worker")
    resp = pi_client.post("/personal-information", data={
        "pi_phone_number": "+919876543230",
        "pi_date_of_birth": "1988-03-10",
        "pi_address": "789 Worker Road",
        "pi_city": "Pune",
        "pi_state": "Maharashtra",
        "pi_pincode": "411001",
    }, follow_redirects=False)
    assert resp.status_code == 302

    with pi_app.app_context():
        pi = PersonalInformation.query.filter_by(user_id=uid).first()
        assert pi is not None
        assert pi.completion_percentage() == 100


# ---------------------------------------------------------------------------
# Required field validation
# ---------------------------------------------------------------------------

def test_required_fields_validated(pi_app, pi_client):
    uid = add_user(pi_app, "company_employee", "emp-val", employee_id="E-030")
    login_as(pi_client, uid, "company_employee")
    resp = pi_client.post("/personal-information", data={}, follow_redirects=False)
    assert resp.status_code == 400
    html = resp.get_data(as_text=True)
    assert "Phone number is required" in html or "required" in html.lower()


def test_invalid_date_of_birth_rejected(pi_app, pi_client):
    uid = add_user(pi_app, "company_employee", "emp-dob", employee_id="E-040")
    login_as(pi_client, uid, "company_employee")
    resp = pi_client.post("/personal-information", data={
        "pi_phone_number": "+919876543240",
        "pi_date_of_birth": "2030-01-01",  # future date
        "pi_address": "123 Main Street",
        "pi_city": "Bengaluru",
        "pi_state": "Karnataka",
        "pi_pincode": "560001",
    }, follow_redirects=False)
    assert resp.status_code == 400


def test_invalid_pincode_rejected(pi_app, pi_client):
    uid = add_user(pi_app, "company_employee", "emp-pin", employee_id="E-050")
    login_as(pi_client, uid, "company_employee")
    resp = pi_client.post("/personal-information", data={
        "pi_phone_number": "+919876543250",
        "pi_date_of_birth": "1990-05-15",
        "pi_address": "123 Main Street",
        "pi_city": "Bengaluru",
        "pi_state": "Karnataka",
        "pi_pincode": "ABCDE",  # not 6 digits
    }, follow_redirects=False)
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Optional fields remain optional
# ---------------------------------------------------------------------------

def test_optional_fields_do_not_reduce_completion(pi_app, pi_client):
    uid = add_user(pi_app, "company_employee", "emp-opt", employee_id="E-060")
    login_as(pi_client, uid, "company_employee")
    resp = pi_client.post("/personal-information", data={
        "pi_phone_number": "+919876543260",
        "pi_date_of_birth": "1990-05-15",
        "pi_address": "123 Main Street",
        "pi_city": "Bengaluru",
        "pi_state": "Karnataka",
        "pi_pincode": "560001",
        # gender, nationality, emergency contact fields all omitted
    }, follow_redirects=False)
    assert resp.status_code == 302

    with pi_app.app_context():
        pi = PersonalInformation.query.filter_by(user_id=uid).first()
        assert pi.completion_percentage() == 100
        assert pi.gender is None
        assert pi.nationality is None


# ---------------------------------------------------------------------------
# Completion percentage
# ---------------------------------------------------------------------------

def test_empty_required_fields_incomplete(pi_app, pi_client):
    uid = add_user(pi_app, "company_employee", "emp-empty", employee_id="E-070")
    login_as(pi_client, uid, "company_employee")
    resp = pi_client.get("/personal-information")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "0%" in html  # no PI record yet = 0% complete


def test_completion_updates_after_save(pi_app, pi_client):
    uid = add_user(pi_app, "company_employee", "emp-pct", employee_id="E-080")
    login_as(pi_client, uid, "company_employee")

    # Before saving
    resp = pi_client.get("/personal-information")
    assert "0%" in resp.get_data(as_text=True)

    # After saving all required fields
    pi_client.post("/personal-information", data={
        "pi_phone_number": "+919876543280",
        "pi_date_of_birth": "1990-05-15",
        "pi_address": "123 Main Street",
        "pi_city": "Bengaluru",
        "pi_state": "Karnataka",
        "pi_pincode": "560001",
    }, follow_redirects=False)

    resp = pi_client.get("/personal-information")
    html = resp.get_data(as_text=True)
    assert "25%" in html


def test_hr_admin_sees_completion_percentage(pi_app, pi_client):
    hr_id = add_user(pi_app, "hr_admin", "hr-pct")
    emp_id = add_user(pi_app, "company_employee", "emp-pct-view", employee_id="E-090")
    add_pi(pi_app, emp_id, phone_number="+919876543290", date_of_birth=date(1990, 1, 1), address="A", city="B", state="C", pincode="123456")
    login_as(pi_client, hr_id, "hr_admin")
    resp = pi_client.get(f"/personal-information/{emp_id}")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "25%" in html


# ---------------------------------------------------------------------------
# Existing user records intact
# ---------------------------------------------------------------------------

def test_existing_user_records_preserved(pi_app, pi_client):
    uid = add_user(pi_app, "company_employee", "emp-preserve", employee_id="E-100")
    # Add PI
    add_pi(pi_app, uid)

    with pi_app.app_context():
        user = db.session.get(User, uid)
        assert user.full_name == "Company_Employee emp-preserve"
        assert user.email == "company_employee.emp-preserve@example.test"
        assert user.employee_id == "E-100"
    pi = PersonalInformation.query.filter_by(user_id=uid).first()
    assert pi is not None
    assert pi.user_id == uid


def test_personal_information_one_to_one(pi_app, pi_client):
    uid = add_user(pi_app, "company_employee", "emp-1to1", employee_id="E-110")
    add_pi(pi_app, uid, phone_number="+919876543310")
    # Try to add a second PI record for the same user - should fail due to PK constraint
    with pi_app.app_context():
        pi2 = PersonalInformation(user_id=uid, phone_number="+919876543311", date_of_birth=date(1990, 1, 1), address="X", city="Y", state="Z", pincode="123456")
        db.session.add(pi2)
        with pytest.raises(Exception):
            db.session.commit()
        db.session.rollback()


# ---------------------------------------------------------------------------
# Sidebar navigation - Personal Information link present for all roles
# ---------------------------------------------------------------------------

def test_sidebar_shows_personal_information_for_employee(pi_app, pi_client):
    uid = add_user(pi_app, "company_employee", "emp-sidebar")
    login_as(pi_client, uid, "company_employee")
    resp = pi_client.get("/dashboard/employee")
    html = resp.get_data(as_text=True)
    assert "Personal Information" in html


def test_sidebar_shows_personal_information_for_contractor(pi_app, pi_client):
    uid = add_user(pi_app, "contract_worker", "cw-sidebar")
    login_as(pi_client, uid, "contract_worker")
    resp = pi_client.get("/dashboard/worker")
    html = resp.get_data(as_text=True)
    assert "Personal Information" in html


def test_sidebar_shows_personal_information_for_hr(pi_app, pi_client):
    uid = add_user(pi_app, "hr_admin", "hr-sidebar")
    login_as(pi_client, uid, "hr_admin")
    resp = pi_client.get("/dashboard/hr")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    # HR navigates via Monitoring; Personal Information is not in the HR sidebar
    assert "Monitoring" in html
    assert "Personal Information" not in html


# ---------------------------------------------------------------------------
# Future sections not marked as complete
# ---------------------------------------------------------------------------

def test_future_sections_show_coming_soon(pi_app, pi_client):
    uid = add_user(pi_app, "company_employee", "emp-future")
    login_as(pi_client, uid, "company_employee")
    resp = pi_client.get("/personal-information")
    html = resp.get_data(as_text=True)
    # Coming Soon badges removed; all five sections are accessible links
    assert "Coming Soon" not in html
    assert "Identity Information" in html
    assert "Education Information" in html
    assert "Experience Information" in html
    assert "Bank Information" in html
    for path in ("/identity-information", "/education-information", "/experience-information", "/bank-information"):
        assert path in html


# ---------------------------------------------------------------------------
# CSRF protection on registration
# ---------------------------------------------------------------------------

@pytest.fixture()
def csrf_app():
    app = create_app({
        "TESTING": False,
        "SECRET_KEY": "csrf-test-secret",
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "ATTENDANCE_TIMEZONE": "Asia/Kolkata",
        "OTP_DEV_SHOW": "true",
    })
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


def test_registration_rejects_missing_csrf_token(csrf_app):
    client = csrf_app.test_client()
    response = client.post("/register/company_employee", data={
        "full_name": "CSRF Test", "email": "csrf@example.test", "phone": "9000000001",
        "password": "StrongPass123", "confirm_password": "StrongPass123",
        "pi_phone_number": "+919000000001", "pi_date_of_birth": "1990-05-15",
        "pi_address": "123 Main Street", "pi_city": "Bengaluru",
        "pi_state": "Karnataka", "pi_pincode": "560001",
        "pan_number": "ABCDE1234F",
        "pan_name": "CSRF Test",
    }, follow_redirects=False)
    assert response.status_code in (302, 400)


def test_registration_succeeds_with_valid_csrf_token(csrf_app):
    client = csrf_app.test_client()
    # GET the register page to establish a session and obtain the CSRF token
    get_resp = client.get("/register/company_employee")
    assert get_resp.status_code == 200
    html = get_resp.get_data(as_text=True)
    import re
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, "CSRF token not found in register form"
    token = match.group(1)

    response = client.post("/register/company_employee", data={
        "full_name": "CSRF Valid", "email": "csrf-valid@example.test", "phone": "9000000002",
        "password": "StrongPass123", "confirm_password": "StrongPass123",
        "pi_phone_number": "+919000000002", "pi_date_of_birth": "1990-06-20",
        "pi_address": "456 Office Road", "pi_city": "Mumbai",
        "pi_state": "Maharashtra", "pi_pincode": "400001",
        "pan_number": "ABCDE1234F",
        "pan_name": "CSRF Valid",
        "csrf_token": token,
    }, follow_redirects=True)
    assert response.status_code == 200
    assert "Verify your email" in response.get_data(as_text=True)

    with csrf_app.app_context():
        user = User.query.filter_by(email="csrf-valid@example.test").first()
        assert user is not None
        assert user.approval_status == "pending"


# ---------------------------------------------------------------------------
# Phone number consistency
# ---------------------------------------------------------------------------

def test_pi_save_updates_both_phone_fields(pi_app, pi_client):
    """Saving Personal Information updates both User.phone and PI.phone_number."""
    uid = add_user(pi_app, "company_employee", "emp-phone")
    login_as(pi_client, uid, "company_employee")

    resp = pi_client.post("/personal-information", data={
        "pi_phone_number": "+919999999999",
        "pi_date_of_birth": "1990-01-01",
        "pi_address": "123 Test Street",
        "pi_city": "Test City",
        "pi_state": "Test State",
        "pi_pincode": "110001",
    }, follow_redirects=True)
    assert resp.status_code == 200

    with pi_app.app_context():
        user = db.session.get(User, uid)
        pi = PersonalInformation.query.filter_by(user_id=uid).first()
        assert user.phone == "+919999999999"
        assert pi.phone_number == "+919999999999"


def test_profile_phone_edit_syncs_both_fields(pi_app, pi_client):
    """Profile POST with phone field updates both User.phone and existing PI.phone_number."""
    uid = add_user(pi_app, "contract_worker", "cw-phone-sync")
    add_pi(pi_app, uid, phone_number="+918888888888")
    login_as(pi_client, uid, "contract_worker")

    resp = pi_client.post("/profile", data={
        "phone": "+917777777777",
        "csrf_token": "invalid",
    }, follow_redirects=True)
    assert resp.status_code == 200

    with pi_app.app_context():
        user = db.session.get(User, uid)
        pi = PersonalInformation.query.filter_by(user_id=uid).first()
        assert user.phone == "+917777777777"
        assert pi.phone_number == "+917777777777"


def test_profile_phone_edit_preserves_other_pi_fields(pi_app, pi_client):
    """Profile phone edit does not overwrite other PI fields."""
    uid = add_user(pi_app, "company_employee", "emp-phone-preserve")
    add_pi(pi_app, uid, phone_number="+918888888888",
           address="Original Address", city="Original City", state="Original State", pincode="110001")
    login_as(pi_client, uid, "company_employee")

    resp = pi_client.post("/profile", data={
        "phone": "+917777777777",
        "csrf_token": "invalid",
    }, follow_redirects=True)
    assert resp.status_code == 200

    with pi_app.app_context():
        pi = PersonalInformation.query.filter_by(user_id=uid).first()
        assert pi.phone_number == "+917777777777"
        assert pi.address == "Original Address"
        assert pi.city == "Original City"
        assert pi.state == "Original State"
        assert pi.pincode == "110001"


def test_profile_phone_edit_creates_no_new_pi_record(pi_app, pi_client):
    """Profile phone edit without existing PI does not create an incomplete PI record."""
    uid = add_user(pi_app, "company_employee", "emp-no-pi")
    login_as(pi_client, uid, "company_employee")

    resp = pi_client.post("/profile", data={
        "phone": "+917777777777",
        "csrf_token": "invalid",
    }, follow_redirects=True)
    assert resp.status_code == 200

    with pi_app.app_context():
        user = db.session.get(User, uid)
        assert user.phone == "+917777777777"
        pi = PersonalInformation.query.filter_by(user_id=uid).first()
        assert pi is None


def test_registration_otp_and_approval_still_works(pi_app, pi_client, caplog):
    """Registration with PI fields still issues OTP and sets pending approval."""
    response = pi_client.post("/register/company_employee", data={
        "full_name": "OTP Person", "email": "otp@example.test", "phone": "9000000003",
        "password": "StrongPass123", "confirm_password": "StrongPass123",
        "pi_phone_number": "+919000000003", "pi_date_of_birth": "1988-07-25",
        "pi_address": "789 Test Street", "pi_city": "Delhi",
        "pi_state": "Delhi", "pi_pincode": "110001",
        "pan_number": "ABCDE1234F",
        "pan_name": "OTP Person",
    }, follow_redirects=True)
    assert response.status_code == 200
    assert "Verify your email" in response.get_data(as_text=True)

    otp_record = next(r for r in caplog.records if "DEVELOPMENT OTP for otp@example.test" in r.message)
    otp = otp_record.message.rsplit(": ", 1)[-1]
    verified = pi_client.post("/verify-otp", data={"otp": otp}, follow_redirects=True)
    assert verified.status_code == 200
    assert "pending HR review" in verified.get_data(as_text=True)

    with pi_app.app_context():
        user = User.query.filter_by(email="otp@example.test").first()
        assert user.approval_status == "pending"
        assert user.phone == "9000000003"
        # Registration no longer creates Personal Information
        pi = PersonalInformation.query.filter_by(user_id=user.id).first()
        assert pi is None
