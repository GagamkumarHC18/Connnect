"""Education Information Phase 3 tests.

Covers:
- Education model creation and fields.
- Multiple education records per user.
- Required field validation.
- Year of passing validation.
- Certificate upload validation (type, size, content).
- Certificate download (self authorized, cross-user rejected).
- HR access to another user's records.
- HR document download authorization.
- Education completion status.
- Route registration and HR-only enforcement.
"""

from datetime import date, datetime, timezone

import io
import pytest

from app import create_app
from extensions import db
from models import User, EducationInformation


@pytest.fixture()
def education_app():
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "education-test-secret",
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
def education_client(education_app):
    return education_app.test_client()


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


def add_education(app, user_id, **kwargs):
    with app.app_context():
        defaults = {
            "qualification": "Bachelor's",
            "course_or_degree": "Computer Science",
            "institution_name": "Test University",
            "university_or_board": "State Board",
            "year_of_passing": 2020,
            "grade_percentage_cgpa": "8.5 CGPA",
        }
        defaults.update(kwargs)
        record = EducationInformation(user_id=user_id, **defaults)
        db.session.add(record)
        db.session.commit()
        return record.id


# ---------------------------------------------------------------------------
# Model tests
# ---------------------------------------------------------------------------

def test_education_model_fields(education_app):
    with education_app.app_context():
        uid = add_user(education_app, "company_employee", "emp-edu-model")
        rid = add_education(education_app, uid)
        record = db.session.get(EducationInformation, rid)
        assert record.user_id == uid
        assert record.qualification == "Bachelor's"
        assert record.course_or_degree == "Computer Science"
        assert record.institution_name == "Test University"
        assert record.university_or_board == "State Board"
        assert record.year_of_passing == 2020
        assert record.grade_percentage_cgpa == "8.5 CGPA"
        assert record.is_complete() is True


def test_education_incomplete_without_required_fields(education_app):
    with education_app.app_context():
        uid = add_user(education_app, "company_employee", "emp-edu-incomplete")
        record = EducationInformation(
            user_id=uid,
            qualification="Bachelor's",
            course_or_degree=None,
            institution_name=None,
            university_or_board=None,
            year_of_passing=None,
            grade_percentage_cgpa=None,
        )
        db.session.add(record)
        db.session.commit()
        assert record.is_complete() is False


def test_multiple_education_records_per_user(education_app):
    with education_app.app_context():
        uid = add_user(education_app, "contract_worker", "cw-edu-multi")
        add_education(education_app, uid, qualification="Bachelor's", course_or_degree="CS", institution_name="Uni A", university_or_board="Board A", year_of_passing=2020, grade_percentage_cgpa="8.0")
        add_education(education_app, uid, qualification="Master's", course_or_degree="IT", institution_name="Uni B", university_or_board="Board B", year_of_passing=2022, grade_percentage_cgpa="9.0")
        records = EducationInformation.query.filter_by(user_id=uid).all()
        assert len(records) == 2


# ---------------------------------------------------------------------------
# Route registration and access
# ---------------------------------------------------------------------------

def test_education_blueprint_routes_registered(education_app):
    rules = [r.rule for r in education_app.url_map.iter_rules() if "education" in r.rule]
    assert "/education-information" in rules
    assert "/education-information/<int:user_id>" in rules


def test_education_page_requires_login(education_app, education_client):
    assert education_client.get("/education-information").status_code == 302


def test_education_hr_only_view(education_app, education_client):
    emp_id = add_user(education_app, "company_employee", "emp-edu-hr")
    login_as(education_client, emp_id, "company_employee")
    # Employee cannot view another user's education
    resp = education_client.get(f"/education-information/{emp_id + 999}")
    assert resp.status_code in (403, 404)


# ---------------------------------------------------------------------------
# Create education record
# ---------------------------------------------------------------------------

def test_create_education_record(education_app, education_client):
    uid = add_user(education_app, "company_employee", "emp-edu-create")
    login_as(education_client, uid, "company_employee")

    resp = education_client.post("/education-information", data={
        "qualification": "Bachelor's",
        "course_or_degree": "Computer Science",
        "institution_name": "Test University",
        "university_or_board": "State Board",
        "year_of_passing": "2020",
        "grade_percentage_cgpa": "8.5 CGPA",
    }, follow_redirects=True)
    assert resp.status_code == 200

    with education_app.app_context():
        records = EducationInformation.query.filter_by(user_id=uid).all()
        assert len(records) == 1
        assert records[0].qualification == "Bachelor's"


