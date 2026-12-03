import base64
import logging
import os
import re
import secrets
import hashlib
import uuid
import cv2
import numpy as np
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

from flask import (
    Flask, render_template, render_template_string, redirect, url_for, request, flash,
    session, current_app, abort, has_app_context, g
)
from flask_wtf import CSRFProtect
from flask_wtf.csrf import CSRFError
from dotenv import load_dotenv
from sqlalchemy import inspect, text, or_
from werkzeug.security import check_password_hash
from werkzeug.utils import secure_filename

from extensions import db
from models import User
from modules.identity import (
    normalize_pan,
    is_valid_pan,
    pan_hash,
    mask_pan,
    encrypt_identity_field,
    decrypt_identity_field,
)
from modules.email import send_email

load_dotenv(Path(__file__).resolve().parent / ".env", override=True)

ROLE_LABELS = {
    "contract_worker": "Airport Employees",
    "company_employee": "Company Employee",
    "hr_admin": "HR Administrator",
}


def hash_otp(code, secret):
    return hashlib.sha256(f"{secret}:{code}".encode("utf-8")).hexdigest()


def is_valid_email(email):
    return bool(email) and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email or "") is not None


def password_policy_is_valid(password):
    return isinstance(password, str) and 10 <= len(password) <= 128


def get_runtime_environment_name():
    return (os.getenv("APP_ENV") or os.getenv("FLASK_ENV") or os.getenv("ENV") or "development").lower()


def get_database_uri():
    configured_url = os.getenv("DATABASE_URL")
    if configured_url and configured_url.strip():
        return configured_url.strip()

    sqlite_path = Path(__file__).resolve().parent / "connect_dev.db"
    return f"sqlite:///{sqlite_path}"


def is_production_environment():
    return get_runtime_environment_name() == "production"


def get_app_base_url():
    base_url = current_app.config.get("APP_BASE_URL")
    if base_url:
        return base_url.rstrip("/")
    return request.url_root.rstrip("/") if request else "http://localhost:5000"


def ensure_user_profile_columns():
    """Safely add profile metadata columns to the existing users table without deleting data."""
    inspector = inspect(db.engine)
    existing_columns = {column["name"] for column in inspector.get_columns("users")}
    column_statements = {
        "employee_id": "ALTER TABLE users ADD COLUMN employee_id VARCHAR(20) NULL",
        "job_title": "ALTER TABLE users ADD COLUMN job_title VARCHAR(120) NULL",
        "profile_photo": "ALTER TABLE users ADD COLUMN profile_photo VARCHAR(255) NULL",
    }

    for column_name, statement in column_statements.items():
        if column_name not in existing_columns:
            db.session.execute(text(statement))

    try:
        db.session.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_employee_id ON users (employee_id)"))
    except Exception:
        db.session.rollback()

    db.session.commit()

    # Existing Employee IDs are preserved. New IDs are supplied by HR/company records.


def ensure_user_monitoring_columns():
    """Add nullable monitoring metadata to the existing users table without deleting data."""
    inspector = inspect(db.engine)
    existing_columns = {column["name"] for column in inspector.get_columns("users")}
    if "last_login_at" not in existing_columns:
        db.session.execute(text("ALTER TABLE users ADD COLUMN last_login_at DATETIME NULL"))
    db.session.commit()


def ensure_default_hr_admin():
    """Give local development a working HR admin when the app is started fresh."""
    if is_production_environment():
        return

    if User.query.filter_by(role="hr_admin").first():
        return

    admin_email = (os.getenv("HR_ADMIN_EMAIL") or "hr@connect.local").strip().lower()
    admin_password = os.getenv("HR_ADMIN_PASSWORD") or "StrongPass123"
    admin_name = os.getenv("HR_ADMIN_NAME") or "HR Administrator"

    admin = User(
        full_name=admin_name,
        email=admin_email,
        role="hr_admin",
        is_email_verified=True,
        is_active=True,
    )
    admin.set_password(admin_password)
    db.session.add(admin)
    db.session.commit()
    current_app.logger.warning(
        "Created default HR admin account for local development: %s. Update HR_ADMIN_EMAIL/HR_ADMIN_PASSWORD in .env to override.",
        admin_email,
    )


def upgrade_personal_info_schema(engine):
    """Additive migration: create the personal_information table if missing.

    Follows the existing versioned migration convention used by the
    attendance, auth, workforce and reports modules.
    """
    from sqlalchemy import Column, MetaData, String, Table, insert, inspect, select
    from models import PersonalInformation

    metadata = MetaData()
    versions = Table(
        "connect_personal_info_migrations", metadata,
        Column("version", String(100), primary_key=True),
    )
    versions.create(engine, checkfirst=True)

    MIGRATIONS = ("0001_personal_information",)

    with engine.begin() as connection:
        applied = set(connection.execute(select(versions.c.version)).scalars())
        for version in MIGRATIONS:
            if version in applied:
                continue
            PersonalInformation.__table__.create(connection, checkfirst=True)
            connection.execute(insert(versions).values(version=version))


def upgrade_identity_schema(engine):
    """Additive migration: create the identity_information table if missing.

    Follows the existing versioned migration convention. Existing tables
    and records are never modified.
    """
    from sqlalchemy import Column, MetaData, String, Table, insert, inspect, select
    from models import IdentityInformation

    metadata = MetaData()
    versions = Table(
        "connect_identity_migrations", metadata,
        Column("version", String(100), primary_key=True),
    )
    versions.create(engine, checkfirst=True)

    MIGRATIONS = ("0001_identity_information",)

    with engine.begin() as connection:
        applied = set(connection.execute(select(versions.c.version)).scalars())
        for version in MIGRATIONS:
            if version in applied:
                continue
            IdentityInformation.__table__.create(connection, checkfirst=True)
            connection.execute(insert(versions).values(version=version))


def upgrade_education_schema(engine):
    """Additive migration: create the education_information table if missing.

    Follows the existing versioned migration convention. Existing tables
    and records are never modified.
    """
    from sqlalchemy import Column, MetaData, String, Table, insert, inspect, select
    from models import EducationInformation

    metadata = MetaData()
    versions = Table(
        "connect_education_migrations", metadata,
        Column("version", String(100), primary_key=True),
    )
    versions.create(engine, checkfirst=True)

    MIGRATIONS = ("0001_education_information",)

    with engine.begin() as connection:
        applied = set(connection.execute(select(versions.c.version)).scalars())
        for version in MIGRATIONS:
            if version in applied:
                continue
            EducationInformation.__table__.create(connection, checkfirst=True)
            connection.execute(insert(versions).values(version=version))


def upgrade_experience_schema(engine):
    """Additive migration: create the experience_information table if missing.

    Follows the existing versioned migration convention. Existing tables
    and records are never modified.
    """
    from sqlalchemy import Column, MetaData, String, Table, insert, select
    from models import ExperienceInformation

    metadata = MetaData()
    versions = Table(
        "connect_experience_migrations", metadata,
        Column("version", String(100), primary_key=True),
    )
    versions.create(engine, checkfirst=True)

    MIGRATIONS = ("0001_experience_information",)

    with engine.begin() as connection:
        applied = set(connection.execute(select(versions.c.version)).scalars())
        for version in MIGRATIONS:
            if version in applied:
                continue
            ExperienceInformation.__table__.create(connection, checkfirst=True)
            connection.execute(insert(versions).values(version=version))


def upgrade_bank_schema(engine):
    """Additive migration: create the bank_information table if missing.

    Follows the existing versioned migration convention. Existing tables
    and records are never modified.
    """
    from sqlalchemy import Column, MetaData, String, Table, insert, select
    from models import BankInformation

    metadata = MetaData()
    versions = Table(
        "connect_bank_migrations", metadata,
        Column("version", String(100), primary_key=True),
    )
    versions.create(engine, checkfirst=True)

    MIGRATIONS = ("0001_bank_information",)

    with engine.begin() as connection:
        applied = set(connection.execute(select(versions.c.version)).scalars())
        for version in MIGRATIONS:
            if version in applied:
                continue
            BankInformation.__table__.create(connection, checkfirst=True)
            connection.execute(insert(versions).values(version=version))


def compute_module_completion(user_id):
    """Module-wide Personal Information completion across all five sections.

    Counts each required field (24 total) that is present on a successfully
    saved record. For Education and Experience only the single most-complete
    saved record contributes (no inflation from extra records). Drafts,
    invalid, and unsaved data never count. Returns an integer percentage.
    """
    from models import (
        PersonalInformation, IdentityInformation, EducationInformation,
        ExperienceInformation, BankInformation,
    )

    total = 24
    satisfied = 0

    def present(value):
        return value is not None and str(value).strip() != ""

    with db.session.no_autoflush:
        pi = PersonalInformation.query.filter_by(user_id=user_id).first()
        if pi is not None:
            for field in ("phone_number", "date_of_birth", "address", "city", "state", "pincode"):
                if present(getattr(pi, field, None)):
                    satisfied += 1

        ii = IdentityInformation.query.filter_by(user_id=user_id).first()
        if ii is not None:
            if present(ii.pan_number_encrypted):
                satisfied += 1
            if present(ii.pan_name_encrypted):
                satisfied += 1

        edu_fields = ("qualification", "course_or_degree", "institution_name",
                      "university_or_board", "year_of_passing", "grade_percentage_cgpa")
        best_edu = 0
        for record in EducationInformation.query.filter_by(user_id=user_id).all():
            count = sum(1 for f in edu_fields if present(getattr(record, f, None)))
            if count > best_edu:
                best_edu = count
        satisfied += best_edu

        exp_fields = ("company_name", "designation", "employment_type",
                      "start_date", "job_responsibilities")
        best_exp = 0
        for record in ExperienceInformation.query.filter_by(user_id=user_id).all():
            count = sum(1 for f in exp_fields if present(getattr(record, f, None)))
            if record.currently_working or record.end_date is not None:
                count += 1
            if count > best_exp:
                best_exp = count
        satisfied += best_exp

        bank = BankInformation.query.filter_by(user_id=user_id).first()
        if bank is not None:
            for field in ("account_holder_name", "bank_name", "account_number_encrypted", "ifsc_code"):
                if present(getattr(bank, field, None)):
                    satisfied += 1

    return round(satisfied / total * 100)


