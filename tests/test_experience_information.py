"""Experience Information Phase 4 tests.

Covers:
- Model creation, fields, relationships, date storage, currently-working behavior.
- Required field validation, employment type, date validations.
- Employee/contractor self access and cross-user denial.
- HR access to worker records and HR-to-HR denial.
- Experience letter upload/download security (type, size, randomized name,
  private storage, authorization, path traversal, safe replace/delete).
- Completion status behavior.
"""

import io
import os
import re
from datetime import date, datetime, timedelta, timezone

import pytest

from app import create_app
from extensions import db
from models import User, ExperienceInformation


@pytest.fixture()
def experience_app():
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "experience-test-secret",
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
def experience_client(experience_app):
    return experience_app.test_client()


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


def add_experience(app, user_id, **kwargs):
    with app.app_context():
        defaults = {
            "company_name": "Acme Corp",
            "designation": "Engineer",
            "employment_type": "Full-time",
            "start_date": date(2018, 1, 15),
            "end_date": date(2020, 6, 30),
            "currently_working": False,
            "job_responsibilities": "Built things.",
        }
        defaults.update(kwargs)
        record = ExperienceInformation(user_id=user_id, **defaults)
        db.session.add(record)
        db.session.commit()
        return record.id


def valid_form(**overrides):
    data = {
        "company_name": "Acme Corp",
        "designation": "Engineer",
        "employment_type": "Full-time",
        "start_date": "2018-01-15",
        "end_date": "2020-06-30",
        "currently_working": "no",
        "job_responsibilities": "Built things.",
        "reason_for_leaving": "Relocated",
    }
    data.update(overrides)
    return data


# ---------------------------------------------------------------------------
# Model tests
# ---------------------------------------------------------------------------

def test_experience_model_fields(experience_app):
    with experience_app.app_context():
        uid = add_user(experience_app, "company_employee", "emp-exp-model")
        rid = add_experience(experience_app, uid)
        record = db.session.get(ExperienceInformation, rid)
        assert record.user_id == uid
        assert record.company_name == "Acme Corp"
        assert record.designation == "Engineer"
        assert record.employment_type == "Full-time"
        assert record.start_date == date(2018, 1, 15)
        assert record.end_date == date(2020, 6, 30)
        assert record.currently_working is False
        assert record.job_responsibilities == "Built things."
        assert record.is_complete() is True


def test_experience_relationship_with_user(experience_app):
    with experience_app.app_context():
        uid = add_user(experience_app, "contract_worker", "cw-exp-rel")
        add_experience(experience_app, uid)
        add_experience(experience_app, uid, company_name="Beta LLC")
        user = db.session.get(User, uid)
        assert len(user.experience_records) == 2


def test_multiple_experience_records_per_user(experience_app):
    with experience_app.app_context():
        uid = add_user(experience_app, "company_employee", "emp-exp-multi")
        add_experience(experience_app, uid, company_name="First")
        add_experience(experience_app, uid, company_name="Second")
        add_experience(experience_app, uid, company_name="Third")
        records = ExperienceInformation.query.filter_by(user_id=uid).all()
        assert len(records) == 3


def test_currently_working_behavior(experience_app):
    with experience_app.app_context():
        uid = add_user(experience_app, "company_employee", "emp-exp-cw")
        rid = add_experience(experience_app, uid, currently_working=True, end_date=None)
        record = db.session.get(ExperienceInformation, rid)
        assert record.currently_working is True
        assert record.end_date is None
        assert record.is_complete() is True


def test_experience_incomplete_without_required_fields(experience_app):
    with experience_app.app_context():
        uid = add_user(experience_app, "company_employee", "emp-exp-inc")
        record = ExperienceInformation(
            user_id=uid,
            company_name="Acme Corp",
            designation="Engineer",
            employment_type="Full-time",
            start_date=date(2018, 1, 15),
            end_date=date(2020, 6, 30),
            currently_working=False,
            job_responsibilities="",
        )
        db.session.add(record)
        db.session.commit()
        assert record.is_complete() is False


# ---------------------------------------------------------------------------
# Route registration and access
# ---------------------------------------------------------------------------

def test_experience_routes_registered(experience_app):
    rules = [r.rule for r in experience_app.url_map.iter_rules() if "experience" in r.rule]
    assert "/experience-information" in rules
    assert "/experience-information/<int:user_id>" in rules
    assert "/experience/document/<int:experience_id>" in rules


def test_experience_page_requires_login(experience_app, experience_client):
    assert experience_client.get("/experience-information").status_code == 302


# ---------------------------------------------------------------------------
# Create + validation
# ---------------------------------------------------------------------------