def test_create_education_record_missing_required(education_app, education_client):
    uid = add_user(education_app, "company_employee", "emp-edu-missing")
    login_as(education_client, uid, "company_employee")

    resp = education_client.post("/education-information", data={
        "qualification": "",
        "course_or_degree": "Computer Science",
        "institution_name": "Test University",
        "university_or_board": "State Board",
        "year_of_passing": "2020",
        "grade_percentage_cgpa": "8.5 CGPA",
    }, follow_redirects=True)
    assert resp.status_code == 400
    assert "Qualification is required" in resp.get_data(as_text=True)


def test_create_education_invalid_year(education_app, education_client):
    uid = add_user(education_app, "company_employee", "emp-edu-year")
    login_as(education_client, uid, "company_employee")

    future_year = datetime.now(timezone.utc).replace(tzinfo=None).year + 1
    resp = education_client.post("/education-information", data={
        "qualification": "Bachelor's",
        "course_or_degree": "Computer Science",
        "institution_name": "Test University",
        "university_or_board": "State Board",
        "year_of_passing": str(future_year),
        "grade_percentage_cgpa": "8.5 CGPA",
    }, follow_redirects=True)
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Certificate upload and download
# ---------------------------------------------------------------------------

def test_education_certificate_upload_and_download(education_app, education_client):
    uid = add_user(education_app, "company_employee", "emp-edu-cert")
    login_as(education_client, uid, "company_employee")

    # Upload certificate
    with open("tests/fixtures/edu_cert.pdf", "wb") as f:
        f.write(b"%PDF-1.4 fake certificate")

    with open("tests/fixtures/edu_cert.pdf", "rb") as f:
        resp = education_client.post("/education-information", data={
            "qualification": "Bachelor's",
            "course_or_degree": "Computer Science",
            "institution_name": "Test University",
            "university_or_board": "State Board",
            "year_of_passing": "2020",
            "grade_percentage_cgpa": "8.5 CGPA",
            "certificate_document": (f, "cert.pdf"),
        }, follow_redirects=True)
    assert resp.status_code == 200

    with education_app.app_context():
        record = EducationInformation.query.filter_by(user_id=uid).first()
        assert record is not None
        assert record.certificate_filename is not None
        assert record.certificate_original_name == "cert.pdf"

        # Download certificate
        download = education_client.get(f"/education/document/{uid}/{record.id}")
        assert download.status_code == 200
        assert b"%PDF-1.4" in download.data

    import os
    os.remove("tests/fixtures/edu_cert.pdf")


def test_education_certificate_invalid_type_rejected(education_app, education_client):
    uid = add_user(education_app, "company_employee", "emp-edu-badcert")
    login_as(education_client, uid, "company_employee")

    resp = education_client.post("/education-information", data={
        "qualification": "Bachelor's",
        "course_or_degree": "Computer Science",
        "institution_name": "Test University",
        "university_or_board": "State Board",
        "year_of_passing": "2020",
        "grade_percentage_cgpa": "8.5 CGPA",
        "certificate_document": (io.BytesIO(b"not a valid pdf"), "fake.pdf"),
    }, follow_redirects=True)
    assert resp.status_code == 400
    assert "Invalid PDF" in resp.get_data(as_text=True)


def test_education_certificate_cross_user_download_rejected(education_app, education_client):
    owner_uid = add_user(education_app, "company_employee", "emp-edu-owner")
    viewer_uid = add_user(education_app, "company_employee", "emp-edu-viewer")
    add_education(education_app, owner_uid, qualification="Bachelor's", course_or_degree="CS", institution_name="Uni", university_or_board="Board", year_of_passing=2020, grade_percentage_cgpa="8.0",
                  certificate_filename="cert.pdf", certificate_original_name="cert.pdf", certificate_content_type="application/pdf", certificate_size=100, certificate_path="/tmp/cert.pdf")
    login_as(education_client, viewer_uid, "company_employee")

    with education_app.app_context():
        record = EducationInformation.query.filter_by(user_id=owner_uid).first()

    resp = education_client.get(f"/education/document/{owner_uid}/{record.id}")
    assert resp.status_code == 403


def test_hr_can_view_employee_education(education_app, education_client):
    emp_uid = add_user(education_app, "company_employee", "emp-edu-hrview")
    add_education(education_app, emp_uid, qualification="Bachelor's", course_or_degree="CS", institution_name="Uni", university_or_board="Board", year_of_passing=2020, grade_percentage_cgpa="8.0")
    hr_uid = add_user(education_app, "hr_admin", "hr-edu-view")
    login_as(education_client, hr_uid, "hr_admin")

    resp = education_client.get(f"/education-information/{emp_uid}")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Bachelor" in html