def create_app(test_config=None):
    app = Flask(__name__)
    runtime_environment = get_runtime_environment_name()

    smtp_default_sender = os.getenv("SMTP_DEFAULT_SENDER") or os.getenv("SMTP_SENDER") or "noreply@connect.local"
    mail_sender_email = os.getenv("MAIL_SENDER_EMAIL") or smtp_default_sender

    app.config.update(
        SECRET_KEY=os.getenv("SECRET_KEY", "dev-only-change-this"),
        SQLALCHEMY_DATABASE_URI=get_database_uri(),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "false").lower() == "true",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        OTP_TTL_MINUTES=5,
        OTP_MAX_ATTEMPTS=5,
        OTP_DEV_SHOW=os.getenv("OTP_DEV_SHOW", "true").lower() == "true",
        ENV=runtime_environment,
        APP_BASE_URL=os.getenv("APP_BASE_URL") or "http://localhost:5000",
        SMTP_SERVER=os.getenv("SMTP_SERVER"),
        SMTP_PORT=int(os.getenv("SMTP_PORT", "587")) if os.getenv("SMTP_PORT") else 587,
        SMTP_USE_TLS=os.getenv("SMTP_USE_TLS", "true").lower() == "true",
        SMTP_USE_SSL=os.getenv("SMTP_USE_SSL", "false").lower() == "true",
        SMTP_USERNAME=os.getenv("SMTP_USERNAME"),
        SMTP_PASSWORD=os.getenv("SMTP_PASSWORD"),
        SMTP_DEFAULT_SENDER=smtp_default_sender,
        SMTP_SENDER=smtp_default_sender,
        MAIL_SENDER_EMAIL=mail_sender_email,
        MAIL_PROVIDER=os.getenv("MAIL_PROVIDER", "smtp"),
        MAIL_FROM_NAME=os.getenv("MAIL_FROM_NAME") or "CONNECT",
        MAIL_TIMEOUT_SECONDS=int(os.getenv("MAIL_TIMEOUT_SECONDS", "10")) if os.getenv("MAIL_TIMEOUT_SECONDS") else 10,
        OTP_RESEND_COOLDOWN_SECONDS=int(os.getenv("OTP_RESEND_COOLDOWN_SECONDS", "60")) if os.getenv("OTP_RESEND_COOLDOWN_SECONDS") else 60,
        OTP_RESEND_MAX_PER_HOUR=int(os.getenv("OTP_RESEND_MAX_PER_HOUR", "5")) if os.getenv("OTP_RESEND_MAX_PER_HOUR") else 5,
        PASSWORD_RESET_TTL_MINUTES=int(os.getenv("PASSWORD_RESET_TTL_MINUTES", "15")) if os.getenv("PASSWORD_RESET_TTL_MINUTES") else 15,
        PASSWORD_RESET_COOLDOWN_SECONDS=int(os.getenv("PASSWORD_RESET_COOLDOWN_SECONDS", "60")) if os.getenv("PASSWORD_RESET_COOLDOWN_SECONDS") else 60,
        ATTENDANCE_TIMEZONE=os.getenv("ATTENDANCE_TIMEZONE", "Asia/Kolkata"),
        ATTENDANCE_SHIFT_START=os.getenv("ATTENDANCE_SHIFT_START", "09:00"),
        ATTENDANCE_GRACE_MINUTES=int(os.getenv("ATTENDANCE_GRACE_MINUTES", "15")),
        ATTENDANCE_HALF_DAY_MINUTES=int(os.getenv("ATTENDANCE_HALF_DAY_MINUTES", "240")),
        ATTENDANCE_STANDARD_DAILY_HOURS="8",
        BIOMETRIC_ENCRYPTION_KEY=os.getenv("BIOMETRIC_ENCRYPTION_KEY"),
        BIOMETRIC_MAX_IMAGE_BYTES=4 * 1024 * 1024,
        FACE_MATCH_MIN_COSINE=float(os.getenv("FACE_MATCH_MIN_COSINE", "0.363")),
        PUNCH_DEVICE_CLOCK_SKEW_SECONDS=300,
        EMPLOYEE_ID_VALIDATION_MODE=os.getenv("EMPLOYEE_ID_VALIDATION_MODE", "manual"),
        EMPLOYEE_ID_VALIDATOR=None,
        SUPPORT_EMAIL=os.getenv("SUPPORT_EMAIL"),
    )

    app.logger.info("CONNECT runtime env: %s", app.config["ENV"])
    if test_config:
        app.config.update(test_config)

    app.config["UPLOAD_FOLDER"] = os.path.join(app.root_path, "static", "uploads", "profile_photos")
    app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024

    db.init_app(app)
    csrf = CSRFProtect()
    csrf.init_app(app)
    app.config["WTF_CSRF_ENABLED"] = not app.config.get("TESTING", False)

    with app.app_context():
        from modules.auth.models import LoginActivity, RegistrationApprovalEvent, UserNotification, UserPreference
        from modules.workforce.models import OvertimeReview, PayrollPolicy, PayrollRun, Payslip, SalaryStructure, ShiftAssignment, Timesheet, TimesheetLine, WorkShift, WorkforceAuditLog
        from modules.reports import HolidayCalendar
        from models import PersonalInformation, IdentityInformation
        db.create_all()
        ensure_user_monitoring_columns()
        ensure_user_profile_columns()
        upgrade_personal_info_schema(db.engine)
        from modules.attendance.migrations import upgrade_attendance_schema
        from modules.auth.migrations import upgrade_account_schema
        from modules.workforce.migrations import upgrade_workforce_schema
        upgrade_attendance_schema(db.engine)
        upgrade_account_schema(db.engine)
        upgrade_workforce_schema(db.engine)
        from modules.reports import upgrade_reports_schema
        upgrade_reports_schema(db.engine)
        from modules.identity import validate_identity_configured
        validate_identity_configured()
        from models import IdentityInformation
        from models import EducationInformation
        from app import upgrade_identity_schema
        upgrade_identity_schema(db.engine)
        from app import upgrade_education_schema
        upgrade_education_schema(db.engine)
        from models import ExperienceInformation
        from app import upgrade_experience_schema
        upgrade_experience_schema(db.engine)
        from models import BankInformation
        from app import upgrade_bank_schema
        upgrade_bank_schema(db.engine)
        from modules.bank import validate_bank_configured
        validate_bank_configured()
        ensure_default_hr_admin()

    from modules.attendance.routes import attendance_bp
    app.register_blueprint(attendance_bp)
    from modules.attendance.biometric_routes import biometric_bp, device_bp
    app.register_blueprint(biometric_bp)
    csrf.exempt(device_bp)
    app.register_blueprint(device_bp)
    from modules.settings.routes import settings_bp
    app.register_blueprint(settings_bp)
    from modules.workforce.routes import workforce_bp
    app.register_blueprint(workforce_bp)
    from modules.reports.routes import reports_bp
    app.register_blueprint(reports_bp)

    @app.errorhandler(CSRFError)
    def handle_csrf_error(error):
        flash("The form has expired or is invalid. Please try again.", "danger")
        return redirect(request.referrer or url_for("portal_selection"))

    @app.context_processor
    def inject_roles():
        return {"role_labels": ROLE_LABELS}

    def get_active_session_user():
        """Validate the logged-in user against the database."""
        user_id = session.get("user_id")

        if not user_id:
            return None

        user = db.session.get(User, user_id)

        if user is None:
            session.clear()
            g.invalid_session = True
            return None

        if not user.is_active or user.approval_status != "approved":
            session.clear()
            g.invalid_session = True
            return None

        if user.role != session.get("role"):
            session.clear()
            g.invalid_session = True
            return None

        return user


    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = get_active_session_user()

            if user is None:
                flash("Your session is invalid or your account is inactive.", "warning")
                return redirect(url_for("portal_selection"))

            return view(*args, **kwargs)

        return wrapped


    def role_required(*roles):
        def decorator(view):
            @wraps(view)
            def wrapped(*args, **kwargs):
                user = get_active_session_user()

                if user is None:
                    flash("Your session is invalid or your account is inactive.", "warning")
                    return redirect(url_for("portal_selection"))

                if user.role not in roles:
                    abort(403)

                return view(*args, **kwargs)

            return wrapped

        return decorator

    @app.get("/personal-information")
    @login_required
    def personal_information():
        """View own personal information."""
        user = get_active_session_user()
        if user is None:
            return redirect(url_for("portal_selection"))
        pi = PersonalInformation.query.filter_by(user_id=user.id).first()
        completion = compute_module_completion(user.id)
        education_complete = any(
            r.is_complete() for r in EducationInformation.query.filter_by(user_id=user.id).all()
        )
        experience_complete = any(
            r.is_complete() for r in ExperienceInformation.query.filter_by(user_id=user.id).all()
        )
        bank_record = BankInformation.query.filter_by(user_id=user.id).first()
        bank_complete = bool(bank_record and bank_record.is_complete())
        return render_template(
            "personal_information.html",
            user=user,
            pi=pi,
            completion=completion,
            education_complete=education_complete,
            experience_complete=experience_complete,
            bank_complete=bank_complete,
            role_label=ROLE_LABELS.get(user.role, user.role),
        )

    @app.get("/personal-information/<int:user_id>")
    @login_required
    @role_required("hr_admin")
    def personal_information_by_id(user_id):
        """HR Admin: view another user's personal information."""
        target = db.session.get(User, user_id)
        if target is None or target.role not in ("company_employee", "contract_worker"):
            abort(404)
        pi = PersonalInformation.query.filter_by(user_id=user_id).first()
        completion = compute_module_completion(user_id)
        education_complete = any(
            r.is_complete() for r in EducationInformation.query.filter_by(user_id=user_id).all()
        )
        experience_complete = any(
            r.is_complete() for r in ExperienceInformation.query.filter_by(user_id=user_id).all()
        )
        bank_record = BankInformation.query.filter_by(user_id=user_id).first()
        bank_complete = bool(bank_record and bank_record.is_complete())
        return render_template(
            "personal_information.html",
            user=target,
            pi=pi,
            completion=completion,
            education_complete=education_complete,
            experience_complete=experience_complete,
            bank_complete=bank_complete,
            role_label=ROLE_LABELS.get(target.role, target.role),
            view_as_hr=True,
        )

    @app.post("/personal-information")
    @login_required
    def personal_information_save():
        """Save own personal information."""
        user = get_active_session_user()
        if user is None:
            return redirect(url_for("portal_selection"))

        pi = PersonalInformation.query.filter_by(user_id=user.id).first()
        if pi is None:
            pi = PersonalInformation(user_id=user.id)
            db.session.add(pi)

        errors = {}

        phone_number = (request.form.get("pi_phone_number") or "").strip()
        date_of_birth_str = (request.form.get("pi_date_of_birth") or "").strip()
        gender = (request.form.get("pi_gender") or "").strip() or None
        nationality = (request.form.get("pi_nationality") or "").strip() or None
        address = (request.form.get("pi_address") or "").strip()
        city = (request.form.get("pi_city") or "").strip()
        state = (request.form.get("pi_state") or "").strip()
        pincode = (request.form.get("pi_pincode") or "").strip()
        emergency_contact_name = (request.form.get("pi_emergency_contact_name") or "").strip() or None
        emergency_contact_phone = (request.form.get("pi_emergency_contact_phone") or "").strip() or None
        relationship = (request.form.get("pi_relationship") or "").strip() or None

        # Validate required fields
        if not phone_number:
            errors["phone_number"] = "Phone number is required."
        if not date_of_birth_str:
            errors["date_of_birth"] = "Date of birth is required."
        if not address:
            errors["address"] = "Address is required."
        if not city:
            errors["city"] = "City is required."
        if not state:
            errors["state"] = "State is required."
        if not pincode:
            errors["pincode"] = "PIN code is required."

        # Validate date of birth
        dob = None
        if date_of_birth_str:
            try:
                dob = datetime.strptime(date_of_birth_str, "%Y-%m-%d").date()
                today = datetime.now(timezone.utc).replace(tzinfo=None).date()
                if dob > today:
                    errors["date_of_birth"] = "Date of birth cannot be in the future."
            except ValueError:
                errors["date_of_birth"] = "Enter a valid date of birth (YYYY-MM-DD)."

        # Validate PIN code (6 digits for India)
        if pincode and not pincode.isdigit():
            errors["pincode"] = "PIN code must contain only digits."
        elif pincode and len(pincode) != 6:
            errors["pincode"] = "PIN code must be 6 digits."

        # Validate phone (digits only, optional + prefix)
        if phone_number:
            phone_digits = phone_number.replace("+", "").replace("-", "").replace(" ", "")
            if not phone_digits.isdigit():
                errors["phone_number"] = "Enter a valid phone number."
            elif len(phone_digits) < 10:
                errors["phone_number"] = "Phone number must be at least 10 digits."

        if errors:
            completion = compute_module_completion(user.id)
            return render_template(
                "personal_information.html",
                user=user,
                pi=pi,
                completion=completion,
                role_label=ROLE_LABELS.get(user.role, user.role),
                errors=errors,
                form_data=request.form,
            ), 400

        pi.phone_number = phone_number
        user.phone = phone_number
        pi.date_of_birth = dob
        pi.gender = gender
        pi.nationality = nationality
        pi.address = address
        pi.city = city
        pi.state = state
        pi.pincode = pincode
        pi.emergency_contact_name = emergency_contact_name
        pi.emergency_contact_phone = emergency_contact_phone
        pi.relationship = relationship

        db.session.commit()
        flash("Your personal information has been saved.", "success")
        return redirect(url_for("personal_information"))

    # ---------------------------------------------------------------------------
    # Identity Information routes
    # ---------------------------------------------------------------------------

    def _identity_storage_dir():
        base = Path(__file__).resolve().parent / "instance" / "identity_documents"
        base.mkdir(parents=True, exist_ok=True)
        return base


    def _validate_identity_document(file_storage):
        """Validate uploaded identity document. Returns (content_type, size) or raises ValueError."""
        if file_storage is None or not file_storage.filename:
            raise ValueError("No document file provided.")

        filename = file_storage.filename
        extension = os.path.splitext(filename)[1].lower().lstrip(".")
        if extension not in {"pdf", "jpg", "jpeg", "png"}:
            raise ValueError("Only PDF, JPG, JPEG, and PNG documents are allowed.")

        raw = file_storage.read(5 * 1024 * 1024 + 1)
        if len(raw) > 5 * 1024 * 1024:
            raise ValueError("Document must be 5 MB or smaller.")

        # Validate actual file content, not just extension
        if extension == "pdf":
            if not raw.startswith(b"%PDF"):
                raise ValueError("Invalid PDF document.")
            content_type = "application/pdf"
        elif extension in {"jpg", "jpeg"}:
            if not (raw.startswith(b"\xff\xd8\xff") or raw.startswith(b"\xff\xd8")):
                raise ValueError("Invalid JPEG image.")
            content_type = "image/jpeg"
        elif extension == "png":
            if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("Invalid PNG image.")
            content_type = "image/png"
        else:
            raise ValueError("Unsupported document type.")

        return content_type, len(raw), raw


    def _safe_document_path(filename):
        """Resolve a document path and ensure it stays inside the private storage directory."""
        storage_dir = _identity_storage_dir()
        target = (storage_dir / filename).resolve()
        if not str(target).startswith(str(storage_dir.resolve()) + os.sep) and str(target) != str(storage_dir.resolve()):
            raise ValueError("Invalid document path.")
        return target


    @app.get("/identity-information")
    @login_required
    def identity_information():
        """View own identity information (masked PAN for non-HR)."""
        user = get_active_session_user()
        if user is None:
            return redirect(url_for("portal_selection"))

        ii = IdentityInformation.query.filter_by(user_id=user.id).first()
        return render_template(
            "identity_information.html",
            user=user,
            ii=ii,
            role_label=ROLE_LABELS.get(user.role, user.role),
            view_as_hr=False,
        )


    @app.get("/identity-information/<int:user_id>")
    @login_required
    @role_required("hr_admin")
    def identity_information_by_id(user_id):
        """HR Admin: view another user's complete identity information."""
        target = db.session.get(User, user_id)
        if target is None or target.role not in ("company_employee", "contract_worker"):
            abort(404)
        ii = IdentityInformation.query.filter_by(user_id=user_id).first()
        pan_number_decrypted = None
        pan_name_decrypted = None
        if ii and ii.pan_number_encrypted:
            pan_number_decrypted = decrypt_identity_field(ii.pan_number_encrypted)
        if ii and ii.pan_name_encrypted:
            pan_name_decrypted = decrypt_identity_field(ii.pan_name_encrypted)
        return render_template(
            "identity_information.html",
            user=target,
            ii=ii,
            role_label=ROLE_LABELS.get(target.role, target.role),
            view_as_hr=True,
            pan_number_decrypted=pan_number_decrypted,
            pan_name_decrypted=pan_name_decrypted,
        )


    @app.post("/identity-information")
    @login_required
    def identity_information_save():
        """Save own identity information (PAN number, PAN name, document)."""
        user = get_active_session_user()
        if user is None:
            return redirect(url_for("portal_selection"))

        pan_number = normalize_pan(request.form.get("pan_number") or "")
        pan_name = (request.form.get("pan_name") or "").strip()

        errors = {}

        if not pan_number:
            errors["pan_number"] = "PAN number is required."
        elif not is_valid_pan(pan_number):
            errors["pan_number"] = "Enter a valid PAN (format: ABCDE1234F)."

        if not pan_name:
            errors["pan_name"] = "PAN holder name is required."
        elif len(pan_name) > 120:
            errors["pan_name"] = "PAN holder name must be 120 characters or fewer."

        # Duplicate PAN detection using HMAC hash (no plaintext storage)
        if not errors and pan_number:
            existing = IdentityInformation.query.filter_by(pan_hash=pan_hash(pan_number)).first()
            if existing is not None and existing.user_id != user.id:
                errors["pan_number"] = "This PAN number is already registered to another account."

        # Document upload (optional)
        document_upload = request.files.get("identity_document")
        document_data = None
        if document_upload and document_upload.filename:
            try:
                content_type, size, raw = _validate_identity_document(document_upload)
                document_data = (content_type, size, raw)
            except ValueError as exc:
                errors["identity_document"] = str(exc)

        if errors:
            ii = IdentityInformation.query.filter_by(user_id=user.id).first()
            return render_template(
                "identity_information.html",
                user=user,
                ii=ii,
                role_label=ROLE_LABELS.get(user.role, user.role),
                view_as_hr=False,
                errors=errors,
                form_data=request.form,
            ), 400

        # Create or update identity record
        ii = IdentityInformation.query.filter_by(user_id=user.id).first()
        if ii is None:
            ii = IdentityInformation(user_id=user.id)
            db.session.add(ii)

        ii.pan_number_encrypted = encrypt_identity_field(pan_number)
        ii.pan_name_encrypted = encrypt_identity_field(pan_name)
        ii.pan_masked = mask_pan(pan_number)
        ii.pan_hash = pan_hash(pan_number)

        if document_data is not None:
            content_type, size, raw = document_data
            random_name = f"{uuid.uuid4().hex}.{os.path.splitext(document_upload.filename)[1].lower().lstrip('.')}"
            storage_dir = _identity_storage_dir()
            target_path = storage_dir / random_name
            with open(target_path, "wb") as f:
                f.write(raw)
            ii.document_filename = random_name
            ii.document_original_name = secure_filename(document_upload.filename)
            ii.document_content_type = content_type
            ii.document_size = size
            ii.document_path = str(target_path)

        db.session.commit()
        flash("Your identity information has been saved.", "success")
        return redirect(url_for("identity_information"))


    @app.get("/identity/document/<int:user_id>")
    @login_required
    def identity_document(user_id):
        """Download an identity document. Self or HR Admin only."""
        current_user = get_active_session_user()
        if current_user is None:
            return redirect(url_for("portal_selection"))

        target = db.session.get(User, user_id)
        if target is None or target.role not in ("company_employee", "contract_worker"):
            abort(404)

        # Authorization: self or HR Admin
        if current_user.id != user_id and current_user.role != "hr_admin":
            abort(403)

        ii = IdentityInformation.query.filter_by(user_id=user_id).first()
        if ii is None or not ii.document_path:
            abort(404)

        try:
            path = _safe_document_path(ii.document_filename)
        except ValueError:
            abort(404)

        if not path.exists():
            abort(404)

        from flask import send_file
        return send_file(
            path,
            mimetype=ii.document_content_type or "application/octet-stream",
            as_attachment=True,
            download_name=ii.document_original_name or "identity_document",
        )


    @app.post("/identity/document/<int:user_id>/delete")
    @login_required
    @role_required("hr_admin")
    def identity_document_delete(user_id):
        """HR Admin: delete an identity document."""
        target = db.session.get(User, user_id)
        if target is None or target.role not in ("company_employee", "contract_worker"):
            abort(404)

        ii = IdentityInformation.query.filter_by(user_id=user_id).first()
        if ii is None or not ii.document_path:
            abort(404)

        try:
            path = _safe_document_path(ii.document_filename)
        except ValueError:
            abort(404)

        if path.exists():
            path.unlink()

        ii.document_filename = None
        ii.document_original_name = None
        ii.document_content_type = None
        ii.document_size = None
        ii.document_path = None
        db.session.commit()
        flash("Identity document removed.", "success")
        return redirect(url_for("identity_information_by_id", user_id=user_id))


    # ---------------------------------------------------------------------------
    # Education Information routes
    # ---------------------------------------------------------------------------

    def _education_storage_dir():
        base = Path(__file__).resolve().parent / "instance" / "education_documents"
        base.mkdir(parents=True, exist_ok=True)
        return base


    def _validate_education_document(file_storage):
        """Validate uploaded education certificate. Returns (content_type, size) or raises ValueError."""
        if file_storage is None or not file_storage.filename:
            raise ValueError("No document file provided.")

        filename = file_storage.filename
        extension = os.path.splitext(filename)[1].lower().lstrip(".")
        if extension not in {"pdf", "jpg", "jpeg", "png"}:
            raise ValueError("Only PDF, JPG, JPEG, and PNG documents are allowed.")

        raw = file_storage.read(5 * 1024 * 1024 + 1)
        if len(raw) > 5 * 1024 * 1024:
            raise ValueError("Document must be 5 MB or smaller.")

        # Validate actual file content, not just extension
        if extension == "pdf":
            if not raw.startswith(b"%PDF"):
                raise ValueError("Invalid PDF document.")
            content_type = "application/pdf"
        elif extension in {"jpg", "jpeg"}:
            if not (raw.startswith(b"\xff\xd8\xff") or raw.startswith(b"\xff\xd8")):
                raise ValueError("Invalid JPEG image.")
            content_type = "image/jpeg"
        elif extension == "png":
            if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("Invalid PNG image.")
            content_type = "image/png"
        else:
            raise ValueError("Unsupported document type.")

        return content_type, len(raw), raw


    def _safe_education_path(filename):
        """Resolve a certificate path and ensure it stays inside the private storage directory."""
        storage_dir = _education_storage_dir()
        target = (storage_dir / filename).resolve()
        if not str(target).startswith(str(storage_dir.resolve()) + os.sep) and str(target) != str(storage_dir.resolve()):
            raise ValueError("Invalid document path.")
        return target


    @app.get("/education-information")
    @login_required
    def education_information():
        """View own education records."""
        user = get_active_session_user()
        if user is None:
            return redirect(url_for("portal_selection"))

        records = EducationInformation.query.filter_by(user_id=user.id).order_by(EducationInformation.created_at.desc()).all()
        complete = any(r.is_complete() for r in records)
        experience_complete = any(r.is_complete() for r in ExperienceInformation.query.filter_by(user_id=user.id).all())
        bank_record = BankInformation.query.filter_by(user_id=user.id).first()
        bank_complete = bool(bank_record and bank_record.is_complete())
        return render_template(
            "education_information.html",
            user=user,
            records=records,
            education_complete=complete,
            experience_complete=experience_complete,
            bank_complete=bank_complete,
            role_label=ROLE_LABELS.get(user.role, user.role),
            view_as_hr=False,
        )


    @app.get("/education-information/<int:user_id>")
    @login_required
    @role_required("hr_admin")
    def education_information_by_id(user_id):
        """HR Admin: view another user's education records."""
        target = db.session.get(User, user_id)
        if target is None or target.role not in ("company_employee", "contract_worker"):
            abort(404)
        records = EducationInformation.query.filter_by(user_id=user_id).order_by(EducationInformation.created_at.desc()).all()
        complete = any(r.is_complete() for r in records)
        experience_complete = any(r.is_complete() for r in ExperienceInformation.query.filter_by(user_id=user_id).all())
        bank_record = BankInformation.query.filter_by(user_id=user_id).first()
        bank_complete = bool(bank_record and bank_record.is_complete())
        return render_template(
            "education_information.html",
            user=target,
            records=records,
            education_complete=complete,
            experience_complete=experience_complete,
            bank_complete=bank_complete,
            role_label=ROLE_LABELS.get(target.role, target.role),
            view_as_hr=True,
        )


    @app.post("/education-information")
    @login_required
    def education_information_save():
        """Save own education record."""
        user = get_active_session_user()
        if user is None:
            return redirect(url_for("portal_selection"))

        qualification = (request.form.get("qualification") or "").strip()
        course_or_degree = (request.form.get("course_or_degree") or "").strip()
        institution_name = (request.form.get("institution_name") or "").strip()
        university_or_board = (request.form.get("university_or_board") or "").strip()
        specialization = (request.form.get("specialization") or "").strip() or None
        year_of_passing_str = (request.form.get("year_of_passing") or "").strip()
        grade_percentage_cgpa = (request.form.get("grade_percentage_cgpa") or "").strip()

        errors = {}

        if not qualification:
            errors["qualification"] = "Qualification is required."
        if not course_or_degree:
            errors["course_or_degree"] = "Course or degree is required."
        if not institution_name:
            errors["institution_name"] = "Institution name is required."
        if not university_or_board:
            errors["university_or_board"] = "University or board is required."

        year_of_passing = None
        if year_of_passing_str:
            try:
                year_of_passing = int(year_of_passing_str)
                if year_of_passing < 1900 or year_of_passing > datetime.now(timezone.utc).replace(tzinfo=None).year:
                    errors["year_of_passing"] = "Enter a valid year of passing."
            except ValueError:
                errors["year_of_passing"] = "Enter a valid year of passing."
        else:
            errors["year_of_passing"] = "Year of passing is required."

        if not grade_percentage_cgpa:
            errors["grade_percentage_cgpa"] = "Grade / percentage / CGPA is required."

        # Certificate upload (optional)
        certificate_upload = request.files.get("certificate_document")
        certificate_data = None
        if certificate_upload and certificate_upload.filename:
            try:
                content_type, size, raw = _validate_education_document(certificate_upload)
                certificate_data = (content_type, size, raw)
            except ValueError as exc:
                errors["certificate_document"] = str(exc)

        if errors:
            records = EducationInformation.query.filter_by(user_id=user.id).order_by(EducationInformation.created_at.desc()).all()
            return render_template(
                "education_information.html",
                user=user,
                records=records,
                education_complete=any(r.is_complete() for r in records),
                experience_complete=any(r.is_complete() for r in ExperienceInformation.query.filter_by(user_id=user.id).all()),
                bank_complete=bool(BankInformation.query.filter_by(user_id=user.id).first() and BankInformation.query.filter_by(user_id=user.id).first().is_complete()),
                role_label=ROLE_LABELS.get(user.role, user.role),
                view_as_hr=False,
                errors=errors,
                form_data=request.form,
            ), 400

        record = EducationInformation(
            user_id=user.id,
            qualification=qualification,
            course_or_degree=course_or_degree,
            institution_name=institution_name,
            university_or_board=university_or_board,
            specialization=specialization,
            year_of_passing=year_of_passing,
            grade_percentage_cgpa=grade_percentage_cgpa,
        )

        if certificate_data is not None:
            content_type, size, raw = certificate_data
            random_name = f"{uuid.uuid4().hex}.{os.path.splitext(certificate_upload.filename)[1].lower().lstrip('.')}"
            storage_dir = _education_storage_dir()
            target_path = storage_dir / random_name
            with open(target_path, "wb") as f:
                f.write(raw)
            record.certificate_filename = random_name
            record.certificate_original_name = secure_filename(certificate_upload.filename)
            record.certificate_content_type = content_type
            record.certificate_size = size
            record.certificate_path = str(target_path)

        db.session.add(record)
        db.session.commit()
        flash("Education record saved successfully.", "success")
        return redirect(url_for("education_information"))


    @app.post("/education-information/<int:record_id>/edit")
    @login_required
    def education_information_edit(record_id):
        """Edit own education record."""
        user = get_active_session_user()
        if user is None:
            return redirect(url_for("portal_selection"))

        record = db.session.get(EducationInformation, record_id)
        if record is None or record.user_id != user.id:
            abort(404)

        qualification = (request.form.get("qualification") or "").strip()
        course_or_degree = (request.form.get("course_or_degree") or "").strip()
        institution_name = (request.form.get("institution_name") or "").strip()
        university_or_board = (request.form.get("university_or_board") or "").strip()
        specialization = (request.form.get("specialization") or "").strip() or None
        year_of_passing_str = (request.form.get("year_of_passing") or "").strip()
        grade_percentage_cgpa = (request.form.get("grade_percentage_cgpa") or "").strip()

        errors = {}

        if not qualification:
            errors["qualification"] = "Qualification is required."
        if not course_or_degree:
            errors["course_or_degree"] = "Course or degree is required."
        if not institution_name:
            errors["institution_name"] = "Institution name is required."
        if not university_or_board:
            errors["university_or_board"] = "University or board is required."

        year_of_passing = None
        if year_of_passing_str:
            try:
                year_of_passing = int(year_of_passing_str)
                if year_of_passing < 1900 or year_of_passing > datetime.now(timezone.utc).replace(tzinfo=None).year:
                    errors["year_of_passing"] = "Enter a valid year of passing."
            except ValueError:
                errors["year_of_passing"] = "Enter a valid year of passing."
        else:
            errors["year_of_passing"] = "Year of passing is required."

        if not grade_percentage_cgpa:
            errors["grade_percentage_cgpa"] = "Grade / percentage / CGPA is required."

        certificate_upload = request.files.get("certificate_document")
        certificate_data = None
        if certificate_upload and certificate_upload.filename:
            try:
                content_type, size, raw = _validate_education_document(certificate_upload)
                certificate_data = (content_type, size, raw)
            except ValueError as exc:
                errors["certificate_document"] = str(exc)

        if errors:
            records = EducationInformation.query.filter_by(user_id=user.id).order_by(EducationInformation.created_at.desc()).all()
            return render_template(
                "education_information.html",
                user=user,
                records=records,
                education_complete=any(r.is_complete() for r in records),
                experience_complete=any(r.is_complete() for r in ExperienceInformation.query.filter_by(user_id=user.id).all()),
                bank_complete=bool(BankInformation.query.filter_by(user_id=user.id).first() and BankInformation.query.filter_by(user_id=user.id).first().is_complete()),
                role_label=ROLE_LABELS.get(user.role, user.role),
                view_as_hr=False,
                errors=errors,
                form_data=request.form,
                edit_id=record_id,
            ), 400

        record.qualification = qualification
        record.course_or_degree = course_or_degree
        record.institution_name = institution_name
        record.university_or_board = university_or_board
        record.specialization = specialization
        record.year_of_passing = year_of_passing
        record.grade_percentage_cgpa = grade_percentage_cgpa

        if certificate_data is not None:
            content_type, size, raw = certificate_data
            random_name = f"{uuid.uuid4().hex}.{os.path.splitext(certificate_upload.filename)[1].lower().lstrip('.')}"
            storage_dir = _education_storage_dir()
            target_path = storage_dir / random_name
            with open(target_path, "wb") as f:
                f.write(raw)
            record.certificate_filename = random_name
            record.certificate_original_name = secure_filename(certificate_upload.filename)
            record.certificate_content_type = content_type
            record.certificate_size = size
            record.certificate_path = str(target_path)

        db.session.commit()
        flash("Education record updated successfully.", "success")
        return redirect(url_for("education_information"))


    @app.post("/education-information/<int:record_id>/delete")
    @login_required
    def education_information_delete(record_id):
        """Delete own education record."""
        user = get_active_session_user()
        if user is None:
            return redirect(url_for("portal_selection"))

        record = db.session.get(EducationInformation, record_id)
        if record is None or record.user_id != user.id:
            abort(404)

        if record.certificate_path:
            try:
                path = _safe_education_path(record.certificate_filename)
                if path.exists():
                    path.unlink()
            except ValueError:
                pass

        db.session.delete(record)
        db.session.commit()
        flash("Education record deleted.", "success")
        return redirect(url_for("education_information"))


    @app.get("/education/document/<int:user_id>/<int:record_id>")
    @login_required
    def education_document(user_id, record_id):
        """Download an education certificate. Self or HR Admin only."""
        current_user = get_active_session_user()
        if current_user is None:
            return redirect(url_for("portal_selection"))

        target = db.session.get(User, user_id)
        if target is None or target.role not in ("company_employee", "contract_worker"):
            abort(404)

        # Authorization: self or HR Admin
        if current_user.id != user_id and current_user.role != "hr_admin":
            abort(403)

        record = db.session.get(EducationInformation, record_id)
        if record is None or record.user_id != user_id or not record.certificate_path:
            abort(404)

        try:
            path = _safe_education_path(record.certificate_filename)
        except ValueError:
            abort(404)

        if not path.exists():
            abort(404)

        from flask import send_file
        return send_file(
            path,
            mimetype=record.certificate_content_type or "application/octet-stream",
            as_attachment=True,
            download_name=record.certificate_original_name or "certificate",
        )


    # ---------------------------------------------------------------------------
    # Experience Information routes
    # ---------------------------------------------------------------------------

    EXPERIENCE_EMPLOYMENT_TYPES = (
        "Full-time", "Part-time", "Contract", "Internship", "Temporary", "Freelance",
    )

    def _experience_storage_dir():
        base = Path(__file__).resolve().parent / "instance" / "experience_documents"
        base.mkdir(parents=True, exist_ok=True)
        return base

    def _validate_experience_document(file_storage):
        """Validate uploaded experience letter. Returns (content_type, size, raw) or raises ValueError."""
        if file_storage is None or not file_storage.filename:
            raise ValueError("No document file provided.")

        filename = file_storage.filename
        extension = os.path.splitext(filename)[1].lower().lstrip(".")
        if extension not in {"pdf", "jpg", "jpeg", "png"}:
            raise ValueError("Only PDF, JPG, JPEG, and PNG documents are allowed.")

        raw = file_storage.read(5 * 1024 * 1024 + 1)
        if len(raw) > 5 * 1024 * 1024:
            raise ValueError("Document must be 5 MB or smaller.")

        # Validate actual file content, not just extension
        if extension == "pdf":
            if not raw.startswith(b"%PDF"):
                raise ValueError("Invalid PDF document.")
            content_type = "application/pdf"
        elif extension in {"jpg", "jpeg"}:
            if not (raw.startswith(b"\xff\xd8\xff") or raw.startswith(b"\xff\xd8")):
                raise ValueError("Invalid JPEG image.")
            content_type = "image/jpeg"
        elif extension == "png":
            if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("Invalid PNG image.")
            content_type = "image/png"
        else:
            raise ValueError("Unsupported document type.")

        return content_type, len(raw), raw

    def _safe_experience_path(filename):
        """Resolve an experience document path and ensure it stays inside the private storage directory."""
        storage_dir = _experience_storage_dir()
        target = (storage_dir / filename).resolve()
        if not str(target).startswith(str(storage_dir.resolve()) + os.sep) and str(target) != str(storage_dir.resolve()):
            raise ValueError("Invalid document path.")
        return target

    def _parse_experience_form():
        """Parse and validate the experience form. Returns (values, errors)."""
        company_name = (request.form.get("company_name") or "").strip()
        designation = (request.form.get("designation") or "").strip()
        employment_type = (request.form.get("employment_type") or "").strip()
        start_date_str = (request.form.get("start_date") or "").strip()
        end_date_str = (request.form.get("end_date") or "").strip()
        currently_working_str = (request.form.get("currently_working") or "").strip().lower()
        job_responsibilities = (request.form.get("job_responsibilities") or "").strip()
        reason_for_leaving = (request.form.get("reason_for_leaving") or "").strip() or None

        errors = {}
        today = datetime.now(timezone.utc).replace(tzinfo=None).date()

        if not company_name:
            errors["company_name"] = "Company name is required."
        elif len(company_name) > 200:
            errors["company_name"] = "Company name must be 200 characters or fewer."

        if not designation:
            errors["designation"] = "Designation is required."
        elif len(designation) > 150:
            errors["designation"] = "Designation must be 150 characters or fewer."

        if not employment_type:
            errors["employment_type"] = "Employment type is required."
        elif employment_type not in EXPERIENCE_EMPLOYMENT_TYPES:
            errors["employment_type"] = "Select a valid employment type."

        if currently_working_str not in ("yes", "no", "true", "false", "1", "0"):
            errors["currently_working"] = "Select whether you are currently working here."
            currently_working = False
        else:
            currently_working = currently_working_str in ("yes", "true", "1")

        start_date = None
        if not start_date_str:
            errors["start_date"] = "Start date is required."
        else:
            try:
                start_date = datetime.strptime(start_date_str, "%Y-%m-%d").date()
                if start_date > today:
                    errors["start_date"] = "Start date cannot be in the future."
            except ValueError:
                errors["start_date"] = "Enter a valid start date."

        end_date = None
        if currently_working:
            # End date and reason for leaving are cleared for current employment.
            end_date = None
            reason_for_leaving = None
        else:
            if not end_date_str:
                errors["end_date"] = "End date is required when not currently working."
            else:
                try:
                    end_date = datetime.strptime(end_date_str, "%Y-%m-%d").date()
                    if end_date > today:
                        errors["end_date"] = "End date cannot be in the future."
                    if start_date is not None and end_date < start_date:
                        errors["end_date"] = "End date cannot be before start date."
                except ValueError:
                    errors["end_date"] = "Enter a valid end date."

        if not job_responsibilities:
            errors["job_responsibilities"] = "Job responsibilities are required."
        elif len(job_responsibilities) > 4000:
            errors["job_responsibilities"] = "Job responsibilities must be 4000 characters or fewer."

        if reason_for_leaving is not None and len(reason_for_leaving) > 2000:
            errors["reason_for_leaving"] = "Reason for leaving must be 2000 characters or fewer."

        values = {
            "company_name": company_name,
            "designation": designation,
            "employment_type": employment_type,
            "start_date": start_date,
            "end_date": end_date,
            "currently_working": currently_working,
            "job_responsibilities": job_responsibilities,
            "reason_for_leaving": reason_for_leaving,
        }
        return values, errors

    def _experience_render(user, records, view_as_hr, errors=None, form_data=None, edit_id=None):
        bank_record = BankInformation.query.filter_by(user_id=user.id).first()
        bank_complete = bool(bank_record and bank_record.is_complete())
        return render_template(
            "experience_information.html",
            user=user,
            records=records,
            experience_complete=any(r.is_complete() for r in records),
            bank_complete=bank_complete,
            role_label=ROLE_LABELS.get(user.role, user.role),
            view_as_hr=view_as_hr,
            errors=errors,
            form_data=form_data,
            edit_id=edit_id,
            employment_types=EXPERIENCE_EMPLOYMENT_TYPES,
        )

    @app.get("/experience-information")
    @login_required
    def experience_information():
        """View own experience records."""
        user = get_active_session_user()
        if user is None:
            return redirect(url_for("portal_selection"))

        records = ExperienceInformation.query.filter_by(user_id=user.id).order_by(ExperienceInformation.created_at.desc()).all()
        return _experience_render(user, records, view_as_hr=False)

    @app.get("/experience-information/<int:user_id>")
    @login_required
    @role_required("hr_admin")
    def experience_information_by_id(user_id):
        """HR Admin: view another employee's or contractor's experience records."""
        target = db.session.get(User, user_id)
        if target is None or target.role not in ("company_employee", "contract_worker"):
            abort(404)
        records = ExperienceInformation.query.filter_by(user_id=user_id).order_by(ExperienceInformation.created_at.desc()).all()
        return _experience_render(target, records, view_as_hr=True)

    @app.post("/experience-information")
    @login_required
    def experience_information_save():
        """Save own experience record."""
        user = get_active_session_user()
        if user is None:
            return redirect(url_for("portal_selection"))

        values, errors = _parse_experience_form()

        document_upload = request.files.get("experience_document")
        document_data = None
        if document_upload and document_upload.filename:
            try:
                content_type, size, raw = _validate_experience_document(document_upload)
                document_data = (content_type, size, raw)
            except ValueError as exc:
                errors["experience_document"] = str(exc)

        if errors:
            records = ExperienceInformation.query.filter_by(user_id=user.id).order_by(ExperienceInformation.created_at.desc()).all()
            return _experience_render(user, records, view_as_hr=False, errors=errors, form_data=request.form), 400

        record = ExperienceInformation(user_id=user.id, **values)

        if document_data is not None:
            content_type, size, raw = document_data
            random_name = f"{uuid.uuid4().hex}.{os.path.splitext(document_upload.filename)[1].lower().lstrip('.')}"
            storage_dir = _experience_storage_dir()
            target_path = storage_dir / random_name
            with open(target_path, "wb") as f:
                f.write(raw)
            record.document_filename = random_name
            record.document_original_name = secure_filename(document_upload.filename)
            record.document_content_type = content_type
            record.document_size = size
            record.document_path = str(target_path)

        db.session.add(record)
        db.session.commit()
        flash("Experience record saved successfully.", "success")
        return redirect(url_for("experience_information"))

    @app.post("/experience-information/<int:experience_id>/edit")
    @login_required
    def experience_information_edit(experience_id):
        """Edit own experience record."""
        user = get_active_session_user()
        if user is None:
            return redirect(url_for("portal_selection"))

        record = db.session.get(ExperienceInformation, experience_id)
        if record is None or record.user_id != user.id:
            abort(404)

        values, errors = _parse_experience_form()

        document_upload = request.files.get("experience_document")
        document_data = None
        if document_upload and document_upload.filename:
            try:
                content_type, size, raw = _validate_experience_document(document_upload)
                document_data = (content_type, size, raw)
            except ValueError as exc:
                errors["experience_document"] = str(exc)

        if errors:
            records = ExperienceInformation.query.filter_by(user_id=user.id).order_by(ExperienceInformation.created_at.desc()).all()
            return _experience_render(user, records, view_as_hr=False, errors=errors, form_data=request.form, edit_id=experience_id), 400

        record.company_name = values["company_name"]
        record.designation = values["designation"]
        record.employment_type = values["employment_type"]
        record.start_date = values["start_date"]
        record.end_date = values["end_date"]
        record.currently_working = values["currently_working"]
        record.job_responsibilities = values["job_responsibilities"]
        record.reason_for_leaving = values["reason_for_leaving"]

        if document_data is not None:
            content_type, size, raw = document_data
            random_name = f"{uuid.uuid4().hex}.{os.path.splitext(document_upload.filename)[1].lower().lstrip('.')}"
            storage_dir = _experience_storage_dir()
            target_path = storage_dir / random_name
            with open(target_path, "wb") as f:
                f.write(raw)
            # Only remove the previous document after the new one is safely saved.
            old_path = record.document_path
            old_filename = record.document_filename
            record.document_filename = random_name
            record.document_original_name = secure_filename(document_upload.filename)
            record.document_content_type = content_type
            record.document_size = size
            record.document_path = str(target_path)
            if old_path and old_filename:
                try:
                    previous = _safe_experience_path(old_filename)
                    if previous.exists() and str(previous) != str(target_path):
                        previous.unlink()
                except ValueError:
                    pass

        db.session.commit()
        flash("Experience record updated successfully.", "success")
        return redirect(url_for("experience_information"))

    @app.post("/experience-information/<int:experience_id>/delete")
    @login_required
    def experience_information_delete(experience_id):
        """Delete own experience record."""
        user = get_active_session_user()
        if user is None:
            return redirect(url_for("portal_selection"))

        record = db.session.get(ExperienceInformation, experience_id)
        if record is None or record.user_id != user.id:
            abort(404)

        if record.document_path:
            try:
                path = _safe_experience_path(record.document_filename)
                if path.exists():
                    path.unlink()
            except ValueError:
                pass

        db.session.delete(record)
        db.session.commit()
        flash("Experience record deleted.", "success")
        return redirect(url_for("experience_information"))

    @app.get("/experience/document/<int:experience_id>")
    @login_required
    def experience_document(experience_id):
        """Download own experience letter."""
        current_user = get_active_session_user()
        if current_user is None:
            return redirect(url_for("portal_selection"))

        record = db.session.get(ExperienceInformation, experience_id)
        if record is None or record.user_id != current_user.id or not record.document_path:
            abort(404)

        try:
            path = _safe_experience_path(record.document_filename)
        except ValueError:
            abort(404)

        if not path.exists():
            abort(404)

        from flask import send_file
        return send_file(
            path,
            mimetype=record.document_content_type or "application/octet-stream",
            as_attachment=True,
            download_name=record.document_original_name or "experience-letter",
        )

    @app.get("/experience/document/<int:experience_id>/<int:user_id>")
    @login_required
    @role_required("hr_admin")
    def experience_document_by_id(experience_id, user_id):
        """HR Admin: download an authorized worker's experience letter."""
        target = db.session.get(User, user_id)
        if target is None or target.role not in ("company_employee", "contract_worker"):
            abort(404)

        record = db.session.get(ExperienceInformation, experience_id)
        if record is None or record.user_id != user_id or not record.document_path:
            abort(404)

        try:
            path = _safe_experience_path(record.document_filename)
        except ValueError:
            abort(404)

        if not path.exists():
            abort(404)

        from flask import send_file
        return send_file(
            path,
            mimetype=record.document_content_type or "application/octet-stream",
            as_attachment=True,
            download_name=record.document_original_name or "experience-letter",
        )


    # ---------------------------------------------------------------------------
    # Bank Information routes
    # ---------------------------------------------------------------------------

    from modules.bank import encrypt_account_number

    BANK_ACCOUNT_TYPES = ("Savings", "Current", "Other")
    BANK_IFSC_PATTERN = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")

    def _bank_storage_dir():
        base = Path(__file__).resolve().parent / "instance" / "bank_documents"
        base.mkdir(parents=True, exist_ok=True)
        return base

    def _validate_bank_document(file_storage):
        """Validate uploaded bank proof. Returns (content_type, size, raw) or raises ValueError."""
        if file_storage is None or not file_storage.filename:
            raise ValueError("No document file provided.")

        filename = file_storage.filename
        extension = os.path.splitext(filename)[1].lower().lstrip(".")
        if extension not in {"pdf", "jpg", "jpeg", "png"}:
            raise ValueError("Only PDF, JPG, JPEG, and PNG documents are allowed.")

        raw = file_storage.read(5 * 1024 * 1024 + 1)
        if len(raw) > 5 * 1024 * 1024:
            raise ValueError("Document must be 5 MB or smaller.")

        if extension == "pdf":
            if not raw.startswith(b"%PDF"):
                raise ValueError("Invalid PDF document.")
            content_type = "application/pdf"
        elif extension in {"jpg", "jpeg"}:
            if not (raw.startswith(b"\xff\xd8\xff") or raw.startswith(b"\xff\xd8")):
                raise ValueError("Invalid JPEG image.")
            content_type = "image/jpeg"
        elif extension == "png":
            if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("Invalid PNG image.")
            content_type = "image/png"
        else:
            raise ValueError("Unsupported document type.")

        return content_type, len(raw), raw

    def _safe_bank_path(filename):
        """Resolve a bank document path and ensure it stays inside the private storage directory."""
        storage_dir = _bank_storage_dir()
        target = (storage_dir / filename).resolve()
        if not str(target).startswith(str(storage_dir.resolve()) + os.sep) and str(target) != str(storage_dir.resolve()):
            raise ValueError("Invalid document path.")
        return target

    def _parse_bank_form():
        """Parse and validate the bank form. Returns (values, errors, account_number)."""
        account_holder_name = (request.form.get("account_holder_name") or "").strip()
        bank_name = (request.form.get("bank_name") or "").strip()
        account_number = (request.form.get("account_number") or "").replace(" ", "").strip()
        confirm_account_number = (request.form.get("confirm_account_number") or "").replace(" ", "").strip()
        ifsc_code = (request.form.get("ifsc_code") or "").strip().upper()
        branch_name = (request.form.get("branch_name") or "").strip() or None
        account_type = (request.form.get("account_type") or "").strip() or None

        errors = {}

        if not account_holder_name:
            errors["account_holder_name"] = "Account holder name is required."
        elif len(account_holder_name) > 200:
            errors["account_holder_name"] = "Account holder name must be 200 characters or fewer."

        if not bank_name:
            errors["bank_name"] = "Bank name is required."
        elif len(bank_name) > 200:
            errors["bank_name"] = "Bank name must be 200 characters or fewer."

        if not account_number:
            errors["account_number"] = "Account number is required."
        elif not account_number.isdigit() or not (6 <= len(account_number) <= 20):
            errors["account_number"] = "Enter a valid account number (6 to 20 digits)."

        if confirm_account_number != account_number:
            errors["confirm_account_number"] = "Account numbers do not match."

        if not ifsc_code:
            errors["ifsc_code"] = "IFSC code is required."
        elif not BANK_IFSC_PATTERN.match(ifsc_code):
            errors["ifsc_code"] = "Enter a valid IFSC code (for example, HDFC0001234)."

        if branch_name is not None and len(branch_name) > 200:
            errors["branch_name"] = "Branch name must be 200 characters or fewer."

        if account_type is not None and account_type not in BANK_ACCOUNT_TYPES:
            errors["account_type"] = "Select a valid account type."

        values = {
            "account_holder_name": account_holder_name,
            "bank_name": bank_name,
            "ifsc_code": ifsc_code,
            "branch_name": branch_name,
            "account_type": account_type,
        }
        return values, errors, account_number

    def _bank_render(user, record, view_as_hr, errors=None, form_data=None):
        return render_template(
            "bank_information.html",
            user=user,
            record=record,
            bank_complete=bool(record and record.is_complete()),
            role_label=ROLE_LABELS.get(user.role, user.role),
            view_as_hr=view_as_hr,
            errors=errors,
            form_data=form_data,
            account_types=BANK_ACCOUNT_TYPES,
        )

    @app.get("/bank-information")
    @login_required
    def bank_information():
        """View own bank information."""
        user = get_active_session_user()
        if user is None:
            return redirect(url_for("portal_selection"))
        record = BankInformation.query.filter_by(user_id=user.id).first()
        return _bank_render(user, record, view_as_hr=False)

    @app.get("/bank-information/<int:user_id>")
    @login_required
    @role_required("hr_admin")
    def bank_information_by_id(user_id):
        """HR Admin: view an employee's or contractor's bank information (masked)."""
        target = db.session.get(User, user_id)
        if target is None or target.role not in ("company_employee", "contract_worker"):
            abort(404)
        record = BankInformation.query.filter_by(user_id=user_id).first()
        return _bank_render(target, record, view_as_hr=True)

    @app.post("/bank-information")
    @login_required
    def bank_information_save():
        """Create or update own bank information."""
        user = get_active_session_user()
        if user is None:
            return redirect(url_for("portal_selection"))

        values, errors, account_number = _parse_bank_form()

        document_upload = request.files.get("bank_document")
        document_data = None
        if document_upload and document_upload.filename:
            try:
                content_type, size, raw = _validate_bank_document(document_upload)
                document_data = (content_type, size, raw)
            except ValueError as exc:
                errors["bank_document"] = str(exc)

        record = BankInformation.query.filter_by(user_id=user.id).first()

        if errors:
            return _bank_render(user, record, view_as_hr=False, errors=errors, form_data=request.form), 400

        if record is None:
            record = BankInformation(user_id=user.id)
            db.session.add(record)

        record.account_holder_name = values["account_holder_name"]
        record.bank_name = values["bank_name"]
        record.ifsc_code = values["ifsc_code"]
        record.branch_name = values["branch_name"]
        record.account_type = values["account_type"]
        record.account_number_last_four = account_number[-4:]
        # Encrypt with AAD bound to the owning user and the one-to-one record.
        record.account_number_encrypted = encrypt_account_number(account_number, user.id, user.id)

        if document_data is not None:
            content_type, size, raw = document_data
            random_name = f"{uuid.uuid4().hex}.{os.path.splitext(document_upload.filename)[1].lower().lstrip('.')}"
            storage_dir = _bank_storage_dir()
            target_path = storage_dir / random_name
            with open(target_path, "wb") as f:
                f.write(raw)
            old_path = record.document_path
            old_filename = record.document_filename
            record.document_filename = random_name
            record.document_original_name = secure_filename(document_upload.filename)
            record.document_content_type = content_type
            record.document_size = size
            record.document_path = str(target_path)
            if old_path and old_filename:
                try:
                    previous = _safe_bank_path(old_filename)
                    if previous.exists() and str(previous) != str(target_path):
                        previous.unlink()
                except ValueError:
                    pass

        db.session.commit()
        flash("Bank information saved successfully.", "success")
        return redirect(url_for("bank_information"))

    @app.post("/bank-information/delete")
    @login_required
    def bank_information_delete():
        """Delete own bank information."""
        user = get_active_session_user()
        if user is None:
            return redirect(url_for("portal_selection"))

        record = BankInformation.query.filter_by(user_id=user.id).first()
        if record is None:
            flash("No bank information to delete.", "warning")
            return redirect(url_for("bank_information"))

        if record.document_path:
            try:
                path = _safe_bank_path(record.document_filename)
                if path.exists():
                    path.unlink()
            except ValueError:
                pass

        db.session.delete(record)
        db.session.commit()
        flash("Bank information deleted.", "success")
        return redirect(url_for("bank_information"))

    @app.get("/bank/document/<int:user_id>")
    @login_required
    def bank_document(user_id):
        """Download a bank proof document. Self, or HR Admin for a worker only."""
        current_user = get_active_session_user()
        if current_user is None:
            return redirect(url_for("portal_selection"))

        target = db.session.get(User, user_id)
        if target is None or target.role not in ("company_employee", "contract_worker"):
            abort(404)

        if current_user.id != user_id and current_user.role != "hr_admin":
            abort(403)

        record = BankInformation.query.filter_by(user_id=user_id).first()
        if record is None or not record.document_path:
            abort(404)

        try:
            path = _safe_bank_path(record.document_filename)
        except ValueError:
            abort(404)

        if not path.exists():
            abort(404)

        from flask import send_file
        return send_file(
            path,
            mimetype=record.document_content_type or "application/octet-stream",
            as_attachment=True,
            download_name=record.document_original_name or "bank-proof",
        )


    def issue_otp(user):
        """Generate a fresh six-digit OTP, email it, and persist it on success.

        Returns True only when a new code was delivered and stored. When delivery
        fails the previously valid OTP (if any) is left untouched so the user can
        retry without losing a working code. The code is never logged.
        """
        code = f"{secrets.randbelow(1_000_000):06d}"
        html = render_template("email/otp.html", full_name=user.full_name, code=code)
        text = (
            f"Hello {user.full_name},\n\n"
            f"Your CONNECT verification code is {code}.\n\n"
            "It expires in five minutes. If you did not request this email, "
            "you can safely ignore it.\n"
        )
        result = send_email(user.email, "CONNECT verification code", text, html)
        if not result.ok:
            return False
        user.otp_hash = hash_otp(code, app.config["SECRET_KEY"])
        user.otp_expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=app.config["OTP_TTL_MINUTES"])
        user.otp_attempts = 0
        db.session.commit()
        return True

    def save_profile_photo(file_storage):
        if file_storage is None or not file_storage.filename:
            return None

        filename = secure_filename(file_storage.filename)
        if not filename:
            return None

        extension = os.path.splitext(filename)[1].lower().lstrip(".")
        if extension not in {"jpg", "jpeg", "png", "webp"}:
            raise ValueError("Only JPG, JPEG, PNG, and WEBP files are allowed.")
        raw = file_storage.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError("Profile photo must be 2MB or smaller.")
        image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError("Choose a valid JPG, JPEG, PNG, or WEBP image.")
        height, width = image.shape[:2]
        if width < 32 or height < 32 or width > 6000 or height > 6000:
            raise ValueError("Image dimensions must be between 32 and 6000 pixels.")
        if max(width, height) > 1600:
            scale = 1600 / max(width, height)
            image = cv2.resize(image, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
        encoded, output = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 88])
        if not encoded:
            raise ValueError("This image could not be prepared. Try another photo.")
        unique_name = f"{uuid.uuid4().hex}.jpg"
        os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
        with open(os.path.join(app.config["UPLOAD_FOLDER"], unique_name), "wb") as photo_file:
            photo_file.write(output.tobytes())
        return unique_name

    def ensure_employee_id(user):
        # Employee IDs are assigned by the company, never generated by CONNECT.
        return user.employee_id

    @app.get("/")
    def home():
        return render_template("index.html")

    @app.get("/portals")
    def portal_selection():
        session.pop("user_id", None)
        session.pop("role", None)
        session.pop("user_name", None)
        session.pop("pending_verification_email", None)
        return render_template("portals.html")

    @app.route("/register/<role>", methods=["GET", "POST"])
    def register(role):
        session.pop("user_id", None)
        session.pop("role", None)
        session.pop("user_name", None)
        session.pop("pending_biometric_user_id", None)
        session.pop("pending_registration_user_id", None)
        session.pop("pending_biometric_after_otp", None)
        session.pop("pending_login_biometric_setup", None)
        if role not in ("contract_worker", "company_employee"):
            abort(404)
        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip()
            email = request.form.get("email", "").strip().lower()
            phone = request.form.get("phone", "").strip() or None
            employee_id = request.form.get("employee_id", "").strip() or None
            password = request.form.get("password", "")
            confirm = request.form.get("confirm_password", "")

            if not full_name or len(full_name) > 120:
                flash("Enter your name (maximum 120 characters).", "danger")
            elif not email or len(email) > 190 or "@" not in email:
                flash("Enter a valid email address.", "danger")
            elif len(password) < 10 or len(password) > 128:
                flash("Password must be between 10 and 128 characters.", "danger")
            elif password != confirm:
                flash("Passwords do not match.", "danger")
            elif User.query.filter_by(email=email).first():
                flash("An account with this email already exists.", "danger")
            elif phone and User.query.filter_by(phone=phone).first():
                flash("An account with this phone number already exists.", "danger")
            elif employee_id and len(employee_id) > 20:
                flash("Employee ID must be 20 characters or fewer.", "danger")
            elif employee_id and User.query.filter_by(employee_id=employee_id).first():
                flash("This Employee ID is already linked to an account. Ask HR if you need help.", "danger")
            elif app.config.get("EMPLOYEE_ID_VALIDATION_MODE") == "company_records" and (not employee_id or not callable(app.config.get("EMPLOYEE_ID_VALIDATOR"))):
                flash("Company ID checking is not set up yet. Please contact HR to register.", "danger")
            elif employee_id and callable(app.config.get("EMPLOYEE_ID_VALIDATOR")) and not app.config["EMPLOYEE_ID_VALIDATOR"](role, employee_id):
                flash("We could not confirm this ID against company records. Check it with HR.", "danger")
            else:
                user = User(
                    full_name=full_name,
                    email=email,
                    phone=phone,
                    employee_id=employee_id,
                    role=role,
                    is_email_verified=False,
                    approval_status="pending",
                )
                user.set_password(password)
                db.session.add(user)
                try:
                    db.session.commit()
                except Exception:
                    db.session.rollback()
                    current_app.logger.exception("Registration database error")
                    flash("Could not create the account. Check the database and try again.", "danger")
                    return render_template("register.html", role=role, role_label=ROLE_LABELS[role], form_data=request.form)

                delivered = issue_otp(user)
                session["pending_verification_email"] = user.email
                session["pending_registration_user_id"] = user.id
                session["pending_biometric_after_otp"] = request.form.get("biometric_method") == "face"
                if delivered:
                    session["otp_resend_last"] = datetime.now(timezone.utc).timestamp()
                    flash("Your request is saved. We sent a verification code to your email.", "info")
                else:
                    flash("Your request is saved, but we could not email the code. Use Resend to try again.", "warning")
                return redirect(url_for("verify_otp"))

        return render_template("register.html", role=role, role_label=ROLE_LABELS[role])

    @app.route("/verify-otp", methods=["GET", "POST"])
    @csrf.exempt
    def verify_otp():
        email = session.get("pending_verification_email")
        if not email:
            flash("Start by registering an account.", "warning")
            return redirect(url_for("portal_selection"))
        user = User.query.filter_by(email=email).first()
        if not user:
            session.pop("pending_verification_email", None)
            return redirect(url_for("portal_selection"))

        if request.method == "POST":
            code = request.form.get("otp", "").strip()
            if user.otp_attempts >= app.config["OTP_MAX_ATTEMPTS"]:
                flash("Too many attempts. Request a new OTP.", "danger")
            elif not user.otp_hash or not user.otp_expires_at or datetime.now(timezone.utc).replace(tzinfo=None) > user.otp_expires_at:
                flash("OTP expired. Request a new one.", "danger")
            elif not secrets.compare_digest(user.otp_hash, hash_otp(code, app.config["SECRET_KEY"])):
                user.otp_attempts += 1
                db.session.commit()
                flash("Incorrect OTP.", "danger")
            else:
                user.is_email_verified = True
                user.otp_hash = None
                user.otp_expires_at = None
                user.otp_attempts = 0
                user.last_login_at = datetime.now(timezone.utc).replace(tzinfo=None)
                db.session.commit()
                session.pop("pending_verification_email", None)
                registration_user_id = session.pop("pending_registration_user_id", None)
                setup_face = session.pop("pending_biometric_after_otp", False)
                setup_from_login = session.pop("pending_login_biometric_setup", False)
                if user.approval_status == "approved":
                    session.clear()
                    session["user_id"] = user.id
                    session["role"] = user.role
                    session["user_name"] = user.full_name
                    session.permanent = True
                    if (setup_face or setup_from_login) and user.role in ("company_employee", "contract_worker"):
                        return redirect(url_for("biometric_setup"))
                    flash("Your email is verified. Welcome to CONNECT!", "success")
                    return redirect(url_for("dashboard"))
                if ((setup_face and registration_user_id == user.id) or setup_from_login) and user.role in ("company_employee", "contract_worker"):
                    session["pending_biometric_user_id"] = user.id
                    flash("Your email is verified. You can now register your face for one-time HR review.", "success")
                    return redirect(url_for("registration_biometric_setup"))
                session.pop("pending_biometric_user_id", None)
                flash("Email verified. Your account request is now pending HR review. Check its status for updates.", "success")
                return redirect(url_for("registration_status"))

        return render_template("verify_otp.html", email=email, cooldown=app.config["OTP_RESEND_COOLDOWN_SECONDS"])

    @app.route("/registration-status", methods=["GET", "POST"])
    def registration_status():
        applicant = None
        approval_events = []
        notifications = []
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            applicant = User.query.filter(
                User.email == email, User.role.in_(("company_employee", "contract_worker")),
            ).first()
            if applicant is None or not applicant.check_password(password):
                applicant = None
                flash("Email or password did not match a registration request.", "danger")
            else:
                approval_events = RegistrationApprovalEvent.query.filter_by(user_id=applicant.id).order_by(RegistrationApprovalEvent.created_at.desc()).all()
                notifications = UserNotification.query.filter_by(user_id=applicant.id).order_by(UserNotification.created_at.desc()).limit(10).all()
        response = render_template(
            "registration_status.html", applicant=applicant,
            approval_events=approval_events, notifications=notifications,
        )
        result = app.make_response(response)
        result.headers["Cache-Control"] = "no-store"
        return result

    @app.get("/registration/biometric-setup")
    def registration_biometric_setup():
        user_id = session.get("pending_biometric_user_id")
        user = db.session.get(User, user_id) if user_id else None
        if (user is None or not user.is_email_verified or user.approval_status != "pending"
                or user.role not in ("company_employee", "contract_worker")):
            session.pop("pending_biometric_user_id", None)
            flash("Verify your registration email before setting up face attendance.", "warning")
            return redirect(url_for("registration_status"))
        response = app.make_response(render_template(
            "biometric_setup.html", role_label=ROLE_LABELS[user.role], registration_mode=True,
        ))
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/resend-otp")
    @csrf.exempt
    def resend_otp():
        email = session.get("pending_verification_email")
        user = User.query.filter_by(email=email).first() if email else None
        generic = "If the account is eligible, a new verification code has been sent."
        if not user or not user.is_active or user.is_email_verified:
            flash(generic, "info")
            return redirect(url_for("verify_otp") if email else url_for("portal_selection"))

        now = datetime.now(timezone.utc).timestamp()
        cooldown = app.config["OTP_RESEND_COOLDOWN_SECONDS"]
        last = session.get("otp_resend_last")
        if last and now - last < cooldown:
            flash("Please wait a moment before requesting another code.", "warning")
            return redirect(url_for("verify_otp"))

        recent = [stamp for stamp in session.get("otp_resend_times", []) if now - stamp < 3600]
        if len(recent) >= app.config["OTP_RESEND_MAX_PER_HOUR"]:
            flash("You have requested too many codes. Please try again later.", "warning")
            return redirect(url_for("verify_otp"))

        if issue_otp(user):
            recent.append(now)
            session["otp_resend_times"] = recent
            session["otp_resend_last"] = now
        # Success and failure both return the same generic message to avoid
        # disclosing whether the address has an account or whether delivery worked.
        flash(generic, "info")
        return redirect(url_for("verify_otp"))

    @app.route("/forgot-password", methods=["GET", "POST"])
    def forgot_password():
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            # Cooldown protection against abuse
            now = datetime.now(timezone.utc).timestamp()
            cooldown = app.config["PASSWORD_RESET_COOLDOWN_SECONDS"]
            last = session.get("password_reset_last")
            if last and now - last < cooldown:
                flash("Please wait a moment before requesting another reset link.", "warning")
                return redirect(url_for("forgot_password"))
            user = User.query.filter_by(email=email).first()
            if user and user.is_active:
                # Invalidate any previous reset token for this account
                user.password_reset_token_hash = None
                user.password_reset_expires_at = None
                db.session.commit()
                # Generate a new single-use reset token
                token = secrets.token_urlsafe(32)
                token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
                expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=app.config["PASSWORD_RESET_TTL_MINUTES"])
                user.password_reset_token_hash = token_hash
                user.password_reset_expires_at = expires_at
                db.session.commit()
                # Send the reset link by email
                reset_url = url_for("reset_password", token=token, _external=True)
                html = render_template(
                    "email/reset_password.html",
                    full_name=user.full_name,
                    reset_url=reset_url,
                    ttl_minutes=app.config["PASSWORD_RESET_TTL_MINUTES"],
                )
                text = (
                    f"Hello {user.full_name},\n\n"
                    f"Use this link to reset your CONNECT password:\n{reset_url}\n\n"
                    f"The link expires in {app.config['PASSWORD_RESET_TTL_MINUTES']} minutes. "
                    "If you did not request this, you can safely ignore it.\n"
                )
                result = send_email(user.email, "CONNECT password reset", text, html)
                if not result.ok:
                    user.password_reset_token_hash = None
                    user.password_reset_expires_at = None
                    db.session.commit()
                    flash("We could not send the reset email. Please try again later.", "warning")
                    return redirect(url_for("forgot_password"))
                session["password_reset_last"] = now
            # Generic message whether or not the account exists (enumeration protection)
            flash("If an account with that email exists, a password-reset link has been sent.", "info")
            return redirect(url_for("forgot_password"))
        return render_template("forgot_password.html")

    @app.route("/reset-password/<token>", methods=["GET", "POST"])
    def reset_password(token):
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        user = User.query.filter_by(password_reset_token_hash=token_hash).first()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        if (
            not user
            or not user.password_reset_expires_at
            or now > user.password_reset_expires_at
        ):
            return render_template(
                "reset_password.html",
                valid_token=False,
                message="This reset link is invalid or expired.",
            )
        if request.method == "POST":
            new_password = request.form.get("new_password", "")
            confirm_password = request.form.get("confirm_password", "")
            if not password_policy_is_valid(new_password):
                flash("Password must be between 10 and 128 characters.", "danger")
                return render_template("reset_password.html", valid_token=True)
            if new_password != confirm_password:
                flash("Passwords do not match.", "danger")
                return render_template("reset_password.html", valid_token=True)
            user.set_password(new_password)
            user.password_reset_token_hash = None
            user.password_reset_expires_at = None
            db.session.commit()
            flash("Your password has been reset. Please sign in with your new password.", "success")
            return redirect(url_for("login", role=user.role))
        return render_template("reset_password.html", valid_token=True)

    @app.route("/change-password", methods=["GET", "POST"])
    @login_required
    def change_password():
        user = get_active_session_user()
        if user is None:
            flash("Your session is invalid or your account is inactive. Please log in again.", "warning")
            return redirect(url_for("portal_selection"))

        if request.method == "POST":
            current_password = request.form.get("current_password", "")
            new_password = request.form.get("new_password", "")
            confirm_password = request.form.get("confirm_password", "")

            if not user.check_password(current_password):
                flash("Current password is incorrect.", "danger")
            elif not password_policy_is_valid(new_password):
                flash("Password must be between 10 and 128 characters.", "danger")
            elif new_password != confirm_password:
                flash("New password and confirm password do not match.", "danger")
            else:
                user.set_password(new_password)
                db.session.commit()
                flash("Your password has been updated successfully.", "success")
                return redirect(url_for("profile"))

        return render_template("change_password.html", user=user, role_label=ROLE_LABELS.get(user.role, user.role))

    @app.route("/login/<role>", methods=["GET", "POST"])
    @csrf.exempt
    def login(role):
        session.pop("user_id", None)
        session.pop("role", None)
        session.pop("user_name", None)
        session.pop("pending_biometric_user_id", None)
        session.pop("pending_registration_user_id", None)
        session.pop("pending_biometric_after_otp", None)
        session.pop("pending_login_biometric_setup", None)
        if role not in ROLE_LABELS:
            abort(404)
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            user = User.query.filter_by(email=email, role=role).first()
            if not user or not user.check_password(password) or not user.is_active:
                flash("Invalid email or password for this portal.", "danger")
            elif not user.is_email_verified:
                session["pending_verification_email"] = user.email
                session["pending_login_biometric_setup"] = request.form.get("intent") == "biometric_setup"
                has_valid_otp = bool(
                    user.otp_hash and user.otp_expires_at
                    and datetime.now(timezone.utc).replace(tzinfo=None) <= user.otp_expires_at
                )
                if not has_valid_otp:
                    if issue_otp(user):
                        session["otp_resend_last"] = datetime.now(timezone.utc).timestamp()
                        flash("Please verify your email. We sent a new verification code to your email.", "warning")
                    else:
                        flash("Please verify your email. Use Resend to request a new code.", "warning")
                else:
                    flash("Please verify your email before logging in.", "warning")
                return redirect(url_for("verify_otp"))
            elif user.approval_status == "pending":
                if (request.form.get("intent") == "biometric_setup" and user.is_email_verified
                        and user.role in ("company_employee", "contract_worker")):
                    session.clear()
                    session["pending_biometric_user_id"] = user.id
                    session.permanent = True
                    flash("Your account is waiting for HR. You can register your face for its separate one-time review.", "info")
                    return redirect(url_for("registration_biometric_setup"))
                flash("Your registration is waiting for HR approval. Check Registration Status for updates.", "warning")
                return redirect(url_for("registration_status"))
            elif user.approval_status == "rejected":
                flash("HR could not approve this registration. Check Registration Status for the decision note or contact HR.", "danger")
                return redirect(url_for("registration_status"))
            elif user.approval_status != "approved":
                flash("This account cannot sign in yet. Contact HR for help.", "warning")
                return redirect(url_for("registration_status"))
            else:
                user.last_login_at = datetime.now(timezone.utc).replace(tzinfo=None)
                db.session.add(LoginActivity(
                    user_id=user.id, event_type="login", ip_address=request.remote_addr,
                    user_agent=(request.user_agent.string or "")[:255],
                ))
                db.session.commit()
                session.clear()
                session["user_id"] = user.id
                session["role"] = user.role
                session["user_name"] = user.full_name
                session.permanent = True
                if request.form.get("intent") == "biometric_setup" and user.role in ("company_employee", "contract_worker"):
                    return redirect(url_for("biometric_setup"))
                return redirect(url_for("dashboard"))
        return render_template("login.html", role=role, role_label=ROLE_LABELS[role])

    @app.get("/dashboard")
    @login_required
    def dashboard():
        role = session.get("role")
        if role == "contract_worker":
            return redirect(url_for("worker_dashboard"))
        if role == "company_employee":
            return redirect(url_for("employee_dashboard"))
        if role == "hr_admin":
            return redirect(url_for("hr_dashboard"))
        session.clear()
        return redirect(url_for("portal_selection"))

    @app.get("/dashboard/worker")
    @role_required("contract_worker")
    def worker_dashboard():
        return render_template("dashboard.html", title="Airport Employees Dashboard", subtitle="Your workforce workspace", role="Airport Employees")

    @app.get("/dashboard/employee")
    @role_required("company_employee")
    def employee_dashboard():
        return render_template("dashboard.html", title="Company Employee Dashboard", subtitle="Your employee workspace", role="Company Employee")

    @app.get("/biometric/setup")
    @login_required
    def biometric_setup():
        user = get_active_session_user()
        if user is None or user.role not in ("company_employee", "contract_worker"):
            abort(403)
        return render_template("biometric_setup.html", role_label=ROLE_LABELS[user.role], registration_mode=False)

    @app.get("/dashboard/hr")
    @role_required("hr_admin")
    def hr_dashboard():
        from zoneinfo import ZoneInfo
        from modules.attendance.models import AttendanceRecord

        try:
            attendance_zone = ZoneInfo(app.config.get("ATTENDANCE_TIMEZONE", "UTC"))
        except Exception:
            attendance_zone = timezone.utc
        today = datetime.now(timezone.utc).astimezone(attendance_zone).date()
        employee_count = User.query.filter_by(role="company_employee", is_active=True, approval_status="approved").count()
        worker_count = User.query.filter_by(role="contract_worker", is_active=True, approval_status="approved").count()
        today_records = AttendanceRecord.query.filter_by(work_date=today).count()
        late_count = AttendanceRecord.query.filter_by(work_date=today, status="late").count()
        return render_template(
            "dashboard.html", title="HR Administrator Dashboard", subtitle="Company-wide workforce overview",
            role="HR Administrator", hr_metrics={
                "employees": employee_count, "workers": worker_count,
                "today_records": today_records, "late_today": late_count,
                "employee_share": round(employee_count * 100 / max(employee_count + worker_count, 1)),
                "worker_share": round(worker_count * 100 / max(employee_count + worker_count, 1)),
            },
        )

    @app.get("/attendance/employee")
    @role_required("company_employee")
    def employee_attendance():
        return render_template("attendance.html", role_label=ROLE_LABELS["company_employee"])

    @app.get("/attendance")
    @login_required
    def attendance_home():
        role = session.get("role")
        if role == "company_employee":
            return redirect(url_for("employee_attendance"))
        if role == "contract_worker":
            return redirect(url_for("worker_attendance"))
        if role == "hr_admin":
            return redirect(url_for("hr_attendance"))
        abort(403)

    @app.get("/attendance/worker")
    @role_required("contract_worker")
    def worker_attendance():
        return render_template("attendance.html", role_label=ROLE_LABELS["contract_worker"], show_overtime=True)

    @app.get("/attendance/hr")
    @role_required("hr_admin")
    def hr_attendance():
        return render_template("attendance_admin.html")

    def get_user_monitoring_stats():
        total_users = User.query.count()
        active_users = User.query.filter_by(is_active=True, approval_status="approved").count()
        inactive_users = User.query.filter_by(is_active=False).count()
        pending_users = User.query.filter_by(approval_status="pending").count()
        return {
            "total_users": total_users,
            "active_users": active_users,
            "inactive_users": inactive_users,
            "pending_users": pending_users,
            "hr_admins": User.query.filter_by(role="hr_admin").count(),
            "company_employees": User.query.filter_by(role="company_employee").count(),
            "contract_workers": User.query.filter_by(role="contract_worker").count(),
        }

    @app.route("/admin", methods=["GET"])
    @app.route("/admin/users", methods=["GET"])
    @login_required
    @role_required("hr_admin")
    def admin_users():
        page = request.args.get("page", 1, type=int)
        if page < 1:
            page = 1

        search = request.args.get("q", "").strip()
        role_filter = request.args.get("role", "all")
        status_filter = request.args.get("status", "all")
        sort = request.args.get("sort", "created_at_desc")

        if role_filter not in ["all", "contract_worker", "company_employee", "hr_admin"]:
            role_filter = "all"
        if status_filter not in ["all", "active", "inactive", "pending"]:
            status_filter = "all"
        if sort not in ["created_at_desc", "created_at_asc"]:
            sort = "created_at_desc"

        users_query = User.query
        if search:
            term = f"%{search}%"
            users_query = users_query.filter(
                or_(
                    User.full_name.ilike(term),
                    User.email.ilike(term),
                    User.employee_id.ilike(term),
                    User.phone.ilike(term),
                )
            )
        if role_filter != "all":
            users_query = users_query.filter(User.role == role_filter)
        if status_filter == "active":
            users_query = users_query.filter(User.is_active.is_(True))
        elif status_filter == "inactive":
            users_query = users_query.filter(User.is_active.is_(False))
        elif status_filter == "pending":
            users_query = users_query.filter(User.approval_status == "pending")

        if sort == "created_at_asc":
            users_query = users_query.order_by(User.created_at.asc())
        else:
            users_query = users_query.order_by(User.created_at.desc())

        pagination = users_query.paginate(page=page, per_page=20, error_out=False)
        return render_template(
            "admin_users.html",
            users=pagination.items,
            pagination=pagination,
            search_query=search,
            role_filter=role_filter,
            status_filter=status_filter,
            sort=sort,
            stats=get_user_monitoring_stats(),
        )

    @app.get("/admin/users/<int:user_id>")
    @login_required
    @role_required("hr_admin")
    def admin_user_detail(user_id):
        user = db.session.get(User, user_id)
        if not user:
            abort(404)
        return render_template(
            "admin_user_detail.html",
            user=user,
            role_label=ROLE_LABELS.get(user.role, user.role),
            default_avatar=url_for("static", filename="images/default-avatar.svg"),
            stats=get_user_monitoring_stats(),
        )

    @app.post("/admin/users/<int:user_id>/status")
    @login_required
    @role_required("hr_admin")
    def admin_user_status(user_id):
        current_user = get_active_session_user()
        if current_user is None:
            flash("Your session is invalid or your account is inactive. Please log in again.", "warning")
            return redirect(url_for("portal_selection"))

        user = db.session.get(User, user_id)
        if not user:
            abort(404)

        action = request.form.get("action", "")
        if user.id == current_user.id:
            flash("You cannot deactivate your own HR administrator account.", "warning")
            return redirect(url_for("admin_user_detail", user_id=user.id))

        if action not in {"activate", "deactivate"}:
            flash("Invalid account action selected.", "danger")
            return redirect(url_for("admin_user_detail", user_id=user.id))

        user.is_active = action == "activate"
        db.session.commit()
        status_label = "activated" if user.is_active else "deactivated"
        flash(f"User account has been {status_label}.", "success")
        return redirect(url_for("admin_user_detail", user_id=user.id))

    @app.get("/admin/registration-requests")
    @login_required
    @role_required("hr_admin")
    def registration_requests():
        query = User.query.filter(User.role.in_(("company_employee", "contract_worker")))
        status_filter = request.args.get("status", "pending")
        role_filter = request.args.get("role", "all")
        search = request.args.get("q", "").strip()
        if status_filter not in {"all", "pending", "approved", "rejected"}:
            status_filter = "pending"
        if role_filter not in {"all", "company_employee", "contract_worker"}:
            role_filter = "all"
        if status_filter != "all":
            query = query.filter(User.approval_status == status_filter)
        if role_filter != "all":
            query = query.filter(User.role == role_filter)
        if search:
            term = f"%{search}%"
            query = query.filter(or_(
                User.full_name.ilike(term), User.employee_id.ilike(term),
                User.email.ilike(term), User.phone.ilike(term),
            ))
        applicants = query.order_by(User.created_at.desc()).all()
        return render_template(
            "registration_requests.html", applicants=applicants,
            status_filter=status_filter, role_filter=role_filter, search=search,
        )

    @app.get("/admin/registration-requests/<int:user_id>")
    @login_required
    @role_required("hr_admin")
    def registration_request_detail(user_id):
        applicant = db.session.get(User, user_id)
        if applicant is None or applicant.role not in {"company_employee", "contract_worker"}:
            abort(404)
        events = RegistrationApprovalEvent.query.filter_by(user_id=applicant.id).order_by(RegistrationApprovalEvent.created_at.desc()).all()
        return render_template("registration_request_detail.html", applicant=applicant, events=events)

    @app.post("/admin/registration-requests/<int:user_id>/decision")
    @login_required
    @role_required("hr_admin")
    def registration_request_decision(user_id):
        reviewer = get_active_session_user()
        applicant = db.session.get(User, user_id)
        decision = request.form.get("decision", "").strip().lower()
        note = request.form.get("note", "").strip() or None
        if applicant is None or applicant.role not in {"company_employee", "contract_worker"}:
            abort(404)
        if decision not in {"approved", "rejected"} or (note and len(note) > 500):
            flash("Choose Approve or Reject and keep the note under 500 characters.", "danger")
            return redirect(url_for("registration_request_detail", user_id=applicant.id))
        if applicant.approval_status != "pending":
            flash("This request has already been reviewed. Its history is shown below.", "warning")
            return redirect(url_for("registration_request_detail", user_id=applicant.id))

        applicant.approval_status = decision
        applicant.approval_reviewed_by = reviewer.id
        applicant.approval_reviewed_at = datetime.now(timezone.utc).replace(tzinfo=None)
        applicant.approval_note = note
        if decision == "approved":
            applicant.is_active = True
        db.session.add(RegistrationApprovalEvent(
            user_id=applicant.id, reviewer_id=reviewer.id, decision=decision, note=note,
        ))
        if decision == "approved" and applicant.is_email_verified:
            message = "Your CONNECT registration has been approved. You can now sign in."
        elif decision == "approved":
            message = "Your CONNECT registration has been approved. Verify your email before signing in."
        else:
            message = "Your CONNECT registration was not approved. Please contact HR if you need help."
        if note:
            message += f" HR note: {note}"
        db.session.add(UserNotification(
            user_id=applicant.id,
            title="Registration approved" if decision == "approved" else "Registration decision",
            message=message,
        ))
        db.session.commit()

        preferences = db.session.get(UserPreference, applicant.id)
        if preferences is None or preferences.email_notifications:
            if app.config.get("SMTP_SERVER"):
                html = render_template(
                    "email/decision.html", full_name=applicant.full_name,
                    message=message, decision=decision,
                )
                text = f"Hello {applicant.full_name},\n\n{message}\n"
                result = send_email(applicant.email, "CONNECT registration decision", text, html)
                if result.ok:
                    flash("Decision saved and email notification sent.", "success")
                else:
                    flash("Decision saved. Email could not be sent; the applicant can check Registration Status.", "warning")
            else:
                app.logger.info("SMTP is not configured; registration decision is available in CONNECT for %s", applicant.email)
                flash("Decision saved. The applicant can check Registration Status for the update.", "success")
        else:
            flash("Decision saved. The applicant can check Registration Status for the update.", "success")
        return redirect(url_for("registration_request_detail", user_id=applicant.id))

    @app.route("/profile", methods=["GET", "POST"])
    @login_required
    def profile():
        current_user = get_active_session_user()
        if current_user is None:
            flash("Your session is invalid or your account is inactive. Please log in again.", "warning")
            return redirect(url_for("portal_selection"))

        user = db.session.get(User, current_user.id)
        if user is None:
            session.clear()
            flash("Your session is invalid or your account is inactive. Please log in again.", "warning")
            return redirect(url_for("portal_selection"))

        if request.method == "POST":
            phone = request.form.get("phone", "").strip() or None
            uploaded_photo = request.files.get("profile_photo")

            # Personal Information fields (editable by the user)
            pi_phone_number = (request.form.get("pi_phone_number") or "").strip()
            pi_date_of_birth = (request.form.get("pi_date_of_birth") or "").strip()
            pi_gender = (request.form.get("pi_gender") or "").strip() or None
            pi_nationality = (request.form.get("pi_nationality") or "").strip() or None
            pi_address = (request.form.get("pi_address") or "").strip()
            pi_city = (request.form.get("pi_city") or "").strip()
            pi_state = (request.form.get("pi_state") or "").strip()
            pi_pincode = (request.form.get("pi_pincode") or "").strip()
            pi_emergency_contact_name = (request.form.get("pi_emergency_contact_name") or "").strip() or None
            pi_emergency_contact_phone = (request.form.get("pi_emergency_contact_phone") or "").strip() or None
            pi_relationship = (request.form.get("pi_relationship") or "").strip() or None

            errors = {}

            if phone is not None and len(phone) > 20:
                errors["phone"] = "Phone number must be 20 characters or fewer."
            elif phone and User.query.filter(User.phone == phone, User.id != user.id).first():
                errors["phone"] = "This phone number is already in use by another account."

            # Personal Information is saved via the dedicated /personal-information page.
            # Only process PI fields here if they were explicitly submitted.
            pi_submitted = "pi_phone_number" in request.form
            pi_phone_number = pi_date_of_birth = pi_gender = pi_nationality = None
            pi_address = pi_city = pi_state = pi_pincode = None
            pi_emergency_contact_name = pi_emergency_contact_phone = pi_relationship = None
            dob = None

            if pi_submitted:
                pi_phone_number = (request.form.get("pi_phone_number") or "").strip()
                pi_date_of_birth = (request.form.get("pi_date_of_birth") or "").strip()
                pi_gender = (request.form.get("pi_gender") or "").strip() or None
                pi_nationality = (request.form.get("pi_nationality") or "").strip() or None
                pi_address = (request.form.get("pi_address") or "").strip()
                pi_city = (request.form.get("pi_city") or "").strip()
                pi_state = (request.form.get("pi_state") or "").strip()
                pi_pincode = (request.form.get("pi_pincode") or "").strip()
                pi_emergency_contact_name = (request.form.get("pi_emergency_contact_name") or "").strip() or None
                pi_emergency_contact_phone = (request.form.get("pi_emergency_contact_phone") or "").strip() or None
                pi_relationship = (request.form.get("pi_relationship") or "").strip() or None
                pan_number = normalize_pan(request.form.get("pan_number") or "")
                pan_name = (request.form.get("pan_name") or "").strip()

                # Validate PI required fields
                if not pi_phone_number:
                    errors["pi_phone_number"] = "Phone number is required."
                if not pi_date_of_birth:
                    errors["pi_date_of_birth"] = "Date of birth is required."
                if not pi_address:
                    errors["pi_address"] = "Address is required."
                if not pi_city:
                    errors["pi_city"] = "City is required."
                if not pi_state:
                    errors["pi_state"] = "State is required."
                if not pi_pincode:
                    errors["pi_pincode"] = "PIN code is required."
                elif not pi_pincode.isdigit() or len(pi_pincode) != 6:
                    errors["pi_pincode"] = "PIN code must be 6 digits."

                if pi_date_of_birth:
                    try:
                        dob = datetime.strptime(pi_date_of_birth, "%Y-%m-%d").date()
                        if dob > datetime.now(timezone.utc).replace(tzinfo=None).date():
                            errors["pi_date_of_birth"] = "Date of birth cannot be in the future."
                    except ValueError:
                        errors["pi_date_of_birth"] = "Enter a valid date of birth (YYYY-MM-DD)."

            if errors:
                for field, message in errors.items():
                    flash(message, "danger")
                pi = PersonalInformation.query.filter_by(user_id=user.id).first()
                completion = pi.completion_percentage() if pi else 0
                return render_template(
                    "profile.html",
                    user=user,
                    pi=pi,
                    completion=completion,
                    role_label=ROLE_LABELS.get(user.role, user.role),
                    default_avatar=url_for("static", filename="images/default-avatar.svg"),
                    errors=errors,
                    form_data=request.form,
                )

            try:
                if uploaded_photo and uploaded_photo.filename:
                    new_photo = save_profile_photo(uploaded_photo)
                    if new_photo:
                        if user.profile_photo:
                            old_path = os.path.join(app.config["UPLOAD_FOLDER"], user.profile_photo)
                            if os.path.exists(old_path):
                                os.remove(old_path)
                        user.profile_photo = new_photo
            except ValueError as exc:
                flash(str(exc), "danger")
                pi = PersonalInformation.query.filter_by(user_id=user.id).first()
                completion = pi.completion_percentage() if pi else 0
                return render_template(
                    "profile.html",
                    user=user,
                    pi=pi,
                    completion=completion,
                    role_label=ROLE_LABELS.get(user.role, user.role),
                    default_avatar=url_for("static", filename="images/default-avatar.svg"),
                )

            # Use PI phone number as authoritative when PI is submitted;
            # otherwise fall back to the profile phone field. Both User.phone
            # and PersonalInformation.phone_number are kept in sync.
            effective_phone = pi_phone_number if pi_submitted else phone
            user.phone = effective_phone

            if pi_submitted:
                pi = PersonalInformation.query.filter_by(user_id=user.id).first()
                if pi is None:
                    pi = PersonalInformation(user_id=user.id)
                    db.session.add(pi)
                pi.phone_number = effective_phone
                pi.date_of_birth = dob
                pi.gender = pi_gender
                pi.nationality = pi_nationality
                pi.address = pi_address
                pi.city = pi_city
                pi.state = pi_state
                pi.pincode = pi_pincode
                pi.emergency_contact_name = pi_emergency_contact_name
                pi.emergency_contact_phone = pi_emergency_contact_phone
                pi.relationship = pi_relationship
            elif effective_phone is not None:
                # Profile phone field updated; sync to existing PI record if present.
                # Do not create a PI record here: PI requires all required fields.
                pi = PersonalInformation.query.filter_by(user_id=user.id).first()
                if pi is not None:
                    pi.phone_number = effective_phone

            db.session.commit()
            flash("Profile updated successfully.", "success")
            return redirect(url_for("profile"))

        pi = PersonalInformation.query.filter_by(user_id=user.id).first()
        completion = pi.completion_percentage() if pi else 0
        education_records = EducationInformation.query.filter_by(user_id=user.id).order_by(EducationInformation.created_at.desc()).all()
        education_complete = any(r.is_complete() for r in education_records)
        experience_records = ExperienceInformation.query.filter_by(user_id=user.id).order_by(ExperienceInformation.created_at.desc()).all()
        experience_complete = any(r.is_complete() for r in experience_records)
        bank_record = BankInformation.query.filter_by(user_id=user.id).first()
        bank_complete = bool(bank_record and bank_record.is_complete())
        return render_template(
            "profile.html",
            user=user,
            pi=pi,
            completion=completion,
            education_records=education_records,
            education_complete=education_complete,
            experience_records=experience_records,
            experience_complete=experience_complete,
            bank_record=bank_record,
            bank_complete=bank_complete,
            role_label=ROLE_LABELS.get(user.role, user.role),
            default_avatar=url_for("static", filename="images/default-avatar.svg"),
        )

    @app.route("/profile/<int:user_id>", methods=["GET", "POST"])
    @login_required
    def profile_by_id(user_id):
        current_user = get_active_session_user()
        if current_user is None:
            flash("Your session is invalid or your account is inactive. Please log in again.", "warning")
            return redirect(url_for("portal_selection"))

        if user_id != current_user.id:
            flash("Access denied. You can only view or edit your own profile.", "danger")
            return redirect(url_for("profile"))

        return profile()

    @app.route("/profile/<int:user_id>/designation", methods=["GET", "POST"])
    @csrf.exempt
    @login_required
    @role_required("hr_admin")
    def designation_management(user_id):
        user = db.session.get(User, user_id)
        if not user:
            abort(404)

        if request.method == "POST":
            job_title = request.form.get("job_title", "").strip()
            if not job_title or len(job_title) > 120:
                flash("Enter a valid designation (maximum 120 characters).", "danger")
            else:
                user.job_title = job_title
                db.session.commit()
                flash(f"Designation updated for {user.full_name}.", "success")
                return redirect(url_for("admin_users"))

        return render_template("designation.html", user=user, role_label=ROLE_LABELS.get(user.role, user.role))

    @app.post("/logout")
    def logout():
        user = db.session.get(User, session.get("user_id")) if session.get("user_id") else None
        if user:
            db.session.add(LoginActivity(
                user_id=user.id, event_type="logout", ip_address=request.remote_addr,
                user_agent=(request.user_agent.string or "")[:255],
            ))
            db.session.commit()
        session.clear()
        flash("You have been logged out.", "success")
        return redirect(url_for("home"))

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "CONNECT"}

    @app.get("/health/db")
    def database_health():
        try:
            db.session.execute(text("SELECT 1"))
            return {"database": "connected"}, 200
        except Exception:
            db.session.rollback()
            app.logger.exception("Database health check failed")
            return {"database": "unavailable"}, 503

    @app.cli.command("init-db")
    def init_db():
        with app.app_context():
            db.create_all()
        print("Database tables created.")

    @app.cli.command("create-admin")
    def create_admin():
        """Create the first HR administrator without public self-registration."""
        import getpass
        with app.app_context():
            name = input("HR administrator full name: ").strip()
            email = input("HR administrator email: ").strip().lower()
            password = getpass.getpass("Password (10-128 characters): ")
            if not name or not email or len(password) < 10 or len(password) > 128:
                print("Invalid name/email/password.")
                return
            if User.query.filter_by(email=email).first():
                print("An account with this email already exists.")
                return
            admin = User(full_name=name, email=email, role="hr_admin", is_email_verified=True)
            admin.set_password(password)
            db.session.add(admin)
            db.session.commit()
            print("HR administrator created. Log in through the HR portal.")

    app.jinja_env.filters.setdefault("ist", _ist_filter)
    return app


def _ist_filter(value, fmt="%Y-%m-%d %H:%M"):
    if value is None:
        return ""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    try:
        zone = ZoneInfo("Asia/Kolkata")
    except Exception:
        zone = timezone.utc
    return value.astimezone(zone).strftime(fmt)

app = create_app()

if __name__ == "__main__":
    app.run(debug=os.getenv("FLASK_DEBUG", "true").lower() == "true")

