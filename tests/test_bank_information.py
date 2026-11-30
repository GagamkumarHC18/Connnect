"""Bank Information Phase 5 tests.

Covers model/relationship, AES-GCM encryption, masking, validation,
permissions, privacy (no plaintext at rest or in HTML), profile completion,
and migration idempotency.
"""

import base64
import io
import os
import re

import pytest

from app import create_app, upgrade_bank_schema
from extensions import db
from models import User, BankInformation
from modules.bank import (
    encrypt_account_number,
    decrypt_account_number,
    mask_account_number,
    BankConfigurationError,
)

TEST_BANK_KEY = base64.urlsafe_b64encode(b"0" * 32).decode("ascii")


@pytest.fixture()
def bank_app():
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "bank-test-secret",
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "ATTENDANCE_TIMEZONE": "Asia/Kolkata",
        "BANK_ENCRYPTION_KEY": TEST_BANK_KEY,
    })
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def bank_client(bank_app):
    return bank_app.test_client()


def add_user(app, role, suffix, employee_id=None):
    with app.app_context():
        user = User(
            full_name=f"{role.title()} {suffix}",
            email=f"{role}.{suffix}@example.test",
            role=role,
            is_email_verified=True,
            is_active=True,
            approval_status="approved",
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


def add_bank(app, user_id, **kwargs):
    with app.app_context():
        defaults = {
            "account_holder_name": "Jane Doe",
            "bank_name": "HDFC Bank",
            "account_number_last_four": "9012",
            "ifsc_code": "HDFC0001234",
            "branch_name": "Main",
            "account_type": "Savings",
        }
        defaults.update(kwargs)
        record = BankInformation(user_id=user_id, **defaults)
        record.account_number_encrypted = encrypt_account_number("123456789012", user_id, user_id)
        db.session.add(record)
        db.session.commit()
        return record


def valid_form(**overrides):
    data = {
        "account_holder_name": "Jane Doe",
        "bank_name": "HDFC Bank",
        "account_number": "123456789012",
        "confirm_account_number": "123456789012",
        "ifsc_code": "HDFC0001234",
        "branch_name": "Main",
        "account_type": "Savings",
    }
    data.update(overrides)
    return data


# ---------------------------------------------------------------------------
# Model & encryption
# ---------------------------------------------------------------------------

def test_bank_model_relationship(bank_app):
    with bank_app.app_context():
        uid = add_user(bank_app, "company_employee", "emp-bank-rel")
        add_bank(bank_app, uid)
        user = db.session.get(User, uid)
        assert user.bank_information is not None
        assert user.bank_information.bank_name == "HDFC Bank"


def test_bank_encryption_roundtrip(bank_app):
    with bank_app.app_context():
        token = encrypt_account_number("123456789012", 5, 5)
        assert decrypt_account_number(token, 5, 5) == "123456789012"


def test_bank_encryption_uses_unique_nonce(bank_app):
    with bank_app.app_context():
        a = encrypt_account_number("123456789012", 5, 5)
        b = encrypt_account_number("123456789012", 5, 5)
        assert a != b
        assert decrypt_account_number(a, 5, 5) == "123456789012"
        assert decrypt_account_number(b, 5, 5) == "123456789012"


def test_bank_ciphertext_hides_plaintext(bank_app):
    with bank_app.app_context():
        token = encrypt_account_number("123456789012", 5, 5)
        assert token.startswith("v1.")
        assert "123456789012" not in token


def test_bank_wrong_aad_rejected(bank_app):
    with bank_app.app_context():
        token = encrypt_account_number("123456789012", 5, 5)
        with pytest.raises(Exception):
            decrypt_account_number(token, 6, 5)


def test_bank_tampered_ciphertext_rejected(bank_app):
    with bank_app.app_context():
        token = encrypt_account_number("123456789012", 5, 5)
        tampered = token[:-2] + ("AA" if not token.endswith("AA") else "BB")
        with pytest.raises(Exception):
            decrypt_account_number(tampered, 5, 5)


def test_bank_missing_key_no_plaintext_fallback(bank_app, monkeypatch):
    with bank_app.app_context():
        monkeypatch.delenv("BANK_ENCRYPTION_KEY", raising=False)
        bank_app.config["BANK_ENCRYPTION_KEY"] = None
        with pytest.raises(BankConfigurationError):
            encrypt_account_number("123456789012", 5, 5)


# ---------------------------------------------------------------------------
# Masking
# ---------------------------------------------------------------------------

def test_mask_account_number():
    assert mask_account_number("123456789012") == "********9012"
    # Short numbers are fully masked (never reveal the whole value).
    assert mask_account_number("9012") == "****"


def test_full_account_number_not_in_html(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-html")
    login_as(bank_client, uid, "company_employee")
    bank_client.post("/bank-information", data=valid_form(), follow_redirects=True)
    resp = bank_client.get("/bank-information")
    html = resp.get_data(as_text=True)
    assert "123456789012" not in html
    assert "********9012" in html


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def test_create_bank_record(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-create")
    login_as(bank_client, uid, "company_employee")
    resp = bank_client.post("/bank-information", data=valid_form(), follow_redirects=True)
    assert resp.status_code == 200
    with bank_app.app_context():
        record = BankInformation.query.filter_by(user_id=uid).first()
        assert record is not None
        assert record.bank_name == "HDFC Bank"
        assert record.ifsc_code == "HDFC0001234"
        assert record.account_number_last_four == "9012"


def test_missing_holder_rejected(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-noh")
    login_as(bank_client, uid, "company_employee")
    resp = bank_client.post("/bank-information", data=valid_form(account_holder_name=""), follow_redirects=True)
    assert resp.status_code == 400
    assert "Account holder name is required" in resp.get_data(as_text=True)


def test_invalid_account_number_rejected(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-badnum")
    login_as(bank_client, uid, "company_employee")
    resp = bank_client.post("/bank-information", data=valid_form(account_number="12ab", confirm_account_number="12ab"), follow_redirects=True)
    assert resp.status_code == 400


def test_account_confirmation_mismatch_rejected(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-mismatch")
    login_as(bank_client, uid, "company_employee")
    resp = bank_client.post("/bank-information", data=valid_form(confirm_account_number="999999999999"), follow_redirects=True)
    assert resp.status_code == 400
    assert "do not match" in resp.get_data(as_text=True)


def test_invalid_ifsc_rejected(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-badifsc")
    login_as(bank_client, uid, "company_employee")
    resp = bank_client.post("/bank-information", data=valid_form(ifsc_code="BAD"), follow_redirects=True)
    assert resp.status_code == 400
    assert "valid IFSC" in resp.get_data(as_text=True)


def test_ifsc_normalized_uppercase(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-ifsc")
    login_as(bank_client, uid, "company_employee")
    bank_client.post("/bank-information", data=valid_form(ifsc_code="hdfc0001234"), follow_redirects=True)
    with bank_app.app_context():
        record = BankInformation.query.filter_by(user_id=uid).first()
        assert record.ifsc_code == "HDFC0001234"


def test_optional_fields_allowed(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-opt")
    login_as(bank_client, uid, "company_employee")
    resp = bank_client.post("/bank-information", data=valid_form(branch_name="", account_type=""), follow_redirects=True)
    assert resp.status_code == 200
    with bank_app.app_context():
        record = BankInformation.query.filter_by(user_id=uid).first()
        assert record.branch_name is None
        assert record.account_type is None


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------

def test_contractor_can_access_own(bank_app, bank_client):
    uid = add_user(bank_app, "contract_worker", "cw-bank-own")
    login_as(bank_client, uid, "contract_worker")
    resp = bank_client.post("/bank-information", data=valid_form(), follow_redirects=True)
    assert resp.status_code == 200


def test_employee_cannot_view_another(bank_app, bank_client):
    owner = add_user(bank_app, "company_employee", "emp-bank-v1")
    other = add_user(bank_app, "company_employee", "emp-bank-v2")
    login_as(bank_client, other, "company_employee")
    resp = bank_client.get(f"/bank-information/{owner}")
    assert resp.status_code in (403, 404)


def test_hr_can_view_employee(bank_app, bank_client):
    emp = add_user(bank_app, "company_employee", "emp-bank-hr1")
    add_bank(bank_app, emp)
    hr = add_user(bank_app, "hr_admin", "hr-bank-1")
    login_as(bank_client, hr, "hr_admin")
    resp = bank_client.get(f"/bank-information/{emp}")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "HDFC Bank" in html
    assert "123456789012" not in html
    assert "********9012" in html


def test_hr_can_view_contractor(bank_app, bank_client):
    cw = add_user(bank_app, "contract_worker", "cw-bank-hr1")
    add_bank(bank_app, cw)
    hr = add_user(bank_app, "hr_admin", "hr-bank-2")
    login_as(bank_client, hr, "hr_admin")
    resp = bank_client.get(f"/bank-information/{cw}")
    assert resp.status_code == 200


def test_hr_cannot_view_other_hr(bank_app, bank_client):
    hr1 = add_user(bank_app, "hr_admin", "hr-bank-a")
    hr2 = add_user(bank_app, "hr_admin", "hr-bank-b")
    login_as(bank_client, hr1, "hr_admin")
    resp = bank_client.get(f"/bank-information/{hr2}")
    assert resp.status_code == 404


def test_unauthenticated_denied(bank_app, bank_client):
    assert bank_client.get("/bank-information").status_code == 302


def test_delete_is_post_only(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-delonly")
    login_as(bank_client, uid, "company_employee")
    assert bank_client.get("/bank-information/delete").status_code == 405


# ---------------------------------------------------------------------------
# Privacy
# ---------------------------------------------------------------------------

def test_no_plaintext_in_database(bank_app):
    with bank_app.app_context():
        uid = add_user(bank_app, "company_employee", "emp-bank-db")
        add_bank(bank_app, uid)
        record = BankInformation.query.filter_by(user_id=uid).first()
        assert "123456789012" not in record.account_number_encrypted
        assert record.account_number_encrypted.startswith("v1.")


# ---------------------------------------------------------------------------
# Profile completion
# ---------------------------------------------------------------------------

def test_bank_completion_not_started(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-c0")
    login_as(bank_client, uid, "company_employee")
    resp = bank_client.get("/bank-information")
    assert resp.status_code == 200
    with bank_app.app_context():
        assert BankInformation.query.filter_by(user_id=uid).first() is None


def test_bank_completion_in_progress(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-c1")
    add_bank(bank_app, uid, account_holder_name="")
    login_as(bank_client, uid, "company_employee")
    resp = bank_client.get("/bank-information")
    assert resp.status_code == 200
    with bank_app.app_context():
        record = BankInformation.query.filter_by(user_id=uid).first()
        assert record is not None
        assert record.is_complete() is False


def test_bank_completion_complete(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-c2")
    login_as(bank_client, uid, "company_employee")
    bank_client.post("/bank-information", data=valid_form(), follow_redirects=True)
    resp = bank_client.get("/bank-information")
    assert resp.status_code == 200
    with bank_app.app_context():
        record = BankInformation.query.filter_by(user_id=uid).first()
        assert record is not None
        assert record.is_complete() is True
        assert record.masked_account_number


def test_bank_optional_fields_do_not_block_completion(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-c3")
    login_as(bank_client, uid, "company_employee")
    bank_client.post("/bank-information", data=valid_form(branch_name="", account_type=""), follow_redirects=True)
    with bank_app.app_context():
        record = BankInformation.query.filter_by(user_id=uid).first()
        assert record.is_complete() is True
        assert record.document_filename is None


# ---------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------

def test_bank_document_upload_and_download(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-doc")
    login_as(bank_client, uid, "company_employee")
    resp = bank_client.post("/bank-information", data={
        **valid_form(),
        "bank_document": (io.BytesIO(b"%PDF-1.4 proof"), "proof.pdf"),
    }, follow_redirects=True)
    assert resp.status_code == 200
    with bank_app.app_context():
        record = BankInformation.query.filter_by(user_id=uid).first()
        assert record.document_filename is not None
        assert record.document_filename != "proof.pdf"
        assert re.fullmatch(r"[0-9a-f]{32}\.pdf", record.document_filename)
        assert "bank_documents" in record.document_path
        assert "static" not in record.document_path
        download = bank_client.get(f"/bank/document/{uid}")
        assert download.status_code == 200
        assert b"%PDF-1.4" in download.data
        download.close()
        path = record.document_path
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def test_bank_document_invalid_rejected(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-baddoc")
    login_as(bank_client, uid, "company_employee")
    resp = bank_client.post("/bank-information", data={
        **valid_form(),
        "bank_document": (io.BytesIO(b"not a pdf"), "fake.pdf"),
    }, follow_redirects=True)
    assert resp.status_code == 400
    assert "Invalid PDF" in resp.get_data(as_text=True)


def test_bank_document_oversized_rejected(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-big")
    login_as(bank_client, uid, "company_employee")
    big = b"%PDF" + b"0" * (5 * 1024 * 1024 + 1)
    resp = bank_client.post("/bank-information", data={
        **valid_form(),
        "bank_document": (io.BytesIO(big), "big.pdf"),
    }, follow_redirects=True)
    assert resp.status_code == 400


def test_bank_document_cross_user_denied(bank_app, bank_client):
    owner = add_user(bank_app, "company_employee", "emp-bank-do1")
    viewer = add_user(bank_app, "company_employee", "emp-bank-do2")
    with bank_app.app_context():
        rec = add_bank(bank_app, owner, document_filename="x.pdf", document_original_name="x.pdf",
                       document_content_type="application/pdf", document_size=10, document_path="/tmp/x.pdf")
    login_as(bank_client, viewer, "company_employee")
    assert bank_client.get(f"/bank/document/{owner}").status_code == 403


def test_bank_document_path_traversal_rejected(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-trav")
    add_bank(bank_app, uid, document_filename="../../secret.pdf", document_original_name="s.pdf",
             document_content_type="application/pdf", document_size=10, document_path="/tmp/s.pdf")
    login_as(bank_client, uid, "company_employee")
    assert bank_client.get(f"/bank/document/{uid}").status_code == 404


def test_bank_document_delete_safe(bank_app, bank_client):
    uid = add_user(bank_app, "company_employee", "emp-bank-deldoc")
    login_as(bank_client, uid, "company_employee")
    bank_client.post("/bank-information", data={
        **valid_form(),
        "bank_document": (io.BytesIO(b"%PDF-1.4 to delete"), "d.pdf"),
    }, follow_redirects=True)
    with bank_app.app_context():
        path = BankInformation.query.filter_by(user_id=uid).first().document_path
    resp = bank_client.post("/bank-information/delete", follow_redirects=True)
    assert resp.status_code == 200
    assert not os.path.exists(path)
    with bank_app.app_context():
        assert BankInformation.query.filter_by(user_id=uid).first() is None


# ---------------------------------------------------------------------------
# Migration idempotency
# ---------------------------------------------------------------------------

def test_bank_migration_idempotent(bank_app):
    with bank_app.app_context():
        upgrade_bank_schema(db.engine)
        upgrade_bank_schema(db.engine)
        from sqlalchemy import inspect
        assert "bank_information" in inspect(db.engine).get_table_names()
        assert "users" in inspect(db.engine).get_table_names()