def test_hr_can_download_employee_certificate(education_app, education_client):
    emp_uid = add_user(education_app, "company_employee", "emp-edu-hrdoc")
    add_education(education_app, emp_uid, qualification="Bachelor's", course_or_degree="CS", institution_name="Uni", university_or_board="Board", year_of_passing=2020, grade_percentage_cgpa="8.0",
                  certificate_filename="cert.pdf", certificate_original_name="cert.pdf", certificate_content_type="application/pdf", certificate_size=100, certificate_path="/tmp/cert.pdf")
    hr_uid = add_user(education_app, "hr_admin", "hr-edu-doc")
    login_as(education_client, hr_uid, "hr_admin")

    with education_app.app_context():
        record = EducationInformation.query.filter_by(user_id=emp_uid).first()

    resp = education_client.get(f"/education/document/{emp_uid}/{record.id}")
    # File doesn't actually exist, so 404 is expected
    # But HR authorization should pass (not 403)
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Education completion status
# ---------------------------------------------------------------------------

def test_education_complete_status(education_app, education_client):
    uid = add_user(education_app, "company_employee", "emp-edu-complete")
    login_as(education_client, uid, "company_employee")

    # No records yet - not complete
    resp = education_client.get("/education-information")
    assert resp.status_code == 200
    with education_app.app_context():
        assert EducationInformation.query.filter_by(user_id=uid).count() == 0

    # Add complete record
    education_client.post("/education-information", data={
        "qualification": "Bachelor's",
        "course_or_degree": "Computer Science",
        "institution_name": "Test University",
        "university_or_board": "State Board",
        "year_of_passing": "2020",
        "grade_percentage_cgpa": "8.5 CGPA",
    }, follow_redirects=True)

    resp = education_client.get("/education-information")
    assert resp.status_code == 200
    with education_app.app_context():
        record = EducationInformation.query.filter_by(user_id=uid).order_by(EducationInformation.created_at.desc()).first()
        assert record is not None
        assert record.is_complete() is True


# ---------------------------------------------------------------------------
# Edit and delete
# ---------------------------------------------------------------------------

def test_edit_education_record(education_app, education_client):
    uid = add_user(education_app, "company_employee", "emp-edu-edit")
    rid = add_education(education_app, uid, qualification="Bachelor's", course_or_degree="CS", institution_name="Uni", university_or_board="Board", year_of_passing=2020, grade_percentage_cgpa="8.0")
    login_as(education_client, uid, "company_employee")

    resp = education_client.post(f"/education-information/{rid}/edit", data={
        "qualification": "Master's",
        "course_or_degree": "Information Technology",
        "institution_name": "Updated University",
        "university_or_board": "Updated Board",
        "year_of_passing": "2022",
        "grade_percentage_cgpa": "9.0 CGPA",
    }, follow_redirects=True)
    assert resp.status_code == 200

    with education_app.app_context():
        record = db.session.get(EducationInformation, rid)
        assert record.qualification == "Master's"
        assert record.course_or_degree == "Information Technology"


def test_delete_education_record(education_app, education_client):
    uid = add_user(education_app, "company_employee", "emp-edu-delete")
    rid = add_education(education_app, uid, qualification="Bachelor's", course_or_degree="CS", institution_name="Uni", university_or_board="Board", year_of_passing=2020, grade_percentage_cgpa="8.0")
    login_as(education_client, uid, "company_employee")

    resp = education_client.post(f"/education-information/{rid}/delete", follow_redirects=True)
    assert resp.status_code == 200

    with education_app.app_context():
        record = db.session.get(EducationInformation, rid)
        assert record is None


def test_cannot_edit_another_user_education(education_app, education_client):
    owner_uid = add_user(education_app, "company_employee", "emp-edu-owner-edit")
    viewer_uid = add_user(education_app, "company_employee", "emp-edu-viewer-edit")
    rid = add_education(education_app, owner_uid, qualification="Bachelor's", course_or_degree="CS", institution_name="Uni", university_or_board="Board", year_of_passing=2020, grade_percentage_cgpa="8.0")
    login_as(education_client, viewer_uid, "company_employee")

    resp = education_client.post(f"/education-information/{rid}/edit", data={
        "qualification": "Hacked",
    }, follow_redirects=True)
    assert resp.status_code == 404