def test_create_experience_record(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-create")
    login_as(experience_client, uid, "company_employee")

    resp = experience_client.post("/experience-information", data=valid_form(), follow_redirects=True)
    assert resp.status_code == 200

    with experience_app.app_context():
        records = ExperienceInformation.query.filter_by(user_id=uid).all()
        assert len(records) == 1
        assert records[0].company_name == "Acme Corp"


def test_create_missing_company(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-nocompany")
    login_as(experience_client, uid, "company_employee")
    resp = experience_client.post("/experience-information", data=valid_form(company_name=""), follow_redirects=True)
    assert resp.status_code == 400
    assert "Company name is required" in resp.get_data(as_text=True)


def test_create_whitespace_company_rejected(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-ws")
    login_as(experience_client, uid, "company_employee")
    resp = experience_client.post("/experience-information", data=valid_form(company_name="   "), follow_redirects=True)
    assert resp.status_code == 400


def test_create_invalid_employment_type(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-type")
    login_as(experience_client, uid, "company_employee")
    resp = experience_client.post("/experience-information", data=valid_form(employment_type="Freelancer"), follow_redirects=True)
    assert resp.status_code == 400
    assert "valid employment type" in resp.get_data(as_text=True)


def test_create_future_start_date(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-fstart")
    login_as(experience_client, uid, "company_employee")
    future = (datetime.now(timezone.utc).date() + timedelta(days=5)).strftime("%Y-%m-%d")
    resp = experience_client.post("/experience-information", data=valid_form(start_date=future), follow_redirects=True)
    assert resp.status_code == 400
    assert "Start date cannot be in the future" in resp.get_data(as_text=True)


def test_create_future_end_date(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-fend")
    login_as(experience_client, uid, "company_employee")
    future = (datetime.now(timezone.utc).date() + timedelta(days=5)).strftime("%Y-%m-%d")
    resp = experience_client.post("/experience-information", data=valid_form(end_date=future), follow_redirects=True)
    assert resp.status_code == 400
    assert "End date cannot be in the future" in resp.get_data(as_text=True)


def test_create_end_before_start(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-ebs")
    login_as(experience_client, uid, "company_employee")
    resp = experience_client.post("/experience-information", data=valid_form(start_date="2022-01-01", end_date="2021-01-01"), follow_redirects=True)
    assert resp.status_code == 400
    assert "End date cannot be before start date" in resp.get_data(as_text=True)


def test_create_missing_end_for_previous(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-noend")
    login_as(experience_client, uid, "company_employee")
    resp = experience_client.post("/experience-information", data=valid_form(currently_working="no", end_date=""), follow_redirects=True)
    assert resp.status_code == 400
    assert "End date is required" in resp.get_data(as_text=True)


def test_create_currently_working_clears_end(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-cwclear")
    login_as(experience_client, uid, "company_employee")
    resp = experience_client.post("/experience-information", data=valid_form(currently_working="yes", end_date="2020-06-30", reason_for_leaving="Should clear"), follow_redirects=True)
    assert resp.status_code == 200
    with experience_app.app_context():
        record = ExperienceInformation.query.filter_by(user_id=uid).first()
        assert record.currently_working is True
        assert record.end_date is None
        assert record.reason_for_leaving is None


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------

def test_contractor_can_manage_own(experience_app, experience_client):
    uid = add_user(experience_app, "contract_worker", "cw-exp-own")
    login_as(experience_client, uid, "contract_worker")
    resp = experience_client.post("/experience-information", data=valid_form(), follow_redirects=True)
    assert resp.status_code == 200
    with experience_app.app_context():
        assert ExperienceInformation.query.filter_by(user_id=uid).count() == 1


def test_employee_cannot_view_another(experience_app, experience_client):
    owner = add_user(experience_app, "company_employee", "emp-exp-v1")
    other = add_user(experience_app, "company_employee", "emp-exp-v2")
    login_as(experience_client, other, "company_employee")
    resp = experience_client.get(f"/experience-information/{owner}")
    assert resp.status_code in (403, 404)


def test_contractor_cannot_view_another(experience_app, experience_client):
    owner = add_user(experience_app, "contract_worker", "cw-exp-v1")
    other = add_user(experience_app, "contract_worker", "cw-exp-v2")
    login_as(experience_client, other, "contract_worker")
    resp = experience_client.get(f"/experience-information/{owner}")
    assert resp.status_code in (403, 404)


def test_employee_cannot_edit_another(experience_app, experience_client):
    owner = add_user(experience_app, "company_employee", "emp-exp-e1")
    other = add_user(experience_app, "company_employee", "emp-exp-e2")
    rid = add_experience(experience_app, owner)
    login_as(experience_client, other, "company_employee")
    resp = experience_client.post(f"/experience-information/{rid}/edit", data=valid_form(company_name="Hacked"), follow_redirects=True)
    assert resp.status_code == 404


def test_contractor_cannot_delete_another(experience_app, experience_client):
    owner = add_user(experience_app, "contract_worker", "cw-exp-d1")
    other = add_user(experience_app, "contract_worker", "cw-exp-d2")
    rid = add_experience(experience_app, owner)
    login_as(experience_client, other, "contract_worker")
    resp = experience_client.post(f"/experience-information/{rid}/delete", follow_redirects=True)
    assert resp.status_code == 404
    with experience_app.app_context():
        assert db.session.get(ExperienceInformation, rid) is not None


def test_hr_can_view_employee(experience_app, experience_client):
    emp = add_user(experience_app, "company_employee", "emp-exp-hr1")
    add_experience(experience_app, emp, company_name="HRCo")
    hr = add_user(experience_app, "hr_admin", "hr-exp-1")
    login_as(experience_client, hr, "hr_admin")
    resp = experience_client.get(f"/experience-information/{emp}")
    assert resp.status_code == 200
    assert "HRCo" in resp.get_data(as_text=True)


def test_hr_can_view_contractor(experience_app, experience_client):
    cw = add_user(experience_app, "contract_worker", "cw-exp-hr1")
    add_experience(experience_app, cw, company_name="ContractCo")
    hr = add_user(experience_app, "hr_admin", "hr-exp-2")
    login_as(experience_client, hr, "hr_admin")
    resp = experience_client.get(f"/experience-information/{cw}")
    assert resp.status_code == 200
    assert "ContractCo" in resp.get_data(as_text=True)


def test_hr_cannot_view_other_hr(experience_app, experience_client):
    hr1 = add_user(experience_app, "hr_admin", "hr-exp-a")
    hr2 = add_user(experience_app, "hr_admin", "hr-exp-b")
    login_as(experience_client, hr1, "hr_admin")
    resp = experience_client.get(f"/experience-information/{hr2}")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Document security
# ---------------------------------------------------------------------------

def test_experience_document_upload_and_download(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-doc")
    login_as(experience_client, uid, "company_employee")

    resp = experience_client.post("/experience-information", data={
        **valid_form(),
        "experience_document": (io.BytesIO(b"%PDF-1.4 fake letter"), "letter.pdf"),
    }, follow_redirects=True)
    assert resp.status_code == 200

    with experience_app.app_context():
        record = ExperienceInformation.query.filter_by(user_id=uid).first()
        assert record.document_filename is not None
        assert record.document_original_name == "letter.pdf"
        assert record.document_filename != "letter.pdf"
        assert re.fullmatch(r"[0-9a-f]{32}\.pdf", record.document_filename)
        assert "experience_documents" in record.document_path
        assert "static" not in record.document_path

        download = experience_client.get(f"/experience/document/{record.id}")
        assert download.status_code == 200
        assert b"%PDF-1.4" in download.data


def test_experience_document_jpeg_and_png(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-img")
    login_as(experience_client, uid, "company_employee")

    resp = experience_client.post("/experience-information", data={
        **valid_form(),
        "experience_document": (io.BytesIO(b"\xff\xd8\xff\xe0 fake jpeg"), "photo.jpg"),
    }, follow_redirects=True)
    assert resp.status_code == 200

    resp2 = experience_client.post("/experience-information", data={
        **valid_form(company_name="Second Co"),
        "experience_document": (io.BytesIO(b"\x89PNG\r\n\x1a\n fake png"), "scan.png"),
    }, follow_redirects=True)
    assert resp2.status_code == 200

    with experience_app.app_context():
        records = ExperienceInformation.query.filter_by(user_id=uid).all()
        types = sorted(r.document_content_type for r in records)
        assert types == ["image/jpeg", "image/png"]


def test_experience_document_invalid_content_rejected(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-bad")
    login_as(experience_client, uid, "company_employee")
    resp = experience_client.post("/experience-information", data={
        **valid_form(),
        "experience_document": (io.BytesIO(b"not a real pdf"), "fake.pdf"),
    }, follow_redirects=True)
    assert resp.status_code == 400
    assert "Invalid PDF" in resp.get_data(as_text=True)


def test_experience_document_oversized_rejected(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-big")
    login_as(experience_client, uid, "company_employee")
    big = b"%PDF" + b"0" * (5 * 1024 * 1024 + 1)
    resp = experience_client.post("/experience-information", data={
        **valid_form(),
        "experience_document": (io.BytesIO(big), "big.pdf"),
    }, follow_redirects=True)
    assert resp.status_code == 400
    assert "5 MB" in resp.get_data(as_text=True)


def test_experience_document_cross_user_download_rejected(experience_app, experience_client):
    owner = add_user(experience_app, "company_employee", "emp-exp-do1")
    viewer = add_user(experience_app, "company_employee", "emp-exp-do2")
    rid = add_experience(experience_app, owner, document_filename="x.pdf", document_original_name="x.pdf",
                         document_content_type="application/pdf", document_size=10, document_path="/tmp/x.pdf")
    login_as(experience_client, viewer, "company_employee")
    resp = experience_client.get(f"/experience/document/{rid}")
    assert resp.status_code == 404


def test_experience_document_path_traversal_rejected(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-trav")
    rid = add_experience(experience_app, uid, document_filename="../../secret.pdf",
                         document_original_name="secret.pdf", document_content_type="application/pdf",
                         document_size=10, document_path="/tmp/secret.pdf")
    login_as(experience_client, uid, "company_employee")
    resp = experience_client.get(f"/experience/document/{rid}")
    assert resp.status_code == 404


def test_experience_document_replacement_is_safe(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-rep")
    login_as(experience_client, uid, "company_employee")

    experience_client.post("/experience-information", data={
        **valid_form(),
        "experience_document": (io.BytesIO(b"%PDF-1.4 first"), "first.pdf"),
    }, follow_redirects=True)

    with experience_app.app_context():
        record = ExperienceInformation.query.filter_by(user_id=uid).first()
        rid = record.id
        old_name = record.document_filename
        old_path = record.document_path

    experience_client.post(f"/experience-information/{rid}/edit", data={
        **valid_form(company_name="Updated Co"),
        "experience_document": (io.BytesIO(b"%PDF-1.4 second"), "second.pdf"),
    }, follow_redirects=True)

    with experience_app.app_context():
        record = db.session.get(ExperienceInformation, rid)
        assert record.document_filename != old_name
        assert os.path.exists(record.document_path)
        assert not os.path.exists(old_path)
        # Cleanup
        if os.path.exists(record.document_path):
            os.remove(record.document_path)


def test_experience_document_delete_is_safe(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-del")
    login_as(experience_client, uid, "company_employee")

    experience_client.post("/experience-information", data={
        **valid_form(),
        "experience_document": (io.BytesIO(b"%PDF-1.4 to delete"), "del.pdf"),
    }, follow_redirects=True)

    with experience_app.app_context():
        record = ExperienceInformation.query.filter_by(user_id=uid).first()
        rid = record.id
        path = record.document_path

    resp = experience_client.post(f"/experience-information/{rid}/delete", follow_redirects=True)
    assert resp.status_code == 200
    assert not os.path.exists(path)
    with experience_app.app_context():
        assert db.session.get(ExperienceInformation, rid) is None


# ---------------------------------------------------------------------------
# Completion
# ---------------------------------------------------------------------------

def test_experience_completion_not_started(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-comp0")
    login_as(experience_client, uid, "company_employee")
    resp = experience_client.get("/experience-information")
    assert resp.status_code == 200
    with experience_app.app_context():
        assert ExperienceInformation.query.filter_by(user_id=uid).count() == 0


def test_experience_completion_completed(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-comp1")
    login_as(experience_client, uid, "company_employee")
    experience_client.post("/experience-information", data=valid_form(), follow_redirects=True)
    resp = experience_client.get("/experience-information")
    assert "Complete" in resp.get_data(as_text=True)


def test_experience_unsaved_form_does_not_count(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-comp2")
    login_as(experience_client, uid, "company_employee")
    # Submit invalid (missing company) - should not persist
    experience_client.post("/experience-information", data=valid_form(company_name=""), follow_redirects=True)
    with experience_app.app_context():
        assert ExperienceInformation.query.filter_by(user_id=uid).count() == 0
    resp = experience_client.get("/experience-information")
    assert resp.status_code == 200


def test_experience_invalid_record_does_not_count(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-comp3")
    # Persist an incomplete record directly (bypassing route validation)
    add_experience(experience_app, uid, end_date=None, currently_working=False)
    login_as(experience_client, uid, "company_employee")
    resp = experience_client.get("/experience-information")
    assert resp.status_code == 200
    with experience_app.app_context():
        record = ExperienceInformation.query.filter_by(user_id=uid).first()
        assert record is not None
        assert record.is_complete() is False


def test_experience_optional_document_does_not_affect_completion(experience_app, experience_client):
    uid = add_user(experience_app, "company_employee", "emp-exp-comp4")
    login_as(experience_client, uid, "company_employee")
    # Complete record without document
    experience_client.post("/experience-information", data=valid_form(), follow_redirects=True)
    with experience_app.app_context():
        record = ExperienceInformation.query.filter_by(user_id=uid).first()
        assert record.is_complete() is True
        assert record.document_filename is None